"""실제 claude CLI를 부르는 어댑터(설계 D11·ADR-014, S3·S9).

- 수정하지 않은 공식 CLI를 하위 프로세스로 부른다. 셸을 거치지 않고, 신뢰할 수 없는 입력은
  stdin으로만 넘긴다(COMMON §2·§3).
- 격리 옵션을 모두 켜고, 호출마다 새로 만든 빈 임시 폴더에서 실행한다. 그 폴더에는 프로젝트
  설정·CLAUDE.md가 없다. 실제로 섞이지 않는지는 사람이 `scripts/check_llm_isolation.sh`로 확인한다.
- 180초 안에 끝나지 않거나 CLI가 실패하면 다시 부르지 않는다. 형식 실패만 1회 다시 부른다.
- CLI를 실행할 때마다 `llm_runs`에 한 건 남긴다. 다시 부른 것도 따로 남겨 구독 사용량을 그대로 센다.
- 하위 프로세스에는 부모 환경에서 구독 밖 인증 · 경로 변수만 뺀 사본을 넘긴다(ADR-024). 셸에
  API 키가 남아 있어도 구독으로만 부른다(ADR-002).
"""

import json
import os
import subprocess
import tempfile
import time
from collections.abc import Mapping

from oax.infrastructure.db.models import LlmRun
from oax.infrastructure.llm.adapter import (
    LlmCallError,
    LlmRequest,
    LlmTimeoutError,
    LlmUnavailableError,
    MalformedLlmOutputError,
    StructuredOutput,
)
from oax.infrastructure.llm.claude_reply import ClaudeReply
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.settings import LlmEffort

CLAUDE_EXECUTABLE = "claude"
"""PATH에서 찾는 공식 CLI 이름."""

CALL_TIMEOUT_SECONDS = 180.0
"""CLI 호출 한 번의 시간 상한(D11·S3). 넘으면 프로세스를 끝내고 실패로 기록한다."""

SUBSCRIPTION_BYPASS_VARIABLES = frozenset(
    {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"}
)
"""있으면 claude가 구독 로그인 대신 종량제 API 키 · 토큰이나 다른 엔드포인트를 쓰게 하는 환경
변수(ADR-024). 하위 프로세스에 넘기지 않는다."""


class ClaudeCliAdapter:
    def __init__(
        self,
        model: str,
        effort: LlmEffort,
        run_log: LlmRunLog,
        *,
        timeout_seconds: float = CALL_TIMEOUT_SECONDS,
        purpose_models: Mapping[str, str] | None = None,
    ) -> None:
        self._model = model
        self._purpose_models = dict(purpose_models or {})
        self._effort = effort
        self._run_log = run_log
        self._timeout_seconds = timeout_seconds

    def run(self, request: LlmRequest) -> StructuredOutput:
        try:
            return self._attempt(request)
        except MalformedLlmOutputError:
            # D11: 형식 실패만 1회 다시 부른다. 두 번째 실패는 그대로 부른 쪽에 알린다.
            return self._attempt(request)

    def model_for(self, request: LlmRequest) -> str:
        """이 요청에 쓸 모델. 초안 단계만 다른 모델을 둘 수 있다(ADR-128). 쉬는 시각도 모델마다
        따로다(ADR-109)."""
        return self._purpose_models.get(request.purpose, self._model)

    def _attempt(self, request: LlmRequest) -> StructuredOutput:
        """CLI를 한 번 실행한다. 성공이든 실패든 llm_runs에 한 건 남긴다."""
        started_at = time.monotonic()
        reply: ClaudeReply | None = None
        try:
            reply = self._run_cli(request)
            output = reply.structured_output()
        except LlmCallError:
            self._record(request, started_at, reply, is_successful=False)
            raise
        self._record(request, started_at, reply, is_successful=True)
        return output

    def _run_cli(self, request: LlmRequest) -> ClaudeReply:
        with tempfile.TemporaryDirectory(prefix="oax-claude-") as empty_workdir:
            try:
                completed = subprocess.run(
                    self._command(request),
                    input=request.user_input,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=empty_workdir,
                    env=_subscription_only_environment(),
                    timeout=self._timeout_seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired as error:
                raise LlmTimeoutError(
                    f"claude 호출이 {self._timeout_seconds:g}초 안에 끝나지 않았다"
                ) from error
            except OSError as error:
                raise LlmUnavailableError(
                    f"claude를 실행할 수 없다(PATH에 {CLAUDE_EXECUTABLE}가 있는지 확인): {error}"
                ) from error
        return ClaudeReply.from_process(completed)

    def _command(self, request: LlmRequest) -> list[str]:
        """D11의 명령. 인자에는 코드가 정한 값만 들어가고 입력(공고 본문)은 들어가지 않는다."""
        return [
            CLAUDE_EXECUTABLE,
            "-p",
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(request.output_schema, ensure_ascii=False),
            # 도구를 모두 끈다. 입력에 주입이 들어 있어도 아무것도 실행되지 않는다.
            "--tools",
            "",
            # --mcp-config로 준 MCP 서버만 쓴다. 주지 않으므로 MCP가 없다.
            "--strict-mcp-config",
            # 사용자 설정(~/.claude의 훅·플러그인)을 읽지 않는다. 실행 폴더가 비어 있어
            # project 설정도 없다.
            "--setting-sources",
            "project",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--system-prompt",
            request.system_prompt,
            "--model",
            self.model_for(request),
            "--effort",
            self._effort,
        ]

    def _record(
        self,
        request: LlmRequest,
        started_at: float,
        reply: ClaudeReply | None,
        *,
        is_successful: bool,
    ) -> None:
        estimated_cost_usd = None
        if reply is not None:
            estimated_cost_usd = reply.estimated_cost_usd
        self._run_log.record(
            LlmRun(
                purpose=request.purpose,
                model=self.model_for(request),
                estimated_cost_usd=estimated_cost_usd,
                latency_ms=round((time.monotonic() - started_at) * 1000),
                is_successful=is_successful,
            )
        )


def _subscription_only_environment() -> dict[str, str]:
    """부모 환경의 사본에서 SUBSCRIPTION_BYPASS_VARIABLES만 뺀다. 부모 환경은 바꾸지 않는다.
    PATH · HOME 같은 나머지는 그대로 두어 CLI가 구독 로그인 정보를 찾게 한다(ADR-024)."""
    return {
        name: value
        for name, value in os.environ.items()
        if name not in SUBSCRIPTION_BYPASS_VARIABLES
    }
