"""공고 도메인 시험: D14 상태 기계의 허용·금지 전이 전부, 실패와 다시 시도, 보류에서 나가는 길,
외부 id 규칙과 같은 공고의 재등록(S2)."""

import hashlib
from collections.abc import Iterator
from itertools import product
from pathlib import Path

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from oax.domain.job import (
    MANUAL_ID_PREFIX,
    Actor,
    JobFailure,
    JobKey,
    JobState,
    JobStatus,
    Site,
    TransitionNotAllowedError,
)
from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import Job

HUMAN = Actor.HUMAN
PIPELINE = Actor.PIPELINE

# 아래 상태 묶음과 전이 목록은 코드의 표를 읽지 않고 D14에서 그대로 옮겨 적었다. 둘을 대조한다.
FINAL_STATUSES = {JobStatus.APPLY, JobStatus.REJECT, JobStatus.OVER}
UNFINISHED_STATUSES = [status for status in JobStatus if status not in FINAL_STATUSES]
PIPELINE_STEP_STATUSES = [
    JobStatus.NEW,
    JobStatus.PARSED,
    JobStatus.EXTRACTED,
    JobStatus.SCORED,
    JobStatus.AUTO_DRAFT,
    JobStatus.DRAFT_REQUESTED,
]

D14_MOVES = {
    # 처리
    (JobStatus.NEW, JobStatus.PARSED, PIPELINE),
    (JobStatus.PARSED, JobStatus.EXTRACTED, PIPELINE),
    (JobStatus.EXTRACTED, JobStatus.SCORED, PIPELINE),
    (JobStatus.SCORED, JobStatus.POLICY_REJECTED, PIPELINE),
    (JobStatus.SCORED, JobStatus.NEEDS_APPROVAL, PIPELINE),
    (JobStatus.SCORED, JobStatus.AUTO_DRAFT, PIPELINE),
    # 초안
    (JobStatus.NEEDS_APPROVAL, JobStatus.DRAFT_REQUESTED, HUMAN),
    (JobStatus.POLICY_REJECTED, JobStatus.DRAFT_REQUESTED, HUMAN),
    (JobStatus.PENDING, JobStatus.DRAFT_REQUESTED, HUMAN),
    (JobStatus.DRAFT_REQUESTED, JobStatus.DRAFTED, PIPELINE),
    (JobStatus.AUTO_DRAFT, JobStatus.DRAFTED, PIPELINE),
    # 결정
    (JobStatus.NEEDS_APPROVAL, JobStatus.APPLY, HUMAN),
    (JobStatus.NEEDS_APPROVAL, JobStatus.REJECT, HUMAN),
    (JobStatus.NEEDS_APPROVAL, JobStatus.PENDING, HUMAN),
    (JobStatus.DRAFTED, JobStatus.DRAFT_REQUESTED, HUMAN),
    (JobStatus.DRAFTED, JobStatus.APPLY, HUMAN),
    (JobStatus.DRAFTED, JobStatus.REJECT, HUMAN),
    (JobStatus.DRAFTED, JobStatus.PENDING, HUMAN),
    (JobStatus.PENDING, JobStatus.APPLY, HUMAN),
    (JobStatus.PENDING, JobStatus.REJECT, HUMAN),
    # 마감
    *((status, JobStatus.OVER, PIPELINE) for status in UNFINISHED_STATUSES),
}
FORBIDDEN_MOVES = sorted(set(product(JobStatus, JobStatus, Actor)) - D14_MOVES)

EXTRACTION_FAILURE = JobFailure(JobStatus.PARSED, 1, "요구 추출: LLM 응답 형식 오류")

JOB_BODY = "모바일 앱 개발 의뢰\n\n  예산: 500만 원\n기간: 2개월"
REPASTED_JOB_BODY = "모바일\xa0앱 개발 의뢰\r\n예산: 500만 원\t\n기간:  2개월  "
NORMALIZED_JOB_BODY = "모바일 앱 개발 의뢰 예산: 500만 원 기간: 2개월"


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """이관을 끝까지 적용한 빈 DB 파일."""
    migrated_engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated_engine)
    yield migrated_engine
    migrated_engine.dispose()


def state_in(status: JobStatus) -> JobState:
    """그 상태에 있는 공고. FAILED는 요구 추출(PARSED에서 도는 단계)에서 한 번 실패한 공고다."""
    if status is JobStatus.FAILED:
        return JobState(JobStatus.FAILED, EXTRACTION_FAILURE)
    return JobState(status)


