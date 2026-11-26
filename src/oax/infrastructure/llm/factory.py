"""설정이 고른 구독으로 LLM 어댑터를 만든다(ADR-095). 부르는 쪽은 어느 AI인지 모른다(COMMON §2)."""

from oax.infrastructure.llm.adapter import LlmAdapter
from oax.infrastructure.llm.agy_cli import AgyCliAdapter
from oax.infrastructure.llm.claude_cli import ClaudeCliAdapter
from oax.infrastructure.llm.run_log import LlmRunLog
from oax.settings import Settings

DRAFT_PURPOSES = ("proposal_draft", "custom_answers", "portfolio_choice")
"""초안 단계의 호출 목적(제안서 · 커스텀 질문 답변 · 포트폴리오 AI 선택). 이 셋만
`OAX_GEMINI_DRAFT_MODEL`을 쓴다(ADR-103). 분석(요구 · 요약 · 적합도)은 기본 모델이다."""


def create_llm_adapter(settings: Settings, run_log: LlmRunLog) -> LlmAdapter:
    if settings.llm_provider == "gemini":
        draft_models = (
            dict.fromkeys(DRAFT_PURPOSES, settings.gemini_draft_model)
            if settings.gemini_draft_model
            else {}
        )
        return AgyCliAdapter(
            settings.gemini_model, settings.agy_token_path, run_log, purpose_models=draft_models
        )
    return ClaudeCliAdapter(settings.llm_model, settings.llm_effort, run_log)


def llm_model_key(settings: Settings) -> str:
    """평가 캐시의 열쇠. 모델이 바뀌면 캐시를 다시 쓰지 않는다(claude는 예전 꼴 그대로)."""
    if settings.llm_provider == "gemini":
        return f"gemini/{settings.gemini_model}"
    return f"{settings.llm_model}/{settings.llm_effort}"
