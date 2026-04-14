# Схема базы данных

> PostgreSQL 16+ с расширением PGVector. Все таблицы — фундамент проекта. Меняются редко, последствия меняют весь код.

## Обзор таблиц

| Таблица | Назначение | Ключевые связи |
|---------|-----------|----------------|
| `users` | Клиенты Instagram | `id` — ссылается отовсюду |
| `doctors` | Врачи клиники | `id` → `appointments.doctor_id` |
| `chat_sessions` | Диалог с клиентом (один на клиента) | `user_id` → `users` |
| `messages` | История сообщений (и бота, и клиента) | `session_id` → `chat_sessions` |
| `appointments` | Записи на приём | `user_id`, `doctor_id` |
| `characters` | Персонажи бота (для A/B) | `id` → `chat_sessions.character_id` |
| `funnel_events` | Этапы воронки | `session_id` → `chat_sessions` |
| `complaints` | Жалобы клиентов | `session_id` → `chat_sessions` |
| `shadow_evaluations` | Shadow mode: V1 vs V2 ответы | `session_id` → `chat_sessions` |
| `rag_documents` | RAG: врачи, прайсы, FAQ (PGVector) | `embedding` vector(1536) |
| `clinic_schedule` | Рабочие часы клиники + выходные/праздники | — (одна строка на день/шаблон) |
| `services` | Услуги и прайс (структурированный, для точных запросов) | `doctor_id` опционально |
| `processed_webhooks` | Redis-зеркало (fallback) для `message_id` | `message_id` UNIQUE |

## DDL

### users
```sql
CREATE TABLE users (
    id          BIGSERIAL PRIMARY KEY,
    ig_user_id  VARCHAR(64) UNIQUE NOT NULL,  -- IGSID из webhook
    name        VARCHAR(255),                  -- подтягивается из Instagram, может быть NULL
    phone       VARCHAR(32),                   -- если клиент дал
    email       VARCHAR(255),
    first_seen  TIMESTAMPTZ DEFAULT NOW(),
    last_seen   TIMESTAMPTZ DEFAULT NOW(),
    metadata    JSONB DEFAULT '{}'::jsonb      -- referral, ad_id из первого захода
);

CREATE INDEX idx_users_ig ON users(ig_user_id);
```

### doctors
```sql
CREATE TABLE doctors (
    id           SERIAL PRIMARY KEY,
    name         VARCHAR(255) NOT NULL,
    bio          TEXT,
    specialties  TEXT[],                        -- массив: {'постановка_звука_р', 'заикание'}
    consultation_duration_min INT DEFAULT 60,   -- длительность по умолчанию
    schedule     JSONB DEFAULT '{}'::jsonb,     -- {'mon': [{'from':'09:00','to':'18:00'}], ...}
    active       BOOLEAN DEFAULT true
);
```

### chat_sessions
```sql
CREATE TABLE chat_sessions (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    character_id    INT REFERENCES characters(id),         -- какой персонаж обслуживает (A/B)
    bot_status      VARCHAR(16) NOT NULL DEFAULT 'active', -- 'active' | 'paused' | 'complaint'
    current_stage   VARCHAR(32) NOT NULL DEFAULT 'greeting',
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW(),
    metadata        JSONB DEFAULT '{}'::jsonb   -- referral, source

    CHECK (bot_status IN ('active', 'paused', 'complaint')),
    CHECK (current_stage IN (
        'greeting', 'intent_identified', 'time_negotiation',
        'confirmation', 'success', 'complaint', 'dropout'
    ))
);

CREATE INDEX idx_sessions_user ON chat_sessions(user_id);
CREATE INDEX idx_sessions_status ON chat_sessions(bot_status);
```

