"""적합도 온톨로지(설계 D13 · D23, 구성 요소 "적합도", ADR-038): `data/ontology.yaml`의 형식과 검증,
글에서 개념을 찾는 규칙.

    concepts:
      - id: spring-boot
        label: Spring Boot
        synonyms: [스프링 부트, 스프링부트, SpringBoot]
        broader: [spring]
    stop_terms: [React Native]

개념 하나는 기술 · 도메인 · 산출물 하나다. 이름(label)과 동의어(synonyms)가 그 개념을 가리키는
말이고, 상위 개념(broader)은 그 개념을 품는 더 넓은 개념이다(Spring Boot의 상위 개념은 Spring).
상위 개념은 여럿일 수 있고, 따라 올라가다 제자리로 돌아오면 안 된다. 막는 말(stop_terms)은 개념이
아닌데 개념의 말을 품은 이름이다("React Native"는 React가 아니다). 그 자리에서는 개념을 찾지 않는다.

파일은 사람이 고치는 글이라 사실 그래프(ADR-031)와 같이 하나라도 형식에 어긋나면 파일 전체를
거부한다. 빠진 키에 기본값을 채우지 않는다. 동의어 · 상위 개념이 없으면 빈 목록(`[]`)으로 적는다.

글에서 개념을 찾는 규칙(`Ontology.concepts_in`)
- 글과 말을 NFKC · 대소문자 무시 · 공백 정규화한 뒤 말이 글의 어디에 있는지 본다.
- 말이 영문자 · 숫자 · `+` · `#`로 시작하거나 끝나면, 글에서 그 바로 앞이나 뒤가 같은 종류의 글자면
  안 된다. "Java"는 "JavaScript" 안에서, "C"는 "C++" · "C#" 안에서 찾지 않는다. 한글은 조사가
  붙으므로("스프링부트로") 경계를 보지 않는다.
- 겹치면 먼저 시작하는 말이, 같은 자리에서 시작하면 긴 말이 이긴다(왼쪽 우선 · 최장 일치).
  "Spring Boot"가 있는 자리에서 "Spring"을 따로 찾지 않는다.
"""

import re
import unicodedata
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

import yaml

from oax.domain.strict_yaml import load_strict_yaml
from oax.domain.text import collapse_whitespace

CONCEPT_ID_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
"""개념 id: 사실 id(ADR-031)와 같은 모양. 근거 경로에 글자 그대로 남는다."""

_CONCEPTS_KEY = "concepts"
_STOP_TERMS_KEY = "stop_terms"
_CONCEPT_KEYS = ("id", "label", "synonyms", "broader")

_WORD_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789+#")
"""정규화한 글에서 영문 낱말을 이루는 글자. `+` · `#`는 C++ · C# 같은 이름을 이룬다."""


class InvalidOntologyError(ValueError):
    """온톨로지가 형식에 맞지 않는다. 메시지는 사용자에게 그대로 보이는 거부 이유다."""


def normalized_for_matching(text: str) -> str:
    """개념을 찾을 때 비교하는 모양. 전각 · 반각과 대소문자, 공백의 차이를 지운다."""
    folded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", text).casefold())
    return collapse_whitespace(folded)


@dataclass(frozen=True)
class Concept:
    """온톨로지의 개념 하나. 만들 때 값 규칙을 확인한다."""

    id: str
    label: str
    synonyms: tuple[str, ...]
    broader: tuple[str, ...]
    """상위 개념의 id. 있는 개념인지와 돌아오는 고리는 `Ontology`가 확인한다."""

    def __post_init__(self) -> None:
        if CONCEPT_ID_PATTERN.fullmatch(self.id) is None:
            raise InvalidOntologyError(
                f"id는 영문 소문자 · 숫자를 하이픈으로 이어 쓴다(예: spring-boot): {self.id!r}"
            )
        for term in self.terms:
            if not normalized_for_matching(term):
                raise InvalidOntologyError("이름과 동의어는 비어 있으면 안 된다")
        if self.id in self.broader:
            raise InvalidOntologyError("자기 자신을 상위 개념으로 둘 수 없다")
        if len(set(self.broader)) != len(self.broader):
            raise InvalidOntologyError("상위 개념이 겹친다")

    @property
    def terms(self) -> tuple[str, ...]:
        """이 개념을 가리키는 말. 이름이 맨 앞이다."""
        return (self.label, *self.synonyms)


@dataclass(frozen=True)
class TermMatch:
    """글에서 찾은 개념 하나와 찾게 한 말."""

    concept_id: str
    term: str
    """온톨로지에 적힌 그대로의 말."""
    is_label: bool
    """말이 개념의 이름인가(아니면 동의어)."""


