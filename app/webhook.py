from __future__ import annotations

import hashlib
import hmac

from fastapi import APIRouter, BackgroundTasks, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.config import get_settings
from app.logging import get_logger
from app.pipeline.gate import process_event as gate_process_event
from app.schemas import MessagingEvent, WebhookPayload

log = get_logger(__name__)
router = APIRouter()


def _verify_signature(raw_body: bytes, signature_header: str, app_secret: str) -> bool:
    if not signature_header.startswith("sha256="):
        return False
    received_sig = signature_header[7:]
    expected_sig = hmac.new(
        key=app_secret.encode(),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(received_sig, expected_sig)


async def _process_event(event: MessagingEvent) -> None:
    """Обёртка над gate.process_event с логированием на входе."""
    log.info(
        "webhook_event_received",
        sender=event.sender.id,
        recipient=event.recipient.id,
        has_message=event.message is not None,
        has_postback=event.postback is not None,
    )
    try:
        await gate_process_event(event)
    except Exception as e:
        log.error("gate_process_event_error", error=str(e), error_type=type(e).__name__)


@router.get("/webhook", response_model=None)
async def verify_webhook(
    request: Request,
    hub_mode: str | None = Query(None, alias="hub.mode"),
    hub_verify_token: str | None = Query(None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(None, alias="hub.challenge"),
):
    settings = get_settings()

    if hub_mode != "subscribe":
        return JSONResponse({"error": "invalid_mode"}, status_code=403)

    if not hub_verify_token or not hmac.compare_digest(
        hub_verify_token, settings.META_VERIFY_TOKEN
    ):
        log.warning("verify_token_mismatch")
        return JSONResponse({"error": "forbidden"}, status_code=403)

    return PlainTextResponse(hub_challenge or "", status_code=200)


@router.post("/webhook")
async def handle_webhook(request: Request, background_tasks: BackgroundTasks) -> JSONResponse:
    settings = get_settings()
    raw_body = await request.body()

    if settings.VERIFY_SIGNATURE:
        sig_header = request.headers.get("X-Hub-Signature-256", "")
        if not _verify_signature(raw_body, sig_header, settings.META_APP_SECRET):
            log.warning("signature_failed", body_len=len(raw_body))
            return JSONResponse({"error": "forbidden"}, status_code=403)

    try:
        payload = WebhookPayload.model_validate_json(raw_body)
    except Exception:
        log.warning("webhook_schema_error", body_len=len(raw_body))
        return JSONResponse({"status": "ok"})

    for entry in payload.entry:
        for event in entry.messaging:
            background_tasks.add_task(_process_event, event)

    return JSONResponse({"status": "ok"})
