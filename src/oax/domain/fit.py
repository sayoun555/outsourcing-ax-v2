"""온톨로지 적합도(A-R6, 설계 D13, ADR-038): 공고 요구 → 개념 → 검수된 사실의 근거 경로와 점수.

경로는 코드가 찾는다(CONFIRMED, COMMON §1). 요구 값에 온톨로지의 말이 있으면 요구가 그 개념을
가리키고, 검수된 사실의 문장(`text`)에 온톨로지의 말이 있으면 사실이 그 개념을 말한다. 둘이 이어지면
경로다.

경로 종류
- 정확(exact): 요구에 개념의 이름이 있고, 사실이 같은 개념을 말한다.
- 동의어(synonym): 요구에 개념의 동의어가 있고, 사실이 같은 개념을 말한다.
- 상위 개념(broader): 요구의 개념이 사실이 말하는 개념의 상위 개념이다. "백엔드" 요구 → 백엔드 ⊃
  Spring ⊃ Spring Boot → "Spring Boot로 …" 사실. 좁은 개념의 경험은 넓은 개념의 경험이지만 그
  넓이를 다 덮지는 않아 가중치가 낮다. 거꾸로(요구가 좁고 사실이 넓음: "Spring Boot" 요구에
  "Spring" 사실)는 경험의 근거가 아니라 경로로 보지 않는다.

점수(0~100의 정수, 반올림)
- 기술 · 도메인 · 산출물 요구만 맞춰 본다(D13의 개념 종류). 기능 · 범위 · 기간 · 예산은 보지 않는다.
- 요구마다, 요구에서 찾은 개념마다 가장 강한 경로의 가중치를 평균한다. 개념을 하나도 못 찾은 요구는
  0이다(온톨로지가 모르는 기술은 내 근거가 없는 기술이다).
- 점수는 요구들의 평균이다. 맞춰 볼 요구가 없으면 점수가 없다(None). 기본값을 채우지 않는다.
"""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from types import MappingProxyType
from typing import Any

from oax.domain.facts import Fact, FactGraph
from oax.domain.ontology import Ontology, TermMatch
from oax.domain.requirement import RequirementKind

MATCHED_REQUIREMENT_KINDS = frozenset(
    {RequirementKind.TECHNOLOGY, RequirementKind.DOMAIN, RequirementKind.DELIVERABLE}
)
"""개념과 맞춰 보는 요구 종류(D13: 기술 · 도메인 · 산출물 개념)."""


class FitMethod(StrEnum):
    """적합도를 매긴 방식. 값은 `fit_results.method`에 그대로 쓴다(D10). 같은 공고에 두 방식을
    나란히 남겨 사람 판정과 어느 쪽이 더 맞는지 잰다(A-R7 · A-R12.1)."""

    ONTOLOGY = "ontology"
    """근거 경로로 매긴 점수(이 모듈)."""
    LLM_V1 = "llm_v1"
    """v1처럼 LLM 한 번으로 매긴 점수(`oax.application.fit_baseline`)."""


class PathKind(StrEnum):
    """근거 경로의 종류. 값은 근거 경로 JSON에 그대로 쓴다."""

    EXACT = "exact"
    SYNONYM = "synonym"
    BROADER = "broader"


PATH_WEIGHTS: Mapping[PathKind, int] = MappingProxyType(
    {PathKind.EXACT: 100, PathKind.SYNONYM: 90, PathKind.BROADER: 60}
)
"""경로 종류별 가중치(0~100). 평가(A-R12.1 적합도 일치율)로 고치기 전의 첫 값이다(ADR-038)."""


@dataclass(frozen=True)
class FitRequirement:
    """맞춰 볼 공고 요구 하나. requirement_id는 `requirements.id`다."""

    requirement_id: int
    kind: RequirementKind
    value: str


@dataclass(frozen=True)
class FitPath:
    """근거 경로 하나: 요구 → 개념(→ 아래 개념 …) → 검수된 사실."""

    requirement_id: int
    requirement_term: str
    """요구 값에서 찾은 온톨로지의 말(온톨로지에 적힌 그대로)."""
    concept_chain: tuple[str, ...]
    """요구가 가리킨 개념부터 사실이 말한 개념까지의 id. 정확 · 동의어 경로면 하나다."""
    fact_id: str
    fact_term: str
    """사실 문장에서 찾은 온톨로지의 말."""
    kind: PathKind

    @property
    def weight(self) -> int:
        return PATH_WEIGHTS[self.kind]

    def as_json(self) -> dict[str, Any]:
        """`fit_results.evidence_paths`에 넣는 모양. 공고 글은 넣지 않고 요구는 id로 가리킨다."""
        return {
            "requirement_id": self.requirement_id,
            "requirement_term": self.requirement_term,
            "concepts": list(self.concept_chain),
            "fact_id": self.fact_id,
            "fact_term": self.fact_term,
            "kind": str(self.kind),
            "weight": self.weight,
        }


