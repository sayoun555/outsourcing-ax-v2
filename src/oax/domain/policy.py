"""정책 분류(설계 D9 · D9b, A-R8.1, ADR-010 · ADR-040): 적합도를 매긴 공고를 "자동 초안 / 사람
결재 / 거절"로 나눈다. 기준값은 `config/policy.yaml`이다.

규칙(위에서부터 본다)
1. 예산 하한: 예산 글에서 읽은 가장 큰 총액이 하한 미만이면 거절한다.
2. 기술 완전 불일치: 맞춰 본 요구(기술 · 도메인 · 산출물)가 있는데 온톨로지 경로가 0개면 거절한다.
   다만 공고 제목 · 요구에 저희 분야(웹 · 앱 · UI/UX · 카페24)가 있으면 거절하지 않고 사람 결재다
   (ADR-133). 온톨로지가 기능 말(지도 · 커뮤니티 · 사진 업로드)을 몰라 경로가 0개가 되기 때문이다.
3. 마감 임박: 마감까지 남은 날이 기준(기본 2일) 이하면 "급함"이다. 거절하지 않고, 자동 초안으로도
   보내지 않는다(사람 결재). 거절된 공고에도 급함 표시는 남는다.
4. 예산 미추출: 총액을 읽지 못했으면 사람 결재다. 맞춰 볼 요구가 없어도(적합도 점수가 없음) 사람
   결재다.
5. 자동 초안: `auto_draft`가 꺼져 있으면 나머지는 모두 사람 결재다. 켜져 있으면 온톨로지 적합도가
   `fit_threshold` 이상인 공고만 자동 초안이고, 나머지는 사람 결재다.

판정은 코드가 한다(CONFIRMED). 거절도 사람이 뒤집을 수 있다(정책 거절 → 초안 요청, D14).
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any

import yaml

from oax.domain.budget import budget_ceiling_won
from oax.domain.fit import OntologyFit
from oax.domain.job import JobStatus
from oax.domain.strict_yaml import load_strict_yaml

MIN_FIT_THRESHOLD = 0
MAX_FIT_THRESHOLD = 100

_POLICY_KEYS = ("budget_floor_won", "urgent_within_days", "auto_draft", "fit_threshold")

OUR_FIELD_TERMS = ("웹", "앱", "어플", "UI", "UX", "카페24", "Cafe24")
"""저희가 하는 분야(ADR-133). 사용자: "웹 앱 UIUX 카페24 이런건 정책 거절 안하게 하면 되잖아
애초에 우리 포폴에도 저것들이 있고". 영문 말은 낱말로만 본다("Guide"의 ui는 아니다)."""
_OUR_FIELD = re.compile(
    "|".join(
        rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])" if term.isascii() else re.escape(term)
        for term in OUR_FIELD_TERMS
    ),
    re.IGNORECASE,
)


def is_our_field(text: str) -> bool:
    """공고 제목 · 요구에 저희 분야 말이 있다."""
    return _OUR_FIELD.search(text) is not None


class InvalidPolicyError(ValueError):
    """정책 파일이 형식에 맞지 않는다. 메시지는 사용자에게 그대로 보이는 거부 이유다."""


@dataclass(frozen=True)
class PolicyConfig:
    """정책 기준값. 만들 때 값 규칙을 확인한다."""

    budget_floor_won: int
    """예산 하한(원). 읽은 총액이 이보다 적으면 거절한다."""
    urgent_within_days: int
    """마감까지 남은 날이 이 값 이하면 급함이다."""
    auto_draft: bool
    """자동 초안을 쓰는가."""
    fit_threshold: int | None
    """자동 초안을 쓸 때의 온톨로지 적합도 하한(0~100). auto_draft를 켤 때 정한다(D9b)."""

    def __post_init__(self) -> None:
        if self.budget_floor_won < 0:
            raise InvalidPolicyError("budget_floor_won은 0 이상이다")
        if self.urgent_within_days < 0:
            raise InvalidPolicyError("urgent_within_days는 0 이상이다")
        if self.fit_threshold is not None and not (
            MIN_FIT_THRESHOLD <= self.fit_threshold <= MAX_FIT_THRESHOLD
        ):
            raise InvalidPolicyError(f"fit_threshold는 {MIN_FIT_THRESHOLD}~{MAX_FIT_THRESHOLD}이다")
        if self.auto_draft and self.fit_threshold is None:
            raise InvalidPolicyError(
                "auto_draft를 켜면 fit_threshold(온톨로지 적합도 0~100)를 정해야 한다"
            )


