"""파이프라인(설계 구성 요소 "파이프라인", A-R4.2 · D14 · D15 · D16 · S4 · S8 · S9, ADR-053).

등록된 공고를 처리 단계마다 한 칸씩 옮긴다.

    NEW ─첨부 추출→ PARSED ─요구 추출 · 요약→ EXTRACTED ─적합도 두 방식→ SCORED ─정책→
        POLICY_REJECTED | NEEDS_APPROVAL | AUTO_DRAFT
    AUTO_DRAFT · DRAFT_REQUESTED ─포트폴리오 AI 선택 · 제안서 · 커스텀 답변→ DRAFTED

- 단계마다 일(LLM 호출 · 첨부 추출)은 트랜잭션 밖에서 하고, 결과 · 전이 · 감사 로그 한 건을 짧은
  트랜잭션으로 저장한다(D15 · S4). 그사이 웹이 공고를 바꿨으면(version 충돌) 이번 실행에서 그 공고를
  건너뛴다.
- 단계가 실패하면 그 공고만 FAILED(단계 · 횟수 · 이유)가 되고 다음 공고로 간다. 자동으로 다시 돌지
  않는다(사람의 다시 시도만, ADR-021).
- 판정에 쓰지 않는 일(요약, v1식 점수)이 실패하면 공고를 멈추지 않고 감사 로그에 이유만 남긴다.
- 실행 한 번의 LLM 호출 수에 상한을 둔다(S8). 다음 단계를 돌 만큼 남지 않으면 그 자리에서 멈춘다.
- 마감일이 지난 공고는 끝나지 않았으면 OVER로 옮긴다.
"""

import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import Engine, case, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from oax.application.job_records import job_state, store_state
from oax.application.pipeline_steps import (
    STEPS,
    LlmBudget,
    PipelineContext,
    Step,
    StepFailure,
)
from oax.domain.job import Actor, JobState, JobStatus
from oax.infrastructure.db.models import AuditLogEntry, Job
from oax.infrastructure.llm.adapter import LlmTimeoutError, LlmUnavailableError

DEFAULT_MAX_LLM_CALLS = 20
"""실행 한 번의 LLM 호출 상한(S8). 공고 하나를 초안까지 보내는 데 4~6번이 든다."""
DEFAULT_MAX_JOBS = 50
DEFAULT_WORKERS = 1
"""함께 돌리는 공고 수(ADR-096). 1이면 예전처럼 한 줄로 돈다. 상시 실행은 `OAX_PIPELINE_WORKERS`."""
RETRY_LATER_ACTION = "RETRY_LATER"
MAX_RETRY_LATER = 3
"""시간 초과로 연달아 미룬 횟수가 이만큼이면 실패로 둔다(한 공고가 처리를 계속 잡아먹지 않게)."""
DRAFT_STATUSES = frozenset({JobStatus.AUTO_DRAFT, JobStatus.DRAFT_REQUESTED})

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
    retried_later: list[tuple[int, str, str]] = field(default_factory=list)
    """(공고, 단계, 이유). 시간 초과로 이번에 건너뛰고 다음에 다시 할 공고."""
    llm_calls: int = 0
    stopped_by_llm_limit: bool = False
    paused: str | None = None
    """AI를 지금 쓸 수 없어 멈춘 이유(사용 한도 · 로그인 등). 공고는 그 자리에 있다(ADR-096)."""

    @property
    def more_work(self) -> bool:
        """호출 상한에 닿아 멈췄다: 남은 공고가 있어 곧바로 이어서 해도 된다."""
        return self.stopped_by_llm_limit and self.paused is None


# 실행


OnMove = Callable[[int, str, str], None]
"""전이 하나가 저장되면 곧바로 불린다: (공고, 전, 후). 디스코드 알림을 공고마다 바로 보낸다
(ADR-096)."""


