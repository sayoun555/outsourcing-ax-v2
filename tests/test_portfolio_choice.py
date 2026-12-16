"""포트폴리오 AI 선택 시험(ADR-101). LLM은 가짜 어댑터로만 부른다."""

from typing import Any

import pytest

from oax.application.portfolio_choice import (
    MAX_CANDIDATES,
    MAX_REASON_CHARS,
    PORTFOLIO_CHOICE_PURPOSE,
    ChoiceInput,
    ChoiceRequirement,
    choice_candidates,
    choose_portfolios,
    facts_within,
    open_for_posting,
    own_fact_ids,
    posting_text,
    stored_choice,
)
from oax.domain.facts import Fact, FactGraph
from oax.domain.job import Site
from oax.domain.portfolio import Portfolio, PortfolioCatalog
from oax.domain.portfolio_pick import PortfolioPick
from oax.infrastructure.db.models import Proposal
from oax.infrastructure.llm.adapter import MalformedLlmOutputError
from oax.infrastructure.llm.fake import FakeLlmAdapter

FACTS = FactGraph(
    (
        Fact("booking-api", "Spring Boot로 병원 예약 API를 만들어 납품했다", 1, "예약 API", True),
        Fact("brand-ui", "브랜드 웹사이트 UI를 디자인했다", 2, "브랜드 UI", True),
        Fact("secret-draft", "검수 전 사실 문장", 3, "검수 전", False),
    )
)
BOOKING = Portfolio("booking-web", "병원 예약 웹", None, {Site.WISHKET: "111"}, ("booking-api",))
DESIGN = Portfolio(
    "design-site",
    "디자인 포트폴리오",
    "https://example.com/design",
    {Site.WISHKET: "222"},
    ("brand-ui", "secret-draft"),
    summary="카페 · 쇼핑몰 브랜드 웹 화면을 디자인했다",
)
LMS = Portfolio("lms", "LMS 강의 플랫폼", None, {}, ("booking-api",))
CATALOG = PortfolioCatalog((DESIGN, LMS, BOOKING))
RULE_PICKS = (PortfolioPick(BOOKING, 60, (), (1,)),)
JOB = ChoiceInput(
    title="카페 브랜드 웹사이트 리뉴얼",
    body="카페 브랜드 웹사이트를 새로 디자인한다. 문의: 010-1234-5678",
    requirements=(ChoiceRequirement("domain", "카페 브랜드 웹"),),
)


DESIGN_REASON = "브랜드 웹 UI를 디자인한 경험이 맞는다."


def pick(portfolio_id: str, reason: str = DESIGN_REASON) -> dict[str, str]:
    return {"portfolio_id": portfolio_id, "reason": reason}


def choose(output: dict[str, Any]) -> Any:
    return choose_portfolios(
        FakeLlmAdapter([output]), JOB, rule_picks=RULE_PICKS, catalog=CATALOG, facts=FACTS
    )


# 후보


def test_candidates_put_rule_picks_first_then_the_rest_of_the_catalog() -> None:
    assert [p.id for p in choice_candidates(RULE_PICKS, CATALOG)] == [
        "booking-web",
        "design-site",
        "lms",
    ]


def test_candidates_are_capped() -> None:
    many = PortfolioCatalog(
        tuple(Portfolio(f"p{n}", f"포트폴리오 {n}", None, {}, ("x",)) for n in range(15))
    )

    assert len(choice_candidates((), many)) == MAX_CANDIDATES


# 고르기


