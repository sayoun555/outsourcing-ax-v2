"""설정이 고른 구독으로 LLM 어댑터를 만든다(ADR-095). 부르는 쪽은 어느 AI인지 모른다(COMMON §2)."""

from oax.infrastructure.llm.adapter import LlmAdapter
from oax.infrastructure.llm.agy_cli import AgyCliAdapter
from oax.infrastructure.llm.claude_cli import ClaudeCliAdapter
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.settings import Settings


def create_llm_adapter(settings: Settings, run_log: LlmRunLog) -> LlmAdapter:
    if settings.llm_provider == "gemini":
        return AgyCliAdapter(settings.gemini_model, settings.agy_token_path, run_log)
    return ClaudeCliAdapter(settings.llm_model, settings.llm_effort, run_log)


def llm_model_key(settings: Settings) -> str:
    """평가 캐시의 열쇠. 모델이 바뀌면 캐시를 다시 쓰지 않는다(claude는 예전 꼴 그대로)."""
    if settings.llm_provider == "gemini":
        return f"gemini/{settings.gemini_model}"
    return f"{settings.llm_model}/{settings.llm_effort}"