@dataclass(frozen=True)
class _TermEntry:
    term: str
    concept_id: str | None
    """None이면 막는 말이다."""
    is_label: bool


@dataclass(frozen=True)
class Ontology:
    """온톨로지 파일 하나. 개념은 파일에 적힌 차례를 따른다."""

    concepts: tuple[Concept, ...]
    stop_terms: tuple[str, ...]
    _entries: Mapping[str, _TermEntry] = field(init=False, repr=False, compare=False)
    _narrower: Mapping[str, tuple[str, ...]] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        concept_ids = _unique_concept_ids(self.concepts)
        for concept in self.concepts:
            unknown = [parent for parent in concept.broader if parent not in concept_ids]
            if unknown:
                raise InvalidOntologyError(
                    f"개념 {concept.id}의 상위 개념이 없다: {', '.join(unknown)}"
                )
        _reject_broader_cycle(self.concepts)
        object.__setattr__(self, "_entries", _term_entries(self.concepts, self.stop_terms))
        object.__setattr__(self, "_narrower", _narrower_map(self.concepts))

    def concepts_in(self, text: str) -> tuple[TermMatch, ...]:
        """글에서 찾은 개념을 글의 차례대로. 같은 개념이 여러 번 나오면 그만큼 돌려준다."""
        normalized_text = normalized_for_matching(text)
        accepted: list[tuple[int, int, _TermEntry]] = []
        for start, end, entry in sorted(
            self._occurrences(normalized_text), key=lambda found: (found[0], found[0] - found[1])
        ):
            if all(
                end <= taken_start or taken_end <= start for taken_start, taken_end, _ in accepted
            ):
                accepted.append((start, end, entry))
        return tuple(
            TermMatch(entry.concept_id, entry.term, entry.is_label)
            for _, _, entry in sorted(accepted, key=lambda taken: taken[0])
            if entry.concept_id is not None
        )

    def narrower_chains(self, concept_id: str) -> tuple[tuple[str, ...], ...]:
        """이 개념 아래의 모든 개념까지 가장 짧은 길. 길마다 이 개념부터 아래 개념까지의 id다.
        이 개념 자신은 넣지 않는다. 가까운 것부터, 같은 거리면 파일 차례를 따른다."""
        chains: list[tuple[str, ...]] = []
        reached = {concept_id}
        waiting = deque([(concept_id,)])
        while waiting:
            chain = waiting.popleft()
            for child in self._narrower.get(chain[-1], ()):
                if child not in reached:
                    reached.add(child)
                    chains.append((*chain, child))
                    waiting.append((*chain, child))
        return tuple(chains)

    def _occurrences(self, normalized_text: str) -> Iterator[tuple[int, int, _TermEntry]]:
        for normalized_term, entry in self._entries.items():
            start = normalized_text.find(normalized_term)
            while start != -1:
                end = start + len(normalized_term)
                if _stands_alone(normalized_text, start, end):
                    yield start, end, entry
                start = normalized_text.find(normalized_term, start + 1)


def _stands_alone(text: str, start: int, end: int) -> bool:
    """찾은 자리가 영문 낱말의 일부가 아닌가. 말의 첫 글자 · 끝 글자가 영문 낱말 글자일 때만
    본다."""
    if text[start] in _WORD_CHARACTERS and start > 0 and text[start - 1] in _WORD_CHARACTERS:
        return False
    if text[end - 1] in _WORD_CHARACTERS and end < len(text) and text[end] in _WORD_CHARACTERS:
        return False
    return True


def _unique_concept_ids(concepts: tuple[Concept, ...]) -> set[str]:
    first_positions: dict[str, int] = {}
    for position, concept in enumerate(concepts, start=1):
        if concept.id in first_positions:
            raise InvalidOntologyError(
                f"id가 겹친다: {concept.id}"
                f"({first_positions[concept.id]}번째와 {position}번째 개념)"
            )
        first_positions[concept.id] = position
    return set(first_positions)


def _reject_broader_cycle(concepts: tuple[Concept, ...]) -> None:
    """상위 개념을 따라 올라가다 제자리로 돌아오는 고리를 거부한다."""
    parents = {concept.id: concept.broader for concept in concepts}
    finished: set[str] = set()

    def climb(concept_id: str, path: tuple[str, ...]) -> None:
        if concept_id in finished:
            return
        if concept_id in path:
            loop = (*path[path.index(concept_id) :], concept_id)
            raise InvalidOntologyError(f"상위 개념이 고리를 이룬다: {' → '.join(loop)}")
        for parent in parents[concept_id]:
            climb(parent, (*path, concept_id))
        finished.add(concept_id)

    for concept in concepts:
        climb(concept.id, ())


