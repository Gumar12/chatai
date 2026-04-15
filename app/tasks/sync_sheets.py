from __future__ import annotations

from app.logging import get_logger, setup_logging
from app.tasks.celery_app import celery_app

setup_logging()
log = get_logger(__name__)


@celery_app.task(name="app.tasks.sync_sheets.sync_appointments")
def sync_appointments() -> None:
    """Stub: полная реализация в phase-2."""
    log.info("sync_sheets_skipped", reason="not_implemented_phase1", target="appointments")


@celery_app.task(name="app.tasks.sync_sheets.sync_complaints")
def sync_complaints() -> None:
    """Stub: полная реализация в phase-2."""
    log.info("sync_sheets_skipped", reason="not_implemented_phase1", target="complaints")
