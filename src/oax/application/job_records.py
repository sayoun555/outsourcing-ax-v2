"""공고 행 ↔ 상태 값(ADR-021 · ADR-053): `jobs`의 상태 · 실패 기록 열과 도메인 `JobState`를 잇는다.

상태를 바꾸는 곳(파이프라인 · 마감 확인 · 웹 결재)은 모두 이 두 함수로 읽고 쓴다. 그래야 FAILED의
실패 기록이 빠지거나 남는 일이 없다.
"""

from oax.domain.job import JobFailure, JobState, JobStatus
from oax.infrastructure.db.models import Job


def job_state(job: Job) -> JobState:
    failure = None
    if job.failure_stage is not None:
        failure = JobFailure(
            JobStatus(job.failure_stage), job.failure_attempts or 1, job.failure_reason or "?"
        )
    return JobState(JobStatus(job.status), failure)


def store_state(job: Job, state: JobState) -> None:
    """상태와 실패 기록을 함께 쓴다. 실패 기록이 없는 상태면 세 열을 비운다."""
    job.status = state.status
    job.failure_stage = state.failure.stage if state.failure else None
    job.failure_attempts = state.failure.attempts if state.failure else None
    job.failure_reason = state.failure.reason if state.failure else None
