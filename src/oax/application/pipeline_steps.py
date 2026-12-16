"""파이프라인 단계(ADR-053): 상태마다 도는 일 하나와, 그 결과를 저장하는 함수.

단계의 일(`work`)은 트랜잭션 밖에서 LLM을 부르거나 첨부를 읽고, 저장 함수를 돌려준다. 저장 함수는
러너(`oax.application.pipeline`)가 연 짧은 트랜잭션 안에서 결과를 넣고 다음 상태를 돌려준다.
"""

import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.custom_questions import (
    AnswerInput,
    CustomAnswer,
    draft_custom_answers,
    questions_of,
)
from oax.application.decisions import DRAFT_REQUEST_ACTION
from oax.application.extract import (
    AttachmentText,
    JobText,
    extract_requirements,
    record_extraction,
)
from oax.application.fit_baseline import EmptyProfileError, record_baseline_fit, score_like_v1
from oax.application.policy import apply_policy_decision
from oax.application.portfolio_choice import (
    ChoiceInput,
    ChoiceRequirement,
    ChosenPortfolio,
    choose_portfolios,
    facts_within,
    open_for_posting,
    own_fact_ids,
    person_choice,
    posting_text,
    record_choice_audit,
)
from oax.application.portfolio_pick import load_fit_requirements
from oax.application.proposal import (
    ProposalInput,
    ProposalRequirement,
    draft_proposal,
    gather_evidence,
    record_proposal,
    search_query,
)
from oax.application.style_examples import style_examples
from oax.application.summary import (
    SummaryInput,
    SummaryRequirement,
    record_summary,
    record_summary_failure,
    summarize,
)
from oax.application.templates import TemplateError, TemplateStore
from oax.domain.cited_text import CitationRejectedError
from oax.domain.facts import FactGraph
from oax.domain.fit import FitMethod, OntologyFit, fit_by_ontology
from oax.domain.job import Actor, JobStatus
from oax.domain.ontology import Ontology
from oax.domain.policy import PolicyConfig, classify
from oax.domain.portfolio import PortfolioCatalog
from oax.domain.portfolio_pick import PortfolioPick, pick_portfolios
from oax.domain.registration import AttachmentFormat, InvalidRegistrationError
from oax.domain.requirement import RequirementKind
from oax.domain.summary import SummaryRejectedError
from oax.infrastructure.db.models import Attachment, AuditLogEntry, FitResult, Job, Requirement
from oax.infrastructure.llm.adapter import (
    LlmAdapter,
    LlmCallError,
    LlmRequest,
    LlmTimeoutError,
    LlmUnavailableError,
    StructuredOutput,
)
from oax.infrastructure.parsing.extraction import (
    AttachmentExtractionError,
    PageLocation,
    ParagraphLocation,
    TextSegment,
)
from oax.infrastructure.parsing.hwp import extract_hwp_text
from oax.infrastructure.parsing.hwpx import extract_hwpx_text
from oax.infrastructure.parsing.pdf import extract_pdf_text
from oax.infrastructure.retrieval.index import SearchHit

BASELINE_SKIPPED_ACTION = "BASELINE_SKIPPED"

_EXTRACTORS: dict[AttachmentFormat, Callable[[bytes], tuple[TextSegment, ...]]] = {
    AttachmentFormat.PDF: extract_pdf_text,
    AttachmentFormat.HWP: extract_hwp_text,
    AttachmentFormat.HWPX: extract_hwpx_text,
}

StepFailure = (
    LlmCallError,
    CitationRejectedError,
    TemplateError,
)
"""처리 단계를 실패로 만드는 예외. 메시지는 공고 글이 없는 이유다(각 모듈이 그렇게 만든다)."""


# 실행 맥락


