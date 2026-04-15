"""Общие фикстуры для тестов phase-1.

Цель: позволить запускать `pytest tests/` без поднятого Postgres/Redis/Meta.
Подменяем критические инфраструктурные точки:
- Redis → fakeredis (in-memory)
- env-переменные → фиксированные тестовые значения
"""
from __future__ import annotations

import os

# До импорта app.* — заполнить env, иначе Settings упадёт на DATABASE_URL.
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")
os.environ.setdefault("META_APP_SECRET", "test_app_secret")
os.environ.setdefault("META_VERIFY_TOKEN", "test_verify_token")
os.environ.setdefault("META_PAGE_ACCESS_TOKEN", "test_page_token")
os.environ.setdefault("ADMIN_IG_IDS", "admin_ig_id_1,admin_ig_id_2")
os.environ.setdefault("VERIFY_SIGNATURE", "true")
os.environ.setdefault("APP_ENV", "dev")

import fakeredis.aioredis
import pytest

from app.cache import redis as redis_module
from app.config import get_settings


@pytest.fixture(autouse=True)
def _reset_settings_cache():
    """Сбрасываем lru_cache на Settings, чтобы env-патчи в тестах подхватывались."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def fake_redis(monkeypatch):
    """In-memory Redis, доступный через app.cache.redis.get_redis()."""
    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(redis_module, "_redis", fake, raising=False)
    return fake
