"""파이프라인 시험(A-R4.2 · D14 · D15 · D16 · S4 · S8, ADR-053). LLM은 가짜 어댑터로만 부른다."""

from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.intake import register_job
from oax.application.pipeline import (
    DEADLINE_ACTION,
    FAIL_ACTION,
    PipelineContext,
    run_pipeline,
)
from oax.application.portfolio_choice import PORTFOLIO_CHOICE_ACTION, PORTFOLIO_CHOICE_PURPOSE
from oax.application.templates import ProposalTemplate, TemplateStore
from oax.domain.facts import Fact, FactGraph
from oax.domain.job import Actor, JobState, JobStatus, Site
from oax.domain.ontology import parse_ontology_yaml
from oax.domain.policy import parse_policy_yaml
from oax.domain.portfolio import Portfolio, PortfolioCatalog
from oax.domain.registration import AttachmentFile, JobRegistration
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import (
    Attachment,
    AuditLogEntry,
    FitResult,
    Job,
    Proposal,
    Requirement,
)
from oax.infrastructure.llm.adapter import LlmCallError, LlmTimeoutError, LlmUnavailableError
from oax.infrastructure.llm.fake import FakeLlmAdapter
from oax.infrastructure.retrieval.index import SearchHit
from oax.infrastructure.run_lock import RunLockedError, run_lock

TODAY = date(2026, 11, 24)
ATTACHMENTS = Path(__file__).parent / "fixtures" / "attachments"
BODY = "병원 예약 웹을 Spring Boot로 만든다. 예산은 1,500만원, 기간은 60일입니다."
FACTS = FactGraph(
    (Fact("booking-api", "Spring Boot로 병원 예약 API를 만들어 납품했다", 1, "예약 API", True),)
)
ONTOLOGY = parse_ontology_yaml(
    "concepts:\n"
    "  - {id: spring-boot, label: Spring Boot, synonyms: [], broader: []}\n"
    "stop_terms: []\n"
)
POLICY = parse_policy_yaml(
    "budget_floor_won: 1000000\nurgent_within_days: 2\nauto_draft: false\nfit_threshold: null\n"
)

EXTRACTION = {
    "requirements": [
        {"kind": "technology", "value": "Spring Boot", "evidence_quote": "Spring Boot로 만든다"},
        {"kind": "budget", "value": "1,500만원", "evidence_quote": "예산은 1,500만원"},
    ]
}
SUMMARY = {"sentences": ["병원 예약 웹을 만드는 일이다.", "예산은 1,500만원이다."]}
BASELINE = {"score": 70, "reason": "Spring Boot 경험이 맞는다"}
PROPOSAL = {
    # 공고에 의뢰인 요청이 없어 구성 검사는 없다(ADR-150). section은 나온 차례다.
    "paragraphs": [
        {
            "section": 1,
            "heading": "",
            "sentences": [
                {"text": "안녕하세요, 공고를 보고 지원합니다.", "kind": "general", "fact_ids": []}
            ],
        },
        {
            "section": 2,
            "heading": "수행 경험",
            "sentences": [
                {
                    "text": "Spring Boot로 병원 예약 API를 만들어 납품했습니다.",
                    "kind": "claim",
                    "fact_ids": ["booking-api"],
                },
            ],
        },
        {
            "section": 3,
            "heading": "진행 계획",
            "sentences": [
                {"text": "60일 안에 마치겠습니다.", "kind": "general", "fact_ids": []},
            ],
        },
    ],
}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


@pytest.fixture
def templates(tmp_path: Path) -> TemplateStore:
    store = TemplateStore(tmp_path / "templates")
    store.write(ProposalTemplate("기본", "안녕하세요.\n[경험]\n[계획]"), create=True)
    store.write(ProposalTemplate("short", "짧게 씁니다."), create=True)
    return store


def context_for(
    adapter: FakeLlmAdapter,
    templates: TemplateStore,
    search: Any = None,
    facts: FactGraph = FACTS,
    catalog: PortfolioCatalog | None = None,
) -> PipelineContext:
    def no_hits(query: str) -> Sequence[SearchHit]:
        return ()

    return PipelineContext(
        adapter=adapter,
        facts=facts,
        ontology=ONTOLOGY,
        policy=POLICY,
        catalog=catalog or PortfolioCatalog(),
        templates=templates,
        default_template="기본",
        search=search or no_hits,
        today=TODAY,
    )


