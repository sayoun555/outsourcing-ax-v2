"""일이 끝난 뒤 밖으로 알리기(E10 · ADR-066 · ADR-079): 디스코드 알림과 n8n 사건을 한곳에서 보낸다.
명령줄(`oax collect` · `oax run` · `oax apply`) · 스케줄러 · 웹이 같은 함수를 쓴다. 못 보내도 흐름은
그대로다.
"""

from sqlalchemy import Engine

from oax.application.closed_check import ClosedCheckReport
from oax.application.collect import CollectReport
from oax.application.events import EventKind, emit, sink_from
from oax.application.notify import (
    APPROVAL_HEADING,
    NEW_JOBS_HEADING,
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
    """디스코드 "새 공고"와 n8n `jobs.collected`. 디스코드 결과(보냄 · 실패 · 안 보냄)를
    돌려준다."""
    notifier, _ = notifier_from(settings)
    sent = notify_jobs(
        notifier, engine, NEW_JOBS_HEADING, report.new_job_ids, web_base_url(settings)
    )
    if report.new_job_ids:
        emit(
            sink_from(settings),
            engine,
            settings,
            EventKind.JOBS_COLLECTED,
            job_ids=report.new_job_ids,
            detail={"site": site},
        )
    return sent


def after_pipeline(settings: Settings, engine: Engine, report: RunReport) -> bool | None:
    """디스코드 "결재 필요"와 n8n 사건(결재 필요 · 초안 완성 · 실패 · 마감일 지남)."""
    approval = needing_approval(report.moved)
    notifier, _ = notifier_from(settings)
    sent = notify_jobs(notifier, engine, APPROVAL_HEADING, approval, web_base_url(settings))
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
