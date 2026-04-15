from __future__ import annotations

from abc import ABC, abstractmethod

from app.pipeline.types import LLMConfig, LLMResponse


class RetryableError(Exception):
    """Временная ошибка провайдера — Celery должен повторить с backoff."""

    def __init__(self, reason: str, retry_after: int = 30) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


class NonRetryableError(Exception):
    """Неисправимая ошибка провайдера — отдаём fallback клиенту."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class LLMProvider(ABC):
    @abstractmethod
    async def generate(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        response_format: dict | None,
        config: LLMConfig,
    ) -> LLMResponse: ...
