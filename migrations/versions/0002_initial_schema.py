"""initial schema

Revision ID: 0002
Revises: 0001
Create Date: 2026-04-14

"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- users ---
    op.execute(
        """
        CREATE TABLE users (
            id          BIGSERIAL PRIMARY KEY,
            ig_user_id  VARCHAR(64) UNIQUE NOT NULL,
            name        VARCHAR(255),
            phone       VARCHAR(32),
            email       VARCHAR(255),
            first_seen  TIMESTAMPTZ DEFAULT NOW(),
            last_seen   TIMESTAMPTZ DEFAULT NOW(),
            metadata    JSONB DEFAULT '{}'::jsonb
        )
        """
    )
    op.execute("CREATE INDEX idx_users_ig ON users(ig_user_id)")

    # --- doctors ---
    op.execute(
        """
        CREATE TABLE doctors (
            id           SERIAL PRIMARY KEY,
            name         VARCHAR(255) NOT NULL,
            bio          TEXT,
            specialties  TEXT[],
            consultation_duration_min INT DEFAULT 60,
            schedule     JSONB DEFAULT '{}'::jsonb,
            active       BOOLEAN DEFAULT true
        )
        """
    )

    # --- characters (должна быть до chat_sessions из-за FK) ---
    op.execute(
        """
        CREATE TABLE characters (
            id            SERIAL PRIMARY KEY,
            slug          VARCHAR(64) UNIQUE NOT NULL,
            name          VARCHAR(255) NOT NULL,
            description   TEXT NOT NULL,
            personality   TEXT NOT NULL,
            scenario      TEXT,
            first_message TEXT,
            example_dialogue TEXT,
            post_history_instructions TEXT,
            llm_config    JSONB NOT NULL,
            traffic_share NUMERIC(3,2) DEFAULT 0.0,
            is_active     BOOLEAN DEFAULT false,
            is_shadow     BOOLEAN DEFAULT false,
            created_at    TIMESTAMPTZ DEFAULT NOW()
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_characters_active ON characters(is_active, traffic_share) "
        "WHERE is_active = true"
    )

    # --- chat_sessions ---
    op.execute(
        """
        CREATE TABLE chat_sessions (
            id              BIGSERIAL PRIMARY KEY,
            user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            character_id    INT REFERENCES characters(id),
            bot_status      VARCHAR(16) NOT NULL DEFAULT 'active',
            current_stage   VARCHAR(32) NOT NULL DEFAULT 'greeting',
            created_at      TIMESTAMPTZ DEFAULT NOW(),
            updated_at      TIMESTAMPTZ DEFAULT NOW(),
            metadata        JSONB DEFAULT '{}'::jsonb,
            CHECK (bot_status IN ('active', 'paused', 'complaint')),
            CHECK (current_stage IN (
                'greeting', 'intent_identified', 'time_negotiation',
                'confirmation', 'success', 'complaint', 'dropout'
            ))
        )
        """
    )
    op.execute("CREATE INDEX idx_sessions_user ON chat_sessions(user_id)")
    op.execute("CREATE INDEX idx_sessions_status ON chat_sessions(bot_status)")

    # --- messages ---
    op.execute(
        """
        CREATE TABLE messages (
            id          BIGSERIAL PRIMARY KEY,
            session_id  BIGINT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            role        VARCHAR(16) NOT NULL,
            content     TEXT NOT NULL,
            ig_message_id VARCHAR(128) UNIQUE,
            tool_calls  JSONB,
            created_at  TIMESTAMPTZ DEFAULT NOW(),
            CHECK (role IN ('user', 'assistant', 'system'))
        )
        """
    )
    op.execute("CREATE INDEX idx_messages_session ON messages(session_id, created_at)")
    op.execute(
        "CREATE UNIQUE INDEX idx_messages_ig_mid ON messages(ig_message_id) "
        "WHERE ig_message_id IS NOT NULL"
    )

    # --- appointments ---
    op.execute(
        """
        CREATE TABLE appointments (
            id              BIGSERIAL PRIMARY KEY,
            user_id         BIGINT NOT NULL REFERENCES users(id),
            doctor_id       INT NOT NULL REFERENCES doctors(id),
            appointment_date DATE NOT NULL,
            appointment_time TIME NOT NULL,
            duration_min    INT NOT NULL DEFAULT 60,
            status          VARCHAR(16) NOT NULL DEFAULT 'booked',
            created_at      TIMESTAMPTZ DEFAULT NOW(),
            synced_to_sheets BOOLEAN DEFAULT false,
            CHECK (status IN ('booked', 'confirmed', 'cancelled', 'completed', 'no_show')),
            CONSTRAINT unique_doctor_slot UNIQUE (doctor_id, appointment_date, appointment_time)
        )
        """
    )
    op.execute("CREATE INDEX idx_appointments_user ON appointments(user_id)")
    op.execute(
        "CREATE INDEX idx_appointments_doctor_date ON appointments(doctor_id, appointment_date)"
    )
    op.execute(
        "CREATE INDEX idx_appointments_sync ON appointments(synced_to_sheets) "
        "WHERE synced_to_sheets = false"
    )

    # --- funnel_events ---
    op.execute(
        """
        CREATE TABLE funnel_events (
            id          BIGSERIAL PRIMARY KEY,
            session_id  BIGINT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            stage       VARCHAR(32) NOT NULL,
            metadata    JSONB DEFAULT '{}'::jsonb,
            created_at  TIMESTAMPTZ DEFAULT NOW()
        )
        """
    )
    op.execute("CREATE INDEX idx_funnel_session ON funnel_events(session_id, created_at)")
    op.execute("CREATE INDEX idx_funnel_stage ON funnel_events(stage, created_at)")

    # --- complaints ---
    op.execute(
        """
        CREATE TABLE complaints (
            id          BIGSERIAL PRIMARY KEY,
            session_id  BIGINT NOT NULL REFERENCES chat_sessions(id),
            user_id     BIGINT NOT NULL REFERENCES users(id),
            summary     TEXT NOT NULL,
            resolved    BOOLEAN DEFAULT false,
            resolved_at TIMESTAMPTZ,
            synced_to_sheets BOOLEAN DEFAULT false,
            created_at  TIMESTAMPTZ DEFAULT NOW()
        )
        """
    )

    # --- shadow_evaluations ---
    op.execute(
        """
        CREATE TABLE shadow_evaluations (
            id                BIGSERIAL PRIMARY KEY,
            session_id        BIGINT NOT NULL REFERENCES chat_sessions(id),
            user_message      TEXT NOT NULL,
            primary_character_id INT REFERENCES characters(id),
            primary_response  JSONB NOT NULL,
            shadow_character_id INT REFERENCES characters(id),
            shadow_response   JSONB NOT NULL,
            created_at        TIMESTAMPTZ DEFAULT NOW()
        )
        """
    )

    # --- rag_documents ---
    op.execute(
        """
        CREATE TABLE rag_documents (
            id          BIGSERIAL PRIMARY KEY,
            category    VARCHAR(32) NOT NULL,
            title       VARCHAR(255),
            content     TEXT NOT NULL,
            metadata    JSONB DEFAULT '{}'::jsonb,
            embedding   vector(1536) NOT NULL,
            created_at  TIMESTAMPTZ DEFAULT NOW(),
            updated_at  TIMESTAMPTZ DEFAULT NOW()
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_rag_embedding ON rag_documents "
        "USING hnsw (embedding vector_cosine_ops)"
    )
    op.execute("CREATE INDEX idx_rag_category ON rag_documents(category)")

    # --- clinic_schedule ---
    op.execute(
        """
        CREATE TABLE clinic_schedule (
            id          SERIAL PRIMARY KEY,
            weekday     SMALLINT,
            date        DATE,
            open_time   TIME,
            close_time  TIME,
            is_holiday  BOOLEAN NOT NULL DEFAULT false,
            note        VARCHAR(255),
            CHECK (
                (weekday IS NOT NULL AND weekday BETWEEN 0 AND 6 AND date IS NULL)
                OR (weekday IS NULL AND date IS NOT NULL)
            ),
            CHECK (is_holiday = true OR (open_time IS NOT NULL AND close_time IS NOT NULL))
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX idx_clinic_schedule_weekday ON clinic_schedule(weekday) "
        "WHERE date IS NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX idx_clinic_schedule_date ON clinic_schedule(date) "
        "WHERE date IS NOT NULL"
    )

    # --- services ---
    op.execute(
        """
        CREATE TABLE services (
            id              SERIAL PRIMARY KEY,
            slug            VARCHAR(64) UNIQUE NOT NULL,
            name            VARCHAR(255) NOT NULL,
            description     TEXT,
            duration_min    INT NOT NULL DEFAULT 60,
            price_amount    NUMERIC(10, 2) NOT NULL,
            price_currency  VARCHAR(3) NOT NULL DEFAULT 'KZT',
            doctor_id       INT REFERENCES doctors(id),
            active          BOOLEAN DEFAULT true,
            created_at      TIMESTAMPTZ DEFAULT NOW(),
            updated_at      TIMESTAMPTZ DEFAULT NOW()
        )
        """
    )
    op.execute("CREATE INDEX idx_services_active ON services(active) WHERE active = true")
    op.execute(
        "CREATE INDEX idx_services_doctor ON services(doctor_id) WHERE doctor_id IS NOT NULL"
    )

    # --- processed_webhooks ---
    op.execute(
        """
        CREATE TABLE processed_webhooks (
            message_id   VARCHAR(128) PRIMARY KEY,
            processed_at TIMESTAMPTZ DEFAULT NOW()
        )
        """
    )


def downgrade() -> None:
    # DROP в обратном порядке с CASCADE (зачищает индексы и FK-зависимости)
    op.execute("DROP TABLE IF EXISTS processed_webhooks CASCADE")
    op.execute("DROP TABLE IF EXISTS services CASCADE")
    op.execute("DROP TABLE IF EXISTS clinic_schedule CASCADE")
    op.execute("DROP TABLE IF EXISTS rag_documents CASCADE")
    op.execute("DROP TABLE IF EXISTS shadow_evaluations CASCADE")
    op.execute("DROP TABLE IF EXISTS complaints CASCADE")
    op.execute("DROP TABLE IF EXISTS funnel_events CASCADE")
    op.execute("DROP TABLE IF EXISTS appointments CASCADE")
    op.execute("DROP TABLE IF EXISTS messages CASCADE")
    op.execute("DROP TABLE IF EXISTS chat_sessions CASCADE")
    op.execute("DROP TABLE IF EXISTS characters CASCADE")
    op.execute("DROP TABLE IF EXISTS doctors CASCADE")
    op.execute("DROP TABLE IF EXISTS users CASCADE")
