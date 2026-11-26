"""공고 도메인: 외부 id 규칙과 상태 기계(설계 D14, ADR-016·ADR-021).

공고의 상태는 JobStatus 값 하나다. 누가 어느 상태에서 어디로 옮길 수 있는지는 이 파일의 표(_MOVES)와
마감·실패·다시 시도 규칙에서만 정하고, 그 밖의 전이는 TransitionNotAllowedError로 거부한다.
그래서 결재 버튼을 두 번 눌러도 두 번째는 이미 지난 전이라 반영되지 않는다(S2).
"""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from oax.domain.text import collapse_whitespace

# 외부 id


MANUAL_ID_PREFIX = "manual:"
"""사이트 공고 번호가 없는 공고의 외부 id 앞에 붙는다. 공고 번호는 숫자뿐이라 둘이 겹치지 않는다."""

_LISTING_NUMBER_PATTERN = re.compile(r"[0-9]+")


class Site(StrEnum):
    """공고를 올린 사이트(설계 완성 정의: 위시켓·프리모아)."""

    WISHKET = "wishket"
    FREEMOA = "freemoa"


@dataclass(frozen=True)
class JobKey:
    """공고를 가려내는 키. 저장소는 같은 키의 공고를 한 번만 남긴다(jobs의 site+external_id
    유일 키)."""

    site: Site
    external_id: str

    @classmethod
    def for_registration(cls, site: Site, *, listing_number: str | None, body: str) -> Self:
        """등록하는 공고의 키. 사이트 공고 번호가 있으면 그 번호가 외부 id이고, 없으면 `manual:` +
        정규화한 본문의 SHA-256이다. 같은 공고를 다시 붙여 넣으면 줄 바꿈·들여쓰기가 달라도
        같은 키다."""
        if listing_number is not None:
            return cls(site, _checked_listing_number(listing_number))
        return cls(site, MANUAL_ID_PREFIX + _body_fingerprint(body))


def _checked_listing_number(listing_number: str) -> str:
    stripped = listing_number.strip()
    if not _LISTING_NUMBER_PATTERN.fullmatch(stripped):
        raise ValueError(f"사이트 공고 번호는 숫자여야 한다: {listing_number!r}")
    return stripped


def _body_fingerprint(body: str) -> str:
    normalized_body = collapse_whitespace(body)
    if not normalized_body:
        # 빈 본문을 해시하면 번호 없는 빈 공고가 모두 한 공고로 합쳐진다.
        raise ValueError("사이트 공고 번호도 본문도 없어 공고를 가려낼 수 없다")
    return hashlib.sha256(normalized_body.encode("utf-8")).hexdigest()


# 상태 기계


class JobStatus(StrEnum):
    """공고의 상태(D14)."""

    NEW = "NEW"
    PARSED = "PARSED"
    EXTRACTED = "EXTRACTED"
    SCORED = "SCORED"
    POLICY_REJECTED = "POLICY_REJECTED"
    NEEDS_APPROVAL = "NEEDS_APPROVAL"
    AUTO_DRAFT = "AUTO_DRAFT"
    DRAFT_REQUESTED = "DRAFT_REQUESTED"
    DRAFTED = "DRAFTED"
    APPLY = "APPLY"
    REJECT = "REJECT"
    PENDING = "PENDING"
    FAILED = "FAILED"
    OVER = "OVER"

    @property
    def is_final(self) -> bool:
        """끝난 상태인가. 끝난 공고는 더 옮길 곳이 없고 마감이 지나도 그대로다."""
        return self in _FINAL_STATUSES


_FINAL_STATUSES = frozenset({JobStatus.APPLY, JobStatus.REJECT, JobStatus.OVER})


class Actor(StrEnum):
    """전이를 일으키는 쪽. D14에서 (사람)이 붙은 전이와 다시 시도는 사람만, 나머지는 파이프라인만
    한다."""

    HUMAN = "human"
    PIPELINE = "pipeline"


_MOVES: Mapping[Actor, Mapping[JobStatus, frozenset[JobStatus]]] = {
    Actor.PIPELINE: {
        # 처리: 단계 하나를 끝내면 다음 상태로 간다. 정책 분류는 세 갈래 중 하나다.
        JobStatus.NEW: frozenset({JobStatus.PARSED}),
        JobStatus.PARSED: frozenset({JobStatus.EXTRACTED}),
        JobStatus.EXTRACTED: frozenset({JobStatus.SCORED}),
        JobStatus.SCORED: frozenset(
            {JobStatus.POLICY_REJECTED, JobStatus.NEEDS_APPROVAL, JobStatus.AUTO_DRAFT}
        ),
        # 초안 작성: 사람이 요청했거나 정책이 자동 초안으로 분류한 공고.
        JobStatus.DRAFT_REQUESTED: frozenset({JobStatus.DRAFTED}),
        JobStatus.AUTO_DRAFT: frozenset({JobStatus.DRAFTED}),
    },
    Actor.HUMAN: {
        # 초안 요청(정책 거절을 뒤집는 길 포함)과 결정. 지금 상태로 다시 가는 전이는 없다.
        JobStatus.NEEDS_APPROVAL: frozenset(
            {JobStatus.DRAFT_REQUESTED, JobStatus.APPLY, JobStatus.REJECT, JobStatus.PENDING}
        ),
        JobStatus.POLICY_REJECTED: frozenset({JobStatus.DRAFT_REQUESTED}),
        JobStatus.PENDING: frozenset(
            {JobStatus.DRAFT_REQUESTED, JobStatus.APPLY, JobStatus.REJECT}
        ),
        # 초안 다시 만들기(ADR-106): 지금 초안은 기록에 남고 새 초안이 최신이 된다.
        JobStatus.DRAFTED: frozenset(
            {JobStatus.DRAFT_REQUESTED, JobStatus.APPLY, JobStatus.REJECT, JobStatus.PENDING}
        ),
    },
}

