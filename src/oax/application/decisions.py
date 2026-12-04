"""사람의 결재 행동(설계 구성 요소 "웹 결재 화면", A-R10.3 · D14 · D19 · S1 · S2, ADR-057).

초안 요청 · 결정(지원 · 거절 · 보류) · 다시 시도 · 제안서 수정. 모두 부른 쪽이 연 트랜잭션 안에서
돌고, 행동마다 감사 로그 한 건을 남긴다.

- 낙관적 락: 화면이 본 version과 지금 version이 다르면 VersionConflictError다(S1). 저장할 때
  ORM version 검사가 한 번 더 막는다(StaleDataError).
- 연타: 이미 지난 전이는 상태 기계가 거부한다(TransitionNotAllowedError → ActionRefusedError, S2).
- AI 표시(D19 · ADR-013): 제안서가 있는 공고를 지원으로 옮기려면 "AI 초안을 직접 검토 · 수정함"
  확인이 있어야 하고, 확인은 감사 로그에 남는다.
- 감사 로그에는 글을 넣지 않는다. 고친 문장 수 · 고른 포트폴리오 id · 템플릿 이름만 둔다(S9).
"""

from collections import defaultdict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from oax.application.job_records import job_state, store_state
from oax.application.templates import TemplateError, TemplateStore
from oax.domain.job import Actor, JobStatus, TransitionNotAllowedError
from oax.domain.proposal_text import body_text, parse_body, split_sentences
from oax.infrastructure.db.models import Application, AuditLogEntry, Job, Proposal

DRAFT_REQUEST_ACTION = "DRAFT_REQUEST"
DECISION_ACTION = "DECISION"
BID_CHANGE_ACTION = "BID_CHANGE"
"""지원 결정 뒤 지원 금액 · 기간을 고친 기록(ADR-162). 자동 지원은 결정 뒤 가장 늦은 이 기록을
쓴다."""
RETRY_ACTION = "RETRY"
PROPOSAL_EDIT_ACTION = "PROPOSAL_EDIT"
HIDE_ACTION = "HIDE"

DECISIONS = (JobStatus.APPLY, JobStatus.REJECT, JobStatus.PENDING)
MAX_BID_PRICE_WON = 10_000_000_000
"""지원 금액 상한(100억 원). 자릿수 오타가 자동 지원 폼에 들어가지 않게 한다."""
MAX_BID_PERIOD_DAYS = 3_650


class ActionRefusedError(ValueError):
    """행동을 받지 않았다. 메시지는 화면에 그대로 보이는 이유다."""


class VersionConflictError(ActionRefusedError):
    """화면을 연 뒤 다른 곳(파이프라인 · 다른 탭)이 공고나 제안서를 바꿨다."""


@dataclass(frozen=True)
class EditedProposal:
    """화면의 한 칸에서 고친 제안서(ADR-102). 빈 줄이 문단을, 문단의 짧은 첫 줄이 소제목을 나눈다
    (`parse_body`). 문장으로 다시 나눠, 원래 있던 문장과 글이 같은 문장은 종류 · 인용을 이어받는다.
    새 문장은 사람이 쓴 일반 문장(인용 없음)이다."""

    proposal_id: int
    proposal_version: int
    body: str
    """제안서 전체 글(화면에 보인 `body_text` 꼴)."""
    answer_texts: Mapping[str, str]
    """커스텀 질문 field_name → 그 답 글(한 칸)."""


def _job_at(session: Session, job_id: int, version: int) -> Job:
    job = session.get(Job, job_id)
    if job is None:
        raise ActionRefusedError(f"공고 #{job_id}가 없다")
    if job.version != version:
        raise VersionConflictError("다른 곳에서 공고가 바뀌었다. 새로고침한 뒤 다시 한다")
    return job


def _move(
    session: Session, job: Job, target: JobStatus, action: str, detail: dict[str, Any]
) -> None:
    current = JobStatus(job.status)
    try:
        moved = job_state(job).move_to(target, Actor.HUMAN)
    except TransitionNotAllowedError as error:
        raise ActionRefusedError(
            f"지금 상태({current})에서는 할 수 없다. 이미 처리됐을 수 있다"
        ) from error
    store_state(job, moved)
    session.add(
        AuditLogEntry(
            job_id=job.id,
            actor=Actor.HUMAN,
            action=action,
            from_status=current,
            to_status=moved.status,
            detail=detail,
        )
    )


def request_draft(
    session: Session,
    job_id: int,
    *,
    version: int,
    template: str,
    templates: TemplateStore,
    portfolio_ids: Sequence[str] | None = None,
) -> None:
    """초안을 요청한다. 고른 템플릿은 있어야 하고, 파이프라인이 감사 로그에서 읽어 쓴다.
    portfolio_ids가 있으면 사람이 고른 포트폴리오로 쓴다(AI가 고르지 않는다, ADR-130). 빈 목록은
    "붙이지 않는다"이고, None은 "AI가 고른다"이다."""
    job = _job_at(session, job_id, version)
    try:
        templates.read(template)
    except TemplateError as error:
        raise ActionRefusedError(str(error)) from error
    detail: dict[str, object] = {"template": template}
    if portfolio_ids is not None:
        detail["portfolio_ids"] = list(dict.fromkeys(portfolio_ids))
    _move(session, job, JobStatus.DRAFT_REQUESTED, DRAFT_REQUEST_ACTION, detail)


