"""n8n이 oax를 부르는 입구(ADR-079). 브라우저용이 아니라 같은 기계의 n8n용이다.

- `OAX_API_TOKEN`이 없으면 입구가 닫혀 있다(404). 있으면 `Authorization: Bearer <토큰>`이 맞아야
  한다(401). 바깥 주소(`OAX_WEB_PUBLIC_URL`)로 온 요청은 받지 않는다(404). 같은 기계
  (127.0.0.1)에서만 연다.
- 토큰 인증이라 쿠키 로그인 · Origin 검사를 지나지 않는다. 브라우저는 이 토큰을 저절로 붙이지 않아
  다른 사이트가 대신 부를 수 없다.
- 지원 결정 · 제안서 수정은 여기 없다. 결정은 결재 화면에서 사람이 한다(ADR-013 · ADR-070).
- 오래 걸리는 일(수집 · 처리)은 잠금을 쥐고 뒤에서 돈다. 결과는 n8n 사건(ADR-079)으로 온다.
"""

import hmac
import sqlite3
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from oax.application.collect import utc_now
from oax.application.intake import register_job
from oax.application.market import load_market
from oax.application.notify import safe_title, web_base_url
from oax.application.schedule_tasks import collect_action, process_action
from oax.application.scheduler import load_status
from oax.domain.job import JobStatus, Site
from oax.domain.registration import InvalidRegistrationError, JobRegistration
from oax.infrastructure.db.models import Application, Job
from oax.infrastructure.run_lock import RunLockedError, acquire_run_lock
from oax.settings import Settings

router = APIRouter(prefix="/api")

WAITING_STATUSES = (JobStatus.NEEDS_APPROVAL, JobStatus.DRAFTED)
"""사람의 결정을 기다리는 상태."""
SITE_HOSTS = {
    "www.wishket.com": Site.WISHKET,
    "wishket.com": Site.WISHKET,
    "www.freemoa.net": Site.FREEMOA,
    "freemoa.net": Site.FREEMOA,
}


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=status)


def check_api_access(request: Request) -> JSONResponse | None:
    """입구를 열어도 되는 요청인가. 아니면 돌려줄 응답이다."""
    settings: Settings = request.app.state.settings
    token = settings.api_token.get_secret_value() if settings.api_token else ""
    if not token or request.url.hostname == request.app.state.public_host:
        return _error(404, "없는 주소다")
    given = request.headers.get("authorization", "")
    if not hmac.compare_digest(given.encode("utf-8"), f"Bearer {token}".encode()):
        return _error(401, "토큰이 맞지 않다")
    return None


@router.get("/health")
def health(request: Request) -> Response:
    """oax가 살아 있는가. problems가 비어 있지 않으면 n8n이 알린다."""
    state = request.app.state
    now = utc_now()
    problems: list[str] = []
    # `oax serve`는 같은 프로세스의 상태를, 웹과 스케줄러가 따로 돌면(블루 · 그린, ADR-093)
    # 스케줄러가 남긴 파일을 읽는다.
    status = getattr(state, "scheduler_status", None) or load_status(
        state.settings.scheduler_status_path
    )
    scheduler: dict[str, Any] | None = None
    if status is None:
        problems.append("스케줄러가 돌지 않는다(상태 파일이 없거나 할 일이 없다)")
    else:
        problems.extend(status.problems(now))
        scheduler = {
            name: {"ok": ok, "line": line, "at": at.isoformat()}
            for name, (ok, line, at) in status.last.items()
        }
    with Session(state.engine) as session:
        waiting = session.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.status.in_(WAITING_STATUSES), Job.hidden_at.is_(None))
        )
        failed = session.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.status == str(JobStatus.FAILED), Job.hidden_at.is_(None))
        )
    return JSONResponse(
        {
            "ok": not problems,
            "time": now.isoformat(),
            "problems": problems,
            "scheduler": scheduler,
            "waiting_jobs": waiting,
            "failed_jobs": failed,
        }
    )


@router.get("/pending")
def pending(request: Request) -> Response:
    """결정을 기다리는 공고(마감이 가까운 것부터). 아침 요약 · 마감 알림이 쓴다."""
    state = request.app.state
    today: date = state.today()
    base = web_base_url(state.settings)
    with Session(state.engine) as session:
        jobs = session.scalars(
            select(Job).where(Job.status.in_(WAITING_STATUSES), Job.hidden_at.is_(None))
        ).all()
        rows = [
            {
                "id": job.id,
                "site": job.site,
                "title": safe_title(job.id, job.title),
                "status": job.status,
                "deadline": job.deadline.isoformat() if job.deadline else None,
                "days_left": (job.deadline - today).days if job.deadline else None,
                "link": f"{base}/jobs/{job.id}",
            }
            for job in jobs
        ]
    rows.sort(key=lambda row: (row["days_left"] is None, row["days_left"] or 0, row["id"]))
    return JSONResponse({"ok": True, "today": today.isoformat(), "jobs": rows})


