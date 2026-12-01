"""상단 알림(ADR-110): 초안 · 자동 지원이 끝나거나 실패하면 알리고, 지금 만드는 초안을 보인다.

사용자: "상단에 알림 넣고 초안이 완성되면 알림 오게", "그걸 누르면 초안 작성한 페이지로", "밖에서는
초안 상태를 못보네".

- 알림은 따로 쌓지 않고 기록(audit_log)에서 읽는다: 처리가 DRAFTED로 옮긴 것(초안 완료), 초안
  단계에서 FAILED로 옮긴 것(초안 실패). 기록은 추가만 되므로 id가 곧 순서다.
- 읽음은 사람마다 "마지막으로 본 기록 id" 하나다(`notification_reads`). 처음 보는 사람은 그때까지의
  알림을 모두 읽은 것으로 보고, 그 자리를 그때 저장한다(`start_reading`). 운영 DB로 재 보니 하루치만
  세어도 21개가 한꺼번에 떴다(초안을 여러 번 다시 만든 날). 목록에는 그대로 보인다.
- 자동 지원 한 번(AUTO_APPLY 기록)도 알린다: 제출 · 이미 지원돼 있음 = "지원 완료", 그 밖 = "지원
  실패"(사용자: "지원이 끝나면 알림도 와야 하고", ADR-117). 누르면 공고의 지원 기록 칸(#apply)으로.
- 위시켓에서 읽어 지원 결과를 바꾼 것(APPLICATION_RESULT, pipeline)도 알린다: "미팅 잡힘" ·
  "수주" · "탈락"(ADR-132). 사람이 화면에서 바꾼 결과는 알리지 않는다(자기가 한 일이다).
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from oax.application.applications import RESULT_ACTION
from oax.application.auto_apply import APPLY_ATTEMPT_ACTION, OutcomeKind
from oax.application.inbox import display_title
from oax.domain.job import Actor, JobStatus
from oax.infrastructure.db.models import AuditLogEntry, Job, NotificationRead

LOCAL_READER = "local"
"""Access 이메일이 없을 때(비밀번호 로그인 · 로컬) 함께 쓰는 읽음 자리."""
ITEM_LIMIT = 20
DRAFT_STATUSES = (JobStatus.DRAFT_REQUESTED, JobStatus.AUTO_DRAFT)

KIND_LABELS = {
    "draft_done": "초안 완료",
    "draft_failed": "초안 실패",
    "apply_done": "지원 완료",
    "apply_failed": "지원 실패",
    "result_meeting": "미팅 잡힘",
    "result_won": "수주",
    "result_lost": "탈락",
    "result_changed": "결과 바뀜",
}
APPLIED_OUTCOMES = frozenset({str(OutcomeKind.SUBMITTED), str(OutcomeKind.ALREADY_APPLIED)})


@dataclass(frozen=True)
class NotificationItem:
    id: int
    job_id: int
    title: str
    kind: str
    at: datetime
    """UTC."""
    unread: bool

    @property
    def label(self) -> str:
        return KIND_LABELS[self.kind]

    @property
    def url(self) -> str:
        anchor = "apply" if self.kind.startswith(("apply", "result")) else "proposal"
        return f"/jobs/{self.job_id}#{anchor}"


@dataclass(frozen=True)
class DraftInProgress:
    job_id: int
    title: str
    status: str


@dataclass(frozen=True)
class Notifications:
    unread: int
    latest_id: int
    items: tuple[NotificationItem, ...]
    drafting: tuple[DraftInProgress, ...]


def _events() -> ColumnElement[bool]:
    """알림이 되는 기록: 처리(pipeline)가 초안을 끝냈거나 초안 단계에서 실패한 것, 자동 지원 한 번,
    위시켓에서 읽어 바꾼 지원 결과."""
    done = AuditLogEntry.to_status == JobStatus.DRAFTED
    failed = (AuditLogEntry.to_status == JobStatus.FAILED) & AuditLogEntry.from_status.in_(
        DRAFT_STATUSES
    )
    applied = AuditLogEntry.action == APPLY_ATTEMPT_ACTION
    result = AuditLogEntry.action == RESULT_ACTION
    return (AuditLogEntry.actor == Actor.PIPELINE) & (done | failed | applied | result)


def load_notifications(session: Session, reader: str) -> Notifications:
    last_seen = _last_seen(session, reader)
    rows = session.execute(
        select(AuditLogEntry, Job)
        .join(Job, Job.id == AuditLogEntry.job_id)
        .where(_events(), Job.hidden_at.is_(None))
        .order_by(AuditLogEntry.id.desc())
        .limit(ITEM_LIMIT)
    ).all()
    items = tuple(
        NotificationItem(
            id=entry.id,
            job_id=job.id,
            title=display_title(job),
            kind=_kind(entry),
            at=entry.created_at.replace(tzinfo=UTC),
            unread=entry.id > last_seen,
        )
        for entry, job in rows
    )
    unread = session.scalar(
        select(func.count())
        .select_from(AuditLogEntry)
        .join(Job, Job.id == AuditLogEntry.job_id)
        .where(_events(), Job.hidden_at.is_(None), AuditLogEntry.id > last_seen)
    )
    drafting = tuple(
        DraftInProgress(job.id, display_title(job), job.status)
        for job in session.scalars(
            select(Job)
            .where(Job.status.in_(DRAFT_STATUSES), Job.hidden_at.is_(None))
            .order_by(Job.id)
        )
    )
    return Notifications(
        unread=unread or 0,
        latest_id=items[0].id if items else 0,
        items=items,
        drafting=drafting,
    )


def mark_read(session: Session, reader: str, up_to_id: int, now: datetime) -> None:
    """그 id까지 읽었다고 둔다. 뒤로 가지 않고, 있는 기록보다 크게 두지 않는다."""
    newest = session.scalar(select(func.max(AuditLogEntry.id))) or 0
    target = min(max(up_to_id, 0), newest)
    row = session.get(NotificationRead, reader)
    stamp = now.astimezone(UTC).replace(tzinfo=None)
    if row is None:
        session.add(NotificationRead(reader=reader, last_seen_id=target, updated_at=stamp))
    elif target > row.last_seen_id:
        row.last_seen_id = target
        row.updated_at = stamp


def start_reading(session: Session, reader: str, now: datetime) -> None:
    """처음 보는 사람의 읽음 자리를 지금까지의 알림 끝에 만든다. 이미 있으면 그대로 둔다.

    자리를 만들지 않으면 `_last_seen`이 매번 그때의 마지막 알림을 돌려줘서, 새 알림이 와도
    늘 읽은 것이 되어 종에 숫자가 뜨지 않았다(사용자: "알림이 오면 알림에 표시가 되어야지").
    """
    if session.get(NotificationRead, reader) is not None:
        return
    # 두 탭이 동시에 처음 읽어도 한 줄만 남는다(먼저 넣은 쪽을 둔다).
    session.execute(
        sqlite_insert(NotificationRead)
        .values(
            reader=reader,
            last_seen_id=_last_seen(session, reader),
            updated_at=now.astimezone(UTC).replace(tzinfo=None),
        )
        .on_conflict_do_nothing(index_elements=[NotificationRead.reader])
    )


def _last_seen(session: Session, reader: str) -> int:
    row = session.get(NotificationRead, reader)
    if row is not None:
        return row.last_seen_id
    return session.scalar(select(func.max(AuditLogEntry.id)).where(_events())) or 0


def _kind(entry: AuditLogEntry) -> str:
    if entry.action == RESULT_ACTION:
        kind = f"result_{(entry.detail or {}).get('to')}"
        return kind if kind in KIND_LABELS else "result_changed"
    if entry.action == APPLY_ATTEMPT_ACTION:
        outcome = (entry.detail or {}).get("outcome")
        return "apply_done" if outcome in APPLIED_OUTCOMES else "apply_failed"
    return "draft_done" if entry.to_status == JobStatus.DRAFTED else "draft_failed"
