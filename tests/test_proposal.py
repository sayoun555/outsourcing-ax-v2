"""제안서 작성기 시험(A-R9.2 · A-R17 · D19, ADR-018 · ADR-050). LLM은 가짜 어댑터로만 부른다."""

from collections.abc import Iterator
from dataclasses import replace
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
    "default", "안녕하세요, ○○입니다.\n\n[수행 경험]\n비슷한 일을 해 왔습니다."
)
"""뼈대(ADR-131): 1번 첫 인사, 2번 수행 경험."""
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
    sentence("주 1회 진행 상황을 공유하며 60일 안에 마치고, 이후 PDF 매뉴얼로 운영을 돕겠습니다."),
]


def paragraph(section: int, heading: str, sentences: list[dict[str, Any]]) -> dict[str, Any]:
    return {"section": section, "heading": heading, "sentences": sentences}


def as_output(sentences: list[dict[str, Any]]) -> dict[str, Any]:
    """LLM 출력 꼴(ADR-102 · ADR-131): 첫 문장은 1번 첫 인사 문단, 나머지는 2번 수행 경험 문단."""
    paragraphs = [paragraph(1, "", sentences[:1])]
    if sentences[1:]:
        paragraphs.append(paragraph(2, "수행 경험", sentences[1:]))
    return {"paragraphs": paragraphs}


GOOD = as_output(SENTENCES)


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


def test_middle_dots_never_reach_the_ai_or_the_draft() -> None:
    """사용자: "제안서 ai에게 ai가 주로 쓰는 점 같은게 보여 그런게 있으면 안돼"(ADR-180).

    AI가 보는 지시문 · 템플릿 · 본보기에도, AI가 낸 문장 · 소제목에도 가운뎃점이 남지 않는다.
    이음말 뒤 쉼표도 양쪽에서 지운다(ADR-183)."""
    dotted = replace(
        INPUT,
        template=ProposalTemplate(
            "default", "안녕하세요, ○○입니다.\n\n[수행 경험]\n- 기능 · 구현: 설명"
        ),
        style_examples=("예약 · 결제 화면을 고치며, 다듬은 글",),
    )
    output = {
        "paragraphs": [
            paragraph(1, "", [sentence("안녕하세요, 병원 예약·결제 웹 공고를 보고 지원합니다.")]),
            paragraph(
                2,
                "수행 경험 · 계획",
                [
                    sentence(
                        "Spring Boot로 병원 예약 API를 만들어 납품했습니다.",
                        "claim",
                        ["booking-api"],
                    ),
                    sentence(
                        "예약 — 알림 — 정산 화면을 만들며, 이후 PDF 매뉴얼로 운영을 돕겠습니다."
                    ),
                ],
            ),
        ]
    }
    adapter = FakeLlmAdapter([output])

    draft = draft_proposal(adapter, dotted, FACTS)

    (request,) = adapter.requests
    assert "·" not in request.system_prompt
    assert "·" not in request.user_input
    assert "[수행 경험]\n- 기능/구현: 설명" in request.user_input
    assert "예약/결제 화면을 고치며 다듬은 글" in request.user_input  # 이음말 쉼표도 뺀다(ADR-183)
    assert draft.sentences[0].text == "안녕하세요, 병원 예약/결제 웹 공고를 보고 지원합니다."
    assert draft.sentences[1].heading == "수행 경험/계획"
    assert draft.sentences[2].text.startswith(
        "예약 — 알림 — 정산 화면을 만들며 이후"  # 이음말 뒤 쉼표는 지운다(ADR-183)
    )  # 줄표는 둔다(ADR-181)
    assert "·" not in draft.text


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
    three = replace(
        INPUT, template=ProposalTemplate("default", "안녕하세요.\n[이해한 내용]\n[수행 경험]")
    )
    output = {
        "paragraphs": [
            paragraph(1, "", [sentence("# 병원 예약 웹 **제안서**"), sentence("---")]),
            paragraph(2, "### 1. 이해한 내용", SENTENCES[:1]),
            paragraph(3, "", []),
            paragraph(3, "**2. 수행 경험**", SENTENCES[1:]),
        ],
    }

    draft = draft_proposal(FakeLlmAdapter([output]), three, FACTS)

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


