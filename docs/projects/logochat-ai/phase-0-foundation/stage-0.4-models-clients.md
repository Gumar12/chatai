# Этап 0.4: Models & Clients — SQLAlchemy + Redis + Celery

## Цель

Подключить приложение к PostgreSQL (async SQLAlchemy), Redis, инициализировать Celery. Создать SQLAlchemy-модели для всех таблиц. Обновить `/readiness` — теперь он реально проверяет доступность подсистем. Создать один минимальный Celery-таск: `cleanup_processed_webhooks` (ежедневный).

## Зависит от

- Этапы: 0.2 (таблицы в БД), 0.3 (FastAPI скелет)
- Документация: [1-core/schema.md](../1-core/schema.md), [3-yellow/integrations.md](../3-yellow/integrations.md) (секции Redis, PostgreSQL), [4-green/cicd.md](../4-green/cicd.md) (секции Celery, connection pool)

## Контекст (обязательно прочитать)

1. [1-core/schema.md](../1-core/schema.md) — все поля и типы таблиц (чтобы модели были 1:1)
2. [3-yellow/integrations.md](../3-yellow/integrations.md) → секции «Redis», «PostgreSQL»
3. [4-green/cicd.md](../4-green/cicd.md) → команда запуска worker/beat
4. [4-green/monitoring.md](../4-green/monitoring.md) → `/readiness` должен реально проверять зависимости

## Файлы

### Будут созданы
- `app/db/models.py` — SQLAlchemy DeclarativeBase + модели: User, Doctor, ChatSession, Message, Appointment, Character, FunnelEvent, Complaint, ShadowEvaluation, RagDocument, ClinicSchedule, Service, ProcessedWebhook
- `app/db/session.py` — async engine, async_sessionmaker, dependency `get_db_session()`
- `app/cache/redis.py` — async Redis client, `get_redis()` dependency
- `app/tasks/celery_app.py` — Celery config с Redis broker + beat
- `app/tasks/cleanup.py` — таск `cleanup_processed_webhooks` (daily)

### Будут изменены
- `app/main.py` — в `lifespan` инициализировать engine/redis, в `/readiness` проверять их
- `migrations/env.py` — после создания моделей: `from app.db.models import Base; target_metadata = Base.metadata`

### НЕ трогаем
- `migrations/versions/*` — миграция 0002 остаётся как есть, модели сверяются с ней (не наоборот)
- Бизнес-логику — phase-1
- Seed — 0.5

## Шаги

### Шаг 1: app/db/session.py

```python
from contextlib import asynccontextmanager
from typing import AsyncIterator
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from app.config import get_settings

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def init_engine() -> AsyncEngine:
    global _engine, _sessionmaker
    settings = get_settings()
    _engine = create_async_engine(
        settings.DATABASE_URL,
        pool_size=20,
        max_overflow=10,
        pool_pre_ping=True,
        echo=(settings.APP_ENV == "dev" and settings.LOG_LEVEL == "DEBUG"),
    )
    _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False, class_=AsyncSession)
    return _engine


async def dispose_engine() -> None:
    global _engine
    if _engine:
        await _engine.dispose()
        _engine = None


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    if _sessionmaker is None:
        raise RuntimeError("Engine not initialized. Call init_engine() first.")
    return _sessionmaker


@asynccontextmanager
async def get_db_session() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session
```

### Шаг 2: app/db/models.py

**Важно:** модели должны ТОЧНО соответствовать [1-core/schema.md](../1-core/schema.md). Не добавляй полей, которых там нет. Не убирай полей, которые там есть.

