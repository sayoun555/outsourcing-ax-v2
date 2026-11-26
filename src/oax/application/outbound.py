"""일이 끝난 뒤 밖으로 알리기(E10 · ADR-066 · ADR-079): 디스코드 알림과 n8n 사건을 한곳에서 보낸다.
명령줄(`oax collect` · `oax run` · `oax apply`) · 스케줄러 · 웹이 같은 함수를 쓴다. 못 보내도 흐름은
그대로다.
"""

from dataclasses import dataclass, field

from sqlalchemy import Engine

from oax.application.closed_check import ClosedCheckReport
from oax.application.collect import CollectReport
from oax.application.events import EventKind, emit, sink_from
from oax.application.notify import (
    NEW_JOBS_HEADING,
    analyzed,
    needing_approval,
    notifier_from,
    notify_jobs,
    web_base_url,
)
from oax.application.pipeline import RunReport
from oax.domain.job import JobStatus
from oax.settings import Settings

DEADLINE_PASSED = "마감일 지남"


def after_collection(
    settings: Settings, engine: Engine, site: str, report: CollectReport
) -> bool | None:
    """n8n `jobs.collected`. 디스코드는 여기서 보내지 않는다: v1처럼 AI 분석(요약 · 적합도 · 판정)이
    끝난 뒤 공고마다 한 번 보낸다(`after_pipeline`, ADR-089). 디스코드를 보내지 않으므로
    None이다."""
    if report.new_job_ids:
        emit(
            sink_from(settings),
            engine,
            settings,
            EventKind.JOBS_COLLECTED,
            job_ids=report.new_job_ids,
            detail={"site": site},
        )
    return None


@dataclass
class JobAlerts:
    """파이프라인 콜백(ADR-096): 공고 하나의 분석(요약 · 적합도 · 판정)이 끝나는 순간 디스코드
    "새 공고"를 그 공고 하나로 보낸다. 실행이 다 끝나기를 기다리지 않는다."""

    settings: Settings
    engine: Engine
    results: list[bool] = field(default_factory=list)

    def __call__(self, job_id: int, source: str, target: str) -> None:
        if source != str(JobStatus.SCORED):
            return
        notifier, _ = notifier_from(self.settings)
        sent = notify_jobs(
            notifier, self.engine, NEW_JOBS_HEADING, [job_id], web_base_url(self.settings)
        )
        if sent is not None:
            self.results.append(sent)

    @property
    def sent(self) -> bool | None:
        """보냈으면 True, 하나라도 실패면 False, 보낸 것이 없으면 None(`notify_jobs`와 같은 뜻)."""
        return all(self.results) if self.results else None


def after_pipeline(
    settings: Settings, engine: Engine, report: RunReport, *, alerts: JobAlerts | None = None
) -> bool | None:
    """디스코드 "새 공고"(이번 실행에서 분석이 끝난 공고마다 요약 · 적합도 · 판정, ADR-089)와 n8n
    사건(결재 필요 · 초안 완성 · 실패 · 마감일 지남). alerts(콜백)로 이미 보냈으면 디스코드는 다시
    보내지 않는다(ADR-096)."""
    approval = needing_approval(report.moved)
    if alerts is not None:
        sent = alerts.sent
    else:
        notifier, _ = notifier_from(settings)
        sent = notify_jobs(
            notifier, engine, NEW_JOBS_HEADING, analyzed(report.moved), web_base_url(settings)
        )
    sink = sink_from(settings)
    if sink is None:
        return sent
    if approval:
        emit(sink, engine, settings, EventKind.JOBS_NEED_APPROVAL, job_ids=approval)
    drafted = [job for job, _, to in report.moved if to == str(JobStatus.DRAFTED)]
    if drafted:
        emit(sink, engine, settings, EventKind.DRAFT_READY, job_ids=drafted)
    for job_id, stage, reason in report.failed:
        detail = {"stage": stage, "reason": reason}
        emit(sink, engine, settings, EventKind.JOB_FAILED, job_ids=[job_id], detail=detail)
    for job_id in report.over:
        detail = {"reason": DEADLINE_PASSED}
        emit(sink, engine, settings, EventKind.JOB_CLOSED, job_ids=[job_id], detail=detail)
    return sent


def after_closed_check(settings: Settings, engine: Engine, report: ClosedCheckReport) -> None:
    sink = sink_from(settings)
    for job_id in report.closed:
        detail = {"reason": report.reasons.get(job_id, "마감된 공고")}
        emit(sink, engine, settings, EventKind.JOB_CLOSED, job_ids=[job_id], detail=detail)


def site_login_failed(settings: Settings, engine: Engine, site: str) -> None:
    emit(sink_from(settings), engine, settings, EventKind.SITE_LOGIN_FAILED, detail={"site": site})


def after_apply(
    settings: Settings,
    engine: Engine,
    job_id: int,
    *,
    outcome: str,
    mode: str,
    reason: str | None = None,
    submit_clicked: bool = False,
    bid_price_won: int | None = None,
    bid_period_days: int | None = None,
) -> None:
    emit(
        sink_from(settings),
        engine,
        settings,
        EventKind.APPLY_RESULT,
        job_ids=[job_id],
        detail={
            "outcome": outcome,
            "mode": mode,
            "reason": reason,
            "submit_clicked": submit_clicked,
            "bid_price_won": bid_price_won,
            "bid_period_days": bid_period_days,
        },
    )


def after_result(settings: Settings, engine: Engine, job_id: int, result: str) -> None:
    emit(
        sink_from(settings),
        engine,
        settings,
        EventKind.APPLICATION_RESULT,
        job_ids=[job_id],
        detail={"result": result},
    )
