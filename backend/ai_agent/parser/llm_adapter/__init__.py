"""可插拔 LLMAdapter（OpenAI 兼容；默认 provider=none 不启用）。"""
from .base import (
    LLMAdapter, IntentPlan, INTENT_PLAN_SCHEMA, LLMError, LLMTimeoutError,
    NullAdapter, SummaryRejected,
)
from .openai_compat import OpenAICompatAdapter, build_adapter

__all__ = [
    "LLMAdapter", "IntentPlan", "INTENT_PLAN_SCHEMA", "LLMError", "LLMTimeoutError",
    "NullAdapter", "SummaryRejected", "OpenAICompatAdapter", "build_adapter",
]