### messages
```sql
CREATE TABLE messages (
    id          BIGSERIAL PRIMARY KEY,
    session_id  BIGINT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    role        VARCHAR(16) NOT NULL,           -- 'user' | 'assistant' | 'system'
    content     TEXT NOT NULL,
    ig_message_id VARCHAR(128) UNIQUE,          -- mid из webhook (дедупликация)
    tool_calls  JSONB,                          -- если assistant вызвал tools
    created_at  TIMESTAMPTZ DEFAULT NOW(),

    CHECK (role IN ('user', 'assistant', 'system'))
);

CREATE INDEX idx_messages_session ON messages(session_id, created_at);
CREATE UNIQUE INDEX idx_messages_ig_mid ON messages(ig_message_id) WHERE ig_message_id IS NOT NULL;
```

### appointments
```sql
CREATE TABLE appointments (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id),
    doctor_id       INT NOT NULL REFERENCES doctors(id),
    appointment_date DATE NOT NULL,
    appointment_time TIME NOT NULL,
    duration_min    INT NOT NULL DEFAULT 60,
    status          VARCHAR(16) NOT NULL DEFAULT 'booked',
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    synced_to_sheets BOOLEAN DEFAULT false,     -- Celery видит → выгружает в Google Sheets

    CHECK (status IN ('booked', 'confirmed', 'cancelled', 'completed', 'no_show')),

    -- Критический constraint: защита от race condition
    CONSTRAINT unique_doctor_slot UNIQUE (doctor_id, appointment_date, appointment_time)
);

CREATE INDEX idx_appointments_user ON appointments(user_id);
CREATE INDEX idx_appointments_doctor_date ON appointments(doctor_id, appointment_date);
CREATE INDEX idx_appointments_sync ON appointments(synced_to_sheets) WHERE synced_to_sheets = false;
```

### characters (персонажи бота, A/B-тестирование)
```sql
CREATE TABLE characters (
    id            SERIAL PRIMARY KEY,
    slug          VARCHAR(64) UNIQUE NOT NULL,  -- 'empathic_v1', 'direct_v2'
    name          VARCHAR(255) NOT NULL,
    description   TEXT NOT NULL,                -- роль + контекст клиники
    personality   TEXT NOT NULL,                -- тон общения
    scenario      TEXT,                         -- ситуация
    first_message TEXT,                         -- шаблон первого сообщения
    example_dialogue TEXT,                      -- few-shot примеры
    post_history_instructions TEXT,             -- правила поведения в чате
    llm_config    JSONB NOT NULL,               -- {"provider":"openai","model":"gpt-4o-mini","temperature":0.7}
    traffic_share NUMERIC(3,2) DEFAULT 0.0,     -- доля трафика (0.0–1.0), сумма активных = 1.0
    is_active     BOOLEAN DEFAULT false,
    is_shadow     BOOLEAN DEFAULT false,        -- shadow mode, без отправки
    created_at    TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_characters_active ON characters(is_active, traffic_share) WHERE is_active = true;
```

### funnel_events
```sql
CREATE TABLE funnel_events (
    id          BIGSERIAL PRIMARY KEY,
    session_id  BIGINT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    stage       VARCHAR(32) NOT NULL,            -- тот же enum, что chat_sessions.current_stage
    metadata    JSONB DEFAULT '{}'::jsonb,       -- свободное поле: выбранное время, причина отказа
    created_at  TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_funnel_session ON funnel_events(session_id, created_at);
CREATE INDEX idx_funnel_stage ON funnel_events(stage, created_at);
```

### complaints
```sql
CREATE TABLE complaints (
    id          BIGSERIAL PRIMARY KEY,
    session_id  BIGINT NOT NULL REFERENCES chat_sessions(id),
    user_id     BIGINT NOT NULL REFERENCES users(id),
    summary     TEXT NOT NULL,                   -- краткая суть от LLM через tool log_complaint()
    resolved    BOOLEAN DEFAULT false,
    resolved_at TIMESTAMPTZ,
    synced_to_sheets BOOLEAN DEFAULT false,
    created_at  TIMESTAMPTZ DEFAULT NOW()
);
```

