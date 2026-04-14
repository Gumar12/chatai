# Этап 0.3: FastAPI skeleton — /health, /readiness, lifespan

## Цель

Создать работающее FastAPI-приложение со структурой `app/main.py`, `app/config.py`, `app/logging.py`. Два эндпоинта `/health` и `/readiness` отвечают 200. `docker compose up app` запускает uvicorn без ошибок.

## Зависит от

- Этапы: 0.1 (нужна структура + docker-compose + requirements)
- Документация: [CONTEXT.md](../CONTEXT.md), [4-green/monitoring.md](../4-green/monitoring.md) (секции Health, Readiness, Логирование), [4-green/cicd.md](../4-green/cicd.md) (команда запуска uvicorn)

## Контекст (обязательно прочитать)

1. [4-green/monitoring.md](../4-green/monitoring.md) — **обязательно** секции «Health / Readiness» и «Логирование»
2. [4-green/cicd.md](../4-green/cicd.md) → env-переменные (что читаем в config.py)

## Файлы

### Будут созданы
- `app/config.py` — `Settings` через pydantic-settings, читает из env
- `app/logging.py` — настройка structlog (JSON в prod, console renderer в dev)
- `app/main.py` — FastAPI app, lifespan, два эндпоинта
- `app/__init__.py` — `__version__ = "0.0.1"`

### Будут изменены
- Ничего (первая реализация app)

### НЕ трогаем
- БД/Redis/Celery подключения — это 0.4 (в этом этапе readiness возвращает просто 200)
- Webhook эндпоинты — phase-1

## Шаги

### Шаг 1: app/__init__.py

```python
__version__ = "0.0.1"
```

### Шаг 2: app/config.py

```python
from functools import lru_cache
from typing import Literal
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")

    # App
    APP_ENV: Literal["dev", "staging", "prod"] = "dev"
    APP_PORT: int = 8000
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    CLINIC_TZ: str = "Asia/Almaty"

    # Meta
    META_APP_ID: str = ""
    META_APP_SECRET: str = ""
    META_PAGE_ACCESS_TOKEN: str = ""
    META_VERIFY_TOKEN: str = ""
    META_API_VERSION: str = "v21.0"
    VERIFY_SIGNATURE: bool = True

    # Admin
    ADMIN_IG_IDS: str = ""  # CSV
    ADMIN_NOTIFY_CHANNEL: Literal["telegram", "slack", "email"] = "telegram"
    ADMIN_NOTIFY_BOT_TOKEN: str = ""
    ADMIN_NOTIFY_CHAT_ID: str = ""
    ADMIN_EMAIL: str = ""
    SLACK_WEBHOOK_URL: str = ""

    # LLM
    OPENAI_API_KEY: str = ""
    ANTHROPIC_API_KEY: str = ""
    DEEPSEEK_API_KEY: str = ""
    INTENT_CLASSIFIER_MODEL: str = "gpt-5-nano"
    INTENT_CLASSIFIER_ENABLED: bool = True
    INTENT_CONFIDENCE_THRESHOLD: float = 0.7

    # Google Sheets
    GOOGLE_SA_KEY_PATH: str = "/secrets/google-sa.json"
    GOOGLE_SHEET_ID: str = ""

    # DB
    DATABASE_URL: str

    # Redis / Celery
    REDIS_URL: str = "redis://redis:6379/0"
    CELERY_BROKER_URL: str = "redis://redis:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://redis:6379/2"

    # Business
    DEFAULT_CONSULTATION_DURATION_MIN: int = 60

    @property
    def admin_ig_id_list(self) -> list[str]:
        return [s.strip() for s in self.ADMIN_IG_IDS.split(",") if s.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

**Проверка:** `python -c "from app.config import get_settings; print(get_settings().APP_ENV)"` внутри контейнера → выводит `dev`.

### Шаг 3: app/logging.py

```python
import logging
import sys
import structlog
from app.config import get_settings


