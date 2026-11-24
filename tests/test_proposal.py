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
from oax.domain.portfolio_pick import PortfolioPick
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
        PortfolioPick(
            Portfolio("booking-web", "병원 예약 웹", "https://github.com/me/booking", {}, ("x",)),
            100,
            (),
            (),
        ),
    ),
)


def sentence(text: str, kind: str = "general", fact_ids: list[str] | None = None) -> dict[str, Any]:
    return {"text": text, "kind": kind, "fact_ids": fact_ids or []}


GOOD = {
    "sentences": [
        sentence("안녕하세요, 병원 예약 웹 공고를 보고 지원합니다."),
        sentence("Spring Boot로 병원 예약 API를 만들어 납품했습니다.", "claim", ["booking-api"]),
        sentence("주 1회 진행 상황을 공유하며 60일 안에 마치겠습니다."),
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
    assert "https://github.com/me/booking" in request.user_input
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
                GOOD["sentences"][0],
                sentence("예약 API를 납품했습니다.", "claim"),
                GOOD["sentences"][2],
            ],
            "인용한 사실이 없다",
        ),
        (
            [GOOD["sentences"][0], sentence("결제를 붙였습니다.", "claim", ["unreviewed"])]
            + [GOOD["sentences"][2]],
            "검수 안 된 사실",
        ),
        (
            [GOOD["sentences"][0], sentence("결제를 붙였습니다.", "claim", ["ghost"])]
            + [GOOD["sentences"][2]],
            "없는 사실",
        ),
        (
            [GOOD["sentences"][0], sentence("비슷한 시스템을 구축했습니다."), GOOD["sentences"][2]],
            "일반 문장으로 왔다",
        ),
        (GOOD["sentences"][:2], "3문장보다 짧다"),
        (
            [*GOOD["sentences"], sentence("연락은 010-9999-8888로 주세요.")],
            "전화번호나 이메일",
        ),
        ([*GOOD["sentences"], sentence("가" * 4_000)], "4,000자를 넘는다"),
    ],
)
def test_rule_breaking_draft_is_rejected(sentences: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(CitationRejectedError, match=message):
        draft_proposal(FakeLlmAdapter([{"sentences": sentences}]), INPUT, FACTS)


@pytest.mark.parametrize(
    "output",
    [{}, {"sentences": "글"}, {"sentences": [{"text": "x", "kind": "claim"}]}],
)
def test_broken_output_is_a_format_failure(output: dict[str, Any]) -> None:
    with pytest.raises(MalformedLlmOutputError):
        draft_proposal(FakeLlmAdapter([output]), INPUT, FACTS)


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
