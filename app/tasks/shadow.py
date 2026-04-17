"""run_shadow Celery task (stage 2.3).

Загружает shadow-персонажа, строит shadow-контекст (dry_run=True) и вызывает
`call_llm`. Записывает пару {primary_response, shadow_response} в таблицу
`shadow_evaluations`. Никогда не отправляет ответ клиенту.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from app.cache.redis import close_redis, init_redis
from app.db import operations as db_ops
from app.db.session import dispose_engine, get_db_session, init_engine
from app.logging import get_logger, setup_logging
from app.pipeline import context as ctx_module
from app.pipeline import llm
from app.pipeline.types import PipelineContext, SessionState
from app.tasks.celery_app import celery_app

setup_logging()
log = get_logger(__name__)


async def _run_shadow_async(
    session_id: int,
    user_message: str,
    primary_response: dict,
    shadow_character_id: int,
    primary_character_id: int | None,
) -> None:
    async with get_db_session() as db:
        session_orm = await db_ops.get_session(db, session_id)
        shadow_char = await db_ops.load_character(db, shadow_character_id)

    if session_orm is None:
        log.warning("shadow_no_session", session_id=session_id)
        return

    session_state = SessionState.from_orm_obj(session_orm)
    # Подменяем character_id у session на shadow, чтобы build_context загрузил
    # историю сессии, но с shadow-персонажем.
    session_state.character_id = shadow_char.id

    shadow_ctx = PipelineContext(
        ig_user_id="shadow",
        ig_message_id=f"shadow:{session_id}:{int(datetime.now(timezone.utc).timestamp())}",
        user_id=session_state.user_id,
        session_id=session_id,
        session=session_state,
        raw_text=user_message,
        started_at=datetime.now(timezone.utc),
        dry_run=True,
    )

    # build_context сам загрузит character, историю, authors_note и system_prompt.
    # character берётся из session.character_id — мы его уже подменили на shadow.
    await ctx_module.build_context(shadow_ctx)
    shadow_response = await llm.call_llm(shadow_ctx)

    async with get_db_session() as db:
        await db_ops.insert_shadow_evaluation(
            db,
            session_id=session_id,
            user_message=user_message,
            primary_character_id=primary_character_id,
            primary_response=primary_response,
            shadow_character_id=shadow_char.id,
            shadow_response=shadow_response.model_dump(),
        )

    log.info(
        "shadow_evaluation_recorded",
        session_id=session_id,
        primary_character_id=primary_character_id,
        shadow_character_id=shadow_char.id,
    )


def _run_with_engine(coro_factory) -> None:
    async def run():
        init_engine()
        await init_redis()
        try:
            await coro_factory()
        finally:
            await close_redis()
            await dispose_engine()

    asyncio.run(run())


@celery_app.task(
    bind=True,
    name="app.tasks.shadow.run_shadow",
    max_retries=1,
    soft_time_limit=45,
    time_limit=90,
)
def run_shadow(
    self,
    session_id: int,
    user_message: str,
    primary_response: dict,
    shadow_character_id: int,
    primary_character_id: int | None = None,
) -> None:
    try:
        _run_with_engine(
            lambda: _run_shadow_async(
                session_id,
                user_message,
                primary_response,
                shadow_character_id,
                primary_character_id,
            )
        )
    except Exception as e:
        # Инвариант ADR-007: shadow не влияет на клиента. Ошибку логируем,
        # не пробрасываем (max_retries=1 покроет временные сбои, но если
        # уже второй заход — молча выходим).
        log.warning(
            "shadow_failed",
            session_id=session_id,
            shadow_character_id=shadow_character_id,
            error=str(e),
            attempt=self.request.retries + 1,
        )
        if self.request.retries < self.max_retries:
            raise self.retry(exc=e, countdown=10)