class PolicyReason(StrEnum):
    """정책이 본 규칙. 값은 감사 로그의 detail에 그대로 쓴다."""

    BUDGET_BELOW_FLOOR = "budget_below_floor"
    """거절: 예산이 하한 미만."""
    NO_ONTOLOGY_PATH = "no_ontology_path"
    """거절: 기술 완전 불일치(맞춰 본 요구가 있는데 근거 경로 0개)."""
    OUR_FIELD_NO_PATH = "our_field_no_path"
    """사람 결재: 근거 경로는 0개지만 저희 분야(웹 · 앱 · UI/UX · 카페24) 공고다(ADR-133)."""
    DEADLINE_NEAR = "deadline_near"
    """급함: 마감 임박. 사람 결재로 보낸다."""
    BUDGET_NOT_FOUND = "budget_not_found"
    """사람 결재: 총액으로 읽을 수 있는 예산이 없다."""
    NO_MATCHABLE_REQUIREMENT = "no_matchable_requirement"
    """사람 결재: 맞춰 볼 기술 · 도메인 · 산출물 요구가 없어 적합도 점수가 없다."""
    AUTO_DRAFT_OFF = "auto_draft_off"
    """사람 결재: 자동 초안이 꺼져 있다."""
    FIT_BELOW_THRESHOLD = "fit_below_threshold"
    """사람 결재: 적합도가 자동 초안 하한 미만."""
    FIT_REACHES_THRESHOLD = "fit_reaches_threshold"
    """자동 초안: 적합도가 하한 이상."""


_REJECT_REASONS = frozenset({PolicyReason.BUDGET_BELOW_FLOOR, PolicyReason.NO_ONTOLOGY_PATH})
_APPROVAL_REASONS = frozenset(
    {
        PolicyReason.DEADLINE_NEAR,
        PolicyReason.BUDGET_NOT_FOUND,
        PolicyReason.NO_MATCHABLE_REQUIREMENT,
        PolicyReason.OUR_FIELD_NO_PATH,
    }
)
"""자동 초안 대신 사람 결재로 보내는 규칙."""


@dataclass(frozen=True)
class PolicyDecision:
    """공고 하나의 정책 분류와, 그렇게 가른 값. 감사 로그에 그대로 남는다."""

    outcome: JobStatus
    """POLICY_REJECTED · NEEDS_APPROVAL · AUTO_DRAFT 가운데 하나(D14)."""
    reasons: tuple[PolicyReason, ...]
    """걸린 규칙. 규칙 차례이고, 하나 이상이다."""
    budget_ceiling_won: int | None
    ontology_score: int | None
    ontology_path_count: int
    days_to_deadline: int | None
    config: PolicyConfig

    @property
    def is_urgent(self) -> bool:
        return PolicyReason.DEADLINE_NEAR in self.reasons

    def audit_detail(self) -> dict[str, Any]:
        """감사 로그 detail. 숫자와 규칙 이름만 넣고 공고 글(예산 글 포함)은 넣지 않는다(S9).
        그때의 기준값도 함께 넣어, 정책 파일이 바뀐 뒤에도 판정을 다시 따라갈 수 있게 한다."""
        return {
            "reasons": [str(reason) for reason in self.reasons],
            "urgent": self.is_urgent,
            "budget_ceiling_won": self.budget_ceiling_won,
            "ontology_score": self.ontology_score,
            "ontology_path_count": self.ontology_path_count,
            "days_to_deadline": self.days_to_deadline,
            "policy": {
                "budget_floor_won": self.config.budget_floor_won,
                "urgent_within_days": self.config.urgent_within_days,
                "auto_draft": self.config.auto_draft,
                "fit_threshold": self.config.fit_threshold,
            },
        }


def classify(
    config: PolicyConfig,
    *,
    budget_values: Iterable[str],
    ontology_fit: OntologyFit,
    deadline: date | None,
    today: date,
    field_text: str = "",
) -> PolicyDecision:
    """공고를 정책으로 나눈다. budget_values는 근거 검사를 지난 예산 요구의 근거 인용이다
    (ADR-071). 마감일을 모르면 deadline은 None이고, 마감 임박 규칙을 보지 않는다. field_text는
    저희 분야인지 볼 글(공고 제목 · 요구 값, ADR-133)이다."""
    ceiling = budget_ceiling_won(budget_values)
    days_to_deadline = None if deadline is None else (deadline - today).days
    reasons = [
        *_budget_reasons(config, ceiling),
        *_ontology_reasons(ontology_fit, field_text),
        *_deadline_reasons(config, days_to_deadline),
    ]
    outcome = _outcome(config, reasons, ontology_fit.score)
    return PolicyDecision(
        outcome=outcome,
        reasons=tuple(reasons),
        budget_ceiling_won=ceiling,
        ontology_score=ontology_fit.score,
        ontology_path_count=len(ontology_fit.paths),
        days_to_deadline=days_to_deadline,
        config=config,
    )


