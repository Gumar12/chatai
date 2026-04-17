from __future__ import annotations

from datetime import date as date_type
from datetime import datetime, timedelta, timezone
from datetime import time as time_type

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.models import (
    AdminAlert,
    Appointment,
    Character,
    ChatSession,
    ClinicSchedule,
    Complaint,
    Doctor,
    FunnelEvent,
    Message,
    ProcessedWebhook,
    ShadowEvaluation,
    User,
)


class SlotTakenError(Exception):
    pass


# ── Users ──────────────────────────────────────────────────────────────


async def upsert_user(
    session: AsyncSession,
    ig_user_id: str,
    metadata: dict | None = None,
) -> User:
    values: dict = {"ig_user_id": ig_user_id, "last_seen": datetime.now(timezone.utc)}
    if metadata:
        values["metadata_"] = metadata

    stmt = insert(User).values(**values)

    update_set: dict = {"last_seen": datetime.now(timezone.utc)}
    if metadata:
        # Merge new metadata into existing via jsonb || operator
        update_set["metadata_"] = User.metadata_.concat(metadata)

    stmt = stmt.on_conflict_do_update(index_elements=["ig_user_id"], set_=update_set)
    stmt = stmt.returning(User)

    result = await session.execute(stmt)
    user = result.scalar_one()
    await session.commit()
    return user


async def get_user_by_ig(session: AsyncSession, ig_user_id: str) -> User | None:
    result = await session.execute(
        select(User).where(User.ig_user_id == ig_user_id)
    )
    return result.scalar_one_or_none()


# ── Sessions ───────────────────────────────────────────────────────────


async def get_or_create_session(
    session: AsyncSession,
    user_id: int,
    with_character: bool = True,
) -> ChatSession:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)

    stmt = select(ChatSession).where(
        ChatSession.user_id == user_id,
        ChatSession.bot_status.notin_(["dropout", "success"]),
        ChatSession.created_at >= cutoff,
    ).order_by(ChatSession.updated_at.desc())

    result = await session.execute(stmt)
    existing = result.scalar_one_or_none()

    if existing:
        return existing

    # Assign character via weighted random (traffic_share)
    character_id = None
    if with_character:
        char_result = await session.execute(
            select(Character.id).where(
                Character.is_active == True,  # noqa: E712
                Character.is_shadow == False,  # noqa: E712
            ).order_by(Character.traffic_share.desc()).limit(1)
        )
        char_row = char_result.scalar_one_or_none()
        if char_row:
            character_id = char_row

    new_session = ChatSession(user_id=user_id, character_id=character_id)
    session.add(new_session)
    await session.commit()
    await session.refresh(new_session)
    return new_session


async def get_session(session: AsyncSession, session_id: int) -> ChatSession | None:
    result = await session.execute(
        select(ChatSession).where(ChatSession.id == session_id)
    )
    return result.scalar_one_or_none()


async def get_session_by_ig_user(
    session: AsyncSession, ig_user_id: str
) -> ChatSession | None:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    result = await session.execute(
        select(ChatSession)
        .join(User, ChatSession.user_id == User.id)
        .where(
            User.ig_user_id == ig_user_id,
            ChatSession.bot_status.notin_(["dropout", "success"]),
            ChatSession.created_at >= cutoff,
        )
        .order_by(ChatSession.updated_at.desc())
    )
    return result.scalar_one_or_none()


async def update_session(
    session: AsyncSession, session_id: int, **fields
) -> None:
    fields["updated_at"] = datetime.now(timezone.utc)
    await session.execute(
        update(ChatSession).where(ChatSession.id == session_id).values(**fields)
    )
    await session.commit()


# ── Characters ─────────────────────────────────────────────────────────


async def load_character(session: AsyncSession, character_id: int) -> Character:
    result = await session.execute(
        select(Character).where(Character.id == character_id)
    )
    character = result.scalar_one_or_none()
    if character is None:
        raise ValueError(f"Character {character_id} not found")
    return character


async def get_character_by_id(
    session: AsyncSession, character_id: int
) -> Character | None:
    """None-safe вариант load_character (stage 2.4)."""
    result = await session.execute(
        select(Character).where(Character.id == character_id)
    )
    return result.scalar_one_or_none()


async def get_active_characters(
    session: AsyncSession, is_shadow: bool = False
) -> list[Character]:
    result = await session.execute(
        select(Character).where(
            Character.is_active == True,  # noqa: E712
            Character.is_shadow == is_shadow,
        )
    )
    return list(result.scalars().all())


async def list_active_characters(session: AsyncSession) -> list[Character]:
    """Активные не-shadow characters — источник для A/B bucket (stage 2.4)."""
    return await get_active_characters(session, is_shadow=False)


async def get_shadow_character(session: AsyncSession) -> Character | None:
    """Первый активный shadow-персонаж (для параллельной оценки)."""
    result = await session.execute(
        select(Character).where(
            Character.is_active == True,  # noqa: E712
            Character.is_shadow == True,  # noqa: E712
        ).limit(1)
    )
    return result.scalar_one_or_none()


