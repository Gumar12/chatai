"""admin_alerts table for escalation records (stage 2.1)

Revision ID: 0003
Revises: 0002
Create Date: 2026-04-17

"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE admin_alerts (
            id            SERIAL PRIMARY KEY,
            session_id    BIGINT REFERENCES chat_sessions(id) ON DELETE CASCADE,
            reason        TEXT NOT NULL,
            excerpt       TEXT,
            created_at    TIMESTAMPTZ DEFAULT NOW(),
            acknowledged  BOOLEAN DEFAULT FALSE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_admin_alerts_session ON admin_alerts(session_id, created_at)"
    )
    op.execute(
        "CREATE INDEX idx_admin_alerts_unacknowledged ON admin_alerts(created_at) "
        "WHERE acknowledged = false"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS admin_alerts CASCADE")