# 구성 = 첫 인사 + 의뢰인 요청 차례(ADR-131 · ADR-144 · ADR-150)

OUTLINED = replace(
    INPUT,
    body="병원 예약 웹입니다.\n제안 포함 필수 사항\n\n수행 경험\n진행 방식",
    template=ProposalTemplate(
        "default",
        "# 예전 제안서\n\n### 1. 지원 내용\n**1. 핵심 제안**\n- **라벨:** 설명",
    ),
)
"""구성: 1 첫 인사 · 2 R1 수행 경험 · 3 R2 진행 방식. 템플릿은 꾸밈의 본보기라 구성을 정하지
않는다."""


def test_the_prompt_lists_the_request_outline_and_uses_the_template_for_style() -> None:
    adapter = FakeLlmAdapter([outlined()])

    draft_proposal(adapter, OUTLINED, FACTS)

    user_input = adapter.requests[0].user_input
    assert (
        "[제안서 구성]\n1. (소제목 없음) 첫 인사와 핵심 제안\n2. R1: 수행 경험\n3. R2: 진행 방식"
        in user_input
    )
    assert "[의뢰인 요청]\nR1: 수행 경험\nR2: 진행 방식" in user_input
    system = adapter.requests[0].system_prompt
    assert "[제안서 구성]은 첫 인사 뒤에 의뢰인 요청을 공고에 나온 차례대로" in system
    assert "[템플릿]은 꾸밈의 기준이다" in system and "템플릿 구성" not in system
    # 말투 본보기는 어미 · 길이만이다. 꾸밈(목록 · 핵심 먼저)은 템플릿이 정한다(ADR-161).
    assert "본보기가 줄글이어도 꾸밈(목록/핵심 먼저)은 [템플릿]을 따른다" in system


def outlined(**headings: str) -> dict[str, Any]:
    """OUTLINED의 구성(1 첫 인사 · 2 수행 경험 · 3 진행 방식)을 지킨 출력."""
    return {
        "paragraphs": [
            paragraph(1, "", SENTENCES[:1]),
            paragraph(2, headings.get("second", "병원 예약 수행 경험"), SENTENCES[1:2]),
            paragraph(3, headings.get("third", "진행 방식"), SENTENCES[2:]),
        ]
    }


def test_a_draft_that_follows_the_outline_keeps_its_headings() -> None:
    draft = draft_proposal(FakeLlmAdapter([outlined()]), OUTLINED, FACTS)

    assert [(s.paragraph, s.heading) for s in draft.sentences] == [
        (0, None),
        (1, "병원 예약 수행 경험"),
        (2, "진행 방식"),
    ]


def test_a_missing_request_section_is_rewritten_once_without_the_posting_text() -> None:
    missing = {"paragraphs": [paragraph(1, "", SENTENCES[:1]), paragraph(2, "경험", SENTENCES[1:])]}
    adapter = FakeLlmAdapter([missing, outlined()])

    draft_proposal(adapter, OUTLINED, FACTS)

    reason = adapter.requests[1].user_input.split("[이전 초안이 거부된 이유]")[1]
    assert "[제안서 구성]의 문단이 빠졌다: 3번(R2)" in reason
    assert "진행 방식" not in reason  # 요청 글(공고 글)은 이유에 넣지 않는다(S9)


@pytest.mark.parametrize(
    ("sections", "message"),
    [
        ([1, 3, 2], "차례가 \\[제안서 구성\\]과 다르다: 1 → 3 → 2"),
        ([1, 2, 9], "section 9은 \\[제안서 구성\\]에 없다"),
        ([1, 2, 3, 2], "차례가"),
    ],
)
def test_a_draft_that_breaks_the_outline_twice_is_rejected(
    sections: list[int], message: str
) -> None:
    parts = [SENTENCES[:1], SENTENCES[1:2], SENTENCES[2:3], [sentence("덧붙이는 문장입니다.")]]
    output = {
        "paragraphs": [
            paragraph(section, "", part) for section, part in zip(sections, parts, strict=False)
        ]
    }

    with pytest.raises(CitationRejectedError, match=message):
        draft_proposal(FakeLlmAdapter([output, output]), OUTLINED, FACTS)