def setup_logging() -> None:
    settings = get_settings()
    level = getattr(logging, settings.LOG_LEVEL)

    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)

    processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    if settings.APP_ENV == "dev":
        processors.append(structlog.dev.ConsoleRenderer(colors=True))
    else:
        processors.append(structlog.processors.JSONRenderer())

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None):
    return structlog.get_logger(name)
```

### Шаг 4: app/main.py

```python
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app import __version__
from app.config import get_settings
from app.logging import setup_logging, get_logger

setup_logging()
log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    log.info("app_starting", env=settings.APP_ENV, version=__version__)
    # Инициализация клиентов будет в 0.4
    # app.state.db = ...
    # app.state.redis = ...
    yield
    log.info("app_stopping")
    # Cleanup в 0.4


app = FastAPI(
    title="LogoChat AI",
    version=__version__,
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "version": __version__}


@app.get("/readiness")
async def readiness() -> JSONResponse:
    # В этом этапе нет зависимостей → всегда ok.
    # В 0.4 добавим реальные проверки (db, redis).
    checks = {"app": "ok"}
    return JSONResponse(content={"status": "ready", "checks": checks}, status_code=200)
```

### Шаг 5: Запуск

```bash
docker compose --profile dev up -d postgres redis
docker compose up -d --build app
docker compose logs app
```

**Ожидаемо:**
- В логах: `app_starting env=dev version=0.0.1`
- `curl http://localhost:8000/health` → `{"status":"ok","version":"0.0.1"}`
- `curl http://localhost:8000/readiness` → `{"status":"ready","checks":{"app":"ok"}}`
- `curl http://localhost:8000/docs` открывает Swagger UI

### Шаг 6: Проверка Docker healthcheck

Добавить в `docker-compose.yml` для `app` (если ещё нет):
```yaml
app:
  healthcheck:
    test: ["CMD", "python", "-c", "import httpx; exit(0 if httpx.get('http://localhost:8000/health').status_code==200 else 1)"]
    interval: 10s
    timeout: 5s
    retries: 3
    start_period: 10s
```

**Проверка:** `docker compose ps` показывает `app` в статусе `healthy` через ~15 сек.

## Критерии приёмки

- [ ] `docker compose up -d app` поднимает контейнер
- [ ] `docker compose ps` показывает `app (healthy)`
- [ ] `curl http://localhost:8000/health` → 200, корректный JSON
- [ ] `curl http://localhost:8000/readiness` → 200
- [ ] `curl http://localhost:8000/docs` открывает Swagger UI
- [ ] В логах видны structured JSON (или красивый console в dev)
- [ ] `get_settings()` работает, читает из `.env`
- [ ] `APP_ENV=dev` → console renderer в логах, `APP_ENV=prod` → JSON

## Потенциальные ловушки

- **`DATABASE_URL` обязателен в Settings** → если не задан в `.env`, Settings упадёт при старте. Это ок (fail fast)
- **Забыть `setup_logging()` ДО первого `get_logger()`** → structlog не настроится
- **lru_cache на get_settings()** → settings кешируются. Если менять `.env` без рестарта — не подхватится. Это правильное поведение
- **`ConsoleRenderer(colors=True)` в Docker без TTY** → может спамить ANSI-коды. Docker compose обычно TTY поддерживает, но в проде `JSONRenderer` обязателен

## Что не делать

- **Не подключай БД/Redis** — это 0.4
- **Не пиши webhook роуты** — это phase-1
- **Не добавляй middleware** (кроме штатных FastAPI) — Meta signature middleware в phase-1
- **Не пиши тесты** — отдельный этап в phase-1 или phase-2

## Коммит

```
feat: FastAPI skeleton with health/readiness endpoints

- app/config.py: Settings via pydantic-settings
- app/logging.py: structlog setup (JSON in prod, console in dev)
- app/main.py: FastAPI app with lifespan, /health, /readiness
- Docker healthcheck on app service

Stage: 0.3
```
