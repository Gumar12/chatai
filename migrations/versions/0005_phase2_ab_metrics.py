"""phase-2 A/B metrics: ab_conversion_by_character view (stage 2.4)

Revision ID: 0005
Revises: 0004
Create Date: 2026-04-17

Stage 2.4 использует УЖЕ существующие поля из schema.md:
- characters.traffic_share NUMERIC(3,2) — вес для A/B (канон по schema.md)
- characters.is_shadow BOOLEAN — фильтр shadow-персонажей
- characters.is_active BOOLEAN
- chat_sessions.character_id — sticky bucket

Здесь добавляется только view funnel-конверсии per-character.
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


VIEW_SQL = """
CREATE OR REPLACE VIEW ab_conversion_by_character AS
SELECT
    c.id   AS character_id,
    c.name AS character_name,
    COUNT(DISTINCT fe_greeting.session_id) AS greetings,
    COUNT(DISTINCT fe_intent.session_id)   AS intent_identified,
    COUNT(DISTINCT fe_nego.session_id)     AS time_negotiation,
    COUNT(DISTINCT fe_success.session_id)  AS success,
    COUNT(DISTINCT fe_dropout.session_id)  AS dropout,
    ROUND(
        COUNT(DISTINCT fe_success.session_id)::NUMERIC
        / NULLIF(COUNT(DISTINCT fe_greeting.session_id), 0) * 100, 2
    ) AS greeting_to_success_pct
FROM characters c
LEFT JOIN funnel_events fe_greeting ON fe_greeting.stage = 'greeting'
    AND (fe_greeting.metadata->>'character_id')::INT = c.id
LEFT JOIN funnel_events fe_intent   ON fe_intent.stage = 'intent_identified'
    AND (fe_intent.metadata->>'character_id')::INT = c.id
LEFT JOIN funnel_events fe_nego     ON fe_nego.stage = 'time_negotiation'
    AND (fe_nego.metadata->>'character_id')::INT = c.id
LEFT JOIN funnel_events fe_success  ON fe_success.stage = 'success'
    AND (fe_success.metadata->>'character_id')::INT = c.id
LEFT JOIN funnel_events fe_dropout  ON fe_dropout.stage = 'dropout'
    AND (fe_dropout.metadata->>'character_id')::INT = c.id
WHERE c.is_shadow = FALSE
GROUP BY c.id, c.name
"""


def upgrade() -> None:
    op.execute(VIEW_SQL)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS ab_conversion_by_character")
