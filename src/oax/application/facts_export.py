"""사실 그래프 내보내기(설계 D18 · A-R5.1, ADR-012 · ADR-031): 프로젝트 B가 읽는 JSON 파일을 만든다.

형식은 `schemas/facts-export.v1.json`(JSON Schema)이 정하고, 그 파일이 B와의 약속이다. 형식을 바꾸면
FACTS_EXPORT_SCHEMA_VERSION과 스키마 파일 이름의 버전을 함께 올린다.

검수한 사실만 담는다(D8). 그래서 B는 받은 사실을 모두 경력 주장의 근거로 써도 되고, 여기에 없는 경력
주장은 막는다(COMMON §5).
"""

import json
from pathlib import Path
from typing import Any

from oax.domain.facts import Fact, FactGraph

FACTS_EXPORT_SCHEMA_VERSION = 1
"""내보낸 파일의 `schema_version`. `schemas/facts-export.v<번호>.json`의 번호와 같다."""


def facts_export_document(graph: FactGraph) -> dict[str, Any]:
    """내보낼 문서. 사실은 사실 그래프 파일에 적힌 차례를 따른다."""
    return {
        "schema_version": FACTS_EXPORT_SCHEMA_VERSION,
        "facts": [_exported_fact(fact) for fact in graph.reviewed_facts],
    }


def _exported_fact(fact: Fact) -> dict[str, Any]:
    return {
        "id": fact.id,
        "text": fact.text,
        "source_line": fact.source_line,
        "source_quote": fact.source_quote,
    }


def write_facts_export(graph: FactGraph, output_path: Path) -> None:
    """내보낼 문서를 UTF-8 JSON 파일로 쓴다. 파일이 있으면 덮어쓴다. 한글은 그대로 적는다."""
    document = facts_export_document(graph)
    output_path.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
