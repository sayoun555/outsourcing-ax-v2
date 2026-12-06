"""수집 방식(ADR-097): 처음 · 하루에 한 번은 조건에 맞는 공고를 전부 쓸고, 그 사이에는 새것만.

사이트는 가짜다. 목록은 페이지마다 정해 둔 칸을 내고, 상세는 주소만 보고 같은 본문을 낸다.
"""

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

import oax.application.collect as collect_module
from oax.application.collect import (
    BACKFILL_EVERY,
    KNOWN_STREAK_TO_STOP,
    CollectMode,
    CollectReport,
    choose_mode,
    run_collection,
)
from oax.domain.job import Site
from oax.domain.listing import CustomQuestion, ListingMeta, SkipReason
from oax.infrastructure.collectors.base import ListingDetail, ListItem, ListPage
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import CollectRun, Job, MarketListing

TODAY = date(2026, 11, 26)
NOW = datetime(2026, 11, 26, 3, 0)
PER_PAGE = 10


def item(number: int, *, days_ago: int = 1, skip: SkipReason | None = None) -> ListItem:
    return ListItem(
        listing_number=str(number),
        url=f"https://www.wishket.com/project/{number}/",
        title=f"공고 {number}",
        skip_reason=skip,
        posted_days_ago=days_ago,
    )


class FakeSite:
    """목록(최신순 · 마감순)과 상세. 연 페이지를 센다."""

    site = Site.WISHKET

    def __init__(self, newest: list[ListItem], deadline: list[ListItem] | None = None) -> None:
        self.lists = {"newest": newest, "deadline": deadline or []}
        self.opened_list_pages: list[tuple[str, int]] = []
        self.opened_details: list[str] = []

    # SiteParser

    def parse_list(self, html: str) -> ListPage:
        order, page = html.split(":")
        items = self.lists[order]
        start = (int(page) - 1) * PER_PAGE
        return ListPage(tuple(items[start : start + PER_PAGE]))

    def parse_detail(self, html: str, *, today: date) -> ListingDetail:
        return ListingDetail(description=f"본문 {html}", deadline=None, meta=ListingMeta())

    def parse_apply_form(self, html: str) -> tuple[CustomQuestion, ...]:
        return ()

    def closed_reason(self, html: str, *, today: date) -> str | None:
        return None


class FakePages:
    def __init__(self, site: FakeSite, order: str = "newest") -> None:
        self._site = site
        self._order = order

    def list_page(self, page_number: int) -> str:
        self._site.opened_list_pages.append((self._order, page_number))
        return f"{self._order}:{page_number}"

    def detail_page(self, url: str) -> str:
        self._site.opened_details.append(url)
        return url

    def apply_form(self, url: str) -> str | None:
        return None

    def deadline_order(self) -> "FakePages":
        return FakePages(self._site, "deadline")


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def collect_at(engine: Engine, site: FakeSite, now: datetime, **values: Any) -> CollectReport:
    pages = FakePages(site)
    return run_collection(engine, site, pages, today=TODAY, clock=lambda: now, **values)


def stored_numbers(engine: Engine) -> set[str]:
    with Session(engine) as session:
        return {url.rstrip("/").rsplit("/", 1)[1] for url in session.scalars(select(Job.url))}


def modes(engine: Engine) -> list[str | None]:
    with Session(engine) as session:
        return list(session.scalars(select(CollectRun.mode).order_by(CollectRun.id)))


# 처음: 전부 쓸기


def test_first_run_sweeps_every_matching_job_past_the_old_cap_of_30(engine: Engine) -> None:
    newest = [item(n) for n in range(1, 46)] + [item(99, days_ago=31)]
    deadline = [item(200), item(201)]
    site = FakeSite(newest, deadline)

    report = collect_at(engine, site, NOW)

    assert report.mode is CollectMode.BACKFILL
    assert len(report.new_job_ids) == 47  # 최신순 45 + 마감순 2, 30건 상한 없음
    assert "99" not in stored_numbers(engine)  # 30일 넘은 공고에서 멈춘다
    assert modes(engine) == ["backfill"]


