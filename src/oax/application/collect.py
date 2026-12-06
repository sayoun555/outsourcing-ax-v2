"""수집 실행과 저장(설계 E6 · E7 · S2 · S4 · S9): 사이트 수집 한 번을 돌리고, 읽은 공고를 넣는다.

브라우저 작업은 트랜잭션 밖에서 하고, 공고마다 짧은 트랜잭션으로 넣는다(S4). 공고 하나를 넣다가
실패해도 다른 공고는 넣는다. 결과 보고에는 건수 · 실패 이유 · 공고 주소만 있고, 계정 · 본문은 없다.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.intake import is_registered, register_collected
from oax.application.market import record_seen
from oax.domain.job import JobKey, Site
from oax.domain.listing import ListingFailure, SkipReason, read_site_date
from oax.domain.market import resolve_posted_on
from oax.infrastructure.collectors.base import (
    DEFAULT_MAX_PER_RUN,
    CollectError,
    CollectRun,
    ListItem,
    SitePages,
    SiteParser,
    collect,
)
from oax.infrastructure.db.models import CollectRun as CollectRunRecord


def utc_now() -> datetime:
    """DB의 다른 시각 열(SQLite CURRENT_TIMESTAMP)과 같은 UTC 시각(시간대 표시 없음)."""
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class CollectReport:
    """수집 한 번의 결과 보고. 스케줄러 기록과 알림이 이것을 쓴다(S9)."""

    site: Site
    new_job_ids: tuple[int, ...]
    already_registered: int
    """상세까지 읽었는데 넣기 직전에 이미 있던 공고 수(그사이 손으로 등록한 경우)."""
    skipped: dict[str, int] = field(default_factory=dict)
    failures: tuple[ListingFailure, ...] = ()
    unreadable_list_items: int = 0
    mode: "CollectMode | None" = None
    newest_posted_on: date | None = None
    """목록에서 본 공고 가운데 가장 늦게 올라온 날(ADR-166). 새 공고가 0건일 때 사이트에 새 공고가
    없었던 것인지(주말 등) 수집이 안 돈 것인지 가르는 데 쓴다."""
    """이번 수집의 방식(ADR-097). 끝까지 다 봤는지도 담는다(backfill · backfill_partial)."""


class CollectMode(StrEnum):
    """수집 방식(ADR-097). 사용자: "마감 안 된 것 중 조건에 맞는 거 한번 싹 불러오고, 그다음은 그날
    올라온 거 싹 가져오는 형태"."""

    BACKFILL = "backfill"
    """전부 쓸기를 끝냈다: 최신순(올라온 지 30일까지)과 마감 임박순(마감 30일 안)을 목록 끝까지."""
    BACKFILL_PARTIAL = "backfill_partial"
    """전부 쓸기를 하다 상한에 닿았다. 다음 실행이 다시 전부 쓸기를 한다(가져온 것은 건너뛴다)."""
    NEW_ONLY = "new_only"
    """새것만: 최신순에서 이미 가져온 공고가 이어 나오면 멈춘다."""
    MANUAL = "manual"
    """사람이 `--max`로 정한 수만(예전 방식: 최신순 2/3 · 마감 임박순 1/3)."""


MODE_LABELS = {
    CollectMode.BACKFILL: "전부 쓸기(끝까지 봄)",
    CollectMode.BACKFILL_PARTIAL: "전부 쓸기(상한에 닿음, 다음에 이어서)",
    CollectMode.NEW_ONLY: "새것만",
    CollectMode.MANUAL: "정한 수만",
}

BACKFILL_EVERY = timedelta(hours=20)
"""전부 쓸기를 다시 하는 간격. 목록 전체를 다시 훑어, 새것만 수집이 놓친 공고(상세를 못 읽은 공고 ·
목록 순서가 바뀐 공고)를 줍는다. 이미 가져온 공고는 상세를 다시 열지 않는다. 스케줄 수집은 하루 한
번(오후 8시, ADR-120)이라 하루보다 짧게 둬서 매번 전부 쓸기가 된다(전날 수집이 몇 분 늦게 끝나도).
그 사이 손으로 누른 수집은 새것만이다."""
BACKFILL_MAX_PER_RUN = 300
"""전부 쓸기 한 번에 여는 상세 수의 안전 상한(위시켓은 상세 · 지원 폼 두 장에 약 10초)."""
NEW_ONLY_MAX_PER_RUN = 100
SWEEP_MAX_LIST_PAGES = 60
"""자동 수집이 넘기는 목록 페이지 수의 상한. 30일 · 마감 기준에서 먼저 멈춘다."""
KNOWN_STREAK_TO_STOP = 10
"""새것만: 걸러지지 않은 공고 가운데 이미 가져온 것이 이만큼 이어 나오면 그 뒤는 지난번에 본 것이다.
걸러진 공고(월 단위 · 전용 등)는 DB에 없어서 세지도 끊지도 않는다."""


