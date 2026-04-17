"""Shadow-mode orchestration helper (stage 2.3).

Вызывается из `app.tasks.pipeline` после успешного основного `call_llm`.
Помещает задачу `run_shadow` в Celery; основной поток не ждёт.
Инварианты см. ADR-007: shadow не отвечает клиенту, не блокирует, tools в dry_run.
"""
from __future__ import annotations

from app.config import get_settings
from app.db import operations as db_ops
from app.db.session import get_db_session
from app.logging import get_logger
from app.pipeline.types import LLMResponse, PipelineContext
from app.tasks.celery_app import celery_app

log = get_logger(__name__)

SHADOW_TASK_NAME = "app.tasks.shadow.run_shadow"


async def enqueue_shadow(ctx: PipelineContext, response: LLMResponse) -> None:
    """Найти активного shadow-персонажа и поставить задачу в Celery.

    Возвращается синхронно без блокировки основного потока. Любые ошибки
    (DB недоступна, нет shadow-character'а, Celery-broker недоступен)
    логируются WARNING и не пробрасываются — shadow не должен ронять клиента.
    """
    if ctx.session_id is None or ctx.session is None:
        return
    if not get_settings().SHADOW_ENABLED:
        return

    try:
        async with get_db_session() as db:
            shadow_char = await db_ops.get_shadow_character(db)
    except Exception as e:
        log.warning("shadow_lookup_failed", session_id=ctx.session_id, error=str(e))
        return

    if shadow_char is None:
        return

    try:
        celery_app.send_task(
            SHADOW_TASK_NAME,
            args=[
                ctx.session_id,
                ctx.raw_text or "",
                response.model_dump(),
                shadow_char.id,
                ctx.session.character_id,
            ],
        )
    except Exception as e:
        log.warning(
            "shadow_enqueue_failed",
            session_id=ctx.session_id,
            error=str(e),
        )
