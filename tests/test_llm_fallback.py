"""AI 구독을 차례로 쓰기(ADR-109): 한도면 다음 AI, 풀리는 시각까지 건너뛰기, 그 뒤 앞 AI로 복귀,
모델마다 따로, 파일에 남기기, 오류 문구에서 시각 읽기, 설정으로 만들기."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine

from oax.infrastructure.db.engine import create_db_engine
from oax.infrastructure.db.migrate import upgrade_to_head
from oax.infrastructure.llm.adapter import (
    LlmCallError,
    LlmRequest,
    LlmTimeoutError,
    LlmUnavailableError,
)
from oax.infrastructure.llm.claude_cli import ClaudeCliAdapter
from oax.infrastructure.llm.codex_cli import CodexCliAdapter
from oax.infrastructure.llm.factory import create_llm_adapter, llm_model_key
from oax.infrastructure.llm.fallback import (
    DEFAULT_COOLDOWN,
    CooldownStore,
    FallbackLlmAdapter,
    Route,
)
from oax.infrastructure.llm.limits import retry_at_from
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.settings import Settings

SCHEMA = {"type": "object", "properties": {"score": {"type": "integer"}}, "required": ["score"]}
ANALYSIS = LlmRequest("fit_baseline", "점수를 매긴다.", "공고", SCHEMA)
DRAFT = LlmRequest("proposal_draft", "제안서를 쓴다.", "공고", SCHEMA)
START = datetime(2026, 11, 27, 6, 0, tzinfo=UTC)  # 한국 15:00


@dataclass
class Clock:
    now: datetime = START

    def __call__(self) -> datetime:
        return self.now


@dataclass
class FakeAdapter:
    """정해 둔 결과(또는 오류)를 차례로 낸다. 목적마다 모델을 다르게 줄 수 있다."""

    name: str
    outcomes: list[Any] = field(default_factory=list)
    models: dict[str, str] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def run(self, request: LlmRequest) -> dict[str, Any]:
        self.calls.append(request.purpose)
        outcome = self.outcomes.pop(0) if self.outcomes else {"by": self.name}
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def model_for(self, request: LlmRequest) -> str:
        return self.models.get(request.purpose, f"{self.name}-model")


@pytest.fixture
def store(tmp_path: Path) -> CooldownStore:
    return CooldownStore(tmp_path / "state" / "llm-cooldowns.json")


def chain(store: CooldownStore, clock: Clock, *adapters: FakeAdapter) -> FallbackLlmAdapter:
    return FallbackLlmAdapter([Route(a.name, a) for a in adapters], store, clock=clock)


QUOTA = "Third-party quota reached. Please switch to Gemini models. Resets in 2h5m48s."


# 넘어가기 · 건너뛰기 · 복귀


def test_first_ai_is_used_while_it_works(store: CooldownStore) -> None:
    claude, gemini = FakeAdapter("claude"), FakeAdapter("gemini")

    assert chain(store, Clock(), claude, gemini).run(ANALYSIS) == {"by": "claude"}
    assert gemini.calls == []


def test_a_limit_moves_to_the_next_ai_and_skips_the_first_until_reset(store: CooldownStore) -> None:
    clock = Clock()
    claude = FakeAdapter("claude", [LlmUnavailableError(f"claude: {QUOTA}")])
    gemini, gpt = FakeAdapter("gemini"), FakeAdapter("gpt")
    adapter = chain(store, clock, claude, gemini, gpt)

    assert adapter.run(ANALYSIS) == {"by": "gemini"}
    clock.now = START + timedelta(hours=2)
    assert adapter.run(ANALYSIS) == {"by": "gemini"}  # 아직 한도: 부르지도 않는다
    assert claude.calls == ["fit_baseline"]
    assert gpt.calls == []

    clock.now = START + timedelta(hours=2, minutes=6)
    assert adapter.run(ANALYSIS) == {"by": "claude"}  # 풀린 뒤 자동으로 앞 AI


def test_two_limits_go_to_the_third_ai(store: CooldownStore) -> None:
    claude = FakeAdapter("claude", [LlmUnavailableError("You've hit your limit · resets 3pm")])
    gemini = FakeAdapter("gemini", [LlmUnavailableError(QUOTA)])
    gpt = FakeAdapter("gpt")

    assert chain(store, Clock(), claude, gemini, gpt).run(ANALYSIS) == {"by": "gpt"}


def test_when_every_ai_is_out_the_run_pauses(store: CooldownStore) -> None:
    claude = FakeAdapter("claude", [LlmUnavailableError(QUOTA)])
    gpt = FakeAdapter("gpt", [LlmUnavailableError("You've hit your usage limit.")])
    adapter = chain(store, Clock(), claude, gpt)

    with pytest.raises(LlmUnavailableError, match="모든 AI를 지금 쓸 수 없다") as first:
        adapter.run(ANALYSIS)
    with pytest.raises(LlmUnavailableError) as second:
        adapter.run(ANALYSIS)  # 둘 다 쉬는 중: 부르지 않고 바로 멈춘다

    assert "claude/claude-model 11-27 17:05까지" in str(first.value)
    assert "gpt/gpt-model 11-27 15:15까지" in str(second.value)  # 시각을 못 읽으면 15분
    assert claude.calls == ["fit_baseline"] and gpt.calls == ["fit_baseline"]


@pytest.mark.parametrize(
    "error",
    [LlmCallError("형식이 깨졌다"), LlmTimeoutError("180초")],
    ids=["call-error", "timeout"],
)
def test_failures_that_are_not_limits_are_not_passed_on(
    store: CooldownStore, error: LlmCallError
) -> None:
    claude, gemini = FakeAdapter("claude", [error]), FakeAdapter("gemini")

    with pytest.raises(type(error)):
        chain(store, Clock(), claude, gemini).run(ANALYSIS)
    assert gemini.calls == []


def test_limits_are_kept_per_model(store: CooldownStore) -> None:
    """안티그래비티의 Claude 모델(초안) 한도는 Gemini 모델(분석)에 번지지 않는다."""
    gemini = FakeAdapter(
        "gemini",
        [LlmUnavailableError(QUOTA)],
        models={"proposal_draft": "claude-sonnet-5-5-medium"},
    )
    gpt = FakeAdapter("gpt")
    adapter = chain(store, Clock(), gemini, gpt)

    assert adapter.run(DRAFT) == {"by": "gpt"}
    assert adapter.run(ANALYSIS) == {"by": "gemini"}
    assert adapter.run(DRAFT) == {"by": "gpt"}


def test_a_retry_time_read_by_the_adapter_wins(store: CooldownStore) -> None:
    clock = Clock()
    later = START + timedelta(days=2)
    claude = FakeAdapter("claude", [LlmUnavailableError("잘린 문구…", retry_at=later)])
    adapter = chain(store, clock, claude, FakeAdapter("gpt"))

    adapter.run(ANALYSIS)
    clock.now = later - timedelta(minutes=1)
    adapter.run(ANALYSIS)

    assert claude.calls == ["fit_baseline"]


def test_cooldowns_survive_a_new_process(tmp_path: Path) -> None:
    path = tmp_path / "llm-cooldowns.json"
    claude = FakeAdapter("claude", [LlmUnavailableError(QUOTA)])
    chain(CooldownStore(path), Clock(), claude, FakeAdapter("gpt")).run(ANALYSIS)

    again = FakeAdapter("claude")
    assert chain(CooldownStore(path), Clock(), again, FakeAdapter("gpt")).run(ANALYSIS) == {
        "by": "gpt"
    }
    assert again.calls == []


def test_a_broken_cooldown_file_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "llm-cooldowns.json"
    path.write_text("{깨짐", encoding="utf-8")

    assert chain(CooldownStore(path), Clock(), FakeAdapter("claude")).run(ANALYSIS) == {
        "by": "claude"
    }


def test_expired_entries_are_dropped_when_writing(tmp_path: Path) -> None:
    path = tmp_path / "llm-cooldowns.json"
    store = CooldownStore(path)
    store.block("old/model", START - timedelta(minutes=1), START - timedelta(hours=1))
    store.block("new/model", START + DEFAULT_COOLDOWN, START)

    assert "old/model" not in path.read_text(encoding="utf-8")
    assert store.blocked_until("new/model", START) == START + DEFAULT_COOLDOWN


# 오류 문구에서 다시 써도 되는 시각 읽기


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (QUOTA, START + timedelta(hours=2, minutes=5, seconds=48)),
        ("Rate limited. Try again in 3 hours 20 minutes.", START + timedelta(hours=3, minutes=20)),
        ("Claude AI usage limit reached|1795762800", datetime(2026, 11, 27, 7, 0, tzinfo=UTC)),
        (
            "You've hit your usage limit. Upgrade to Pro or try again at Nov 28th, 2026 9:05 AM.",
            datetime(2026, 11, 28, 0, 5, tzinfo=UTC),
        ),
        ("You've hit your limit · resets 7pm (Asia/Seoul)", datetime(2026, 11, 27, 10, tzinfo=UTC)),
        ("5-hour limit reached ∙ resets 3am", datetime(2026, 11, 27, 18, tzinfo=UTC)),
        ("Weekly limit reached · resets Dec 1, 9am", datetime(2026, 12, 1, 0, tzinfo=UTC)),
        ("You've hit your limit · resets 2:30pm", datetime(2026, 11, 28, 5, 30, tzinfo=UTC)),
        ("not logged in", None),
    ],
    ids=[
        "agy",
        "in-span",
        "epoch",
        "codex-at",
        "claude-zone",
        "claude-tomorrow",
        "weekly",
        "past",
        "none",
    ],
)
def test_retry_time_is_read_from_the_message(
    message: str, expected: datetime | None, korea_time: None
) -> None:
    assert retry_at_from(message, START) == expected


@pytest.fixture
def korea_time(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """컨테이너와 같은 시간대(TZ=Asia/Seoul)에서 "3am" 같은 시각을 읽는다."""
    import time

    monkeypatch.setenv("TZ", "Asia/Seoul")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


# 설정으로 만들기


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    migrated = create_db_engine(tmp_path / "oax.db")
    upgrade_to_head(migrated)
    yield migrated
    migrated.dispose()


def test_settings_build_the_chain_in_order(tmp_path: Path, engine: Engine) -> None:
    log = LlmRunLog(engine)
    single = Settings(_env_file=None)  # type: ignore[call-arg]
    gpt_only = Settings(_env_file=None, llm_provider="gpt")  # type: ignore[call-arg]
    chained = Settings(  # type: ignore[call-arg]
        _env_file=None,
        llm_fallbacks=("gemini", "gpt"),
        llm_cooldown_path=tmp_path / "c.json",
    )

    assert isinstance(create_llm_adapter(single, log), ClaudeCliAdapter)
    assert isinstance(create_llm_adapter(gpt_only, log), CodexCliAdapter)
    assert llm_model_key(gpt_only) == "gpt/gpt-5.6-terra/medium"
    built = create_llm_adapter(chained, log)
    assert isinstance(built, FallbackLlmAdapter)
    assert [route.provider for route in built._routes] == ["claude", "gemini", "gpt"]


@pytest.mark.parametrize(
    "fallbacks", [("claude",), ("gpt", "gpt")], ids=["repeats-first", "duplicate"]
)
def test_a_chain_cannot_name_an_ai_twice(fallbacks: tuple[str, ...]) -> None:
    with pytest.raises(ValidationError, match="두 번"):
        Settings(_env_file=None, llm_fallbacks=fallbacks)  # type: ignore[call-arg]
