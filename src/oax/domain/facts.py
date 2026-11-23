"""사실 그래프(설계 구성 요소 "사실 그래프", A-R5.1 · D8 · D23, ADR-009 · ADR-031):
`data/facts.yaml`의 형식과 검증 규칙.

사실 하나는 사실 은행(`~/.claude/skills/cover-letter/facts.md`)의 한 줄에서 나온 경력 사실이다.
그 줄 번호와 그 줄에 그대로 있는 글을 출처로 갖고, 사람이 검수했는지(`reviewed`)를 갖는다.
검수한 사실만 제안서가 인용하고 프로젝트 B로 내보낸다(D8).

    facts:
      - id: booking-api-spring
        text: Spring Boot로 예약 API를 만들어 납품했다
        source_line: 24
        source_quote: 예약 API(Spring Boot) 납품
        reviewed: false

파일은 사람이 고치는 글이라, 하나라도 형식에 어긋나면 파일 전체를 거부한다. 빠진 키에 기본값을
채우지 않고(COMMON §1), 모르는 키와 한 묶음에 두 번 나온 키도 넘기지 않는다. `reviewed`는 사실을
쓸지 정하는 표시라 특히 그렇다: 빠지거나, 문자열("true")이거나, 두 번 적혀도 거부한다.

처음 파일은 사실 초안 생성기(`oax facts draft`)가 `facts_yaml_text`로 적는다(ADR-032).
"""

import re
import sys
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

import yaml
from yaml.constructor import ConstructorError

FACT_ID_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
"""사실 id: 영문 소문자 · 숫자 덩어리를 하이픈으로 이은 것. 제안서의 fact_ids와 프로젝트 B가
id를 글자 그대로 맞춰 보므로, 모양이 둘인 글자(한글은 NFC · NFD로 갈린다) · 대소문자 · 공백이 들
자리를 두지 않는다."""

_FACTS_KEY = "facts"

_FIELD_TYPES: Mapping[str, type] = {
    "id": str,
    "text": str,
    "source_line": int,
    "source_quote": str,
    "reviewed": bool,
}
"""사실 하나의 키와 값의 형. 모두 있어야 하고, 다른 키는 받지 않는다."""

_TYPE_RULES: Mapping[type, str] = {
    str: "문자열이어야 한다",
    int: "정수여야 한다",
    bool: "따옴표 없는 true 또는 false여야 한다",
}


class InvalidFactsError(ValueError):
    """사실 그래프가 형식에 맞지 않는다. 메시지는 사용자에게 그대로 보이는 거부 이유다."""


@dataclass(frozen=True)
class Fact:
    """사실 그래프의 사실 하나. 만들 때 값 규칙을 확인한다."""

    id: str
    text: str
    """제안서가 인용하는 사실 문장. 검수하는 사람이 출처 글과 맞는지 본다."""
    source_line: int
    """출처: 사실 은행의 줄 번호(1부터). 출처 글이 시작하는 줄이다."""
    source_quote: str
    """출처 줄에 그대로 있는 글. 사실 초안 생성기가 근거 검사(D12)로 사실 은행에 있는지 확인한다."""
    reviewed: bool
    """사람이 검수했는가. 검수한 사실만 인용하고 내보낸다(D8)."""

    def __post_init__(self) -> None:
        if FACT_ID_PATTERN.fullmatch(self.id) is None:
            raise InvalidFactsError(
                "id는 영문 소문자 · 숫자를 하이픈으로 이어 쓴다"
                f"(예: booking-api-spring): {self.id!r}"
            )
        if not self.text.strip():
            raise InvalidFactsError("text가 비었다")
        if self.source_line < 1:
            raise InvalidFactsError(f"source_line은 1부터 센다: {self.source_line}")
        if not self.source_quote.strip():
            raise InvalidFactsError("source_quote가 비었다")


@dataclass(frozen=True)
class FactGraph:
    """사실 그래프 파일 하나의 사실들. 파일에 적힌 차례를 따르고, id는 서로 다르다."""

    facts: tuple[Fact, ...]

    def __post_init__(self) -> None:
        first_positions: dict[str, int] = {}
        for position, fact in enumerate(self.facts, start=1):
            if fact.id in first_positions:
                raise InvalidFactsError(
                    f"id가 겹친다: {fact.id}({first_positions[fact.id]}번째와 {position}번째 사실)"
                )
            first_positions[fact.id] = position

    @property
    def reviewed_facts(self) -> tuple[Fact, ...]:
        """사람이 검수한 사실. 제안서 인용과 내보내기는 이것만 쓴다(D8)."""
        return tuple(fact for fact in self.facts if fact.reviewed)


