"""switch default character llm_config to deepseek (stage 2.2)

Revision ID: 0004
Revises: 0003
Create Date: 2026-04-17

"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE characters
        SET llm_config = jsonb_set(
                jsonb_set(
                    jsonb_set(
                        llm_config::jsonb,
                        '{provider}', '"deepseek"'
                    ),
                    '{model}', '"deepseek-chat"'
                ),
                '{max_tokens}', '800'
            )
        WHERE slug = 'empathic_v1'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE characters
        SET llm_config = jsonb_set(
                jsonb_set(
                    jsonb_set(
                        llm_config::jsonb,
                        '{provider}', '"openai"'
                    ),
                    '{model}', '"gpt-5-nano"'
                ),
                '{max_tokens}', '400'
            )
        WHERE slug = 'empathic_v1'
        """
    )