def test_a_section_may_hold_several_paragraphs_with_their_own_headings() -> None:
    """한 구성 안의 문단은 합치지 않는다(ADR-144). 구성의 첫 문단이 소제목을 비우면 그 요청 글을
    소제목으로 단다."""
    output = {
        "paragraphs": [
            paragraph(1, "인사", SENTENCES[:1]),
            paragraph(2, "", SENTENCES[1:2]),
            paragraph(3, "", SENTENCES[2:]),
            paragraph(3, "또 소제목", [sentence("이어지는 진행 문장입니다.")]),
            paragraph(3, "", [sentence("소제목 없이 이어지는 문단입니다.")]),
        ]
    }

    draft = draft_proposal(FakeLlmAdapter([output]), OUTLINED, FACTS)

    assert [(s.paragraph, s.heading) for s in draft.sentences][:5] == [
        (0, None),
        (1, "수행 경험"),
        (2, "진행 방식"),
        (3, "또 소제목"),
        (4, None),
    ]


def test_the_template_does_not_decide_the_structure() -> None:
    """템플릿에 소제목이 많아도 요청이 없는 공고는 구성을 검사하지 않는다(ADR-150)."""
    many = replace(
        INPUT,
        template=ProposalTemplate("default", "### 1. 가\n글\n\n### 2. 나\n글\n\n### 3. 다\n글"),
    )
    output = {"paragraphs": [paragraph(1, "", SENTENCES)]}
    adapter = FakeLlmAdapter([output])

    draft = draft_proposal(adapter, many, FACTS)

    assert len(draft.sentences) == 3
    assert "[제안서 구성]\n(없음)" in adapter.requests[0].user_input


def test_a_long_opening_or_a_crowded_paragraph_is_rewritten_once() -> None:
    """첫 문단 제안 문장이 140자를 넘거나, 한 문단이 나열을 빼고 다섯 문장을 넘으면 번호만 알려
    한 번 다시 쓴다(ADR-144)."""
    long_opening = as_output(
        [
            sentence(
                "안녕하세요. "
                # 가운뎃점이 바뀌면 글이 짧아진다(ADR-182). 넉넉히 140자를 넘게 6번 잇는다.
                + "지도 · 사진 · 댓글을 30일 안에 만드는 구성을 " * 6
                + "제안드립니다."
            )
        ]
        + SENTENCES[1:]
    )
    crowded = as_output(
        SENTENCES[:2] + [sentence(f"{n}번째 진행 설명입니다.") for n in range(1, 6)]
    )
    listed = as_output(SENTENCES[:2] + [sentence(f"- {n}주차 작업") for n in range(1, 8)])

    for draft_output, expected in [
        (long_opening, "첫 문단의 1번째("),
        (crowded, "2번째 문단(6문장)이 덩어리다"),
    ]:
        adapter = FakeLlmAdapter([draft_output, GOOD])
        draft_proposal(adapter, INPUT, FACTS)
        note = adapter.requests[1].user_input.split("[이전 초안을 고칠 점]")[1]
        assert expected in note
    # 나열 항목("- …")은 문장 수에 넣지 않는다.
    adapter = FakeLlmAdapter([listed])
    draft_proposal(adapter, INPUT, FACTS)
    assert len(adapter.requests) == 1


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
            paragraph(1, "", SENTENCES[:1]),
            paragraph(2, "저희 팀 구성", SENTENCES[1:]),
        ],
    }
    adapter = FakeLlmAdapter([team, GOOD])

    draft = draft_proposal(adapter, INPUT, FACTS)

    note = adapter.requests[1].user_input.split("[이전 초안을 고칠 점]")[1]
    assert "2번째 문장(소제목 포함)이 지원자를 '팀'이라고 불렀다" in note
    assert "저희 팀 구성" not in note
    assert draft.sentences[1].heading == "수행 경험"


