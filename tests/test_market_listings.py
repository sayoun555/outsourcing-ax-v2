"""시장 공고 원장 시험(ADR-153, `docs/design/market-listings.md` 10절).

사용자(2026-12-02): "저 데이터가 쓸모있게 하고 싶은것뿐이야". 예전에는 수집기가 거른 칸을 세기만
하고 버려서 대시보드가 우리 조건을 통과한 공고만 보였다. 이제 목록에서 본 칸을 공고마다 한 행으로
남긴다.
"""

from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from oax.application.collect import store_collected
from oax.application.market import record_seen
from oax.domain.job import Site
from oax.domain.listing import SkipReason
from oax.infrastructure.collectors.base import ListingDetail, ListItem, PageFetchError, collect
from oax.infrastructure.collectors.wishket_html import WishketParser
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import MarketListing

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "wishket"
TODAY = date(2026, 11, 24)
DETAIL_URL = "https://www.wishket.com/project/150001/"
SPRING_URL = "https://www.wishket.com/project/150007/"
FIRST_SEEN = datetime(2026, 11, 24, 11)
LATER = datetime(2026, 11, 25, 11)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


class Pages:
    """고정본 목록 한 쪽 · 상세 · 지원 폼을 돌려주는 SitePages."""

    def __init__(self, details: dict[str, str | Exception]) -> None:
        self.details = details

    def list_page(self, page_number: int) -> str:
        if page_number != 1:
            raise PageFetchError("목록은 한 쪽뿐")
        return fixture("list.html")

    def detail_page(self, url: str) -> str:
        value = self.details[url]
        if isinstance(value, Exception):
            raise value
        return value

    def apply_form(self, url: str) -> str | None:
        return None


def rows(engine: Engine) -> dict[str, MarketListing]:
    with Session(engine) as session:
        return {
            row.external_id: row
            for row in session.scalars(select(MarketListing).order_by(MarketListing.id))
        }


def item(number: str = "1", **values: object) -> ListItem:
    fields: dict[str, object] = {
        "listing_number": number,
        "url": f"https://www.wishket.com/project/{number}/",
        "title": "예약 웹",
        "skip_reason": None,
    }
    fields.update(values)
    return ListItem(**fields)  # type: ignore[arg-type]


# M1: 본 칸 전부


def test_every_list_item_seen_is_recorded_including_skipped_and_known(engine: Engine) -> None:
    """목록 고정본 7칸: 걸러진 5칸 · 이미 가져온 1칸(150007) · 새 1칸(150001). 모두 원장에 든다."""
    pages = Pages({DETAIL_URL: fixture("detail.html")})
    run = collect(
        WishketParser(), pages, today=TODAY, is_registered=lambda number: number == "150007"
    )

    store_collected(engine, run, today=TODAY, clock=lambda: FIRST_SEEN)

    recorded = rows(engine)
    assert list(recorded) == ["150001", "150002", "150003", "150004", "150005", "150006", "150007"]
    assert {number: row.skip_reason for number, row in recorded.items()} == {
        "150001": None,
        "150002": "private",
        "150003": "monthly",
        "150004": "on_site",
        "150005": "closed",
        "150006": "applied",
        "150007": None,  # "이미 있음"은 시장의 성질이 아니라 넣지 않는다
    }
    assert recorded["150003"].price_text == "월 450만원"
    assert all(row.first_seen_at == row.last_seen_at == FIRST_SEEN for row in recorded.values())


class DetailSkippingParser(WishketParser):
    """상세에서 거를 이유를 보이는 사이트(프리모아의 지원 완료 · 마감)를 흉내 낸다."""

    def parse_detail(self, html: str, *, today: date) -> ListingDetail:
        detail = super().parse_detail(html, today=today)
        if APPLIED_MARK in html:
            return replace(detail, skip_reason=SkipReason.APPLIED)
        return detail


APPLIED_MARK = "<!-- 상세에 지원 완료 -->"


def test_detail_outcomes_update_the_seen_item() -> None:
    """상세를 읽은 공고는 상세와 합친 값으로, 상세가 거른 공고는 그 이유로 원장에 간다."""
    pages = Pages(
        {DETAIL_URL: fixture("detail.html"), SPRING_URL: fixture("detail.html") + APPLIED_MARK}
    )

    run = collect(DetailSkippingParser(), pages, today=TODAY, is_registered=lambda _: False)

    seen = {entry.listing_number: entry for entry in run.seen}
    assert len(seen) == 7
    collected = seen["150001"]
    assert collected.title == "예약 관리 웹 서비스 개발"
    assert collected.skills == ("Java", "Spring Boot", "MySQL")  # 목록에 없어 상세 값
    assert seen["150007"].skip_reason is SkipReason.APPLIED


def test_a_failed_detail_keeps_the_list_values() -> None:
    pages = Pages({DETAIL_URL: PageFetchError("시간 초과"), SPRING_URL: PageFetchError("x")})

    run = collect(WishketParser(), pages, today=TODAY, is_registered=lambda _: False)

    seen = {entry.listing_number: entry for entry in run.seen}
    assert seen["150001"].price_text == "1,500만원"
    assert seen["150001"].skip_reason is None
    assert len(run.failures) == 2


# M2: 공고마다 한 행 · 고치기 규칙(설계 5.2)


