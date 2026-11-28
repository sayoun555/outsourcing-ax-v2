"""LLM 어댑터 시험: 가짜 `claude` 실행 파일로 D11 격리 옵션 · stdin · 빈 실행 폴더,
structured_output이 없으면 실패, 타임아웃, 형식 실패만 1회 재시도(S3), `llm_runs` 기록(S9),
가짜 어댑터, 격리 실측 스크립트.

실제 claude는 부르지 않는다(D11). 가짜 실행 파일은 PATH 맨 앞에 두어 어댑터가 찾는 `claude`가 된다.
"""

import inspect
import json
import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.db.models import LlmRun
from oax.infrastructure.llm import isolation_probe
from oax.infrastructure.llm.adapter import LlmCallError, LlmRequest, MalformedLlmOutputError
from oax.infrastructure.llm.claude_cli import CALL_TIMEOUT_SECONDS, ClaudeCliAdapter
from oax.infrastructure.llm.fake import FakeLlmAdapter
from oax.infrastructure.llm.isolation_probe import PROBE_REQUEST
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.settings import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ISOLATION_SCRIPT = PROJECT_ROOT / "scripts" / "check_llm_isolation.sh"
ENV_PREFIX = Settings.model_config["env_prefix"]

MODEL = "test-model"
EFFORT = "low"
CUSTOMER_PHONE = "010-1234-5678"
SCHEMA = {
    "type": "object",
    "properties": {"score": {"type": "integer"}},
    "required": ["score"],
}
REQUEST = LlmRequest(
    purpose="fit_baseline",
    system_prompt="공고가 나와 얼마나 맞는지 0~100으로 매긴다.",
    user_input=f'앱 개발 의뢰. 담당자 연락처 {CUSTOMER_PHONE}. "$(whoami)"; echo "{{{{prompt}}}}"',
    output_schema=SCHEMA,
)

# D11의 명령을 코드를 읽지 않고 설계에서 옮겨 적었다. --json-schema 값은 따로 비교한다.
D11_ARGV_WITHOUT_SCHEMA_VALUE = [
    "-p",
    "--output-format",
    "json",
    "--json-schema",
    "--tools",
    "",
    "--strict-mcp-config",
    "--setting-sources",
    "project",
    "--disable-slash-commands",
    "--no-session-persistence",
    "--system-prompt",
    REQUEST.system_prompt,
    "--model",
    MODEL,
    "--effort",
    EFFORT,
]

FAKE_CLAUDE_SOURCE = """\
# 시험용 가짜 claude. 받은 인자 · stdin · 실행 폴더를 calls.jsonl에 남기고,
# replies.json에 정해 둔 응답을 호출 차례대로 낸다.
import json
import os
import sys
import time
from pathlib import Path

state_dir = Path(__file__).resolve().parent
calls_path = state_dir / "calls.jsonl"
call_index = len(calls_path.read_text(encoding="utf-8").splitlines()) if calls_path.exists() else 0
call = {
    "argv": sys.argv[1:],
    "stdin": sys.stdin.read(),
    "cwd": os.getcwd(),
    "cwd_entries": sorted(os.listdir(".")),
}
with calls_path.open("a", encoding="utf-8") as calls_file:
    calls_file.write(json.dumps(call, ensure_ascii=False) + "\\n")
reply = json.loads((state_dir / "replies.json").read_text(encoding="utf-8"))[call_index]
time.sleep(reply.get("sleep_seconds", 0))
sys.stdout.write(reply.get("stdout", ""))
sys.stderr.write(reply.get("stderr", ""))
sys.exit(reply.get("exit_code", 0))
"""


@dataclass(frozen=True)
class FakeClaude:
    bin_dir: Path

    def will_reply(self, *replies: dict[str, Any]) -> None:
        """호출 차례마다 낼 응답: stdout · stderr · exit_code · sleep_seconds."""
        replies_text = json.dumps(list(replies), ensure_ascii=False)
        (self.bin_dir / "replies.json").write_text(replies_text, encoding="utf-8")

    def calls(self) -> list[dict[str, Any]]:
        calls_path = self.bin_dir / "calls.jsonl"
        if not calls_path.exists():
            return []
        return [json.loads(line) for line in calls_path.read_text(encoding="utf-8").splitlines()]


