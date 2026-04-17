from __future__ import annotations

import asyncio
import time
from datetime import date as date_type
from datetime import datetime, timedelta
from datetime import time as time_type
from typing import Any, Awaitable, Callable

from pydantic import BaseModel
from redis.exceptions import RedisError

from app.cache.redis import get_redis
from app.db import operations as db_ops
from app.db.rag import embed_text, rag_search
from app.db.session import get_db_session
from app.logging import get_logger
from app.pipeline.types import PipelineContext, ToolCall

log = get_logger(__name__)


_NEAREST_WINDOW_MIN = 120
_NEAREST_STEP_MIN = 30
_NEAREST_LIMIT = 3


class ToolResult(BaseModel):
    call_id: str
    name: str
    result: dict
    error: str | None = None


# ── helpers ────────────────────────────────────────────────────────────


def _parse_date(value: str) -> date_type:
    return datetime.strptime(value, "%Y-%m-%d").date()


def _parse_time(value: str) -> time_type:
    return datetime.strptime(value, "%H:%M").time()


def _time_to_minutes(t: time_type) -> int:
    return t.hour * 60 + t.minute


def _minutes_to_time(m: int) -> time_type:
    return time_type(hour=(m // 60) % 24, minute=m % 60)


def _within_hours(t: time_type, open_t: time_type, close_t: time_type) -> bool:
    return open_t <= t <= close_t


_WEEKDAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _doctor_works_on(doctor, appt_date: date_type, appt_time: time_type) -> bool:
    """Проверяет что у врача есть рабочий интервал на этот день недели, покрывающий время.

    doctor.schedule — jsonb вида {"mon": [{"from": "09:00", "to": "18:00"}], ...}.
    Если schedule пуст/None → считаем что врач работает (отсутствие ограничений).
    """
    schedule = getattr(doctor, "schedule", None)
    if not isinstance(schedule, dict) or not schedule:
        return True  # расписание не задано — считаем без ограничений (legacy/тесты)
    day_key = _WEEKDAY_KEYS[appt_date.weekday()]
    intervals = schedule.get(day_key)
    if not intervals:
        return False  # schedule задан, но этот день не указан → врач не работает
    for interval in intervals:
        try:
            from_t = _parse_time(interval["from"])
            to_t = _parse_time(interval["to"])
        except (KeyError, ValueError):
            continue
        if _within_hours(appt_time, from_t, to_t):
            return True
    return False


async def _suggest_nearest_free(
    db,
    doctor_id: int,
    appt_date: date_type,
    target: time_type,
    open_t: time_type,
    close_t: time_type,
) -> list[str]:
    """Generate candidate slots around target within working hours, exclude taken."""
    target_min = _time_to_minutes(target)
    open_min = _time_to_minutes(open_t)
    close_min = _time_to_minutes(close_t)

    lo = max(open_min, target_min - _NEAREST_WINDOW_MIN)
    hi = min(close_min, target_min + _NEAREST_WINDOW_MIN)

    # snap lo up to the next step boundary (relative to open_min)
    offset = (lo - open_min) % _NEAREST_STEP_MIN
    if offset:
        lo += _NEAREST_STEP_MIN - offset

    candidates_min = [m for m in range(lo, hi + 1, _NEAREST_STEP_MIN) if m != target_min]

    free: list[tuple[int, str]] = []
    for cand in candidates_min:
        cand_t = _minutes_to_time(cand)
        is_free = await db_ops.check_slot_available(db, doctor_id, appt_date, cand_t)
        if is_free:
            free.append((abs(cand - target_min), cand_t.strftime("%H:%M")))

    free.sort(key=lambda pair: pair[0])
    return [t for _, t in free[:_NEAREST_LIMIT]]


async def _invalidate_schedule_cache(doctor_id: int, appt_date: date_type) -> None:
    try:
        redis = get_redis()
    except RuntimeError:
        return
    try:
        await redis.delete(f"schedule:doctor:{doctor_id}:{appt_date.isoformat()}")
    except RedisError as e:
        log.warning(
            "schedule_cache_invalidate_failed",
            doctor_id=doctor_id,
            date=appt_date.isoformat(),
            error=str(e),
        )


# ── tools ──────────────────────────────────────────────────────────────


async def check_availability(
    ctx: PipelineContext,
    doctor_id: int,
    date: str,
    time: str,
    **_: Any,
) -> dict:
    appt_date = _parse_date(date)
    appt_time = _parse_time(time)

    async with get_db_session() as db:
        schedule = await db_ops.get_clinic_hours(db, appt_date)
        if schedule is None or schedule.is_holiday:
            return {"available": False, "reason": "clinic_closed"}

        open_t = schedule.open_time
        close_t = schedule.close_time
        if open_t is None or close_t is None:
            return {"available": False, "reason": "clinic_closed"}

        if not _within_hours(appt_time, open_t, close_t):
            return {
                "available": False,
                "reason": "outside_hours",
                "open": open_t.strftime("%H:%M"),
                "close": close_t.strftime("%H:%M"),
            }

        doctor = await db_ops.get_doctor(db, doctor_id)
        if doctor is None or doctor.active is False:
            return {"available": False, "reason": "doctor_unavailable"}

        # Проверяем рабочие часы КОНКРЕТНОГО врача (doctors.schedule), а не только
        # часы клиники. BUG-010: иначе бронь к Ивановой на 19:00 в пятницу проходила,
        # хотя она в пт работает только 09:00–14:00.
        if not _doctor_works_on(doctor, appt_date, appt_time):
            return {
                "available": False,
                "reason": "doctor_not_working",
                "doctor_name": doctor.name,
            }

        is_free = await db_ops.check_slot_available(db, doctor_id, appt_date, appt_time)
        if not is_free:
            nearest = await _suggest_nearest_free(
                db, doctor_id, appt_date, appt_time, open_t, close_t
            )
            return {
                "available": False,
                "reason": "slot_taken",
                "nearest_free": nearest,
            }

        return {
            "available": True,
            "doctor_name": doctor.name,
            "date": appt_date.isoformat(),
            "time": appt_time.strftime("%H:%M"),
        }


async def book_appointment(
    ctx: PipelineContext,
    doctor_id: int,
    date: str,
    time: str,
    user_id: int | None = None,  # игнорируется, оставлено для совместимости со старой схемой
    duration_min: int | None = None,
    duration: int | None = None,
    **_: Any,
) -> dict:
    appt_date = _parse_date(date)
    appt_time = _parse_time(time)
    if ctx.dry_run:
        # Shadow-mode: не создаём реальную запись, возвращаем мок-результат.
        return {
            "success": True,
            "appointment_id": "dry-run-mock",
            "doctor_name": None,
            "date": appt_date.isoformat(),
            "time": appt_time.strftime("%H:%M"),
            "duration": duration_min or duration or 60,
            "dry_run": True,
        }
    # user_id всегда из контекста: LLM не знает реальный ID и раньше галлюцинировал
    # его → FK violation → IntegrityError → ложный "slot_taken" (BUG-008).
    effective_user_id = ctx.user_id
    if effective_user_id is None:
        return {"success": False, "error": "user_unknown", "message": "Не удалось определить пользователя"}

    # Double-check availability (cheap pre-flight, surfaces clinic_closed/outside_hours nicely)
    pre = await check_availability(ctx, doctor_id=doctor_id, date=date, time=time)
    blocking_reasons = {"clinic_closed", "outside_hours", "doctor_unavailable", "doctor_not_working"}
    if pre.get("available") is False and pre.get("reason") in blocking_reasons:
        messages = {
            "outside_hours": "Время вне рабочих часов клиники",
            "doctor_not_working": f"{pre.get('doctor_name', 'Врач')} не работает в это время",
            "clinic_closed": "Клиника закрыта в этот день",
            "doctor_unavailable": "Врач недоступен",
        }
        return {
            "success": False,
            "error": pre.get("reason"),
            "message": messages.get(pre.get("reason"), "Запись недоступна"),
        }

    effective_duration = duration_min or duration
    if effective_duration is None:
        async with get_db_session() as db:
            doctor = await db_ops.get_doctor(db, doctor_id)
        effective_duration = (doctor.consultation_duration_min if doctor else None) or 60

    try:
        async with get_db_session() as db:
            appointment = await db_ops.book_appointment(
                db,
                user_id=effective_user_id,
                doctor_id=doctor_id,
                date=appt_date,
                time=appt_time,
                duration=effective_duration,
            )
            doctor = await db_ops.get_doctor(db, doctor_id)
    except db_ops.SlotTakenError:
        return {
            "success": False,
            "error": "slot_taken",
            "message": "Это время только что заняли",
        }

    await _invalidate_schedule_cache(doctor_id, appt_date)

    return {
        "success": True,
        "appointment_id": appointment.id,
        "doctor_name": doctor.name if doctor else None,
        "date": appt_date.isoformat(),
        "time": appt_time.strftime("%H:%M"),
        "duration": effective_duration,
    }


async def log_complaint(
    ctx: PipelineContext,
    summary: str,
    **_: Any,
) -> dict:
    if ctx.session_id is None or ctx.user_id is None:
        return {"logged": False, "error": "session_unknown"}

    if ctx.dry_run:
        # Shadow-mode: не создаём жалобу и не переводим сессию в complaint.
        return {"logged": True, "complaint_id": "dry-run-mock", "dry_run": True}

    async with get_db_session() as db:
        complaint = await db_ops.insert_complaint(
            db,
            session_id=ctx.session_id,
            user_id=ctx.user_id,
            summary=summary,
        )
        await db_ops.update_session(
            db,
            ctx.session_id,
            bot_status="complaint",
            current_stage="complaint",
        )

    try:
        redis = get_redis()
        await redis.setex(f"session:paused:{ctx.session_id}", 3600, "1")
    except (RuntimeError, RedisError) as e:
        log.warning("complaint_pause_cache_failed", session_id=ctx.session_id, error=str(e))

    return {"logged": True, "complaint_id": complaint.id}


async def search_knowledge(
    ctx: PipelineContext,
    query: str,
    category: str | None = None,
    **_: Any,
) -> dict:
    embedding = await embed_text(query)
    async with get_db_session() as db:
        docs = await rag_search(db, embedding, limit=3, category=category)

    if not docs:
        return {"results": [], "message": "Нет данных по запросу"}

    return {
        "results": [
            {
                "title": doc.title or "",
                "content": doc.content,
                "category": doc.category,
            }
            for doc in docs
        ]
    }


# ── dispatch ───────────────────────────────────────────────────────────


_Handler = Callable[..., Awaitable[dict]]

TOOL_DISPATCH: dict[str, _Handler] = {
    "check_availability": check_availability,
    "book_appointment": book_appointment,
    "log_complaint": log_complaint,
    "search_knowledge": search_knowledge,
}


async def execute(call: ToolCall, ctx: PipelineContext) -> ToolResult:
    handler = TOOL_DISPATCH.get(call.name)
    started = time.monotonic()

    if handler is None:
        log.warning("tool_unknown", tool_name=call.name, call_id=call.call_id)
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            result={"error": "unknown_tool"},
            error="unknown_tool",
        )

    try:
        result_dict = await handler(ctx=ctx, **(call.arguments or {}))
        duration_ms = round((time.monotonic() - started) * 1000, 2)
        log.info(
            "tool_executed",
            tool_name=call.name,
            call_id=call.call_id,
            session_id=ctx.session_id,
            duration_ms=duration_ms,
            success=True,
            args=call.arguments,
            result=result_dict,
        )
        return ToolResult(call_id=call.call_id, name=call.name, result=result_dict)
    except Exception as e:
        duration_ms = round((time.monotonic() - started) * 1000, 2)
        log.exception(
            "tool_failed",
            tool_name=call.name,
            call_id=call.call_id,
            session_id=ctx.session_id,
            duration_ms=duration_ms,
            error=str(e),
        )
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            result={"error": "tool_execution_failed", "detail": str(e)},
            error=str(e),
        )


async def execute_all(calls: list[ToolCall], ctx: PipelineContext) -> list[ToolResult]:
    if not calls:
        return []
    return await asyncio.gather(*(execute(c, ctx) for c in calls))
