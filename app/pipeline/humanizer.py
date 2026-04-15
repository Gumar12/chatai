from __future__ import annotations

import asyncio
from typing import Iterable

from sqlalchemy import select

from app.db import operations as db_ops
from app.db.models import Message
from app.db.session import get_db_session
from app.logging import get_logger
from app.pipeline.types import PipelineContext, QuickReplyOption

log = get_logger(__name__)

_DELAY_MIN = 1.0
_DELAY_MAX = 4.0
_CHARS_PER_SEC = 30.0
_FALLBACK_TEXT = "Секунду, уточняю"


def calculate_delay(text: str) -> float:
    base = 1.0
    length_delay = len(text) / _CHARS_PER_SEC
    return min(_DELAY_MAX, max(_DELAY_MIN, base + length_delay))


def _quick_replies_to_meta(items: Iterable[QuickReplyOption]) -> list[dict]:
    return [
        {"content_type": "text", "title": qr.title, "payload": qr.payload}
        for qr in items
    ]


def _get_instagram():
    # lazy: разрываем циклический импорт (как в pipeline/intent.py)
    from app.main import app as fastapi_app

    return fastapi_app.state.instagram


async def _save_user_message_if_new(
    session_id: int, ig_message_id: str, content: str
) -> None:
    async with get_db_session() as db:
        existing = await db.execute(
            select(Message.id).where(Message.ig_message_id == ig_message_id)
        )
        if existing.scalar_one_or_none() is not None:
            return
        await db_ops.insert_message(
            db,
            session_id=session_id,
            role="user",
            content=content,
            ig_message_id=ig_message_id,
        )


async def send_response(ctx: PipelineContext) -> None:
    if ctx.llm_response is None:
        log.warning("humanizer_no_response", session_id=ctx.session_id)
        return

    parts = list(ctx.llm_response.parts) or [_FALLBACK_TEXT]
    instagram = _get_instagram()

    # user message — сохраняем до отправки ответов, если ещё не сохранён
    if ctx.session_id is not None and ctx.ig_message_id and ctx.raw_text:
        try:
            await _save_user_message_if_new(
                ctx.session_id, ctx.ig_message_id, ctx.raw_text
            )
        except Exception as e:
            log.warning(
                "humanizer_save_user_failed",
                session_id=ctx.session_id,
                error=str(e),
            )

    last_idx = len(parts) - 1
    quick_replies = ctx.llm_response.quick_replies

    for i, part in enumerate(parts):
        try:
            await instagram.send_sender_action(ctx.ig_user_id, "typing_on")
        except Exception as e:
            log.warning(
                "humanizer_typing_failed",
                session_id=ctx.session_id,
                error=str(e),
            )

        await asyncio.sleep(calculate_delay(part))

        try:
            if i == last_idx and quick_replies:
                await instagram.send_quick_replies(
                    ctx.ig_user_id,
                    text=part,
                    quick_replies=_quick_replies_to_meta(quick_replies),
                )
            else:
                await instagram.send_text(ctx.ig_user_id, part)
        except Exception as e:
            log.warning(
                "humanizer_send_failed",
                session_id=ctx.session_id,
                part_index=i,
                error=str(e),
            )
            continue

        if ctx.session_id is not None:
            try:
                async with get_db_session() as db:
                    await db_ops.insert_message(
                        db,
                        session_id=ctx.session_id,
                        role="assistant",
                        content=part,
                    )
            except Exception as e:
                log.warning(
                    "humanizer_save_assistant_failed",
                    session_id=ctx.session_id,
                    error=str(e),
                )
