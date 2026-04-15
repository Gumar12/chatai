from __future__ import annotations

import json
from typing import Any

from app.logging import get_logger
from app.pipeline.providers import get_provider
from app.pipeline.types import LLMConfig, LLMResponse, PipelineContext, ToolCall

log = get_logger(__name__)


TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "check_availability",
            "description": "Проверить свободен ли врач в указанное время",
            "parameters": {
                "type": "object",
                "properties": {
                    "doctor_id": {"type": "integer"},
                    "date": {"type": "string", "format": "date"},
                    "time": {
                        "type": "string",
                        "pattern": "^([01]?[0-9]|2[0-3]):[0-5][0-9]$",
                    },
                },
                "required": ["doctor_id", "date", "time"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_appointment",
            "description": "Записать клиента на приём (после подтверждения)",
            "parameters": {
                "type": "object",
                "properties": {
                    "user_id": {"type": "integer"},
                    "doctor_id": {"type": "integer"},
                    "date": {"type": "string"},
                    "time": {"type": "string"},
                    "duration_min": {"type": "integer"},
                },
                "required": ["user_id", "doctor_id", "date", "time"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_complaint",
            "description": "Зафиксировать жалобу, бот больше не пишет",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {
                        "type": "string",
                        "description": "Суть жалобы в 1-2 предложениях",
                    }
                },
                "required": ["summary"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Найти информацию в базе (врачи, прайсы, услуги, FAQ)",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": ["doctor", "price", "faq", "policy"],
                    },
                },
                "required": ["query"],
            },
        },
    },
]


LLM_RESPONSE_SCHEMA: dict = {
    "type": "json_schema",
    "json_schema": {
        "name": "bot_response",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "parts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 5,
                },
                "quick_replies": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string", "maxLength": 20},
                            "payload": {"type": "string", "maxLength": 1000},
                        },
                        "required": ["title", "payload"],
                        "additionalProperties": False,
                    },
                },
                "current_stage": {
                    "type": "string",
                    "enum": [
                        "greeting",
                        "intent_identified",
                        "time_negotiation",
                        "confirmation",
                        "success",
                        "complaint",
                        "dropout",
                    ],
                },
            },
            "required": ["parts", "current_stage"],
            "additionalProperties": False,
        },
    },
}


MAX_TOOL_ITERATIONS = 3


def _llm_config_from_character(character: Any) -> LLMConfig:
    raw = getattr(character, "llm_config", None) or {}
    return LLMConfig.model_validate(raw)


async def _execute_tool_stub(call: ToolCall, ctx: PipelineContext) -> dict:
    # TODO(stage-1.6): заменить на tools.execute() из app/pipeline/tools.py
    log.info(
        "tool_stub_called",
        name=call.name,
        call_id=call.call_id,
        session_id=ctx.session_id,
    )
    return {"error": "not_implemented", "tool": call.name}


def _assistant_tool_calls_message(tool_calls: list[ToolCall]) -> dict:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": tc.call_id,
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                },
            }
            for tc in tool_calls
        ],
    }


async def call_llm(ctx: PipelineContext) -> LLMResponse:
    if ctx.character is None:
        raise ValueError("call_llm: ctx.character is required")

    config = _llm_config_from_character(ctx.character)
    provider = get_provider(config)

    messages: list[dict] = [{"role": "system", "content": ctx.system_prompt}]
    messages.extend(ctx.history)
    user_content = (
        f"{ctx.authors_note}\n\n" if ctx.authors_note else ""
    ) + (ctx.raw_text or "")
    messages.append({"role": "user", "content": user_content})

    response = await provider.generate(
        messages=messages,
        tools=TOOLS,
        response_format=LLM_RESPONSE_SCHEMA,
        config=config,
    )

    iteration = 0
    while response.tool_calls and iteration < MAX_TOOL_ITERATIONS:
        iteration += 1
        messages.append(_assistant_tool_calls_message(response.tool_calls))
        for tc in response.tool_calls:
            result = await _execute_tool_stub(tc, ctx)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.call_id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )
        response = await provider.generate(
            messages=messages,
            tools=TOOLS,
            response_format=LLM_RESPONSE_SCHEMA,
            config=config,
        )

    if iteration >= MAX_TOOL_ITERATIONS and response.tool_calls:
        log.warning(
            "tool_loop_limit_reached",
            session_id=ctx.session_id,
            iterations=iteration,
        )

    ctx.llm_response = response
    return response
