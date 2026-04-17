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
        _client = AsyncOpenAI(
            api_key=settings.DEEPSEEK_API_KEY,
            base_url=settings.DEEPSEEK_BASE_URL,
            timeout=30.0,
        )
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
    return 60


def _adapt_response_format(
    response_format: dict | None,
    messages: list[dict],
) -> tuple[dict | None, list[dict]]:
    """DeepSeek поддерживает только response_format={"type":"json_object"}.
    Если caller передал json_schema — downgrade + инжектим описание схемы в system."""
    if response_format is None:
        return None, messages
    if response_format.get("type") == "json_object":
        return response_format, messages
    if response_format.get("type") == "json_schema":
        schema = response_format.get("json_schema", {}).get("schema", {})
        hint = (
            "Return ONLY valid JSON matching this JSON Schema (no prose, no code fences):\n"
            + json.dumps(schema, ensure_ascii=False)
        )
        adapted_messages = [{"role": "system", "content": hint}, *messages]
        return {"type": "json_object"}, adapted_messages
    return response_format, messages


class DeepSeekProvider(LLMProvider):
    async def generate(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        response_format: dict | None,
        config: LLMConfig,
    ) -> LLMResponse:
        client = _get_client()
        started = time.perf_counter()

        ds_response_format, ds_messages = _adapt_response_format(response_format, messages)

        try:
            kwargs: dict = dict(
                model=config.model,
                messages=ds_messages,
                tools=tools,
                tool_choice="auto" if tools else None,
                response_format=ds_response_format,
                max_tokens=config.max_tokens,
                temperature=config.temperature,
            )
            resp = await client.chat.completions.create(**kwargs)
        except APITimeoutError as e:
            raise RetryableError("deepseek_timeout") from e
        except RateLimitError as e:
            raise RetryableError(
                "deepseek_rate_limit", retry_after=_extract_retry_after(e)
            ) from e
        except APIError as e:
            status = getattr(e, "status_code", None)
            if status is not None and 500 <= status < 600:
                raise RetryableError("deepseek_server_error", retry_after=15) from e
            raise NonRetryableError(f"deepseek_api: {e}") from e

        duration_ms = int((time.perf_counter() - started) * 1000)
        usage = getattr(resp, "usage", None)
        log.info(
            "deepseek_generate",
            provider="deepseek",
            model=config.model,
            prompt_tokens=getattr(usage, "prompt_tokens", None),
            completion_tokens=getattr(usage, "completion_tokens", None),
            duration_ms=duration_ms,
        )

        choice = resp.choices[0]
        message = choice.message

        if message.tool_calls:
            tool_calls: list[ToolCall] = []
            for tc in message.tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    log.warning(
                        "deepseek_tool_args_invalid_json",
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
        log.info(
            "deepseek_response_debug",
            content_len=len(content),
            content_preview=content[:200] if content else "(empty)",
            finish_reason=choice.finish_reason,
        )
        try:
            parsed = json.loads(content)
            return LLMResponse.model_validate(parsed)
        except (json.JSONDecodeError, ValueError) as e:
            if response_format is None and content.strip():
                return LLMResponse(
                    parts=[content.strip()],
                    current_stage="greeting",
                )
            log.warning(
                "deepseek_response_parse_failed",
                error=str(e),
                content=content[:200],
            )
            return LLMResponse(
                parts=["Секунду, уточняю информацию."],
                current_stage="greeting",
            )
