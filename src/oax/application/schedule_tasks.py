"""스케줄러가 도는 일(설계 E7, ADR-055): 사이트마다 수집 · 마감 확인. 일마다 브라우저를 열고
닫는다."""

from collections.abc import Callable
from datetime import date

from sqlalchemy import Engine

from oax.application.closed_check import check_closed
from oax.application.collect import CollectReport, run_collection
from oax.application.notify import NEW_JOBS_HEADING, notifier_from, notify_jobs, web_base_url
from oax.application.scheduler import CLOSED_CHECK_EVERY, COLLECT_EVERY, Task
from oax.domain.job import Site
from oax.infrastructure.collectors.sites import open_site_collector
from oax.settings import Settings


def scheduled_tasks(
    engine: Engine, settings: Settings, *, today: Callable[[], date] = date.today
) -> list[Task]:
    """수집이 꺼져 있으면 빈 목록이다(E4). 자동화하지 않는 사이트(OAX_AUTOMATION_SITES)의 일은
    만들지 않는다(ADR-074)."""
    if not settings.collect_enabled:
        return []
    tasks = []
    for site in Site:
        if not settings.automates(site):
            continue
        collect = _collect(engine, settings, site, today)
        check = _check(engine, settings, site, today)
        tasks.append(Task(f"{site} 수집", COLLECT_EVERY, collect, group=str(site)))
        tasks.append(Task(f"{site} 마감 확인", CLOSED_CHECK_EVERY, check, group=str(site)))
    return tasks


def _collect(
    engine: Engine, settings: Settings, site: Site, today: Callable[[], date]
) -> Callable[[], str]:
    def action() -> str:
        with open_site_collector(settings, site) as collector:
            report = run_collection(engine, collector.parser, collector.pages, today=today())
        notifier, _ = notifier_from(settings)
        sent = notify_jobs(
            notifier, engine, NEW_JOBS_HEADING, report.new_job_ids, web_base_url(settings)
        )
        return describe_collect(report) + ("" if sent is not False else " · 알림 실패")

    return action


def describe_collect(report: CollectReport) -> str:
    skipped = sum(report.skipped.values())
    return (
        f"새 공고 {len(report.new_job_ids)}, 이미 있음 {report.already_registered}, "
        f"거름 {skipped}, 실패 {len(report.failures)}"
    )


def _check(
    engine: Engine, settings: Settings, site: Site, today: Callable[[], date]
) -> Callable[[], str]:
    def action() -> str:
        with open_site_collector(settings, site) as collector:
            report = check_closed(engine, collector.parser, collector.pages, today=today())
        return (
            f"확인 {report.checked}, 마감으로 옮김 {len(report.closed)}, "
            f"건너뜀 {len(report.skipped)}"
        )

    return action
