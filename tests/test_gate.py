"""Тесты gate: дедупликация и admin-команды /bot on|off."""
from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from app.pipeline import gate


# ── Дедупликация (Redis primary path) ──────────────────────────────────


async def test_is_duplicate_first_call_false_second_true(fake_redis):
    mid = "mid_dedup_1"
    assert await gate.is_duplicate(mid) is False
    assert await gate.is_duplicate(mid) is True


async def test_is_duplicate_different_mids_independent(fake_redis):
    assert await gate.is_duplicate("mid_a") is False
    assert await gate.is_duplicate("mid_b") is False
    assert await gate.is_duplicate("mid_a") is True
    assert await gate.is_duplicate("mid_b") is True


# ── /bot off | on (admin override) ─────────────────────────────────────


@pytest.fixture
def mock_db_session(monkeypatch):
    """Подменяет get_db_session на async-context, отдающий MagicMock."""
    fake_session = AsyncMock()

    @asynccontextmanager
    async def _fake_get_db_session():
        yield fake_session

    monkeypatch.setattr(gate, "get_db_session", _fake_get_db_session)
    return fake_session


async def test_bot_off_admin_marks_session_paused(monkeypatch, fake_redis, mock_db_session):
    update_calls = []

    async def fake_update(_db, session_id, **fields):
        update_calls.append((session_id, fields))

    monkeypatch.setattr(gate, "update_session", fake_update)

    result = await gate.check_bot_commands(
        text="/bot off", session_id=42, sender_ig_id="admin_ig_id_1"
    )

    assert result == "pause"
    assert update_calls == [(42, {"bot_status": "paused"})]
    # Кэш паузы взведён
    assert await fake_redis.exists("session:paused:42") == 1


async def test_bot_on_admin_clears_pause(monkeypatch, fake_redis, mock_db_session):
    await fake_redis.setex("session:paused:7", 3600, "1")

    async def fake_update(_db, session_id, **fields):  # noqa: ARG001
        return None

    monkeypatch.setattr(gate, "update_session", fake_update)

    result = await gate.check_bot_commands(
        text="/bot on", session_id=7, sender_ig_id="admin_ig_id_1"
    )

    assert result == "resume"
    assert await fake_redis.exists("session:paused:7") == 0


async def test_bot_off_non_admin_ignored(monkeypatch, fake_redis):
    # Если бы код полез в БД — упало бы; проверяем, что не лезет.
    called = False

    async def fake_update(*_a, **_kw):
        nonlocal called
        called = True

    monkeypatch.setattr(gate, "update_session", fake_update)

    result = await gate.check_bot_commands(
        text="/bot off", session_id=99, sender_ig_id="random_user_999"
    )

    assert result is None
    assert called is False


async def test_regular_message_not_a_command(monkeypatch, fake_redis):
    async def fake_update(*_a, **_kw):
        raise AssertionError("update_session should not be called")

    monkeypatch.setattr(gate, "update_session", fake_update)

    result = await gate.check_bot_commands(
        text="привет", session_id=1, sender_ig_id="admin_ig_id_1"
    )
    assert result is None


async def test_resume_targeted_admin_clears_pause(monkeypatch, fake_redis, mock_db_session):
    """/resume <id> от админа снимает паузу с конкретной сессии (BUG-004)."""
    await fake_redis.setex("session:paused:55", 3600, "1")
    updates: list[tuple[int, dict]] = []

    async def fake_update(_db, session_id, **fields):
        updates.append((session_id, fields))

    monkeypatch.setattr(gate, "update_session", fake_update)

    result = await gate.check_bot_commands(
        text="/resume 55", session_id=1, sender_ig_id="admin_ig_id_1"
    )

    assert result == "resume"
    assert updates == [(55, {"bot_status": "active"})]
    assert await fake_redis.exists("session:paused:55") == 0


async def test_resume_non_admin_ignored(monkeypatch, fake_redis):
    async def fake_update(*_a, **_kw):
        raise AssertionError("update_session should not be called")

    monkeypatch.setattr(gate, "update_session", fake_update)

    result = await gate.check_bot_commands(
        text="/resume 55", session_id=1, sender_ig_id="random_user"
    )
    assert result is None
