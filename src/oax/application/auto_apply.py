"""자동 지원(설계 E3 · A-R22 · S2 · S3 · S9, ADR-037 · ADR-063): 결재받은 공고의 지원 폼을 채우고
제출 방식(submit_mode)에 따라 제출한다.

순서
1. 확인(DB): 설정이 켜져 있다 · 공고가 지원 결정(APPLY)을 받았다 · 제출 기록이 없다 · 지원 금액과
   기간이 결정에 있다. 하나라도 아니면 ApplyRefusedError이고 브라우저를 열지 않는다.
2. 폼 값 만들기: 결정 때 고른 제안서 · 포트폴리오 · 커스텀 답변. 고른 포트폴리오에 그 사이트
   번호가 없으면 빼고 내지 않고 거부한다. 프리모아 금액은 만 원 단위여야 한다(ADR-072).
3. 사이트 지원기(브라우저, 트랜잭션 밖)가 채우고 제출한다. manual이면 제출 버튼을 누르지 않고 사람이
   누르기를 기다린다.
4. 결과 기록: 감사 로그(결과 · 이유 · 스크린샷 경로 · 제출 버튼을 눌렀는가)를 먼저 따로 남기고, 제출
   됐으면 지원 이력(제출 방식 auto · manual), 사이트에 이미 지원돼 있으면 지원 이력(self)을 남긴다.
   지원기가 예외로 끝나도 실패로 남긴다(누른 뒤일 수 있어 "누름"으로 본다, ADR-072).

제출 단계의 실패는 다시 시도하지 않는다. 두 번 제출될 수 있기 때문이다(S3). 사람이 결과 화면을
보고 다시 누르거나 직접 지원한다.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.applications import apply_choice, record_submission
from oax.application.collect import utc_now
from oax.domain.job import Actor, JobStatus, Site
from oax.domain.portfolio import Portfolio, PortfolioCatalog
from oax.domain.proposal_text import body_text
from oax.domain.text import collapse_whitespace, contains_contact, contains_url
from oax.infrastructure.db.models import Application, AuditLogEntry, Job, Proposal

FREEMOA_PRICE_UNIT_WON = 10_000
"""프리모아 금액 칸은 만 원 단위다. 나누어떨어지지 않는 금액을 말없이 버림하지 않는다."""

APPLY_ATTEMPT_ACTION = "AUTO_APPLY"
"""감사 로그: 자동 지원 한 번의 결과(제출 · 이미 지원됨 · 미제출 · 실패)."""


class ApplyRefusedError(ValueError):
    """자동 지원을 시작하지 않았다. 메시지는 사람에게 보이는 이유다."""


@dataclass(frozen=True)
class ApplyForm:
    """지원 폼에 넣는 값. 글은 사이트가 받는 글자(BMP)만 남긴다."""

    job_url: str
    price_won: int
    period_days: int
    body: str
    custom_answers: Mapping[str, str] = field(default_factory=dict)
    """지원 폼 입력란 이름(field_name) → 답."""
    portfolio_numbers: tuple[str, ...] = ()
    has_related_experience: bool = False
    """비슷한 경험이 있는가(프리모아 필수 칸). 제안서에 경력 주장(claim)이 있거나 포트폴리오를
    골랐으면 참이다."""
    portfolio_description: str = ""
    """위시켓 "관련 포트폴리오 설명" 칸(2,000자). 포트폴리오마다 "이름: 이 공고에 맞는 이유"
    (ADR-117). 비어 있으면 넣지 않는다."""


class OutcomeKind(StrEnum):
    SUBMITTED = "submitted"
    ALREADY_APPLIED = "already_applied"
    NOT_SUBMITTED = "not_submitted"
    """manual: 사람이 기다리는 시간 안에 제출하지 않았다."""
    FAILED = "failed"


@dataclass(frozen=True)
class ApplyOutcome:
    kind: OutcomeKind
    reason: str | None = None
    screenshot: Path | None = None
    submit_clicked: bool = False
    """제출 버튼을 누른 뒤의 결과인가. 누른 뒤 실패면 사이트가 받았는지 모른다(ADR-070)."""


class SiteApplier(Protocol):
    def apply(self, form: ApplyForm, *, submit: bool) -> ApplyOutcome:
        """폼을 채운다. submit이면 제출까지, 아니면 사람이 제출하기를 기다린다."""
        ...


def strip_non_bmp(text: str) -> str:
    """사이트 폼이 받지 않는 4바이트 글자(이모지 등)를 뺀다(v1 filter_bmp_only)."""
    return "".join(character for character in text if ord(character) <= 0xFFFF)


def prepare_apply(
    session: Session,
    job_id: int,
    *,
    enabled: bool,
    catalog: PortfolioCatalog,
    confirmed_not_submitted: bool = False,
) -> ApplyForm:
    if not enabled:
        raise ApplyRefusedError(
            "자동 지원이 꺼져 있다(OAX_APPLY_ENABLED=false). "
            "약관을 확인하고 비밀번호를 바꾼 뒤 켠다"
        )
    job = session.get(Job, job_id)
    if job is None:
        raise ApplyRefusedError(f"공고 #{job_id}가 없다")
    if job.status != JobStatus.APPLY:
        raise ApplyRefusedError("지원 결정(결재)을 받은 공고만 자동 지원한다")
    if job.url is None:
        raise ApplyRefusedError("공고 주소가 없어 지원 폼을 열 수 없다")
    if session.scalar(select(Application.id).where(Application.job_id == job_id)) is not None:
        raise ApplyRefusedError("이미 제출 기록이 있다. 두 번 제출하지 않는다")
    if not confirmed_not_submitted and clicked_then_failed(session, job_id):
        raise ApplyRefusedError(
            "지난 자동 지원이 제출 버튼을 누른 뒤 실패했다(사이트가 받았는지 모른다). 사이트에서 "
            "지원 여부를 확인하고, 지원됐으면 '사이트에서 직접 지원했음'을, 안 됐으면 "
            "'지원 안 됨 확인'을 체크해 다시 시작한다"
        )
    choice = apply_choice(session, job_id)
    if choice is None or choice.bid_price_won is None or choice.bid_period_days is None:
        raise ApplyRefusedError("지원 결정에 지원 금액 · 기간이 없다. 결재 화면에서 다시 정한다")
    if choice.proposal_id is None:
        raise ApplyRefusedError("제안서 없이 결정한 공고다. 사이트에서 직접 지원한다")
    proposal = session.get_one(Proposal, choice.proposal_id)
    site = Site(job.site)
    if site is Site.FREEMOA and (
        choice.bid_price_won < FREEMOA_PRICE_UNIT_WON
        or choice.bid_price_won % FREEMOA_PRICE_UNIT_WON
    ):
        raise ApplyRefusedError(
            "프리모아는 금액을 만 원 단위로 받는다. 결재 화면에서 만 원 단위로 다시 정한다"
        )
    empty = [
        answer["label"]
        for answer in proposal.custom_answers or []
        if answer.get("required") and not answer.get("sentences")
    ]
    if empty:
        raise ApplyRefusedError(
            f"필수 질문의 답이 비어 있다({len(empty)}개). 결재 화면의 제안서 아래에서 쓰고 저장한다"
        )
    by_id = {portfolio.id: portfolio for portfolio in catalog.portfolios}
    numbers = tuple(
        number
        for portfolio_id in choice.portfolio_ids
        if (portfolio := by_id.get(portfolio_id)) is not None
        and (number := portfolio.site_numbers.get(site)) is not None
    )
    missing = len(choice.portfolio_ids) - len(numbers)
    if missing:
        raise ApplyRefusedError(
            f"고른 포트폴리오 {missing}개에 {site} 번호가 없다. `oax portfolio`로 번호를 넣거나 "
            "결재 화면에서 빼고 다시 정한다"
        )
    return ApplyForm(
        job_url=job.url,
        price_won=choice.bid_price_won,
        period_days=choice.bid_period_days,
        # 문단(소제목 줄 + 문장들)을 빈 줄로 나눈 글로 낸다(ADR-102).
        body=strip_non_bmp(body_text(proposal.sentences)),
        custom_answers={
            answer["field_name"]: strip_non_bmp(" ".join(s["text"] for s in answer["sentences"]))
            for answer in proposal.custom_answers or []
        },
        portfolio_numbers=numbers,
        has_related_experience=bool(numbers)
        or any(sentence.get("kind") == "claim" for sentence in proposal.sentences),
        portfolio_description=strip_non_bmp(
            portfolio_description(
                [by_id[portfolio_id] for portfolio_id in choice.portfolio_ids],
                proposal.portfolio_choice or [],
            )
        ),
    )


MAX_PORTFOLIO_DESCRIPTION_CHARS = 2_000
"""위시켓 "관련 포트폴리오 설명" 칸의 상한(maxlength)."""


def portfolio_description(
    portfolios: Sequence[Portfolio], ai_choice: Sequence[Mapping[str, Any]]
) -> str:
    """고른 포트폴리오마다 "이름: 이 공고에 맞는 이유". 이유는 AI가 고를 때 쓴 것(공고 화면의
    포트폴리오 칸에 보이는 글, ADR-101)이고, 사람이 바꿔 골라 이유가 없으면 포트폴리오 설명을
    쓴다. 웹 주소 · 연락처가 든 글은 넣지 않는다(사이트가 막는다). 상한을 넘는 항목은 뺀다."""
    reasons = {
        str(item.get("portfolio_id")): str(item.get("reason") or "")
        for item in ai_choice
        if isinstance(item, Mapping)
    }
    blocks: list[str] = []
    for portfolio in portfolios:
        candidates = (reasons.get(portfolio.id, ""), portfolio.summary or "")
        text = next(
            (
                collapse_whitespace(candidate)
                for candidate in candidates
                if candidate.strip()
                and not contains_url(candidate)
                and not contains_contact(candidate)
            ),
            "",
        )
        if not text:
            continue
        block = f"{portfolio.title}: {text}"
        if len("\n\n".join([*blocks, block])) > MAX_PORTFOLIO_DESCRIPTION_CHARS:
            break
        blocks.append(block)
    return "\n\n".join(blocks)


def clicked_then_failed(session: Session, job_id: int) -> bool:
    """마지막 자동 지원이 제출 버튼을 누른 뒤 실패했는가."""
    entry = session.scalars(
        select(AuditLogEntry)
        .where(AuditLogEntry.job_id == job_id, AuditLogEntry.action == APPLY_ATTEMPT_ACTION)
        .order_by(AuditLogEntry.id.desc())
        .limit(1)
    ).first()
    detail = (entry.detail or {}) if entry else {}
    return detail.get("outcome") == str(OutcomeKind.FAILED) and bool(detail.get("submit_clicked"))


def record_attempt(session: Session, job_id: int, outcome: ApplyOutcome, *, mode: str) -> None:
    """자동 지원 한 번의 결과를 감사 로그에 남긴다. 지원 이력과 따로 남겨, 지원 이력 기록이 거부돼도
    (그사이 웹에서 기록함) "눌렀다"는 기록은 남는다(ADR-072)."""
    session.add(
        AuditLogEntry(
            job_id=job_id,
            actor=Actor.PIPELINE,
            action=APPLY_ATTEMPT_ACTION,
            detail={
                "outcome": str(outcome.kind),
                "mode": mode,
                "reason": outcome.reason,
                "screenshot": str(outcome.screenshot) if outcome.screenshot else None,
                "submit_clicked": outcome.submit_clicked,
            },
        )
    )


def record_result(
    session: Session, job_id: int, outcome: ApplyOutcome, *, mode: str, now: datetime
) -> int | None:
    """제출 · 이미 지원됨이면 지원 이력을 남기고 그 id를 돌려준다. 사이트에서 찾은 이미 지원은
    파이프라인이 찾은 것이라 주체를 파이프라인으로 적는다."""
    if outcome.kind is OutcomeKind.SUBMITTED:
        return record_submission(session, job_id, mode=mode, submitted_at=now)
    if outcome.kind is OutcomeKind.ALREADY_APPLIED:
        return record_submission(
            session, job_id, mode="self", submitted_at=now, actor=Actor.PIPELINE
        )
    return None


def run_auto_apply(
    engine: Engine,
    job_id: int,
    applier: SiteApplier,
    *,
    enabled: bool,
    mode: str,
    catalog: PortfolioCatalog,
    now: datetime | None = None,
    confirmed_not_submitted: bool = False,
) -> ApplyOutcome:
    """확인 → 채우기 · 제출 → 기록. 확인에서 막히면 ApplyRefusedError(브라우저를 쓰지 않음).
    now가 없으면 지원기가 끝난 때를 제출 시각으로 쓴다."""
    with Session(engine) as session:
        form = prepare_apply(
            session,
            job_id,
            enabled=enabled,
            catalog=catalog,
            confirmed_not_submitted=confirmed_not_submitted,
        )
    try:
        outcome = applier.apply(form, submit=mode == "auto")
    except Exception as error:
        # 창이 닫히거나 브라우저가 죽었다. 어디서 멈췄는지 몰라 "누른 뒤"로 남겨, 사람이 사이트를
        # 확인하기 전에는 다시 돌지 않게 한다(ADR-070 · ADR-072).
        outcome = ApplyOutcome(
            OutcomeKind.FAILED, f"지원기 오류({type(error).__name__})", submit_clicked=True
        )
    with Session(engine) as session, session.begin():
        record_attempt(session, job_id, outcome, mode=mode)
    with Session(engine) as session, session.begin():
        record_result(session, job_id, outcome, mode=mode, now=now or utc_now())
    return outcome