def register(engine: Engine, number: int, *, body: str = BODY, with_pdf: bool = False) -> int:
    attachments = ()
    if with_pdf:
        content = (ATTACHMENTS / "proposal-request.pdf").read_bytes()
        attachments = (AttachmentFile("rfp.pdf", content),)
    registration = JobRegistration(
        site=Site.WISHKET,
        url=f"https://www.wishket.com/project/{number}/",
        body=body,
        attachments=attachments,
    )
    return register_job(engine, registration).job_id


def transitions(engine: Engine, job_id: int) -> list[tuple[str, str | None, str | None]]:
    with Session(engine) as session:
        entries = session.scalars(
            select(AuditLogEntry)
            .where(AuditLogEntry.job_id == job_id, AuditLogEntry.to_status.is_not(None))
            .order_by(AuditLogEntry.id)
        ).all()
        return [(entry.action, entry.from_status, entry.to_status) for entry in entries]


def status_of(engine: Engine, job_id: int) -> JobStatus:
    with Session(engine) as session:
        return JobStatus(session.get_one(Job, job_id).status)


def human_move(engine: Engine, job_id: int, target: JobStatus, detail: dict[str, Any]) -> None:
    with Session(engine) as session, session.begin():
        job = session.get_one(Job, job_id)
        current = JobStatus(job.status)
        job.status = JobState(current).move_to(target, Actor.HUMAN).status
        session.add(
            AuditLogEntry(
                job_id=job_id,
                actor=Actor.HUMAN,
                action="DRAFT_REQUEST",
                from_status=current,
                to_status=target,
                detail=detail,
            )
        )


# 처리 단계


def test_registered_job_goes_to_approval_with_one_audit_entry_per_transition(
    engine: Engine, templates: TemplateStore
) -> None:
    job_id = register(engine, 501, with_pdf=True)
    adapter = FakeLlmAdapter([EXTRACTION, SUMMARY, BASELINE])

    report = run_pipeline(engine, context_for(adapter, templates))

    assert status_of(engine, job_id) is JobStatus.NEEDS_APPROVAL
    assert transitions(engine, job_id) == [
        ("REGISTER", None, "NEW"),
        ("PARSE", "NEW", "PARSED"),
        ("EXTRACT", "PARSED", "EXTRACTED"),
        ("SCORE", "EXTRACTED", "SCORED"),
        ("POLICY_DECISION", "SCORED", "NEEDS_APPROVAL"),
    ]
    assert report.llm_calls == 3
    assert [request.purpose for request in adapter.requests] == [
        "requirement_extraction",
        "job_summary",
        "fit_llm_v1",
    ]
    with Session(engine) as session:
        attachment = session.scalars(select(Attachment)).one()
        assert attachment.extracted_segments and attachment.extraction_error is None
        assert len(session.scalars(select(Requirement)).all()) == 2
        job = session.get_one(Job, job_id)
        assert job.summary == "병원 예약 웹을 만드는 일이다. 예산은 1,500만원이다."
        fits = {fit.method: fit.score for fit in session.scalars(select(FitResult))}
        assert fits == {"ontology": 100, "llm_v1": 70}
    # 첨부 글이 요구 추출 입력에 들어갔다.
    assert "[첨부 1]" in adapter.requests[0].user_input


def test_failed_step_marks_only_that_job_and_never_retries_by_itself(
    engine: Engine, templates: TemplateStore
) -> None:
    broken = register(engine, 601)
    healthy = register(engine, 602)
    adapter = FakeLlmAdapter(
        [LlmCallError("claude 호출 시간 초과(180초)"), EXTRACTION, SUMMARY, BASELINE]
    )

    report = run_pipeline(engine, context_for(adapter, templates))

    assert status_of(engine, broken) is JobStatus.FAILED
    assert status_of(engine, healthy) is JobStatus.NEEDS_APPROVAL
    assert report.failed == [(broken, "PARSED", "claude 호출 시간 초과(180초)")]
    with Session(engine) as session:
        job = session.get_one(Job, broken)
        assert (job.failure_stage, job.failure_attempts) == ("PARSED", 1)
        fail = session.scalars(
            select(AuditLogEntry).where(AuditLogEntry.action == FAIL_ACTION)
        ).one()
        assert (fail.from_status, fail.to_status) == ("PARSED", "FAILED")

    second = FakeLlmAdapter([])
    run_pipeline(engine, context_for(second, templates))
    assert second.requests == []
    assert status_of(engine, broken) is JobStatus.FAILED