def test_choice_keeps_ai_order_and_reasons() -> None:
    adapter = FakeLlmAdapter(
        [{"picks": [pick("design-site"), pick("booking-web", "예약 웹을 만들었다.")]}]
    )

    chosen = choose_portfolios(adapter, JOB, rule_picks=RULE_PICKS, catalog=CATALOG, facts=FACTS)

    assert [(c.portfolio.id, c.reason) for c in chosen] == [
        ("design-site", DESIGN_REASON),
        ("booking-web", "예약 웹을 만들었다."),
    ]
    assert chosen[0].site_number(Site.WISHKET) == "222"
    (request,) = adapter.requests
    assert request.purpose == PORTFOLIO_CHOICE_PURPOSE
    # 후보마다 제목 · 설명 · 검수된 관련 사실을 준다. 규칙 추천이 먼저이고 표시가 붙는다.
    assert "카페 · 쇼핑몰 브랜드 웹 화면을 디자인했다" in request.user_input
    assert "브랜드 웹사이트 UI를 디자인했다" in request.user_input
    assert "검수 전 사실 문장" not in request.user_input
    assert "규칙 추천: 1순위(근거 경로 점수 60)" in request.user_input
    assert request.user_input.index("booking-web") < request.user_input.index("design-site")
    # 공고 글은 stdin으로만 간다(COMMON §3).
    assert "카페 브랜드 웹사이트" in request.user_input
    assert "010-1234-5678" not in request.system_prompt
    schema_ids = request.output_schema["properties"]["picks"]["items"]["properties"]
    assert schema_ids["portfolio_id"]["enum"] == ["booking-web", "design-site", "lms"]


def test_empty_choice_is_allowed() -> None:
    assert choose({"picks": []}) == ()


def test_empty_catalog_makes_no_call() -> None:
    adapter = FakeLlmAdapter([])

    chosen = choose_portfolios(adapter, JOB, rule_picks=(), catalog=PortfolioCatalog(), facts=FACTS)

    assert chosen == ()
    assert adapter.requests == []


@pytest.mark.parametrize(
    ("output", "message"),
    [
        ({}, "picks 목록이 없다"),
        ({"picks": "design-site"}, "picks 목록이 없다"),
        ({"picks": ["design-site"]}, "1번째 항목이 묶음이 아니다"),
        ({"picks": [{"portfolio_id": "design-site"}]}, "portfolio_id · reason 글이 없다"),
        ({"picks": [pick("ghost-portfolio")]}, "1번째 항목의 portfolio_id가 후보에 없다"),
        ({"picks": [pick("design-site"), pick("design-site")]}, "2번째 항목이 앞 항목과 같은"),
        ({"picks": [pick("design-site", "   ")]}, "reason이 비었다"),
        (
            {"picks": [pick("design-site", "가" * (MAX_REASON_CHARS + 1))]},
            f"reason이 {MAX_REASON_CHARS}자를 넘는다",
        ),
        ({"picks": [pick("design-site", "연락은 010-9999-8888로.")]}, "전화번호나 이메일"),
        (
            {"picks": [pick("design-site"), pick("booking-web"), pick("lms"), pick("lms")]},
            "3개를 넘는다",
        ),
    ],
)
def test_invalid_choice_is_a_format_failure(output: dict[str, Any], message: str) -> None:
    with pytest.raises(MalformedLlmOutputError, match=message) as caught:
        choose(output)

    # 모델이 쓴 값(id · 이유 글)은 실패 이유에 넣지 않는다(S9).
    assert "ghost-portfolio" not in str(caught.value)
    assert "010-9999-8888" not in str(caught.value)


def test_reason_whitespace_is_collapsed() -> None:
    (chosen,) = choose({"picks": [pick("lms", "  강의 플랫폼을\n만들었다.  ")]})

    assert chosen.reason == "강의 플랫폼을 만들었다."


# 저장된 선택 읽기


def test_stored_choice_follows_the_current_catalog() -> None:
    proposal = Proposal(
        job_id=1,
        sentences=[],
        portfolio_choice=[pick("removed-one"), pick("design-site", "이유")],
    )

    chosen = stored_choice(proposal, CATALOG)

    assert chosen is not None
    assert [(c.portfolio.id, c.reason) for c in chosen] == [("design-site", "이유")]
    assert stored_choice(Proposal(job_id=1, sentences=[]), CATALOG) is None
    assert stored_choice(None, CATALOG) is None
    assert stored_choice(Proposal(job_id=1, sentences=[], portfolio_choice=[]), CATALOG) == ()


