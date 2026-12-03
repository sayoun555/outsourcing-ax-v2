"""공고 화면의 시장 비교 시험(ADR-155, `docs/design/job-market-comparison.md` 9절).

사용자(2026-12-02): "이거 얼마로 하지?", "지원자수는 바로바로 크롤링하면 의미 없잖아". 비슷한 공고의
금액 · 최종 지원자를 견적 · 지원 결정의 근거로 보인다. 모자라면 숫자를 내지 않는다.
"""

from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.market import load_peer_comparison
from oax.domain.listing import SkipReason
from oax.domain.market import MarketListing
from oax.domain.market_comparison import MIN_PEERS, PeerComparison, compare_to_peers
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, Job
from oax.infrastructure.db.models import MarketListing as MarketListingRecord
from oax.web.app import create_app

TODAY = date(2026, 12, 3)


def peer(
    price: str | None = "1,000만원",
    period: str | None = "60일",
    *,
    category: str = "개발",
    reason: SkipReason | None = None,
    final: int | None = None,
) -> MarketListing:
    return MarketListing("wishket", TODAY, category, price, period, (), reason, final)


def compare(
    peers: list[MarketListing], price: str | None = "1,000만원", period: str = "60일"
) -> PeerComparison:
    return compare_to_peers(category="개발", price_text=price, period_text=period, peers=peers)


# 금액(Q1 · Q2)


def test_budget_uses_the_narrow_basis_first() -> None:
    """금액은 기간에 크게 매인다. 같은 기간대(31~60일)가 5건 이상이면 그것으로 견준다."""
    same_band = [peer(f"{n * 500}만원", "60일") for n in range(1, 7)]  # 500만 ~ 3,000만
    other_band = [peer("9,000만원", "180일") for _ in range(5)]

    result = compare(same_band + other_band)

    assert result.budget is not None
    assert (result.budget.basis, result.budget.count) == ("개발 · 31~60일", 6)
    assert result.budget.median == 17_500_000
    # inclusive 사분위: 6개 값의 (n-1)·0.25 = 1.25번째 → 1,000만 + 0.25 × 500만
    assert (result.budget.low, result.budget.high) == (11_250_000, 23_750_000)


def test_budget_falls_back_to_the_category() -> None:
    peers = [peer("1,000만원", "60일") for _ in range(3)] + [
        peer("2,000만원", "120일") for _ in range(4)
    ]

    result = compare(peers)

    assert result.budget is not None
    assert (result.budget.basis, result.budget.count) == ("개발", 7)


def test_too_few_peers_show_nothing() -> None:
    result = compare([peer() for _ in range(MIN_PEERS - 1)])

    assert result.budget is None
    assert result.budget_seen == MIN_PEERS - 1
    assert result.position is None


@pytest.mark.parametrize(
    ("price", "position"),
    [("500만원", "낮음"), ("1,500만원", "가운데"), ("3,000만원", "높음"), ("협의", None)],
)
def test_position_against_the_middle_half(price: str, position: str | None) -> None:
    peers = [peer(f"{n}만원") for n in (1000, 1000, 1500, 2000, 2000)]  # 가운데 절반 1천~2천만

    result = compare(peers, price=price)

    assert result.position == position


def test_monthly_peers_are_left_out() -> None:
    """월 단위 · 기간제 · 상주는 외주형이 아니라 견주지 않는다(ADR-153 D3)."""
    monthly = [peer("9,000,000원 /월", reason=SkipReason.MONTHLY, final=50) for _ in range(10)]
    term = [peer("3,000만원", reason=SkipReason.TERM_CONTRACT, final=9) for _ in range(10)]

    result = compare(monthly + term)

    assert (result.budget, result.budget_seen) == (None, 0)
    assert (result.applicants, result.applicants_seen) == (None, 0)


def test_a_posting_without_category_is_not_compared() -> None:
    result = compare_to_peers(
        category=None, price_text="1,000만원", period_text="60일", peers=[peer()] * 10
    )

    assert (result.category, result.budget, result.applicants) == (None, None, None)


# 최종 지원자(Q3)