def test_human_retry_counts_attempts_and_success_clears_the_record(
    engine: Engine, templates: TemplateStore
) -> None:
    job_id = register(engine, 701)
    run_pipeline(engine, context_for(FakeLlmAdapter([LlmCallError("첫 실패")]), templates))

    def retry() -> None:
        with Session(engine) as session, session.begin():
            job = session.get_one(Job, job_id)
            job.status = JobStatus.PARSED  # 사람이 다시 시도: 실패한 단계로 돌아간다(기록은 남김)

    retry()
    run_pipeline(engine, context_for(FakeLlmAdapter([LlmCallError("두 번째 실패")]), templates))
    with Session(engine) as session:
        job = session.get_one(Job, job_id)
        assert (job.status, job.failure_attempts, job.failure_reason) == (
            "FAILED",
            2,
            "두 번째 실패",
        )

    retry()
    run_pipeline(engine, context_for(FakeLlmAdapter([EXTRACTION, SUMMARY, BASELINE]), templates))
    with Session(engine) as session:
        job = session.get_one(Job, job_id)
        assert job.status == "NEEDS_APPROVAL"
        assert (job.failure_stage, job.failure_attempts, job.failure_reason) == (None, None, None)


def test_llm_call_cap_stops_before_a_step_that_would_exceed_it(
    engine: Engine, templates: TemplateStore
) -> None:
    job_id = register(engine, 801)
    adapter = FakeLlmAdapter([])

    report = run_pipeline(engine, context_for(adapter, templates), max_llm_calls=1)

    assert report.stopped_by_llm_limit
    assert adapter.requests == []
    assert status_of(engine, job_id) is JobStatus.PARSED  # 첨부 추출은 LLM을 쓰지 않아 지났다


def test_summary_and_baseline_failures_do_not_stop_the_job(
    engine: Engine, templates: TemplateStore
) -> None:
    job_id = register(engine, 901)
    wrong_number = {"sentences": ["병원 예약 웹이다.", "예산은 9,999만원이다."]}
    adapter = FakeLlmAdapter([EXTRACTION, wrong_number, LlmCallError("형식이 깨졌다")])

    run_pipeline(engine, context_for(adapter, templates))

    assert status_of(engine, job_id) is JobStatus.NEEDS_APPROVAL
    with Session(engine) as session:
        assert session.get_one(Job, job_id).summary is None
        actions = [entry.action for entry in session.scalars(select(AuditLogEntry))]
        assert "SUMMARY" in actions and "BASELINE_SKIPPED" in actions
        assert [fit.method for fit in session.scalars(select(FitResult))] == ["ontology"]


def test_job_without_matched_requirements_stores_no_score(
    engine: Engine, templates: TemplateStore
) -> None:
    job_id = register(engine, 902)
    only_budget = {"requirements": [EXTRACTION["requirements"][1]]}

    run_pipeline(engine, context_for(FakeLlmAdapter([only_budget, SUMMARY, BASELINE]), templates))

    with Session(engine) as session:
        ontology = session.scalars(select(FitResult).where(FitResult.method == "ontology")).one()
        assert ontology.score is None
        assert ontology.evidence_paths == []
    assert status_of(engine, job_id) is JobStatus.NEEDS_APPROVAL


# 초안


def to_approval(engine: Engine, templates: TemplateStore, number: int) -> int:
    job_id = register(engine, number)
    run_pipeline(engine, context_for(FakeLlmAdapter([EXTRACTION, SUMMARY, BASELINE]), templates))
    return job_id


def test_requested_draft_uses_the_chosen_template_and_reaches_drafted(
    engine: Engine, templates: TemplateStore
) -> None:
    job_id = to_approval(engine, templates, 1001)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {"template": "short"})
    queries: list[str] = []

    def search(query: str) -> Sequence[SearchHit]:
        queries.append(query)
        return ()

    adapter = FakeLlmAdapter([PROPOSAL])
    run_pipeline(engine, context_for(adapter, templates, search))

    assert status_of(engine, job_id) is JobStatus.DRAFTED
    assert "[템플릿]\n짧게 씁니다." in adapter.requests[0].user_input
    assert queries == ["Spring Boot 1,500만원"]
    with Session(engine) as session:
        proposal = session.scalars(select(Proposal)).one()
        assert proposal.sentences[1]["fact_ids"] == ["booking-api"]
    assert transitions(engine, job_id)[-1] == ("DRAFT", "DRAFT_REQUESTED", "DRAFTED")


