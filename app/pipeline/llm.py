from __future__ import annotations

import json
from typing import Any

from app.logging import get_logger
from app.pipeline import tools as tools_module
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
            "description": (
                "Записать клиента на приём (после подтверждения). "
                "user_id определяется сервером автоматически, НЕ передавай его."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "doctor_id": {"type": "integer"},
                    "date": {"type": "string", "format": "date"},
                    "time": {
                        "type": "string",
                        "pattern": "^([01]?[0-9]|2[0-3]):[0-5][0-9]$",
                    },
                    "duration_min": {"type": "integer"},
                },
                "required": ["doctor_id", "date", "time"],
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
            "description": "Поиск по базе знаний клиники: услуги и цены, FAQ, информация о клинике, развёрнутые био врачей. Передавай естественный запрос по-русски. Категория опциональна — если не знаешь, пропусти.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Запрос от клиента естественным языком"},
                    "category": {
                        "type": "string",
                        "enum": ["services", "faq", "clinic", "doctors"],
                        "description": "services — прайс и описание услуг; faq — часто задаваемые вопросы; clinic — адрес, контакты, часы; doctors — био врачей",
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
                    "anyOf": [
                        {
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
                        {"type": "null"},
                    ],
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
            "required": ["parts", "quick_replies", "current_stage"],
            "additionalProperties": False,
        },
    },
}


MAX_TOOL_ITERATIONS = 3


def _llm_config_from_character(character: Any) -> LLMConfig:
    raw = getattr(character, "llm_config", None) or {}
    return LLMConfig.model_validate(raw)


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

    # Phase A: tool loop — tools БЕЗ response_format.
    # OpenAI игнорирует tools, если передан json_schema одновременно с tools.
    # Поэтому сначала даём модели возможность звать функции в свободной форме.
    response = await provider.generate(
        messages=messages,
        tools=TOOLS,
        response_format=None,
        config=config,
    )

    iteration = 0
    while response.tool_calls and iteration < MAX_TOOL_ITERATIONS:
        iteration += 1
        messages.append(_assistant_tool_calls_message(response.tool_calls))
        tool_results = await tools_module.execute_all(response.tool_calls, ctx)
        for tr in tool_results:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tr.call_id,
                    "content": json.dumps(tr.result, ensure_ascii=False),
                }
            )
        response = await provider.generate(
            messages=messages,
            tools=TOOLS,
            response_format=None,
            config=config,
        )

    if iteration >= MAX_TOOL_ITERATIONS and response.tool_calls:
        log.warning(
            "tool_loop_limit_reached",
            session_id=ctx.session_id,
            iterations=iteration,
        )
        ctx.llm_response = LLMResponse(
            parts=["Секунду, уточняю информацию."],
            current_stage="greeting",
        )
        return ctx.llm_response

    # Phase B: финальный структурированный ответ — response_format БЕЗ tools.
    # Даём модели Phase A-ответ как user-инструкцию "переоформи в JSON, не меняй
    # смысл". Иначе модель иногда генерировала новый ответ с нуля и теряла
    # результаты tools / содержимое Phase A (см. stage-1.13 live QA после TASK-1).
    phase_a_text = "\n".join(p for p in response.parts if p and p.strip()).strip()
    if not phase_a_text:
        phase_a_text = "Секунду, уточняю информацию."

    format_messages = [
        {"role": "system", "content": ctx.system_prompt},
        *messages[1:],  # вся история + user + tool-results
        {
            "role": "user",
            "content": (
                "Оформи СЛЕДУЮЩИЙ свой ответ клиенту в JSON по схеме. "
                "НЕ меняй смысл, цифры, факты; только структура (parts — раздели "
                "на короткие сообщения; quick_replies — если уместны; "
                "current_stage — определи по контексту):\n\n"
                f"```\n{phase_a_text}\n```"
            ),
        },
    ]

    final = await provider.generate(
        messages=format_messages,
        tools=None,
        response_format=LLM_RESPONSE_SCHEMA,
        config=config,
    )

    ctx.llm_response = final
    return final
