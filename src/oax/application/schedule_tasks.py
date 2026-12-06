"""스케줄러가 도는 일(설계 E7, ADR-055 · ADR-077): 사이트마다 수집 · 마감 확인, 위시켓 지원 결과
확인(ADR-132), 그리고 처리. 사이트 일은 일마다 브라우저를 열고 닫는다."""

from collections.abc import Callable
from datetime import date, datetime, timedelta

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.application.applications import RESULTS
from oax.application.closed_check import check_closed
from oax.application.collect import (
    MODE_LABELS,
    CollectMode,
    CollectReport,
    run_collection,
    utc_now,
)
from oax.application.notify import notify_jobs, result_notifier_from, web_base_url
from oax.application.outbound import (
    JobAlerts,
    after_closed_check,
    after_collection,
    after_pipeline,
    after_result,
    site_login_failed,
)
from oax.application.pipeline import DEFAULT_MAX_LLM_CALLS, run_pipeline
from oax.application.result_sync import describe as describe_results
from oax.application.result_sync import sync_results
from oax.application.retention import purge_old_jobs
from oax.application.run_command import RunRefusedError, pipeline_context
from oax.application.scheduler import CLOSED_CHECK_EVERY, COLLECT_EVERY, Task, TaskFailedError
from oax.domain.facts import InvalidFactsError
from oax.domain.job import Actor, JobStatus, Site
from oax.infrastructure.collectors.base import LoginFailedError
from oax.infrastructure.collectors.sites import open_site_collector
from oax.infrastructure.collectors.wishket import WishketPages
from oax.infrastructure.db.models import AuditLogEntry
from oax.settings import Settings

PIPELINE_TASK_NAME = "처리"
PURGE_TASK_NAME = "정리"
PURGE_EVERY = timedelta(days=1)
RESULT_CHECK_EVERY = timedelta(hours=6)
"""위시켓 지원 결과 확인 간격(ADR-132). 단계 화면 8개를 읽어 한 번에 1~2분이다."""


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
            tasks.append(
                Task(
                    f"{site} 수집",
                    COLLECT_EVERY,
                    collect,
                    group=str(site),
                    daily_at=settings.collect_at,
                )
            )
            tasks.append(Task(f"{site} 마감 확인", CLOSED_CHECK_EVERY, check, group=str(site)))
            if site is Site.WISHKET:
                results = result_action(engine, settings)
                tasks.append(
                    Task(f"{site} 결과 확인", RESULT_CHECK_EVERY, results, group=str(site))
                )
    if settings.pipeline_every_minutes > 0:
        every = timedelta(minutes=settings.pipeline_every_minutes)
        process = process_action(engine, settings, today)
        tasks.append(
            Task(
                PIPELINE_TASK_NAME,
                every,
                process,
                again_soon=lambda: process.more_work,
                wake=draft_requested_since(engine),
            )
        )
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
    line = (
        f"새 공고 {len(report.new_job_ids)}, 이미 있음 {report.already_registered}, "
        f"거름 {skipped}, 실패 {len(report.failures)}"
    )
    if report.mode is not None and report.mode is not CollectMode.MANUAL:
        line += f" · {MODE_LABELS[report.mode]}"
    if report.newest_posted_on is not None:
        # 새 공고 0건일 때 사이트에 새 공고가 없던 것인지 보인다(ADR-166, 2026-12-05 · 06 주말).
        line += f" · 사이트 최신 등록 {posted_label(report.newest_posted_on)}"
    return line


def posted_label(day: date) -> str:
    """ "12-04(금)" 꼴."""
    return f"{day:%m-%d}({'월화수목금토일'[day.weekday()]})"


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


def result_action(
    engine: Engine, settings: Settings, now: Callable[[], datetime] = utc_now
) -> Callable[[], str]:
    """위시켓 지원 결과 확인 한 번(ADR-132, 스케줄러 · `oax results`). 실행 잠금은 부르는 쪽이
    쥔다. 바뀐 결과마다 사건(APPLICATION_RESULT)을 보낸다."""

    def action() -> str:
        try:
            with open_site_collector(settings, Site.WISHKET) as collector:
                pages = collector.pages
                if not isinstance(pages, WishketPages):
                    raise TypeError("위시켓 수집기가 아니다")
                report = sync_results(engine, pages, now=now())
        except LoginFailedError:
            site_login_failed(settings, engine, str(Site.WISHKET))
            raise
        notifier, _ = result_notifier_from(settings)
        for job_id, _, new in report.changed:
            after_result(settings, engine, job_id, new)
            # 디스코드에도 공고마다 알린다(사용자: "여기로 알림 가도록해줘"). 결과 웹훅이 있으면
            # 공고 알림과 다른 채널("결과알림")로 간다(ADR-141).
            notify_jobs(
                notifier, engine, f"지원 결과 · {RESULTS[new]}", [job_id], web_base_url(settings)
            )
        return describe_results(report)

    return action


