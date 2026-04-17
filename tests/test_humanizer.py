"""Тесты pipeline.humanizer — отправка ответов и фильтрация parts."""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.pipeline import humanizer
from app.pipeline.types import (
    IntentResult,
    LLMResponse,
    PipelineContext,
    SessionState,
)


@pytest.fixture
def ctx_with_response():
    def _factory(parts: list[str]) -> PipelineContext:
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
            raw_text="hi",
            referral=None,
            quick_reply_payload=None,
            intent=IntentResult(intent="normal", source="keyword", reason=""),
            started_at=datetime.now(timezone.utc),
            sender_id="telegram_123",
            llm_response=LLMResponse(parts=parts, current_stage="greeting"),
        )

    return _factory


async def _run(ctx, transport):
    with patch.object(humanizer, "_get_transport", return_value=transport), \
         patch.object(humanizer, "_save_user_message_if_new", new=AsyncMock()), \
         patch("app.pipeline.humanizer.get_db_session") as db_ctx:
        db_ctx.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
        db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)
        with patch("app.pipeline.humanizer.db_ops.insert_message", new=AsyncMock()):
            with patch("app.pipeline.humanizer.calculate_delay", return_value=0):
                await humanizer.send_response(ctx)


async def test_empty_and_whitespace_parts_are_filtered(ctx_with_response):
    """BUG-003: пустые/whitespace parts не должны уходить в Telegram."""
    ctx = ctx_with_response(["Привет!", "", "   ", "Как дела?"])
    transport = MagicMock()
    transport.send_text = AsyncMock()
    transport.send_typing = AsyncMock()
    transport.send_buttons = AsyncMock()

    await _run(ctx, transport)

    sent_texts = [call.args[1] for call in transport.send_text.call_args_list]
    assert sent_texts == ["Привет!", "Как дела?"]


async def test_all_empty_parts_fallback(ctx_with_response):
    """Если ВСЕ parts пустые — отправляется fallback-текст."""
    ctx = ctx_with_response(["", "  ", "\n"])
    transport = MagicMock()
    transport.send_text = AsyncMock()
    transport.send_typing = AsyncMock()
    transport.send_buttons = AsyncMock()

    await _run(ctx, transport)

    sent_texts = [call.args[1] for call in transport.send_text.call_args_list]
    assert sent_texts == [humanizer._FALLBACK_TEXT]
