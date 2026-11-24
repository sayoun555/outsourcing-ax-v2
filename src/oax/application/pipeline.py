"""파이프라인(설계 구성 요소 "파이프라인", A-R4.2 · D14 · D15 · D16 · S4 · S8 · S9, ADR-053).

등록된 공고를 처리 단계마다 한 칸씩 옮긴다.

    NEW ─첨부 추출→ PARSED ─요구 추출 · 요약→ EXTRACTED ─적합도 두 방식→ SCORED ─정책→
        POLICY_REJECTED | NEEDS_APPROVAL | AUTO_DRAFT
    AUTO_DRAFT · DRAFT_REQUESTED ─제안서 · 커스텀 답변→ DRAFTED

- 단계마다 일(LLM 호출 · 첨부 추출)은 트랜잭션 밖에서 하고, 결과 · 전이 · 감사 로그 한 건을 짧은
  트랜잭션으로 저장한다(D15 · S4). 그사이 웹이 공고를 바꿨으면(version 충돌) 이번 실행에서 그 공고를
  건너뛴다.
- 단계가 실패하면 그 공고만 FAILED(단계 · 횟수 · 이유)가 되고 다음 공고로 간다. 자동으로 다시 돌지
  않는다(사람의 다시 시도만, ADR-021).
- 판정에 쓰지 않는 일(요약, v1식 점수)이 실패하면 공고를 멈추지 않고 감사 로그에 이유만 남긴다.
- 실행 한 번의 LLM 호출 수에 상한을 둔다(S8). 다음 단계를 돌 만큼 남지 않으면 그 자리에서 멈춘다.
- 마감일이 지난 공고는 끝나지 않았으면 OVER로 옮긴다.
"""

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from oax.application.pipeline_steps import (
    STEPS,
    LlmBudget,
    PipelineContext,
    Step,
    StepFailure,
)
from oax.domain.job import Actor, JobFailure, JobState, JobStatus
from oax.infrastructure.db.models import AuditLogEntry, Job

DEFAULT_MAX_LLM_CALLS = 20
"""실행 한 번의 LLM 호출 상한(S8). 공고 하나를 초안까지 보내는 데 4~5번이 든다."""
DEFAULT_MAX_JOBS = 50

STEP_ACTIONS = {
    JobStatus.NEW: "PARSE",
    JobStatus.PARSED: "EXTRACT",
    JobStatus.EXTRACTED: "SCORE",
    JobStatus.AUTO_DRAFT: "DRAFT",
    JobStatus.DRAFT_REQUESTED: "DRAFT",
}
"""전이 하나의 감사 로그 행동 이름. SCORED → 정책 분류는 POLICY_DECISION(정책 응용)이다."""
FAIL_ACTION = "FAIL"
DEADLINE_ACTION = "DEADLINE_OVER"

# 실행 맥락 · 보고


@dataclass
class RunReport:
    moved: list[tuple[int, str, str]] = field(default_factory=list)
    """(공고, 전, 후). 단계를 지난 전이마다 하나."""
    failed: list[tuple[int, str, str]] = field(default_factory=list)
    """(공고, 실패한 단계, 이유)."""
    conflicts: list[int] = field(default_factory=list)
    """저장 직전에 다른 곳(웹)이 바꿔 건너뛴 공고."""
    over: list[int] = field(default_factory=list)
    llm_calls: int = 0
    stopped_by_llm_limit: bool = False


# 실행


def run_pipeline(
    engine: Engine,
    context: PipelineContext,
    *,
    max_llm_calls: int = DEFAULT_MAX_LLM_CALLS,
    max_jobs: int = DEFAULT_MAX_JOBS,
) -> RunReport:
    report = RunReport()
    _close_overdue(engine, context.today, report)
    budget = LlmBudget(context.adapter, max_llm_calls)
    for job_id in _workable_job_ids(engine, max_jobs):
        if not _advance(engine, job_id, context, budget, report):
            report.stopped_by_llm_limit = True
            break
    report.llm_calls = budget.used
    return report


def _workable_job_ids(engine: Engine, max_jobs: int) -> list[int]:
    with Session(engine) as session:
        statement = (
            select(Job.id)
            .where(Job.status.in_([str(status) for status in STEPS]))
            .order_by(Job.id)
            .limit(max_jobs)
        )
        return list(session.scalars(statement))


