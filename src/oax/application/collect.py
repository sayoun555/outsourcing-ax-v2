"""수집 실행과 저장(설계 E6 · E7 · S2 · S4 · S9): 사이트 수집 한 번을 돌리고, 읽은 공고를 넣는다.

브라우저 작업은 트랜잭션 밖에서 하고, 공고마다 짧은 트랜잭션으로 넣는다(S4). 공고 하나를 넣다가
실패해도 다른 공고는 넣는다. 결과 보고에는 건수 · 실패 이유 · 공고 주소만 있고, 계정 · 본문은 없다.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from oax.application.intake import is_registered, register_collected
from oax.domain.job import JobKey, Site
from oax.domain.listing import ListingFailure
from oax.infrastructure.collectors.base import (
    DEFAULT_MAX_PER_RUN,
    CollectError,
    CollectRun,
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


def collect_and_store(
    engine: Engine,
    parser: SiteParser,
    pages: SitePages,
    *,
    today: date,
    max_per_run: int = DEFAULT_MAX_PER_RUN,
) -> CollectReport:
    """수집 한 번을 돌려 새 공고를 넣는다. 로그인 실패 · 첫 목록 실패는 CollectError로 올라간다."""
    run = collect(
        parser,
        pages,
        today=today,
        is_registered=lambda number: is_registered(engine, JobKey(parser.site, number)),
        max_per_run=max_per_run,
    )
    return store_collected(engine, run)


def store_collected(engine: Engine, run: CollectRun) -> CollectReport:
    new_job_ids: list[int] = []
    already_registered = 0
    for listing in run.listings:
        result = register_collected(engine, listing)
        if result.is_new:
            new_job_ids.append(result.job_id)
        else:
            already_registered += 1
    return CollectReport(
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
    max_per_run: int = DEFAULT_MAX_PER_RUN,
    clock: Callable[[], datetime] = utc_now,
) -> CollectReport:
    """수집 한 번을 돌리고, 성공하든 실패하든 실행 기록(collect_runs) 한 줄을 남긴다(S9).
    실패(CollectError)는 기록한 뒤 다시 올린다."""
    started_at = clock()
    try:
        report = collect_and_store(engine, parser, pages, today=today, max_per_run=max_per_run)
    except CollectError as error:
        _record_run(engine, parser.site, started_at, clock(), None, str(error))
        raise
    _record_run(engine, parser.site, started_at, clock(), report, None)
    return report


def _record_run(
    engine: Engine,
    site: Site,
    started_at: datetime,
    finished_at: datetime,
    report: CollectReport | None,
    error: str | None,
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
            )
        )
