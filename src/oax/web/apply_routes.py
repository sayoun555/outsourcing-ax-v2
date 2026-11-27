"""웹에서 자동 지원 시작(설계 E3, ADR-063 · ADR-076).

지원 결정(APPLY)을 저장하면 자동 지원이 켜져 있을 때 곧바로 시작한다(ADR-037: "승인하면 제출까지
끝난다"). "자동 지원" 단추는 실패 뒤 다시 시작하거나, 켜기 전에 결정한 공고를 시작할 때 쓴다.

시작 확인(설정 · 상태 · 제출 기록 · 금액)은 요청 안에서 바로 해서 거부 이유를 곧바로 보인다.
브라우저 일은 30초~몇 분 걸려서(manual은 사람이 제출할 때까지) 뒤에서 도는 스레드에 맡긴다. 결과는
감사 로그와 지원 이력에 남고, 공고 상세가 진행 중 · 마지막 결과를 보인다.
"""

import contextvars
import threading
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.apply_command import site_refusal
from oax.application.auto_apply import (
    ApplyOutcome,
    ApplyRefusedError,
    OutcomeKind,
    prepare_apply,
    record_attempt,
)
from oax.application.portfolio_catalog import load_catalog
from oax.domain.portfolio import InvalidPortfolioError
from oax.infrastructure.db.models import Job
from oax.infrastructure.run_lock import RunLockedError
from oax.settings import Settings
from oax.web.render import templates

router = APIRouter()


class ApplyJobs:
    """지금 뒤에서 도는 자동 지원과 마지막 알림(프로세스 하나 안에서만)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.running: set[int] = set()
        self.notes: dict[int, str] = {}

    def start(self, job_id: int) -> bool:
        with self._lock:
            if job_id in self.running:
                return False
            self.running.add(job_id)
            self.notes.pop(job_id, None)
            return True

    def note(self, job_id: int, message: str) -> None:
        with self._lock:
            self.notes[job_id] = message

    def finish(self, job_id: int, note: str | None) -> None:
        with self._lock:
            self.running.discard(job_id)
            if note:
                self.notes[job_id] = note


def start_in_thread(work: Callable[[], None]) -> None:
    """뒤에서 돈다. 시작한 요청의 "지금 사용자"(ADR-085)를 물려받게 contextvars를 복사한다."""
    context = contextvars.copy_context()
    threading.Thread(target=context.run, args=(work,), daemon=True).start()


@router.post("/jobs/{job_id}/auto-apply")
def auto_apply(
    request: Request, job_id: int, confirmed_not_submitted: Annotated[bool, Form()] = False
) -> Response:
    refusal = start_auto_apply(request, job_id, confirmed_not_submitted=confirmed_not_submitted)
    if refusal is not None:
        return templates.TemplateResponse(
            request, "error.html", {"message": refusal}, status_code=409
        )
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


def start_auto_apply(
    request: Request, job_id: int, *, confirmed_not_submitted: bool = False
) -> str | None:
    """시작 확인을 하고 브라우저 일을 뒤에서 시작한다. 시작하지 않았으면 그 이유를 돌려준다."""
    settings: Settings = request.app.state.settings
    engine = request.app.state.engine
    jobs: ApplyJobs = request.app.state.apply_jobs
    try:
        with Session(engine) as session:
            prepare_apply(
                session,
                job_id,
                enabled=settings.apply_enabled,
                catalog=load_catalog(settings.portfolios_path),
                confirmed_not_submitted=confirmed_not_submitted,
            )
            site = session.get_one(Job, job_id).site
        if not settings.automates(site):
            raise ApplyRefusedError(site_refusal(site))
    except (ApplyRefusedError, InvalidPortfolioError) as error:
        return str(error)
    if not jobs.start(job_id):
        return None  # 이미 돌고 있다
    runner = request.app.state.apply_runner

    def work() -> None:
        note = None
        try:
            runner(engine, settings, job_id, confirmed_not_submitted=confirmed_not_submitted)
        except (ApplyRefusedError, RunLockedError) as error:
            # 브라우저 일을 시작하기 전이다(잠금을 10분 기다려도 못 쥠 · 확인에서 막힘). 기록으로
            # 남겨 종 알림 · 지원 중 탭 · 다른 웹(블루 · 그린)에서도 보이게 한다(ADR-119).
            note = str(error)
            record_not_started(engine, job_id, note, settings.apply_submit_mode)
        except Exception as error:
            # 결과는 감사 로그에 남지 않았을 수 있다. 종류만 알린다(글이 들 수 있다).
            note = f"자동 지원 중 예상하지 못한 오류({type(error).__name__})"
        finally:
            jobs.finish(job_id, note)

    request.app.state.start_background(work)
    return None


def record_not_started(engine: Engine, job_id: int, reason: str, mode: str) -> None:
    """자동 지원을 시작하지 못한 이유를 자동 지원 기록(실패, 누르지 않음)으로 남긴다."""
    outcome = ApplyOutcome(OutcomeKind.FAILED, f"자동 지원을 시작하지 못했다: {reason}")
    with Session(engine) as session, session.begin():
        record_attempt(session, job_id, outcome, mode=mode)