def run_pipeline(
    engine: Engine,
    context: PipelineContext,
    *,
    max_llm_calls: int = DEFAULT_MAX_LLM_CALLS,
    max_jobs: int = DEFAULT_MAX_JOBS,
    workers: int = DEFAULT_WORKERS,
    on_move: OnMove | None = None,
) -> RunReport:
    """공고를 갈 수 있는 데까지 옮긴다(ADR-053 · ADR-096).

    순서: 사람이 요청한 초안 → 자동 초안 → 마감이 가까운 공고 → 마감이 없는 공고(번호순). 밀린
    사이 마감되지 않게 한다. workers가 2 이상이면 분석(첨부 · 요구 · 요약 · 적합도 · 정책)을 여러
    공고에 함께 돌린다. 초안 단계(검색 색인을 연다)는 한 줄로 돈다."""
    report = RunReport()
    _close_overdue(engine, context.today, report)
    run = _Run(engine, context, LlmBudget(context.adapter, max_llm_calls), report, on_move)
    jobs = _workable_jobs(engine, max_jobs)
    if workers <= 1:
        run.advance_each([job_id for job_id, _ in jobs])
    else:
        drafts = [job_id for job_id, status in jobs if status in DRAFT_STATUSES]
        run.advance_each(drafts)
        run.advance_together(
            [job_id for job_id, status in jobs if status not in DRAFT_STATUSES], workers
        )
        reached = [
            job_id
            for job_id, status in _workable_jobs(engine, max_jobs)
            if status in DRAFT_STATUSES and job_id not in drafts
        ]
        run.advance_each(reached)
    report.llm_calls = run.budget.used
    return report


def _workable_jobs(engine: Engine, max_jobs: int) -> list[tuple[int, JobStatus]]:
    priority = case(
        (Job.status == str(JobStatus.DRAFT_REQUESTED), 0),
        (Job.status == str(JobStatus.AUTO_DRAFT), 1),
        else_=2,
    )
    with Session(engine) as session:
        statement = (
            select(Job.id, Job.status)
            .where(
                Job.status.in_([str(status) for status in STEPS]),
                Job.hidden_at.is_(None),
                Job.purged_at.is_(None),
            )
            .order_by(priority, Job.deadline.is_(None), Job.deadline, Job.id)
            .limit(max_jobs)
        )
        return [(job_id, JobStatus(status)) for job_id, status in session.execute(statement)]