def test_an_opening_that_restates_the_posting_is_rewritten_once() -> None:
    """사용자: "이런 이해하고를 굳이 넣을 필요 있을까? 그냥 제안 그거만 있으면 되지"(ADR-136)."""
    restating = as_output(
        [
            sentence(
                "안녕하세요. 병원 예약 웹을 새로 만드는 일로 이해하고, Spring Boot 중심 구현을 "
                "제안드립니다."
            ),
            *SENTENCES[1:],
        ]
    )
    adapter = FakeLlmAdapter([restating, GOOD])

    draft = draft_proposal(adapter, INPUT, FACTS)

    note = adapter.requests[1].user_input.split("[이전 초안을 고칠 점]")[1]
    assert "1번째 문장이 첫 문단에서 공고를 어떻게 이해했는지 되풀이했다" in note
    assert "병원 예약 웹을 새로" not in note
    assert draft.sentences[0].text == SENTENCES[0]["text"]
    assert "이해하고" not in adapter.requests[0].system_prompt.split("1번 문단은")[1].split("꼴")[0]


def test_source_code_is_mentioned_only_when_asked() -> None:
    """소스코드는 물을 때만, 물으면 "원하시면 양도"(ADR-147). 일반 "물은 것만" 규칙은 넣지 않는다
    (ADR-149: 무엇을 쓸지는 템플릿이 정한다)."""
    from oax.application.proposal import SYSTEM_PROMPT

    assert "원하시면 양도해 드리며 작업 중에는 저희 git 저장소에서 관리합니다.'" in SYSTEM_PROMPT
    assert "묻지 않으면" in SYSTEM_PROMPT
    assert "의뢰인이 묻지 않은 것은 쓰지 않는다" not in SYSTEM_PROMPT
    assert "'오픈 후 6개월간 A/S를 드리며 기능 추가는 별도로 협의합니다.'" in SYSTEM_PROMPT


def test_a_platform_the_client_did_not_ask_for_is_rewritten_once() -> None:
    """사용자: "카페24나 워드프로세스 같은 플랫폼 이런건 상대가 요구 하지 않는 이상 절대
    추천하도록 하게 하지마"(ADR-151). 지난 경력(claim)에 나오는 이름은 추천이 아니다."""
    from oax.application.proposal import SYSTEM_PROMPT, platform_issues
    from oax.domain.cited_text import CitedSentence, SentenceKind

    recommends = as_output(
        [*SENTENCES, sentence("관리가 쉬운 워드프레스로 만드는 방법을 권합니다.")]
    )
    adapter = FakeLlmAdapter([recommends, GOOD])

    draft_proposal(adapter, INPUT, FACTS)

    note = adapter.requests[1].user_input.split("[이전 초안을 고칠 점]")[1]
    assert "4번째 문장이 의뢰인이 요구하지 않은 플랫폼(워드프레스)을 권했다" in note
    assert "관리가 쉬운" not in note

    general = CitedSentence("카페24 스킨으로 빠르게 여는 방법을 권합니다.", SentenceKind.GENERAL)
    claim = CitedSentence("카페24 스킨 전환을 납품했습니다.", SentenceKind.CLAIM, ("x",))
    # 공고가 그 플랫폼을 말하면 권해도 된다(Cafe24 영문 · 대소문자도 같다).
    assert platform_issues((general,), "Cafe24 쇼핑몰 스킨 수정") == ()
    assert platform_issues((general,), "반도체 회사 소개 웹사이트") != ()
    assert platform_issues((claim,), "반도체 회사 소개 웹사이트") == ()
    assert "카페24, 워드프레스, 아임웹, Wix 같은 사이트 제작 플랫폼은" in SYSTEM_PROMPT