@dataclass(frozen=True)
class PipelineContext:
    adapter: LlmAdapter
    facts: FactGraph
    ontology: Ontology
    policy: PolicyConfig
    catalog: PortfolioCatalog
    templates: TemplateStore
    default_template: str
    search: Callable[[str], Sequence[SearchHit]]
    """제안서 근거 검색. 실제는 검색 색인(ADR-049), 시험은 가짜다."""
    today: date
    always_facts: tuple[str, ...] = ()
    """공고와 상관없이 제안서 근거에 늘 넣는 사실 id(팀 구성 등, ADR-102)."""
    style_examples_dir: Path | None = None
    """제안서 말투 본보기 글이 있는 폴더(ADR-122). 사람이 고친 초안은 DB에서 따로 읽는다."""


class LlmBudget:
    """LLM 호출을 세는 어댑터. 상한을 넘겨 부르면 막는다.

    여러 공고를 함께 돌릴 때(ADR-096)는 단계마다 필요한 수를 먼저 잡아 두고(`reserve`) 그 안에서
    부른다. 그래서 두 공고가 같은 남은 수를 보고 함께 들어가 상한을 넘기는 일이 없다."""

    def __init__(self, adapter: LlmAdapter, limit: int) -> None:
        self._adapter = adapter
        self.limit = limit
        self.used = 0
        self._held = 0
        self._lock = threading.Lock()

    @property
    def remaining(self) -> int:
        return self.limit - self.used - self._held

    def run(self, request: LlmRequest) -> StructuredOutput:
        self._spend_free()
        return self._adapter.run(request)

    def reserve(self, calls: int) -> "ReservedCalls | None":
        """호출 calls번을 잡아 둔다. 남은 수가 모자라면 None이다."""
        with self._lock:
            if calls > self.limit - self.used - self._held:
                return None
            self._held += calls
        return ReservedCalls(self, calls)

    def _spend_free(self) -> None:
        with self._lock:
            if self.used + self._held >= self.limit:
                raise LlmCallError(f"실행 한 번의 LLM 호출 상한({self.limit})에 닿았다")
            self.used += 1

    def _spend_held(self) -> None:
        with self._lock:
            self._held -= 1
            self.used += 1

    def _release(self, calls: int) -> None:
        with self._lock:
            self._held -= calls


class ReservedCalls(LlmBudget):
    """단계 하나가 잡아 둔 호출. 잡은 수를 넘기면 남은 공용 수에서 더 쓴다(예전과 같은 상한).
    끝나면(`close`) 쓰지 않은 수를 돌려준다."""

    def __init__(self, budget: LlmBudget, calls: int) -> None:
        super().__init__(budget._adapter, calls)
        self._budget = budget
        self._closed = False

    def run(self, request: LlmRequest) -> StructuredOutput:
        with self._lock:
            held = not self._closed and self.used < self.limit
            self.used += 1
        if held:
            self._budget._spend_held()
        else:
            self._budget._spend_free()
        return self._budget._adapter.run(request)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            unused = max(0, self.limit - self.used)
        self._budget._release(unused)


@dataclass(frozen=True)
class Step:
    llm_calls: Callable[[Job, PipelineContext], int]
    work: Callable[[Engine, int, PipelineContext, LlmBudget], Callable[[Session, Job], JobStatus]]
    """일을 하고(트랜잭션 밖), 저장 함수를 돌려준다. 저장 함수는 결과를 넣고 다음 상태를
    돌려준다."""


# 단계: NEW → PARSED(첨부 추출)


def _parse_work(
    engine: Engine, job_id: int, context: PipelineContext, budget: LlmBudget
) -> Callable[[Session, Job], JobStatus]:
    with Session(engine) as session:
        pending = [
            (attachment.id, attachment.filename, attachment.content)
            for attachment in session.scalars(
                select(Attachment).where(
                    Attachment.job_id == job_id,
                    Attachment.extracted_segments.is_(None),
                    Attachment.extraction_error.is_(None),
                )
            )
        ]
    outcomes = [
        (attachment_id, _extract(filename, content)) for attachment_id, filename, content in pending
    ]

    def save(session: Session, job: Job) -> JobStatus:
        for attachment_id, (segments, error) in outcomes:
            attachment = session.get_one(Attachment, attachment_id)
            attachment.extracted_segments = segments
            attachment.extraction_error = error
        return JobStatus.PARSED

    return save