_PIPELINE_STEP_STATUSES = frozenset(_MOVES[Actor.PIPELINE])
"""파이프라인이 처리 단계를 돌리는 상태. 그 단계가 실패할 수 있는 곳은 여기뿐이다."""


def _can_move(source: JobStatus, target: JobStatus, actor: Actor) -> bool:
    if target is JobStatus.OVER:
        # 마감: 끝나지 않은 공고는 어느 상태에서든 마감이 지나면 OVER가 된다.
        return actor is Actor.PIPELINE and not source.is_final
    return target in _MOVES[actor].get(source, frozenset())


class TransitionNotAllowedError(Exception):
    """D14가 허용하지 않는 전이. 상태는 바뀌지 않는다."""


@dataclass(frozen=True)
class JobFailure:
    """처리 단계의 실패. D14의 FAILED(단계·횟수·이유)다."""

    stage: JobStatus
    """실패한 단계를 시작한 상태. 다시 시도하면 이 상태로 돌아가 그 단계를 다시 돈다."""
    attempts: int
    """이 단계에서 실패한 횟수. 다시 시도해 또 실패하면 1 늘고, 단계를 통과하면 기록이 지워진다."""
    reason: str

    def __post_init__(self) -> None:
        if self.stage not in _PIPELINE_STEP_STATUSES:
            raise ValueError(f"{self.stage}에서 도는 처리 단계가 없다")
        if self.attempts < 1:
            raise ValueError(f"실패 횟수는 1 이상이어야 한다: {self.attempts}")
        if not self.reason.strip():
            raise ValueError("실패 이유가 비어 있다")


@dataclass(frozen=True)
class JobState:
    """공고의 상태와, 처리 단계가 실패했다면 그 기록. 전이는 새 값을 돌려주고 이 값은 그대로 둔다.

    실패 기록은 FAILED일 때와, 다시 시도해 실패한 단계로 돌아가 다시 돌기를 기다릴 때만 있다.
    """

    status: JobStatus
    failure: JobFailure | None = None

    def __post_init__(self) -> None:
        if self.status is JobStatus.FAILED and self.failure is None:
            raise ValueError("FAILED 상태에는 실패 기록이 있어야 한다")
        if self.failure is not None and self.status not in (JobStatus.FAILED, self.failure.stage):
            raise ValueError(
                f"실패 기록은 FAILED이거나 다시 시도한 단계({self.failure.stage})에만 남는다: "
                f"{self.status}"
            )

    def move_to(self, target: JobStatus, actor: Actor) -> "JobState":
        """처리 단계 통과·정책 분류·초안 요청·결정·마감으로 다음 상태로 옮긴다. 실패 기록은 지운다.

        실패는 fail로, 실패에서 돌아오는 것은 retry로만 한다.
        """
        if not _can_move(self.status, target, actor):
            raise TransitionNotAllowedError(
                f"D14가 {actor}에게 허용하지 않는 전이다: {self.status} → {target}"
            )
        return JobState(target)

    def fail(self, reason: str, actor: Actor) -> "JobState":
        """지금 상태에서 돌던 처리 단계가 실패했다. 자동으로 다시 돌지 않고 사람의 retry를
        기다린다."""
        if actor is not Actor.PIPELINE or self.status not in _PIPELINE_STEP_STATUSES:
            raise TransitionNotAllowedError(
                f"실패는 파이프라인이 처리 단계에서만 기록한다: 지금 {self.status}, 요청 {actor}"
            )
        return JobState(
            JobStatus.FAILED, JobFailure(self.status, self._failed_attempts + 1, reason)
        )

    def retry(self, actor: Actor) -> "JobState":
        """사람이 실패한 공고를 다시 시도한다. 실패한 단계를 시작한 상태로 돌아가고, 그 단계에서 또
        실패하면 횟수를 이어 세도록 실패 기록을 남긴다."""
        failure = self.failure
        is_waiting_for_retry = self.status is JobStatus.FAILED and failure is not None
        if actor is not Actor.HUMAN or not is_waiting_for_retry:
            raise TransitionNotAllowedError(
                f"다시 시도는 사람이 FAILED 공고에만 한다: 지금 {self.status}, 요청 {actor}"
            )
        return JobState(failure.stage, failure)

    @property
    def _failed_attempts(self) -> int:
        if self.failure is None:
            return 0
        return self.failure.attempts