def choose_mode(engine: Engine, site: Site, now: datetime) -> CollectMode:
    """마지막으로 끝낸 전부 쓸기가 하루 안이면 새것만, 아니면 전부 쓸기다(처음 · 상한에 닿았을
    때 포함)."""
    with Session(engine) as session:
        last = session.scalar(
            select(CollectRunRecord.finished_at)
            .where(
                CollectRunRecord.site == site,
                CollectRunRecord.is_successful.is_(True),
                CollectRunRecord.mode == CollectMode.BACKFILL,
            )
            .order_by(CollectRunRecord.finished_at.desc())
            .limit(1)
        )
    if last is None or now - last >= BACKFILL_EVERY:
        return CollectMode.BACKFILL
    return CollectMode.NEW_ONLY


def sweep_and_store(
    engine: Engine,
    parser: SiteParser,
    pages: SitePages,
    *,
    today: date,
    mode: CollectMode,
) -> CollectReport:
    """자동 수집(ADR-097). 전부 쓸기는 두 판을 목록 끝(30일 기준)까지, 새것만은 최신순에서 이미
    가져온 공고가 이어 나올 때까지다. 이미 있는 공고는 상세를 열지 않는다."""
    registered = lambda number: is_registered(engine, JobKey(parser.site, number))  # noqa: E731
    too_old = lambda item: is_too_old(item, today)  # noqa: E731
    if mode is CollectMode.NEW_ONLY:
        run = collect(
            parser,
            pages,
            today=today,
            is_registered=registered,
            max_per_run=NEW_ONLY_MAX_PER_RUN,
            max_list_pages=SWEEP_MAX_LIST_PAGES,
            stop_at=_either(_known_streak(registered, too_old), _closed_streak()),
        )
        return replace(store_collected(engine, run, today=today), mode=CollectMode.NEW_ONLY)
    # 최신순은 모집 중 공고 뒤에 모집 마감 공고가 등록일 순으로 이어진다(2026-12-02 실제 목록:
    # 1~19쪽 모집 중, 20쪽부터 마감). 마감 칸에만 최종 지원자 수가 있어서 30일 경계까지 마감 구역도
    # 넘긴다(ADR-154). 마감 칸은 상세를 열지 않아 목록 쪽 수만 는다. 마감 20칸 연속 멈춤은 끝없이
    # 옛 공고가 이어지는 마감 임박순에만 둔다. 등록일을 못 읽으면 목록 쪽 상한(SWEEP_MAX_LIST_PAGES)
    # 에서 멈춘다.
    # 모집 중 구역의 끝에는 30일이 넘었는데 아직 모집 중인 공고가 있다(2026-12-04 로그인 목록 11쪽:
    # "2026-11-04, 2026-09-16, 2026-12-01(마감) …"). 그 칸에서 멈추면 마감 구역에 닿지 못한다.
    # 그래서 30일이 넘은 모집 중 칸은 상세만 열지 않고 넘기고, 30일이 넘은 마감 칸에서 멈춘다
    # (ADR-157).
    first = collect(
        parser,
        pages,
        today=today,
        is_registered=registered,
        max_per_run=BACKFILL_MAX_PER_RUN,
        max_list_pages=SWEEP_MAX_LIST_PAGES,
        stop_at=lambda item: too_old(item) and is_closed_item(item),
        too_old=too_old,
    )
    report = store_collected(engine, first, today=today)
    incomplete = first.reached_limit
    deadline_pages = getattr(pages, "deadline_order", None)
    remaining = BACKFILL_MAX_PER_RUN - len(report.new_job_ids)
    if deadline_pages is not None and remaining > 0:
        latest = today + timedelta(days=DAYS_BACK)
        second = collect(
            parser,
            deadline_pages(),
            today=today,
            is_registered=registered,
            max_per_run=remaining,
            max_list_pages=SWEEP_MAX_LIST_PAGES,
            stop_at=_either(lambda item: _deadline_after(item, today, latest), _closed_streak()),
        )
        report = merge_reports(report, store_collected(engine, second, today=today))
        incomplete = incomplete or second.reached_limit
    elif deadline_pages is not None:
        incomplete = True
    done = CollectMode.BACKFILL_PARTIAL if incomplete else CollectMode.BACKFILL
    return replace(report, mode=done)