def test_broken_custom_answers_keep_the_proposal_with_blank_answers(
    engine: Engine, templates: TemplateStore
) -> None:
    """답변만 규칙을 어기면(다시 써도) 제안서는 남기고 답을 비워 사람이 쓰게 한다(ADR-102)."""
    job_id = to_approval(engine, templates, 1031)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {})
    with Session(engine) as session, session.begin():
        session.get_one(Job, job_id).source_meta = {
            "version": 1,
            "custom_questions": [
                {"field_name": "q1", "label": "경험이 있나요?", "required": True, "kind": "text"}
            ],
        }
    broken = {
        "answers": [
            {
                "field_name": "q1",
                "sentences": [
                    {"text": "비슷한 앱을 개발했습니다.", "kind": "general", "fact_ids": []}
                ],
            }
        ]
    }

    run_pipeline(engine, context_for(FakeLlmAdapter([PROPOSAL, broken, broken]), templates))

    assert status_of(engine, job_id) is JobStatus.DRAFTED
    with Session(engine) as session:
        proposal = session.scalars(select(Proposal)).one()
        assert proposal.custom_answers == [
            {"field_name": "q1", "label": "경험이 있나요?", "required": True, "sentences": []}
        ]
        failure = session.scalars(
            select(AuditLogEntry).where(AuditLogEntry.action == "CUSTOM_ANSWERS_FAILED")
        ).one()
        assert "일반 문장으로 왔다" in failure.detail["reason"]


def test_drafts_show_our_own_proposals_as_style_examples(
    engine: Engine, templates: TemplateStore, tmp_path: Path
) -> None:
    """말투는 규칙 대신 저희가 쓰거나 고친 제안서를 본보기로 보인다(ADR-122)."""
    examples = tmp_path / "style-examples"
    examples.mkdir()
    (examples / "01.md").write_text("안녕하세요. 마침 저희는 이렇게 씁니다.", encoding="utf-8")
    job_id = to_approval(engine, templates, 1050)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {"template": "short"})
    adapter = FakeLlmAdapter([PROPOSAL])
    context = context_for(adapter, templates)

    run_pipeline(engine, replace(context, style_examples_dir=examples))

    assert status_of(engine, job_id) is JobStatus.DRAFTED
    user_input = adapter.requests[0].user_input
    assert "[참고: 저희가 쓴 제안서]\n안녕하세요. 마침 저희는 이렇게 씁니다." in user_input
    assert "본보기" in adapter.requests[0].system_prompt


def test_retry_after_a_failed_draft_keeps_the_chosen_template(
    engine: Engine, templates: TemplateStore
) -> None:
    """다시 시도(RETRY) 기록은 템플릿을 적지 않는다. 그래도 처음 고른 템플릿을 쓴다(ADR-071)."""
    job_id = to_approval(engine, templates, 1051)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {"template": "short"})
    run_pipeline(engine, context_for(FakeLlmAdapter([LlmCallError("첫 실패")]), templates))
    assert status_of(engine, job_id) is JobStatus.FAILED
    with Session(engine) as session, session.begin():
        job = session.get_one(Job, job_id)
        job.status = JobStatus.DRAFT_REQUESTED
        session.add(
            AuditLogEntry(
                job_id=job_id,
                actor=Actor.HUMAN,
                action="RETRY",
                from_status="FAILED",
                to_status="DRAFT_REQUESTED",
            )
        )

    adapter = FakeLlmAdapter([PROPOSAL])
    run_pipeline(engine, context_for(adapter, templates))

    assert status_of(engine, job_id) is JobStatus.DRAFTED
    assert "[템플릿]\n짧게 씁니다." in adapter.requests[0].user_input


def test_budget_rule_reads_the_quote_not_the_rewritten_value(
    engine: Engine, templates: TemplateStore
) -> None:
    """값이 "50만원"이어도 근거 인용이 "월 50만원"이면 총액이 아니라 거절하지 않는다(ADR-071)."""
    body = "병원 예약 웹을 Spring Boot로 만든다. 예산은 월 50만원입니다."
    job_id = register(engine, 1061, body=body)
    extraction = {
        "requirements": [
            {
                "kind": "technology",
                "value": "Spring Boot",
                "evidence_quote": "Spring Boot로 만든다",
            },
            {"kind": "budget", "value": "50만원", "evidence_quote": "예산은 월 50만원"},
        ]
    }

    run_pipeline(engine, context_for(FakeLlmAdapter([extraction, SUMMARY, BASELINE]), templates))

    assert status_of(engine, job_id) is JobStatus.NEEDS_APPROVAL


