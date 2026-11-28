"""시장 대시보드 시험(A-R25, ADR-051): 집계 규칙 · DB 읽기 · 화면 · 웹 보호(D20)."""

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.market import load_market
from oax.domain.job import Site
from oax.domain.market import (
    MISSING_CATEGORY,
    OTHER_CATEGORY,
    TOP_CATEGORIES,
    Count,
    MarketListing,
    period_days,
    summarize_market,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import FIRST_VERSION, CollectRun, Job
from oax.web.app import create_app
from oax.web.charts import (
    MAX_BAR_THICKNESS,
    column_chart,
    column_path,
    format_won,
    nice_ticks,
)

TODAY = date(2026, 11, 24)  # 화요일


def listing(
    *,
    site: str = "wishket",
    on: date = TODAY,
    category: str | None = "개발 · 웹",
    price: str | None = "1,000만원",
    period: str | None = "60일",
    skills: tuple[str, ...] = (),
) -> MarketListing:
    return MarketListing(site, on, category, price, period, skills)


def summary(listings: list[MarketListing], **kwargs: Any) -> Any:
    return summarize_market(
        listings, sites=["wishket", "freemoa"], since=date(2026, 11, 1), until=TODAY, **kwargs
    )


# 집계(코드 판정)


def test_budget_is_read_by_the_policy_rule_and_unreadable_is_counted_apart() -> None:
    market = summary(
        [
            listing(price="1,500만원"),
            listing(price="300~500만원"),
            listing(price="협의"),
            listing(price=None),
            listing(price="1억 원"),
        ]
    )

    assert market.listing_count == 5
    assert market.budget_known_count == 3
    assert market.budget_missing_count == 2
    assert market.median_budget_won == 15_000_000
    assert [(row.label, row.count) for row in market.budget_bins] == [
        ("300만 미만", 0),
        ("300~500만", 0),
        ("500~1천만", 1),
        ("1천~2천만", 1),
        ("2천~5천만", 0),
        ("5천만 이상", 1),
    ]


@pytest.mark.parametrize(
    ("text", "days"),
    [("60일", 60), ("8주", 56), ("3개월", 90), ("1~2개월", 60), ("1년", 365), ("협의", None)],
)
def test_period_is_converted_to_days(text: str, days: int | None) -> None:
    assert period_days(text) == days


def test_categories_keep_top_eight_then_other_then_missing() -> None:
    listings = [
        listing(category=f"분야 {number}", price=f"{(number + 1) * 100}만원")
        for number in range(10)
        for _ in range(10 - number)
    ]
    listings += [listing(category=None), listing(category=None)]

    rows = summary(listings).categories

    assert [row.name for row in rows][:TOP_CATEGORIES] == [f"분야 {n}" for n in range(8)]
    assert rows[0].count == 10
    assert rows[0].median_budget_won == 1_000_000
    assert (rows[TOP_CATEGORIES].name, rows[TOP_CATEGORIES].count) == (OTHER_CATEGORY, 3)
    assert (rows[-1].name, rows[-1].count, rows[-1].median_budget_won) == (
        MISSING_CATEGORY,
        2,
        10_000_000,
    )


def test_skills_merge_case_and_count_once_per_listing() -> None:
    market = summary(
        [
            listing(skills=("Java", "Spring Boot")),
            listing(skills=("java", "JAVA", "React")),
            listing(skills=("React",)),
        ]
    )

    assert market.skills == (Count("Java", 2), Count("React", 2), Count("Spring Boot", 1))


def test_weeks_start_on_monday_and_include_empty_weeks() -> None:
    market = summarize_market(
        [
            listing(site="wishket", on=date(2026, 11, 3)),
            listing(site="freemoa", on=date(2026, 11, 5)),
            listing(site="wishket", on=date(2026, 11, 24)),
        ],
        sites=["wishket", "freemoa"],
        since=date(2026, 11, 2),
        until=TODAY,
    )

    assert [week.week_start for week in market.weeks] == [
        date(2026, 11, 2),
        date(2026, 11, 9),
        date(2026, 11, 16),
        date(2026, 11, 23),
    ]
    assert market.weeks[0].by_site == {"wishket": 1, "freemoa": 1}
    assert market.weeks[1].by_site == {"wishket": 0, "freemoa": 0}
    assert market.weeks[-1].by_site == {"wishket": 1, "freemoa": 0}


def test_skipped_counts_come_from_runs_without_our_own_dedupe() -> None:
    market = summary(
        [listing()],
        skipped=[{"private": 3, "registered": 9, "monthly": 1}, {"private": 2, "closed": 4}],
    )

    assert market.skipped == (
        Count("전용 · 프라이빗", 5),
        Count("마감", 4),
        Count("월 단위 금액", 1),
    )


def test_empty_market() -> None:
    market = summary([])

    assert market.is_empty
    assert market.median_budget_won is None
    assert market.median_period_days is None


# 차트 기하


def test_ticks_and_bars_follow_the_chart_rules() -> None:
    assert nice_ticks(0) == (0, 1)
    assert nice_ticks(7) == (0, 2, 4, 6, 8)
    assert nice_ticks(130) == (0, 50, 100, 150)

    chart = column_chart([Count("a", 3), Count("b", 0), Count("c", 12)], width=900)

    assert all(column.width <= MAX_BAR_THICKNESS for column in chart.columns)
    assert column_path(chart.columns[1]) == ""
    assert chart.columns[2].y < chart.columns[0].y


@pytest.mark.parametrize(
    ("won", "text"),
    [(None, "-"), (15_000_000, "1,500만 원"), (100_000_000, "1억 원"), (125_000_000, "1.2억 원")],
)
def test_money_format(won: int | None, text: str) -> None:
    assert format_won(won) == text


# DB · 화면


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def add_job(
    session: Session,
    number: int,
    *,
    site: str = "wishket",
    on: date = TODAY,
    meta: dict[str, Any] | None = None,
) -> None:
    session.add(
        Job(
            site=site,
            external_id=str(number),
            body="본문",
            status="NEW",
            version=FIRST_VERSION,
            created_at=datetime.combine(on, datetime.min.time()),
            source_meta=meta,
        )
    )


def seed(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        meta = {
            "version": 1,
            "category": "개발 · 웹",
            "price_text": "1,500만원",
            "period_text": "60일",
        }
        add_job(session, 1, meta={**meta, "skills": ["Java"]})
        add_job(session, 2, site="freemoa", meta={**meta, "category": "<script>alert(1)</script>"})
        add_job(session, 3, on=date(2026, 9, 1), meta=meta)  # 기간 밖
        add_job(session, 4)  # 손으로 등록한 공고(source_meta 없음)
        for successful in (True, False):
            session.add(
                CollectRun(
                    site="wishket",
                    started_at=datetime(2026, 11, 24, 9),
                    finished_at=datetime(2026, 11, 24, 9, 5),
                    is_successful=successful,
                    new_count=1,
                    already_registered=0,
                    skipped={"private": 2},
                    failures=[],
                    unreadable_list_items=0,
                    error=None if successful else "로그인 실패",
                )
            )


def test_load_market_reads_only_collected_jobs_in_the_window(engine: Engine) -> None:
    seed(engine)

    with Session(engine) as session:
        both = load_market(session, today=TODAY, days=30, site=None)
        wishket = load_market(session, today=TODAY, days=30, site=Site.WISHKET)

    assert both.listing_count == 2
    assert both.skipped == (Count("전용 · 프라이빗", 2),)
    assert wishket.listing_count == 1
    assert wishket.sites == ("wishket",)
    assert wishket.skills == (Count("Java", 1),)


def client_for(engine: Engine) -> TestClient:
    return TestClient(create_app(engine, today=lambda: TODAY), base_url="http://127.0.0.1:8790")


def test_dashboard_renders_numbers_charts_and_table_views(engine: Engine) -> None:
    seed(engine)

    response = client_for(engine).get("/dashboard?days=30")

    assert response.status_code == 200
    html = response.text
    assert "수집한 공고" in html and "2건" in html
    assert "1,500만 원" in html
    assert html.count("표로 보기") >= 5
    assert "위시켓" in html and "프리모아" in html
    # 마스코트(ADR-058)는 머리띠(데스크톱)와 앱 바(앱뷰, ADR-083)에 하나씩 있고, 화면에는 둘 중
    # 하나만 보인다. 화면 읽기 프로그램이 건너뛰는 장식이다.
    assert html.count('class="mascot"') == 1  # 머리띠 까치만(앱 바는 뒤로 단추, ADR-129)
    assert 'class="mascot" width="24" height="24" viewBox="0 0 24 24"' in html
    # 공고에서 온 글은 이스케이프되어 들어간다.
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_dashboard_empty_state_and_bad_filters(engine: Engine) -> None:
    response = client_for(engine).get("/dashboard?days=999&site=kmong")

    assert response.status_code == 200
    assert "이 기간에 수집한 공고가 없다" in response.text
    # 빈 상태에서는 마스코트가 크게(96px) 나온다. 장식이라 이름표가 없다.
    assert 'class="mascot" width="96"' in response.text
    assert "뚝딱이" not in response.text
    assert 'href="?days=30&amp;site=all" aria-current="true"' in response.text


def test_home_is_the_inbox_and_the_dashboard_comes_last(engine: Engine) -> None:
    """메인은 결재함이다. 사용자: "대시보드는 부가적인 거지 결재함이 가장 먼저 나와야 해"(ADR-129).
    좌상단 까치를 누르면 메인으로 간다."""
    client = client_for(engine)
    response = client.get("/", follow_redirects=False)
    page = client.get("/dashboard").text

    assert response.status_code == 303
    assert response.headers["location"] == "/inbox"
    assert '<a class="app-name" href="/"' in page
    nav = page[page.index('<nav aria-label="화면">') :]
    assert nav.index(">결재함</a>") < nav.index(">지원 이력</a>") < nav.index(">대시보드</a>")


def test_dashboard_starts_with_todays_work(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        for number, status, deadline in (
            (1, "NEEDS_APPROVAL", TODAY + timedelta(days=1)),
            (2, "DRAFTED", TODAY + timedelta(days=9)),
            (3, "FAILED", None),
        ):
            session.add(
                Job(
                    site="wishket",
                    external_id=f"t{number}",
                    body="본문",
                    status=status,
                    version=1,
                    deadline=deadline,
                )
            )

    html = client_for(engine).get("/dashboard").text

    today = html[html.index('aria-label="오늘 할 일"') : html.index("외주 시장</h2>")]
    assert '결재 대기</span><span class="stat-value">2건' in today
    assert '마감 이틀 안</span><span class="stat-value">1건' in today
    assert '처리 실패</span><span class="stat-value">1건' in today
    assert 'href="/inbox?tab=failed"' in today


def test_foreign_host_is_refused(engine: Engine) -> None:
    """DNS 리바인딩: 다른 이름으로 들어온 요청은 처리하지 않는다(D20)."""
    response = client_for(engine).get("/dashboard", headers={"host": "evil.example"})

    assert response.status_code == 400


def test_state_changing_request_needs_a_local_origin(engine: Engine) -> None:
    client = client_for(engine)

    assert client.post("/dashboard").status_code == 403
    assert client.post("/dashboard", headers={"origin": "https://evil.example"}).status_code == 403
    # 허용된 출처는 Origin 검사를 지나 라우터까지 간다(이 주소에는 POST가 없어 405).
    assert client.post("/dashboard", headers={"origin": "http://127.0.0.1:8790"}).status_code == 405


@pytest.mark.parametrize(
    ("origin", "fetch_site", "status"),
    [
        ("http://localhost:3000", None, 403),  # 같은 PC의 다른 포트
        ("http://127.0.0.1:9999", None, 403),
        ("https://127.0.0.1:8790", None, 403),  # 이 앱은 https가 아니다
        ("null", None, 403),
        ("http://127.0.0.1:8790", "cross-site", 403),
        ("http://127.0.0.1:8790", "same-site", 403),
        ("http://127.0.0.1:8790", "same-origin", 405),  # 검사를 지나 라우터까지 간다
        ("http://localhost:8790", None, 405),
    ],
)
def test_origin_must_be_this_app_exactly(
    engine: Engine, origin: str, fetch_site: str | None, status: int
) -> None:
    headers = {"origin": origin} | ({"sec-fetch-site": fetch_site} if fetch_site else {})

    assert client_for(engine).post("/dashboard", headers=headers).status_code == status