def manual_key(body: str, site: Site = Site.WISHKET) -> JobKey:
    return JobKey.for_registration(site, listing_number=None, body=body)


def new_job_row(key: JobKey, body: str) -> Job:
    return Job(site=key.site, external_id=key.external_id, body=body, status=JobStatus.NEW)


# D14 전이 전부


@pytest.mark.parametrize(("source", "target", "actor"), sorted(D14_MOVES))
def test_d14_move_is_allowed(source: JobStatus, target: JobStatus, actor: Actor) -> None:
    assert state_in(source).move_to(target, actor) == JobState(target)


@pytest.mark.parametrize(("source", "target", "actor"), FORBIDDEN_MOVES)
def test_move_outside_d14_is_rejected(source: JobStatus, target: JobStatus, actor: Actor) -> None:
    with pytest.raises(TransitionNotAllowedError):
        state_in(source).move_to(target, actor)


def test_only_apply_reject_and_over_are_final() -> None:
    assert {status for status in JobStatus if status.is_final} == FINAL_STATUSES


# 결재 버튼 연타(S2)


@pytest.mark.parametrize(
    "decision",
    [JobStatus.DRAFT_REQUESTED, JobStatus.APPLY, JobStatus.REJECT, JobStatus.PENDING],
)
def test_pressing_the_same_decision_twice_applies_once(decision: JobStatus) -> None:
    decided = JobState(JobStatus.NEEDS_APPROVAL).move_to(decision, HUMAN)

    with pytest.raises(TransitionNotAllowedError):
        decided.move_to(decision, HUMAN)


# 보류에서 나가는 길


@pytest.mark.parametrize(
    ("target", "actor"),
    [
        (JobStatus.DRAFT_REQUESTED, HUMAN),
        (JobStatus.APPLY, HUMAN),
        (JobStatus.REJECT, HUMAN),
        (JobStatus.OVER, PIPELINE),
    ],
)
def test_pending_job_can_be_left(target: JobStatus, actor: Actor) -> None:
    assert JobState(JobStatus.PENDING).move_to(target, actor).status is target


def test_pending_job_cannot_be_held_again() -> None:
    with pytest.raises(TransitionNotAllowedError):
        JobState(JobStatus.PENDING).move_to(JobStatus.PENDING, HUMAN)


# 실패와 다시 시도


@pytest.mark.parametrize("stage", PIPELINE_STEP_STATUSES)
def test_step_failure_records_stage_attempt_and_reason(stage: JobStatus) -> None:
    failed = JobState(stage).fail("LLM 호출 180초 초과", PIPELINE)

    assert failed == JobState(JobStatus.FAILED, JobFailure(stage, 1, "LLM 호출 180초 초과"))


@pytest.mark.parametrize(
    "status", [status for status in JobStatus if status not in PIPELINE_STEP_STATUSES]
)
def test_failure_outside_a_pipeline_step_is_rejected(status: JobStatus) -> None:
    with pytest.raises(TransitionNotAllowedError):
        state_in(status).fail("LLM 호출 180초 초과", PIPELINE)


def test_human_cannot_record_a_step_failure() -> None:
    with pytest.raises(TransitionNotAllowedError):
        JobState(JobStatus.PARSED).fail("사람이 누른 실패", HUMAN)


@pytest.mark.parametrize("reason", ["", "  \n"])
def test_failure_without_reason_is_rejected(reason: str) -> None:
    with pytest.raises(ValueError, match="실패 이유"):
        JobState(JobStatus.PARSED).fail(reason, PIPELINE)


@pytest.mark.parametrize("stage", PIPELINE_STEP_STATUSES)
def test_retry_returns_to_the_failed_stage(stage: JobStatus) -> None:
    failed = JobState(stage).fail("LLM 호출 180초 초과", PIPELINE)

    assert failed.retry(HUMAN).status is stage


def test_pipeline_cannot_retry_on_its_own() -> None:
    with pytest.raises(TransitionNotAllowedError):
        state_in(JobStatus.FAILED).retry(PIPELINE)


@pytest.mark.parametrize("status", [status for status in JobStatus if status != JobStatus.FAILED])
def test_retry_is_only_for_failed_jobs(status: JobStatus) -> None:
    with pytest.raises(TransitionNotAllowedError):
        JobState(status).retry(HUMAN)


def test_pressing_retry_twice_applies_once() -> None:
    retried = state_in(JobStatus.FAILED).retry(HUMAN)

    with pytest.raises(TransitionNotAllowedError):
        retried.retry(HUMAN)


