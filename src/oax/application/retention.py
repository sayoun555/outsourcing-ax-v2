"""오래된 공고 정리(ADR-086): 끝난 지 오래된 공고의 본문 · 첨부 원본을 지워 DB가 계속 커지지
않게 한다.

- 대상: 숨긴 공고, 마감(OVER) · 거절(REJECT) · 정책 거절(POLICY_REJECTED) 공고.
- 기준 시각: 숨긴 공고는 숨긴 시각, 나머지는 마지막 기록(감사 로그) 시각, 기록이 없으면 등록 시각.
  기준 시각에서 `OAX_PURGE_AFTER_DAYS`(기본 60일)가 지나면 정리한다.
- 지원한 공고(APPLY · 지원 이력이 있는 공고)는 정리하지 않는다. 성공 제안서 · 지원 이력이 다시 쓴다.
- 지우는 것: 공고 본문, 첨부 원본과 뽑은 글. 남기는 것: 행, 제목 · 마감일 · 사이트 정보, 요구 ·
  점수 · 제안서, 감사 로그. 행이 남아 같은 공고가 다시 수집돼도 이미 있는 공고로 거른다.
- 정리한 뒤 VACUUM으로 DB 파일 크기를 실제로 줄인다.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Engine, func, or_, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from oax.domain.job import JobStatus
from oax.infrastructure.db.models import Application, Attachment, AuditLogEntry, Job

PURGEABLE_STATUSES = (JobStatus.OVER, JobStatus.REJECT, JobStatus.POLICY_REJECTED)
PURGED_EXTRACTION_NOTE = "오래되어 정리함(ADR-086)"


@dataclass(frozen=True)
class PurgeReport:
    purged_job_ids: tuple[int, ...]
    vacuumed: bool
    """정리한 공고가 있어 VACUUM을 했고 성공했는가. 다른 연결이 쓰고 있으면 다음 번에 한다."""


def purge_old_jobs(engine: Engine, *, now: datetime, after_days: int) -> PurgeReport:
    """기준 시각에서 after_days가 지난 공고를 정리한다. after_days가 0 이하면 하지 않는다."""
    if after_days <= 0:
        return PurgeReport((), False)
    cutoff = now - timedelta(days=after_days)
    with Session(engine) as session, session.begin():
        job_ids = _due_job_ids(session, cutoff)
        for job_id in job_ids:
            _purge(session, job_id, now)
    vacuumed = bool(job_ids) and _vacuum(engine)
    return PurgeReport(tuple(job_ids), vacuumed)


def _due_job_ids(session: Session, cutoff: datetime) -> list[int]:
    last_audit = (
        select(AuditLogEntry.job_id, func.max(AuditLogEntry.created_at).label("at"))
        .group_by(AuditLogEntry.job_id)
        .subquery()
    )
    applied = select(Application.job_id)
    finished_at = func.coalesce(last_audit.c.at, Job.created_at)
    statement = (
        select(Job.id)
        .outerjoin(last_audit, last_audit.c.job_id == Job.id)
        .where(
            Job.purged_at.is_(None),
            Job.status != str(JobStatus.APPLY),
            Job.id.not_in(applied),
            or_(
                Job.hidden_at <= cutoff,
                Job.status.in_([str(s) for s in PURGEABLE_STATUSES]) & (finished_at <= cutoff),
            ),
        )
        .order_by(Job.id)
    )
    return list(session.scalars(statement))


def _purge(session: Session, job_id: int, now: datetime) -> None:
    job = session.get_one(Job, job_id)
    job.body = ""
    job.purged_at = now
    for attachment in session.scalars(select(Attachment).where(Attachment.job_id == job_id)):
        attachment.content = b""
        attachment.extracted_segments = None
        attachment.extraction_error = PURGED_EXTRACTION_NOTE


def _vacuum(engine: Engine) -> bool:
    """지운 자리를 파일에서 돌려준다. 다른 연결이 쓰는 중이면 실패하고 다음 정리 때 다시 한다."""
    try:
        with engine.connect() as connection:
            connection.execution_options(isolation_level="AUTOCOMMIT").execute(text("VACUUM"))
    except OperationalError:
        return False
    return True
