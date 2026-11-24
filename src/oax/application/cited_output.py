"""LLM이 낸 문장 목록 읽기(ADR-018 · ADR-048): 제안서 · 커스텀 질문 답변이 같은 모양을 쓴다.

모양이 깨지면 기본값을 채우지 않고 형식 실패(MalformedLlmOutputError)로 알린다(COMMON §1). 문장
규칙(인용 · 경력 말)은 `oax.domain.cited_text`가 판정한다.
"""

from typing import Any

from oax.domain.cited_text import CitedSentence, SentenceKind
from oax.infrastructure.llm.adapter import MalformedLlmOutputError

SENTENCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "kind": {"type": "string", "enum": [kind.value for kind in SentenceKind]},
        "fact_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["text", "kind", "fact_ids"],
    "additionalProperties": False,
}

SENTENCE_RULES = (
    "- kind: 지원자의 지난 경력 · 경험을 말하는 문장은 claim, 그 밖(인사 · 공고 이해 · 계획 · "
    "가능 여부)은 general.",
    "- fact_ids: claim이면 그 문장의 근거인 [경력 사실]의 id를 적는다. [경력 사실]에 없는 경력은 "
    "쓰지 않는다. general은 보통 빈 목록이다.",
)


def cited_sentences_from(items: object, where: str) -> tuple[CitedSentence, ...]:
    """`[{text, kind, fact_ids}, ...]`를 문장들로. where는 오류 문구에서 자리를 가리키는 말이다."""
    if not isinstance(items, list):
        raise MalformedLlmOutputError(f"{where}에 sentences 목록이 없다")
    sentences = []
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("text"), str)
            or not isinstance(item.get("fact_ids"), list)
            or not all(isinstance(fact_id, str) for fact_id in item["fact_ids"])
        ):
            raise MalformedLlmOutputError(f"{where}에 깨진 문장이 있다")
        try:
            kind = SentenceKind(item.get("kind"))
        except ValueError as error:
            raise MalformedLlmOutputError(f"{where}에 정해지지 않은 kind가 있다") from error
        sentences.append(CitedSentence(item["text"], kind, tuple(item["fact_ids"])))
    return tuple(sentences)
