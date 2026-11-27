"""GPT 구독(Codex CLI `codex exec`, ChatGPT 로그인)을 부르는 어댑터(ADR-109).

- 사용자: "안티그래비티 토큰 다 쓰면 지피티로 넘어가고". 종량제 API 키가 아니라 ChatGPT 구독
  로그인(`codex login --device-auth`)으로만 부른다. OPENAI_API_KEY · CODEX_API_KEY 같은 변수는
  하위 프로세스에 넘기지 않는다(넘기는 변수를 골라 준다).
- 격리(2026-11-27 codex-cli 0.172.0):
  - 호출마다 새 CODEX_HOME에 로그인 파일 사본과 이 모듈이 정한 config.toml만 둔다. 사용자 설정 ·
    MCP · 플러그인 · 기억 · 대화 기록이 섞이지 않고, 호출이 끝나면 폴더째 지운다(공고 글이 남지
    않는다). `--strict-config`로 설정 키가 이 버전에 다 있는지 확인한다(모르는 키를 조용히 넘기지
    않는다).
  - 도구: 셸(`features.shell_tool`) · 웹 검색 · 브라우저 · 컴퓨터 사용 · 이미지 생성 · 앱 ·
    플러그인을 끄고, 샌드박스는 읽기 전용 · 승인은 never다. 그래도 도구 항목(명령 실행 · 파일
    변경 · MCP · 웹 검색)이 출력에 나오면 결과를 버리고 실패로 둔다.
  - 시스템 프롬프트 옵션이 없어 작업 지시와 입력을 경계 표시를 둔 한 메시지로 stdin에 보낸다
    (`bounded_prompt`).
- 구조화 출력은 `--output-schema`(파일)로 받고, 마지막 메시지(`-o`)를 JSON으로 읽는다.
- 시간 상한 · 재시도 · 기록은 다른 어댑터와 같다: 180초, 형식 실패만 1회 다시, 실행마다 `llm_runs`.
"""

import json
import os
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from oax.domain.text import mask_contacts
from oax.infrastructure.db.models import LlmRun
from oax.infrastructure.llm.adapter import (
    LlmCallError,
    LlmRequest,
    LlmTimeoutError,
    LlmUnavailableError,
    MalformedLlmOutputError,
    StructuredOutput,
    looks_unavailable,
)
from oax.infrastructure.llm.agy_cli import write_back_token
from oax.infrastructure.llm.bounded_prompt import bounded_prompt
from oax.infrastructure.llm.limits import retry_at_from
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.settings import GptEffort

CODEX_EXECUTABLE = "codex"
CALL_TIMEOUT_SECONDS = 180.0
LOGIN_HINT = "docker compose run --rm --no-deps -w /tmp oax codex login --device-auth"
FAILURE_DETAIL_LIMIT = 200

SESSION_CONFIG = """\
# oax가 호출마다 새로 만드는 설정(ADR-109). 도구를 모두 끄고 아무것도 남기지 않는다.
approval_policy = "never"
sandbox_mode = "read-only"
web_search = "disabled"
check_for_update_on_startup = false

[history]
persistence = "none"

[features]
shell_tool = false
apps = false
plugins = false
remote_plugin = false
browser_use = false
in_app_browser = false
computer_use = false
image_generation = false
multi_agent = false
tool_suggest = false
skill_search = false
sleep_tool = false
goals = false
memories = false
hooks = false
"""

FORBIDDEN_ITEM_TYPES = frozenset(
    {"command_execution", "file_change", "mcp_tool_call", "web_search", "collab_tool_call"}
)
"""출력에 나오면 격리가 깨진 것이다. 결과를 쓰지 않는다."""

PASSED_VARIABLES = (
    "PATH",
    "LANG",
    "LC_ALL",
    "TZ",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)
"""하위 프로세스에 넘기는 변수는 이것뿐이다. 앱의 비밀(OAX_*) · 종량제 키는 넘기지 않는다."""


