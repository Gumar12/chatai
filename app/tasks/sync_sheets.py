"""Односторонняя выгрузка appointments и complaints в Google Sheets.

Канон: 1-core/state.md §«sync_sheets.py» + 3-yellow/integrations.md §«Google Sheets API».
Алгоритм: SELECT WHERE synced_to_sheets=false LIMIT 100 → append_rows → UPDATE synced=true.
Append-only: изменение статуса после первой выгрузки не отражается (см. stage-2.5).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, update

from app.config import get_settings
from app.db.models import Appointment, Complaint, Doctor, User
from app.db.session import dispose_engine, get_sessionmaker, init_engine
from app.integrations import google_sheets
from app.logging import get_logger, setup_logging
from app.tasks.celery_app import celery_app

setup_logging()
log = get_logger(__name__)

APPOINTMENTS_SHEET = "Appointments"
APPOINTMENTS_HEADERS = [
    "created_at",
    "client_name",
    "ig_username",
    "doctor",
    "date",
    "time",
    "duration",
    "status",
]

COMPLAINTS_SHEET = "Complaints"
COMPLAINTS_HEADERS = ["created_at", "client_name", "summary", "resolved"]

BATCH_LIMIT = 100


def _to_clinic_tz(dt: datetime | None) -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    tz = ZoneInfo(get_settings().CLINIC_TZ)
    return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def _client_name(user: User) -> str:
    return user.name or "без имени"


def _ig_username(user: User) -> str:
    meta = user.metadata_ or {}
    return meta.get("ig_username") or user.ig_user_id


# ── Appointments ───────────────────────────────────────────────────────


async def _fetch_pending_appointments() -> list[tuple[Appointment, User, Doctor]]:
    sm = get_sessionmaker()
    async with sm() as session:
        stmt = (
            select(Appointment, User, Doctor)
            .join(User, Appointment.user_id == User.id)
            .join(Doctor, Appointment.doctor_id == Doctor.id)
            .where(Appointment.synced_to_sheets.is_(False))
            .order_by(Appointment.id)
            .limit(BATCH_LIMIT)
        )
        result = await session.execute(stmt)
        return [(a, u, d) for a, u, d in result.all()]


async def _mark_appointments_synced(ids: list[int]) -> None:
    if not ids:
        return
    sm = get_sessionmaker()
    async with sm() as session:
        await session.execute(
            update(Appointment)
            .where(Appointment.id.in_(ids))
            .values(synced_to_sheets=True)
        )
        await session.commit()


def _appointment_row(a: Appointment, u: User, d: Doctor) -> list[Any]:
    return [
        _to_clinic_tz(a.created_at),
        _client_name(u),
        _ig_username(u),
        d.name,
        a.appointment_date.isoformat() if a.appointment_date else "",
        a.appointment_time.strftime("%H:%M") if a.appointment_time else "",
        a.duration_min,
        a.status,
    ]


async def _sync_appointments() -> dict[str, int]:
    init_engine()
    try:
        pending = await _fetch_pending_appointments()
        if not pending:
            return {"synced": 0}
        rows = [_appointment_row(a, u, d) for a, u, d in pending]
        ids = [a.id for a, _, _ in pending]

        ss = google_sheets.get_spreadsheet()
        ws = google_sheets.get_or_create_worksheet(ss, APPOINTMENTS_SHEET, APPOINTMENTS_HEADERS)
        google_sheets.append_rows_batch(ws, rows)

        await _mark_appointments_synced(ids)
        return {"synced": len(ids)}
    finally:
        await dispose_engine()


# ── Complaints ─────────────────────────────────────────────────────────


async def _fetch_pending_complaints() -> list[tuple[Complaint, User]]:
    sm = get_sessionmaker()
    async with sm() as session:
        stmt = (
            select(Complaint, User)
            .join(User, Complaint.user_id == User.id)
            .where(Complaint.synced_to_sheets.is_(False))
            .order_by(Complaint.id)
            .limit(BATCH_LIMIT)
        )
        result = await session.execute(stmt)
        return [(c, u) for c, u in result.all()]


async def _mark_complaints_synced(ids: list[int]) -> None:
    if not ids:
        return
    sm = get_sessionmaker()
    async with sm() as session:
        await session.execute(
            update(Complaint).where(Complaint.id.in_(ids)).values(synced_to_sheets=True)
        )
        await session.commit()


def _complaint_row(c: Complaint, u: User) -> list[Any]:
    return [
        _to_clinic_tz(c.created_at),
        _client_name(u),
        c.summary,
        bool(c.resolved),
    ]


async def _sync_complaints() -> dict[str, int]:
    init_engine()
    try:
        pending = await _fetch_pending_complaints()
        if not pending:
            return {"synced": 0}
        rows = [_complaint_row(c, u) for c, u in pending]
        ids = [c.id for c, _ in pending]

        ss = google_sheets.get_spreadsheet()
        ws = google_sheets.get_or_create_worksheet(ss, COMPLAINTS_SHEET, COMPLAINTS_HEADERS)
        google_sheets.append_rows_batch(ws, rows)

        await _mark_complaints_synced(ids)
        return {"synced": len(ids)}
    finally:
        await dispose_engine()


# ── Celery tasks ───────────────────────────────────────────────────────


def _handle_api_error(task: Any, exc: Exception, target: str) -> dict[str, Any]:
    """Классифицируем APIError. Возвращает dict или пробрасывает retry."""
    import gspread

    status = None
    if isinstance(exc, gspread.exceptions.APIError):
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None)

    if status == 429:
        countdown = 60 * (2 ** task.request.retries)
        log.warning("sheets_quota_exceeded", target=target, retry_in=countdown)
        raise task.retry(exc=exc, countdown=countdown)

    if status == 403:
        log.error(
            "sheets_forbidden",
            target=target,
            hint="share spreadsheet with service account email as Editor",
            error=str(exc),
        )
        return {"error": "forbidden"}

    # 5xx / network / прочее — стандартный retry
    log.warning("sheets_transient_error", target=target, status=status, error=str(exc))
    raise task.retry(exc=exc)


@celery_app.task(
    bind=True,
    name="app.tasks.sync_sheets.sync_appointments",
    max_retries=3,
    default_retry_delay=60,
)
def sync_appointments(self):
    if not google_sheets.is_enabled():
        log.info("sync_skipped", reason="disabled", target="appointments")
        return {"skipped": True}
    try:
        result = asyncio.run(_sync_appointments())
        log.info("sync_done", target="appointments", **result)
        return result
    except Exception as e:
        import gspread
        if isinstance(e, gspread.exceptions.APIError):
            return _handle_api_error(self, e, "appointments")
        log.error("sync_failed", target="appointments", error=str(e))
        return {"error": "failed"}


@celery_app.task(
    bind=True,
    name="app.tasks.sync_sheets.sync_complaints",
    max_retries=3,
    default_retry_delay=60,
)
def sync_complaints(self):
    if not google_sheets.is_enabled():
        log.info("sync_skipped", reason="disabled", target="complaints")
        return {"skipped": True}
    try:
        result = asyncio.run(_sync_complaints())
        log.info("sync_done", target="complaints", **result)
        return result
    except Exception as e:
        import gspread
        if isinstance(e, gspread.exceptions.APIError):
            return _handle_api_error(self, e, "complaints")
        log.error("sync_failed", target="complaints", error=str(e))
        return {"error": "failed"}