CLOSED_STREAK_TO_STOP = 20
"""목록에서 모집 마감 공고가 이만큼(약 2쪽) 이어 나오면 그 뒤는 마감된 옛 공고다. 위시켓 목록은 모집
중 공고 뒤에 마감 공고가 끝없이 이어진다(마감순은 2013년 공고까지, ADR-100)."""


def is_too_old(item: ListItem, today: date) -> bool:
    """올라온 지 DAYS_BACK일이 넘었나. 등록일이 있으면 그것, 없으면 "N일 전"으로 본다."""
    if item.posted_on is not None:
        return (today - item.posted_on).days > DAYS_BACK
    return (item.posted_days_ago or 0) > DAYS_BACK


def is_closed_item(item: ListItem) -> bool:
    """목록 칸이 모집 마감이다. 월 단위 공고가 마감되면 거를 이유는 월 단위라서 마감 표시를 따로
    본다(ADR-154)."""
    return item.recruitment_closed or item.skip_reason is SkipReason.CLOSED


def _closed_streak() -> Callable[[ListItem], bool]:
    streak = 0

    def stop(item: ListItem) -> bool:
        nonlocal streak
        # 마감된 월 단위 · 기간제 칸은 거를 이유가 월 단위라 마감 표시로 본다(ADR-166). 예전에는
        # 그 칸들이 연속을 끊어, 마감 임박순 판이 60쪽 상한까지 넘겼다(2026-12-06 운영).
        streak = streak + 1 if is_closed_item(item) else 0
        return streak >= CLOSED_STREAK_TO_STOP

    return stop


def _either(*stops: Callable[[ListItem], bool]) -> Callable[[ListItem], bool]:
    """멈춤 조건 여럿. 상태를 세는 조건이 있어 칸마다 모두 부른다(앞에서 참이어도)."""

    def stop(item: ListItem) -> bool:
        results = [condition(item) for condition in stops]
        return any(results)

    return stop


def _known_streak(
    registered: Callable[[str], bool], too_old: Callable[[ListItem], bool]
) -> Callable[[ListItem], bool]:
    streak = 0

    def stop(item: ListItem) -> bool:
        nonlocal streak
        if too_old(item):
            return True
        if item.skip_reason is not None:
            return False
        streak = streak + 1 if registered(item.listing_number) else 0
        return streak >= KNOWN_STREAK_TO_STOP

    return stop


