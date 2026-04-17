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
            kwargs: dict = dict(
                model=config.model,
                messages=messages,
                tools=tools,
                tool_choice="auto" if tools else None,
                response_format=response_format,
                max_completion_tokens=config.max_tokens,
            )
            # gpt-5-nano и другие nano-модели поддерживают только temperature=1
            if "nano" not in config.model:
                kwargs["temperature"] = config.temperature
            resp = await client.chat.completions.create(**kwargs)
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

        # Structured Output: SDK может вернуть parsed объект или content-строку
        parsed_obj = getattr(message, "parsed", None)
        refusal = getattr(message, "refusal", None)
        content = message.content or ""
        log.info(
            "openai_response_debug",
            has_parsed=parsed_obj is not None,
            has_refusal=refusal is not None,
            content_len=len(content),
            content_preview=content[:200] if content else "(empty)",
            finish_reason=choice.finish_reason,
        )
        try:
            if parsed_obj is not None:
                # SDK уже распарсил — может быть dict или pydantic-объект
                data = parsed_obj if isinstance(parsed_obj, dict) else parsed_obj.__dict__
                return LLMResponse.model_validate(data)
            parsed = json.loads(content)
            return LLMResponse.model_validate(parsed)
        except (json.JSONDecodeError, ValueError) as e:
            # response_format не передавался (Phase A tool-loop) → content это свободный
                # текст, а не JSON. Оборачиваем как есть.
            if response_format is None and content.strip():
                return LLMResponse(
                    parts=[content.strip()],
                    current_stage="greeting",
                )
            log.warning(
                "openai_response_parse_failed",
                error=str(e),
                content=content[:200],
            )
            return LLMResponse(
                parts=["Секунду, уточняю информацию."],
                current_stage="greeting",
            )
