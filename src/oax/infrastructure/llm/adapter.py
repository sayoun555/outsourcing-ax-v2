"""LLM 단계가 부르는 어댑터의 약속(COMMON §2: 어댑터 뒤에 두고 바꿔 끼울 수 있게 한다).

구현은 실제 claude CLI(`claude_cli.ClaudeCliAdapter`)와 시험용 가짜(`fake.FakeLlmAdapter`) 둘이다.
"""

from dataclasses import dataclass
from typing import Any, Protocol

StructuredOutput = dict[str, Any]
"""LLM이 돌려준 구조화 출력(claude JSON 출력의 `structured_output`). 모양은 요청의 스키마가
정한다."""


@dataclass(frozen=True)
class LlmRequest:
    """LLM 호출 한 번의 요청."""

    purpose: str
    """무엇을 위한 호출인가(예: 요구 추출). `llm_runs.purpose`에 그대로 남는다."""
    system_prompt: str
    """작업별 지시. 코드가 정한 글이라 명령 인자로 넘긴다."""
    user_input: str
    """공고·첨부처럼 신뢰할 수 없는 입력(COMMON §3). stdin으로만 넘기고 명령 인자에 넣지 않는다."""
    output_schema: dict[str, Any]
    """구조화 출력의 JSON Schema. 최상위는 객체여야 한다."""

    def __post_init__(self) -> None:
        if not self.purpose.strip():
            raise ValueError("호출 목적이 비어 있다")
        if not self.system_prompt.strip():
            raise ValueError("작업별 지시(system prompt)가 비어 있다")
        if self.output_schema.get("type") != "object":
            raise ValueError(
                "구조화 출력 스키마의 최상위는 객체(type: object)여야 한다: "
                f"{self.output_schema.get('type')!r}"
            )


class LlmCallError(Exception):
    """LLM 호출이 실패했다. 메시지가 실패 이유이고, 부른 쪽이 그대로 기록한다(FAILED의 이유 등).

    메시지에는 입력(공고 본문)과 모델이 쓴 글을 넣지 않는다(S9: 고객 연락처가 기록에 남지 않게).
    """


class MalformedLlmOutputError(LlmCallError):
    """호출은 끝났지만 구조화 출력이 없거나 형식이 깨졌다. 어댑터가 1회만 다시 부른다(D11)."""


class LlmAdapter(Protocol):
    def run(self, request: LlmRequest) -> StructuredOutput:
        """요청을 LLM에 보내고 구조화 출력을 돌려준다. 실패하면 LlmCallError를 낸다."""
        ...