def test_filtered_jobs_are_not_opened_during_the_sweep(engine: Engine) -> None:
    newest = [item(1), item(2, skip=SkipReason.MONTHLY), item(3, skip=SkipReason.PRIVATE)]
    site = FakeSite(newest)

    report = collect_at(engine, site, NOW)

    assert stored_numbers(engine) == {"1"}
    assert report.skipped == {"monthly": 1, "private": 1}
    assert len(site.opened_details) == 1


def closed_item(number: int, *, days_ago: int) -> ListItem:
    return ListItem(
        listing_number=str(number),
        url=f"https://www.wishket.com/project/{number}/",
        title=f"마감 {number}",
        skip_reason=SkipReason.CLOSED,
        posted_days_ago=days_ago,
        applicants=number,
        recruitment_closed=True,
    )


def test_the_newest_sweep_reads_closed_boxes_up_to_30_days(engine: Engine) -> None:
    """최신순은 모집 중 뒤에 모집 마감이 등록일 순으로 이어진다. 마감 칸에만 최종 지원자 수가 있어
    마감 구역도 30일 경계까지 넘긴다(ADR-154). 마감 칸은 상세를 열지 않는다.

    칸의 차례는 2026-12-04 로그인 목록 11쪽 그대로다: 모집 중(최근) → 30일 넘은 모집 중 하나
    (2026-09-16) → 모집 마감(최근부터). 예전 시험은 30일 넘은 모집 중 칸을 마감 구역 뒤에 두어,
    운영에서는 그 칸에서 멈춰 마감 구역에 닿지 못하는 것을 놓쳤다(ADR-157, 트러블슈팅 T19)."""
    old_open = item(9, days_ago=79)  # 2026-09-16 등록, 아직 모집 중
    recent_closed = [closed_item(n, days_ago=10) for n in range(100, 125)]  # 25칸 > 예전 20칸 멈춤
    old_closed = [closed_item(n, days_ago=31) for n in range(200, 205)]
    newest = [item(1), item(2), item(3), old_open, *recent_closed, *old_closed]
    site = FakeSite(newest)

    report = collect_at(engine, site, NOW)

    with Session(engine) as session:
        recorded = dict(
            session.execute(select(MarketListing.external_id, MarketListing.final_applicants)).all()
        )
    assert {str(n) for n in range(100, 125)} <= set(recorded)
    assert recorded["124"] == 124  # 마감 칸의 지원자 수가 최종값
    assert recorded["1"] is None  # 모집 중 칸은 최종값이 없다
    assert "9" in recorded  # 30일 넘은 모집 중 칸에서 멈추지 않는다
    assert not {str(n) for n in range(200, 205)} & set(recorded)  # 30일 넘은 마감 칸에서 멈춘다
    assert site.opened_details == [f"https://www.wishket.com/project/{n}/" for n in (1, 2, 3)]
    assert report.skipped["too_old"] == 1  # 상세는 열지 않았다


def test_a_quiet_day_says_when_the_site_last_had_a_new_posting(engine: Engine) -> None:
    """사용자(2026-12-06): "이번에 또 크롤러가 작동 안 했다". 실제로는 돌았고, 위시켓에 주말(12-05 ·
    06) 새 공고가 없었다(최신 등록 12-04 금). 결과 줄에 사이트의 최신 등록일을 보인다(ADR-166)."""
    from oax.application.schedule_tasks import describe_collect

    site = FakeSite([item(1, days_ago=2, skip=SkipReason.MONTHLY), item(2, days_ago=5)])
    collect_at(engine, site, NOW)  # 처음: 2번을 가져온다
    report = collect_at(engine, site, NOW + timedelta(days=1))  # 다음 날: 새것 없음

    assert report.new_job_ids == ()
    assert report.newest_posted_on == TODAY - timedelta(days=2)
    assert describe_collect(report).endswith("사이트 최신 등록 11-24(화)")