def decide(
    session: Session,
    job_id: int,
    *,
    version: int,
    decision: JobStatus,
    ai_reviewed: bool,
    portfolio_ids: Sequence[str] = (),
    bid_price_won: int | None = None,
    bid_period_days: int | None = None,
    proposal_seen: tuple[int, int] | None = None,
    requires_bid: Callable[[str], bool] | None = None,
) -> None:
    """결정을 기록한다. 지원이면 지원 폼에 넣을 금액(원) · 기간(일)을 함께 받는다. 자동 지원이 이
    값을 쓰고, 사람이 직접 지원하면 비워 둘 수 있다(ADR-063).

    requires_bid(사이트)가 참이면(지원하자마자 자동 지원이 도는 사이트) 금액 · 기간 없이는 지원
    결정을 받지 않는다(ADR-162). 받고 나서 자동 지원이 실패하면 "지원" 상태에서 되돌릴 길이
    없었다."""
    if decision not in DECISIONS:
        raise ActionRefusedError(f"결정은 지원 · 거절 · 보류 가운데 하나다: {decision}")
    job = _job_at(session, job_id, version)
    proposal = _latest_proposal(session, job_id)
    detail: dict[str, Any] = {"decision": str(decision)}
    if decision is JobStatus.APPLY:
        if proposal is not None and not ai_reviewed:
            raise ActionRefusedError(
                '지원하려면 "AI 초안을 직접 검토 · 수정함"을 확인한다(AI 생성물 표시, D19)'
            )
        if proposal is not None and proposal_seen != (proposal.id, proposal.version):
            # 사람이 본(검토한) 제안서와 지금 제안서가 같아야 지원한다(ADR-070).
            raise VersionConflictError(
                "화면을 연 뒤 제안서가 바뀌었다. 새로고침해 지금 제안서를 확인한 뒤 지원한다"
            )
        required = requires_bid is not None and requires_bid(job.site)
        _check_bid(bid_price_won, bid_period_days, required=required)
        detail |= {
            "ai_reviewed": ai_reviewed,
            "proposal_id": proposal.id if proposal else None,
            "portfolio_ids": list(dict.fromkeys(portfolio_ids)),
            "bid_price_won": bid_price_won,
            "bid_period_days": bid_period_days,
        }
    _move(session, job, decision, DECISION_ACTION, detail)


def _check_bid(price: int | None, period: int | None, *, required: bool) -> None:
    if required and (price is None or period is None):
        missing = " · ".join(
            name for name, value in (("지원 금액", price), ("기간", period)) if value is None
        )
        raise ActionRefusedError(
            f"자동 지원은 지원 금액 · 기간이 있어야 한다. {missing}을 적고 다시 누른다(ADR-162)"
        )
    for name, value, upper in (
        ("지원 금액", price, MAX_BID_PRICE_WON),
        ("기간", period, MAX_BID_PERIOD_DAYS),
    ):
        if value is not None and not 0 < value <= upper:
            raise ActionRefusedError(f"{name}은 1~{upper:,}이다: {value:,}")


def change_bid(
    session: Session,
    job_id: int,
    *,
    version: int,
    bid_price_won: int | None,
    bid_period_days: int | None,
) -> None:
    """지원 결정(APPLY) 뒤, 아직 제출하지 않은 공고의 지원 금액 · 기간을 고친다(ADR-162). 사용자:
    "금액 안 적어서 실패했어 그러면 다시 되돌아가서 재지원할수 있어야지". 결정(상태)은 그대로 두고
    고친 값을 기록에 남긴다. 자동 지원은 결정 뒤 가장 늦은 고침을 쓴다(`apply_choice`)."""
    job = _job_at(session, job_id, version)
    if job.status != JobStatus.APPLY:
        raise ActionRefusedError("지원 결정을 받은 공고만 금액 · 기간을 고친다")
    if session.scalar(select(Application.id).where(Application.job_id == job_id)) is not None:
        raise ActionRefusedError("이미 제출 기록이 있다. 금액 · 기간을 고치지 않는다")
    _check_bid(bid_price_won, bid_period_days, required=True)
    session.add(
        AuditLogEntry(
            job_id=job_id,
            actor=Actor.HUMAN,
            action=BID_CHANGE_ACTION,
            detail={"bid_price_won": bid_price_won, "bid_period_days": bid_period_days},
        )
    )


def retry_job(session: Session, job_id: int, *, version: int) -> None:
    """실패한 공고를 실패한 단계로 돌린다. 실패 기록은 남겨 다음 실패에 횟수를 잇는다(ADR-021)."""
    job = _job_at(session, job_id, version)
    current = JobStatus(job.status)
    try:
        retried = job_state(job).retry(Actor.HUMAN)
    except TransitionNotAllowedError as error:
        raise ActionRefusedError("실패한 공고만 다시 시도한다. 이미 처리됐을 수 있다") from error
    store_state(job, retried)
    session.add(
        AuditLogEntry(
            job_id=job_id,
            actor=Actor.HUMAN,
            action=RETRY_ACTION,
            from_status=current,
            to_status=retried.status,
        )
    )


