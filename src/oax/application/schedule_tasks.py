"""스케줄러가 도는 일(설계 E7, ADR-055 · ADR-077): 사이트마다 수집 · 마감 확인, 그리고 처리.
사이트 일은 일마다 브라우저를 열고 닫는다."""

from collections.abc import Callable
from datetime import date, timedelta

from sqlalchemy import Engine

from oax.application.closed_check import check_closed
from oax.application.collect import CollectReport, run_collection, utc_now
from oax.application.outbound import (
    after_closed_check,
    after_collection,
    after_pipeline,
    site_login_failed,
)
from oax.application.pipeline import DEFAULT_MAX_LLM_CALLS, run_pipeline
from oax.application.retention import purge_old_jobs
from oax.application.run_command import RunRefusedError, pipeline_context
from oax.application.scheduler import CLOSED_CHECK_EVERY, COLLECT_EVERY, Task, TaskFailedError
from oax.domain.facts import InvalidFactsError
from oax.domain.job import Site
from oax.infrastructure.collectors.base import LoginFailedError
from oax.infrastructure.collectors.sites import open_site_collector
from oax.settings import Settings

PIPELINE_TASK_NAME = "처리"
PURGE_TASK_NAME = "정리"
PURGE_EVERY = timedelta(days=1)


def scheduled_tasks(
    engine: Engine, settings: Settings, *, today: Callable[[], date] = date.today
) -> list[Task]:
    """할 일 목록. 수집이 꺼져 있으면(E4) 사이트 일이 없고, 자동화하지 않는 사이트
    (OAX_AUTOMATION_SITES)의 일도 만들지 않는다(ADR-074). 처리는 목록 끝에 둬서 같은 틱의 수집
    뒤에 돈다. 처리 간격이 0이면 처리는 없다(ADR-077)."""
    tasks = []
    if settings.collect_enabled:
        for site in Site:
            if not settings.automates(site):
                continue
            collect = collect_action(engine, settings, site, today)
            check = check_action(engine, settings, site, today)
            tasks.append(Task(f"{site} 수집", COLLECT_EVERY, collect, group=str(site)))
            tasks.append(Task(f"{site} 마감 확인", CLOSED_CHECK_EVERY, check, group=str(site)))
    if settings.pipeline_every_minutes > 0:
        every = timedelta(minutes=settings.pipeline_every_minutes)
        tasks.append(Task(PIPELINE_TASK_NAME, every, process_action(engine, settings, today)))
    if settings.purge_after_days > 0:
        tasks.append(Task(PURGE_TASK_NAME, PURGE_EVERY, purge_action(engine, settings)))
    return tasks


def collect_action(
    engine: Engine, settings: Settings, site: Site, today: Callable[[], date] = date.today
) -> Callable[[], str]:
    """수집 한 번(스케줄러 · `/api/collect`). 실행 잠금은 부르는 쪽이 쥔다."""

    def action() -> str:
        try:
            with open_site_collector(settings, site) as collector:
                report = run_collection(engine, collector.parser, collector.pages, today=today())
        except LoginFailedError:
            site_login_failed(settings, engine, str(site))
            raise
        sent = after_collection(settings, engine, str(site), report)
        return describe_collect(report) + ("" if sent is not False else " · 알림 실패")

    return action


def describe_collect(report: CollectReport) -> str:
    skipped = sum(report.skipped.values())
    return (
        f"새 공고 {len(report.new_job_ids)}, 이미 있음 {report.already_registered}, "
        f"거름 {skipped}, 실패 {len(report.failures)}"
    )


def check_action(
    engine: Engine, settings: Settings, site: Site, today: Callable[[], date] = date.today
) -> Callable[[], str]:
    def action() -> str:
        try:
            with open_site_collector(settings, site) as collector:
                report = check_closed(engine, collector.parser, collector.pages, today=today())
        except LoginFailedError:
            site_login_failed(settings, engine, str(site))
            raise
        after_closed_check(settings, engine, report)
        return (
            f"확인 {report.checked}, 마감으로 옮김 {len(report.closed)}, "
            f"건너뜀 {len(report.skipped)}"
        )

    return action


def process_action(
    engine: Engine, settings: Settings, today: Callable[[], date] = date.today
) -> Callable[[], str]:
    """`oax run`과 같은 일(스케줄러 · `/api/process`). 실행 잠금은 부르는 쪽이 쥔다."""

    def action() -> str:
        try:
            with pipeline_context(engine, settings, today()) as context:
                report = run_pipeline(engine, context, max_llm_calls=DEFAULT_MAX_LLM_CALLS)
        except (RunRefusedError, InvalidFactsError) as error:
            # 사실 그래프 검수 전 같은, 사람이 할 일이다. 이유를 그대로 보인다.
            raise TaskFailedError(str(error)) from error
        except OSError as error:
            raise TaskFailedError(f"설정 파일을 읽지 못했다({type(error).__name__})") from error
        after_pipeline(settings, engine, report)
        return (
            f"옮긴 전이 {len(report.moved)}, 실패 {len(report.failed)}, "
            f"LLM 호출 {report.llm_calls}번"
        )

    return action


def purge_action(engine: Engine, settings: Settings) -> Callable[[], str]:
    """오래된 숨김 · 마감 · 거절 공고의 본문 · 첨부를 정리한다(ADR-086). 하루에 한 번."""

    def action() -> str:
        report = purge_old_jobs(engine, now=utc_now(), after_days=settings.purge_after_days)
        line = f"정리한 공고 {len(report.purged_job_ids)}"
        if report.purged_job_ids and not report.vacuumed:
            line += " · 파일 줄이기는 다음에"
        return line

    return action
