from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING

from app.logging import get_logger
from app.messenger.base import MessengerTransport

log = get_logger(__name__)

if TYPE_CHECKING:
    pass


class InstagrapiTransport(MessengerTransport):
    """Instagram DM через неофициальный Private API (instagrapi).

    ВНИМАНИЕ: только для dev/staging. Для prod использовать instagram_official.
    Библиотека синхронная — все вызовы оборачиваем в asyncio.to_thread().
    """

    def __init__(self, username: str, password: str, session_path: str = ""):
        # Lazy import: instagrapi может быть не установлена в prod-образе
        from instagrapi import Client as IGClient  # type: ignore[import]

        self.cl = IGClient()
        self._username = username
        self._password = password
        self._session_path = Path(session_path) if session_path else None
        self._logged_in = False

    def login(self) -> None:
        """Синхронный логин. Вызывать из Celery worker или startup."""
        # Попытка загрузить сохранённую сессию
        if self._session_path and self._session_path.exists():
            try:
                session_data = json.loads(self._session_path.read_text())
                self.cl.set_settings(session_data)
                self.cl.get_timeline_feed()  # проверка: сессия жива?
                self._logged_in = True
                log.info("instagrapi_session_loaded", path=str(self._session_path))
                return
            except Exception as e:
                log.warning("instagrapi_session_stale_relogin", error=str(e))

        self.cl.login(self._username, self._password)
        self._logged_in = True
        log.info("instagrapi_logged_in", username=self._username)

        # Сохранить сессию
        if self._session_path:
            self._session_path.parent.mkdir(parents=True, exist_ok=True)
            self._session_path.write_text(json.dumps(self.cl.get_settings()))
            log.info("instagrapi_session_saved", path=str(self._session_path))

    @property
    def transport_name(self) -> str:
        return "instagram_private"

    async def send_text(self, recipient_id: str, text: str) -> dict:
        """Отправка текста в DM через instagrapi.

        recipient_id = Instagram user PK (числовой ID).
        """
        if not self._logged_in:
            log.warning("instagrapi_not_logged_in")
            return {}
        result = await asyncio.to_thread(
            self.cl.direct_send, text, user_ids=[int(recipient_id)]
        )
        return {"message_id": str(result.id) if result else None}

    async def send_buttons(
        self, recipient_id: str, text: str, buttons: list[dict]
    ) -> dict:
        """Instagram Private API не поддерживает кнопки.

        Fallback: текст + нумерованный список.
        Пример:
            Выберите время:
            1. 10:00
            2. 11:00
            (напишите номер)
        """
        lines = [text, ""]
        for i, btn in enumerate(buttons, 1):
            lines.append(f"{i}. {btn['title']}")
        lines.append("")
        lines.append("(напишите номер)")
        return await self.send_text(recipient_id, "\n".join(lines))

    async def send_typing(self, recipient_id: str) -> dict:
        """instagrapi не поддерживает typing indicator — no-op."""
        return {}

    async def close(self) -> None:
        """Сохранить сессию при shutdown."""
        if self._session_path and self._logged_in:
            try:
                self._session_path.write_text(json.dumps(self.cl.get_settings()))
                log.info("instagrapi_session_saved_on_close", path=str(self._session_path))
            except Exception as e:
                log.warning("instagrapi_session_save_failed", error=str(e))

    # --- Методы для polling (вызываются из Celery task) ---

    def get_new_messages(self, last_seen_ts: float = 0) -> list[dict]:
        """Получить новые DM-сообщения с timestamp > last_seen_ts.

        Возвращает список:
        [{"thread_id": ..., "user_id": ..., "text": ..., "timestamp": ..., "message_id": ...}]
        """
        threads = self.cl.direct_threads(amount=20)
        new_messages = []
        for thread in threads:
            for msg in thread.messages:
                if msg.timestamp and msg.timestamp.timestamp() > last_seen_ts:
                    # Исключаем свои сообщения; берём только текстовые
                    if msg.user_id != self.cl.user_id and msg.item_type == "text":
                        new_messages.append({
                            "thread_id": str(thread.id),
                            "user_id": str(msg.user_id),
                            "text": msg.text or "",
                            "timestamp": msg.timestamp.timestamp(),
                            "message_id": str(msg.id),
                        })
        return new_messages