def hide_job(session: Session, job_id: int, *, version: int, now: datetime) -> None:
    """공고를 결재 화면에서 숨긴다(ADR-086). 상태는 그대로 두고 숨긴 시각만 적는다. 숨긴 공고는
    목록 · 처리 · 마감 확인에서 빠지고, 60일(설정) 뒤 본문 · 첨부가 정리된다."""
    job = _job_at(session, job_id, version)
    if job.hidden_at is not None:
        raise ActionRefusedError("이미 숨긴 공고다")
    job.hidden_at = now
    session.add(
        AuditLogEntry(
            job_id=job_id,
            actor=Actor.HUMAN,
            action=HIDE_ACTION,
            detail={"status": job.status},
        )
    )


def edit_proposal(session: Session, job_id: int, edited: EditedProposal) -> None:
    job = session.get(Job, job_id)
    if job is None:
        raise ActionRefusedError(f"공고 #{job_id}가 없다")
    if JobStatus(job.status).is_final:
        raise ActionRefusedError("끝난 공고의 제안서는 고치지 않는다")
    proposal = session.get(Proposal, edited.proposal_id)
    if proposal is None or proposal.job_id != job_id:
        raise ActionRefusedError("이 공고의 제안서가 아니다")
    if proposal.version != edited.proposal_version:
        raise VersionConflictError("다른 곳에서 제안서가 바뀌었다. 새로고침한 뒤 다시 한다")
    body_changed = parse_body(edited.body) != parse_body(body_text(proposal.sentences))
    sentences = (
        _edited_body(proposal.sentences, edited.body)
        if body_changed
        else [dict(s) for s in proposal.sentences]
    )
    if not sentences:
        raise ActionRefusedError("제안서가 모두 비었다. 지우려면 거절한다")
    changed_answers = 0
    answers = []
    for answer in proposal.custom_answers or []:
        original_text = " ".join(str(s["text"]) for s in answer["sentences"])
        text = edited.answer_texts.get(answer["field_name"], original_text)
        answer_sentences = _edited_paragraph(answer["sentences"], text)
        if answer["required"] and not answer_sentences:
            raise ActionRefusedError(f"필수 질문의 답이 비었다: {answer['label']}")
        if answer_sentences != [dict(s) for s in answer["sentences"]]:
            changed_answers += 1
        answers.append({**answer, "sentences": answer_sentences})
    proposal.sentences = sentences
    proposal.custom_answers = answers
    session.add(
        AuditLogEntry(
            job_id=job_id,
            actor=Actor.HUMAN,
            action=PROPOSAL_EDIT_ACTION,
            detail={
                "proposal_id": proposal.id,
                "body_changed": body_changed,
                "changed_answers": changed_answers,
            },
        )
    )


def _edited_body(original: Sequence[Mapping[str, Any]], body: str) -> list[dict[str, Any]]:
    """고친 전체 글을 문단 번호 · 소제목이 붙은 문장 dict들로. 원래 있던 문장과 글이 같은 문장은
    (같은 글이 여러 번이면 차례대로 하나씩) 종류 · 인용을 이어받는다."""
    pool: dict[str, deque[Mapping[str, Any]]] = defaultdict(deque)
    for sentence in original:
        pool[str(sentence["text"])].append(sentence)
    result: list[dict[str, Any]] = []
    for number, (heading, texts) in enumerate(parse_body(body)):
        for index, text in enumerate(texts):
            base = pool[text].popleft() if pool[text] else None
            piece: dict[str, Any] = {
                "text": text,
                "kind": str(base["kind"]) if base else "general",
                "fact_ids": list(base["fact_ids"]) if base else [],
                "paragraph": number,
            }
            if index == 0 and heading:
                piece["heading"] = heading
            result.append(piece)
    return result


def _edited_paragraph(original: Sequence[Mapping[str, Any]], text: str) -> list[dict[str, Any]]:
    """고친 문단 글을 문장 dict들로. 글이 그대로면 원래 문장 그대로다. 바뀌었으면 문장으로 다시
    나누고, 원래 있던 문장과 글이 같은 것만 종류 · 인용을 이어받는다. 새 문장은 사람이 쓴 일반
    문장(general, 인용 없음)이다."""
    text = " ".join(text.split())
    if text == " ".join(str(s["text"]) for s in original):
        return [dict(s) for s in original]
    by_text = {str(s["text"]): s for s in original}
    result = []
    for piece in split_sentences(text):
        base = by_text.get(piece)
        if base is not None:
            result.append(dict(base))
        else:
            result.append({"text": piece, "kind": "general", "fact_ids": []})
    return result


def _latest_proposal(session: Session, job_id: int) -> Proposal | None:
    return session.scalars(
        select(Proposal).where(Proposal.job_id == job_id).order_by(Proposal.id.desc()).limit(1)
    ).first()