def test_error_while_saving_fails_only_that_job(
    engine: Engine, templates: TemplateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """저장 중 예외도 그 공고만 FAILED로 남기고 다음 공고로 간다(ADR-071)."""
    import oax.application.pipeline_steps as steps

    broken = register(engine, 1071)
    healthy = register(engine, 1072)
    original = steps.apply_policy_decision

    def failing_for_broken(session: Session, job_id: int, decision: Any) -> None:
        if job_id == broken:
            raise RuntimeError("database is locked")
        original(session, job_id, decision)

    monkeypatch.setattr(steps, "apply_policy_decision", failing_for_broken)
    adapter = FakeLlmAdapter([EXTRACTION, SUMMARY, BASELINE] * 2)

    report = run_pipeline(engine, context_for(adapter, templates))

    assert status_of(engine, broken) is JobStatus.FAILED
    assert status_of(engine, healthy) is JobStatus.NEEDS_APPROVAL
    assert report.failed == [(broken, "SCORED", "저장 중 예상하지 못한 오류(RuntimeError)")]


def test_broken_collected_data_fails_only_that_job(
    engine: Engine, templates: TemplateStore
) -> None:
    """수집 자료가 깨져 단계 준비에서 예외가 나도 실행이 멈추지 않는다(ADR-071)."""
    job_id = to_approval(engine, templates, 1081)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {})
    with Session(engine) as session, session.begin():
        session.get_one(Job, job_id).source_meta = {"custom_questions": [{"label": "질문"}]}

    report = run_pipeline(engine, context_for(FakeLlmAdapter([]), templates))

    assert status_of(engine, job_id) is JobStatus.FAILED
    assert report.failed == [(job_id, "DRAFT_REQUESTED", "예상하지 못한 오류(KeyError)")]


def test_missing_template_fails_the_draft_step(engine: Engine, templates: TemplateStore) -> None:
    job_id = to_approval(engine, templates, 1101)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {"template": "gone"})

    report = run_pipeline(engine, context_for(FakeLlmAdapter([]), templates))

    assert status_of(engine, job_id) is JobStatus.FAILED
    assert report.failed[0][1] == "DRAFT_REQUESTED"
    assert "템플릿이 없다: gone" in report.failed[0][2]


def test_change_by_web_during_a_step_is_a_conflict_not_an_overwrite(
    engine: Engine, templates: TemplateStore
) -> None:
    job_id = to_approval(engine, templates, 1201)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {})

    def search_while_human_rejects(query: str) -> Sequence[SearchHit]:
        # 초안을 쓰는 사이 사람이 웹에서 거절했다(같은 공고, 다른 쓰기).
        with Session(engine) as session, session.begin():
            session.get_one(Job, job_id).status = JobStatus.FAILED
        return ()

    report = run_pipeline(
        engine, context_for(FakeLlmAdapter([PROPOSAL]), templates, search_while_human_rejects)
    )

    assert report.conflicts == [job_id]
    with Session(engine) as session:
        assert session.scalars(select(Proposal)).all() == []


def test_edit_by_web_during_a_step_is_a_conflict_even_if_the_status_is_the_same(
    engine: Engine, templates: TemplateStore
) -> None:
    """상태는 그대로여도 version이 바뀌었으면 일한 결과를 버린다(ADR-053 · ADR-071)."""
    job_id = to_approval(engine, templates, 1251)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {})

    def search_while_human_edits(query: str) -> Sequence[SearchHit]:
        with Session(engine) as session, session.begin():
            session.get_one(Job, job_id).title = "사람이 고친 제목"
        return ()

    report = run_pipeline(
        engine, context_for(FakeLlmAdapter([PROPOSAL]), templates, search_while_human_edits)
    )

    assert report.conflicts == [job_id]
    assert status_of(engine, job_id) is JobStatus.DRAFT_REQUESTED


# 포트폴리오 AI 선택(ADR-101)

CHOICE_FACTS = FactGraph(
    (*FACTS.facts, Fact("brand-ui", "브랜드 웹사이트 UI를 디자인했다", 2, "브랜드 UI", True))
)
BOOKING_WEB = Portfolio(
    "booking-web",
    "병원 예약 웹",
    "https://example.com/booking",
    {Site.WISHKET: "111"},
    ("booking-api",),
)
DESIGN_SITE = Portfolio("design-site", "디자인 포트폴리오", None, {}, ("brand-ui",))
CATALOG = PortfolioCatalog((DESIGN_SITE, BOOKING_WEB))
DESIGN_REASON = "브랜드 웹사이트 UI를 디자인한 경험이 이 공고의 화면 작업과 맞는다."


