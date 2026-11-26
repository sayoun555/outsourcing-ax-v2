"""밀린 공고를 끝까지 처리하기(ADR-096): 여러 공고 함께 분석, 단계마다 호출 수 잡아 두기, 공고마다
콜백, AI를 못 쓰면 공고를 그대로 두고 멈추기, 시간 초과는 미뤘다가 다시, 처리 순서, 스케줄러가
곧바로 이어 돌기."""

import threading
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_pipeline import BASELINE, EXTRACTION, SUMMARY, context_for, register, status_of

from oax.application.extract import REQUIREMENT_EXTRACTION_PURPOSE
from oax.application.fit_baseline import LLM_V1_FIT_PURPOSE
from oax.application.pipeline import (
    MAX_RETRY_LATER,
    RETRY_LATER_ACTION,
    PipelineContext,
    run_pipeline,
)
from oax.application.scheduler import Scheduler, Task
from oax.application.summary import SUMMARY_PURPOSE
from oax.application.templates import ProposalTemplate, TemplateStore
from oax.domain.job import JobStatus
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import AuditLogEntry, Job
from oax.infrastructure.llm.adapter import (
    LlmCallError,
    LlmRequest,
    LlmTimeoutError,
    LlmUnavailableError,
    StructuredOutput,
)

OUTPUTS = {
    REQUIREMENT_EXTRACTION_PURPOSE: EXTRACTION,
    SUMMARY_PURPOSE: SUMMARY,
    LLM_V1_FIT_PURPOSE: BASELINE,
}


class ByPurpose:
    """목적마다 같은 답을 내는 가짜 어댑터. 여러 일꾼이 함께 불러도 된다. 걸린 시간 동안 몇 개가
    함께 돌았는지 잰다."""

    def __init__(
        self, delay: float = 0.0, fail: dict[str, list[LlmCallError]] | None = None
    ) -> None:
        self.delay = delay
        self.fail = fail or {}
        self.requests: list[LlmRequest] = []
        self.running = 0
        self.most_at_once = 0
        self._lock = threading.Lock()

    def run(self, request: LlmRequest) -> StructuredOutput:
        with self._lock:
            self.requests.append(request)
            self.running += 1
            self.most_at_once = max(self.most_at_once, self.running)
            queued = self.fail.get(request.purpose)
            failure = queued.pop(0) if queued else None
        try:
            time.sleep(self.delay)
            if failure is not None:
                raise failure
            return OUTPUTS[request.purpose]
        finally:
            with self._lock:
                self.running -= 1


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


@pytest.fixture
def templates(tmp_path: Path) -> TemplateStore:
    store = TemplateStore(tmp_path / "templates")
    store.write(ProposalTemplate("기본", "안녕하세요.\n[경험]\n[계획]"), create=True)
    return store


def ctx(adapter: ByPurpose, templates: TemplateStore) -> PipelineContext:
    return context_for(adapter, templates)  # type: ignore[arg-type]


def statuses(engine: Engine, job_ids: list[int]) -> list[JobStatus]:
    return [status_of(engine, job_id) for job_id in job_ids]


def actions(engine: Engine, job_id: int) -> list[str]:
    with Session(engine) as session:
        return list(
            session.scalars(
                select(AuditLogEntry.action)
                .where(AuditLogEntry.job_id == job_id)
                .order_by(AuditLogEntry.id)
            )
        )


# 함께 분석하기


def test_workers_analyse_jobs_together_and_finish_every_job(
    engine: Engine, templates: TemplateStore
) -> None:
    jobs = [register(engine, 700 + n) for n in range(6)]
    adapter = ByPurpose(delay=0.05)

    report = run_pipeline(engine, ctx(adapter, templates), max_llm_calls=100, workers=3)

    assert statuses(engine, jobs) == [JobStatus.NEEDS_APPROVAL] * 6
    assert adapter.most_at_once >= 2  # 정말로 함께 돌았다
    assert report.llm_calls == len(adapter.requests) == 18
    assert not report.failed and not report.more_work


def test_call_limit_is_never_passed_even_when_workers_race(
    engine: Engine, templates: TemplateStore
) -> None:
    jobs = [register(engine, 710 + n) for n in range(4)]
    adapter = ByPurpose(delay=0.02)

    report = run_pipeline(engine, ctx(adapter, templates), max_llm_calls=7, workers=3)

    assert len(adapter.requests) <= 7
    assert not report.failed  # 상한 때문에 실패로 굳는 공고가 없다
    assert report.stopped_by_llm_limit and report.more_work
    assert JobStatus.FAILED not in statuses(engine, jobs)


def test_every_job_is_done_after_enough_chunks(engine: Engine, templates: TemplateStore) -> None:
    """한 번에 상한만큼만 해도, 이어서 돌면 결국 전부 끝난다."""
    jobs = [register(engine, 720 + n) for n in range(5)]
    adapter = ByPurpose()
    rounds = 0
    while True:
        rounds += 1
        report = run_pipeline(engine, ctx(adapter, templates), max_llm_calls=4, workers=2)
        if not report.more_work:
            break
        assert rounds < 20

    assert statuses(engine, jobs) == [JobStatus.NEEDS_APPROVAL] * 5
    assert rounds > 1