@dataclass(frozen=True)
class ConceptFit:
    """요구에서 찾은 개념 하나와, 그 개념에서 사실까지의 경로(사실마다 가장 강한 것 하나)."""

    concept_id: str
    paths: tuple[FitPath, ...]
    """강한 것부터. 같은 가중치면 짧은 길, 그다음 사실 파일의 차례다."""

    @property
    def best_weight(self) -> int:
        return max((path.weight for path in self.paths), default=0)


@dataclass(frozen=True)
class RequirementFit:
    requirement: FitRequirement
    concepts: tuple[ConceptFit, ...]
    """요구에서 찾은 개념. 요구 글의 차례이고, 같은 개념은 한 번이다."""

    @property
    def weight(self) -> Fraction:
        """찾은 개념마다 가장 강한 경로의 가중치를 평균한 값. 개념을 못 찾았으면 0이다."""
        if not self.concepts:
            return Fraction(0)
        return Fraction(sum(concept.best_weight for concept in self.concepts), len(self.concepts))


@dataclass(frozen=True)
class OntologyFit:
    """공고 하나의 온톨로지 적합도. 맞춰 본 요구(기술 · 도메인 · 산출물)만 담는다."""

    requirements: tuple[RequirementFit, ...]

    @property
    def paths(self) -> tuple[FitPath, ...]:
        return tuple(
            path
            for requirement in self.requirements
            for concept in requirement.concepts
            for path in concept.paths
        )

    @property
    def score(self) -> int | None:
        """0~100의 정수(반올림). 맞춰 볼 요구가 없으면 None이다."""
        if not self.requirements:
            return None
        mean = sum((fit.weight for fit in self.requirements), Fraction(0)) / len(self.requirements)
        return math.floor(mean + Fraction(1, 2))

    def evidence_paths_json(self) -> list[dict[str, Any]]:
        return [path.as_json() for path in self.paths]


@dataclass(frozen=True)
class _FactMention:
    position: int
    """사실 그래프 파일 안의 차례. 같은 가중치의 경로를 늘 같은 차례로 놓는다."""
    fact: Fact
    term: str


def fit_by_ontology(
    requirements: Iterable[FitRequirement], ontology: Ontology, facts: FactGraph
) -> OntologyFit:
    """요구와 검수된 사실을 온톨로지로 잇는다. 검수 안 된 사실은 경로에 들지 않는다(D8)."""
    mentions = _concept_mentions(ontology, facts.reviewed_facts)
    return OntologyFit(
        tuple(
            RequirementFit(
                requirement,
                tuple(
                    _concept_fit(requirement, match, ontology, mentions)
                    for match in _one_match_per_concept(ontology.concepts_in(requirement.value))
                ),
            )
            for requirement in requirements
            if requirement.kind in MATCHED_REQUIREMENT_KINDS
        )
    )


def _concept_mentions(
    ontology: Ontology, reviewed_facts: tuple[Fact, ...]
) -> dict[str, list[_FactMention]]:
    """개념 id → 그 개념을 말하는 검수된 사실(사실 파일의 차례)."""
    mentions: dict[str, list[_FactMention]] = {}
    for position, fact in enumerate(reviewed_facts):
        for match in _one_match_per_concept(ontology.concepts_in(fact.text)):
            mentions.setdefault(match.concept_id, []).append(
                _FactMention(position, fact, match.term)
            )
    return mentions


def _one_match_per_concept(matches: tuple[TermMatch, ...]) -> list[TermMatch]:
    """개념마다 하나. 이름으로 찾은 것이 있으면 그것을, 없으면 처음 찾은 동의어를 남긴다."""
    chosen: dict[str, TermMatch] = {}
    for match in matches:
        if match.concept_id not in chosen or (
            match.is_label and not chosen[match.concept_id].is_label
        ):
            chosen[match.concept_id] = match
    return list(chosen.values())


def _concept_fit(
    requirement: FitRequirement,
    match: TermMatch,
    ontology: Ontology,
    mentions: Mapping[str, list[_FactMention]],
) -> ConceptFit:
    direct_kind = PathKind.EXACT if match.is_label else PathKind.SYNONYM
    chains = [((match.concept_id,), direct_kind)] + [
        (chain, PathKind.BROADER) for chain in ontology.narrower_chains(match.concept_id)
    ]
    best_per_fact: dict[str, tuple[int, FitPath]] = {}
    # 곧은 길이 먼저, 그다음 가까운 아래 개념부터 본다. 사실마다 처음 닿은 길이 가장 강하고 짧다.
    for chain, kind in chains:
        for mention in mentions.get(chain[-1], ()):
            if mention.fact.id not in best_per_fact:
                path = FitPath(
                    requirement.requirement_id,
                    match.term,
                    chain,
                    mention.fact.id,
                    mention.term,
                    kind,
                )
                best_per_fact[mention.fact.id] = (mention.position, path)
    ordered = sorted(
        best_per_fact.values(),
        key=lambda found: (-found[1].weight, len(found[1].concept_chain), found[0]),
    )
    return ConceptFit(match.concept_id, tuple(path for _, path in ordered))
