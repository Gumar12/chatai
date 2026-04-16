from __future__ import annotations

from abc import ABC, abstractmethod


class MessengerTransport(ABC):
    """Абстракция мессенджер-транспорта.

    Все мессенджеры (Instagram Official, Telegram, Instagram Private)
    реализуют этот интерфейс. Pipeline работает ТОЛЬКО через него.
    """

    @abstractmethod
    async def send_text(self, recipient_id: str, text: str) -> dict: ...

    @abstractmethod
    async def send_buttons(
        self, recipient_id: str, text: str, buttons: list[dict]
    ) -> dict:
        """Кнопки: Quick Replies (Instagram) / InlineKeyboard (Telegram).

        buttons формат (унифицированный):
        [{"title": "10:00", "payload": "slot_10_00"}, ...]
        """
        ...

    @abstractmethod
    async def send_typing(self, recipient_id: str) -> dict:
        """Индикатор «печатает…»."""
        ...

    @abstractmethod
    async def close(self) -> None: ...

    @property
    @abstractmethod
    def transport_name(self) -> str:
        """'instagram_official' | 'telegram' | 'instagram_private'"""
        ...