def _term_entries(
    concepts: tuple[Concept, ...], stop_terms: tuple[str, ...]
) -> dict[str, _TermEntry]:
    """정규화한 말 → 그 말이 가리키는 개념. 한 말이 두 곳에 있으면 어느 개념인지 정할 수 없어
    거부한다."""
    entries: dict[str, _TermEntry] = {}
    owners: dict[str, str] = {}

    def add(term: str, entry: _TermEntry, owner: str) -> None:
        normalized_term = normalized_for_matching(term)
        if not normalized_term:
            raise InvalidOntologyError("막는 말은 비어 있으면 안 된다")
        if normalized_term in entries:
            raise InvalidOntologyError(
                f"같은 말이 두 곳에 있다: {term!r}({owners[normalized_term]}, {owner})"
            )
        entries[normalized_term] = entry
        owners[normalized_term] = owner

    for concept in concepts:
        for position, term in enumerate(concept.terms):
            add(term, _TermEntry(term, concept.id, position == 0), f"개념 {concept.id}")
    for term in stop_terms:
        add(term, _TermEntry(term, None, False), "막는 말")
    return entries


def _narrower_map(concepts: tuple[Concept, ...]) -> dict[str, tuple[str, ...]]:
    children: dict[str, list[str]] = {}
    for concept in concepts:
        for parent in concept.broader:
            children.setdefault(parent, []).append(concept.id)
    return {parent: tuple(child_ids) for parent, child_ids in children.items()}


# YAML 읽기


def parse_ontology_yaml(yaml_text: str) -> Ontology:
    """온톨로지 파일의 글을 읽고 검증한다. 형식에 맞지 않으면 InvalidOntologyError로 파일 전체를
    거부한다."""
    try:
        document = load_strict_yaml(yaml_text)
    except yaml.YAMLError as error:
        raise InvalidOntologyError(f"YAML로 읽을 수 없다: {error}") from error
    if not isinstance(document, dict) or set(document) != {_CONCEPTS_KEY, _STOP_TERMS_KEY}:
        raise InvalidOntologyError(
            f"맨 위에는 {_CONCEPTS_KEY} 목록과 {_STOP_TERMS_KEY} 목록 둘만 둔다"
        )
    items = document[_CONCEPTS_KEY]
    if not isinstance(items, list):
        raise InvalidOntologyError(f"{_CONCEPTS_KEY}는 목록이어야 한다")
    stop_terms = _string_list(document[_STOP_TERMS_KEY], _STOP_TERMS_KEY)
    concepts = tuple(_concept_from(position, item) for position, item in enumerate(items, 1))
    return Ontology(concepts, stop_terms)


def _concept_from(position: int, item: object) -> Concept:
    if not isinstance(item, dict):
        raise InvalidOntologyError(f"{position}번째 개념이 키: 값 묶음이 아니다")
    try:
        _check_keys(item)
        if type(item["id"]) is not str or type(item["label"]) is not str:
            raise InvalidOntologyError("id와 label 값은 문자열이어야 한다")
        return Concept(
            id=item["id"],
            label=item["label"],
            synonyms=_string_list(item["synonyms"], "synonyms"),
            broader=_string_list(item["broader"], "broader"),
        )
    except InvalidOntologyError as error:
        # 어긴 규칙에 어느 개념인지를 붙여 다시 알린다. 원래 오류는 원인 사슬에 남는다.
        raise InvalidOntologyError(f"{_concept_label(position, item)}: {error}") from error


def _check_keys(item: dict[Any, Any]) -> None:
    missing_keys = [name for name in _CONCEPT_KEYS if name not in item]
    if missing_keys:
        raise InvalidOntologyError(f"키가 빠졌다: {', '.join(missing_keys)}")
    unknown_keys = sorted(str(name) for name in item if name not in _CONCEPT_KEYS)
    if unknown_keys:
        raise InvalidOntologyError(f"모르는 키다: {', '.join(unknown_keys)}")


def _string_list(value: object, name: str) -> tuple[str, ...]:
    # 형을 그대로 본다. YAML의 숫자 · true는 문자열이 아니고, 빈 값(null)은 빈 목록이 아니다.
    if type(value) is not list or any(type(item) is not str for item in value):
        raise InvalidOntologyError(f"{name} 값은 문자열 목록이어야 한다(없으면 [])")
    return tuple(value)


def _concept_label(position: int, item: dict[Any, Any]) -> str:
    concept_id = item.get("id")
    if isinstance(concept_id, str):
        return f"{position}번째 개념(id {concept_id})"
    return f"{position}번째 개념"