# 공고마다 콜백


def test_on_move_is_called_for_each_transition_as_it_happens(
    engine: Engine, templates: TemplateStore
) -> None:
    jobs = [register(engine, 730 + n) for n in range(3)]
    seen: list[tuple[int, str, str]] = []

    report = run_pipeline(
        engine,
        ctx(ByPurpose(), templates),
        workers=3,
        max_llm_calls=100,
        on_move=lambda job, source, target: seen.append((job, source, target)),
    )

    assert sorted(seen) == sorted(report.moved)
    analysed = sorted(job for job, source, _ in seen if source == "SCORED")
    assert analysed == jobs


def test_a_broken_callback_does_not_stop_processing(
    engine: Engine, templates: TemplateStore
) -> None:
    job = register(engine, 740)

    def broken(job_id: int, source: str, target: str) -> None:
        raise RuntimeError("webhook down")

    run_pipeline(engine, ctx(ByPurpose(), templates), on_move=broken)

    assert status_of(engine, job) is JobStatus.NEEDS_APPROVAL


# AI를 지금 쓸 수 없을 때 · 시간 초과


@pytest.mark.parametrize("purpose", [REQUIREMENT_EXTRACTION_PURPOSE, SUMMARY_PURPOSE])
def test_unavailable_ai_pauses_without_failing_and_resumes_later(
    engine: Engine, templates: TemplateStore, purpose: str
) -> None:
    jobs = [register(engine, 750 + n) for n in range(3)]
    quota = LlmUnavailableError("agy가 실패했다(ERROR): quota exhausted")
    adapter = ByPurpose(fail={purpose: [quota]})

    first = run_pipeline(engine, ctx(adapter, templates), max_llm_calls=100)

    assert first.paused is not None and "quota" in first.paused
    assert not first.failed and not first.more_work
    assert status_of(engine, jobs[0]) is JobStatus.PARSED  # 요약 없이 넘어가지 않는다
    assert statuses(engine, jobs[1:]) == [JobStatus.NEW] * 2  # 멈춘 뒤에는 손대지 않았다

    second = run_pipeline(engine, ctx(adapter, templates), max_llm_calls=100)

    assert second.paused is None
    assert statuses(engine, jobs) == [JobStatus.NEEDS_APPROVAL] * 3


def test_timeout_is_retried_later_then_fails_after_repeated_timeouts(
    engine: Engine, templates: TemplateStore
) -> None:
    job = register(engine, 760)
    other = register(engine, 761)
    timeouts = [LlmTimeoutError("agy 호출이 180초 안에 끝나지 않았다") for _ in range(10)]
    adapter = ByPurpose()

    for attempt in range(1, MAX_RETRY_LATER + 1):
        adapter.fail = {REQUIREMENT_EXTRACTION_PURPOSE: [timeouts.pop()]}
        report = run_pipeline(engine, ctx(adapter, templates), max_llm_calls=100)
        if attempt < MAX_RETRY_LATER:
            assert status_of(engine, job) is JobStatus.PARSED
            assert [entry[0] for entry in report.retried_later] == [job]

    assert status_of(engine, job) is JobStatus.FAILED
    assert actions(engine, job).count(RETRY_LATER_ACTION) == MAX_RETRY_LATER - 1
    assert status_of(engine, other) is JobStatus.NEEDS_APPROVAL  # 다른 공고는 막지 않았다


# 순서


def set_deadline(engine: Engine, job_id: int, deadline: date | None) -> None:
    with Session(engine) as session, session.begin():
        session.get_one(Job, job_id).deadline = deadline


def test_jobs_closest_to_their_deadline_go_first(engine: Engine, templates: TemplateStore) -> None:
    no_deadline = register(engine, 770)
    far = register(engine, 771)
    near = register(engine, 772)
    today = date(2026, 11, 24)
    set_deadline(engine, no_deadline, None)
    set_deadline(engine, far, today + timedelta(days=20))
    set_deadline(engine, near, today + timedelta(days=2))
    order: list[int] = []

    run_pipeline(
        engine,
        ctx(ByPurpose(), templates),
        on_move=lambda job, source, target: order.append(job) if source == "SCORED" else None,
    )

    assert order == [near, far, no_deadline]


# 스케줄러가 곧바로 이어 돌기


def test_scheduler_runs_a_task_again_on_the_next_tick_while_work_remains(tmp_path: Path) -> None:
    runs: list[int] = []
    more = [True, True, False]

    def action() -> str:
        runs.append(1)
        return "ok"

    now = [datetime(2026, 11, 24, 1, 0, tzinfo=UTC)]
    task = Task("처리", timedelta(minutes=30), action, again_soon=lambda: more[len(runs) - 1])
    scheduler = Scheduler([task], tmp_path / "run.lock", clock=lambda: now[0])

    for _ in range(4):
        scheduler.run_due()
        now[0] += timedelta(minutes=1)

    assert len(runs) == 3  # 밀린 동안 틱마다, 다 끝나면 30분을 기다린다