def portfolio_section(user_input: str) -> str:
    """제안서 입력의 [추천 포트폴리오] 칸."""
    return user_input.split("[추천 포트폴리오]\n", 1)[1].split("\n\n", 1)[0]


def draft_with_catalog(
    engine: Engine, templates: TemplateStore, number: int, outcomes: list[Any], **run: Any
) -> tuple[int, FakeLlmAdapter, Any]:
    job_id = to_approval(engine, templates, number)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {})
    adapter = FakeLlmAdapter(outcomes)
    context = context_for(adapter, templates, facts=CHOICE_FACTS, catalog=CATALOG)
    return job_id, adapter, run_pipeline(engine, context, **run)


def choice_audits(engine: Engine, job_id: int) -> list[dict[str, Any] | None]:
    with Session(engine) as session:
        return [
            entry.detail
            for entry in session.scalars(
                select(AuditLogEntry).where(
                    AuditLogEntry.job_id == job_id,
                    AuditLogEntry.action == PORTFOLIO_CHOICE_ACTION,
                )
            )
        ]


def test_draft_attaches_the_portfolios_the_ai_chose(
    engine: Engine, templates: TemplateStore
) -> None:
    """규칙 추천(booking-web)이 있어도 AI가 고른 것(design-site)을 그 차례대로 붙인다."""
    choice = {"picks": [{"portfolio_id": "design-site", "reason": DESIGN_REASON}]}

    job_id, adapter, report = draft_with_catalog(engine, templates, 1401, [choice, PROPOSAL])

    assert status_of(engine, job_id) is JobStatus.DRAFTED
    assert report.llm_calls == 2
    choice_request, proposal_request = adapter.requests
    assert [r.purpose for r in adapter.requests] == [PORTFOLIO_CHOICE_PURPOSE, "proposal_draft"]
    # 규칙 추천이 후보 맨 앞이다.
    assert choice_request.user_input.index("booking-web") < choice_request.user_input.index(
        "design-site"
    )
    assert portfolio_section(proposal_request.user_input) == "- 디자인 포트폴리오"
    with Session(engine) as session:
        proposal = session.scalars(select(Proposal)).one()
        assert proposal.portfolio_choice == [
            {"portfolio_id": "design-site", "reason": DESIGN_REASON}
        ]
        proposal_id = proposal.id
    assert choice_audits(engine, job_id) == [
        {"proposal_id": proposal_id, "ok": True, "portfolio_ids": ["design-site"]}
    ]


def test_a_redraft_with_portfolios_a_person_chose_uses_them_without_asking_the_ai(
    engine: Engine, templates: TemplateStore
) -> None:
    """사용자: "사람도 포트폴리오 고르게 해 줘 ... 그걸 바탕으로 제안서 하게 하고"(ADR-130)."""
    job_id = to_approval(engine, templates, 1405)
    detail = {"portfolio_ids": ["booking-web", "ghost", "design-site"]}
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, detail)
    adapter = FakeLlmAdapter([PROPOSAL])
    context = context_for(adapter, templates, facts=CHOICE_FACTS, catalog=CATALOG)

    report = run_pipeline(engine, context)

    assert status_of(engine, job_id) is JobStatus.DRAFTED
    assert [r.purpose for r in adapter.requests] == ["proposal_draft"]  # AI가 고르지 않는다
    assert report.llm_calls == 1
    section = portfolio_section(adapter.requests[0].user_input)
    assert section == "- 병원 예약 웹\n- 디자인 포트폴리오"  # 고른 차례, 목록에 없는 것은 뺀다
    with Session(engine) as session:
        choice = session.scalars(select(Proposal)).one().portfolio_choice
    assert [item["portfolio_id"] for item in choice or []] == ["booking-web", "design-site"]
    assert all(item.get("by") == "person" for item in choice or [])
    (audit,) = choice_audits(engine, job_id)
    assert audit is not None and audit["by"] == "person"


