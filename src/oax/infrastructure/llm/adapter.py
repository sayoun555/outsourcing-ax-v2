"""LLM 단계가 부르는 어댑터의 약속(COMMON §2: 어댑터 뒤에 두고 바꿔 끼울 수 있게 한다).

구현은 실제 claude CLI(`claude_cli.ClaudeCliAdapter`)와 시험용 가짜(`fake.FakeLlmAdapter`) 둘이다.
"""

from dataclasses import dataclass
from datetime import datetime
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


class LlmUnavailableError(LlmCallError):
    """AI를 지금 쓸 수 없다(사용 한도 · 속도 제한 · 로그인 풀림 · CLI 없음). 공고 탓이 아니다.
    파이프라인은 공고를 실패로 두지 않고 실행을 멈춘다. 다음 실행이 그 자리부터 이어서
    한다(ADR-096). 여러 AI를 차례로 쓸 때는 다음 AI로 넘어간다(ADR-109).

    `retry_at`은 어댑터가 긴 오류 문구에서 미리 읽어 둔 "다시 써도 되는 시각"이다(메시지는 200자로
    잘려 시각이 빠질 수 있다). 없으면 부른 쪽이 메시지에서 읽는다."""

    def __init__(self, message: str, *, retry_at: datetime | None = None) -> None:
        super().__init__(message)
        self.retry_at = retry_at


class LlmTimeoutError(LlmCallError):
    """호출이 시간 상한 안에 끝나지 않았다. 파이프라인은 그 공고를 이번 실행에서 건너뛰고
    다음에 다시 한다. 연달아 여러 번이면 실패로 둔다(ADR-096)."""


UNAVAILABLE_MARKERS = (
    "quota",
    "rate limit",
    "rate-limit",
    "ratelimit",
    "resource_exhausted",
    "resource exhausted",
    "too many requests",
    "429",
    "usage limit",
    "limit reached",
    "hit your limit",
    "session limit",
    "weekly limit",
    "out of extra usage",
    "overloaded",
    "529",
    "503",
    "service unavailable",
    "temporarily unavailable",
    "authentication required",
    "401 unauthorized",
    "refresh token",
    "unauthenticated",
    "not logged in",
    "please sign in",
    "sign in to",
    "login required",
    "credits",
)
"""CLI 오류 문구에 이것이 있으면 계정 · 서비스 쪽 문제(LlmUnavailableError)로 본다. 공고마다 다른
문제(입력이 너무 김 등)는 넣지 않는다. 넣으면 그 공고에서 처리가 계속 멈춘다."""


def looks_unavailable(message: str) -> bool:
    lowered = message.lower()
    return any(marker in lowered for marker in UNAVAILABLE_MARKERS)


class LlmAdapter(Protocol):
    def run(self, request: LlmRequest) -> StructuredOutput:
        """요청을 LLM에 보내고 구조화 출력을 돌려준다. 실패하면 LlmCallError를 낸다."""
        ...
