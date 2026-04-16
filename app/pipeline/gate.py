from __future__ import annotations

import random
from datetime import datetime, timezone
from typing import Optional

from redis.exceptions import RedisError
from sqlalchemy import select

from app.cache.redis import get_redis
from app.config import get_settings
from app.db.models import Character
from app.db.operations import (
    get_or_create_session,
    get_session_by_ig_user,
    insert_webhook_if_new,
    update_session,
    upsert_user,
)
from app.db.session import get_db_session
from app.logging import get_logger
from app.pipeline import debounce, intent
from app.pipeline.types import IntentResult, PipelineContext, SessionState
from app.schemas import MessagingEvent

log = get_logger(__name__)


# ─── Дедупликация ──────────────────────────────────────────────────────


async def is_duplicate(mid: str) -> bool:
    """True если уже обрабатывали; Redis primary, processed_webhooks fallback."""
    try:
        redis = get_redis()
        if await redis.exists(f"dedup:msg:{mid}"):
            return True
        await redis.setex(f"dedup:msg:{mid}", 600, "1")
        return False
    except RedisError as e:
        log.warning("redis_dedup_failed_falling_back_to_db", error=str(e))
        async with get_db_session() as db:
            inserted = await insert_webhook_if_new(db, mid)
        return not inserted


# ─── Character selection ───────────────────────────────────────────────


async def pick_character_by_traffic_share() -> Optional[Character]:
    """Weighted random по активным не-shadow персонажам."""
    async with get_db_session() as db:
        result = await db.execute(
            select(Character).where(
                Character.is_active == True,  # noqa: E712
                Character.is_shadow == False,  # noqa: E712
            )
        )
        characters = list(result.scalars().all())

    if not characters:
        return None

    total = sum(float(c.traffic_share or 0) for c in characters)
    if total <= 0:
        return characters[0]

    r = random.uniform(0, total)
    accum = 0.0
    for c in characters:
        accum += float(c.traffic_share or 0)
        if r <= accum:
            return c
    return characters[-1]


# ─── Echo (админ перехватил) ───────────────────────────────────────────


async def _handle_echo(recipient_ig_id: str) -> None:
    async with get_db_session() as db:
        session = await get_session_by_ig_user(db, recipient_ig_id)
        if not session:
            log.info("echo_but_no_session", ig_user_id=recipient_ig_id)
            return
        await update_session(db, session.id, bot_status="paused")

    try:
        redis = get_redis()
        await redis.setex(f"session:paused:{session.id}", 3600, "1")
    except RedisError as e:
        log.warning("redis_pause_set_failed", error=str(e))
    log.info("session_paused_by_admin_echo", session_id=session.id)


# ─── /bot on | off | status ────────────────────────────────────────────


async def check_bot_commands(
    text: str, session_id: int, sender_ig_id: str
) -> Optional[str]:
    """Парсит /bot on|off|status. Только для админов. Возвращает 'pause'/'resume'/'status'/None."""
    settings = get_settings()
    if sender_ig_id not in settings.admin_ig_id_list:
        return None

    cmd = (text or "").strip().lower()
    if cmd == "/bot off":
        async with get_db_session() as db:
            await update_session(db, session_id, bot_status="paused")
        try:
            redis = get_redis()
            await redis.setex(f"session:paused:{session_id}", 3600, "1")
        except RedisError as e:
            log.warning("redis_pause_set_failed", error=str(e))
        log.info("bot_command_pause", session_id=session_id)
        return "pause"

    if cmd == "/bot on":
        async with get_db_session() as db:
            await update_session(db, session_id, bot_status="active")
        try:
            redis = get_redis()
            await redis.delete(f"session:paused:{session_id}")
        except RedisError as e:
            log.warning("redis_pause_clear_failed", error=str(e))
        log.info("bot_command_resume", session_id=session_id)
        return "resume"

    if cmd == "/bot status":
        log.info("bot_command_status", session_id=session_id)
        return "status"

    return None


