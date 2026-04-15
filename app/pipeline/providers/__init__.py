from __future__ import annotations

from app.pipeline.providers.base import (
    LLMProvider,
    NonRetryableError,
    RetryableError,
)
from app.pipeline.providers.openai import OpenAIProvider
from app.pipeline.types import LLMConfig


def get_provider(config: LLMConfig) -> LLMProvider:
    if config.provider == "openai":
        return OpenAIProvider()
    if config.provider == "anthropic":
        raise NotImplementedError("Anthropic provider — phase-2")
    if config.provider == "deepseek":
        raise NotImplementedError("DeepSeek provider — phase-2")
    raise ValueError(f"Unknown provider: {config.provider}")


__all__ = [
    "LLMProvider",
    "NonRetryableError",
    "OpenAIProvider",
    "RetryableError",
    "get_provider",
]
