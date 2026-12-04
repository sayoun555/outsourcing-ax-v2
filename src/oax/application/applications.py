"""지원 이력(설계 E11 · A-R14 · S1 · S2, ADR-061): 제출 기록과 결과(미팅 · 수주 · 탈락 · 응답 없음).

- 제출 기록은 공고마다 하나다. 이미 있으면 AlreadySubmittedError로 거부한다. 자동 지원이 두 번
  제출하지 않게 하는 마지막 문이다(표의 유일 키가 한 번 더 막는다, S2).
- 제출은 지원 결정(APPLY)을 받은 공고만 기록한다. 결정 때 고른 제안서 · 포트폴리오를 감사 로그에서
  읽어 함께 남긴다(ADR-057).
- 결과는 사람이 기록하고 고칠 수 있다. version으로 낙관적 락을 건다(S1).
- 결과가 "수주"인 제안서는 검색 색인이 열릴 때 함께 맞춰진다(`won_proposal_documents`). 색인은
  DB에서 다시 만들 수 있는 파생 자료라(ADR-049), 결과를 기록하는 화면이 모델을 읽지 않는다.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from oax.application.decisions import BID_CHANGE_ACTION, DECISION_ACTION
from oax.application.inbox import display_title
from oax.application.retrieval import proposal_document
from oax.domain.job import Actor, JobStatus
from oax.infrastructure.db.models import FIRST_VERSION, Application, AuditLogEntry, Job, Proposal
from oax.infrastructure.retrieval.index import SearchDocument

SUBMIT_MODES: Mapping[str, str] = {
    "auto": "자동 제출",
    "manual": "자동 입력 · 직접 제출",
    "self": "사이트에서 직접",
}
RESULTS: Mapping[str, str] = {
    "submitted": "결과 대기",
    "meeting": "미팅",
    "won": "수주",
    "lost": "탈락",
    "no_response": "응답 없음",
}
WON = "won"

SUBMITTED_ACTION = "APPLICATION_SUBMITTED"
RESULT_ACTION = "APPLICATION_RESULT"


class ApplicationRefusedError(ValueError):
    """기록하지 않았다. 메시지는 화면에 보이는 이유다."""


class AlreadySubmittedError(ApplicationRefusedError):
    """이 공고는 이미 제출 기록이 있다(두 번 제출 방지)."""


class ApplicationChangedError(ApplicationRefusedError):
    """화면을 연 뒤 다른 곳에서 기록이 바뀌었다."""


@dataclass(frozen=True)
class ApplyChoice:
    """지원 결정 때 고른 것(결정 감사 로그). 제안서 없이 지원했으면 proposal_id가 비어 있다."""

    proposal_id: int | None
    portfolio_ids: tuple[str, ...]
    bid_price_won: int | None = None
    bid_period_days: int | None = None


def apply_choice(session: Session, job_id: int) -> ApplyChoice | None:
    """가장 최근의 지원 결정. 지원 결정이 없으면 None이다. 결정 뒤에 금액 · 기간을 고쳤으면
    (BID_CHANGE, ADR-162) 가장 늦은 고침의 값을 쓴다."""
    entries = session.scalars(
        select(AuditLogEntry)
        .where(
            AuditLogEntry.job_id == job_id,
            AuditLogEntry.action.in_([DECISION_ACTION, BID_CHANGE_ACTION]),
        )
        .order_by(AuditLogEntry.id.desc())
    )
    changed: dict[str, Any] | None = None
    for entry in entries:
        detail = entry.detail or {}
        if entry.action == BID_CHANGE_ACTION:
            changed = changed or detail
            continue
        if detail.get("decision") == str(JobStatus.APPLY):
            proposal_id = detail.get("proposal_id")
            portfolios = detail.get("portfolio_ids") or []
            bid = changed or detail
            price, period = bid.get("bid_price_won"), bid.get("bid_period_days")
            return ApplyChoice(
                proposal_id if isinstance(proposal_id, int) else None,
                tuple(str(item) for item in portfolios),
                price if isinstance(price, int) else None,
                period if isinstance(period, int) else None,
            )
    return None


def record_submission(
    session: Session,
    job_id: int,
    *,
    mode: str,
    submitted_at: datetime,
    actor: Actor | None = None,
) -> int:
    """제출을 기록하고 지원 이력 id를 돌려준다. 트랜잭션은 부른 쪽이 연다. actor가 없으면 제출
    방식으로 정한다(auto · manual은 파이프라인, self는 사람)."""
    if mode not in SUBMIT_MODES:
        raise ApplicationRefusedError(f"모르는 제출 방식이다: {mode}")
    job = session.get(Job, job_id)
    if job is None:
        raise ApplicationRefusedError(f"공고 #{job_id}가 없다")
    if job.status != JobStatus.APPLY:
        raise ApplicationRefusedError("지원 결정을 받은 공고만 제출을 기록한다")
    if session.scalar(select(Application.id).where(Application.job_id == job_id)) is not None:
        raise AlreadySubmittedError("이미 제출 기록이 있다. 두 번 제출하지 않는다")
    choice = apply_choice(session, job_id) or ApplyChoice(None, ())
    application = Application(
        job_id=job_id,
        proposal_id=choice.proposal_id,
        submit_mode=mode,
        portfolio_ids=list(choice.portfolio_ids),
        submitted_at=submitted_at,
        result="submitted",
        version=FIRST_VERSION,
    )
    session.add(application)
    try:
        session.flush()
    except IntegrityError as error:
        # 같은 때 다른 곳에서 먼저 기록했다. 유일 키가 막았다.
        raise AlreadySubmittedError("이미 제출 기록이 있다. 두 번 제출하지 않는다") from error
    session.add(
        AuditLogEntry(
            job_id=job_id,
            actor=actor or (Actor.PIPELINE if mode in ("auto", "manual") else Actor.HUMAN),
            action=SUBMITTED_ACTION,
            detail={
                "application_id": application.id,
                "mode": mode,
                "proposal_id": choice.proposal_id,
                "portfolio_ids": list(choice.portfolio_ids),
            },
        )
    )
    return application.id


def record_result(
    session: Session,
    application_id: int,
    *,
    version: int,
    result: str,
    memo: str | None,
    recorded_at: datetime,
) -> None:
    if result not in RESULTS:
        raise ApplicationRefusedError(f"모르는 결과다: {result}")
    application = session.get(Application, application_id)
    if application is None:
        raise ApplicationRefusedError(f"지원 이력 #{application_id}가 없다")
    if application.version != version:
        raise ApplicationChangedError("다른 곳에서 기록이 바뀌었다. 새로고침한 뒤 다시 한다")
    previous = application.result
    application.result = result
    application.result_at = recorded_at
    application.memo = (memo or "").strip() or None
    session.add(
        AuditLogEntry(
            job_id=application.job_id,
            actor=Actor.HUMAN,
            action=RESULT_ACTION,
            # 메모는 사람이 쓴 글이라 감사 로그에 넣지 않는다(S9).
            detail={"application_id": application_id, "from": previous, "to": result},
        )
    )


def won_proposal_documents(session: Session) -> list[SearchDocument]:
    """수주한 지원의 제안서들. 검색 색인이 열릴 때 이것과 같게 맞춘다(A-R14)."""
    rows = session.execute(
        select(Proposal.id, Proposal.sentences)
        .join(Application, Application.proposal_id == Proposal.id)
        .where(Application.result == WON)
        .order_by(Proposal.id)
    ).all()
    return [proposal_document(proposal_id, sentences) for proposal_id, sentences in rows]


@dataclass(frozen=True)
class ApplicationRow:
    application: Application
    job_title: str
    site: str


APPLICATIONS_PAGE_SIZE = 20


def load_applications(
    session: Session, *, page: int = 1
) -> tuple[list[ApplicationRow], dict[str, int], int, int]:
    """(한 페이지의 지원 이력(최근 제출부터), 결과별 수, 페이지, 페이지 수)."""
    counts = dict.fromkeys(RESULTS, 0)
    for result, count in session.execute(
        select(Application.result, func.count(Application.id)).group_by(Application.result)
    ):
        counts[result] = count
    total = sum(counts.values())
    page_count = max(1, -(-total // APPLICATIONS_PAGE_SIZE))
    page = min(max(page, 1), page_count)
    rows = session.execute(
        select(Application, Job)
        .join(Job, Job.id == Application.job_id)
        .order_by(Application.submitted_at.desc(), Application.id.desc())
        .offset((page - 1) * APPLICATIONS_PAGE_SIZE)
        .limit(APPLICATIONS_PAGE_SIZE)
    ).all()
    listing = [
        ApplicationRow(application, display_title(job), job.site) for application, job in rows
    ]
    return listing, counts, page, page_count


def result_summary(counts: Mapping[str, int]) -> dict[str, Any]:
    """지원 수 · 미팅 · 수주 · 수주율(결과가 난 것 기준)."""
    total = sum(counts.values())
    decided = counts.get("won", 0) + counts.get("lost", 0) + counts.get("no_response", 0)
    return {
        "total": total,
        "meeting": counts.get("meeting", 0),
        "won": counts.get("won", 0),
        "win_rate": round(counts.get("won", 0) * 100 / decided) if decided else None,
        "decided": decided,
    }