# ─── bot_status check (Redis → БД) ─────────────────────────────────────


async def _is_session_paused(session_id: int, bot_status: str) -> bool:
    if bot_status != "active":
        return True
    try:
        redis = get_redis()
        if await redis.exists(f"session:paused:{session_id}"):
            return True
    except RedisError as e:
        log.warning("redis_paused_check_failed", error=str(e))
    return False


# ─── Главный вход ──────────────────────────────────────────────────────


async def process_event(event: MessagingEvent) -> Optional[PipelineContext]:
    # 1. Определение типа события
    if event.postback:
        text = event.postback.payload or ""
        mid = f"postback:{event.sender.id}:{event.timestamp}"
        is_echo = False
        referral = None
        quick_reply_payload = event.postback.payload
    elif event.message:
        if event.message.is_deleted or event.message.is_unsupported:
            log.info("skipped_unsupported_message", mid=event.message.mid)
            return None
        text = event.message.text or ""
        mid = event.message.mid
        is_echo = event.message.is_echo
        referral = event.message.referral
        quick_reply_payload = (
            event.message.quick_reply.payload if event.message.quick_reply else None
        )
    else:
        log.info("skipped_unknown_event_type")
        return None

    # 2. Дедупликация
    if await is_duplicate(mid):
        log.info("deduplicated", mid=mid)
        return None

    # 3. is_echo — админ ответил в директе, клиент — в event.recipient
    if is_echo:
        await _handle_echo(event.recipient.id)
        return None

    # 4. UPSERT user (+ 5. get_or_create_session без выбора character внутри)
    async with get_db_session() as db:
        metadata = None
        if referral is not None:
            metadata = {"referral": referral.model_dump()}
        user = await upsert_user(db, event.sender.id, metadata=metadata)
        session_orm = await get_or_create_session(db, user.id, with_character=False)

    # 5b. Character selection — weighted random, если ещё не назначен
    if not session_orm.character_id:
        character = await pick_character_by_traffic_share()
        if character is None:
            log.error("no_active_characters", session_id=session_orm.id)
            return None
        async with get_db_session() as db:
            await update_session(db, session_orm.id, character_id=character.id)
        session_orm.character_id = character.id

    # 6. Спец-команды /bot on|off|status (только от админов).
    # Проверяем ДО bot_status, иначе /bot on не сможет разбудить paused-сессию.
    command = await check_bot_commands(text, session_orm.id, event.sender.id)
    if command in ("pause", "resume", "status"):
        return None

    # 7. bot_status проверка (Redis кэш → БД)
    if await _is_session_paused(session_orm.id, session_orm.bot_status):
        log.info("session_paused_gate_returns_none", session_id=session_orm.id)
        return None

    # 8. Intent classification (phase-1: keyword-only)
    intent_result: IntentResult = intent.classify_intent(text)

    # 9. Сборка PipelineContext
    ctx = PipelineContext(
        ig_user_id=event.sender.id,
        ig_message_id=mid,
        sender_id=event.sender.id,
        messenger_type=getattr(event, "_messenger_type", "instagram_official"),
        user_id=user.id,
        session_id=session_orm.id,
        session=SessionState.from_orm_obj(session_orm),
        raw_text=text,
        referral=referral,
        quick_reply_payload=quick_reply_payload,
        intent=intent_result,
        started_at=datetime.now(timezone.utc),
    )

    log.info(
        "intent_classified",
        session_id=ctx.session_id,
        intent=intent_result.intent,
        source=intent_result.source,
        reason=intent_result.reason,
    )

    # 10. Ветвление по intent
    if intent_result.intent == "urgent":
        await intent.escalate_to_admin(
            ctx, reason=intent_result.reason, urgency="urgent"
        )
        return None

    # Phase-1: hot_lead / spam / off_topic / normal идут через общий debounce.
    # Отдельный high-priority path для hot_lead — phase-2 (ADR-008).
    await debounce.enqueue(ctx)
    return ctx