def _extract(filename: str, content: bytes) -> tuple[list[dict[str, object]] | None, str | None]:
    """(조각, 실패 이유) 가운데 하나. 첨부 하나가 실패해도 공고는 본문으로 계속 간다."""
    try:
        extractor = _EXTRACTORS[AttachmentFormat.of_filename(filename)]
        segments = extractor(content)
    except AttachmentExtractionError as error:
        return None, str(error)
    except InvalidRegistrationError:
        return None, "추출 실패: 받지 않는 형식"
    return [{"text": segment.text, **asdict(segment.location)} for segment in segments], None


def segment_from(item: dict[str, object]) -> TextSegment:
    location: PageLocation | ParagraphLocation
    if "page" in item:
        location = PageLocation(int(str(item["page"])))
    else:
        location = ParagraphLocation(int(str(item["section"])), int(str(item["paragraph"])))
    return TextSegment(str(item["text"]), location)


# 단계: PARSED → EXTRACTED(요구 추출 · 요약)


def _extract_work(
    engine: Engine, job_id: int, context: PipelineContext, budget: LlmBudget
) -> Callable[[Session, Job], JobStatus]:
    with Session(engine) as session:
        job = session.get_one(Job, job_id)
        attachments = session.scalars(
            select(Attachment).where(
                Attachment.job_id == job_id, Attachment.extracted_segments.is_not(None)
            )
        ).all()
        job_text = JobText(
            job.body,
            tuple(
                AttachmentText(a.id, tuple(segment_from(s) for s in a.extracted_segments or []))
                for a in attachments
            ),
        )
        title, meta = job.title, dict(job.source_meta or {})
    extraction = extract_requirements(budget, job_text)
    summary_input = SummaryInput(
        title=title,
        body=job_text.body,
        requirements=tuple(
            SummaryRequirement(r.claim.kind, r.claim.value, r.claim.evidence_quote)
            for r in extraction.confirmed
        ),
        site_values=tuple(
            value
            for key in ("price_text", "period_text")
            if isinstance(value := meta.get(key), str)
        ),
    )
    try:
        summary = summarize(budget, summary_input)
        summary_failure = None
    except (LlmUnavailableError, LlmTimeoutError):
        # AI를 못 쓴 것은 요약을 빼고 넘어갈 일이 아니다. 단계를 멈추고 나중에 요약까지
        # 한다(ADR-096).
        raise
    except (LlmCallError, SummaryRejectedError) as error:
        summary, summary_failure = None, str(error)

    def save(session: Session, job: Job) -> JobStatus:
        record_extraction(session, job.id, extraction)
        if summary is not None:
            record_summary(session, job.id, summary)
        else:
            record_summary_failure(session, job.id, summary_failure or "요약 실패")
        return JobStatus.EXTRACTED

    return save


# 단계: EXTRACTED → SCORED(적합도 두 방식)


def _score_calls(job: Job, context: PipelineContext) -> int:
    return 1 if context.facts.reviewed_facts else 0


