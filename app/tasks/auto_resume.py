"""Авто-снятие паузы с сессий, которые висят >N часов.

Причина: админ может забыть /resume после эскалации; сессия остаётся paused
бесконечно, клиент не получает ответов. Beat-tick раз в 10 мин ищет
stale-paused и возвращает active. Timestamp — `chat_sessions.updated_at`,
который обновляется только при set_session_pause (пока paused, pipeline
не трогает сессию → timestamp надёжен).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.cache.redis import close_redis, init_redis
from app.config import get_settings
from app.db.models import ChatSession
from app.db.session import dispose_engine, get_sessionmaker, init_engine
from app.logging import get_logger, setup_logging
from app.tasks.celery_app import celery_app

setup_logging()
log = get_logger(__name__)


async def _find_stale_paused(hours: int) -> list[int]:
    sm = get_sessionmaker()
    cutoff = datetime.now(tz=timezone.utc) - timedelta(hours=hours)
    async with sm() as session:
        result = await session.execute(
            select(ChatSession.id).where(
                ChatSession.bot_status == "paused",
                ChatSession.updated_at < cutoff,
            )
        )
        return list(result.scalars().all())


async def _run(hours: int) -> dict:
    from app.pipeline.gate import set_session_pause  # lazy: cycle-safe

    init_engine()
    await init_redis()
    try:
        ids = await _find_stale_paused(hours)
        for sid in ids:
            await set_session_pause(sid, paused=False)
            log.info("session_auto_resumed", session_id=sid, hours=hours)
        return {"resumed": len(ids)}
    finally:
        await close_redis()
        await dispose_engine()


@celery_app.task(name="app.tasks.auto_resume.auto_resume_paused_sessions")
def auto_resume_paused_sessions() -> dict:
    hours = get_settings().PAUSE_AUTO_RESUME_HOURS
    if hours <= 0:
        log.info("auto_resume_disabled")
        return {"skipped": True}
    result = asyncio.run(_run(hours))
    if result.get("resumed"):
        log.info("auto_resume_done", **result)
    return result