async def insert_shadow_evaluation(
    session: AsyncSession,
    session_id: int,
    user_message: str,
    primary_character_id: int | None,
    primary_response: dict,
    shadow_character_id: int | None,
    shadow_response: dict,
) -> ShadowEvaluation:
    row = ShadowEvaluation(
        session_id=session_id,
        user_message=user_message,
        primary_character_id=primary_character_id,
        primary_response=primary_response,
        shadow_character_id=shadow_character_id,
        shadow_response=shadow_response,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


# ── Messages ───────────────────────────────────────────────────────────


async def get_messages(
    session: AsyncSession,
    session_id: int,
    limit: int = 20,
    order: str = "asc",
) -> list[Message]:
    stmt = select(Message).where(Message.session_id == session_id)
    if order == "desc":
        stmt = stmt.order_by(Message.created_at.desc())
    else:
        stmt = stmt.order_by(Message.created_at.asc())
    stmt = stmt.limit(limit)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def insert_message(
    session: AsyncSession,
    session_id: int,
    role: str,
    content: str,
    ig_message_id: str | None = None,
    tool_calls: dict | None = None,
) -> Message:
    msg = Message(
        session_id=session_id,
        role=role,
        content=content,
        ig_message_id=ig_message_id,
        tool_calls=tool_calls,
    )
    session.add(msg)
    await session.commit()
    await session.refresh(msg)
    return msg


# ── Appointments ───────────────────────────────────────────────────────


async def check_slot_available(
    session: AsyncSession,
    doctor_id: int,
    date: date_type,
    time: time_type,
) -> bool:
    result = await session.execute(
        select(Appointment.id).where(
            Appointment.doctor_id == doctor_id,
            Appointment.appointment_date == date,
            Appointment.appointment_time == time,
            Appointment.status != "cancelled",
        )
    )
    return result.scalar_one_or_none() is None


async def book_appointment(
    session: AsyncSession,
    user_id: int,
    doctor_id: int,
    date: date_type,
    time: time_type,
    duration: int = 60,
) -> Appointment:
    # Check slot with FOR UPDATE NOWAIT to detect race conditions
    existing = await session.execute(
        select(Appointment)
        .where(
            Appointment.doctor_id == doctor_id,
            Appointment.appointment_date == date,
            Appointment.appointment_time == time,
            Appointment.status != "cancelled",
        )
        .with_for_update(nowait=True)
    )
    if existing.scalar_one_or_none() is not None:
        raise SlotTakenError(f"Slot {date} {time} for doctor {doctor_id} is taken")

    appointment = Appointment(
        user_id=user_id,
        doctor_id=doctor_id,
        appointment_date=date,
        appointment_time=time,
        duration_min=duration,
    )
    session.add(appointment)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise SlotTakenError(f"Slot {date} {time} for doctor {doctor_id} is taken")
    await session.refresh(appointment)
    return appointment


async def cancel_appointment(
    session: AsyncSession, appointment_id: int
) -> bool:
    result = await session.execute(
        update(Appointment)
        .where(Appointment.id == appointment_id, Appointment.status == "booked")
        .values(status="cancelled")
    )
    await session.commit()
    return result.rowcount > 0


async def get_user_appointments(
    session: AsyncSession, user_id: int
) -> list[Appointment]:
    result = await session.execute(
        select(Appointment)
        .where(Appointment.user_id == user_id)
        .order_by(Appointment.appointment_date, Appointment.appointment_time)
    )
    return list(result.scalars().all())


# ── Doctors ────────────────────────────────────────────────────────────


async def get_active_doctors(session: AsyncSession) -> list[Doctor]:
    result = await session.execute(
        select(Doctor).where(Doctor.active == True)  # noqa: E712
    )
    return list(result.scalars().all())


async def get_doctor(session: AsyncSession, doctor_id: int) -> Doctor | None:
    result = await session.execute(
        select(Doctor).where(Doctor.id == doctor_id)
    )
    return result.scalar_one_or_none()


# ── Funnel ─────────────────────────────────────────────────────────────


async def insert_funnel_event(
    session: AsyncSession,
    session_id: int,
    stage: str,
    metadata: dict | None = None,
) -> FunnelEvent:
    event = FunnelEvent(
        session_id=session_id,
        stage=stage,
        metadata_=metadata or {},
    )
    session.add(event)
    await session.commit()
    await session.refresh(event)
    return event


# ── Complaints ─────────────────────────────────────────────────────────


async def insert_complaint(
    session: AsyncSession,
    session_id: int,
    user_id: int,
    summary: str,
) -> Complaint:
    complaint = Complaint(
        session_id=session_id,
        user_id=user_id,
        summary=summary,
    )
    session.add(complaint)
    await session.commit()
    await session.refresh(complaint)
    return complaint


# ── Admin alerts ───────────────────────────────────────────────────────


async def insert_admin_alert(
    session: AsyncSession,
    session_id: int | None,
    reason: str,
    excerpt: str | None = None,
) -> AdminAlert:
    alert = AdminAlert(session_id=session_id, reason=reason, excerpt=excerpt)
    session.add(alert)
    await session.commit()
    await session.refresh(alert)
    return alert


# ── Clinic schedule ────────────────────────────────────────────────────


async def get_clinic_hours(
    session: AsyncSession, date: date_type
) -> ClinicSchedule | None:
    # Priority: specific date override first
    result = await session.execute(
        select(ClinicSchedule).where(ClinicSchedule.date == date)
    )
    row = result.scalar_one_or_none()
    if row:
        return row

    # Fallback to weekday template
    weekday = date.weekday()
    result = await session.execute(
        select(ClinicSchedule).where(
            ClinicSchedule.weekday == weekday,
            ClinicSchedule.date.is_(None),
        )
    )
    return result.scalar_one_or_none()


# ── Processed webhooks ─────────────────────────────────────────────────


async def insert_webhook_if_new(
    session: AsyncSession, message_id: str
) -> bool:
    """Returns True if inserted (new), False if already existed."""
    stmt = insert(ProcessedWebhook).values(message_id=message_id)
    stmt = stmt.on_conflict_do_nothing(index_elements=["message_id"])
    result = await session.execute(stmt)
    await session.commit()
    return result.rowcount > 0