class CodexCliAdapter:
    def __init__(
        self,
        model: str,
        effort: GptEffort,
        auth_path: Path,
        run_log: LlmRunLog,
        *,
        timeout_seconds: float = CALL_TIMEOUT_SECONDS,
        executable: str = CODEX_EXECUTABLE,
    ) -> None:
        self._model = model
        self._effort = effort
        self._auth_path = auth_path
        self._run_log = run_log
        self._timeout_seconds = timeout_seconds
        self._executable = executable

    def run(self, request: LlmRequest) -> StructuredOutput:
        try:
            return self._attempt(request)
        except MalformedLlmOutputError:
            # D11: 형식 실패만 1회 다시 부른다.
            return self._attempt(request)

    def model_for(self, request: LlmRequest) -> str:
        return self._model

    def _attempt(self, request: LlmRequest) -> StructuredOutput:
        started_at = time.monotonic()
        try:
            output = self._run_cli(request)
        except LlmCallError:
            self._record(request, started_at, is_successful=False)
            raise
        self._record(request, started_at, is_successful=True)
        return output

    def _run_cli(self, request: LlmRequest) -> StructuredOutput:
        if not self._auth_path.is_file():
            raise LlmUnavailableError(f"GPT(codex) 로그인이 없다. 한 번 로그인한다: {LOGIN_HINT}")
        original_auth = self._auth_path.read_bytes()
        with (
            tempfile.TemporaryDirectory(prefix="oax-codex-home-") as home_dir,
            tempfile.TemporaryDirectory(prefix="oax-codex-") as empty_workdir,
        ):
            home = Path(home_dir)
            auth_copy = prepare_codex_home(home, original_auth)
            schema_file = home / "output-schema.json"
            schema_file.write_text(json.dumps(request.output_schema), encoding="utf-8")
            last_message = home / "last-message.json"
            try:
                completed = subprocess.run(
                    self._command(schema_file, last_message),
                    input=bounded_prompt(request),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=empty_workdir,
                    env=codex_environment(home),
                    timeout=self._timeout_seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired as error:
                raise LlmTimeoutError(
                    f"GPT(codex) 호출이 {self._timeout_seconds:g}초 안에 끝나지 않았다"
                ) from error
            except OSError as error:
                raise LlmUnavailableError(
                    f"codex를 실행할 수 없다(PATH에 {self._executable}가 있는지 확인): {error}"
                ) from error
            finally:
                write_back_token(auth_copy, self._auth_path, original_auth)
            final_message = (
                last_message.read_text(encoding="utf-8", errors="replace")
                if last_message.is_file()
                else None
            )
        return codex_output_from(completed, final_message)

    def _command(self, schema_file: Path, last_message: Path) -> list[str]:
        """인자에는 코드가 정한 값만 들어간다. 작업 지시 · 입력은 stdin(`-`)으로 간다."""
        return [
            self._executable,
            "exec",
            "--json",
            "--color",
            "never",
            "--strict-config",
            "--skip-git-repo-check",
            "--ephemeral",
            "--ignore-rules",
            "--sandbox",
            "read-only",
            "--model",
            self._model,
            "-c",
            f'model_reasoning_effort="{self._effort}"',
            "--output-schema",
            str(schema_file),
            "--output-last-message",
            str(last_message),
            "-",
        ]

    def _record(self, request: LlmRequest, started_at: float, *, is_successful: bool) -> None:
        # 구독이라 금액이 없다. 비용 추정은 비워 둔다.
        self._run_log.record(
            LlmRun(
                purpose=request.purpose,
                model=self._model,
                estimated_cost_usd=None,
                latency_ms=round((time.monotonic() - started_at) * 1000),
                is_successful=is_successful,
            )
        )


def prepare_codex_home(home: Path, auth: bytes) -> Path:
    """새 CODEX_HOME에 로그인 파일 사본과 설정만 둔다. 사본 경로를 돌려준다."""
    auth_copy = home / "auth.json"
    auth_copy.write_bytes(auth)
    auth_copy.chmod(0o600)
    (home / "config.toml").write_text(SESSION_CONFIG, encoding="utf-8")
    return auth_copy


def codex_environment(home: Path) -> dict[str, str]:
    environment = {name: os.environ[name] for name in PASSED_VARIABLES if name in os.environ}
    environment["HOME"] = str(home)
    environment["CODEX_HOME"] = str(home)
    return environment


def codex_output_from(
    completed: subprocess.CompletedProcess[str], final_message: str | None
) -> StructuredOutput:
    """`--json` 이벤트와 마지막 메시지에서 구조화 출력을 꺼낸다. 실패 이유에 모델이 쓴 답은 넣지
    않는다(S9)."""
    events = _events(completed.stdout)
    used_tools = sorted(
        {
            item_type
            for event in events
            if isinstance(item := event.get("item"), dict)
            and (item_type := item.get("type")) in FORBIDDEN_ITEM_TYPES
        }
    )
    if used_tools:
        raise LlmCallError(
            f"GPT(codex)가 막아 둔 도구를 썼다({', '.join(used_tools)}). 결과를 버린다"
        )
    failure = _failure_message(events)
    if failure is None and completed.returncode != 0:
        lines = [line for line in completed.stderr.strip().splitlines() if line.strip()]
        failure = lines[-1] if lines else "오류 문구 없음"
    if failure is not None:
        message = f"codex가 실패했다(종료 코드 {completed.returncode}): {_shortened(failure)}"
        if looks_unavailable(failure):
            # 한도 문구는 길어("Upgrade to Pro (주소)... try again at ...") 잘리기 전에
            # 시각을 읽는다.
            raise LlmUnavailableError(message, retry_at=retry_at_from(failure, datetime.now(UTC)))
        raise LlmCallError(message)
    text = final_message if final_message and final_message.strip() else _last_agent_text(events)
    if not text:
        raise MalformedLlmOutputError("codex 출력에 마지막 메시지가 없다")
    try:
        output = json.loads(text)
    except json.JSONDecodeError as error:
        raise MalformedLlmOutputError("codex의 마지막 메시지가 JSON이 아니다") from error
    if not isinstance(output, dict):
        raise MalformedLlmOutputError("codex의 마지막 메시지가 JSON 객체가 아니다")
    return output


def _events(stdout: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _failure_message(events: list[dict[str, Any]]) -> str | None:
    """`turn.failed`의 오류가 있으면 그것, 없으면 None. 중간의 `error`("Reconnecting...")는 다시
    이어 성공할 수 있어 끝내 실패했을 때만 본다."""
    for event in reversed(events):
        if event.get("type") == "turn.failed":
            error = event.get("error")
            if isinstance(error, dict) and isinstance(error.get("message"), str):
                return error["message"]
            return "오류 문구 없음"
    return None


def _last_agent_text(events: list[dict[str, Any]]) -> str | None:
    for event in reversed(events):
        item = event.get("item")
        if (
            event.get("type") == "item.completed"
            and isinstance(item, dict)
            and item.get("type") == "agent_message"
            and isinstance(item.get("text"), str)
        ):
            return item["text"]
    return None


def _shortened(text: str) -> str:
    stripped = mask_contacts(text.strip())
    if len(stripped) <= FAILURE_DETAIL_LIMIT:
        return stripped
    return stripped[:FAILURE_DETAIL_LIMIT] + "…"
