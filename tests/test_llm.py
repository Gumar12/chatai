"""Тесты pipeline.llm — tool-loop и двухфазная генерация (BUG-001 fix)."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.pipeline import llm as llm_module
from app.pipeline.tools import ToolResult
from app.pipeline.types import (
    IntentResult,
    LLMResponse,
    PipelineContext,
    SessionState,
    ToolCall,
)


@pytest.fixture
def ctx() -> PipelineContext:
    return PipelineContext(
        ig_user_id="user_1",
        ig_message_id="mid_1",
        user_id=10,
        session_id=20,
        session=SessionState(
            id=20,
            user_id=10,
            character_id=1,
            bot_status="active",
            current_stage="greeting",
        ),
        raw_text="когда можно записаться?",
        referral=None,
        quick_reply_payload=None,
        intent=IntentResult(intent="normal", source="keyword", reason=""),
        started_at=datetime.now(timezone.utc),
        character=SimpleNamespace(llm_config={"provider": "openai", "model": "gpt-test"}),
        system_prompt="system",
    )


class _FakeProvider:
    """Записывает последовательность вызовов и возвращает заранее заданные ответы."""

    def __init__(self, responses: list[LLMResponse]):
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def generate(self, messages, tools, response_format, config):
        self.calls.append(
            {
                "messages": list(messages),
                "tools": tools,
                "response_format": response_format,
            }
        )
        return self._responses.pop(0)


async def test_phase_a_without_schema_phase_b_with_schema(monkeypatch, ctx):
    """Когда tools не звались — Phase A без schema, Phase B с schema."""
    phase_a = LLMResponse(parts=["ок подскажу"], current_stage="greeting")
    phase_b = LLMResponse(
        parts=["Записываемся?"], current_stage="intent_identified"
    )
    provider = _FakeProvider([phase_a, phase_b])
    monkeypatch.setattr(llm_module, "get_provider", lambda _cfg: provider)

    result = await llm_module.call_llm(ctx)

    assert result is phase_b
    assert len(provider.calls) == 2
    # Phase A: tools переданы, schema нет
    assert provider.calls[0]["tools"] is llm_module.TOOLS
    assert provider.calls[0]["response_format"] is None
    # Phase B: schema передана, tools нет
    assert provider.calls[1]["tools"] is None
    assert provider.calls[1]["response_format"] is llm_module.LLM_RESPONSE_SCHEMA
    # Phase B: Phase A-ответ передан как user-инструкция, чтобы модель
    # его переоформила, а не генерировала новый с нуля
    last_msg = provider.calls[1]["messages"][-1]
    assert last_msg["role"] == "user"
    assert "ок подскажу" in last_msg["content"]


async def test_tool_loop_executes_tools_then_final_structured(monkeypatch, ctx):
    """Tool_calls из Phase A → execute_all → финальный Phase B с schema."""
    tool_response = LLMResponse(
        parts=[""],
        current_stage="greeting",
        tool_calls=[
            ToolCall(name="check_availability", arguments={"doctor_id": 1}, call_id="c1")
        ],
    )
    after_tool = LLMResponse(parts=["нашёл слот"], current_stage="time_negotiation")
    final = LLMResponse(parts=["Завтра 10:00?"], current_stage="time_negotiation")
    provider = _FakeProvider([tool_response, after_tool, final])
    monkeypatch.setattr(llm_module, "get_provider", lambda _cfg: provider)

    executed: list[list[ToolCall]] = []

    async def fake_execute_all(calls, _ctx):
        executed.append(calls)
        return [ToolResult(call_id="c1", name="check_availability", result={"ok": True})]

    monkeypatch.setattr(llm_module.tools_module, "execute_all", fake_execute_all)

    result = await llm_module.call_llm(ctx)

    assert result is final
    assert len(executed) == 1
    assert executed[0][0].name == "check_availability"
    # 3 вызова: Phase A initial, Phase A after-tool, Phase B structured
    assert len(provider.calls) == 3
    assert provider.calls[2]["tools"] is None
    assert provider.calls[2]["response_format"] is llm_module.LLM_RESPONSE_SCHEMA
    # В Phase B messages должно содержать tool-role сообщение с результатом
    phase_b_messages = provider.calls[2]["messages"]
    assert any(m.get("role") == "tool" for m in phase_b_messages)


async def test_tool_loop_limit_returns_fallback(monkeypatch, ctx):
    """Если модель зациклилась на tool_calls — fallback без Phase B."""
    looping = LLMResponse(
        parts=[""],
        current_stage="greeting",
        tool_calls=[ToolCall(name="check_availability", arguments={}, call_id="x")],
    )
    # MAX_TOOL_ITERATIONS=3 → нужно 4 одинаковых ответа, чтобы сорвать лимит
    provider = _FakeProvider([looping, looping, looping, looping])
    monkeypatch.setattr(llm_module, "get_provider", lambda _cfg: provider)

    async def fake_execute_all(calls, _ctx):
        return [ToolResult(call_id="x", name="check_availability", result={})]

    monkeypatch.setattr(llm_module.tools_module, "execute_all", fake_execute_all)

    result = await llm_module.call_llm(ctx)

    # fallback-ответ без дополнительного вызова провайдера
    assert result.parts == ["Секунду, уточняю информацию."]
    assert len(provider.calls) == 4
