"""마감 확인(설계 E7 · A-R1.3, ADR-055): 열려 있는 수집 공고의 상세를 다시 열어, 사이트에서 일찍
마감 · 삭제된 공고를 OVER로 옮긴다.

마감일이 지난 공고는 파이프라인이 날짜로 옮긴다(ADR-053). 이 확인은 마감일 전에 사이트가 먼저 닫은
공고를 찾는다(v1 routers/projects.py의 check_closed_projects_job, 최대 50건).

- 대상: 그 사이트에서 수집했고(source_meta 있음) 끝나지 않은 공고, 최근 30일 안에 들어온 것, 오래된
  것부터 실행당 50건.
- 사이트가 404 · 410으로 답하면 삭제된 공고다. 페이지를 못 열거나 점검 · 과부하(5xx · 429) · 알 수
  없는 오류 화면이면 그 공고만 건너뛴다(다음 실행에 다시 본다, ADR-072). 로그인 실패는 확인 전체를
  멈춘다.
- 옮길 때 그사이 다른 곳이 바꿨으면(version 충돌) 건너뛴다.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from oax.application.job_records import job_state, store_state
from oax.domain.job import Actor, JobStatus
from oax.infrastructure.collectors.base import (
    ListingPageError,
    PageFetchError,
    PageGoneError,
    SitePages,
    SiteParser,
)
from oax.infrastructure.db.models import AuditLogEntry, Job

MAX_CHECKS_PER_RUN = 50
RECENT_DAYS = 30
SITE_CLOSED_ACTION = "SITE_CLOSED"


@dataclass
class ClosedCheckReport:
    checked: int = 0
    closed: list[int] = field(default_factory=list)
    reasons: dict[int, str] = field(default_factory=dict)
    """옮긴 공고 → 마감 이유(n8n 사건에 쓴다)."""
    skipped: list[tuple[int, str]] = field(default_factory=list)
    """(공고, 이유): 페이지를 못 열었거나 저장 직전에 바뀐 공고."""


def check_closed(
    engine: Engine,
    parser: SiteParser,
    pages: SitePages,
    *,
    today: date,
    limit: int = MAX_CHECKS_PER_RUN,
) -> ClosedCheckReport:
    report = ClosedCheckReport()
    for job_id, url in _open_jobs(engine, parser, today, limit):
        try:
            reason = parser.closed_reason(pages.detail_page(url), today=today)
        except PageGoneError:
            # 사이트가 404 · 410으로 답했다. 점검 · 과부하(5xx · 429)는 PageFetchError라 건너뛴다.
            reason = "삭제된 공고"
        except (PageFetchError, ListingPageError) as error:
            report.skipped.append((job_id, str(error)))
            continue
        report.checked += 1
        if reason is None:
            continue
        if _close(engine, job_id, reason):
            report.closed.append(job_id)
            report.reasons[job_id] = reason
        else:
            report.skipped.append((job_id, "다른 곳에서 바뀜"))
    return report


def _open_jobs(
    engine: Engine, parser: SiteParser, today: date, limit: int
) -> list[tuple[int, str]]:
    finals = [str(status) for status in JobStatus if status.is_final]
    since = datetime.combine(today - timedelta(days=RECENT_DAYS), time.min)
    with Session(engine) as session:
        rows = session.execute(
            select(Job.id, Job.url)
            .where(
                Job.site == str(parser.site),
                Job.source_meta.is_not(None),
                Job.url.is_not(None),
                Job.status.not_in(finals),
                Job.created_at >= since,
                Job.hidden_at.is_(None),
            )
            .order_by(Job.id)
            .limit(limit)
        ).all()
    return [(job_id, url) for job_id, url in rows if url is not None]


def _close(engine: Engine, job_id: int, reason: str) -> bool:
    try:
        with Session(engine) as session, session.begin():
            job = session.get_one(Job, job_id)
            current = JobStatus(job.status)
            if current.is_final:
                return False
            store_state(job, job_state(job).move_to(JobStatus.OVER, Actor.PIPELINE))
            session.add(
                AuditLogEntry(
                    job_id=job_id,
                    actor=Actor.PIPELINE,
                    action=SITE_CLOSED_ACTION,
                    from_status=current,
                    to_status=JobStatus.OVER,
                    detail={"reason": reason},
                )
            )
    except StaleDataError:
        return False
    return True
