from __future__ import annotations

from app.pipeline.providers.base import (
    LLMProvider,
    NonRetryableError,
    RetryableError,
)
from app.pipeline.providers.deepseek import DeepSeekProvider
from app.pipeline.providers.openai import OpenAIProvider
from app.pipeline.types import LLMConfig


def get_provider(config: LLMConfig) -> LLMProvider:
    if config.provider == "openai":
        return OpenAIProvider()
    if config.provider == "deepseek":
        return DeepSeekProvider()
    if config.provider == "anthropic":
        raise NotImplementedError("Anthropic provider отменён — см. phase-2/README.md")
    raise ValueError(f"Unknown provider: {config.provider}")


__all__ = [
    "DeepSeekProvider",
    "LLMProvider",
    "NonRetryableError",
    "OpenAIProvider",
    "RetryableError",
    "get_provider",
]