### shadow_evaluations
```sql
CREATE TABLE shadow_evaluations (
    id                BIGSERIAL PRIMARY KEY,
    session_id        BIGINT NOT NULL REFERENCES chat_sessions(id),
    user_message      TEXT NOT NULL,              -- что клиент написал
    primary_character_id INT REFERENCES characters(id),
    primary_response  JSONB NOT NULL,             -- что реально отправили
    shadow_character_id INT REFERENCES characters(id),
    shadow_response   JSONB NOT NULL,             -- что бы ответил V2
    created_at        TIMESTAMPTZ DEFAULT NOW()
);
```

### rag_documents (PGVector)
```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE rag_documents (
    id          BIGSERIAL PRIMARY KEY,
    category    VARCHAR(32) NOT NULL,             -- 'doctor' | 'price' | 'faq' | 'policy'
    title       VARCHAR(255),
    content     TEXT NOT NULL,                    -- то, что попадёт в контекст LLM
    metadata    JSONB DEFAULT '{}'::jsonb,        -- doctor_id, price_id и прочее
    embedding   vector(1536) NOT NULL,            -- OpenAI text-embedding-3-small = 1536
    created_at  TIMESTAMPTZ DEFAULT NOW(),
    updated_at  TIMESTAMPTZ DEFAULT NOW()
);

-- HNSW индекс для cosine similarity (Context7 рекомендует HNSW > IVFFlat для качества)
CREATE INDEX idx_rag_embedding ON rag_documents
    USING hnsw (embedding vector_cosine_ops);

CREATE INDEX idx_rag_category ON rag_documents(category);
```

### clinic_schedule (рабочие часы клиники)
```sql
-- Две модели хранения:
-- (1) Шаблон по дням недели (стандартные часы): weekday=0..6, is_holiday=false, date=NULL
-- (2) Конкретная дата (выходные, праздники, спец-часы): weekday=NULL, date=YYYY-MM-DD, is_holiday может быть true
-- Приоритет при запросе: сначала ищем по date, если нет — используем шаблон по weekday.

CREATE TABLE clinic_schedule (
    id          SERIAL PRIMARY KEY,
    weekday     SMALLINT,                         -- 0=понедельник...6=воскресенье. NULL если это спец-дата
    date        DATE,                             -- конкретная дата (для выходных/праздников). NULL если шаблон weekday
    open_time   TIME,                             -- NULL если is_holiday=true (закрыто)
    close_time  TIME,
    is_holiday  BOOLEAN NOT NULL DEFAULT false,   -- true → клиника закрыта
    note        VARCHAR(255),                     -- "Новый год", "Санитарный день" и т.д.

    CHECK (
        (weekday IS NOT NULL AND weekday BETWEEN 0 AND 6 AND date IS NULL)
        OR (weekday IS NULL AND date IS NOT NULL)
    ),
    CHECK (is_holiday = true OR (open_time IS NOT NULL AND close_time IS NOT NULL))
);

-- Уникальность: один шаблон на день недели, одна запись на конкретную дату
CREATE UNIQUE INDEX idx_clinic_schedule_weekday ON clinic_schedule(weekday) WHERE date IS NULL;
CREATE UNIQUE INDEX idx_clinic_schedule_date ON clinic_schedule(date) WHERE date IS NOT NULL;

-- Пример начальных данных (seed):
-- Пн-Пт: 09:00-20:00, Сб: 10:00-16:00, Вс: выходной
-- INSERT: (0, NULL, '09:00', '20:00', false), ..., (5, NULL, '10:00', '16:00', false), (6, NULL, NULL, NULL, true)
```

**Использование:**
- `get_clinic_hours(date)` сначала смотрит строку с `date = ?`, если нет — берёт по `weekday`
- Результат попадает в **Author's Note** как `clinic_status`: «Клиника открыта до 20:00» / «Сегодня выходной, приёмы с понедельника»
- Tool `check_availability` использует это для отсекания времени вне рабочих часов