def test_a_person_choice_keeps_unchosen_projects_out_of_the_draft(
    engine: Engine, templates: TemplateStore
) -> None:
    """사람이 디자인 포트폴리오만 골랐으면, 예약 웹 포트폴리오에만 묶인 경험(booking-api)은 근거로
    주지 않고 인용하면 거부한다(ADR-160). 운영에서는 고르지 않은 출가씨앗 · 보험 안내자료 검토
    경험이 본문에 들어갔다."""
    job_id = to_approval(engine, templates, 1406)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {"portfolio_ids": ["design-site"]})
    design_only = {
        "paragraphs": [
            PROPOSAL["paragraphs"][0],
            {
                "section": 2,
                "heading": "수행 경험",
                "sentences": [
                    {
                        "text": "브랜드 웹사이트 UI를 디자인했습니다.",
                        "kind": "claim",
                        "fact_ids": ["brand-ui"],
                    }
                ],
            },
            PROPOSAL["paragraphs"][2],
        ]
    }
    adapter = FakeLlmAdapter([PROPOSAL, design_only])  # 첫 초안은 booking-api를 인용한다
    context = context_for(adapter, templates, facts=CHOICE_FACTS, catalog=CATALOG)

    report = run_pipeline(engine, context)

    assert status_of(engine, job_id) is JobStatus.DRAFTED, report.failed
    first, retry = adapter.requests
    evidence = first.user_input.split("[경력 사실]\n", 1)[1].split("\n\n", 1)[0]
    assert "booking-api" not in evidence  # 고르지 않은 포트폴리오의 경험은 근거로 주지 않는다
    # 고른 포트폴리오의 경험은 공고 요구(Spring Boot)에 안 걸려도 근거에 넣는다.
    assert evidence.startswith("- brand-ui: 브랜드 웹사이트 UI를 디자인했다")
    assert "없는 사실 1개를 인용했다" in retry.user_input  # 고르지 않은 경험 인용은 거부된다
    with Session(engine) as session:
        sentences = session.scalars(select(Proposal)).one().sentences
    assert [s["fact_ids"] for s in sentences if s["kind"] == "claim"] == [["brand-ui"]]


@pytest.mark.parametrize(
    "failure",
    [
        {"picks": [{"portfolio_id": "ghost", "reason": "없는 포트폴리오"}]},
        LlmCallError("형식이 깨졌다"),
    ],
)
def test_failed_ai_choice_falls_back_to_rule_picks(
    engine: Engine, templates: TemplateStore, failure: Any
) -> None:
    job_id, adapter, report = draft_with_catalog(engine, templates, 1402, [failure, PROPOSAL])

    assert status_of(engine, job_id) is JobStatus.DRAFTED
    assert report.failed == []
    proposal_input = adapter.requests[1].user_input
    assert portfolio_section(proposal_input) == "- 병원 예약 웹"
    with Session(engine) as session:
        assert session.scalars(select(Proposal)).one().portfolio_choice is None
    (audit,) = choice_audits(engine, job_id)
    assert audit is not None
    assert audit["ok"] is False and audit["fallback_portfolio_ids"] == ["booking-web"]
    assert audit["reason"] and "ghost" not in audit["reason"]


def test_ai_unavailable_during_choice_pauses_without_drafting(
    engine: Engine, templates: TemplateStore
) -> None:
    """AI를 못 쓰는 것은 규칙 추천으로 넘어갈 일이 아니다. 공고를 그대로 두고 멈춘다(ADR-096)."""
    job_id, adapter, report = draft_with_catalog(
        engine, templates, 1403, [LlmUnavailableError("usage limit reached")]
    )

    assert report.paused == "usage limit reached"
    assert status_of(engine, job_id) is JobStatus.DRAFT_REQUESTED
    assert [r.purpose for r in adapter.requests] == [PORTFOLIO_CHOICE_PURPOSE]
    with Session(engine) as session:
        assert session.scalars(select(Proposal)).all() == []
    assert choice_audits(engine, job_id) == []


def test_timeout_during_choice_retries_later(engine: Engine, templates: TemplateStore) -> None:
    job_id, _, report = draft_with_catalog(
        engine, templates, 1404, [LlmTimeoutError("호출 시간 초과(180초)")]
    )

    assert report.retried_later == [(job_id, "DRAFT_REQUESTED", "호출 시간 초과(180초)")]
    assert status_of(engine, job_id) is JobStatus.DRAFT_REQUESTED


