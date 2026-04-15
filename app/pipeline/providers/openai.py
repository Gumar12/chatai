from __future__ import annotations

import json
import time

from openai import APIError, APITimeoutError, AsyncOpenAI, RateLimitError

from app.config import get_settings
from app.logging import get_logger
from app.pipeline.providers.base import (
    LLMProvider,
    NonRetryableError,
    RetryableError,
)
from app.pipeline.types import LLMConfig, LLMResponse, ToolCall

log = get_logger(__name__)

_client: AsyncOpenAI | None = None


def _get_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        settings = get_settings()
        _client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY, timeout=30.0)
    return _client


def _extract_retry_after(exc: RateLimitError) -> int:
    resp = getattr(exc, "response", None)
    if resp is not None:
        header = resp.headers.get("retry-after") if hasattr(resp, "headers") else None
        if header:
            try:
                return max(1, int(float(header)))
            except (TypeError, ValueError):
                pass
    return 30


class OpenAIProvider(LLMProvider):
    async def generate(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        response_format: dict | None,
        config: LLMConfig,
    ) -> LLMResponse:
        client = _get_client()
        started = time.perf_counter()

        try:
            resp = await client.chat.completions.create(
                model=config.model,
                messages=messages,
                tools=tools,
                tool_choice="auto" if tools else None,
                response_format=response_format,
                temperature=config.temperature,
                max_tokens=config.max_tokens,
            )
        except APITimeoutError as e:
            raise RetryableError("openai_timeout") from e
        except RateLimitError as e:
            raise RetryableError("openai_rate_limit", retry_after=_extract_retry_after(e)) from e
        except APIError as e:
            raise NonRetryableError(f"openai_api: {e}") from e

        duration_ms = int((time.perf_counter() - started) * 1000)
        usage = getattr(resp, "usage", None)
        log.info(
            "openai_generate",
            model=config.model,
            prompt_tokens=getattr(usage, "prompt_tokens", None),
            completion_tokens=getattr(usage, "completion_tokens", None),
            duration_ms=duration_ms,
        )

        choice = resp.choices[0]
        message = choice.message

        # Tool calls: LLM хочет вызвать функцию. parts реально пустые,
        # но Pydantic контракт требует min_length=1 → кладём placeholder,
        # который никогда не достигнет Humanizer (tool loop перезапишет response).
        if message.tool_calls:
            tool_calls: list[ToolCall] = []
            for tc in message.tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    log.warning(
                        "openai_tool_args_invalid_json",
                        name=tc.function.name,
                        raw=tc.function.arguments,
                    )
                    args = {}
                tool_calls.append(
                    ToolCall(name=tc.function.name, arguments=args, call_id=tc.id)
                )
            return LLMResponse(
                parts=[""],
                current_stage="greeting",
                tool_calls=tool_calls,
            )

        content = message.content or ""
        try:
            parsed = json.loads(content)
            return LLMResponse.model_validate(parsed)
        except (json.JSONDecodeError, ValueError) as e:
            log.warning(
                "openai_response_parse_failed",
                error=str(e),
                content=content[:200],
            )
            return LLMResponse(
                parts=["Секунду, уточняю информацию."],
                current_stage="greeting",
            )
