"""사실 초안 생성기(설계 구성 요소 "사실 초안 생성기", A-R5.2 · D8 · D12, ADR-009 · ADR-032).

사실 은행(facts.md)을 LLM에 주어 제안서 근거로 쓸 사실을 구조화해 받고, 사실마다 출처 인용이 사실
은행에 그대로 있는지 도메인의 근거 검사로 가른다. 남긴 사실은 출처 줄과 함께 검수 전으로 사실 그래프
파일에 적는다. 사람이 검수해 `reviewed: true`로 바꾼 사실만 제안서가 인용한다.

- 출처 줄은 LLM에게 묻지 않고, 코드가 인용을 사실 은행에서 찾아 정한다(ADR-030과 같은 이유).
- 사실 그래프 파일이 이미 있으면 쓰지 않는다. 사람이 검수한 표시를 초안으로 덮어쓰지 않는다.
"""

from pathlib import Path
from typing import Any

from oax.domain.fact_draft import FactClaim, FactDraft, check_fact_evidence
from oax.domain.facts import FactGraph, InvalidFactsError, facts_yaml_text
from oax.infrastructure.llm.adapter import (
    LlmAdapter,
    LlmRequest,
    MalformedLlmOutputError,
    StructuredOutput,
)

FACT_DRAFT_PURPOSE = "fact_draft"
"""`llm_runs.purpose`에 남는 이 호출의 목적."""

DRAFT_HEADER = (
    "# 사실 그래프 초안(oax facts draft). 사실마다 text가 사실 은행 source_line 줄의\n"
    "# source_quote를 바르게 옮겼는지 확인하고, 맞으면 reviewed를 true로 바꾼다.\n"
    "# 검수하지 않은 사실은 제안서가 인용하지 않고 내보내지도 않는다.\n"
)
"""초안 파일 맨 위의 주석. 검수하는 사람이 할 일이다(D8). 사실 그래프를 읽을 때는 무시된다."""

# LLM 요청

SYSTEM_PROMPT = "\n".join(
    [
        "너는 경력 사실 은행에서 사실을 뽑는 추출기다. 사용자 메시지는 한 사람의 사실 은행"
        "(마크다운)이다.",
        "외주 제안서에서 경력의 근거로 인용할 수 있는 사실을 항목 하나에 사실 하나씩 facts에 "
        "적는다. 이미 있었던 일(경험 · 납품 · 경력 · 학력 · 다룬 기술)만 적는다. 앞으로의 목표 · "
        "계획과, 사실 은행이 쓰지 말라고 표시한 내용은 적지 않는다.",
        "- id: 사실의 짧은 영어 이름. 영문 소문자 · 숫자 덩어리를 하이픈으로 잇는다"
        "(예: booking-api-spring). 항목마다 다르다.",
        "- text: 사실을 한 문장으로 적는다. 출처에 있는 내용만 쓰고, 수치와 이름은 출처 "
        "그대로 둔다. 부풀리거나 지어내지 않는다.",
        "- source_quote: 이 사실의 근거가 되는 사실 은행 부분을 글자 그대로 복사한다. "
        "원문의 이어진 한 부분이어야 한다. 말을 바꾸거나 줄이거나 떨어진 두 곳을 잇지 않는다. "
        "강조(**) · 표 칸 구분(|) 같은 마크다운 기호도 원문 그대로 둔다.",
        "출처 인용이 사실 은행에 그대로 없는 항목은 버려진다.",
    ]
)

_CLAIM_FIELDS = ("id", "text", "source_quote")

OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {field_name: {"type": "string"} for field_name in _CLAIM_FIELDS},
                "required": list(_CLAIM_FIELDS),
                "additionalProperties": False,
            },
        }
    },
    "required": ["facts"],
    "additionalProperties": False,
}


# LLM 출력


def _claims_from(output: StructuredOutput) -> tuple[FactClaim, ...]:
    """구조화 출력을 사실 목록으로 바꾼다. 스키마와 다르면 기본값을 채우지 않고 출력 전체를 형식
    실패로 알린다(COMMON §1). 요구 추출과 같은 이유로 CLI의 스키마 확인 뒤에도 여기서 본다(ADR-030).

    실패 이유에는 모델이 쓴 글을 넣지 않는다(LlmCallError의 약속). 몇 번째 항목인지만 가리킨다."""
    items = output.get("facts")
    if not isinstance(items, list):
        raise MalformedLlmOutputError("사실 초안 출력에 facts 목록이 없다")
    return tuple(_claim_from(number, item) for number, item in enumerate(items, start=1))


def _claim_from(number: int, item: object) -> FactClaim:
    if not isinstance(item, dict) or not _has_text_fields(item):
        raise MalformedLlmOutputError(
            f"사실 초안 출력의 {number}번째 항목에 문자열 {' · '.join(_CLAIM_FIELDS)}가 없다"
        )
    return FactClaim(item["id"], item["text"], item["source_quote"])


def _has_text_fields(item: dict[Any, Any]) -> bool:
    return all(isinstance(item.get(field_name), str) for field_name in _CLAIM_FIELDS)


def draft_facts(adapter: LlmAdapter, fact_bank_text: str) -> FactDraft:
    """LLM을 한 번 불러 사실을 받고 근거 검사로 가른다.

    LLM 호출이 실패하면 LlmCallError를 낸다. 출력 형식이 깨졌거나, 남긴 사실이 사실 그래프 규칙
    (id 모양 · 빈 문장 · 겹치지 않는 id)을 어기면 MalformedLlmOutputError다.
    """
    request = LlmRequest(
        purpose=FACT_DRAFT_PURPOSE,
        system_prompt=SYSTEM_PROMPT,
        user_input=fact_bank_text,
        output_schema=OUTPUT_SCHEMA,
    )
    claims = _claims_from(adapter.run(request))
    try:
        return check_fact_evidence(claims, fact_bank_text)
    except InvalidFactsError as error:
        # 규칙을 어긴 값(모델이 쓴 id)은 원인 사슬에만 남긴다.
        raise MalformedLlmOutputError(
            "사실 초안 출력이 사실 그래프 규칙(id 모양 · 빈 문장 · 겹치지 않는 id)을 어겼다"
        ) from error


# 파일 쓰기


def write_fact_draft(graph: FactGraph, facts_path: Path) -> None:
    """초안을 사실 그래프 파일(UTF-8 YAML)로 새로 쓴다. 폴더가 없으면 만든다.

    파일이 이미 있으면 FileExistsError를 내고 건드리지 않는다. 있는지 보고 쓰는 사이에 다른 곳이
    만들어도 덮어쓰지 않도록 새 파일로만 연다.
    """
    facts_path.parent.mkdir(parents=True, exist_ok=True)
    with facts_path.open("x", encoding="utf-8") as facts_file:
        facts_file.write(DRAFT_HEADER + facts_yaml_text(graph))
