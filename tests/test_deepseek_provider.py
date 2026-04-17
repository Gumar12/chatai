"""Тесты DeepSeekProvider — фабрика, маппинг ошибок, structured/tool-calls (stage 2.2)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import APIError, APITimeoutError, RateLimitError

from app.pipeline.providers import (
    DeepSeekProvider,
    NonRetryableError,
    RetryableError,
    get_provider,
)
from app.pipeline.providers import deepseek as ds_module
from app.pipeline.types import LLMConfig


@pytest.fixture
def cfg() -> LLMConfig:
    return LLMConfig(
        provider="deepseek", model="deepseek-chat", temperature=0.7, max_tokens=800
    )


@pytest.fixture(autouse=True)
def _reset_client():
    ds_module._client = None
    yield
    ds_module._client = None


def _fake_client(create_side_effect=None, create_return=None):
    client = SimpleNamespace()
    client.chat = SimpleNamespace()
    client.chat.completions = SimpleNamespace()
    mock = AsyncMock()
    if create_side_effect is not None:
        mock.side_effect = create_side_effect
    else:
        mock.return_value = create_return
    client.chat.completions.create = mock
    return client, mock


def _build_response(content: str | None = None, tool_calls=None):
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=20)
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    return SimpleNamespace(choices=[choice], usage=usage)


def test_factory_returns_deepseek(cfg):
    provider = get_provider(cfg)
    assert isinstance(provider, DeepSeekProvider)


def test_factory_anthropic_not_implemented():
    with pytest.raises(NotImplementedError):
        get_provider(LLMConfig(provider="anthropic", model="x"))


async def test_generate_structured_json(monkeypatch, cfg):
    client, mock = _fake_client(
        create_return=_build_response(
            content='{"parts": ["Привет"], "current_stage": "greeting"}'
        )
    )
    monkeypatch.setattr(ds_module, "_get_client", lambda: client)

    provider = DeepSeekProvider()
    resp = await provider.generate(
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        response_format={"type": "json_object"},
        config=cfg,
    )
    assert resp.parts == ["Привет"]
    assert resp.current_stage == "greeting"
    mock.assert_awaited_once()
    kwargs = mock.call_args.kwargs
    assert kwargs["model"] == "deepseek-chat"
    assert kwargs["response_format"] == {"type": "json_object"}


async def test_generate_tool_calls(monkeypatch, cfg):
    tool_call = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(
            name="check_availability", arguments='{"doctor_id": 1}'
        ),
    )
    client, _ = _fake_client(
        create_return=_build_response(content=None, tool_calls=[tool_call])
    )
    monkeypatch.setattr(ds_module, "_get_client", lambda: client)

    provider = DeepSeekProvider()
    resp = await provider.generate(
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "check_availability"}}],
        response_format=None,
        config=cfg,
    )
    assert resp.tool_calls and resp.tool_calls[0].name == "check_availability"
    assert resp.tool_calls[0].arguments == {"doctor_id": 1}
    assert resp.tool_calls[0].call_id == "call_1"


async def test_json_schema_downgraded_to_json_object(monkeypatch, cfg):
    """DeepSeek не поддерживает json_schema — провайдер делает downgrade
    на json_object + инжектит описание схемы в system-сообщение."""
    client, mock = _fake_client(
        create_return=_build_response(
            content='{"parts": ["ok"], "current_stage": "greeting"}'
        )
    )
    monkeypatch.setattr(ds_module, "_get_client", lambda: client)

    schema_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "bot_response",
            "schema": {"type": "object", "properties": {"parts": {"type": "array"}}},
        },
    }
    provider = DeepSeekProvider()
    await provider.generate(
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        response_format=schema_format,
        config=cfg,
    )
    kwargs = mock.call_args.kwargs
    assert kwargs["response_format"] == {"type": "json_object"}
    first = kwargs["messages"][0]
    assert first["role"] == "system"
    assert "JSON Schema" in first["content"]


async def test_timeout_is_retryable(monkeypatch, cfg):
    client, _ = _fake_client(
        create_side_effect=APITimeoutError(request=httpx.Request("POST", "https://x"))
    )
    monkeypatch.setattr(ds_module, "_get_client", lambda: client)

    provider = DeepSeekProvider()
    with pytest.raises(RetryableError) as exc:
        await provider.generate([], None, None, cfg)
    assert "timeout" in exc.value.reason


async def test_rate_limit_is_retryable_with_header(monkeypatch, cfg):
    resp = httpx.Response(
        status_code=429,
        headers={"retry-after": "90"},
        request=httpx.Request("POST", "https://x"),
    )
    err = RateLimitError("rate", response=resp, body={})
    client, _ = _fake_client(create_side_effect=err)
    monkeypatch.setattr(ds_module, "_get_client", lambda: client)

    provider = DeepSeekProvider()
    with pytest.raises(RetryableError) as exc:
        await provider.generate([], None, None, cfg)
    assert exc.value.retry_after == 90


async def test_auth_error_is_non_retryable(monkeypatch, cfg):
    req = httpx.Request("POST", "https://x")
    resp = httpx.Response(status_code=401, request=req)
    err = APIError("unauthorized", request=req, body={})
    err.status_code = 401
    err.response = resp
    client, _ = _fake_client(create_side_effect=err)
    monkeypatch.setattr(ds_module, "_get_client", lambda: client)

    provider = DeepSeekProvider()
    with pytest.raises(NonRetryableError):
        await provider.generate([], None, None, cfg)


async def test_server_error_is_retryable(monkeypatch, cfg):
    req = httpx.Request("POST", "https://x")
    err = APIError("server", request=req, body={})
    err.status_code = 503
    client, _ = _fake_client(create_side_effect=err)
    monkeypatch.setattr(ds_module, "_get_client", lambda: client)

    provider = DeepSeekProvider()
    with pytest.raises(RetryableError) as exc:
        await provider.generate([], None, None, cfg)
    assert "server_error" in exc.value.reason