def _advance(
    engine: Engine, job_id: int, context: PipelineContext, budget: LlmBudget, report: RunReport
) -> bool:
    """공고를 갈 수 있는 데까지 옮긴다. LLM 상한 때문에 멈췄으면 False다."""
    while True:
        with Session(engine) as session:
            job = session.get_one(Job, job_id)
            status = JobStatus(job.status)
            step = STEPS.get(status)
            if step is None:
                return True
            needed = step.llm_calls(job, context)
        if needed > budget.remaining:
            return False
        if not _run_step(engine, job_id, status, step, context, budget, report):
            return True


def _run_step(
    engine: Engine,
    job_id: int,
    status: JobStatus,
    step: Step,
    context: PipelineContext,
    budget: LlmBudget,
    report: RunReport,
) -> bool:
    """단계 하나. 다음 상태로 옮겼으면 True, 실패 · 충돌이면 False다."""
    try:
        save = step.work(engine, job_id, context, budget)
    except StepFailure as error:
        _record_failure(engine, job_id, status, str(error), report)
        return False
    except Exception as error:
        # 버그도 그 공고만 멈추고 사람이 보게 한다. 이유에는 예외 종류만 적는다.
        _record_failure(
            engine, job_id, status, f"예상하지 못한 오류({type(error).__name__})", report
        )
        return False
    try:
        with Session(engine) as session, session.begin():
            job = session.get_one(Job, job_id)
            if JobStatus(job.status) is not status:
                raise StaleDataError("다른 곳에서 상태가 바뀌었다")
            target = save(session, job)
            if status is not JobStatus.SCORED:
                _move(session, job, status, target)
            _clear_failure(job)
    except StaleDataError:
        report.conflicts.append(job_id)
        return False
    report.moved.append((job_id, str(status), str(target)))
    return True


def _move(session: Session, job: Job, current: JobStatus, target: JobStatus) -> None:
    next_state = _state_of(job).move_to(target, Actor.PIPELINE)
    job.status = next_state.status
    session.add(
        AuditLogEntry(
            job_id=job.id,
            actor=Actor.PIPELINE,
            action=STEP_ACTIONS[current],
            from_status=current,
            to_status=next_state.status,
        )
    )


def _state_of(job: Job) -> JobState:
    failure = None
    if job.failure_stage is not None:
        failure = JobFailure(
            JobStatus(job.failure_stage), job.failure_attempts or 1, job.failure_reason or "?"
        )
    return JobState(JobStatus(job.status), failure)


def _clear_failure(job: Job) -> None:
    job.failure_stage = None
    job.failure_attempts = None
    job.failure_reason = None


def _record_failure(
    engine: Engine, job_id: int, status: JobStatus, reason: str, report: RunReport
) -> None:
    try:
        with Session(engine) as session, session.begin():
            job = session.get_one(Job, job_id)
            if JobStatus(job.status) is not status:
                raise StaleDataError("다른 곳에서 상태가 바뀌었다")
            failed = _state_of(job).fail(reason, Actor.PIPELINE)
            assert failed.failure is not None
            job.status = failed.status
            job.failure_stage = failed.failure.stage
            job.failure_attempts = failed.failure.attempts
            job.failure_reason = failed.failure.reason
            session.add(
                AuditLogEntry(
                    job_id=job_id,
                    actor=Actor.PIPELINE,
                    action=FAIL_ACTION,
                    from_status=status,
                    to_status=JobStatus.FAILED,
                    detail={"attempts": failed.failure.attempts, "reason": reason},
                )
            )
    except StaleDataError:
        report.conflicts.append(job_id)
        return
    report.failed.append((job_id, str(status), reason))


def _close_overdue(engine: Engine, today: date, report: RunReport) -> None:
    """마감일이 오늘보다 앞이고 끝나지 않은 공고를 OVER로 옮긴다."""
    finals = [str(status) for status in JobStatus if status.is_final]
    with Session(engine) as session:
        overdue = list(
            session.scalars(select(Job.id).where(Job.deadline < today, Job.status.not_in(finals)))
        )
    for job_id in overdue:
        try:
            with Session(engine) as session, session.begin():
                job = session.get_one(Job, job_id)
                current = JobStatus(job.status)
                next_state = _state_of(job).move_to(JobStatus.OVER, Actor.PIPELINE)
                job.status = next_state.status
                _clear_failure(job)
                session.add(
                    AuditLogEntry(
                        job_id=job_id,
                        actor=Actor.PIPELINE,
                        action=DEADLINE_ACTION,
                        from_status=current,
                        to_status=JobStatus.OVER,
                        detail={"deadline": job.deadline.isoformat() if job.deadline else None},
                    )
                )
        except StaleDataError:
            report.conflicts.append(job_id)
            continue
        report.over.append(job_id)
