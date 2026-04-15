from __future__ import annotations

from app.db import operations as db_ops
from app.db.session import get_db_session
from app.logging import get_logger
from app.pipeline.types import PipelineContext
from app.tasks.celery_app import celery_app

log = get_logger(__name__)

_FOLLOWUP_STAGES = {"intent_identified", "time_negotiation", "confirmation"}
_TERMINAL_STAGES = {"success", "complaint", "dropout"}
_FOLLOWUP_COUNTDOWN_SEC = 3 * 60 * 60  # 3 часа
_FOLLOWUP_TASK_NAME = "app.tasks.followup.followup"


def _existing_task_id(ctx: PipelineContext) -> str | None:
    if ctx.session is None or not ctx.session.metadata:
        return None
    return ctx.session.metadata.get("followup_task_id")


def _revoke(task_id: str, session_id: int | None) -> None:
    try:
        celery_app.control.revoke(task_id)
        log.info("followup_revoked", session_id=session_id, task_id=task_id)
    except Exception as e:
        log.warning(
            "followup_revoke_failed",
            session_id=session_id,
            task_id=task_id,
            error=str(e),
        )


async def _merge_session_metadata(session_id: int, patch: dict) -> None:
    async with get_db_session() as db:
        existing = await db_ops.get_session(db, session_id)
        merged = dict(existing.metadata_ or {}) if existing else {}
        merged.update(patch)
        await db_ops.update_session(db, session_id, metadata_=merged)


async def schedule_followup(ctx: PipelineContext) -> None:
    if ctx.llm_response is None or ctx.session_id is None:
        return

    stage = ctx.llm_response.current_stage
    old_task_id = _existing_task_id(ctx)

    if stage in _TERMINAL_STAGES:
        if old_task_id:
            _revoke(old_task_id, ctx.session_id)
        return

    if stage not in _FOLLOWUP_STAGES:
        return

    if old_task_id:
        _revoke(old_task_id, ctx.session_id)

    async_result = celery_app.send_task(
        _FOLLOWUP_TASK_NAME,
        args=[ctx.session_id],
        countdown=_FOLLOWUP_COUNTDOWN_SEC,
    )

    await _merge_session_metadata(
        ctx.session_id, {"followup_task_id": async_result.id}
    )

    log.info(
        "followup_scheduled",
        session_id=ctx.session_id,
        task_id=async_result.id,
        countdown=_FOLLOWUP_COUNTDOWN_SEC,
    )