```python
from __future__ import annotations
from datetime import datetime, date as date_type, time as time_type
from decimal import Decimal
from sqlalchemy import (
    BIGINT, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer,
    JSON, Numeric, SmallInteger, String, Text, Time, UniqueConstraint, text
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from pgvector.sqlalchemy import Vector


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    ig_user_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str | None] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(255))
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, server_default=text("'{}'::jsonb"))


class Doctor(Base):
    __tablename__ = "doctors"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    bio: Mapped[str | None] = mapped_column(Text)
    specialties: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    consultation_duration_min: Mapped[int] = mapped_column(Integer, default=60)
    schedule: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Character(Base):
    __tablename__ = "characters"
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
    traffic_share: Mapped[Decimal] = mapped_column(Numeric(3, 2), default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    is_shadow: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    __table_args__ = (
        CheckConstraint("bot_status IN ('active', 'paused', 'complaint')", name="bot_status_valid"),
        CheckConstraint(
            "current_stage IN ('greeting', 'intent_identified', 'time_negotiation', "
            "'confirmation', 'success', 'complaint', 'dropout', 'escalated')",
            name="current_stage_valid",
        ),
    )
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    user_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    character_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("characters.id"))
    bot_status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    current_stage: Mapped[str] = mapped_column(String(32), nullable=False, default="greeting")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, server_default=text("'{}'::jsonb"))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (CheckConstraint("role IN ('user', 'assistant', 'system')", name="role_valid"),)
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    session_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    ig_message_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    tool_calls: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        UniqueConstraint("doctor_id", "appointment_date", "appointment_time", name="unique_doctor_slot"),
        CheckConstraint(
            "status IN ('booked', 'confirmed', 'cancelled', 'completed', 'no_show')",
            name="status_valid",
        ),
    )
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    user_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("users.id"), nullable=False)
    doctor_id: Mapped[int] = mapped_column(Integer, ForeignKey("doctors.id"), nullable=False)
    appointment_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    appointment_time: Mapped[time_type] = mapped_column(Time, nullable=False)
    duration_min: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="booked")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    synced_to_sheets: Mapped[bool] = mapped_column(Boolean, default=False)


class FunnelEvent(Base):
    __tablename__ = "funnel_events"
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    session_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class Complaint(Base):
    __tablename__ = "complaints"
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    session_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("chat_sessions.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("users.id"), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    synced_to_sheets: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class ShadowEvaluation(Base):
    __tablename__ = "shadow_evaluations"
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    session_id: Mapped[int] = mapped_column(BIGINT, ForeignKey("chat_sessions.id"), nullable=False)
    user_message: Mapped[str] = mapped_column(Text, nullable=False)
    primary_character_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("characters.id"))
    primary_response: Mapped[dict] = mapped_column(JSONB, nullable=False)
    shadow_character_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("characters.id"))
    shadow_response: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class RagDocument(Base):
    __tablename__ = "rag_documents"
    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str | None] = mapped_column(String(255))
    content: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, server_default=text("'{}'::jsonb"))
    embedding: Mapped[list[float]] = mapped_column(Vector(1536), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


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
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    weekday: Mapped[int | None] = mapped_column(SmallInteger)
    date: Mapped[date_type | None] = mapped_column(Date)
    open_time: Mapped[time_type | None] = mapped_column(Time)
    close_time: Mapped[time_type | None] = mapped_column(Time)
    is_holiday: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    note: Mapped[str | None] = mapped_column(String(255))


class Service(Base):
    __tablename__ = "services"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    duration_min: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    price_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    price_currency: Mapped[str] = mapped_column(String(3), nullable=False, default="KZT")
    doctor_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("doctors.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))


class ProcessedWebhook(Base):
    __tablename__ = "processed_webhooks"
    message_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))
```

**Важно:** поле `metadata` в Python — зарезервировано под `Base.metadata`. Поэтому в моделях атрибут `metadata_` с маппингом на колонку `"metadata"`.

### Шаг 3: Обновить migrations/env.py

Добавить импорт моделей:
```python
from app.db.models import Base
target_metadata = Base.metadata
```

Проверить: `alembic check` не должен выдавать различий между моделями и реальной БД. Если выдаёт — исправлять модели, не миграцию.

### Шаг 4: app/cache/redis.py

```python
from redis.asyncio import Redis
from app.config import get_settings

_redis: Redis | None = None


async def init_redis() -> Redis:
    global _redis
    settings = get_settings()
    _redis = Redis.from_url(settings.REDIS_URL, decode_responses=True)
    await _redis.ping()  # fail fast, если недоступен
    return _redis


async def close_redis() -> None:
    global _redis
    if _redis:
        await _redis.aclose()
        _redis = None


def get_redis() -> Redis:
    if _redis is None:
        raise RuntimeError("Redis not initialized. Call init_redis() first.")
    return _redis
```

### Шаг 5: app/tasks/celery_app.py

```python
from celery import Celery
from celery.schedules import crontab
from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "logochat",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=["app.tasks.cleanup"],
)

celery_app.conf.update(
    task_soft_time_limit=60,
    task_time_limit=120,
    task_acks_late=True,
    worker_prefetch_multiplier=4,
    timezone="UTC",
    enable_utc=True,
    beat_schedule={
        "cleanup_processed_webhooks_daily": {
            "task": "app.tasks.cleanup.cleanup_processed_webhooks",
            "schedule": crontab(hour=3, minute=0),  # 03:00 UTC
        },
    },
)
```

### Шаг 6: app/tasks/cleanup.py

```python
import asyncio
from datetime import datetime, timedelta, timezone
from sqlalchemy import delete
from app.tasks.celery_app import celery_app
from app.db.session import init_engine, dispose_engine, get_sessionmaker
from app.db.models import ProcessedWebhook
from app.logging import setup_logging, get_logger

setup_logging()
log = get_logger(__name__)


async def _cleanup() -> int:
    sm = get_sessionmaker()
    cutoff = datetime.now(tz=timezone.utc) - timedelta(days=7)
    async with sm() as session:
        result = await session.execute(
            delete(ProcessedWebhook).where(ProcessedWebhook.processed_at < cutoff)
        )
        await session.commit()
        return result.rowcount or 0


@celery_app.task(name="app.tasks.cleanup.cleanup_processed_webhooks")
def cleanup_processed_webhooks():
    """Ежедневно очищает webhook-дедупы старше 7 дней."""

    async def run():
        init_engine()
        try:
            deleted = await _cleanup()
            log.info("cleanup_done", deleted=deleted)
            return {"deleted": deleted}
        finally:
            await dispose_engine()

    return asyncio.run(run())
```