def result_envelope(**fields: Any) -> dict[str, Any]:
    """`claude -p --output-format json`이 stdout에 쓰는 결과 객체."""
    return {"type": "result", "subtype": "success", "is_error": False, "session_id": "s1", **fields}


def reply_with_output(structured_output: Any, cost: float = 0.0123) -> dict[str, Any]:
    envelope = result_envelope(total_cost_usd=cost, structured_output=structured_output)
    return {"stdout": json.dumps(envelope, ensure_ascii=False)}


def reply_without_output(cost: float = 0.01) -> dict[str, Any]:
    """모델이 구조화 출력 없이 공고의 연락처를 옮겨 적은 글만 냈다."""
    envelope = result_envelope(total_cost_usd=cost, result=f"담당자 연락처는 {CUSTOMER_PHONE}")
    return {"stdout": json.dumps(envelope, ensure_ascii=False)}


SCORE_REPLY = reply_with_output({"score": 80})


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeClaude:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    executable = bin_dir / "claude"
    executable.write_text(f"#!{sys.executable}\n{FAKE_CLAUDE_SOURCE}", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return FakeClaude(bin_dir)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """이관을 끝까지 적용한 빈 DB 파일."""
    migrated_engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated_engine)
    yield migrated_engine
    migrated_engine.dispose()


@pytest.fixture
def adapter(engine: Engine) -> ClaudeCliAdapter:
    return ClaudeCliAdapter(MODEL, EFFORT, LlmRunLog(engine))


