"""Тесты shadow-mode (stage 2.3).

Покрытие инвариантов ADR-007:
- tools dry_run не пишут в БД
- enqueue_shadow не ставит задачу, если нет shadow-персонажа
- enqueue_shadow отправляет задачу в Celery при наличии shadow-персонажа
- SHADOW_ENABLED=false → enqueue выключен
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.pipeline import shadow as shadow_module
from app.pipeline import tools
from app.pipeline.types import (
    IntentResult,
    LLMResponse,
    PipelineContext,
    SessionState,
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
    )


@pytest.fixture
def response() -> LLMResponse:
    return LLMResponse(parts=["Завтра 10:00?"], current_stage="time_negotiation")


# ── dry_run для write-tools ────────────────────────────────────────────


async def test_book_appointment_dry_run_does_not_write(monkeypatch, ctx):
    """Shadow-mode: book_appointment возвращает мок без обращения к БД."""
    ctx.dry_run = True

    called = {"count": 0}

    @asynccontextmanager
    async def fake_db():
        called["count"] += 1
        yield MagicMock()

    monkeypatch.setattr(tools, "get_db_session", fake_db)

    result = await tools.book_appointment(
        ctx, doctor_id=1, date="2026-04-20", time="10:00"
    )
    assert result["success"] is True
    assert result["appointment_id"] == "dry-run-mock"
    assert result["dry_run"] is True
    assert called["count"] == 0  # в БД не ходили


async def test_log_complaint_dry_run_does_not_write(monkeypatch, ctx):
    ctx.dry_run = True
    called = {"count": 0}

    @asynccontextmanager
    async def fake_db():
        called["count"] += 1
        yield MagicMock()

    monkeypatch.setattr(tools, "get_db_session", fake_db)

    result = await tools.log_complaint(ctx, summary="плохо")
    assert result["logged"] is True
    assert result["dry_run"] is True
    assert called["count"] == 0  # complaint не создан
    # bot_status не переведён — update_session не вызывался (вся БД не тронута)


# ── enqueue_shadow ─────────────────────────────────────────────────────


def _patch_db_shadow_char(monkeypatch, shadow_char):
    """Подменяет get_db_session + get_shadow_character."""

    @asynccontextmanager
    async def fake_db():
        yield MagicMock()

    monkeypatch.setattr(shadow_module, "get_db_session", fake_db)

    async def fake_get_shadow(_db):
        return shadow_char

    monkeypatch.setattr(shadow_module.db_ops, "get_shadow_character", fake_get_shadow)


async def test_enqueue_shadow_no_shadow_character(monkeypatch, ctx, response):
    """Нет shadow-персонажа → задача НЕ поставлена."""
    _patch_db_shadow_char(monkeypatch, shadow_char=None)
    send = MagicMock()
    monkeypatch.setattr(shadow_module.celery_app, "send_task", send)

    await shadow_module.enqueue_shadow(ctx, response)
    send.assert_not_called()


async def test_enqueue_shadow_sends_task(monkeypatch, ctx, response):
    """С активным shadow-персонажем → Celery.send_task вызван с нужными args."""
    shadow_char = SimpleNamespace(id=99)
    _patch_db_shadow_char(monkeypatch, shadow_char=shadow_char)
    send = MagicMock()
    monkeypatch.setattr(shadow_module.celery_app, "send_task", send)

    await shadow_module.enqueue_shadow(ctx, response)

    send.assert_called_once()
    args = send.call_args
    assert args.args[0] == shadow_module.SHADOW_TASK_NAME
    task_args = args.kwargs["args"]
    # [session_id, user_message, primary_response, shadow_char.id, primary_character_id]
    assert task_args[0] == 20
    assert task_args[1] == "когда можно записаться?"
    assert task_args[2]["parts"] == ["Завтра 10:00?"]
    assert task_args[3] == 99
    assert task_args[4] == 1  # session.character_id


async def test_enqueue_shadow_disabled_by_flag(monkeypatch, ctx, response):
    """SHADOW_ENABLED=false → ничего не ставится в очередь."""
    shadow_char = SimpleNamespace(id=99)
    _patch_db_shadow_char(monkeypatch, shadow_char=shadow_char)
    send = MagicMock()
    monkeypatch.setattr(shadow_module.celery_app, "send_task", send)

    from app.config import get_settings
    monkeypatch.setenv("SHADOW_ENABLED", "false")
    get_settings.cache_clear()

    await shadow_module.enqueue_shadow(ctx, response)
    send.assert_not_called()


async def test_enqueue_shadow_failure_does_not_raise(monkeypatch, ctx, response):
    """Celery-брокер недоступен → WARNING, но исключение не пробрасывается."""
    shadow_char = SimpleNamespace(id=99)
    _patch_db_shadow_char(monkeypatch, shadow_char=shadow_char)

    def raise_broker(*a, **kw):
        raise ConnectionError("broker down")

    monkeypatch.setattr(shadow_module.celery_app, "send_task", raise_broker)

    # Не должно выкинуть
    await shadow_module.enqueue_shadow(ctx, response)
