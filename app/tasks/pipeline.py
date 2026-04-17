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
from app.pipeline import logger as funnel_logger
from app.pipeline import debounce, scheduler
from app.pipeline.providers import RetryableError
from app.pipeline.shadow import enqueue_shadow
from app.pipeline.types import PipelineContext, SessionState
from app.tasks.celery_app import celery_app

setup_logging()
log = get_logger(__name__)


async def _load_session_state(session_id: int) -> SessionState | None:
    async with get_db_session() as db:
        session_orm = await db_ops.get_session(db, session_id)
    if session_orm is None:
        return None
    return SessionState.from_orm_obj(session_orm)


async def _load_ig_user_id(user_id: int) -> str | None:
    async with get_db_session() as db:
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
    return user.ig_user_id if user else None


def _build_ctx(
    ig_user_id: str,
    ig_message_id: str,
    session: SessionState,
    raw_text: str,
) -> PipelineContext:
    return PipelineContext(
        ig_user_id=ig_user_id,
        ig_message_id=ig_message_id,
        sender_id=ig_user_id,
        user_id=session.user_id,
        session_id=session.id,
        session=session,
        raw_text=raw_text,
        started_at=datetime.now(timezone.utc),
    )


async def _run_pipeline(ctx: PipelineContext) -> None:
    await ctx_module.build_context(ctx)
    await llm.call_llm(ctx)
    try:
        if ctx.llm_response is not None:
            await enqueue_shadow(ctx, ctx.llm_response)
    except Exception as e:
        log.warning(
            "shadow_fork_failed", session_id=ctx.session_id, error=str(e)
        )
    try:
        await humanizer.send_response(ctx)
    except Exception as e:
        # Сообщение уже могло уйти частично — не ретраим весь pipeline.
        log.error(
            "humanizer_fatal_skip_retry",
            session_id=ctx.session_id,
            error=str(e),
        )
    try:
        await funnel_logger.log_event(ctx)
    except Exception as e:
        log.warning("logger_failed", session_id=ctx.session_id, error=str(e))
    try:
        await scheduler.schedule_followup(ctx)
    except Exception as e:
        log.warning(
            "scheduler_failed", session_id=ctx.session_id, error=str(e)
        )


async def _process_debounced_async(ig_user_id: str, session_id: int) -> None:
    raw_text = await debounce.flush(ig_user_id)
    if not raw_text.strip():
        log.info(
            "debounce_empty_buffer",
            ig_user_id=ig_user_id,
            session_id=session_id,
        )
        return

    session = await _load_session_state(session_id)
    if session is None:
        log.warning("process_debounced_no_session", session_id=session_id)
        return
    if session.bot_status != "active":
        log.info(
            "process_debounced_session_not_active",
            session_id=session_id,
            bot_status=session.bot_status,
        )
        return
    if session.character_id is None:
        log.warning("process_debounced_no_character", session_id=session_id)
        return

    synthetic_mid = (
        f"debounced:{ig_user_id}:{int(datetime.now(timezone.utc).timestamp())}"
    )
    ctx = _build_ctx(ig_user_id, synthetic_mid, session, raw_text)
    await _run_pipeline(ctx)


async def _process_hot_lead_async(session_id: int, raw_text: str) -> None:
    session = await _load_session_state(session_id)
    if session is None:
        log.warning("process_hot_lead_no_session", session_id=session_id)
        return
    if session.bot_status != "active":
        log.info(
            "process_hot_lead_session_not_active",
            session_id=session_id,
            bot_status=session.bot_status,
        )
        return
    if session.character_id is None:
        log.warning("process_hot_lead_no_character", session_id=session_id)
        return

    ig_user_id = await _load_ig_user_id(session.user_id)
    if ig_user_id is None:
        log.warning("process_hot_lead_no_user", session_id=session_id)
        return

    synthetic_mid = (
        f"hotlead:{session_id}:{int(datetime.now(timezone.utc).timestamp())}"
    )
    ctx = _build_ctx(ig_user_id, synthetic_mid, session, raw_text)
    await _run_pipeline(ctx)


def _ensure_transport() -> None:
    """Инициализирует transport в FastAPI app.state для Celery worker."""
    from app.main import app as fastapi_app

    if hasattr(fastapi_app.state, "transport"):
        return
    from app.config import get_settings
    settings = get_settings()
    if settings.MESSENGER_TYPE == "telegram":
        from app.messenger import TelegramTransport
        fastapi_app.state.transport = TelegramTransport(settings.TELEGRAM_BOT_TOKEN)
    elif settings.MESSENGER_TYPE == "instagram_private":
        from app.messenger import InstagrapiTransport
        fastapi_app.state.transport = InstagrapiTransport(
            username=settings.IG_USERNAME,
            password=settings.IG_PASSWORD,
            session_path=settings.IG_SESSION_PATH,
        )
    else:
        from app.messenger import InstagramOfficialTransport
        fastapi_app.state.transport = InstagramOfficialTransport(
            settings.META_PAGE_ACCESS_TOKEN, settings.META_API_VERSION
        )


def _run_with_engine(coro_factory) -> None:
    async def run():
        init_engine()
        await init_redis()
        _ensure_transport()
        try:
            await coro_factory()
        finally:
            await close_redis()
            await dispose_engine()

    asyncio.run(run())


@celery_app.task(
    bind=True,
    name="app.tasks.pipeline.process_debounced",
    max_retries=3,
    soft_time_limit=30,
    time_limit=60,
)
def process_debounced(self, ig_user_id: str, session_id: int) -> None:
    try:
        _run_with_engine(
            lambda: _process_debounced_async(ig_user_id, session_id)
        )
    except RetryableError as exc:
        countdown = min(300, 2 ** self.request.retries)
        log.warning(
            "process_debounced_retry",
            ig_user_id=ig_user_id,
            session_id=session_id,
            reason=getattr(exc, "reason", str(exc)),
            countdown=countdown,
            attempt=self.request.retries + 1,
        )
        raise self.retry(exc=exc, countdown=countdown)


@celery_app.task(
    bind=True,
    name="app.tasks.pipeline.process_hot_lead",
    max_retries=2,
    soft_time_limit=30,
    time_limit=60,
)
def process_hot_lead(self, session_id: int, raw_text: str) -> None:
    try:
        _run_with_engine(
            lambda: _process_hot_lead_async(session_id, raw_text)
        )
    except RetryableError as exc:
        countdown = min(300, 2 ** self.request.retries)
        log.warning(
            "process_hot_lead_retry",
            session_id=session_id,
            reason=getattr(exc, "reason", str(exc)),
            countdown=countdown,
            attempt=self.request.retries + 1,
        )
        raise self.retry(exc=exc, countdown=countdown)