class ProcessAction:
    """`oax run`과 같은 일(스케줄러 · `/api/process` · 웹 "지금 처리"). 실행 잠금은 부르는 쪽이
    쥔다.

    공고마다 분석이 끝나면 곧바로 디스코드로 알린다(콜백). 호출 상한에 닿아 멈췄으면 `more_work`가
    참이라 스케줄러가 30분을 기다리지 않고 다음 틱에 이어서 한다. AI를 지금 쓸 수 없으면(한도 ·
    로그인) 공고는 그 자리에 두고 실패 줄로 알린다. 다음 주기에 이어서 한다(ADR-096)."""

    def __init__(self, engine: Engine, settings: Settings, today: Callable[[], date]) -> None:
        self._engine = engine
        self._settings = settings
        self._today = today
        self.more_work = False

    def __call__(self) -> str:
        engine, settings = self._engine, self._settings
        self.more_work = False
        alerts = JobAlerts(settings, engine)
        try:
            with pipeline_context(engine, settings, self._today()) as context:
                report = run_pipeline(
                    engine,
                    context,
                    max_llm_calls=DEFAULT_MAX_LLM_CALLS,
                    workers=settings.pipeline_workers,
                    on_move=alerts,
                )
        except (RunRefusedError, InvalidFactsError) as error:
            # 사실 그래프 검수 전 같은, 사람이 할 일이다. 이유를 그대로 보인다.
            raise TaskFailedError(str(error)) from error
        except OSError as error:
            raise TaskFailedError(f"설정 파일을 읽지 못했다({type(error).__name__})") from error
        after_pipeline(settings, engine, report, alerts=alerts)
        line = (
            f"옮긴 전이 {len(report.moved)}, 실패 {len(report.failed)}, "
            f"LLM 호출 {report.llm_calls}번"
        )
        if report.retried_later:
            line += f", 시간 초과로 미룬 공고 {len(report.retried_later)}"
        if report.paused is not None:
            raise TaskFailedError(
                f"AI를 지금 쓸 수 없어 멈췄다({report.paused}) · {line} · 다음에 이어서 한다"
            )
        self.more_work = report.more_work
        return line + (" · 밀린 공고가 있어 곧 이어서 한다" if self.more_work else "")


def process_action(
    engine: Engine, settings: Settings, today: Callable[[], date] = date.today
) -> ProcessAction:
    return ProcessAction(engine, settings, today)


def purge_action(engine: Engine, settings: Settings) -> Callable[[], str]:
    """오래된 숨김 · 마감 · 거절 공고의 본문 · 첨부를 정리한다(ADR-086). 하루에 한 번."""

    def action() -> str:
        report = purge_old_jobs(engine, now=utc_now(), after_days=settings.purge_after_days)
        line = f"정리한 공고 {len(report.purged_job_ids)}"
        if report.purged_job_ids and not report.vacuumed:
            line += " · 파일 줄이기는 다음에"
        return line

    return action


def draft_requested_since(engine: Engine) -> Callable[[datetime | None], bool]:
    """지난 처리 시작 뒤로 사람이 초안을 요청(다시 만들기 · 다시 시도 포함)했는가. 스케줄러가 1분
    틱마다 묻는다(ADR-119). 사용자: "3개 만들고 있는데 왜 처리 중에서 안 가지?" — 처리 주기
    (30분)를 기다리고 있었다."""

    def wake(since: datetime | None) -> bool:
        if since is None:
            return False  # 처음 틱에는 어차피 돈다
        with Session(engine) as session:
            found = session.scalar(
                select(AuditLogEntry.id)
                .where(
                    AuditLogEntry.actor == Actor.HUMAN,
                    AuditLogEntry.to_status == JobStatus.DRAFT_REQUESTED,
                    AuditLogEntry.created_at > since,
                )
                .limit(1)
            )
        return found is not None

    return wake