### services (прайс в структурированном виде)
```sql
CREATE TABLE services (
    id              SERIAL PRIMARY KEY,
    slug            VARCHAR(64) UNIQUE NOT NULL,  -- 'postanovka_r', 'logomassage', 'consultation'
    name            VARCHAR(255) NOT NULL,        -- "Постановка звука Р"
    description     TEXT,                         -- используется в RAG (cross-ref: rag_documents.metadata.service_id)
    duration_min    INT NOT NULL DEFAULT 60,      -- длительность сессии по умолчанию
    price_amount    NUMERIC(10, 2) NOT NULL,
    price_currency  VARCHAR(3) NOT NULL DEFAULT 'KZT',
    doctor_id       INT REFERENCES doctors(id),   -- если услугу оказывает конкретный врач (NULL = любой)
    active          BOOLEAN DEFAULT true,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_services_active ON services(active) WHERE active = true;
CREATE INDEX idx_services_doctor ON services(doctor_id) WHERE doctor_id IS NOT NULL;
```

**Связь с `rag_documents`:**
- При добавлении услуги: автоматически создаётся `rag_documents(category='price', metadata={service_id: N}, content="...")`
- Синк при обновлении цены: Celery-задача пересчитывает embedding
- При удалении услуги (`active=false`): соответствующий rag_document тоже помечается неактивным

**Зачем двойное хранение:**
- `services` — структурированный доступ (точные запросы: «все услуги врача Ивановой», «услуги дешевле 20000 ₸»)
- `rag_documents` — семантический поиск по описанию («логопед для ребёнка 3 лет» → find services that match)

### processed_webhooks (fallback дедупликация)
```sql
-- Основная дедупликация — в Redis (TTL 10 мин). Эта таблица — для ситуации,
-- когда Redis недоступен: запись с ON CONFLICT DO NOTHING даёт гарантию уникальности.
CREATE TABLE processed_webhooks (
    message_id  VARCHAR(128) PRIMARY KEY,
    processed_at TIMESTAMPTZ DEFAULT NOW()
);

-- Чистим раз в сутки: DELETE FROM processed_webhooks WHERE processed_at < NOW() - INTERVAL '7 days';
```

## Redis-структуры (не SQL, но часть фундамента)

| Ключ | Тип | TTL | Назначение |
|------|-----|-----|-----------|
| `dedup:msg:{message_id}` | string "1" | 600 сек | Дедупликация Instagram webhook'ов |
| `debounce:buf:{ig_user_id}` | list текстов | 10 сек | Буфер для объединения сообщений клиента |
| `debounce:lock:{ig_user_id}` | string "1" | 10 сек | Маркер «уже есть отложенная Celery-задача» |
| `schedule:doctor:{doctor_id}:{date}` | hash | 300 сек | Кэш расписания врача на день |
| `session:paused:{session_id}` | string "1" | 3600 сек | Быстрая проверка bot_status=paused (не ходить в БД) |

## Защита от race conditions

Два клиента выбрали один слот миллисекунда в миллисекунду. Сценарий:

```sql
BEGIN;
-- Блокировка строки расписания (или слота)
SELECT id FROM appointments
    WHERE doctor_id = 5 AND appointment_date = '2026-04-16' AND appointment_time = '15:00'
    FOR UPDATE;

-- Если строка уже есть → время занято
-- Если нет → INSERT
INSERT INTO appointments (...)
VALUES (...);
-- Если другая транзакция успела первой → UNIQUE constraint выбросит ошибку,
-- код ловит IntegrityError и предлагает клиенту другое время

COMMIT;
```

## Миграции

Используем **Alembic** (стандарт SQLAlchemy). Каждая миграция — в `migrations/versions/`. Первая миграция — все таблицы выше.
