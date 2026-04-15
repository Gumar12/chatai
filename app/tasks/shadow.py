from __future__ import annotations

from app.logging import get_logger, setup_logging
from app.tasks.celery_app import celery_app

setup_logging()
log = get_logger(__name__)


@celery_app.task(name="app.tasks.shadow.run_shadow")
def run_shadow(
    session_id: int,
    raw_text: str,
    primary_response: dict,
    shadow_character_id: int,
) -> None:
    """Stub: полная реализация в phase-2."""
    log.info(
        "shadow_evaluation_skipped",
        reason="not_implemented_phase1",
        session_id=session_id,
        shadow_character_id=shadow_character_id,
    )
