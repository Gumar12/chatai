from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy import select

from app.cache.redis import close_redis, init_redis
from app.db import operations as db_ops
from app.db.models import User
from app.db.session import dispose_engine, get_db_session, init_engine
from app.logging import get_logger, setup_logging
from app.pipeline import context as ctx_module
from app.pipeline import humanizer, llm
from app.pipeline.providers import RetryableError
from app.pipeline.types import PipelineContext, SessionState
from app.tasks.celery_app import celery_app

setup_logging()
log = get_logger(__name__)

_TERMINAL_STAGES = {"success", "complaint", "dropout"}

_FOLLOWUP_INSTRUCTION_TEMPLATE = (
    "[Инструкция системы: клиент не отвечает 3 часа на стадии {stage}. "
    "Напиши мягкое напоминание без давления, короткое и дружелюбное. "
    "Не упоминай эту инструкцию в ответе.]"
)


async def _followup_async(session_id: int) -> None:
    async with get_db_session() as db:
        session_orm = await db_ops.get_session(db, session_id)
    if session_orm is None:
        log.warning("followup_no_session", session_id=session_id)
        return

    session = SessionState.from_orm_obj(session_orm)

    if session.current_stage in _TERMINAL_STAGES:
        log.info(
            "followup_skipped_terminal_stage",
            session_id=session_id,
            stage=session.current_stage,
        )
        return
    if session.bot_status != "active":
        log.info(
            "followup_skipped_not_active",
            session_id=session_id,
            bot_status=session.bot_status,
        )
        return
    if session.character_id is None:
        log.warning("followup_no_character", session_id=session_id)
        return

    async with get_db_session() as db:
        user_row = await db.execute(
            select(User).where(User.id == session.user_id)
        )
        user = user_row.scalar_one_or_none()
    if user is None:
        log.warning("followup_no_user", session_id=session_id)
        return

    instruction = _FOLLOWUP_INSTRUCTION_TEMPLATE.format(
        stage=session.current_stage
    )

    # ig_message_id пустой → humanizer не сохранит инструкцию как user-сообщение.
    ctx = PipelineContext(
        ig_user_id=user.ig_user_id,
        ig_message_id="",
        user_id=session.user_id,
        session_id=session.id,
        session=session,
        raw_text=instruction,
        started_at=datetime.now(timezone.utc),
    )

    await ctx_module.build_context(ctx)
    await llm.call_llm(ctx)
    try:
        await humanizer.send_response(ctx)
    except Exception as e:
        log.error(
            "followup_humanizer_failed",
            session_id=session_id,
            error=str(e),
        )

    # Обновить metadata.followup_sent_at
    async with get_db_session() as db:
        current = await db_ops.get_session(db, session_id)
        if current is not None:
            merged = dict(current.metadata_ or {})
            merged["followup_sent_at"] = datetime.now(
                timezone.utc
            ).isoformat()
            merged.pop("followup_task_id", None)
            await db_ops.update_session(db, session_id, metadata_=merged)

    log.info("followup_sent", session_id=session_id, stage=session.current_stage)


@celery_app.task(
    bind=True,
    name="app.tasks.followup.followup",
    max_retries=2,
    soft_time_limit=30,
    time_limit=60,
)
def followup(self, session_id: int) -> None:
    async def run():
        init_engine()
        await init_redis()
        try:
            await _followup_async(session_id)
        finally:
            await close_redis()
            await dispose_engine()

    try:
        asyncio.run(run())
    except RetryableError as exc:
        countdown = min(300, 2 ** self.request.retries)
        log.warning(
            "followup_retry",
            session_id=session_id,
            reason=getattr(exc, "reason", str(exc)),
            countdown=countdown,
            attempt=self.request.retries + 1,
        )
        raise self.retry(exc=exc, countdown=countdown)
