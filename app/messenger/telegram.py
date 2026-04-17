from __future__ import annotations

import httpx

from app.logging import get_logger
from app.messenger.base import MessengerTransport

log = get_logger(__name__)

_MAX_CALLBACK_DATA_BYTES = 64


class TelegramTransport(MessengerTransport):
    """Telegram Bot API транспорт.

    Использует httpx напрямую (НЕ python-telegram-bot).
    Формат: https://api.telegram.org/bot<TOKEN>/method
    """

    def __init__(self, bot_token: str):
        self.base_url = f"https://api.telegram.org/bot{bot_token}"
        self._token_set = bool(bot_token)
        # HTTP-клиент создаём per-request в _post() — persistent AsyncClient
        # привязывается к event loop создателя (FastAPI lifespan) и в celery
        # prefork-воркере падает с 'Event loop is closed'. См. BUG-002.

    @property
    def transport_name(self) -> str:
        return "telegram"

    async def send_text(self, recipient_id: str, text: str) -> dict:
        """POST /sendMessage — отправка текста."""
        return await self._post("sendMessage", {
            "chat_id": recipient_id,
            "text": text,
            "parse_mode": "HTML",
        })

    async def send_buttons(
        self, recipient_id: str, text: str, buttons: list[dict]
    ) -> dict:
        """POST /sendMessage с InlineKeyboardMarkup.

        buttons формат (унифицированный из pipeline):
        [{"title": "10:00", "payload": "slot_10_00"}, ...]

        callback_data ≤ 64 байт — обрезаем payload если длиннее.
        """
        keyboard = [
            [{
                "text": btn["title"],
                "callback_data": btn["payload"].encode()[:_MAX_CALLBACK_DATA_BYTES].decode(errors="ignore"),
            }]
            for btn in buttons
        ]
        return await self._post("sendMessage", {
            "chat_id": recipient_id,
            "text": text,
            "parse_mode": "HTML",
            "reply_markup": {"inline_keyboard": keyboard},
        })

    async def send_typing(self, recipient_id: str) -> dict:
        """POST /sendChatAction — typing indicator."""
        return await self._post("sendChatAction", {
            "chat_id": recipient_id,
            "action": "typing",
        })

    async def close(self) -> None:
        # HTTP-клиент создаётся per-request и закрывается автоматически.
        return None

    async def answer_callback_query(self, callback_query_id: str) -> dict:
        """POST /answerCallbackQuery — убирает loading-спиннер на кнопке."""
        return await self._post("answerCallbackQuery", {
            "callback_query_id": callback_query_id,
        })

    async def _post(self, method: str, payload: dict) -> dict:
        if not self._token_set:
            log.warning("telegram_send_skipped", reason="no bot token", method=method)
            return {}
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(f"{self.base_url}/{method}", json=payload)
        data = resp.json()
        if not data.get("ok"):
            log.error("telegram_api_error", method=method, response=data)
        return data
