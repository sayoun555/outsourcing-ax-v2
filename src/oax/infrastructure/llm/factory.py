"""설정이 고른 구독으로 LLM 어댑터를 만든다(ADR-095 · ADR-109). 부르는 쪽은 어느 AI인지 모른다
(COMMON §2).

`OAX_LLM_FALLBACKS`가 있으면 `OAX_LLM_PROVIDER`부터 차례로 부르는 어댑터를 만든다. 한도에 걸린 AI는
풀릴 때까지 건너뛴다(`fallback.FallbackLlmAdapter`).
"""

from oax.infrastructure.llm.adapter import LlmAdapter
from oax.infrastructure.llm.agy_cli import AgyCliAdapter
from oax.infrastructure.llm.claude_cli import ClaudeCliAdapter
from oax.infrastructure.llm.codex_cli import CodexCliAdapter
from oax.infrastructure.llm.fallback import CooldownStore, FallbackLlmAdapter, Route, RoutedAdapter
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.settings import LlmProvider, Settings

DRAFT_PURPOSES = ("proposal_draft", "custom_answers", "portfolio_choice")
"""초안 단계의 호출 목적(제안서 · 커스텀 질문 답변 · 포트폴리오 AI 선택). 이 셋만
`OAX_GEMINI_DRAFT_MODEL` · `OAX_LLM_DRAFT_MODEL`을 쓴다(ADR-103 · ADR-128). 분석(요구 · 요약 ·
적합도)은 기본 모델이다."""


def create_llm_adapter(settings: Settings, run_log: LlmRunLog) -> LlmAdapter:
    chain = (settings.llm_provider, *settings.llm_fallbacks)
    if len(chain) == 1:
        return _single_adapter(settings.llm_provider, settings, run_log)
    routes = [Route(provider, _single_adapter(provider, settings, run_log)) for provider in chain]
    return FallbackLlmAdapter(routes, CooldownStore(settings.llm_cooldown_path))


def _single_adapter(provider: LlmProvider, settings: Settings, run_log: LlmRunLog) -> RoutedAdapter:
    if provider == "gemini":
        draft_models = (
            dict.fromkeys(DRAFT_PURPOSES, settings.gemini_draft_model)
            if settings.gemini_draft_model
            else {}
        )
        return AgyCliAdapter(
            settings.gemini_model, settings.agy_token_path, run_log, purpose_models=draft_models
        )
    if provider == "gpt":
        return CodexCliAdapter(
            settings.gpt_model, settings.gpt_effort, settings.codex_auth_path, run_log
        )
    claude_drafts = (
        dict.fromkeys(DRAFT_PURPOSES, settings.llm_draft_model) if settings.llm_draft_model else {}
    )
    return ClaudeCliAdapter(
        settings.llm_model, settings.llm_effort, run_log, purpose_models=claude_drafts
    )


def llm_model_key(settings: Settings) -> str:
    """평가 캐시의 열쇠. 모델이 바뀌면 캐시를 다시 쓰지 않는다(claude는 예전 꼴 그대로). 여러 AI를
    차례로 쓸 때도 첫 AI 기준이다(평가는 한도가 없을 때 돌린다)."""
    if settings.llm_provider == "gemini":
        return f"gemini/{settings.gemini_model}"
    if settings.llm_provider == "gpt":
        return f"gpt/{settings.gpt_model}/{settings.gpt_effort}"
    return f"{settings.llm_model}/{settings.llm_effort}"
