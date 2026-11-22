"""claude 하위 프로세스 환경 격리 시험(ADR-024): 가짜 `claude` 실행 파일이 받은 환경 변수를 남기게
하고, 구독 밖 인증 · 경로 변수 세 개가 빠졌는지와 나머지가 그대로 넘어갔는지 본다.

실제 claude는 부르지 않는다. 시험마다 부모 환경을 정해 둔 변수만으로 바꾼다. 개발자 셸의 값이
결과를 바꾸지 않고, 가짜 claude가 남기는 기록 파일에 실제 비밀값이 들어가지 않게 하려는 것이다.
"""

import json
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.llm import isolation_probe
from oax.infrastructure.llm.adapter import LlmRequest
from oax.infrastructure.llm.claude_cli import ClaudeCliAdapter
from oax.infrastructure.llm.run_log import LlmRunLog

# ADR-024의 결정에서 옮겨 적었다. 코드의 상수를 읽지 않는다.
SUBSCRIPTION_BYPASS_ENVIRONMENT = {
    "ANTHROPIC_API_KEY": "test-api-key-not-real",
    "ANTHROPIC_AUTH_TOKEN": "test-auth-token-not-real",
    "ANTHROPIC_BASE_URL": "https://llm-proxy.invalid",
}

REQUEST = LlmRequest(
    purpose="fit_baseline",
    system_prompt="공고가 나와 얼마나 맞는지 0~100으로 매긴다.",
    user_input="앱 개발 의뢰",
    output_schema={"type": "object", "properties": {"score": {"type": "integer"}}},
)

FAKE_CLAUDE_SOURCE = """\
# 시험용 가짜 claude. 받은 환경 변수를 received_environment.json에 남기고,
# structured_output.json에 정해 둔 구조화 출력을 담은 결과 객체를 낸다.
import json
import os
import sys
from pathlib import Path

state_dir = Path(__file__).resolve().parent
sys.stdin.read()
received_environment = json.dumps(dict(os.environ), ensure_ascii=False)
(state_dir / "received_environment.json").write_text(received_environment, encoding="utf-8")
output = json.loads((state_dir / "structured_output.json").read_text(encoding="utf-8"))
envelope = {"type": "result", "is_error": False, "structured_output": output}
sys.stdout.write(json.dumps(envelope, ensure_ascii=False))
"""


@dataclass(frozen=True)
class FakeClaude:
    bin_dir: Path

    def will_reply(self, structured_output: dict[str, Any]) -> None:
        output_text = json.dumps(structured_output, ensure_ascii=False)
        (self.bin_dir / "structured_output.json").write_text(output_text, encoding="utf-8")

    def received_environment(self) -> dict[str, str]:
        received_path = self.bin_dir / "received_environment.json"
        return json.loads(received_path.read_text(encoding="utf-8"))


@pytest.fixture
def fake_claude(tmp_path: Path) -> FakeClaude:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    executable = bin_dir / "claude"
    executable.write_text(f"#!{sys.executable}\n{FAKE_CLAUDE_SOURCE}", encoding="utf-8")
    executable.chmod(0o755)
    fake = FakeClaude(bin_dir)
    fake.will_reply({"score": 80})
    return fake


@pytest.fixture
def kept_environment(
    fake_claude: FakeClaude, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """부모 환경을 CLI가 구독 로그인을 찾는 데 쓰는 변수만으로 바꾸고, 그 변수들을 돌려준다.
    PATH에는 가짜 claude만 있다."""
    for name in list(os.environ):
        monkeypatch.delenv(name)
    environment = {
        "PATH": str(fake_claude.bin_dir),
        "HOME": str(tmp_path / "home"),
        "LANG": "ko_KR.UTF-8",
    }
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    return environment


@pytest.fixture
def parent_with_bypass_variables(
    kept_environment: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """개발자 셸에 API 키 · 인증 토큰 · 기본 URL이 남아 있는 상황."""
    for name, value in SUBSCRIPTION_BYPASS_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """이관을 끝까지 적용한 빈 DB 파일."""
    migrated_engine = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated_engine)
    yield migrated_engine
    migrated_engine.dispose()


@pytest.fixture
def adapter(engine: Engine) -> ClaudeCliAdapter:
    return ClaudeCliAdapter("test-model", "low", LlmRunLog(engine))


def bypass_variables_in(environment: dict[str, str]) -> list[str]:
    return sorted(name for name in SUBSCRIPTION_BYPASS_ENVIRONMENT if name in environment)


@pytest.mark.usefixtures("parent_with_bypass_variables")
def test_bypass_variables_are_not_passed_to_claude(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude
) -> None:
    assert adapter.run(REQUEST) == {"score": 80}

    assert bypass_variables_in(fake_claude.received_environment()) == []


@pytest.mark.usefixtures("parent_with_bypass_variables")
def test_other_variables_are_passed_unchanged(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude, kept_environment: dict[str, str]
) -> None:
    adapter.run(REQUEST)

    assert kept_environment.items() <= fake_claude.received_environment().items()


@pytest.mark.usefixtures("parent_with_bypass_variables")
def test_parent_environment_keeps_bypass_variables(adapter: ClaudeCliAdapter) -> None:
    adapter.run(REQUEST)

    parent_values = {name: os.environ.get(name) for name in SUBSCRIPTION_BYPASS_ENVIRONMENT}
    assert parent_values == SUBSCRIPTION_BYPASS_ENVIRONMENT


def test_parent_without_bypass_variables_runs_as_is(
    adapter: ClaudeCliAdapter, fake_claude: FakeClaude, kept_environment: dict[str, str]
) -> None:
    assert adapter.run(REQUEST) == {"score": 80}

    received_environment = fake_claude.received_environment()
    assert bypass_variables_in(received_environment) == []
    assert kept_environment.items() <= received_environment.items()


@pytest.mark.usefixtures("parent_with_bypass_variables")
def test_isolation_probe_calls_claude_without_bypass_variables(
    fake_claude: FakeClaude, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """격리 실측은 실제 claude를 부르는 길이라, 셸의 API 키로 과금되지 않는지 따로 본다.
    실행 위치를 빈 폴더로 옮겨 저장소의 `.env`를 읽지 않고, 기록 DB도 그 폴더에 둔다."""
    monkeypatch.chdir(tmp_path)
    fake_claude.will_reply({"other_context": [], "tool_names": []})

    assert isolation_probe.main() == isolation_probe.EXIT_ISOLATED

    assert bypass_variables_in(fake_claude.received_environment()) == []
