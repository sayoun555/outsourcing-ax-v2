"""공고 요구(A-R4.1, ADR-030): 요구의 종류와, LLM이 낸 요구를 근거 검사(D12)로 가르는 규칙.

LLM이 낸 요구는 SUSPECTED다. 근거 인용이 원문에 그대로 있고 값의 숫자가 그 인용에 있다고 코드가
확인한 요구만 CONFIRMED로 남기고, 나머지는 버린다(COMMON §1: 근거가 없는 결과는 내보내지 않는다).
값의 글 자체(표현)는 LLM이 고쳐 쓴 것이라, 판정(예산 하한 · 요약 숫자)은 근거 인용을 읽는다.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from oax.domain.evidence import EvidenceSource
from oax.domain.numbers import ungrounded_number_count


class RequirementKind(StrEnum):
    """요구의 종류(A-R4.1). 값은 `requirements.kind`와 LLM 출력 스키마에 그대로 쓴다."""

    FEATURE = "feature"
    """기능"""
    SCOPE = "scope"
    """범위"""
    DURATION = "duration"
    """기간"""
    BUDGET = "budget"
    """예산"""
    TECHNOLOGY = "technology"
    """기술"""
    DOMAIN = "domain"
    """도메인(업종 · 업무 분야)"""
    DELIVERABLE = "deliverable"
    """산출물"""


@dataclass(frozen=True)
class RequirementClaim:
    """LLM이 공고에서 뽑았다고 낸 요구 하나와 그 근거 인용. 근거 검사 전이다."""

    kind: RequirementKind
    value: str
    evidence_quote: str


@dataclass(frozen=True)
class ConfirmedRequirement[Location]:
    """근거 인용이 원문에 그대로 있다고 코드가 확인한 요구와, 인용이 시작하는 위치."""

    claim: RequirementClaim
    evidence_location: Location


@dataclass(frozen=True)
class RequirementExtraction[Location]:
    """근거 검사 결과. 남긴 요구와 버린 요구는 LLM이 낸 차례를 따른다."""

    confirmed: tuple[ConfirmedRequirement[Location], ...]
    discarded: tuple[RequirementClaim, ...]
    """근거 인용이 비었거나 원문에 그대로 없거나, 값의 숫자가 근거 인용에 없어 버린 요구."""


def check_evidence[Location](
    claims: Iterable[RequirementClaim], source: EvidenceSource[Location]
) -> RequirementExtraction[Location]:
    """요구마다 근거 인용을 원문에서 찾아, 찾은 요구는 위치와 함께 남기고 못 찾은 요구는 버린다.
    값에 든 숫자(금액 · 기간 · 개수)가 근거 인용에 없어도 버린다. 인용 "예산 협의"에 값
    "5,000만원"을 붙이는 식으로 값만 지어내는 길을 막는다(ADR-071)."""
    confirmed: list[ConfirmedRequirement[Location]] = []
    discarded: list[RequirementClaim] = []
    for claim in claims:
        location = source.locate(claim.evidence_quote)
        if location is None or ungrounded_number_count(claim.value, (claim.evidence_quote,)):
            discarded.append(claim)
            continue
        confirmed.append(ConfirmedRequirement(claim, location))
    return RequirementExtraction(tuple(confirmed), tuple(discarded))