def _score_work(
    engine: Engine, job_id: int, context: PipelineContext, budget: LlmBudget
) -> Callable[[Session, Job], JobStatus]:
    with Session(engine) as session:
        fit = fit_by_ontology(
            load_fit_requirements(session, job_id), context.ontology, context.facts
        )
        body = session.get_one(Job, job_id).body
    baseline = None
    baseline_note: dict[str, object] | None = None
    try:
        baseline = score_like_v1(budget, context.facts, body)
    except EmptyProfileError as error:
        baseline_note = {"reason": str(error)}
    except (LlmUnavailableError, LlmTimeoutError):
        raise
    except LlmCallError as error:
        baseline_note = {"reason": str(error)}

    def save(session: Session, job: Job) -> JobStatus:
        session.add(
            FitResult(
                job_id=job.id,
                method=FitMethod.ONTOLOGY,
                score=fit.score,
                evidence_paths=fit.evidence_paths_json(),
            )
        )
        if baseline is not None:
            record_baseline_fit(session, job.id, baseline)
        else:
            session.add(
                AuditLogEntry(
                    job_id=job.id,
                    actor=Actor.PIPELINE,
                    action=BASELINE_SKIPPED_ACTION,
                    detail=baseline_note,
                )
            )
        return JobStatus.SCORED

    return save


# 단계: SCORED → 정책 분류


def _policy_work(
    engine: Engine, job_id: int, context: PipelineContext, budget: LlmBudget
) -> Callable[[Session, Job], JobStatus]:
    with Session(engine) as session:
        requirements = load_fit_requirements(session, job_id)
        job = session.get_one(Job, job_id)
        deadline = job.deadline
        # 예산은 LLM이 고쳐 쓴 값이 아니라 원문에 있다고 확인한 근거 인용에서 읽는다(ADR-071).
        budget_quotes = list(
            session.scalars(
                select(Requirement.evidence_quote)
                .where(
                    Requirement.job_id == job_id,
                    Requirement.kind == str(RequirementKind.BUDGET),
                )
                .order_by(Requirement.id)
            )
        )
        title = job.title or ""
    fit = fit_by_ontology(requirements, context.ontology, context.facts)
    decision = classify(
        context.policy,
        budget_values=budget_quotes,
        ontology_fit=fit,
        deadline=deadline,
        today=context.today,
        # 저희 분야(웹 · 앱 · UI/UX · 카페24)면 경로가 0개여도 거절하지 않는다(ADR-133).
        field_text=" ".join([title, *(requirement.value for requirement in requirements)]),
    )

    def save(session: Session, job: Job) -> JobStatus:
        # 정책 응용이 전이와 감사 로그(POLICY_DECISION)를 함께 남긴다.
        apply_policy_decision(session, job.id, decision)
        return decision.outcome

    return save


# 단계: AUTO_DRAFT · DRAFT_REQUESTED → DRAFTED(포트폴리오 AI 선택 · 제안서 · 커스텀 답변)


def _draft_calls(job: Job, context: PipelineContext) -> int:
    """제안서 2(규칙에 걸리면 한 번 다시, ADR-102) + 포트폴리오 AI 선택(목록이 있을 때, ADR-101) +
    커스텀 답변 2(질문이 있을 때). 다시 부르지 않으면 남은 수는 돌려준다."""
    choice = 1 if context.catalog.portfolios else 0
    return 2 + choice + (2 if questions_of(job) else 0)


def requested_template(session: Session, job_id: int, default: str) -> str:
    """사람이 초안을 요청하며 고른 템플릿(감사 로그 detail.template). 없으면 기본 템플릿이다.
    다시 시도(RETRY)도 DRAFT_REQUESTED로 가지만 템플릿을 적지 않아, 요청 기록만 본다(ADR-071)."""
    chosen = _last_draft_request(session, job_id).get("template")
    return chosen if isinstance(chosen, str) and chosen else default


def requested_portfolio_ids(session: Session, job_id: int) -> tuple[str, ...] | None:
    """사람이 초안을 요청하며 고른 포트폴리오 id(ADR-130). 고르지 않았으면 None(AI가 고른다)."""
    chosen = _last_draft_request(session, job_id).get("portfolio_ids")
    if not isinstance(chosen, list):
        return None
    return tuple(item for item in chosen if isinstance(item, str))