def test_facts_tied_only_to_unchosen_portfolios_are_left_out() -> None:
    """사용자(2026-12-04): "고른걸로 초안 만들기 버튼 계속 선택도 안한 포폴이 들어가고"(ADR-160).
    운영 공고 64는 출가씨앗을 고르지 않았는데 본문이 출가씨앗 경험(event-mobile-webapp)을
    인용했다."""
    facts = FactGraph(
        (
            Fact("team", "프론트 · 백엔드 · 디자이너 3명이다", 1, "팀", True),
            Fact("main-stack", "Spring Boot · Next.js가 주력이다", 2, "스택", True),
            Fact("event-webapp", "출가씨앗 모바일 웹앱을 만들었다", 3, "출가씨앗", True),
            Fact("app-two", "앱 외주 2건을 했다", 4, "앱 외주", True),
        )
    )
    lms = Portfolio("lms", "LMS", None, {}, ("main-stack",))
    chulga = Portfolio("chulga", "출가씨앗", None, {}, ("main-stack", "event-webapp"))
    godsung = Portfolio("godsung", "갓성비", None, {}, ("app-two",))
    catalog = PortfolioCatalog((lms, chulga, godsung))

    kept = facts_within(facts, catalog, (lms,), keep=("app-two",))

    assert [fact.id for fact in kept.facts] == ["team", "main-stack", "app-two"]
    # 어느 포트폴리오에도 묶이지 않은 것(team)은 둔다. 여럿에 묶인 것(main-stack)은 하나라도 고르면
    # 둔다. 늘 넣는 사실(app-two)은 고르지 않아도 둔다. 출가씨앗에만 묶인 경험은 뺀다.
    assert [fact.id for fact in facts_within(facts, catalog, ()).facts] == ["team"]


def test_own_facts_of_the_chosen_portfolios_come_in_their_order() -> None:
    """고른 포트폴리오에만 묶인 경험을 고른 차례대로 근거 앞에 둔다. 공통 기술(여럿에 묶임)은 경로 ·
    검색으로 들어오니 여기서 넣지 않는다(ADR-160)."""
    lms = Portfolio("lms", "LMS", None, {}, ("main-stack", "lms-video"))
    chulga = Portfolio("chulga", "출가씨앗", None, {}, ("main-stack", "event-webapp"))
    catalog = PortfolioCatalog((lms, chulga))

    assert own_fact_ids(catalog, (chulga, lms)) == ("event-webapp", "lms-video")
    assert own_fact_ids(catalog, ()) == ()


def test_a_gated_portfolio_and_its_own_facts_stay_out_unless_the_posting_asks() -> None:
    """사용자(2026-12-16): "왜 자꾸 관리자 화면에서 출가씨앗이 나오는건데"(ADR-172). 출가씨앗
    사실의 "관리자 화면"이 관리자 페이지 공고마다 경로를 만들었다. 출가씨앗에만 묶인 경험은 빼고,
    다른 포트폴리오와 함께 묶인 클라우드 사실은 둔다."""
    facts = FactGraph(
        (
            Fact("team", "팀 3명", 1, "팀", True),
            Fact("cloud", "AWS · Google Cloud · Supabase로 배포한다", 2, "클라우드", True),
            Fact("event-webapp", "행사 웹앱과 관리자 화면을 Supabase로 만들었다", 3, "출가", True),
        )
    )
    lms = Portfolio("lms", "LMS", None, {}, ("cloud",))
    chulga = Portfolio(
        "chulga-seed", "출가씨앗", None, {}, ("cloud", "event-webapp"), only_when=("supabase",)
    )
    catalog = PortfolioCatalog((lms, chulga))

    admin = posting_text("관리자 페이지 개발", "회원 · 주문 관리자 화면", ["관리자 페이지"], [])
    opened, kept = open_for_posting(catalog, facts, admin, keep=("team",))
    assert [p.id for p in opened.portfolios] == ["lms"]
    assert [f.id for f in kept.facts] == ["team", "cloud"]

    asked = posting_text("관리자 페이지", "백엔드는 Supabase", [], ["Supabase 써 보셨나요?"])
    opened, kept = open_for_posting(catalog, facts, asked)
    assert (opened, kept) == (catalog, facts)


def test_question_labels_count_as_the_posting() -> None:
    chulga = Portfolio("chulga-seed", "출가씨앗", None, {}, ("x",), only_when=("슈퍼베이스",))
    text = posting_text("웹앱", "본문", [], ["슈퍼베이스 경험이 있나요?"])
    assert chulga.is_open_for(text)