def collect_and_store(
    engine: Engine,
    parser: SiteParser,
    pages: SitePages,
    *,
    today: date,
    max_per_run: int = DEFAULT_MAX_PER_RUN,
) -> CollectReport:
    """수집 한 번을 돌려 새 공고를 넣는다. 로그인 실패 · 첫 목록 실패는 CollectError로 올라간다.

    v1처럼 최신순에서 30일보다 오래된 공고를 만나면 멈춘다(days_back). 마감순 목록이 있는
    사이트(위시켓)는 상한의 2/3을 최신순, 나머지를 마감 임박순에 쓴다. 마감순은 30일보다 먼 마감을
    만나면 멈춘다(v1 sort_by=deadline, ADR-081). 첫 판을 먼저 넣어서 두 판이 같은 공고를 두 번 열지
    않는다.
    """
    registered = lambda number: is_registered(engine, JobKey(parser.site, number))  # noqa: E731
    deadline_pages = getattr(pages, "deadline_order", None)
    newest_share = max_per_run if deadline_pages is None else max(1, max_per_run * 2 // 3)
    first = collect(
        parser,
        pages,
        today=today,
        is_registered=registered,
        max_per_run=newest_share,
        stop_at=_either(lambda item: is_too_old(item, today), _closed_streak()),
    )
    report = store_collected(engine, first, today=today)
    if deadline_pages is None or newest_share >= max_per_run:
        return report
    latest = today + timedelta(days=DAYS_BACK)
    second = collect(
        parser,
        deadline_pages(),
        today=today,
        is_registered=registered,
        max_per_run=max_per_run - newest_share,
        stop_at=_either(lambda item: _deadline_after(item, today, latest), _closed_streak()),
    )
    return merge_reports(report, store_collected(engine, second, today=today))


DAYS_BACK = 30
"""v1 schemas.py `days_back = 30`."""


def _deadline_after(item: ListItem, today: date, latest: date) -> bool:
    if item.deadline_text is None:
        return False
    deadline = read_site_date(item.deadline_text, today=today)
    return deadline is not None and deadline > latest


def merge_reports(first: CollectReport, second: CollectReport) -> CollectReport:
    skipped = dict(first.skipped)
    for reason, count in second.skipped.items():
        skipped[reason] = skipped.get(reason, 0) + count
    return CollectReport(
        site=first.site,
        new_job_ids=first.new_job_ids + second.new_job_ids,
        already_registered=first.already_registered + second.already_registered,
        skipped=dict(sorted(skipped.items())),
        failures=first.failures + second.failures,
        unreadable_list_items=first.unreadable_list_items + second.unreadable_list_items,
        newest_posted_on=max(
            (d for d in (first.newest_posted_on, second.newest_posted_on) if d is not None),
            default=None,
        ),
    )


def store_collected(
    engine: Engine,
    run: CollectRun,
    *,
    today: date,
    clock: Callable[[], datetime] = utc_now,
) -> CollectReport:
    """읽은 공고를 넣고(공고마다 짧은 트랜잭션), 목록에서 본 칸을 모두 시장 원장에 남긴다(ADR-153).
    원장은 공고를 넣은 뒤에 쓴다: 원장 쓰기가 실패해도 가져온 공고는 남는다."""
    new_job_ids: list[int] = []
    already_registered = 0
    for listing in run.listings:
        result = register_collected(engine, listing)
        if result.is_new:
            new_job_ids.append(result.job_id)
        else:
            already_registered += 1
    record_seen(engine, run.site, run.seen, today=today, seen_at=clock())
    posted = [
        day
        for item in run.seen
        if (day := resolve_posted_on(item.posted_on, item.posted_days_ago, today)) is not None
    ]
    return CollectReport(
        newest_posted_on=max(posted, default=None),
        site=run.site,
        new_job_ids=tuple(new_job_ids),
        already_registered=already_registered,
        skipped={reason.value: count for reason, count in sorted(run.skipped.items())},
        failures=run.failures,
        unreadable_list_items=run.unreadable_list_items,
    )


def run_collection(
    engine: Engine,
    parser: SiteParser,
    pages: SitePages,
    *,
    today: date,
    max_per_run: int | None = None,
    mode: CollectMode | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> CollectReport:
    """수집 한 번을 돌리고, 성공하든 실패하든 실행 기록(collect_runs) 한 줄을 남긴다(S9).
    실패(CollectError)는 기록한 뒤 다시 올린다.

    max_per_run을 주면 사람이 정한 수만큼(예전 방식, manual)이다. 주지 않으면 자동 방식이다: mode를
    주면 그것, 아니면 기록을 보고 전부 쓸기 · 새것만을 고른다(ADR-097)."""
    started_at = clock()
    if max_per_run is None and mode is None:
        mode = choose_mode(engine, parser.site, started_at)
    try:
        if max_per_run is not None:
            report = collect_and_store(engine, parser, pages, today=today, max_per_run=max_per_run)
            report = replace(report, mode=CollectMode.MANUAL)
        else:
            assert mode is not None
            report = sweep_and_store(engine, parser, pages, today=today, mode=mode)
    except CollectError as error:
        _record_run(engine, parser.site, started_at, clock(), None, str(error), mode)
        raise
    _record_run(engine, parser.site, started_at, clock(), report, None, report.mode)
    return report


def _record_run(
    engine: Engine,
    site: Site,
    started_at: datetime,
    finished_at: datetime,
    report: CollectReport | None,
    error: str | None,
    mode: CollectMode | None = None,
) -> None:
    with Session(engine) as session, session.begin():
        session.add(
            CollectRunRecord(
                site=site,
                started_at=started_at,
                finished_at=finished_at,
                is_successful=report is not None,
                new_count=len(report.new_job_ids) if report else 0,
                already_registered=report.already_registered if report else 0,
                skipped=dict(report.skipped) if report else {},
                failures=[
                    {"url": failure.url, "reason": failure.reason}
                    for failure in (report.failures if report else ())
                ],
                unreadable_list_items=report.unreadable_list_items if report else 0,
                error=error,
                mode=str(mode) if mode is not None else None,
            )
        )