**Примечание:** Celery-воркер работает синхронно. Внутри таска создаём свой event loop через `asyncio.run`. Engine локальный для таска — избегаем конфликтов между воркерами.

### Шаг 7: Обновить app/main.py

```python
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import __version__
from app.config import get_settings
from app.logging import setup_logging, get_logger
from app.db.session import init_engine, dispose_engine, get_db_session
from app.cache.redis import init_redis, close_redis, get_redis

setup_logging()
log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    log.info("app_starting", env=settings.APP_ENV, version=__version__)
    init_engine()
    await init_redis()
    log.info("subsystems_ready")
    yield
    log.info("app_stopping")
    await close_redis()
    await dispose_engine()


app = FastAPI(title="LogoChat AI", version=__version__, lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "version": __version__}


@app.get("/readiness")
async def readiness() -> JSONResponse:
    checks: dict[str, str] = {}
    try:
        async with get_db_session() as session:
            await session.execute(text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as e:
        checks["db"] = f"fail: {type(e).__name__}"

    try:
        await get_redis().ping()
        checks["redis"] = "ok"
    except Exception as e:
        checks["redis"] = f"fail: {type(e).__name__}"

    all_ok = all(v == "ok" for v in checks.values())
    return JSONResponse(
        content={"status": "ready" if all_ok else "not_ready", "checks": checks},
        status_code=200 if all_ok else 503,
    )
```

### Шаг 8: Запуск и проверка

```bash
docker compose --profile dev up -d --build
docker compose ps       # все healthy
docker compose logs worker  # beat + worker стартуют без ошибок

curl http://localhost:8000/readiness
# {"status":"ready","checks":{"db":"ok","redis":"ok"}}
```

Проверка beat schedule:
```bash
docker compose logs beat | grep "cleanup_processed_webhooks_daily"
# должно появиться расписание
```

## Критерии приёмки

- [ ] `app/db/models.py` содержит все 13 таблиц, модели 1:1 соответствуют schema.md
- [ ] `alembic check` не выдаёт расхождений модели vs миграция
- [ ] `docker compose ps` показывает app, worker, beat — все `healthy`/`Up`
- [ ] `/readiness` возвращает 200 с `{"db":"ok","redis":"ok"}`
- [ ] Остановка Redis (`docker compose stop redis`) → `/readiness` возвращает 503
- [ ] Beat-лог показывает зарегистрированное расписание `cleanup_processed_webhooks_daily`
- [ ] Воркер не падает при старте (нет `celery.exceptions.*`)
- [ ] Ручной запуск таска работает: `docker compose exec worker celery -A app.tasks.celery_app call app.tasks.cleanup.cleanup_processed_webhooks` возвращает task_id

## Потенциальные ловушки

- **Поле `metadata` в модели** → конфликт с `Base.metadata`. Использовать `metadata_: Mapped[dict] = mapped_column("metadata", ...)`
- **`pgvector.sqlalchemy.Vector`** требует установленного `pgvector` пакета в requirements
- **Async engine с asyncpg** — URL должен быть `postgresql+asyncpg://`, не просто `postgresql://`
- **Celery + async** — воркеры Celery синхронные. Внутри таска создаём свой loop через `asyncio.run`
- **Alembic check упадёт на `JSONB server_default '{}'::jsonb`** — это ок, главное чтоб НЕ ругался на missing columns/types
- **`decode_responses=True`** в Redis — возвращает `str` вместо `bytes`. Удобнее, но осторожно с бинарными данными (у нас их нет)

## Что не делать

- **Не пиши бизнес-логику pipeline** — это phase-1
- **Не пиши DB operations (upsert_user, get_session)** — это phase-1 (стадия 1.2)
- **Не пиши seed-скрипты** — это 0.5
- **Не пиши больше Celery-задач** (followup, shadow, sync_sheets) — это phase-1 и phase-2

## Коммит

```
feat: SQLAlchemy models + Redis client + Celery skeleton

- app/db/models.py: 13 tables matching 1-core/schema.md
- app/db/session.py: async engine, session maker
- app/cache/redis.py: async client
- app/tasks/celery_app.py: Celery + beat config
- app/tasks/cleanup.py: daily cleanup of processed_webhooks
- main.py: lifespan initializes subsystems, /readiness checks them

Stage: 0.4
```