def test_draft_reserves_the_extra_choice_call(engine: Engine, templates: TemplateStore) -> None:
    """목록이 있으면 초안 단계는 호출 2번(선택 · 제안서)을 잡는다. 1번만 남으면 들어가지 않는다."""
    job_id, adapter, report = draft_with_catalog(engine, templates, 1405, [], max_llm_calls=1)

    assert report.stopped_by_llm_limit
    assert adapter.requests == []
    assert status_of(engine, job_id) is JobStatus.DRAFT_REQUESTED


# 마감 · 잠금


def test_overdue_unfinished_jobs_become_over(engine: Engine, templates: TemplateStore) -> None:
    open_job = register(engine, 1301)
    finished = register(engine, 1302)
    with Session(engine) as session, session.begin():
        session.get_one(Job, open_job).deadline = TODAY - timedelta(days=1)
        done = session.get_one(Job, finished)
        done.deadline = TODAY - timedelta(days=1)
        done.status = JobStatus.REJECT

    report = run_pipeline(engine, context_for(FakeLlmAdapter([]), templates))

    assert report.over == [open_job]
    assert status_of(engine, open_job) is JobStatus.OVER
    assert status_of(engine, finished) is JobStatus.REJECT
    assert transitions(engine, open_job)[-1] == (DEADLINE_ACTION, "NEW", "OVER")


def test_only_one_run_at_a_time(tmp_path: Path) -> None:
    lock = tmp_path / "run.lock"
    with run_lock(lock):
        with pytest.raises(RunLockedError, match="다른 실행"):
            with run_lock(lock):
                pass
    with run_lock(lock):
        pass


# 명령줄


def test_run_command_refuses_without_reviewed_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """사실 없이 돌리면 모든 공고가 "근거 경로 0개"로 거절된다. 그래서 돌리지 않는다."""
    from oax.cli import EXIT_INPUT_REFUSED, main

    monkeypatch.chdir(tmp_path)
    for name in ("OAX_FACTS_PATH", "OAX_DB_PATH", "OAX_RUN_LOCK_PATH"):
        monkeypatch.delenv(name, raising=False)

    assert main(["run"]) == EXIT_INPUT_REFUSED
    assert "사실 그래프가 없다" in capsys.readouterr().err

    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "facts.yaml").write_text(
        "facts:\n  - {id: a, text: t, source_line: 1, source_quote: q, reviewed: false}\n",
        encoding="utf-8",
    )
    assert main(["run"]) == EXIT_INPUT_REFUSED
    assert "검수된 사실이 없다" in capsys.readouterr().err


def test_run_command_stops_when_another_run_holds_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from oax.cli import EXIT_RUN_LOCKED, main

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OAX_RUN_LOCK_PATH", raising=False)
    with run_lock(tmp_path / "data" / "oax-run.lock"):
        assert main(["run"]) == EXIT_RUN_LOCKED
    assert "다른 실행이 돌고 있다" in capsys.readouterr().err


def test_a_gated_portfolio_is_not_offered_to_the_ai_unless_the_posting_asks(
    engine: Engine, templates: TemplateStore
) -> None:
    """출가씨앗처럼 only_when이 있는 포트폴리오는 공고가 그 낱말을 말하지 않으면 AI 후보에도, 근거
    사실에도 들지 않는다(ADR-172). 사용자: "왜 자꾸 관리자 화면에서 출가씨앗이 나오는건데"."""
    gated = replace(BOOKING_WEB, only_when=("supabase",))
    job_id = to_approval(engine, templates, 1411)
    human_move(engine, job_id, JobStatus.DRAFT_REQUESTED, {})
    choice = {"picks": [{"portfolio_id": "design-site", "reason": DESIGN_REASON}]}
    adapter = FakeLlmAdapter([choice, PROPOSAL])
    context = context_for(
        adapter, templates, facts=CHOICE_FACTS, catalog=PortfolioCatalog((DESIGN_SITE, gated))
    )

    run_pipeline(engine, context)

    choice_request, proposal_request = adapter.requests[:2]
    assert "booking-web" not in choice_request.user_input
    assert "booking-web" not in str(choice_request.output_schema)
    assert "병원 예약 API" not in proposal_request.user_input
    # 가짜 제안서(PROPOSAL)가 빠진 사실 booking-api를 인용하자 인용 검사가 한 번 다시 쓰게 했다:
    # 근거 목록뿐 아니라 인용 검사에서도 그 사실이 막힌다.
    assert [r.purpose for r in adapter.requests] == [
        PORTFOLIO_CHOICE_PURPOSE,
        "proposal_draft",
        "proposal_draft",
    ]
