"""Роутер для приёма Telegram webhook updates."""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.logging import get_logger
from app.pipeline.gate import process_event as gate_process_event
from app.schemas import MessageContent, MessagingEvent, Postback, Recipient, Sender

log = get_logger(__name__)

router = APIRouter(prefix="/webhook/telegram")


class TelegramMessagingEvent(MessagingEvent):
    """MessagingEvent с дополнительными полями для Telegram-транспорта.

    Расширяет базовую модель полями _messenger_type и _telegram_chat_id
    чтобы gate.process_event мог получить их через getattr().
    """

    model_config = {"extra": "allow"}

    _messenger_type: str = "telegram"
    _telegram_chat_id: str = ""


async def _process_telegram_event(event: MessagingEvent, chat_id: str) -> None:
    """Обёртка над gate.process_event с логированием."""
    log.info(
        "telegram_event_received",
        sender=event.sender.id,
        chat_id=chat_id,
        has_message=event.message is not None,
        has_postback=event.postback is not None,
    )
    try:
        await gate_process_event(event)
    except Exception as e:
        log.error(
            "telegram_gate_process_event_error",
            error=str(e),
            error_type=type(e).__name__,
        )


async def _answer_callback_query(callback_query_id: str) -> None:
    """Отвечает на callback_query чтобы убрать loading-спиннер."""
    from fastapi import Request as _Request  # noqa: F401 — only for typing hint
    from app.messenger.telegram import TelegramTransport

    settings = get_settings()
    if not settings.TELEGRAM_BOT_TOKEN:
        return
    transport = TelegramTransport(settings.TELEGRAM_BOT_TOKEN)
    try:
        await transport.answer_callback_query(callback_query_id)
    finally:
        await transport.close()


@router.post("")
async def handle_telegram_update(
    request: Request, background_tasks: BackgroundTasks
) -> JSONResponse:
    """Принимает Telegram Update, конвертирует в MessagingEvent, передаёт в gate."""
    raw = await request.json()

    # Проверка secret_token (Telegram webhook security)
    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    settings = get_settings()
    if settings.TELEGRAM_WEBHOOK_SECRET and secret != settings.TELEGRAM_WEBHOOK_SECRET:
        log.warning("telegram_webhook_forbidden", reason="secret_token_mismatch")
        return JSONResponse({"error": "forbidden"}, status_code=403)

    callback_query = raw.get("callback_query")

    # Извлечь message — либо прямое, либо из callback_query
    if callback_query:
        message = callback_query.get("message")
    else:
        message = raw.get("message")

    if not message:
        return JSONResponse({"status": "ok"})

    chat_id = str(message["chat"]["id"])
    from_user = (callback_query or message).get("from", {})
    user_id = str(from_user.get("id", chat_id))

    # Текст: из message.text или callback_query.data
    text = ""
    quick_reply_payload = None
    postback: Postback | None = None

    if callback_query:
        data = callback_query.get("data", "")
        text = data
        quick_reply_payload = data
        postback = Postback(title=data, payload=data)
        # Убрать loading-спиннер в background
        cq_id = str(callback_query.get("id", ""))
        if cq_id:
            background_tasks.add_task(_answer_callback_query, cq_id)
    elif message.get("text"):
        text = message["text"]

    if not text:
        return JSONResponse({"status": "ok"})

    event = TelegramMessagingEvent(
        sender=Sender(id=user_id),
        recipient=Recipient(id="bot"),
        timestamp=int(message.get("date", 0)) * 1000,
        message=MessageContent(
            mid=f"tg_{raw.get('update_id', '')}",
            text=text,
        ),
        postback=postback,
    )
    # Пробрасываем тип транспорта — gate читает через getattr(event, "_messenger_type", ...)
    object.__setattr__(event, "_messenger_type", "telegram")
    object.__setattr__(event, "_telegram_chat_id", chat_id)

    background_tasks.add_task(_process_telegram_event, event, chat_id)
    return JSONResponse({"status": "ok"})