def _last_draft_request(session: Session, job_id: int) -> dict[str, object]:
    entry = session.scalars(
        select(AuditLogEntry)
        .where(
            AuditLogEntry.job_id == job_id,
            AuditLogEntry.action == DRAFT_REQUEST_ACTION,
        )
        .order_by(AuditLogEntry.id.desc())
        .limit(1)
    ).first()
    return dict(entry.detail or {}) if entry is not None else {}


def _draft_work(
    engine: Engine, job_id: int, context: PipelineContext, budget: LlmBudget
) -> Callable[[Session, Job], JobStatus]:
    with Session(engine) as session:
        job = session.get_one(Job, job_id)
        template_name = requested_template(session, job_id, context.default_template)
        rows = session.scalars(
            select(Requirement).where(Requirement.job_id == job_id).order_by(Requirement.id)
        ).all()
        fit_requirements = load_fit_requirements(session, job_id)
        title, body, summary, questions = job.title, job.body, job.summary, questions_of(job)
        examples = style_examples(session, context.style_examples_dir, exclude_job_id=job_id)
        person_ids = requested_portfolio_ids(session, job_id)
    template = context.templates.read(template_name)
    requirements = tuple(ProposalRequirement(row.kind, row.value) for row in rows)
    # only_when 포트폴리오(출가씨앗 = Supabase)는 공고가 그 낱말을 말할 때만 추천 · 근거에 쓴다
    # (ADR-172). 사람이 직접 고른 초안은 아래 facts_within이 고른 것 그대로 다룬다.
    text = posting_text(title, body, [r.value for r in requirements], [q.label for q in questions])
    catalog, auto_facts = open_for_posting(
        context.catalog, context.facts, text, keep=context.always_facts
    )
    fit: OntologyFit = fit_by_ontology(fit_requirements, context.ontology, auto_facts)
    rule_picks = pick_portfolios(fit, catalog)
    choice_input = ChoiceInput(
        title, body, tuple(ChoiceRequirement(r.kind, r.value) for r in requirements)
    )
    if person_ids is not None:
        # 사람이 결재 화면에서 고른 포트폴리오로 쓴다. AI는 고르지 않는다(ADR-130).
        chosen, choice_failure = person_choice(person_ids, context.catalog), None
    else:
        chosen, choice_failure = _choose(
            budget, context, choice_input, rule_picks, catalog=catalog, facts=auto_facts
        )
    if chosen is not None:
        portfolios = tuple(c.portfolio for c in chosen)
    else:
        portfolios = tuple(pick.portfolio for pick in rule_picks)
    # 사람이 포트폴리오를 골랐으면 본문이 말하는 프로젝트도 그것에 맞춘다(ADR-160): 고르지 않은
    # 포트폴리오에만 묶인 사실은 근거에서도, 인용 검사에서도 뺀다. 다 풀었으면(빈 목록) 프로젝트
    # 사실을 모두 뺀다. AI가 고른 자동 초안은 거르지 않는다: AI가 덜 맞는 포트폴리오를 고르면 더
    # 맞는 경력까지 빠진다(시험 test_draft_attaches_the_portfolios_the_ai_chose의 예약 API 경험).
    # 고른 포트폴리오의 경험은 공고 요구 · 검색에 안 걸려도 근거 앞쪽에 넣는다(사용자: "이제 체크한
    # 포폴 데이터를 가지고 하는거지?").
    facts = auto_facts
    preferred: tuple[str, ...] = ()
    if person_ids is not None:
        facts = context.facts
        facts = facts_within(facts, context.catalog, portfolios, keep=context.always_facts)
        preferred = own_fact_ids(context.catalog, portfolios)
    hits = context.search(search_query(title, requirements))
    evidence, references = gather_evidence(
        fit, facts, hits, always=context.always_facts, preferred=preferred
    )
    proposal_input = ProposalInput(
        title=title,
        body=body,
        summary=summary,
        requirements=requirements,
        template=template,
        evidence_facts=evidence,
        reference_proposals=references,
        style_examples=examples,
        portfolios=portfolios,
    )
    draft = draft_proposal(budget, proposal_input, facts)
    answers, answers_failure = _answers(budget, AnswerInput(title, body, questions), facts)

    def save(session: Session, job: Job) -> JobStatus:
        proposal_id = record_proposal(
            session,
            job.id,
            draft,
            template_name=template_name,
            custom_answers=answers,
            portfolio_choice=chosen,
        )
        if answers_failure is not None:
            session.add(
                AuditLogEntry(
                    job_id=job.id,
                    actor=Actor.PIPELINE,
                    action=CUSTOM_ANSWERS_FAILED_ACTION,
                    detail={"proposal_id": proposal_id, "reason": answers_failure},
                )
            )
        if context.catalog.portfolios:
            record_choice_audit(
                session,
                job.id,
                proposal_id,
                chosen=chosen,
                failure=choice_failure,
                fallback=portfolios,
                by_person=person_ids is not None,
            )
        return JobStatus.DRAFTED

    return save


