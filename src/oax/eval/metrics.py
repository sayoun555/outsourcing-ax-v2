"""평가 지표와 회귀 게이트(설계 "평가 지표", A-R12.1 · 완성 정의 3, COMMON §4, ADR-067).

지표는 넷이다. 정답이 없는 지표는 값이 없다(None). 0으로 채우지 않는다.

- 요구 추출 F1(높을수록 좋음): 정답 요구와 뽑은 요구를 종류가 같고 값이 같거나 한쪽이 다른 쪽을
  담으면(공백 · 쉼표를 뺀 글자로) 맞은 것으로 센다. 한 정답은 한 번만 맞춘다. 공고를 모아 센다.
- 근거 일치율(높을수록 좋음): LLM이 낸 요구 가운데 근거 인용이 원문에 그대로 있어 남은 비율.
- 적합도 일치율(두 방식, 높을수록 좋음)
  - 정확도: 점수가 50 이상이면 "맞음"으로 보고 사람의 판정(fit)과 같은 비율
  - 순서 일치: "맞음" 공고와 "안 맞음" 공고 쌍마다 맞음 쪽 점수가 높은 비율(같으면 0.5). 임계값에
    기대지 않아 표본이 작을 때 덜 흔들린다.
  - 점수가 없는 공고(맞춰 볼 요구 없음)는 그 방식에서 뺀다.
- 제안서 사실 오류율(낮을수록 좋음): 사람이 판정한 경력 주장 문장 가운데 인용한 사실과 어긋난 비율.

회귀 게이트: 기준선(`eval/baseline.json`)의 지표마다 지금 값이 허용 폭보다 나빠졌거나 값을 내지
못했으면 실패다. 표본이 작다는 것을 숨기지 않게 지표마다 표본 수(n)를 함께 낸다(COMMON §4).
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from oax.domain.fit import FitMethod
from oax.domain.requirement import RequirementKind
from oax.eval.gold import GoldCase, GoldRequirement

FIT_THRESHOLD = 50
LOWER_IS_BETTER = frozenset({"proposal_fact_error_rate"})


@dataclass(frozen=True)
class Observation:
    """평가할 공고 하나에서 시스템이 낸 것(DB 또는 평가 실행의 결과)."""

    job: str
    requirements: tuple[tuple[RequirementKind, str], ...] = ()
    evidence_confirmed: int = 0
    evidence_discarded: int = 0
    scores: Mapping[str, float | None] = field(default_factory=dict)
    """적합도 방식(ontology · llm_v1) → 점수."""


@dataclass(frozen=True)
class Metric:
    value: float | None
    n: int
    """이 지표를 계산한 표본 수(공고 · 요구 · 문장 · 쌍)."""


def _normalized(value: str) -> str:
    return "".join(value.split()).replace(",", "").lower()


def _matches(gold: GoldRequirement, kind: RequirementKind, value: str) -> bool:
    if gold.kind is not kind:
        return False
    left, right = _normalized(gold.value), _normalized(value)
    return bool(left) and bool(right) and (left in right or right in left)


def requirement_f1(cases: Sequence[GoldCase], observed: Mapping[str, Observation]) -> Metric:
    true_positive = extracted_total = gold_total = 0
    for case in cases:
        if case.requirements is None or case.job not in observed:
            continue
        extracted = list(observed[case.job].requirements)
        gold_total += len(case.requirements)
        extracted_total += len(extracted)
        remaining = list(case.requirements)
        for kind, value in extracted:
            hit = next((gold for gold in remaining if _matches(gold, kind, value)), None)
            if hit is not None:
                remaining.remove(hit)
                true_positive += 1
    if gold_total == 0 and extracted_total == 0:
        return Metric(None, 0)
    precision = true_positive / extracted_total if extracted_total else 0.0
    recall = true_positive / gold_total if gold_total else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return Metric(round(f1, 4), gold_total)


def evidence_match_rate(observed: Sequence[Observation]) -> Metric:
    confirmed = sum(item.evidence_confirmed for item in observed)
    total = confirmed + sum(item.evidence_discarded for item in observed)
    return Metric(round(confirmed / total, 4) if total else None, total)


def _scored(
    cases: Sequence[GoldCase], observed: Mapping[str, Observation], method: str
) -> list[tuple[bool, float]]:
    pairs = []
    for case in cases:
        if case.fit is None or case.job not in observed:
            continue
        score = observed[case.job].scores.get(method)
        if score is not None:
            pairs.append((case.fit, score))
    return pairs


def fit_accuracy(
    cases: Sequence[GoldCase], observed: Mapping[str, Observation], method: str
) -> Metric:
    pairs = _scored(cases, observed, method)
    if not pairs:
        return Metric(None, 0)
    agree = sum(1 for fit, score in pairs if (score >= FIT_THRESHOLD) == fit)
    return Metric(round(agree / len(pairs), 4), len(pairs))


def fit_concordance(
    cases: Sequence[GoldCase], observed: Mapping[str, Observation], method: str
) -> Metric:
    pairs = _scored(cases, observed, method)
    good = [score for fit, score in pairs if fit]
    bad = [score for fit, score in pairs if not fit]
    total = len(good) * len(bad)
    if not total:
        return Metric(None, 0)
    wins = sum(1.0 if g > b else 0.5 if g == b else 0.0 for g in good for b in bad)
    return Metric(round(wins / total, 4), total)


def proposal_fact_error_rate(cases: Sequence[GoldCase]) -> Metric:
    labels = [
        label for case in cases for label in case.sentences or () if label.fact_error is not None
    ]
    if not labels:
        return Metric(None, 0)
    errors = sum(1 for label in labels if label.fact_error)
    return Metric(round(errors / len(labels), 4), len(labels))


def compute_metrics(
    cases: Sequence[GoldCase], observations: Sequence[Observation]
) -> dict[str, Metric]:
    observed = {item.job: item for item in observations}
    in_set = [observed[case.job] for case in cases if case.job in observed]
    metrics = {
        "requirement_f1": requirement_f1(cases, observed),
        "evidence_match_rate": evidence_match_rate(in_set),
        "proposal_fact_error_rate": proposal_fact_error_rate(cases),
    }
    for method in FitMethod:
        metrics[f"fit_accuracy_{method}"] = fit_accuracy(cases, observed, method)
        metrics[f"fit_concordance_{method}"] = fit_concordance(cases, observed, method)
    return metrics


# 회귀 게이트


@dataclass(frozen=True)
class Baseline:
    metrics: Mapping[str, float]
    tolerance: float = 0.0


@dataclass(frozen=True)
class Regression:
    name: str
    baseline: float
    current: float | None


def load_baseline(path: Path) -> Baseline | None:
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        return Baseline(
            {name: float(value) for name, value in document["metrics"].items()},
            float(document.get("tolerance", 0.0)),
        )
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError, ValueError) as error:
        # 손으로 고치다 깨진 기준선을 트레이스백 대신 이유로 알린다(ADR-073).
        raise ValueError(f"기준선 파일 형식이 깨졌다({path}): {type(error).__name__}") from error


def baseline_json(metrics: Mapping[str, Metric], tolerance: float = 0.0) -> str:
    """지금 지표를 기준선 글로. 값이 없는 지표는 넣지 않는다(비교할 수 없다)."""
    values = {name: metric.value for name, metric in metrics.items() if metric.value is not None}
    return json.dumps({"metrics": values, "tolerance": tolerance}, indent=2, ensure_ascii=False)


def regressions(metrics: Mapping[str, Metric], baseline: Baseline) -> list[Regression]:
    found = []
    for name, expected in baseline.metrics.items():
        current = metrics.get(name, Metric(None, 0)).value
        if current is None:
            found.append(Regression(name, expected, None))
            continue
        if name in LOWER_IS_BETTER:
            worse = current > expected + baseline.tolerance
        else:
            worse = current < expected - baseline.tolerance
        if worse:
            found.append(Regression(name, expected, current))
    return found