# YAML 읽기


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader와 같되, 한 묶음에 같은 키가 두 번 나오면 거부한다. SafeLoader는 뒤의 값으로 조용히
    덮어써서, `reviewed`를 두 번 적으면 어느 값이 남았는지 파일만 봐서는 알 수 없다."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
        repeated_keys = sorted({key for key in keys if keys.count(key) > 1})
        if repeated_keys:
            raise ConstructorError(
                None, None, f"같은 키가 두 번 나온다: {', '.join(repeated_keys)}", node.start_mark
            )
        return super().construct_mapping(node, deep=deep)


def parse_facts_yaml(yaml_text: str) -> FactGraph:
    """사실 그래프 파일의 글을 읽고 검증한다. 형식에 맞지 않으면 InvalidFactsError로 파일 전체를
    거부한다. 사실이 하나도 없는 파일은 `facts: []`로 적는다."""
    try:
        document = yaml.load(yaml_text, Loader=_UniqueKeyLoader)
    except yaml.YAMLError as error:
        raise InvalidFactsError(f"YAML로 읽을 수 없다: {error}") from error
    return _fact_graph_from(document)


def _fact_graph_from(document: object) -> FactGraph:
    if not isinstance(document, dict) or set(document) != {_FACTS_KEY}:
        raise InvalidFactsError(f"맨 위에는 {_FACTS_KEY} 목록 하나만 둔다")
    items = document[_FACTS_KEY]
    if not isinstance(items, list):
        raise InvalidFactsError(f"{_FACTS_KEY}는 목록이어야 한다")
    return FactGraph(tuple(_fact_from(position, item) for position, item in enumerate(items, 1)))


def _fact_from(position: int, item: object) -> Fact:
    if not isinstance(item, dict):
        raise InvalidFactsError(f"{position}번째 사실이 키: 값 묶음이 아니다")
    try:
        _check_fields(item)
        return Fact(**item)
    except InvalidFactsError as error:
        # 어긴 규칙에 어느 사실인지를 붙여 다시 알린다. 원래 오류는 원인 사슬에 남는다.
        raise InvalidFactsError(f"{_fact_label(position, item)}: {error}") from error


def _check_fields(item: dict[Any, Any]) -> None:
    missing_keys = [name for name in _FIELD_TYPES if name not in item]
    if missing_keys:
        raise InvalidFactsError(f"키가 빠졌다: {', '.join(missing_keys)}")
    unknown_keys = sorted(str(name) for name in item if name not in _FIELD_TYPES)
    if unknown_keys:
        raise InvalidFactsError(f"모르는 키다: {', '.join(unknown_keys)}")
    for name, expected_type in _FIELD_TYPES.items():
        # isinstance가 아니라 형을 그대로 본다. bool은 int의 하위 형이라 `source_line: true`가
        # 정수로 통과하기 때문이다.
        if type(item[name]) is not expected_type:
            raise InvalidFactsError(f"{name} 값은 {_TYPE_RULES[expected_type]}")


def _fact_label(position: int, item: dict[Any, Any]) -> str:
    """오류 문구에서 사실을 가리키는 말. id를 읽을 수 있으면 함께 적어 파일에서 찾기 쉽게 한다."""
    fact_id = item.get("id")
    if isinstance(fact_id, str):
        return f"{position}번째 사실(id {fact_id})"
    return f"{position}번째 사실"


# YAML 쓰기

_NO_LINE_WRAP = sys.maxsize
"""PyYAML이 긴 글을 여러 줄로 접지 않게 하는 줄 너비. 검수하며 고칠 때 값 하나가 한 줄이다."""

_YAML_STR_TAG = "tag:yaml.org,2002:str"


class _ReviewableDumper(yaml.SafeDumper):
    """SafeDumper와 같되, 줄 바꿈이 든 글은 블록(`|`)으로 적는다. 여러 줄에 걸친 출처 글을 검수하는
    사람이 사실 은행의 줄 모양 그대로 본다. 블록으로 적을 수 없는 글(줄 끝 공백 등)은 PyYAML이
    따옴표로 적는다."""


def _represent_text(dumper: yaml.SafeDumper, text: str) -> yaml.ScalarNode:
    if "\n" in text:
        return dumper.represent_scalar(_YAML_STR_TAG, text, style="|")
    return dumper.represent_str(text)


_ReviewableDumper.add_representer(str, _represent_text)


def facts_yaml_text(graph: FactGraph) -> str:
    """사실 그래프를 사실 그래프 파일의 글로 적는다. parse_facts_yaml로 다시 읽으면 같은 사실
    그래프다. 사실마다 키는 id · text · source_line · source_quote · reviewed 차례이고, 한글은
    그대로 적는다."""
    document = {_FACTS_KEY: [asdict(fact) for fact in graph.facts]}
    return yaml.dump(
        document,
        Dumper=_ReviewableDumper,
        allow_unicode=True,
        sort_keys=False,
        width=_NO_LINE_WRAP,
    )
