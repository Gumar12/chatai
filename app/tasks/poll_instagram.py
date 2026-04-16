"""Celery beat задача: polling Instagram DM через instagrapi.

Каждые N секунд (IG_POLL_INTERVAL) проверяет новые сообщения
и передаёт их в pipeline через gate.process_event().
"""

from __future__ import annotations

import asyncio

import redis as sync_redis_lib

from app.config import get_settings
from app.tasks.celery_app import celery_app

# Redis ключ для хранения last_seen timestamp
LAST_SEEN_KEY = "ig_private:last_seen_ts"


@celery_app.task(name="poll_instagram_dm", bind=True, max_retries=3)
def poll_instagram_dm(self):
    """Синхронная задача — instagrapi блокирующий."""
    settings = get_settings()
    if settings.MESSENGER_TYPE != "instagram_private":
        return

    if not settings.IG_USERNAME:
        return

    # Sync Redis для Celery worker
    r = sync_redis_lib.from_url(settings.REDIS_URL, decode_responses=True)
    last_seen = float(r.get(LAST_SEEN_KEY) or 0)

    # Инициализация клиента и логин
    from app.messenger.instagram_private import InstagrapiTransport

    transport = InstagrapiTransport(
        username=settings.IG_USERNAME,
        password=settings.IG_PASSWORD,
        session_path=settings.IG_SESSION_PATH,
    )
    transport.login()

    # Получить новые сообщения
    messages = transport.get_new_messages(last_seen_ts=last_seen)
    if not messages:
        return

    # Обновить last_seen до максимального timestamp среди новых сообщений
    max_ts = max(m["timestamp"] for m in messages)
    r.set(LAST_SEEN_KEY, str(max_ts))

    # Конвертировать в MessagingEvent и отправить в pipeline
    from app.schemas import MessageContent, MessagingEvent, Recipient, Sender

    for msg in messages:
        event = MessagingEvent(
            sender=Sender(id=msg["user_id"]),
            recipient=Recipient(id="bot"),
            timestamp=int(msg["timestamp"] * 1000),
            message=MessageContent(
                mid=f"igp_{msg['message_id']}",
                text=msg["text"],
            ),
        )
        from app.pipeline.gate import process_event

        asyncio.get_event_loop().run_until_complete(process_event(event))