def test_failing_again_after_retry_counts_attempts() -> None:
    first = JobState(JobStatus.PARSED).fail("형식 오류", PIPELINE)
    second = first.retry(HUMAN).fail("형식 오류", PIPELINE)
    third = second.retry(HUMAN).fail("타임아웃", PIPELINE)

    assert third == JobState(JobStatus.FAILED, JobFailure(JobStatus.PARSED, 3, "타임아웃"))


def test_passing_the_stage_after_retry_clears_failure() -> None:
    retried = state_in(JobStatus.FAILED).retry(HUMAN)

    extracted = retried.move_to(JobStatus.EXTRACTED, PIPELINE)

    assert extracted == JobState(JobStatus.EXTRACTED)
    assert extracted.fail("적합도: 온톨로지 파일 없음", PIPELINE).failure == JobFailure(
        JobStatus.EXTRACTED, 1, "적합도: 온톨로지 파일 없음"
    )


def test_failed_state_needs_a_failure_record() -> None:
    with pytest.raises(ValueError, match="실패 기록"):
        JobState(JobStatus.FAILED)


def test_failure_record_stays_only_on_failed_or_retried_stage() -> None:
    with pytest.raises(ValueError, match="실패 기록"):
        JobState(JobStatus.NEEDS_APPROVAL, EXTRACTION_FAILURE)


def test_failure_stage_must_be_a_pipeline_step() -> None:
    with pytest.raises(ValueError, match="처리 단계"):
        JobFailure(JobStatus.NEEDS_APPROVAL, 1, "LLM 호출 180초 초과")


def test_failure_attempts_start_at_one() -> None:
    with pytest.raises(ValueError, match="실패 횟수"):
        JobFailure(JobStatus.PARSED, 0, "LLM 호출 180초 초과")


# 외부 id


def test_listing_number_is_the_external_id() -> None:
    key = JobKey.for_registration(Site.FREEMOA, listing_number=" 52013 ", body=JOB_BODY)

    assert key == JobKey(Site.FREEMOA, "52013")


def test_same_listing_number_is_the_same_job_even_if_body_changes() -> None:
    first = JobKey.for_registration(Site.WISHKET, listing_number="1001", body=JOB_BODY)
    again = JobKey.for_registration(Site.WISHKET, listing_number="1001", body="수정된 공고 본문")

    assert again == first


@pytest.mark.parametrize("listing_number", ["", "  ", "12a", "manual:abc", "١٢"])
def test_listing_number_must_be_ascii_digits(listing_number: str) -> None:
    with pytest.raises(ValueError, match="숫자"):
        JobKey.for_registration(Site.WISHKET, listing_number=listing_number, body=JOB_BODY)


def test_body_without_listing_number_gets_manual_hash_id() -> None:
    expected_hash = hashlib.sha256(NORMALIZED_JOB_BODY.encode("utf-8")).hexdigest()

    assert manual_key(JOB_BODY) == JobKey(Site.WISHKET, MANUAL_ID_PREFIX + expected_hash)


def test_repasted_body_with_other_whitespace_is_the_same_job() -> None:
    assert manual_key(REPASTED_JOB_BODY) == manual_key(JOB_BODY)


def test_body_with_other_words_is_another_job() -> None:
    assert manual_key(JOB_BODY.replace("500만", "50만")) != manual_key(JOB_BODY)


def test_same_body_on_another_site_is_another_job() -> None:
    assert manual_key(JOB_BODY, Site.FREEMOA) != manual_key(JOB_BODY, Site.WISHKET)


@pytest.mark.parametrize("body", ["", " \n\t "])
def test_job_without_listing_number_or_body_is_rejected(body: str) -> None:
    with pytest.raises(ValueError, match="가려낼 수 없다"):
        manual_key(body)


def test_reregistered_job_is_not_stored_as_new(engine: Engine) -> None:
    first_key = manual_key(JOB_BODY)
    with Session(engine) as session:
        session.add(new_job_row(first_key, JOB_BODY))
        session.commit()

        session.add(new_job_row(manual_key(REPASTED_JOB_BODY), REPASTED_JOB_BODY))
        with pytest.raises(IntegrityError, match="UNIQUE"):
            session.commit()
        session.rollback()

        stored = session.scalars(select(Job)).one()
        assert (stored.site, stored.external_id, stored.body) == (
            first_key.site,
            first_key.external_id,
            JOB_BODY,
        )
        assert session.scalar(select(func.count()).select_from(Job)) == 1
