import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete

from app.db.models import ProcessedWebhook
from app.db.session import dispose_engine, get_sessionmaker, init_engine
from app.logging import get_logger, setup_logging
from app.tasks.celery_app import celery_app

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
    """Delete processed webhook dedup records older than 7 days."""

    async def run():
        init_engine()
        try:
            deleted = await _cleanup()
            log.info("cleanup_done", deleted=deleted)
            return {"deleted": deleted}
        finally:
            await dispose_engine()

    return asyncio.run(run())