def test_supabase_is_named_only_when_the_client_names_it() -> None:
    """사용자(2026-12-04): "슈퍼베이스 저게 너무 강해서 툭하면 나와 심지어 출가만 슈퍼 베이스로
    해놨는데 지목 안 해도 슈퍼 베이스가 나와"(ADR-159). 운영 초안 75개 중 25개가 공고에 없는
    Supabase를 말했고 대부분 경력 문장이었다. 그래서 카페24 규칙(ADR-151)과 달리 경력 문장도
    본다."""
    from oax.application.proposal import SYSTEM_PROMPT
    from oax.domain.cited_text import CitedSentence, SentenceKind, asked_only_issues

    name_drops = as_output(
        [
            *SENTENCES[:2],
            sentence(
                "AWS · Google Cloud · Supabase 같은 클라우드로 서비스를 배포해 왔습니다.",
                "claim",
                ["booking-api"],
            ),
            SENTENCES[2],
        ]
    )
    adapter = FakeLlmAdapter([name_drops, GOOD])

    draft = draft_proposal(adapter, INPUT, FACTS)

    note = adapter.requests[1].user_input.split("[이전 초안을 고칠 점]")[1]
    assert "3번째 문장(소제목 포함)이 공고에 없는 Supabase를 말했다" in note
    assert "AWS/Google Cloud" in note and "배포해 왔습니다" not in note  # 문장 글은 넣지 않는다
    assert "Supabase" not in " ".join(s.text for s in draft.sentences)

    claim = CitedSentence("Next.js와 Supabase로 웹앱을 납품했습니다.", SentenceKind.CLAIM, ("x",))
    heading = CitedSentence(
        "배포는 이렇게 합니다.", SentenceKind.GENERAL, heading="슈퍼베이스 배포"
    )
    assert asked_only_issues((claim,), "병원 예약 웹을 만든다") != ()  # 경력 문장도 본다
    assert asked_only_issues((heading,), "병원 예약 웹을 만든다") != ()  # 소제목 · 한글 표기도
    assert asked_only_issues((claim,), "백엔드는 supabase를 씁니다") == ()  # 공고가 말하면 괜찮다
    assert "Supabase는 공고나 질문이 Supabase를 말할 때만 쓴다" in SYSTEM_PROMPT


def test_a_prose_draft_from_a_list_template_is_rewritten_once() -> None:
    """사용자(2026-12-04): "학원별 QR 여기 초안 만들어 놨거든? 이젠 아에 템플릿을 안보는거야?"
    (ADR-161). 템플릿이 '- 라벨: 설명' 목록으로 쓰는데 초안이 줄글이면 한 번 다시 쓰게 한다."""
    from oax.application.proposal import template_style_issues
    from oax.domain.cited_text import CitedSentence, SentenceKind

    list_template = (
        "핵심 제안: 예약 웹을 만듭니다.\n"
        "- **Frontend:** **Next.js** / 반응형\n"
        "- **Backend:** Spring Boot / 안정성\n"
        "• 구현 전략: 모듈로 나눕니다.\n"
    )
    prose = [CitedSentence("화면은 Next.js로 만들겠습니다.", SentenceKind.GENERAL)] * 4
    labeled = [
        CitedSentence(f"- {label}: 설명합니다.", SentenceKind.GENERAL)
        for label in ("화면", "서버", "일정")
    ]

    (issue,) = template_style_issues(prose, list_template)
    assert "'- 라벨: 설명' 꼴 목록이 0줄뿐이다" in issue
    assert template_style_issues([*prose, *labeled], list_template) == ()
    assert template_style_issues(prose, "안녕하세요.\n줄글로만 쓴 템플릿입니다.") == ()

    adapter = FakeLlmAdapter([GOOD, GOOD])
    draft_proposal(adapter, replace(INPUT, template=ProposalTemplate("목록", list_template)), FACTS)
    assert len(adapter.requests) == 2  # GOOD에는 목록이 없어 한 번 다시 쓴다
    assert "'- 라벨: 설명' 꼴 목록이 0줄뿐이다" in adapter.requests[1].user_input


def test_quoted_policy_sentences_are_whole_polite_sentences() -> None:
    """지시 안 따옴표 예문을 AI가 그대로 옮긴다(knowhow 2절). 2026-12-02 7번 초안이 "… 저장소에서
    관리한다 오픈 후 6개월 …"처럼 반말 예문을 옮겨 다음 문장과 붙였다(ADR-152). 예문은 마침표로
    끝나는 존댓말 문장이어야 한다."""
    import re

    from oax.application.proposal import SYSTEM_PROMPT

    for quoted in re.findall(r"그대로 한 문장으로 쓴다: '([^']+)'", SYSTEM_PROMPT):
        assert quoted.endswith("니다."), quoted