def test_seeing_again_updates_one_row(engine: Engine) -> None:
    record_seen(
        engine,
        Site.WISHKET,
        [
            item(
                price_text="1,500만원",
                skills=("React",),
                posted_on=date(2026, 11, 20),
            )
        ],
        today=TODAY,
        seen_at=FIRST_SEEN,
    )

    record_seen(
        engine,
        Site.WISHKET,
        [item(price_text=None, skills=(), posted_days_ago=1)],
        today=TODAY,
        seen_at=LATER,
    )

    (row,) = rows(engine).values()
    assert row.price_text == "1,500만원"  # 새로 본 값이 없으면 옛 값
    assert row.skills == ["React"]  # 빈 기술 목록은 덮지 않는다
    assert row.posted_on == date(2026, 11, 20)  # 올라온 날은 한 번 정하면 그대로
    assert (row.first_seen_at, row.last_seen_at) == (FIRST_SEEN, LATER)


def test_only_a_closed_box_gives_the_final_applicant_count(engine: Engine) -> None:
    """사용자(2026-12-02): "지원자수는 바로바로 크롤링하면 의미 없잖아"(ADR-154). 모집 중에 본 수는
    그 순간의 값이라 남기지 않고, 모집 마감 칸의 수만 최종값으로 남긴다."""
    record_seen(engine, Site.WISHKET, [item(applicants=3)], today=TODAY, seen_at=FIRST_SEEN)
    assert rows(engine)["1"].final_applicants is None

    closed = item(applicants=41, recruitment_closed=True, skip_reason=SkipReason.CLOSED)
    record_seen(engine, Site.WISHKET, [closed], today=TODAY, seen_at=LATER)
    assert rows(engine)["1"].final_applicants == 41

    private = item(applicants=None, recruitment_closed=True, skip_reason=SkipReason.PRIVATE)
    record_seen(engine, Site.WISHKET, [private], today=TODAY, seen_at=LATER)
    assert rows(engine)["1"].final_applicants == 41  # 못 읽은 수는 최종값을 지우지 않는다


def test_the_last_status_wins(engine: Engine) -> None:
    record_seen(engine, Site.WISHKET, [item()], today=TODAY, seen_at=FIRST_SEEN)
    record_seen(
        engine, Site.WISHKET, [item(skip_reason=SkipReason.CLOSED)], today=TODAY, seen_at=LATER
    )

    (row,) = rows(engine).values()
    assert row.skip_reason == "closed"


def test_days_ago_becomes_a_date_and_unknown_stays_empty(engine: Engine) -> None:
    record_seen(
        engine,
        Site.WISHKET,
        [item("1", posted_days_ago=3), item("2")],
        today=TODAY,
        seen_at=FIRST_SEEN,
    )

    recorded = rows(engine)
    assert recorded["1"].posted_on == date(2026, 11, 21)
    assert recorded["2"].posted_on is None
    assert recorded["2"].final_applicants is None


def test_same_number_on_other_site_is_another_row(engine: Engine) -> None:
    record_seen(engine, Site.WISHKET, [item("7")], today=TODAY, seen_at=FIRST_SEEN)
    record_seen(engine, Site.FREEMOA, [item("7")], today=TODAY, seen_at=FIRST_SEEN)

    with Session(engine) as session:
        sites = session.scalars(select(MarketListing.site).order_by(MarketListing.site)).all()
    assert sites == ["freemoa", "wishket"]


def test_recording_nothing_touches_nothing(engine: Engine) -> None:
    assert record_seen(engine, Site.WISHKET, [], today=TODAY, seen_at=FIRST_SEEN) == 0
    assert rows(engine) == {}


# M6: 이관이 이미 가져온 공고를 옮긴다


def test_migration_copies_collected_jobs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OAX_DB_PATH", str(tmp_path / "old.db"))
    config = Config(toml_file=PROJECT_ROOT / "pyproject.toml")
    command.upgrade(config, "a7d3f5b9c1e2")  # 원장 바로 앞
    engine = create_db_engine(tmp_path / "old.db")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO jobs (site, external_id, body, status, version, created_at, title,"
                " source_meta) VALUES"
                " ('wishket', '11', '본문', 'NEW', 1, '2026-11-20 09:00:00', '예약 웹',"
                " :meta),"
                " ('freemoa', '12', '본문', 'NEW', 1, '2026-11-21 09:00:00', NULL, :empty),"
                " ('wishket', '13', '본문', 'NEW', 1, '2026-11-22 09:00:00', NULL, NULL)"
            ),
            {
                "meta": '{"category": "개발 · 웹", "price_text": "1,500만원", '
                '"period_text": "60일", "skills": ["Java", "React"]}',
                "empty": '{"category": "", "skills": null}',
            },
        )

    command.upgrade(config, "head")

    recorded = rows(engine)
    engine.dispose()
    assert list(recorded) == [
        "11",
        "12",
    ]  # 손으로 등록한 공고(source_meta 없음)는 시장 표본이 아니다
    copied = recorded["11"]
    assert (copied.site, copied.title, copied.category, copied.price_text) == (
        "wishket",
        "예약 웹",
        "개발 · 웹",
        "1,500만원",
    )
    assert copied.skills == ["Java", "React"]
    assert copied.first_seen_at == copied.last_seen_at == datetime(2026, 11, 20, 9)
    assert (copied.posted_on, copied.final_applicants, copied.skip_reason) == (None, None, None)
    assert (recorded["12"].category, recorded["12"].skills) == (None, [])
