# Этап 0.2: Database — Alembic + первая миграция

## Цель

Инициализировать Alembic, создать две миграции: (1) включить PGVector, (2) создать все таблицы из [1-core/schema.md](../1-core/schema.md). После этого этапа `alembic upgrade head` применяет всю схему, и все таблицы физически существуют.

## Зависит от

- Этапы: 0.1 (нужна структура репо + docker-compose)
- Документация: [1-core/schema.md](../1-core/schema.md), [4-green/cicd.md](../4-green/cicd.md) (секция «Миграции»)

## Контекст (обязательно прочитать)

1. [1-core/schema.md](../1-core/schema.md) — **ВСЕ** DDL целиком. Таблицы: users, doctors, chat_sessions, messages, appointments, characters, funnel_events, complaints, shadow_evaluations, rag_documents, clinic_schedule, services, processed_webhooks
2. [4-green/cicd.md](../4-green/cicd.md) секция «Миграции (Alembic)»

## Файлы

### Будут созданы
- `alembic.ini` — конфиг Alembic (URL из env)
- `migrations/env.py` — настройка контекста миграций (async engine)
- `migrations/script.py.mako` — шаблон (дефолтный от `alembic init`, ничего менять не нужно)
- `migrations/versions/0001_enable_pgvector.py` — `CREATE EXTENSION vector`
- `migrations/versions/0002_initial_schema.py` — все таблицы из schema.md

### Будут изменены
- Ничего (модели SQLAlchemy — в 0.4, пока пишем raw SQL в миграциях)

### НЕ трогаем
- `app/` — кроме возможного импорта пустого `Base` (но лучше пока без)
- Бизнес-логику
- Seed-данные (0.5)

## Шаги

### Шаг 1: Инициализация Alembic

Внутри контейнера (или локально с venv):
```bash
docker compose exec app bash
# внутри контейнера
pip install alembic  # если ещё не установлен из requirements
alembic init migrations
```

**Правки в `alembic.ini`:**
- `sqlalchemy.url = ` оставить пустым (будем брать из env в `env.py`)
- `script_location = migrations`

### Шаг 2: migrations/env.py

Сделать async-совместимую версию. Ключевые моменты:

```python
import asyncio
from logging.config import fileConfig
from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config
import os

config = context.config

# URL из env
db_url = os.getenv("DATABASE_URL")
if not db_url:
    raise RuntimeError("DATABASE_URL is required")
config.set_main_option("sqlalchemy.url", db_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# target_metadata = None пока (модели в 0.4). После 0.4 поставим:
# from app.db.models import Base
# target_metadata = Base.metadata
target_metadata = None


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
```

### Шаг 3: Миграция 0001 — PGVector

`migrations/versions/0001_enable_pgvector.py`:

```python
"""enable pgvector

Revision ID: 0001
Revises:
Create Date: ...
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")


def downgrade() -> None:
    op.execute("DROP EXTENSION IF EXISTS vector")
```

### Шаг 4: Миграция 0002 — схема

`migrations/versions/0002_initial_schema.py`:

Все DDL из [1-core/schema.md](../1-core/schema.md). Использовать `op.execute()` для raw SQL (чтобы сохранить CHECK constraints, partial indexes, etc. ровно как описано).

Таблицы в таком порядке (из-за foreign keys):
1. `users`
2. `doctors`
3. `characters` (ссылается в chat_sessions, но ON DELETE SET NULL → ок)
4. `chat_sessions` (FK на users, characters)
5. `messages` (FK на chat_sessions)
6. `appointments` (FK на users, doctors + UNIQUE constraint)
7. `funnel_events` (FK на chat_sessions)
8. `complaints` (FK на chat_sessions, users)
9. `shadow_evaluations` (FK на chat_sessions, characters)
10. `rag_documents` (vector(1536))
11. `clinic_schedule` (CHECK constraints)
12. `services` (FK на doctors)
13. `processed_webhooks`

Индексы создавать **после** таблиц (каждой таблицы свой блок).

**HNSW индекс `rag_documents`** — отдельный `op.execute()`:
```python
op.execute(
    "CREATE INDEX idx_rag_embedding ON rag_documents "
    "USING hnsw (embedding vector_cosine_ops)"
)
```

**`downgrade()`:**
```python
def downgrade() -> None:
    # DROP в обратном порядке создания
    op.execute("DROP TABLE IF EXISTS processed_webhooks CASCADE")
    op.execute("DROP TABLE IF EXISTS services CASCADE")
    # ... и так далее
```

### Шаг 5: Тестовый прогон

```bash
docker compose --profile dev up -d postgres redis
docker compose build app
docker compose run --rm app alembic upgrade head
```

**Ожидаемо:** миграции 0001 и 0002 применяются, таблицы созданы.

Проверить:
```bash
docker compose exec postgres psql -U logochat -c "\dt"
```

Должны быть все 13 таблиц + `alembic_version`.

Проверить PGVector:
```bash
docker compose exec postgres psql -U logochat -c "SELECT extname FROM pg_extension WHERE extname='vector';"
```

### Шаг 6: Rollback-тест

```bash
docker compose run --rm app alembic downgrade base
docker compose exec postgres psql -U logochat -c "\dt"
```

**Ожидаемо:** таблиц нет (кроме alembic_version с пустой историей).

Затем:
```bash
docker compose run --rm app alembic upgrade head
```

Снова всё применяется. Идемпотентность подтверждена.

## Критерии приёмки

- [ ] `alembic current` в контейнере показывает `0002 (head)`
- [ ] `\dt` в psql показывает 13 таблиц + `alembic_version`
- [ ] `SELECT extname FROM pg_extension WHERE extname='vector'` возвращает строку
- [ ] `\d+ appointments` показывает CHECK constraint + UNIQUE(doctor_id, date, time)
- [ ] `\d+ rag_documents` показывает HNSW индекс
- [ ] `\d+ clinic_schedule` показывает два partial UNIQUE индекса (weekday + date)
- [ ] `alembic downgrade base` → `alembic upgrade head` проходит без ошибок (идемпотентно)
- [ ] В [1-core/schema.md](../1-core/schema.md) нет таблиц/полей, которых НЕТ в миграции. Сверено вручную.

## Потенциальные ловушки

- **Забыть `CREATE EXTENSION` перед `vector(1536)`** → миграция 0002 упадёт. Порядок 0001 → 0002 критичен
- **Использовать `op.create_table` вместо `op.execute`** → потеряешь CHECK constraints и partial indexes. Лучше raw SQL
- **Ошибка с порядком FK** → `users` должны быть до `chat_sessions`
- **asyncpg driver в URL** → `postgresql+asyncpg://` для приложения, но **Alembic работает синхронно** → в `alembic.ini` URL либо без `+asyncpg`, либо настроить async env.py (как выше)
- **Пропустить `target_metadata = None`** → Alembic начнёт сравнивать с пустой метадатой и удалит всё при autogenerate

## Что не делать

- **Не писать SQLAlchemy модели** — это 0.4
- **Не писать seed-данные** — это 0.5
- **Не добавлять в миграцию то, чего нет в schema.md** — сверять перед коммитом

## Коммит

```
feat: initial database migration with full schema

- Enable pgvector extension (0001)
- Create all 13 tables from 1-core/schema.md (0002)
- HNSW index for rag_documents
- CHECK constraints + partial unique indexes
- Async-compatible alembic env.py

Stage: 0.2
```
