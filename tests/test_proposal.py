"""제안서 작성기 시험(A-R9.2 · A-R17 · D19, ADR-018 · ADR-050). LLM은 가짜 어댑터로만 부른다."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.proposal import (
    MAX_EVIDENCE_FACTS,
    PROPOSAL_DRAFTED_ACTION,
    PROPOSAL_PURPOSE,
    ProposalInput,
    ProposalRequirement,
    draft_proposal,
    gather_evidence,
    record_proposal,
    search_query,
)
from oax.application.templates import ProposalTemplate
from oax.domain.cited_text import CitationRejectedError
from oax.domain.facts import Fact, FactGraph
from oax.domain.fit import FitRequirement, fit_by_ontology
from oax.domain.ontology import parse_ontology_yaml
from oax.domain.portfolio import Portfolio
from oax.domain.requirement import RequirementKind
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, AuditLogEntry, Job, Proposal
from oax.infrastructure.llm.adapter import MalformedLlmOutputError
from oax.infrastructure.llm.fake import FakeLlmAdapter
from oax.infrastructure.retrieval.index import SearchDocument, SearchHit

FACTS = FactGraph(
    (
        Fact("booking-api", "Spring Boot로 병원 예약 API를 만들어 납품했다", 1, "예약 API", True),
        Fact("ble-app", "Android BLE 앱을 만들었다", 2, "BLE 앱", True),
        Fact("unreviewed", "결제 모듈을 붙였다", 3, "결제", False),
    )
)
TEMPLATE = ProposalTemplate(
    "default", "안녕하세요, ○○입니다.\n\n[공고 이해]\n\n[비슷한 경험]\n\n[진행 방식]"
)
INPUT = ProposalInput(
    title="병원 예약 관리 웹",
    body="병원 예약 웹을 Spring Boot로 만든다. 문의: 010-1234-5678",
    summary="병원 예약 웹을 만드는 일이다. 기간은 60일이다.",
    requirements=(ProposalRequirement("technology", "Spring Boot"),),
    template=TEMPLATE,
    evidence_facts=(FACTS.facts[0],),
    reference_proposals=("지난번 수주한 제안서 글",),
    portfolios=(
        Portfolio("booking-web", "병원 예약 웹", "https://github.com/me/booking", {}, ("x",)),
    ),
)


def sentence(text: str, kind: str = "general", fact_ids: list[str] | None = None) -> dict[str, Any]:
    return {"text": text, "kind": kind, "fact_ids": fact_ids or []}


SENTENCES = [
    sentence("안녕하세요, 병원 예약 웹 공고를 보고 지원합니다."),
    sentence("Spring Boot로 병원 예약 API를 만들어 납품했습니다.", "claim", ["booking-api"]),
    sentence("주 1회 진행 상황을 공유하며 60일 안에 마치겠습니다."),
]


def as_output(sentences: list[dict[str, Any]], heading: str = "") -> dict[str, Any]:
    """LLM 출력 꼴(ADR-102): 문단 하나에 문장들."""
    return {"paragraphs": [{"heading": heading, "sentences": sentences}]}


GOOD = {
    "paragraphs": [
        {"heading": "", "sentences": SENTENCES[:1]},
        {"heading": "수행 경험", "sentences": SENTENCES[1:]},
    ]
}


# 초안 · 검사


def test_draft_follows_template_and_cites_reviewed_facts() -> None:
    adapter = FakeLlmAdapter([GOOD])

    draft = draft_proposal(adapter, INPUT, FACTS)

    assert draft.cited_fact_ids == ("booking-api",)
    assert len(draft.sentences) == 3
    (request,) = adapter.requests
    assert request.purpose == PROPOSAL_PURPOSE
    # 템플릿 · 근거 사실 · 포트폴리오 링크 · 참고 제안서가 입력에 들어간다.
    assert "[템플릿]\n안녕하세요, ○○입니다." in request.user_input
    assert "- booking-api: Spring Boot로 병원 예약 API를 만들어 납품했다" in request.user_input
    assert "- 병원 예약 웹" in request.user_input
    assert "https://github.com/me/booking" not in request.user_input  # AI가 본문에 옮겨 적는다
    assert "지난번 수주한 제안서 글" in request.user_input
    # 공고 글은 stdin으로만 간다(COMMON §3).
    assert "010-1234-5678" not in request.system_prompt


def test_body_carries_no_ai_disclosure_text() -> None:
    """D19: 표시는 본문이 아니라 승인 전 확인 체크로 한다."""
    draft = draft_proposal(FakeLlmAdapter([GOOD]), INPUT, FACTS)

    assert "AI" not in draft.text


@pytest.mark.parametrize(
    ("sentences", "message"),
    [
        (
            [
                SENTENCES[0],
                sentence("예약 API를 납품했습니다.", "claim"),
                SENTENCES[2],
            ],
            "인용한 사실이 없다",
        ),
        (
            [SENTENCES[0], sentence("결제를 붙였습니다.", "claim", ["unreviewed"])]
            + [SENTENCES[2]],
            "검수 안 된 사실",
        ),
        (
            [SENTENCES[0], sentence("결제를 붙였습니다.", "claim", ["ghost"])] + [SENTENCES[2]],
            "없는 사실",
        ),
        (
            [SENTENCES[0], sentence("비슷한 시스템을 구축했습니다."), SENTENCES[2]],
            "일반 문장으로 왔다",
        ),
        (SENTENCES[:2], "3문장보다 짧다"),
        (
            [*SENTENCES, sentence("연락은 010-9999-8888로 주세요.")],
            "전화번호나 이메일",
        ),
        (
            [*SENTENCES, sentence("포트폴리오는 https://www.wishket.com/p/1/ 입니다.")],
            "웹 주소가 있다",
        ),
        ([*SENTENCES, sentence("가" * 4_000)], "4,000자를 넘는다"),
    ],
)
def test_rule_breaking_draft_is_rejected(sentences: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(CitationRejectedError, match=message):
        # 거부되면 이유를 붙여 한 번 다시 부른다(ADR-102). 두 번째도 어기면 거부다.
        draft_proposal(FakeLlmAdapter([as_output(sentences), as_output(sentences)]), INPUT, FACTS)


@pytest.mark.parametrize(
    "output",
    [
        {},
        {"paragraphs": "글"},
        {"paragraphs": [{"sentences": []}]},
        {"paragraphs": [{"heading": "", "sentences": [{"text": "x", "kind": "claim"}]}]},
    ],
)
def test_broken_output_is_a_format_failure(output: dict[str, Any]) -> None:
    with pytest.raises(MalformedLlmOutputError):
        draft_proposal(FakeLlmAdapter([output]), INPUT, FACTS)


def test_rejected_draft_is_rewritten_once_with_the_reason() -> None:
    """경력 문장을 general로 낸 초안은 거부 이유를 붙여 한 번 다시 받는다(ADR-102)."""
    bad = as_output([SENTENCES[0], sentence("비슷한 시스템을 구축했습니다."), SENTENCES[2]])
    adapter = FakeLlmAdapter([bad, GOOD])

    draft = draft_proposal(adapter, INPUT, FACTS)

    assert len(adapter.requests) == 2
    retry = adapter.requests[1].user_input
    assert "[이전 초안이 거부된 이유]" in retry and "일반 문장으로 왔다" in retry
    assert "구축했습니다" not in retry  # 이유에는 문장 글이 없다(S9)
    assert draft.cited_fact_ids == ("booking-api",)


def test_paragraphs_headings_and_markdown_are_kept_as_plain_text() -> None:
    """문단 번호 · 소제목을 문장에 남기고, 마크다운 기호는 지운다. 본문은 문단을 빈 줄로 나눈다."""
    output = {
        "paragraphs": [
            {"heading": "", "sentences": [sentence("# 병원 예약 웹 **제안서**"), sentence("---")]},
            {"heading": "### 1. 이해한 내용", "sentences": SENTENCES[:1]},
            {"heading": "", "sentences": []},
            {"heading": "**2. 수행 경험**", "sentences": SENTENCES[1:]},
        ]
    }

    draft = draft_proposal(FakeLlmAdapter([output]), INPUT, FACTS)

    assert [(s.paragraph, s.heading, s.text) for s in draft.sentences] == [
        (0, None, "병원 예약 웹 제안서"),
        (1, "1. 이해한 내용", SENTENCES[0]["text"]),
        (2, "2. 수행 경험", SENTENCES[1]["text"]),
        (2, None, SENTENCES[2]["text"]),
    ]
    assert draft.text == (
        "병원 예약 웹 제안서\n\n"
        f"1. 이해한 내용\n{SENTENCES[0]['text']}\n\n"
        f"2. 수행 경험\n{SENTENCES[1]['text']} {SENTENCES[2]['text']}"
    )


# 근거 모으기

ONTOLOGY = parse_ontology_yaml(
    """\