CUSTOM_ANSWERS_FAILED_ACTION = "CUSTOM_ANSWERS_FAILED"
"""감사 로그: 커스텀 질문 답변을 AI가 규칙대로 쓰지 못해 비워 두었다(사람이 쓴다, ADR-102)."""


def _answers(
    budget: LlmBudget, answer_input: AnswerInput, facts: FactGraph
) -> tuple[tuple[CustomAnswer, ...], str | None]:
    """(답변들, 실패 이유). 답변만 실패하면 제안서까지 버리지 않는다: 질문마다 빈 답을 두고 사람이
    결재 화면에서 쓴다. 필수 답이 비어 있으면 자동 지원이 막는다(ADR-102). AI를 지금 못 쓰거나
    시간이 넘었으면 단계를 멈추고 나중에 다시 한다(ADR-096)."""
    try:
        return draft_custom_answers(budget, answer_input, facts), None
    except (LlmUnavailableError, LlmTimeoutError):
        raise
    except (CitationRejectedError, LlmCallError) as error:
        blank = tuple(CustomAnswer(question, ()) for question in answer_input.questions)
        return blank, str(error)


def _choose(
    budget: LlmBudget,
    context: PipelineContext,
    choice_input: ChoiceInput,
    rule_picks: Sequence[PortfolioPick],
    *,
    catalog: PortfolioCatalog,
    facts: FactGraph,
) -> tuple[tuple[ChosenPortfolio, ...] | None, str | None]:
    """(AI가 고른 것, 실패 이유). 목록이 비었으면 부르지 않는다(None, None). AI 선택이 실패하면
    초안을 멈추지 않고 규칙 추천을 쓴다(None, 이유, ADR-101). AI를 지금 못 쓰거나 시간이 넘었으면
    단계를 멈추고 나중에 다시 한다(ADR-096)."""
    if not catalog.portfolios:
        return None, None
    try:
        chosen = choose_portfolios(
            budget,
            choice_input,
            rule_picks=rule_picks,
            catalog=catalog,
            facts=facts,
        )
    except (LlmUnavailableError, LlmTimeoutError):
        raise
    except LlmCallError as error:
        return None, str(error)
    return chosen, None


def _no_calls(job: Job, context: PipelineContext) -> int:
    return 0


def _extract_calls(job: Job, context: PipelineContext) -> int:
    return 2


STEPS: dict[JobStatus, Step] = {
    JobStatus.NEW: Step(_no_calls, _parse_work),
    JobStatus.PARSED: Step(_extract_calls, _extract_work),
    JobStatus.EXTRACTED: Step(_score_calls, _score_work),
    JobStatus.SCORED: Step(_no_calls, _policy_work),
    JobStatus.AUTO_DRAFT: Step(_draft_calls, _draft_work),
    JobStatus.DRAFT_REQUESTED: Step(_draft_calls, _draft_work),
}
