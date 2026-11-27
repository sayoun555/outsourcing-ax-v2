"""끝난 claude 프로세스 한 번의 결과를 읽는다(COMMON §2: `structured_output`이 없으면 실패).

`claude -p --output-format json`은 stdout에 결과 객체 하나를 쓴다. 이 모듈은 그 객체에서
구조화 출력과 비용 추정(`total_cost_usd`)을 꺼내고, 실패를 두 가지로 나눈다.

- 호출 실패(LlmCallError): 종료 코드가 0이 아니다. CLI가 이미 실패를 알렸으니 다시 부르지 않는다.
- 형식 실패(MalformedLlmOutputError): 종료 코드는 0인데 stdout이 JSON 객체가 아니거나
  `structured_output` 객체가 없다. D11에 따라 어댑터가 1회만 다시 부른다.

구조화 출력이 스키마에 맞는지는 CLI가 `--json-schema`로 이미 확인했으므로 여기서 다시 보지 않는다.
"""

import json
import subprocess
from dataclasses import dataclass
from typing import Any, Self

from oax.domain.text import mask_contacts
from oax.infrastructure.llm.adapter import (
    LlmCallError,
    LlmUnavailableError,
    MalformedLlmOutputError,
    StructuredOutput,
    looks_unavailable,
)

FAILURE_DETAIL_LIMIT = 200
"""실패 이유에 붙이는 CLI 오류 문구의 최대 글자 수. 이유는 공고의 FAILED 기록에 들어간다."""


@dataclass(frozen=True)
class ClaudeReply:
    exit_code: int
    envelope: dict[str, Any] | None
    """stdout을 JSON으로 읽은 결과 객체. stdout이 JSON 객체가 아니면 None이고, 그때
    structured_output()이 형식 실패를 낸다."""
    stderr: str

    @classmethod
    def from_process(cls, completed: subprocess.CompletedProcess[str]) -> Self:
        return cls(completed.returncode, _parse_envelope(completed.stdout), completed.stderr)

    @property
    def estimated_cost_usd(self) -> float | None:
        """CLI가 알려 준 API 환산 비용 추정(COMMON §4). 결과 객체에 숫자로 없으면 모른다(None)."""
        if self.envelope is None:
            return None
        cost = self.envelope.get("total_cost_usd")
        if isinstance(cost, bool) or not isinstance(cost, int | float):
            return None
        return float(cost)

    def structured_output(self) -> StructuredOutput:
        """구조화 출력을 돌려준다. 없으면 기본값을 채우지 않고 실패를 낸다(COMMON §1)."""
        # 한도 문구는 종료 코드 0 + `is_error: true`로 오기도 한다. 형식 실패로 보면 한 번 더
        # 부르고 다른 AI로 넘기지도 못한다(ADR-109).
        if self.exit_code != 0 or self._cli_error_message() is not None:
            detail = self._failure_detail()
            failure = LlmUnavailableError if looks_unavailable(detail) else LlmCallError
            raise failure(f"claude가 종료 코드 {self.exit_code}로 끝났다: {detail}")
        if self.envelope is None:
            raise MalformedLlmOutputError("claude 출력이 JSON 객체가 아니다")
        output = self.envelope.get("structured_output")
        if not isinstance(output, dict):
            raise MalformedLlmOutputError("claude 출력에 structured_output 객체가 없다")
        return output

    def _failure_detail(self) -> str:
        """종료 코드가 0이 아닐 때의 원인. CLI의 오류 문구나 stderr 마지막 줄만 쓴다. 모델이 쓴 답은
        공고 본문의 연락처를 옮겨 적었을 수 있어 넣지 않는다(S9)."""
        cli_error_message = self._cli_error_message()
        if cli_error_message is not None:
            return _shortened(cli_error_message)
        stderr_lines = self.stderr.strip().splitlines()
        if stderr_lines:
            return _shortened(stderr_lines[-1])
        return "오류 문구 없음"

    def _cli_error_message(self) -> str | None:
        """CLI가 오류(`is_error: true`)를 알렸을 때 `result`에 담은 오류 문구."""
        if self.envelope is None or self.envelope.get("is_error") is not True:
            return None
        message = self.envelope.get("result")
        if not isinstance(message, str) or not message.strip():
            return None
        return message


def _parse_envelope(stdout: str) -> dict[str, Any] | None:
    """stdout을 결과 객체로 읽는다. JSON 객체가 아니면 None이다. 실패를 숨기는 것이 아니라
    structured_output()이 형식 실패로, 비용 추정이 "모름"으로 바꾼다."""
    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _shortened(text: str) -> str:
    # CLI 오류 문구에 모델 글이 섞일 수 있어 연락처는 가린다(S9, ADR-071).
    stripped = mask_contacts(text.strip())
    if len(stripped) <= FAILURE_DETAIL_LIMIT:
        return stripped
    return stripped[:FAILURE_DETAIL_LIMIT] + "…"
