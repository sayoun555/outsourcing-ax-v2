"""금액 협의 공고의 지원 금액 추천 시험(ADR-175, `docs/design/bid-suggestion.md` 연산 명세).

사용자(2026-12-18): "금액 협의는 내용에 따라 나와야해 예를들어 서버라도 난이도에 따라 달라야하고
카페24도 카페 24대로 달라야하고 기타 등등" → "시장 + 난이도".
"""

from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.market import load_bid_suggestion, stated_budget_won
from oax.domain.bid_suggestion import difficulty, suggest_bid, work_types
from oax.domain.listing import SkipReason
from oax.domain.market import MarketListing
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, Job, Requirement
from oax.infrastructure.db.models import MarketListing as MarketListingRecord
from oax.web.app import create_app

TODAY = date(2026, 12, 18)


def peer(title: str, man: int, period: str = "60일", *, category: str = "개발", reason=None):
    return MarketListing(
        "wishket", TODAY, category, f"{man:,}만원", period, (), reason, None, False, title
    )


def suggest(title: str, peers, *, reqs=(), features: int = 0, period: str | None = "60일"):
    return suggest_bid(
        title=title,
        requirement_texts=list(reqs),
        feature_count=features,
        category="개발",
        period_text=period,
        peers=peers,
    )


# 유형


def test_specific_types_come_first() -> None:
    """카페24 쇼핑몰은 카페24로 먼저 본다. 앱 + 서버면 앱이 먼저다(WORK_TYPES 차례)."""
    assert [t.id for t in work_types("카페24 쇼핑몰 리뉴얼")][:2] == ["cafe24", "shopping-mall"]
    assert [t.id for t in work_types("배달 앱과 백엔드 서버 개발")] == ["app", "backend"]
    assert [t.id for t in work_types("Cafe24 스킨 수정")] == ["cafe24"]
    assert work_types("RAID 설정") == ()  # "AI"가 낱말 안에 있으면 AI가 아니다


# 난이도


@pytest.mark.parametrize(
    ("text", "features", "position"),
    [
        ("회사 소개 홈페이지", 0, "낮음"),
        ("예약 앱: 결제 · 푸시 알림 · 관리자 페이지", 3, "중간"),
        ("매칭 앱: 결제 · 본인인증 · 소셜 로그인 · 채팅 · 정산 · 관리자 · 전자서명", 12, "높음"),
    ],
)
def test_difficulty_picks_the_position(text: str, features: int, position: str) -> None:
    level = difficulty(text, feature_count=features, types=work_types(text))
    assert level.position == position


def test_difficulty_reasons_are_shown_as_found() -> None:
    text = "웹과 앱(안드로이드 · iOS) 쇼핑몰, PG 결제 연동"
    level = difficulty(text, feature_count=5, types=work_types(text))
    assert level.reasons == ("결제", "웹 + 앱", "안드로이드 + iOS", "기능 5개")
    assert level.score == 4


# 금액


SERVER = [peer(f"API 서버 개발 {n}", man) for n, man in enumerate((300, 400, 500, 800, 1200))]
CAFE24 = [peer(f"카페24 스킨 {n}", man) for n, man in enumerate((100, 150, 200, 300, 400))]


def test_server_and_cafe24_get_their_own_ranges() -> None:
    """같은 협의 공고라도 유형마다 다른 범위에서 고른다."""
    server = suggest("결제 API 서버 구축", SERVER + CAFE24)
    cafe24 = suggest("카페24 쇼핑몰 스킨 수정", SERVER + CAFE24)
    assert server is not None and cafe24 is not None
    assert (server.basis, server.median) == ("서버 · 백엔드", 5_000_000)
    assert (cafe24.basis, cafe24.median) == ("카페24", 2_000_000)


def test_period_band_narrows_only_with_ten_peers() -> None:
    """7건뿐인 기간대의 중앙이 튀었다(운영 #90: 앱 · 91~180일 중앙 1억). 10건부터 좁힌다."""
    long_ones = [peer(f"API 서버 {n}", 2000 + n * 100, "120일") for n in range(10)]
    short_ones = [peer(f"API 서버 짧은 {n}", 300, "30일") for n in range(5)]
    narrowed = suggest("API 서버 개발", long_ones + short_ones, period="120일")
    assert narrowed is not None and (narrowed.basis, narrowed.count) == (
        "서버 · 백엔드 · 91~180일",
        10,
    )
    too_few = suggest("API 서버 개발", long_ones[:7] + short_ones, period="120일")
    assert too_few is not None and too_few.basis == "서버 · 백엔드"


def test_type_comes_from_the_title_not_the_requirements() -> None:
    """요구에 흔한 "관리자"가 유형을 바꾸지 않는다(운영 #89: 서버 보안 점검이 관리자 시스템으로
    갔다). 요구는 난이도에만 쓴다."""
    internal = [peer(f"ERP 관리자 시스템 {n}", 3000) for n in range(5)]
    result = suggest("PHP 웹 서버 보안 점검", SERVER + internal, reqs=["관리자 계정 권한 점검"])
    assert result is not None and result.basis == "서버 · 백엔드"
    assert "관리자" in result.difficulty.reasons


def test_harder_work_sits_higher_in_the_same_range() -> None:
    easy = suggest("API 서버 개발", SERVER)
    hard = suggest(
        "API 서버 개발",
        SERVER,
        reqs=["결제 · 본인인증 · 소셜 로그인 · 채팅 · 정산 연동"],
        features=9,
    )
    assert easy is not None and hard is not None
    assert (easy.difficulty.position, easy.amount_won) == ("낮음", 4_000_000)
    assert (hard.difficulty.position, hard.amount_won) == ("높음", 8_000_000)


