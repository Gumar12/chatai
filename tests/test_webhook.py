"""Тесты webhook-эндпоинтов: GET-верификация и HMAC-подпись POST."""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import webhook as webhook_module


@pytest.fixture
def client(monkeypatch):
    # Глушим _process_event, чтобы не лез в БД/pipeline во время теста webhook.
    async def _noop(event):  # noqa: ARG001
        return None

    monkeypatch.setattr(webhook_module, "_process_event", _noop)

    app = FastAPI()
    app.include_router(webhook_module.router)
    with TestClient(app) as c:
        yield c


def _sign(body: bytes, secret: str = "test_app_secret") -> str:
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={sig}"


# ── GET /webhook (verify) ──────────────────────────────────────────────


def test_get_verify_success(client):
    r = client.get(
        "/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "test_verify_token",
            "hub.challenge": "challenge_42",
        },
    )
    assert r.status_code == 200
    assert r.text == "challenge_42"


def test_get_verify_wrong_token(client):
    r = client.get(
        "/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "WRONG",
            "hub.challenge": "x",
        },
    )
    assert r.status_code == 403


def test_get_verify_wrong_mode(client):
    r = client.get(
        "/webhook",
        params={
            "hub.mode": "unsubscribe",
            "hub.verify_token": "test_verify_token",
            "hub.challenge": "x",
        },
    )
    assert r.status_code == 403


# ── POST /webhook (HMAC) ───────────────────────────────────────────────


def _payload(text: str = "hi") -> bytes:
    return json.dumps(
        {
            "object": "instagram",
            "entry": [
                {
                    "id": "page_1",
                    "time": 1700000000,
                    "messaging": [
                        {
                            "sender": {"id": "user_1"},
                            "recipient": {"id": "page_1"},
                            "timestamp": 1700000000,
                            "message": {"mid": "mid_test_1", "text": text},
                        }
                    ],
                }
            ],
        }
    ).encode()


def test_post_valid_signature_returns_200(client):
    body = _payload()
    r = client.post(
        "/webhook",
        content=body,
        headers={
            "X-Hub-Signature-256": _sign(body),
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_post_invalid_signature_returns_403(client):
    body = _payload()
    bad = "sha256=" + "0" * 64
    r = client.post(
        "/webhook",
        content=body,
        headers={"X-Hub-Signature-256": bad, "Content-Type": "application/json"},
    )
    assert r.status_code == 403
    assert r.json() == {"error": "forbidden"}


def test_post_missing_signature_returns_403(client):
    body = _payload()
    r = client.post(
        "/webhook", content=body, headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 403


def test_post_invalid_payload_still_200(client):
    """Невалидная Pydantic-схема: не реконнектим Meta, отвечаем 200 OK."""
    body = b'{"garbage": true}'
    r = client.post(
        "/webhook",
        content=body,
        headers={
            "X-Hub-Signature-256": _sign(body),
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 200