@router.get("/summary")
def summary(request: Request, days: int = 7) -> Response:
    """주간 보고용 숫자. 공고 글은 없다."""
    if not 1 <= days <= 365:
        return _error(400, "days는 1~365다")
    state = request.app.state
    today: date = state.today()
    since = datetime.combine(today - timedelta(days=days), datetime.min.time())
    with Session(state.engine) as session:
        market = load_market(session, today=today, days=days, site=None)
        new_jobs = dict(
            session.execute(
                select(Job.site, func.count()).where(Job.created_at >= since).group_by(Job.site)
            ).all()
        )
        waiting = session.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.status.in_(WAITING_STATUSES), Job.hidden_at.is_(None))
        )
        submitted = session.scalar(
            select(func.count()).select_from(Application).where(Application.submitted_at >= since)
        )
        results = dict(
            session.execute(
                select(Application.result, func.count())
                .where(Application.result_at >= since)
                .group_by(Application.result)
            ).all()
        )
    return JSONResponse(
        {
            "ok": True,
            "days": days,
            "since": (today - timedelta(days=days)).isoformat(),
            "until": today.isoformat(),
            "new_jobs": new_jobs,
            "waiting_jobs": waiting,
            "submitted": submitted,
            "results": results,
            "market": {
                "listings": market.listing_count,
                "project_listings": market.project_count,
                "median_final_applicants": market.median_final_applicants,
                "median_budget_won": market.median_budget_won,
                "median_period_days": market.median_period_days,
                "top_skills": [{"skill": s.label, "count": s.count} for s in market.skills[:5]],
            },
            "link": f"{web_base_url(state.settings)}/dashboard",
        }
    )


def _start_locked(request: Request, name: str, action: Any) -> Response:
    """실행 잠금을 지금 쥐고(못 쥐면 409) 뒤에서 일한다. 결과는 n8n 사건으로 온다."""
    state = request.app.state
    try:
        release = acquire_run_lock(state.settings.run_lock_path)
    except RunLockedError:
        return _error(409, "다른 실행이 돌고 있다. 잠시 뒤 다시 부른다")

    def work() -> None:
        try:
            action()
        except Exception as error:  # noqa: BLE001 - 결과는 사건 · 기록으로 남고, 여기서는 종류만 남긴다
            state.api_notes[name] = f"{type(error).__name__}"
        else:
            state.api_notes.pop(name, None)
        finally:
            release()

    threading.Thread(target=work, name=f"oax-api-{name}", daemon=True).start()
    return JSONResponse({"ok": True, "started": name}, status_code=202)


@router.post("/collect")
async def collect_now(request: Request) -> Response:
    settings: Settings = request.app.state.settings
    body = await _json(request)
    site_name = str(body.get("site", ""))
    if site_name not in {s.value for s in Site}:
        return _error(400, "site는 wishket · freemoa다")
    if not settings.collect_enabled:
        return _error(409, "수집이 꺼져 있다(OAX_COLLECT_ENABLED)")
    if not settings.automates(site_name):
        return _error(409, f"{site_name}는 자동화하지 않는 사이트다(OAX_AUTOMATION_SITES)")
    state = request.app.state
    action = collect_action(state.engine, settings, Site(site_name), state.today)
    return _start_locked(request, f"collect-{site_name}", action)


@router.post("/process")
def process_now(request: Request) -> Response:
    state = request.app.state
    return _start_locked(
        request, "process", process_action(state.engine, state.settings, state.today)
    )


@router.post("/jobs")
async def register(request: Request) -> Response:
    """공고 주소 · 본문으로 손 등록과 같게 넣는다(메일로 받은 공고). 같은 공고면 새로 넣지
    않는다."""
    body = await _json(request)
    url = str(body.get("url", "")).strip()
    text = str(body.get("body", ""))
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        host = ""
    site = SITE_HOSTS.get(host)
    if site is None:
        return _error(400, "위시켓 · 프리모아 공고 주소가 아니다")
    try:
        registration = JobRegistration(site=site, url=url, body=text)
    except InvalidRegistrationError as error:
        return _error(400, str(error))
    result = register_job(request.app.state.engine, registration)
    base = web_base_url(request.app.state.settings)
    return JSONResponse(
        {
            "ok": True,
            "job_id": result.job_id,
            "created": result.is_new,
            "link": f"{base}/jobs/{result.job_id}",
        },
        status_code=201 if result.is_new else 200,
    )


@router.post("/backup")
def backup(request: Request) -> Response:
    """DB를 SQLite 백업 기능으로 복사한다(쓰는 중이어도 일관된 사본). 오래된 것은 지운다."""
    settings: Settings = request.app.state.settings
    target_dir = settings.backup_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"oax-{datetime.now(UTC):%Y%m%d-%H%M%S}.db"
    source = sqlite3.connect(settings.db_path)
    try:
        destination = sqlite3.connect(target)
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()
    target.chmod(0o600)
    kept = _prune(target_dir, settings.backup_keep)
    return JSONResponse(
        {"ok": True, "file": target.name, "bytes": target.stat().st_size, "kept": kept}
    )


def _prune(directory: Path, keep: int) -> int:
    backups = sorted(directory.glob("oax-*.db"), reverse=True)
    for old in backups[max(keep, 1) :]:
        old.unlink(missing_ok=True)
    return min(len(backups), max(keep, 1))


async def _json(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