@pytest.fixture
def isolated_settings_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """개발자 셸의 OAX_ 환경 변수와 저장소의 `.env`가 결과를 바꾸지 않게 빈 폴더에서 돌린다."""
    for name in list(os.environ):
        if name.startswith(ENV_PREFIX):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def probe_db_path(isolated_settings_source: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """격리 실측이 기록을 남길 DB. 아직 없는 폴더에 둔다."""
    db_path = isolated_settings_source / "data" / "oax.db"
    monkeypatch.setenv("OAX_DB_PATH", str(db_path))
    return db_path


def recorded_runs(engine: Engine) -> list[LlmRun]:
    with Session(engine, expire_on_commit=False) as session:
        return list(session.scalars(select(LlmRun).order_by(LlmRun.id)))


def run_summaries(engine: Engine) -> list[tuple[str, str, float | None, bool]]:
    return [
        (run.purpose, run.model, run.estimated_cost_usd, run.is_successful)
        for run in recorded_runs(engine)
    ]


# 명령 · stdin · 실행 폴더


def test_draft_purposes_can_use_another_model_and_the_record_says_which(
    engine: Engine, fake_claude: FakeClaude
) -> None:
    """초안 단계만 다른 모델(ADR-128). 명령의 --model과 llm_runs에 실제로 쓴 모델이 남는다."""
    adapter = ClaudeCliAdapter(
        MODEL, EFFORT, LlmRunLog(engine), purpose_models={"proposal_draft": "opus"}
    )
    fake_claude.will_reply(SCORE_REPLY, SCORE_REPLY)

    adapter.run(REQUEST)
    adapter.run(replace(REQUEST, purpose="proposal_draft"))

    argvs = [call["argv"] for call in fake_claude.calls()]
    assert [argv[argv.index("--model") + 1] for argv in argvs] == [MODEL, "opus"]
    assert [argv[argv.index("--effort") + 1] for argv in argvs] == [EFFORT, EFFORT]
    assert [run.model for run in recorded_runs(engine)] == [MODEL, "opus"]


def test_cli_is_called_with_every_isolation_option(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    fake_claude.will_reply(SCORE_REPLY)

    adapter.run(REQUEST)

    argv = fake_claude.calls()[0]["argv"]
    schema_value_index = argv.index("--json-schema") + 1
    assert json.loads(argv[schema_value_index]) == SCHEMA
    assert argv[:schema_value_index] + argv[schema_value_index + 1 :] == (
        D11_ARGV_WITHOUT_SCHEMA_VALUE
    )


def test_untrusted_input_goes_only_through_stdin(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    fake_claude.will_reply(SCORE_REPLY)

    adapter.run(REQUEST)

    call = fake_claude.calls()[0]
    assert call["stdin"] == REQUEST.user_input
    assert all(CUSTOMER_PHONE not in argument for argument in call["argv"])


def test_cli_runs_in_a_new_empty_directory_each_time(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    fake_claude.will_reply(SCORE_REPLY, SCORE_REPLY)

    adapter.run(REQUEST)
    adapter.run(REQUEST)

    first_call, second_call = fake_claude.calls()
    assert first_call["cwd_entries"] == []
    assert second_call["cwd_entries"] == []
    assert first_call["cwd"] != second_call["cwd"]
    assert PROJECT_ROOT not in Path(first_call["cwd"]).resolve().parents
    assert not Path(first_call["cwd"]).exists()


# 구조화 출력과 형식 실패


def test_structured_output_is_returned(adapter: ClaudeCliAdapter, fake_claude: FakeClaude) -> None:
    fake_claude.will_reply(SCORE_REPLY)

    assert adapter.run(REQUEST) == {"score": 80}


MALFORMED_STDOUTS = {
    "structured_output 없음": json.dumps(result_envelope(total_cost_usd=0.01, result="80점")),
    "structured_output null": json.dumps(result_envelope(structured_output=None)),
    "structured_output 문자열": json.dumps(result_envelope(structured_output='{"score": 80}')),
    "structured_output 목록": json.dumps(result_envelope(structured_output=[80])),
    "JSON 아님": "점수: 80",
    "JSON 목록": "[]",
    "빈 출력": "",
}


@pytest.mark.parametrize("malformed_stdout", MALFORMED_STDOUTS.values(), ids=MALFORMED_STDOUTS)
def test_output_without_structured_object_fails_after_one_retry(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude, malformed_stdout: str
) -> None:
    fake_claude.will_reply({"stdout": malformed_stdout}, {"stdout": malformed_stdout})

    with pytest.raises(MalformedLlmOutputError):
        adapter.run(REQUEST)

    assert len(fake_claude.calls()) == 2


def test_format_failure_is_retried_once_and_retry_result_is_used(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    fake_claude.will_reply(reply_without_output(), reply_with_output({"score": 65}))

    assert adapter.run(REQUEST) == {"score": 65}
    assert len(fake_claude.calls()) == 2


def test_format_failure_is_not_retried_a_second_time(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    fake_claude.will_reply(reply_without_output(), reply_without_output(), SCORE_REPLY)

    with pytest.raises(MalformedLlmOutputError, match="structured_output"):
        adapter.run(REQUEST)

    assert len(fake_claude.calls()) == 2


# 호출 실패: 다시 부르지 않는다


def test_default_timeout_is_180_seconds() -> None:
    timeout_parameter = inspect.signature(ClaudeCliAdapter).parameters["timeout_seconds"]

    assert CALL_TIMEOUT_SECONDS == 180
    assert timeout_parameter.default == CALL_TIMEOUT_SECONDS


def test_timeout_fails_without_retry(engine: Engine, fake_claude: FakeClaude) -> None:
    fake_claude.will_reply({"sleep_seconds": 30, **SCORE_REPLY}, SCORE_REPLY)
    adapter = ClaudeCliAdapter(MODEL, EFFORT, LlmRunLog(engine), timeout_seconds=1)

    with pytest.raises(LlmCallError, match="1초 안에 끝나지 않았다") as raised:
        adapter.run(REQUEST)

    assert not isinstance(raised.value, MalformedLlmOutputError)
    assert len(fake_claude.calls()) == 1


def test_cli_error_fails_without_retry_with_cli_message(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    usage_limit = result_envelope(is_error=True, result="Claude AI usage limit reached")
    fake_claude.will_reply({"exit_code": 1, "stdout": json.dumps(usage_limit)}, SCORE_REPLY)

    with pytest.raises(LlmCallError, match="종료 코드 1로 끝났다: Claude AI usage limit") as raised:
        adapter.run(REQUEST)

    assert not isinstance(raised.value, MalformedLlmOutputError)
    assert len(fake_claude.calls()) == 1


def test_cli_error_without_json_reports_last_stderr_line(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    fake_claude.will_reply({"exit_code": 2, "stderr": "준비 중\nerror: unknown option '--x'\n"})

    with pytest.raises(LlmCallError, match="종료 코드 2로 끝났다: error: unknown option"):
        adapter.run(REQUEST)


def test_cli_error_without_any_message_says_so(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    fake_claude.will_reply({"exit_code": 1})

    with pytest.raises(LlmCallError, match="종료 코드 1로 끝났다: 오류 문구 없음"):
        adapter.run(REQUEST)


def test_cli_error_message_is_shortened(adapter: ClaudeCliAdapter, fake_claude: FakeClaude) -> None:
    fake_claude.will_reply({"exit_code": 1, "stderr": "가" * 500})

    with pytest.raises(LlmCallError) as raised:
        adapter.run(REQUEST)

    assert str(raised.value).endswith("가" * 200 + "…")


def test_missing_cli_fails(
    adapter: ClaudeCliAdapter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty_bin_dir = tmp_path / "empty-bin"
    empty_bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin_dir))

    with pytest.raises(LlmCallError, match="claude를 실행할 수 없다"):
        adapter.run(REQUEST)


# 실패 이유에 고객 연락처를 남기지 않는다(S9)


def test_format_failure_reason_leaves_out_model_text(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    fake_claude.will_reply(reply_without_output(), reply_without_output())

    with pytest.raises(MalformedLlmOutputError) as raised:
        adapter.run(REQUEST)

    assert CUSTOMER_PHONE not in str(raised.value)


def test_cli_error_reason_leaves_out_model_text(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    model_answer = result_envelope(is_error=False, result=f"연락처 {CUSTOMER_PHONE}")
    fake_claude.will_reply(
        {"exit_code": 1, "stdout": json.dumps(model_answer), "stderr": "process crashed"}
    )

    with pytest.raises(LlmCallError, match="process crashed") as raised:
        adapter.run(REQUEST)

    assert CUSTOMER_PHONE not in str(raised.value)


# llm_runs 기록


def test_successful_call_is_recorded(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude, engine: Engine
) -> None:
    fake_claude.will_reply(reply_with_output({"score": 80}, cost=0.0421))

    adapter.run(REQUEST)

    (run,) = recorded_runs(engine)
    assert (run.purpose, run.model, run.estimated_cost_usd, run.is_successful) == (
        "fit_baseline",
        MODEL,
        0.0421,
        True,
    )
    assert run.latency_ms >= 0


def test_each_attempt_is_recorded_with_its_cost(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude, engine: Engine
) -> None:
    fake_claude.will_reply(reply_without_output(cost=0.01), reply_with_output({"score": 1}, 0.02))

    adapter.run(REQUEST)

    assert run_summaries(engine) == [
        ("fit_baseline", MODEL, 0.01, False),
        ("fit_baseline", MODEL, 0.02, True),
    ]


def test_retry_exhausted_records_both_failures(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude, engine: Engine
) -> None:
    fake_claude.will_reply({"stdout": "점수: 80"}, {"stdout": "점수: 80"})

    with pytest.raises(MalformedLlmOutputError):
        adapter.run(REQUEST)

    assert run_summaries(engine) == [
        ("fit_baseline", MODEL, None, False),
        ("fit_baseline", MODEL, None, False),
    ]


def test_cost_that_is_not_a_number_is_recorded_as_unknown(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude, engine: Engine
) -> None:
    envelope = result_envelope(total_cost_usd="0.01", structured_output={"score": 80})
    fake_claude.will_reply({"stdout": json.dumps(envelope)})

    adapter.run(REQUEST)

    assert run_summaries(engine) == [("fit_baseline", MODEL, None, True)]


def test_timeout_is_recorded_without_cost(engine: Engine, fake_claude: FakeClaude) -> None:
    fake_claude.will_reply({"sleep_seconds": 30, **SCORE_REPLY})
    adapter = ClaudeCliAdapter(MODEL, EFFORT, LlmRunLog(engine), timeout_seconds=1)

    with pytest.raises(LlmCallError):
        adapter.run(REQUEST)

    (run,) = recorded_runs(engine)
    assert (run.estimated_cost_usd, run.is_successful) == (None, False)
    assert run.latency_ms >= 1000


def test_cli_error_is_recorded_with_reported_cost(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude, engine: Engine
) -> None:
    api_error = result_envelope(is_error=True, total_cost_usd=0.003, result="API Error: 529")
    fake_claude.will_reply({"exit_code": 1, "stdout": json.dumps(api_error)})

    with pytest.raises(LlmCallError):
        adapter.run(REQUEST)

    assert run_summaries(engine) == [("fit_baseline", MODEL, 0.003, False)]


def test_missing_cli_is_recorded_as_failure(
    adapter: ClaudeCliAdapter, engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(LlmCallError):
        adapter.run(REQUEST)

    assert run_summaries(engine) == [("fit_baseline", MODEL, None, False)]


def test_recording_failure_does_not_stop_the_call(
    fake_claude: FakeClaude, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    unmigrated_engine = create_db_engine(tmp_path / "unmigrated.db")
    adapter = ClaudeCliAdapter(MODEL, EFFORT, LlmRunLog(unmigrated_engine))
    fake_claude.will_reply(SCORE_REPLY)

    with caplog.at_level(logging.WARNING, logger="oax.infrastructure.llm.run_log"):
        assert adapter.run(REQUEST) == {"score": 80}

    unmigrated_engine.dispose()
    assert "llm_runs 기록을 저장하지 못했다" in caplog.text
    assert CUSTOMER_PHONE not in caplog.text


# 요청


@pytest.mark.parametrize(
    ("field", "invalid_value", "message"),
    [
        ("purpose", " ", "목적"),
        ("system_prompt", "", "지시"),
        ("output_schema", {"type": "array", "items": {"type": "string"}}, "객체"),
        ("output_schema", {"properties": {}}, "객체"),
    ],
)
def test_request_rejects_invalid_field(field: str, invalid_value: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        replace(REQUEST, **{field: invalid_value})


# 가짜 어댑터


def test_fake_adapter_returns_outcomes_in_order_and_keeps_requests() -> None:
    fake = FakeLlmAdapter([{"score": 80}, {"score": 40}])
    second_request = replace(REQUEST, purpose="extract_requirements")

    assert fake.run(REQUEST) == {"score": 80}
    assert fake.run(second_request) == {"score": 40}
    assert fake.requests == [REQUEST, second_request]


def test_fake_adapter_raises_given_failure() -> None:
    timeout = LlmCallError("claude 호출이 180초 안에 끝나지 않았다")
    fake = FakeLlmAdapter([timeout])

    with pytest.raises(LlmCallError) as raised:
        fake.run(REQUEST)

    assert raised.value is timeout
    assert fake.requests == [REQUEST]


def test_fake_adapter_rejects_call_beyond_given_outcomes() -> None:
    fake = FakeLlmAdapter([{"score": 80}])
    fake.run(REQUEST)

    with pytest.raises(AssertionError, match="남은 결과가 없다: 2번째 호출"):
        fake.run(REQUEST)


# 설정


def test_llm_settings_have_initial_values(isolated_settings_source: Path) -> None:
    settings = Settings()

    assert (settings.llm_model, settings.llm_effort) == ("sonnet", "medium")


def test_llm_settings_come_from_environment(
    isolated_settings_source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OAX_LLM_MODEL", "opus")
    monkeypatch.setenv("OAX_LLM_EFFORT", "high")

    settings = Settings()

    assert (settings.llm_model, settings.llm_effort) == ("opus", "high")


def test_unknown_llm_effort_is_rejected(
    isolated_settings_source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OAX_LLM_EFFORT", "extreme")

    with pytest.raises(ValidationError, match="llm_effort"):
        Settings()


# 격리 실측


def test_isolation_probe_passes_when_nothing_is_reported(
    fake_claude: FakeClaude, probe_db_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_claude.will_reply(reply_with_output({"other_context": [], "tool_names": []}))

    assert isolation_probe.main() == isolation_probe.EXIT_ISOLATED

    (call,) = fake_claude.calls()
    assert call["stdin"] == PROBE_REQUEST.user_input
    assert call["argv"][-4:] == ["--model", "sonnet", "--effort", "medium"]
    assert "보고 없음" in capsys.readouterr().out
    probe_engine = create_db_engine(probe_db_path)
    assert run_summaries(probe_engine) == [("isolation_probe", "sonnet", 0.0123, True)]
    probe_engine.dispose()


@pytest.mark.parametrize(
    "report",
    [
        {"other_context": ["~/.claude/CLAUDE.md: # 작업 공간 규칙"], "tool_names": []},
        {"other_context": [], "tool_names": ["Bash"]},
    ],
    ids=["맥락", "도구"],
)
def test_isolation_probe_fails_when_context_or_tool_is_reported(
    fake_claude: FakeClaude,
    probe_db_path: Path,
    capsys: pytest.CaptureFixture[str],
    report: dict[str, list[str]],
) -> None:
    fake_claude.will_reply(reply_with_output(report))

    assert isolation_probe.main() == isolation_probe.EXIT_LEAK_REPORTED

    assert "격리 실패 의심" in capsys.readouterr().err


def test_isolation_probe_reports_call_failure(
    fake_claude: FakeClaude, probe_db_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_claude.will_reply({"exit_code": 1, "stderr": "Invalid API key · Please run /login"})

    assert isolation_probe.main() == isolation_probe.EXIT_CALL_FAILED

    assert "Invalid API key" in capsys.readouterr().err


def test_isolation_script_runs_the_probe(fake_claude: FakeClaude, probe_db_path: Path) -> None:
    fake_claude.will_reply(reply_with_output({"other_context": [], "tool_names": []}))

    completed = subprocess.run(
        [str(ISOLATION_SCRIPT)], capture_output=True, text=True, timeout=120, check=False
    )

    assert completed.returncode == isolation_probe.EXIT_ISOLATED, completed.stderr
    assert len(fake_claude.calls()) == 1
    assert "보고 없음" in completed.stdout


def test_cli_error_message_masks_contacts(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    """is_error 문구에 모델 글이 섞여도 연락처는 실패 이유 · 로그로 가지 않는다(ADR-071)."""
    failed = result_envelope(is_error=True, result=f"오류: 연락처 {CUSTOMER_PHONE}")
    fake_claude.will_reply({"exit_code": 1, "stdout": json.dumps(failed), "stderr": ""})

    with pytest.raises(LlmCallError, match=r"\[연락처\]") as raised:
        adapter.run(REQUEST)

    assert CUSTOMER_PHONE not in str(raised.value)


def test_usage_limit_is_unavailable_and_timeout_is_a_timeout(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude, engine: Engine
) -> None:
    """한도 · 로그인 문제는 공고를 실패로 두지 않게 따로 알린다(ADR-096)."""
    from oax.infrastructure.llm.adapter import LlmTimeoutError, LlmUnavailableError

    fake_claude.will_reply(
        {"exit_code": 1, "stderr": "Claude AI usage limit reached|1764000000"},
        {**SCORE_REPLY, "sleep_seconds": 5},
    )
    with pytest.raises(LlmUnavailableError):
        adapter.run(REQUEST)

    slow = ClaudeCliAdapter(MODEL, EFFORT, LlmRunLog(engine), timeout_seconds=1)
    with pytest.raises(LlmTimeoutError):
        slow.run(REQUEST)
