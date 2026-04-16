from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from redis.exceptions import RedisError

from app.cache.redis import get_redis
from app.config import get_settings
from app.db.operations import insert_funnel_event, update_session
from app.db.session import get_db_session
from app.logging import get_logger
from app.notifications import alert_admin
from app.pipeline.types import IntentResult

if TYPE_CHECKING:
    from app.pipeline.types import PipelineContext

log = get_logger(__name__)

# Загружаются в FastAPI lifespan через load_keywords().
URGENT_KEYWORDS: set[str] = set()
HOT_KEYWORDS: set[str] = set()


def _read_keywords(path: Path) -> set[str]:
    if not path.exists():
        log.warning("keywords_file_missing", path=str(path))
        return set()
    result: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        token = line.strip().lower()
        if token:
            result.add(token)
    return result


def load_keywords(urgent_path: Path, hot_path: Path) -> None:
    global URGENT_KEYWORDS, HOT_KEYWORDS
    URGENT_KEYWORDS = _read_keywords(urgent_path)
    HOT_KEYWORDS = _read_keywords(hot_path)
    log.info(
        "keywords_loaded",
        urgent_count=len(URGENT_KEYWORDS),
        hot_count=len(HOT_KEYWORDS),
    )


def classify_intent(text: str) -> IntentResult:
    """Phase-1: только keyword-matcher. LLM-уровень — отдельный этап."""
    settings = get_settings()
    lower = (text or "").lower()

    for kw in URGENT_KEYWORDS:
        if kw in lower:
            return IntentResult(
                intent="urgent",
                confidence=1.0,
                reason=f"keyword:{kw}",
                source="keyword",
            )

    for kw in HOT_KEYWORDS:
        if kw in lower:
            return IntentResult(
                intent="hot_lead",
                confidence=1.0,
                reason=f"keyword:{kw}",
                source="keyword",
            )

    # Уровень 2 (LLM) отложен до более поздних этапов; в phase-1 всегда normal.
    if not settings.INTENT_CLASSIFIER_ENABLED:
        return IntentResult(intent="normal", confidence=1.0, source="keyword")
    return IntentResult(intent="normal", confidence=1.0, source="keyword")


async def escalate_to_admin(
    ctx: "PipelineContext", reason: str, urgency: str = "urgent"
) -> None:
    """Замолкаем на клиенте, отправляем короткое сообщение, алертим админа."""
    settings = get_settings()

    # 1. Замолкаем (current_stage не трогаем — CHECK-констрейнт запрещает "escalated")
    async with get_db_session() as db:
        await update_session(db, ctx.session_id, bot_status="paused")
        await insert_funnel_event(
            db,
            ctx.session_id,
            "escalated",
            metadata={"reason": reason, "urgency": urgency},
        )

    try:
        redis = get_redis()
        await redis.setex(f"session:paused:{ctx.session_id}", 3600, "1")
    except RedisError as e:
        log.warning("redis_set_paused_failed", error=str(e))

    # 2. Короткое сообщение клиенту
    try:
        from app.main import app as fastapi_app  # lazy: разрываем циклический импорт
        transport = fastapi_app.state.transport
        await transport.send_text(
            ctx.sender_id or ctx.ig_user_id,
            "Благодарю за обращение! Администратор подключится к вам в ближайшие минуты.",
        )
    except Exception as e:
        log.warning("transport_send_failed_in_escalate", error=str(e))

    # 3. Алерт админу
    await alert_admin(
        channel=settings.ADMIN_NOTIFY_CHANNEL,
        message=f"🔥 {urgency.upper()} | session {ctx.session_id}",
        context={
            "session_id": ctx.session_id,
            "ig_user_id": ctx.ig_user_id,
            "user_message": (ctx.raw_text or "")[:200],
            "reason": reason,
        },
    )

    log.info(
        "client_escalated",
        session_id=ctx.session_id,
        reason=reason,
        urgency=urgency,
    )