def test_sweep_that_hits_its_safety_cap_is_partial_and_runs_again(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collect_module, "BACKFILL_MAX_PER_RUN", 5)
    site = FakeSite([item(n) for n in range(1, 13)])

    first = collect_at(engine, site, NOW)
    second = collect_at(engine, site, NOW + timedelta(minutes=10))

    assert first.mode is CollectMode.BACKFILL_PARTIAL
    assert choose_mode(engine, Site.WISHKET, NOW) is CollectMode.BACKFILL
    assert len(second.new_job_ids) == 5  # 가져온 공고는 건너뛰고 이어서 쓴다
    assert len(stored_numbers(engine)) == 10


# 그다음: 새것만


def test_after_a_sweep_only_new_jobs_are_fetched_and_the_list_stops_early(
    engine: Engine,
) -> None:
    old = [item(n) for n in range(100, 160)]
    site = FakeSite(old)
    collect_at(engine, site, NOW)
    site.lists["newest"] = [item(n) for n in (300, 301, 302)] + old
    site.opened_list_pages.clear()
    site.opened_details.clear()

    report = collect_at(engine, site, NOW + timedelta(hours=6))

    assert report.mode is CollectMode.NEW_ONLY
    assert stored_numbers(engine) - {str(n) for n in range(100, 160)} == {"300", "301", "302"}
    assert len(site.opened_details) == 3
    # 3 + 이미 가져온 10건이 이어 나오면 멈춘다: 2쪽까지만 본다(6쪽 전부가 아니다)
    assert max(page for _, page in site.opened_list_pages) == 2
    assert modes(engine) == ["backfill", "new_only"]


def test_filtered_jobs_neither_count_nor_break_the_known_streak(engine: Engine) -> None:
    old = [item(n) for n in range(100, 140)]
    site = FakeSite(old)
    collect_at(engine, site, NOW)
    mixed: list[ListItem] = []
    for number in range(100, 100 + KNOWN_STREAK_TO_STOP):
        mixed += [item(number), item(number + 1000, skip=SkipReason.MONTHLY)]
    site.lists["newest"] = [item(400)] + mixed + [item(401)]

    collect_at(engine, site, NOW + timedelta(hours=6))

    numbers = stored_numbers(engine)
    assert "400" in numbers and "401" not in numbers  # 이미 가져온 10건이 이어져 멈췄다


def test_a_new_sweep_runs_once_a_day(engine: Engine) -> None:
    site = FakeSite([item(1)])
    collect_at(engine, site, NOW)

    assert choose_mode(engine, Site.WISHKET, NOW + BACKFILL_EVERY / 2) is CollectMode.NEW_ONLY
    assert choose_mode(engine, Site.WISHKET, NOW + BACKFILL_EVERY) is CollectMode.BACKFILL


# 사람이 정한 수 · 강제 전부 쓸기


def test_manual_max_keeps_the_old_way_and_does_not_count_as_a_sweep(engine: Engine) -> None:
    site = FakeSite([item(n) for n in range(1, 21)], deadline=[item(50), item(51)])

    report = collect_at(engine, site, NOW, max_per_run=3)  # 최신순 2 + 마감순 1

    assert report.mode is CollectMode.MANUAL and len(report.new_job_ids) == 3
    assert choose_mode(engine, Site.WISHKET, NOW) is CollectMode.BACKFILL


def test_backfill_can_be_forced_even_right_after_a_sweep(engine: Engine) -> None:
    site = FakeSite([item(1)])
    collect_at(engine, site, NOW)
    site.lists["newest"] = [item(n) for n in range(2, 30)] + [item(1)]

    report = collect_at(engine, site, NOW + timedelta(hours=1), mode=CollectMode.BACKFILL)

    assert report.mode is CollectMode.BACKFILL and len(report.new_job_ids) == 28
