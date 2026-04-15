"""Тесты pipeline.tools — критические сценарии для phase-1."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, time, timezone
from unittest.mock import MagicMock

import pytest

from app.db import operations as db_ops_module
from app.pipeline import tools
from app.pipeline.types import IntentResult, PipelineContext, SessionState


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
        raw_text="хочу записаться",
        referral=None,
        quick_reply_payload=None,
        intent=IntentResult(intent="normal", source="keyword", reason=""),
        started_at=datetime.now(timezone.utc),
    )


@pytest.fixture
def patched_db(monkeypatch):
    """Подменяет get_db_session в tools на async-контекст с пустой заглушкой."""
    fake_session = MagicMock()

    @asynccontextmanager
    async def _fake_get_db_session():
        yield fake_session

    monkeypatch.setattr(tools, "get_db_session", _fake_get_db_session)
    return fake_session


# ── check_availability ────────────────────────────────────────────────


async def test_check_availability_holiday_returns_clinic_closed(monkeypatch, patched_db, ctx):
    schedule = MagicMock()
    schedule.is_holiday = True
    schedule.open_time = None
    schedule.close_time = None

    async def fake_get_clinic_hours(_db, _date):
        return schedule

    monkeypatch.setattr(tools.db_ops, "get_clinic_hours", fake_get_clinic_hours)

    result = await tools.check_availability(
        ctx, doctor_id=1, date="2026-04-20", time="10:00"
    )

    assert result == {"available": False, "reason": "clinic_closed"}


async def test_check_availability_outside_hours(monkeypatch, patched_db, ctx):
    schedule = MagicMock()
    schedule.is_holiday = False
    schedule.open_time = time(9, 0)
    schedule.close_time = time(18, 0)

    async def fake_get_clinic_hours(_db, _date):
        return schedule

    monkeypatch.setattr(tools.db_ops, "get_clinic_hours", fake_get_clinic_hours)

    result = await tools.check_availability(
        ctx, doctor_id=1, date="2026-04-20", time="22:00"
    )

    assert result["available"] is False
    assert result["reason"] == "outside_hours"


async def test_check_availability_no_schedule_row(monkeypatch, patched_db, ctx):
    async def fake_get_clinic_hours(_db, _date):
        return None

    monkeypatch.setattr(tools.db_ops, "get_clinic_hours", fake_get_clinic_hours)

    result = await tools.check_availability(
        ctx, doctor_id=1, date="2026-04-20", time="10:00"
    )
    assert result == {"available": False, "reason": "clinic_closed"}


# ── book_appointment: SlotTakenError → success=False ───────────────────


async def test_book_appointment_slot_taken_returns_friendly_error(
    monkeypatch, patched_db, ctx
):
    # Pre-flight check_availability должен сказать "доступно",
    # чтобы код пошёл в реальный db_ops.book_appointment.
    schedule = MagicMock()
    schedule.is_holiday = False
    schedule.open_time = time(9, 0)
    schedule.close_time = time(18, 0)

    doctor = MagicMock()
    doctor.name = "Иванова"
    doctor.active = True
    doctor.consultation_duration_min = 60

    async def fake_get_clinic_hours(_db, _date):
        return schedule

    async def fake_get_doctor(_db, _doctor_id):
        return doctor

    async def fake_check_slot(_db, _doctor_id, _date, _time):
        return True  # для pre-flight check_availability — слот свободен

    async def fake_book(_db, **_kw):
        raise db_ops_module.SlotTakenError("race")

    monkeypatch.setattr(tools.db_ops, "get_clinic_hours", fake_get_clinic_hours)
    monkeypatch.setattr(tools.db_ops, "get_doctor", fake_get_doctor)
    monkeypatch.setattr(tools.db_ops, "check_slot_available", fake_check_slot)
    monkeypatch.setattr(tools.db_ops, "book_appointment", fake_book)

    result = await tools.book_appointment(
        ctx, doctor_id=1, date="2026-04-20", time="10:00"
    )

    assert result["success"] is False
    assert result["error"] == "slot_taken"
    assert "message" in result


async def test_book_appointment_success_returns_appointment_id(
    monkeypatch, patched_db, ctx
):
    schedule = MagicMock()
    schedule.is_holiday = False
    schedule.open_time = time(9, 0)
    schedule.close_time = time(18, 0)

    doctor = MagicMock()
    doctor.name = "Иванова"
    doctor.active = True
    doctor.consultation_duration_min = 60

    appointment = MagicMock()
    appointment.id = 555

    async def fake_get_clinic_hours(_db, _date):
        return schedule

    async def fake_get_doctor(_db, _doctor_id):
        return doctor

    async def fake_check_slot(_db, _doctor_id, _date, _time):
        return True

    async def fake_book(_db, **_kw):
        return appointment

    async def fake_invalidate(*_a, **_kw):
        return None

    monkeypatch.setattr(tools.db_ops, "get_clinic_hours", fake_get_clinic_hours)
    monkeypatch.setattr(tools.db_ops, "get_doctor", fake_get_doctor)
    monkeypatch.setattr(tools.db_ops, "check_slot_available", fake_check_slot)
    monkeypatch.setattr(tools.db_ops, "book_appointment", fake_book)
    monkeypatch.setattr(tools, "_invalidate_schedule_cache", fake_invalidate)

    result = await tools.book_appointment(
        ctx, doctor_id=1, date="2026-04-20", time="10:00"
    )

    assert result["success"] is True
    assert result["appointment_id"] == 555
    assert result["doctor_name"] == "Иванова"
    assert result["duration"] == 60
