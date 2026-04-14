from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


# --- Incoming: Instagram Webhook ---

class Sender(BaseModel):
    id: str


class Recipient(BaseModel):
    id: str


class QuickReplyPayload(BaseModel):
    payload: str


class Referral(BaseModel):
    ref: Optional[str] = None
    ad_id: Optional[str] = None
    source: Optional[str] = None
    type: Optional[str] = None


class MessageContent(BaseModel):
    mid: str
    text: Optional[str] = None
    is_echo: bool = False
    is_deleted: bool = False
    is_unsupported: bool = False
    quick_reply: Optional[QuickReplyPayload] = None
    referral: Optional[Referral] = None
    attachments: Optional[list[dict]] = None


class Postback(BaseModel):
    title: str
    payload: str


class MessagingEvent(BaseModel):
    sender: Sender
    recipient: Recipient
    timestamp: int
    message: Optional[MessageContent] = None
    postback: Optional[Postback] = None


class WebhookEntry(BaseModel):
    id: str
    time: int
    messaging: list[MessagingEvent] = []


class WebhookPayload(BaseModel):
    object: Literal["instagram"]
    entry: list[WebhookEntry]
