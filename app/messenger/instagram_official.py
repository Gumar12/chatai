from __future__ import annotations

import httpx

from app.logging import get_logger
from app.messenger.base import MessengerTransport

log = get_logger(__name__)


class InstagramOfficialTransport(MessengerTransport):
    """Instagram Messaging через официальный Meta Graph API."""

    def __init__(self, access_token: str, api_version: str = "v21.0"):
        self.base_url = f"https://graph.instagram.com/{api_version}/me"
        self.params = {"access_token": access_token}
        self.client = httpx.AsyncClient(timeout=15.0)
        self._token_set = bool(access_token)

    @property
    def transport_name(self) -> str:
        return "instagram_official"

    async def close(self) -> None:
        await self.client.aclose()

    async def _post(self, payload: dict) -> dict:
        if not self._token_set:
            log.warning("instagram_send_skipped", reason="no access token")
            return {}
        resp = await self.client.post(
            f"{self.base_url}/messages",
            params=self.params,
            json=payload,
        )
        if resp.status_code != 200:
            log.error(
                "instagram_api_error",
                status=resp.status_code,
                body=resp.text[:500],
            )
        return resp.json() if resp.status_code == 200 else {"error": resp.text[:500]}

    async def send_text(self, recipient_id: str, text: str) -> dict:
        return await self._post({
            "recipient": {"id": recipient_id},
            "message": {"text": text},
        })

    async def send_buttons(
        self, recipient_id: str, text: str, buttons: list[dict]
    ) -> dict:
        quick_replies = [
            {"content_type": "text", "title": btn["title"], "payload": btn["payload"]}
            for btn in buttons
        ]
        return await self._post({
            "recipient": {"id": recipient_id},
            "message": {"text": text, "quick_replies": quick_replies},
        })

    async def send_typing(self, recipient_id: str) -> dict:
        return await self._post({
            "recipient": {"id": recipient_id},
            "sender_action": "typing_on",
        })

    # --- Instagram-специфичные методы (не в ABC) ---

    async def send_sender_action(self, recipient_id: str, action: str) -> dict:
        return await self._post({
            "recipient": {"id": recipient_id},
            "sender_action": action,
        })

    async def send_template(self, recipient_id: str, template_payload: dict) -> dict:
        return await self._post({
            "recipient": {"id": recipient_id},
            "message": {"attachment": template_payload},
        })