def test_falls_back_from_period_band_to_type_to_category() -> None:
    mixed_periods = [
        peer(f"API 서버 {n}", man, "120일") for n, man in enumerate((300, 400, 500))
    ] + [peer(f"API 서버 {n}", man, "30일") for n, man in enumerate((600, 700))]
    by_type = suggest("API 서버 개발", mixed_periods)
    assert by_type is not None and (by_type.basis, by_type.count) == ("서버 · 백엔드", 5)

    others = [peer(f"기타 개발 {n}", man) for n, man in enumerate((100, 200, 300, 400, 500))]
    by_category = suggest("API 서버 개발", others)
    assert by_category is not None and by_category.basis == "분야 개발"


def test_too_few_peers_suggest_nothing() -> None:
    """비슷한 공고가 MIN_PEERS건이 안 되면 금액을 지어내지 않는다(COMMON §1)."""
    assert suggest("API 서버 개발", SERVER[:4]) is None


def test_non_projects_and_unreadable_budgets_are_left_out() -> None:
    monthly = [peer(f"API 서버 {n}", 900, reason=SkipReason.MONTHLY) for n in range(5)]
    unpriced = [
        MarketListing(
            "wishket", TODAY, "개발", "협의 후 결정", "60일", (), None, None, False, f"API 서버 {n}"
        )
        for n in range(5)
    ]
    assert suggest("API 서버 개발", monthly + unpriced) is None


def test_amount_is_rounded_to_100k_won() -> None:
    odd = [peer(f"API 서버 {n}", man) for n, man in enumerate((333, 444, 555, 666, 777))]
    result = suggest("API 서버", odd)
    assert result is not None and result.amount_won % 100_000 == 0


# 읽기 · 화면


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add_row(session: Session, number: int, title: str, price: str) -> None:
    seen_at = datetime(2026, 12, 18, 9)
    session.add(
        MarketListingRecord(
            site="wishket",
            external_id=str(number),
            title=title,
            category="개발",
            price_text=price,
            period_text="60일",
            skills=[],
            posted_on=TODAY,
            first_seen_at=seen_at,
            last_seen_at=seen_at,
        )
    )


def add_job(
    session: Session, number: int, price: str, reqs: tuple[tuple[str, str], ...] = ()
) -> Job:
    job = Job(
        site="wishket",
        external_id=str(number),
        body="본문",
        status="NEEDS_APPROVAL",
        version=FIRST_VERSION,
        title="결제 API 서버 구축",
        source_meta={"version": 1, "category": "개발", "price_text": price, "period_text": "60일"},
    )
    session.add(job)
    session.flush()
    for kind, value in reqs:
        session.add(
            Requirement(
                job_id=job.id,
                kind=kind,
                value=value,
                evidence_quote=value,
                evidence_location={"source": "body"},
            )
        )
    return job


def seed_market(session: Session) -> None:
    for n, man in enumerate((300, 400, 500, 800, 1200), start=1):
        add_row(session, n, f"API 서버 개발 {n}", f"{man:,}만원")
    add_row(session, 99, "결제 API 서버 구축", "9,000만원")  # 그 공고 자신(같은 번호)은 뺀다


def test_load_suggests_only_for_negotiable_postings(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        seed_market(session)
        negotiable = add_job(session, 99, "협의 후 결정", (("feature", "PG 결제"),))
        priced = add_job(session, 98, "1,000만원")

        result = load_bid_suggestion(session, negotiable, today=TODAY)
        assert result is not None
        assert (result.basis, result.count, result.median) == ("서버 · 백엔드", 5, 5_000_000)
        assert load_bid_suggestion(session, priced, today=TODAY) is None


def test_job_page_prefills_the_suggested_bid(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        seed_market(session)
        job_id = add_job(session, 99, "협의 후 결정").id

    app = create_app(engine, today=lambda: TODAY)
    html = TestClient(app, base_url="http://127.0.0.1:8790").get(f"/jobs/{job_id}").text

    assert 'name="bid_price" inputmode="numeric" value="4,000,000"' in html
    assert "추천 금액 4,000,000원 — 비슷한 공고(서버 · 백엔드) 5건" in html
    assert "공고 금액이 협의라 시장 값으로 계산했다" in html


def test_a_written_amount_comes_first(engine: Engine) -> None:
    """사용자: "기본적인 금액이 적혀 있으면 그게 가장 먼저 나와야해". 차례: 사이트 금액 칸 → 본문의
    예산 요구 → 시장 추천."""
    with Session(engine) as session, session.begin():
        seed_market(session)
        in_body = add_job(session, 97, "협의 후 결정", (("budget", "예산은 약 1,000만원 정도"),))
        in_field = add_job(session, 96, "500만원", (("budget", "예산 1,000만원"),))
        undecided = add_job(session, 95, "협의 후 결정", (("budget", "예산 미정, 견적 후 결정"),))

        assert stated_budget_won(session, in_body) == 10_000_000
        assert load_bid_suggestion(session, in_body, today=TODAY) is None
        assert stated_budget_won(session, in_field) == 5_000_000
        assert stated_budget_won(session, undecided) is None
        assert load_bid_suggestion(session, undecided, today=TODAY) is not None


def test_job_page_puts_the_body_budget_first(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        seed_market(session)
        job_id = add_job(session, 97, "협의 후 결정", (("budget", "예산은 약 1,000만원 정도"),)).id

    app = create_app(engine, today=lambda: TODAY)
    html = TestClient(app, base_url="http://127.0.0.1:8790").get(f"/jobs/{job_id}").text

    assert 'name="bid_price" inputmode="numeric" value="10,000,000"' in html
    assert "본문에 적힌 예산 10,000,000원을 처음 값으로 넣었다" in html
    assert "추천 금액" not in html
