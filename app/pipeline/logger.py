from __future__ import annotations

from app.db import operations as db_ops
from app.db.session import get_db_session
from app.logging import get_logger
from app.pipeline.types import PipelineContext

log = get_logger(__name__)

_TERMINAL_STAGES = {"success", "complaint", "dropout"}


async def log_event(ctx: PipelineContext) -> None:
    if ctx.llm_response is None or ctx.session_id is None:
        return

    new_stage = ctx.llm_response.current_stage
    old_stage = ctx.session.current_stage if ctx.session else None

    stage_changed = new_stage != old_stage
    is_terminal = new_stage in _TERMINAL_STAGES

    if stage_changed or is_terminal:
        async with get_db_session() as db:
            await db_ops.insert_funnel_event(
                db,
                session_id=ctx.session_id,
                stage=new_stage,
                metadata={
                    "prev_stage": old_stage,
                    "character_id": ctx.character.id if ctx.character else None,
                },
            )

    async with get_db_session() as db:
        await db_ops.update_session(db, ctx.session_id, current_stage=new_stage)

    log.info(
        "stage_transition",
        session_id=ctx.session_id,
        from_stage=old_stage,
        to_stage=new_stage,
    )