class _Run:
    """실행 한 번의 상태. 여러 일꾼이 함께 쓰므로 보고 · 멈춤 · 알림은 잠금 안에서 바꾼다."""

    def __init__(
        self,
        engine: Engine,
        context: PipelineContext,
        budget: LlmBudget,
        report: RunReport,
        on_move: OnMove | None,
    ) -> None:
        self.engine = engine
        self.context = context
        self.budget = budget
        self.report = report
        self.on_move = on_move
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._notify_lock = threading.Lock()

    def advance_each(self, job_ids: Iterable[int]) -> None:
        for job_id in job_ids:
            if self._stop.is_set():
                return
            self._advance(job_id)

    def advance_together(self, job_ids: list[int], workers: int) -> None:
        """일꾼 workers명이 공고를 하나씩 집어 분석한다. 초안 단계 앞에서 멈춘다."""
        if not job_ids or self._stop.is_set():
            return
        queue = iter(job_ids)
        queue_lock = threading.Lock()

        def work() -> None:
            while not self._stop.is_set():
                with queue_lock:
                    job_id = next(queue, None)
                if job_id is None:
                    return
                self._advance(job_id, stop_before=DRAFT_STATUSES)

        count = min(workers, len(job_ids))
        with ThreadPoolExecutor(max_workers=count, thread_name_prefix="oax-pipeline") as pool:
            for future in [pool.submit(work) for _ in range(count)]:
                future.result()

    def _advance(self, job_id: int, stop_before: frozenset[JobStatus] = frozenset()) -> None:
        """공고 하나를 갈 수 있는 데까지 옮긴다. 상한 · AI 멈춤이면 실행 전체를 멈춘다."""
        while not self._stop.is_set():
            with Session(self.engine) as session:
                job = session.get_one(Job, job_id)
                status = JobStatus(job.status)
                step = STEPS.get(status)
                if step is None or status in stop_before:
                    return
                version = job.version
                try:
                    needed: int | str = step.llm_calls(job, self.context)
                except Exception as error:
                    # 깨진 공고 하나가 실행 전체를 멈추지 않게 한다(ADR-071).
                    needed = f"예상하지 못한 오류({type(error).__name__})"
            if isinstance(needed, str):
                _record_failure(self.engine, job_id, status, needed, self.report)
                return
            calls = self.budget.reserve(needed)
            if calls is None:
                with self._lock:
                    self.report.stopped_by_llm_limit = True
                self._stop.set()
                return
            try:
                moved = self._run_step(job_id, status, version, step, calls)
            finally:
                calls.close()
            if not moved:
                return

    def _run_step(
        self, job_id: int, status: JobStatus, version: int, step: Step, calls: LlmBudget
    ) -> bool:
        """단계 하나. 다음 상태로 옮겼으면 True, 실패 · 충돌 · 미룸 · 멈춤이면 False다. 일을 시작할
        때 읽은 version이 저장할 때와 다르면(그사이 다른 곳이 고쳤으면) 결과를 버린다(ADR-053)."""
        engine, report = self.engine, self.report
        try:
            save = step.work(engine, job_id, self.context, calls)
        except LlmUnavailableError as error:
            # 공고 탓이 아니다(한도 · 로그인). 공고는 그 자리에 두고 실행을 멈춘다(ADR-096).
            with self._lock:
                if report.paused is None:
                    report.paused = str(error)
            self._stop.set()
            return False
        except LlmTimeoutError as error:
            self._retry_later(job_id, status, str(error))
            return False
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
                if JobStatus(job.status) is not status or job.version != version:
                    raise StaleDataError("다른 곳에서 공고가 바뀌었다")
                target = save(session, job)
                if status is JobStatus.SCORED:
                    # 정책 응용이 전이와 감사 로그를 남겼다. 실패 기록만 지운다.
                    store_state(job, JobState(JobStatus(job.status)))
                else:
                    _move(session, job, status, target)
        except StaleDataError:
            report.conflicts.append(job_id)
            return False
        except Exception as error:
            # 저장 중 예외(잠금 시간 초과 · 버그)도 그 공고만 FAILED로 남기고 다음 공고로 간다.
            # 저장은 롤백됐다. 이유에는 예외 종류만 적는다(S9, ADR-071).
            _record_failure(
                engine,
                job_id,
                status,
                f"저장 중 예상하지 못한 오류({type(error).__name__})",
                report,
            )
            return False
        report.moved.append((job_id, str(status), str(target)))
        self._notify(job_id, str(status), str(target))
        return True

    def _notify(self, job_id: int, source: str, target: str) -> None:
        if self.on_move is None:
            return
        with self._notify_lock:
            try:
                self.on_move(job_id, source, target)
            except Exception:  # noqa: BLE001
                # 알림이 깨져도 처리는 계속한다(E10). 알림 쪽이 실패를 따로 센다.
                pass

    def _retry_later(self, job_id: int, status: JobStatus, reason: str) -> None:
        """시간 초과: 이번 실행에서 건너뛰고 다음에 다시 한다. 연달아 MAX_RETRY_LATER번이면
        실패다."""
        try:
            with Session(self.engine) as session, session.begin():
                job = session.get_one(Job, job_id)
                if JobStatus(job.status) is not status:
                    raise StaleDataError("다른 곳에서 상태가 바뀌었다")
                recent = session.scalars(
                    select(AuditLogEntry.action)
                    .where(AuditLogEntry.job_id == job_id)
                    .order_by(AuditLogEntry.id.desc())
                    .limit(MAX_RETRY_LATER)
                ).all()
                streak = 0
                for action in recent:
                    if action != RETRY_LATER_ACTION:
                        break
                    streak += 1
                give_up = streak + 1 >= MAX_RETRY_LATER
                if not give_up:
                    session.add(
                        AuditLogEntry(
                            job_id=job_id,
                            actor=Actor.PIPELINE,
                            action=RETRY_LATER_ACTION,
                            from_status=status,
                            detail={"reason": reason, "attempt": streak + 1},
                        )
                    )
        except StaleDataError:
            self.report.conflicts.append(job_id)
            return
        if give_up:
            reason = f"{reason}(연달아 {MAX_RETRY_LATER}번)"
            _record_failure(self.engine, job_id, status, reason, self.report)
            return
        self.report.retried_later.append((job_id, str(status), reason))


def _move(session: Session, job: Job, current: JobStatus, target: JobStatus) -> None:
    next_state = job_state(job).move_to(target, Actor.PIPELINE)
    store_state(job, next_state)
    session.add(
        AuditLogEntry(
            job_id=job.id,
            actor=Actor.PIPELINE,
            action=STEP_ACTIONS[current],
            from_status=current,
            to_status=next_state.status,
        )
    )


def _record_failure(
    engine: Engine, job_id: int, status: JobStatus, reason: str, report: RunReport
) -> None:
    try:
        with Session(engine) as session, session.begin():
            job = session.get_one(Job, job_id)
            if JobStatus(job.status) is not status:
                raise StaleDataError("다른 곳에서 상태가 바뀌었다")
            failed = job_state(job).fail(reason, Actor.PIPELINE)
            assert failed.failure is not None
            store_state(job, failed)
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
                if current.is_final:
                    # 고른 뒤 웹에서 결정이 났다(ADR-071). 끝난 공고는 건드리지 않는다.
                    continue
                store_state(job, job_state(job).move_to(JobStatus.OVER, Actor.PIPELINE))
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