def test_final_applicants_by_budget_band() -> None:
    """지원자는 금액대마다 다르게 몰린다. 이 공고 금액대(1천~2천만)가 5건 이상이면 그것으로
    견준다."""
    band = [peer("1,500만원", final=n) for n in (10, 20, 30, 40, 50)]
    cheap = [peer("200만원", final=200) for _ in range(5)]

    result = compare(band + cheap, price="1,200만원")

    assert result.applicants is not None
    assert result.applicants.basis == "개발 · 1천~2천만"
    assert (result.applicants.median, result.applicants.low, result.applicants.high) == (30, 20, 40)


def test_open_listings_do_not_count_for_applicants() -> None:
    """모집 중 공고에는 최종 지원자가 없다(ADR-154). 금액 비교에는 든다."""
    result = compare([peer(final=None) for _ in range(8)])

    assert (result.applicants, result.applicants_seen) == (None, 0)
    assert result.budget is not None


def test_unknown_budget_skips_the_band_for_applicants() -> None:
    peers = [peer("1,500만원", final=n) for n in (10, 20, 30)] + [
        peer("200만원", final=n) for n in (100, 200)
    ]

    result = compare(peers, price="협의")

    assert result.applicants is not None
    assert (result.applicants.basis, result.applicants.count) == ("개발", 5)


# 읽기 · 화면


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add_row(
    session: Session,
    number: int,
    *,
    site: str = "wishket",
    category: str = "개발",
    price: str = "1,000만원",
    posted_on: date = TODAY,
    final: int | None = None,
) -> None:
    seen_at = datetime(2026, 12, 3, 11)
    session.add(
        MarketListingRecord(
            site=site,
            external_id=str(number),
            title=f"공고 {number}",
            category=category,
            price_text=price,
            period_text="60일",
            skills=[],
            final_applicants=final,
            posted_on=posted_on,
            first_seen_at=seen_at,
            last_seen_at=seen_at,
        )
    )


def add_job(session: Session, number: int, meta: dict[str, object] | None) -> Job:
    job = Job(
        site="wishket",
        external_id=str(number),
        body="본문",
        status="NEEDS_APPROVAL",
        version=FIRST_VERSION,
        title="견줄 공고",
        source_meta=meta,
    )
    session.add(job)
    session.flush()
    return job


META = {"version": 1, "category": "개발", "price_text": "500만원", "period_text": "60일"}


def test_load_reads_same_site_category_window_and_skips_itself(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        for number in range(1, 6):
            add_row(session, number, price=f"{number * 1000}만원", final=number * 10)
        add_row(session, 99, price="1억원")  # 그 공고 자신(같은 번호)
        add_row(session, 7, site="freemoa", price="1억원")
        add_row(session, 8, category="디자인", price="1억원")
        add_row(session, 9, posted_on=date(2026, 8, 1), price="1억원")  # 90일 밖
        job = add_job(session, 99, META)

        result = load_peer_comparison(session, job, today=TODAY)

    assert result is not None
    assert result.budget is not None
    assert (result.budget.count, result.budget.median) == (5, 30_000_000)
    assert result.position == "낮음"
    assert result.applicants is not None and result.applicants.median == 30


def test_a_manual_job_has_no_comparison(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        job = add_job(session, 1, None)

        assert load_peer_comparison(session, job, today=TODAY) is None


def page(engine: Engine, job_id: int) -> str:
    app = create_app(engine, today=lambda: TODAY)
    return TestClient(app, base_url="http://127.0.0.1:8790").get(f"/jobs/{job_id}").text


def test_job_page_shows_the_market_comparison(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        for number in range(1, 6):
            add_row(session, number, price=f"{number * 1000}만원", final=number * 10)
        job_id = add_job(session, 99, META).id

    html = page(engine, job_id)

    start = html.index('class="info-box market-peer"')
    box = html[start : html.index("</dl>", start)]
    assert "시장 비교" in box
    assert "중앙 <strong>3,000만 원</strong>" in box
    assert "개발 · 31~60일 5건" in box
    assert "가운데 절반보다 낮다" in box
    assert "중앙 <strong>30명</strong>" in box
    assert html.index("예상 금액") < html.index("시장 비교") < html.index("프로젝트 내용")


def test_job_page_says_when_peers_are_too_few(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        add_row(session, 1)
        add_row(session, 2)
        job_id = add_job(session, 99, META).id

    html = page(engine, job_id)

    assert f"아직 2건이라 비교하지 않는다({MIN_PEERS}건부터)" in html
    assert f"아직 0건이라 비교하지 않는다({MIN_PEERS}건부터)" in html  # 최종 지원자는 없다