concepts:
  - {id: spring-boot, label: Spring Boot, synonyms: [], broader: []}
  - {id: android, label: Android, synonyms: [], broader: []}
stop_terms: []
"""
)


def hit(key: str, kind: str, text: str) -> SearchHit:
    return SearchHit(SearchDocument(key, kind, text), 0.1, 1, None)


def test_evidence_puts_ontology_path_facts_first_then_search_facts() -> None:
    fit = fit_by_ontology(
        (FitRequirement(1, RequirementKind.TECHNOLOGY, "Spring Boot"),), ONTOLOGY, FACTS
    )
    hits = (
        hit("fact:ble-app", "fact", "Android BLE 앱을 만들었다"),
        hit("fact:booking-api", "fact", "중복"),
        hit("fact:unreviewed", "fact", "검수 전"),
        hit("proposal:7", "proposal", "수주한 제안서"),
    )

    facts, references = gather_evidence(fit, FACTS, hits)

    assert [fact.id for fact in facts] == ["booking-api", "ble-app"]
    assert references == ("수주한 제안서",)


def test_evidence_is_capped() -> None:
    many = FactGraph(tuple(Fact(f"f{n}", f"사실 {n}", 1, "q", True) for n in range(20)))
    hits = tuple(hit(f"fact:f{n}", "fact", "x") for n in range(20))
    fit = fit_by_ontology((), ONTOLOGY, many)

    facts, _ = gather_evidence(fit, many, hits)

    assert len(facts) == MAX_EVIDENCE_FACTS


def test_search_query_joins_title_and_requirement_values() -> None:
    requirements = (
        ProposalRequirement("technology", "Spring Boot"),
        ProposalRequirement("domain", "병원"),
    )

    assert search_query("예약 웹", requirements) == "예약 웹 Spring Boot 병원"


# 저장


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def test_record_adds_a_new_proposal_row_and_audits_without_text(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        job = Job(site="wishket", external_id="1", body="b", status="DRAFT_REQUESTED", version=1)
        session.add(job)
        session.flush()
        job_id = job.id
    draft = draft_proposal(FakeLlmAdapter([GOOD]), INPUT, FACTS)

    with Session(engine) as session, session.begin():
        first = record_proposal(session, job_id, draft, template_name="default")
    with Session(engine) as session, session.begin():
        second = record_proposal(session, job_id, draft, template_name="short")

    assert second > first
    with Session(engine) as session:
        stored = session.get_one(Proposal, second)
        assert stored.version == FIRST_VERSION
        assert stored.sentences[1]["fact_ids"] == ["booking-api"]
        assert stored.custom_answers == []
        assert stored.portfolio_choice is None  # AI 선택이 없으면 비어 있다(ADR-101)
        entries = session.scalars(
            select(AuditLogEntry).where(AuditLogEntry.action == PROPOSAL_DRAFTED_ACTION)
        ).all()
        assert [entry.detail["template"] for entry in entries] == ["default", "short"]
        detail = entries[-1].detail
        assert detail == {
            "proposal_id": second,
            "sentences": 3,
            "claims": 1,
            "cited_fact_ids": ["booking-api"],
            "template": "short",
            "custom_answers": 0,
            "ai_generated": True,
        }
        assert "Spring Boot" not in str(detail)


def test_record_keeps_the_ai_portfolio_choice_in_order(engine: Engine) -> None:
    """AI가 고른 포트폴리오는 제안서 행에 고른 차례대로 남는다. 감사 로그에는 이유를 두지
    않는다(ADR-101)."""
    from oax.application.portfolio_choice import ChosenPortfolio

    with Session(engine) as session, session.begin():
        job = Job(site="wishket", external_id="2", body="b", status="DRAFT_REQUESTED", version=1)
        session.add(job)
        session.flush()
        job_id = job.id
    draft = draft_proposal(FakeLlmAdapter([GOOD]), INPUT, FACTS)
    first = Portfolio("ble-web", "BLE 앱", None, {}, ("ble-app",))
    second = INPUT.portfolios[0]
    chosen = (
        ChosenPortfolio(first, "BLE 앱 경험이 맞는다."),
        ChosenPortfolio(second, "예약 웹을 만들었다."),
    )

    with Session(engine) as session, session.begin():
        proposal_id = record_proposal(
            session, job_id, draft, template_name="default", portfolio_choice=chosen
        )

    with Session(engine) as session:
        stored = session.get_one(Proposal, proposal_id)
        assert stored.portfolio_choice == [
            {"portfolio_id": "ble-web", "reason": "BLE 앱 경험이 맞는다."},
            {"portfolio_id": "booking-web", "reason": "예약 웹을 만들었다."},
        ]
        detail = session.scalars(select(AuditLogEntry)).one().detail
        assert "BLE 앱 경험" not in str(detail)


def test_always_facts_come_first_in_the_evidence() -> None:
    """팀 구성처럼 공고 경로 · 검색에 안 걸리는 사실도 늘 근거에 든다(ADR-102)."""
    from oax.application.proposal import gather_evidence
    from oax.domain.fit import OntologyFit

    evidence, _ = gather_evidence(OntologyFit(()), FACTS, (), always=("booking-api", "없는-사실"))

    assert [fact.id for fact in evidence] == ["booking-api"]


def test_a_draft_that_admits_no_experience_is_rewritten_once() -> None:
    """규칙은 지켰지만 없는 경험을 밝힌 초안은 번호만 알려 한 번 다시 쓴다(ADR-112)."""
    admits = as_output([*SENTENCES, sentence("직접 해 본 사례는 없지만 일정 안에 마치겠습니다.")])
    adapter = FakeLlmAdapter([admits, GOOD])

    draft = draft_proposal(adapter, INPUT, FACTS)

    assert len(adapter.requests) == 2
    note = adapter.requests[1].user_input.split("[이전 초안을 고칠 점]")[1]
    assert "4번째 문장" in note and "해 본 사례는 없지만 일정" not in note
    assert len(draft.sentences) == 3


@pytest.mark.parametrize(
    "rewrite",
    [as_output([*SENTENCES, sentence("비슷한 시스템을 구축했습니다.")]), {}],
    ids=["breaks-a-rule", "broken-output"],
)
def test_if_the_rewrite_fails_the_first_draft_stays(rewrite: dict[str, Any]) -> None:
    admits = as_output([*SENTENCES, sentence("직접 해 본 사례는 없지만 일정 안에 마치겠습니다.")])

    draft = draft_proposal(FakeLlmAdapter([admits, rewrite]), INPUT, FACTS)

    assert len(draft.sentences) == 4


def test_a_draft_that_calls_us_a_team_is_rewritten_once() -> None:
    """자기를 "팀"이라 부른 초안(소제목 포함)은 번호만 알려 한 번 다시 쓴다(ADR-116)."""
    team = {
        "paragraphs": [
            {"heading": "", "sentences": SENTENCES[:1]},
            {"heading": "저희 팀 구성", "sentences": SENTENCES[1:]},
        ]
    }
    adapter = FakeLlmAdapter([team, GOOD])

    draft = draft_proposal(adapter, INPUT, FACTS)

    note = adapter.requests[1].user_input.split("[이전 초안을 고칠 점]")[1]
    assert "2번째 문장(소제목 포함)이 지원자를 '팀'이라고 불렀다" in note
    assert "저희 팀 구성" not in note
    assert draft.sentences[1].heading == "수행 경험"


def test_a_paragraph_of_separate_sentences_is_rewritten_with_links() -> None:
    """문단 안 문장이 이음말 없이 따로 놓이면 번호만 알려 한 번 다시 쓴다(ADR-121)."""
    choppy = {
        "paragraphs": [
            {"heading": "", "sentences": SENTENCES[:1]},
            {
                "heading": "수행 경험",
                "sentences": [
                    SENTENCES[1],
                    sentence("관리자 화면은 Next.js로 만듭니다."),
                    sentence("주 1회 진행 상황을 공유합니다."),
                ],
            },
        ]
    }
    adapter = FakeLlmAdapter([choppy, GOOD])

    draft = draft_proposal(adapter, INPUT, FACTS)

    note = adapter.requests[1].user_input.split("[이전 초안을 고칠 점]")[1]
    assert "paragraphs의 2번째 문단은 문장들이 이음말 없이 따로 놓였다" in note
    assert "관리자 화면은" not in note
    assert len(draft.sentences) == 3