def _budget_reasons(config: PolicyConfig, ceiling: int | None) -> list[PolicyReason]:
    if ceiling is None:
        return [PolicyReason.BUDGET_NOT_FOUND]
    if ceiling < config.budget_floor_won:
        return [PolicyReason.BUDGET_BELOW_FLOOR]
    return []


def _ontology_reasons(ontology_fit: OntologyFit, field_text: str) -> list[PolicyReason]:
    if not ontology_fit.requirements:
        return [PolicyReason.NO_MATCHABLE_REQUIREMENT]
    if not ontology_fit.paths:
        if is_our_field(field_text):
            return [PolicyReason.OUR_FIELD_NO_PATH]
        return [PolicyReason.NO_ONTOLOGY_PATH]
    return []


def _deadline_reasons(config: PolicyConfig, days_to_deadline: int | None) -> list[PolicyReason]:
    if days_to_deadline is not None and days_to_deadline <= config.urgent_within_days:
        return [PolicyReason.DEADLINE_NEAR]
    return []


def _outcome(config: PolicyConfig, reasons: list[PolicyReason], score: int | None) -> JobStatus:
    """걸린 규칙으로 갈 곳을 정한다. 사람 결재 · 자동 초안의 이유는 reasons에 더한다."""
    if _REJECT_REASONS.intersection(reasons):
        return JobStatus.POLICY_REJECTED
    threshold = config.fit_threshold
    # auto_draft를 켜면 PolicyConfig가 threshold를 보장한다.
    if not config.auto_draft or threshold is None:
        reasons.append(PolicyReason.AUTO_DRAFT_OFF)
        return JobStatus.NEEDS_APPROVAL
    # 점수가 없는 것은 맞춰 볼 요구가 없는 것(NO_MATCHABLE_REQUIREMENT)과 같다.
    if _APPROVAL_REASONS.intersection(reasons) or score is None:
        return JobStatus.NEEDS_APPROVAL
    if score >= threshold:
        reasons.append(PolicyReason.FIT_REACHES_THRESHOLD)
        return JobStatus.AUTO_DRAFT
    reasons.append(PolicyReason.FIT_BELOW_THRESHOLD)
    return JobStatus.NEEDS_APPROVAL


# YAML 읽기


def parse_policy_yaml(yaml_text: str) -> PolicyConfig:
    """정책 파일의 글을 읽고 검증한다. 형식에 맞지 않으면 InvalidPolicyError로 거부하고 기본값을
    채우지 않는다."""
    try:
        document = load_strict_yaml(yaml_text)
    except yaml.YAMLError as error:
        raise InvalidPolicyError(f"YAML로 읽을 수 없다: {error}") from error
    if not isinstance(document, dict):
        raise InvalidPolicyError("정책 파일은 키: 값 묶음이어야 한다")
    missing_keys = [name for name in _POLICY_KEYS if name not in document]
    if missing_keys:
        raise InvalidPolicyError(f"키가 빠졌다: {', '.join(missing_keys)}")
    unknown_keys = sorted(str(name) for name in document if name not in _POLICY_KEYS)
    if unknown_keys:
        raise InvalidPolicyError(f"모르는 키다: {', '.join(unknown_keys)}")
    # 형을 그대로 본다. bool은 int의 하위 형이라 isinstance로 보면 true가 1로 통과한다.
    for name in ("budget_floor_won", "urgent_within_days"):
        if type(document[name]) is not int:
            raise InvalidPolicyError(f"{name} 값은 정수여야 한다")
    if type(document["auto_draft"]) is not bool:
        raise InvalidPolicyError("auto_draft 값은 따옴표 없는 true 또는 false여야 한다")
    fit_threshold = document["fit_threshold"]
    if fit_threshold is not None and type(fit_threshold) is not int:
        raise InvalidPolicyError("fit_threshold 값은 정수이거나, 정하지 않았으면 null이어야 한다")
    return PolicyConfig(
        budget_floor_won=document["budget_floor_won"],
        urgent_within_days=document["urgent_within_days"],
        auto_draft=document["auto_draft"],
        fit_threshold=fit_threshold,
    )
