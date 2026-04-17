from __future__ import annotations

from datetime import date as date_type
from datetime import datetime
from datetime import time as time_type
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BIGINT,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index("idx_users_ig", "ig_user_id"),
    )
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    ig_user_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str | None] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(255))
    first_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONB, server_default=text("'{}'::jsonb"))


class Doctor(Base):
    __tablename__ = "doctors"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    bio: Mapped[str | None] = mapped_column(Text)
    specialties: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    consultation_duration_min: Mapped[int | None] = mapped_column(Integer, server_default=text("60"))
    schedule: Mapped[dict | None] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    active: Mapped[bool | None] = mapped_column(Boolean, server_default=text("true"))


class Character(Base):
    __tablename__ = "characters"
    __table_args__ = (
        Index("idx_characters_active", "is_active", "traffic_share", postgresql_where=text("is_active = true")),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    personality: Mapped[str] = mapped_column(Text, nullable=False)
    scenario: Mapped[str | None] = mapped_column(Text)
    first_message: Mapped[str | None] = mapped_column(Text)
    example_dialogue: Mapped[str | None] = mapped_column(Text)
    post_history_instructions: Mapped[str | None] = mapped_column(Text)
    llm_config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    traffic_share: Mapped[Decimal | None] = mapped_column(Numeric(3, 2), server_default=text("0.0"))
    is_active: Mapped[bool | None] = mapped_column(Boolean, server_default=text("false"))
    is_shadow: Mapped[bool | None] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    __table_args__ = (
        CheckConstraint("bot_status IN ('active', 'paused', 'complaint')", name="bot_status_valid"),
        CheckConstraint(
            "current_stage IN ('greeting', 'intent_identified', 'time_negotiation', "
            "'confirmation', 'success', 'complaint', 'dropout')",
            name="current_stage_valid",
        ),
        Index("idx_sessions_user", "user_id"),
        Index("idx_sessions_status", "bot_status"),
    )
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    user_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    character_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("characters.id"))
    bot_status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'active'"))
    current_stage: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'greeting'"))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONB, server_default=text("'{}'::jsonb"))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant', 'system')", name="role_valid"),
        Index("idx_messages_session", "session_id", "created_at"),
        Index("idx_messages_ig_mid", "ig_message_id", unique=True, postgresql_where=text("ig_message_id IS NOT NULL")),
    )
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    session_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    ig_message_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    tool_calls: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        UniqueConstraint("doctor_id", "appointment_date", "appointment_time", name="unique_doctor_slot"),
        CheckConstraint(
            "status IN ('booked', 'confirmed', 'cancelled', 'completed', 'no_show')",
            name="status_valid",
        ),
        Index("idx_appointments_user", "user_id"),
        Index("idx_appointments_doctor_date", "doctor_id", "appointment_date"),
        Index("idx_appointments_sync", "synced_to_sheets", postgresql_where=text("synced_to_sheets = false")),
    )
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    user_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("users.id"), nullable=False)
    doctor_id: Mapped[int] = mapped_column(Integer, ForeignKey("doctors.id"), nullable=False)
    appointment_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    appointment_time: Mapped[time_type] = mapped_column(Time, nullable=False)
    duration_min: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("60"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'booked'"))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    synced_to_sheets: Mapped[bool | None] = mapped_column(Boolean, server_default=text("false"))


class FunnelEvent(Base):
    __tablename__ = "funnel_events"
    __table_args__ = (
        Index("idx_funnel_session", "session_id", "created_at"),
        Index("idx_funnel_stage", "stage", "created_at"),
    )
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    session_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class Complaint(Base):
    __tablename__ = "complaints"
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    session_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("chat_sessions.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("users.id"), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    resolved: Mapped[bool | None] = mapped_column(Boolean, server_default=text("false"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    synced_to_sheets: Mapped[bool | None] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class ShadowEvaluation(Base):
    __tablename__ = "shadow_evaluations"
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    session_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("chat_sessions.id"), nullable=False)
    user_message: Mapped[str] = mapped_column(Text, nullable=False)
    primary_character_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("characters.id"))
    primary_response: Mapped[dict] = mapped_column(JSONB, nullable=False)
    shadow_character_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("characters.id"))
    shadow_response: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class RagDocument(Base):
    __tablename__ = "rag_documents"
    __table_args__ = (
        Index("idx_rag_embedding", "embedding", postgresql_using="hnsw", postgresql_ops={"embedding": "vector_cosine_ops"}),
        Index("idx_rag_category", "category"),
    )
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str | None] = mapped_column(String(255))
    content: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONB, server_default=text("'{}'::jsonb"))
    embedding: Mapped[list[float]] = mapped_column(Vector(1536), nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class ClinicSchedule(Base):
    __tablename__ = "clinic_schedule"
    __table_args__ = (
        CheckConstraint(
            "(weekday IS NOT NULL AND weekday BETWEEN 0 AND 6 AND date IS NULL) "
            "OR (weekday IS NULL AND date IS NOT NULL)",
            name="weekday_or_date",
        ),
        CheckConstraint(
            "is_holiday = true OR (open_time IS NOT NULL AND close_time IS NOT NULL)",
            name="times_if_open",
        ),
        Index("idx_clinic_schedule_weekday", "weekday", unique=True, postgresql_where=text("date IS NULL")),
        Index("idx_clinic_schedule_date", "date", unique=True, postgresql_where=text("date IS NOT NULL")),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    weekday: Mapped[int | None] = mapped_column(SmallInteger)
    date: Mapped[date_type | None] = mapped_column(Date)
    open_time: Mapped[time_type | None] = mapped_column(Time)
    close_time: Mapped[time_type | None] = mapped_column(Time)
    is_holiday: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    note: Mapped[str | None] = mapped_column(String(255))


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        Index("idx_services_active", "active", postgresql_where=text("active = true")),
        Index("idx_services_doctor", "doctor_id", postgresql_where=text("doctor_id IS NOT NULL")),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    duration_min: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("60"))
    price_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    price_currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default=text("'KZT'"))
    doctor_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("doctors.id"))
    active: Mapped[bool | None] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class AdminAlert(Base):
    __tablename__ = "admin_alerts"
    __table_args__ = (
        Index("idx_admin_alerts_session", "session_id", "created_at"),
        Index(
            "idx_admin_alerts_unacknowledged",
            "created_at",
            postgresql_where=text("acknowledged = false"),
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int | None] = mapped_column(
        BIGINT, ForeignKey("chat_sessions.id", ondelete="CASCADE")
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    excerpt: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=text("NOW()")
    )
    acknowledged: Mapped[bool | None] = mapped_column(Boolean, server_default=text("false"))


class ProcessedWebhook(Base):
    __tablename__ = "processed_webhooks"
    message_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
