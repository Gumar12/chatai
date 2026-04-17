from __future__ import annotations

import httpx

from app.config import get_settings
from app.db.operations import insert_admin_alert
from app.db.session import get_db_session
from app.logging import get_logger

log = get_logger(__name__)


async def record_admin_alert(
    session_id: int | None, reason: str, excerpt: str | None = None
) -> None:
    """MVP: пишем алерт в БД + WARNING-лог. Telegram/email — опционально отдельно."""
    try:
        async with get_db_session() as db:
            await insert_admin_alert(db, session_id, reason, excerpt)
    except Exception as e:
        log.error("admin_alert_db_insert_failed", error=str(e))
    log.warning(
        "admin_alert",
        session_id=session_id,
        reason=reason,
        excerpt=(excerpt or "")[:200],
    )
    settings = get_settings()
    admin_email = getattr(settings, "ADMIN_ALERT_EMAIL", "") or settings.ADMIN_EMAIL
    if admin_email:
        # Email-отправка опциональна: фактическую интеграцию оставляем на будущее.
        log.info("admin_alert_email_stub", to=admin_email, reason=reason)


def _format_context(context: dict) -> str:
    return "\n".join(f"{k}: {v}" for k, v in context.items())


async def alert_admin(channel: str, message: str, context: dict) -> None:
    """Уведомить администратора. Phase-1: только Telegram; slack/email — заглушки."""
    settings = get_settings()
    payload = f"{message}\n\n{_format_context(context)}"

    try:
        if channel == "telegram":
            if not settings.ADMIN_NOTIFY_BOT_TOKEN or not settings.ADMIN_NOTIFY_CHAT_ID:
                log.warning("telegram_alert_skipped", reason="no token or chat_id")
                return
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    f"https://api.telegram.org/bot{settings.ADMIN_NOTIFY_BOT_TOKEN}/sendMessage",
                    json={
                        "chat_id": settings.ADMIN_NOTIFY_CHAT_ID,
                        "text": payload,
                    },
                )
                if resp.status_code != 200:
                    log.error(
                        "telegram_alert_failed",
                        status=resp.status_code,
                        body=resp.text[:300],
                    )
        elif channel == "slack":
            log.warning("alert_channel_not_implemented", channel="slack")
        elif channel == "email":
            log.warning("alert_channel_not_implemented", channel="email")
        else:
            log.warning("alert_channel_unknown", channel=channel)
    except Exception as e:
        log.error("alert_admin_error", error=str(e))
