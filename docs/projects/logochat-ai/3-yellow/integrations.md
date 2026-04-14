# Интеграции — Внешние системы

> Все внешние API: endpoints, auth, форматы, ошибки, retry. Используется в [2-red/core-logic.md](../2-red/core-logic.md) и [1-core/state.md](../1-core/state.md).

## Обзор

| Система | Назначение | Модуль-обёртка |
|---------|-----------|----------------|
| Meta Graph API (Instagram) | Приём webhook, отправка сообщений | `app/instagram.py` |
| OpenAI API | LLM (GPT-4o-mini) + embeddings | `app/pipeline/providers/openai.py` |
| Anthropic API | LLM (Claude Haiku) alt-провайдер | `app/pipeline/providers/anthropic.py` |
| DeepSeek API | LLM alt-провайдер (OpenAI-compat) | `app/pipeline/providers/deepseek.py` |
| Google Sheets | Визуальная копия записей для админа | `app/integrations/google_sheets.py` |

---

## Meta Graph API (Instagram Messaging)

**Базовый URL:** `https://graph.instagram.com/{API_VERSION}/me/` (API_VERSION = `v21.0` на момент написания)

**Auth:** Bearer token через query-параметр `access_token=<PAGE_ACCESS_TOKEN>`

### Endpoint: POST /me/messages (отправка текста)

- **Вызов:** `POST https://graph.instagram.com/v21.0/me/messages?access_token=<TOKEN>`
- **Headers:** `Content-Type: application/json`
- **Body:**
  ```json
  {
    "recipient": {"id": "<IGSID>"},
    "message": {"text": "<TEXT>"}
  }
  ```
- **Успех 200:**
  ```json
  {"recipient_id": "<IGSID>", "message_id": "<MID>"}
  ```
- **Ошибки:**
  | Код | Причина | Действие |
  |-----|---------|----------|
  | 400 | `Invalid recipient` / `Message too long` (>1000 симв) | лог, fallback текст |
  | 401 | Токен истёк | критично, alert админу, Token refresh |
  | 403 | Нет прав на Messaging | критично, лог |
  | 429 | Rate limit | retry Celery `countdown=60` |
  | 5xx | Meta проблема | retry exp. backoff, max 3 |
- **Таймаут:** 15 сек

### Endpoint: POST /me/messages (Quick Replies)

Тот же endpoint, другой body:
```json
{
  "recipient": {"id": "<IGSID>"},
  "message": {
    "text": "Выберите время:",
    "quick_replies": [
      {"content_type": "text", "title": "10:00", "payload": "slot_10_00"},
      {"content_type": "text", "title": "11:00", "payload": "slot_11_00"}
    ]
  }
}
```
**Ограничения:** до 13 кнопок, `title` ≤ 20 символов, `payload` ≤ 1000.

### Endpoint: POST /me/messages (Sender Actions)

```json
{
  "recipient": {"id": "<IGSID>"},
  "sender_action": "typing_on"  // или "typing_off", "mark_seen"
}
```
**Что показывает клиенту:** индикатор «печатает…» (typing_on) 20 сек максимум или до следующего сообщения.

### Endpoint: POST /me/messages (Generic Template, карусели)

```json
{
  "recipient": {"id": "<IGSID>"},
  "message": {
    "attachment": {
      "type": "template",
      "payload": {
        "template_type": "generic",
        "elements": [
          {
            "title": "Логопед Иванова",
            "subtitle": "Стаж 12 лет, постановка Р/Л",
            "image_url": "https://...",
            "buttons": [
              {"type": "postback", "title": "Записаться", "payload": "book_doc_1"}
            ]
          }
        ]
      }
    }
  }
}
```
**Ограничения:** до 10 элементов в карусели.

### Endpoint: GET /me (получить info о странице)

- **Вызов:** `GET /me?fields=id,username,name&access_token=<TOKEN>`
- **Назначение:** проверка токена при старте приложения
- **Успех:** `{"id": "...", "username": "...", "name": "..."}`

### Webhook (входящие события)

См. [1-core/types.md](../1-core/types.md) — полная структура `WebhookPayload`.
**Auth проверка:** `X-Hub-Signature-256` — см. [2-red/rbac.md](../2-red/rbac.md).

### Python-клиент

Нет официальной библиотеки → прямые HTTP через `httpx.AsyncClient`:

```python
class InstagramAPI:
    def __init__(self, access_token, api_version="v21.0"):
        self.base = f"https://graph.instagram.com/{api_version}/me"
        self.client = httpx.AsyncClient(timeout=15.0)
        self.params = {"access_token": access_token}

    async def send_text(self, recipient_id, text): ...
    async def send_quick_replies(self, recipient_id, text, quick_replies): ...
    async def send_sender_action(self, recipient_id, action): ...
    async def send_template(self, recipient_id, template_payload): ...
```

### Retry-стратегия
- **429, 5xx** → Celery retry: `countdown=min(60 * 2**retry, 600)`, max_retries=5
- **4xx (кроме 429)** → не повторяем, лог + alert
- **Timeout** → как 5xx

### Webhook versioning

Meta периодически меняет формат. Слежение:
- Подписка в Meta App Dashboard → notification при deprecation
- Тесты на реальных webhook'ах при каждом обновлении API_VERSION в env

---

## OpenAI API

**Базовый URL:** `https://api.openai.com/v1`

**Auth:** `Authorization: Bearer <OPENAI_API_KEY>`

### Endpoint: POST /v1/chat/completions

- **Модель:** `gpt-4o-mini` (по умолчанию) или `gpt-4o`
- **Body:**
  ```json
  {
    "model": "gpt-4o-mini",
    "messages": [...],
    "tools": [...],
    "tool_choice": "auto",
    "response_format": {"type": "json_schema", "json_schema": {...}},
    "temperature": 0.7,
    "max_tokens": 1000
  }
  ```
- **Успех 200:**
  ```json
  {
    "choices": [{
      "message": {
        "role": "assistant",
        "content": "{...json...}",
        "tool_calls": [...]
      },
      "finish_reason": "stop" | "tool_calls" | "length"
    }],
    "usage": {"prompt_tokens": ..., "completion_tokens": ..., "total_tokens": ...}
  }
  ```
- **Ошибки:**
  | Код | Тип | Действие |
  |-----|-----|----------|
  | 400 | `invalid_request_error` | лог, fallback |
  | 401 | `authentication_error` | критично, alert |
  | 429 | `rate_limit_exceeded` / `insufficient_quota` | retry с backoff, если quota — alert |
  | 500/502/503 | `server_error` | retry exp. backoff |
  | Timeout | — | retry 3 раза |
- **Таймаут:** 30 сек
- **Retry:** exponential backoff (2, 4, 8 сек), max 3

### Endpoint: POST /v1/embeddings

- **Модель:** `text-embedding-3-small` (1536-dim, $0.02/1M токенов)
- **Body:**
  ```json
  {"model": "text-embedding-3-small", "input": "<текст>"}
  ```
- **Успех:**
  ```json
  {"data": [{"embedding": [0.1, -0.2, ...]}]}
  ```
- **Кэширование:** `redis.setex(f"emb:{sha256(text)}", 86400, json(embedding))` — 24 часа, экономим на повторных запросах.

### Python-клиент

```python
from openai import AsyncOpenAI
client = AsyncOpenAI(api_key=env.OPENAI_API_KEY, timeout=30.0)
```

---

## Anthropic API

**Базовый URL:** `https://api.anthropic.com/v1`

**Auth:** `x-api-key: <ANTHROPIC_API_KEY>` + `anthropic-version: 2023-06-01`

### Endpoint: POST /v1/messages

- **Модель:** `claude-haiku-4-5` (быстрая, дешёвая) или `claude-sonnet-4-5`
- **Body:**
  ```json
  {
    "model": "claude-haiku-4-5",
    "system": "<SYSTEM_PROMPT>",
    "messages": [
      {"role": "user", "content": "..."},
      {"role": "assistant", "content": "..."}
    ],
    "tools": [{"name": "...", "description": "...", "input_schema": {...}}],
    "max_tokens": 1024
  }
  ```
- **Отличие от OpenAI:**
  - `system` — отдельный top-level параметр (не в `messages`)
  - `tools` — формат `input_schema` вместо `parameters`
  - Нет `response_format` → структурированный вывод через tool_use «respond_with_structure»
- **Успех 200:**
  ```json
  {
    "content": [
      {"type": "text", "text": "..."},
      {"type": "tool_use", "id": "...", "name": "...", "input": {...}}
    ],
    "stop_reason": "end_turn" | "tool_use" | "max_tokens"
  }
  ```
- **Ошибки:** аналогично OpenAI (401, 429, 500).

### Python-клиент
```python
from anthropic import AsyncAnthropic
client = AsyncAnthropic(api_key=env.ANTHROPIC_API_KEY)
```

---

## DeepSeek API

**Базовый URL:** `https://api.deepseek.com/v1`

**Auth:** `Authorization: Bearer <DEEPSEEK_API_KEY>`

**Совместимость:** OpenAI-compatible API. Используем тот же клиент `AsyncOpenAI`, но с `base_url`:

```python
client = AsyncOpenAI(
    api_key=env.DEEPSEEK_API_KEY,
    base_url="https://api.deepseek.com/v1"
)
```

**Модели:** `deepseek-chat`, `deepseek-reasoner`.
**Tool calling:** поддерживается.
**Структурированный вывод:** поддерживается частично (`response_format: {"type": "json_object"}` — без schema).

---

## Google Sheets API (через gspread)

**Библиотека:** `gspread` + `google-auth` (service account).

### Настройка service account

1. Google Cloud Console → IAM & Admin → Service Accounts → Create
2. Включить **Google Sheets API** и **Google Drive API**
3. Скачать JSON ключ → сохранить как `/secrets/google-sa.json` (600 права)
4. Открыть целевую таблицу → Share → добавить email из service account (типа `bot@project.iam.gserviceaccount.com`) с правом «Editor»

### Код

```python
import gspread
from google.oauth2.service_account import Credentials

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

def get_sheet():
    creds = Credentials.from_service_account_file(
        env.GOOGLE_SA_KEY_PATH,
        scopes=SCOPES
    )
    client = gspread.authorize(creds)
    return client.open_by_key(env.GOOGLE_SHEET_ID)

def append_appointment(row_data: dict):
    sheet = get_sheet().worksheet("Appointments")
    sheet.append_row([
        row_data["created_at"],
        row_data["user_name"] or "без имени",
        row_data["user_ig_username"],
        row_data["doctor_name"],
        row_data["appointment_date"],
        row_data["appointment_time"],
        row_data["duration_min"],
        row_data["status"]
    ])
```

### Структура листов

**Лист «Appointments»:**
| created_at | client_name | ig_username | doctor | date | time | duration | status |

**Лист «Complaints»:**
| created_at | client_name | summary | resolved |

### Ошибки

| Код | Причина | Действие |
|-----|---------|----------|
| `gspread.exceptions.APIError 429` | quota exceeded | retry countdown 60 с |
| `gspread.exceptions.APIError 403` | нет прав | alert — service account не расшарен |
| `gspread.exceptions.APIError 404` | нет листа | создать лист программно |

### Таймаут
30 сек на запрос (gspread по умолчанию).

### Batch-стратегия

Вместо `append_row` в цикле — `append_rows` за один запрос:
```python
rows = [[...], [...], [...]]
sheet.append_rows(rows, value_input_option="USER_ENTERED")
```

Celery-задача `sync_appointments` раз в 5 минут забирает все `synced_to_sheets=false`, отправляет batch 100 строк за раз, помечает как synced.

### gspread vs aiogoogle vs прямой REST

**Выбор: gspread** (синхронный) в Celery-воркере. Async не нужен — Celery сам изолирует задачи. Прямой REST — слишком много boilerplate.

---

## Redis

**URL:** `redis://localhost:6379/0` (dev) или `redis://redis:6379/0` (Docker)

**Библиотека:** `redis[hiredis]>=5.0` (асинхронный клиент `redis.asyncio`).

**Использования:**

| Операция | Команда | Комментарий |
|----------|---------|-------------|
| Dedup | `SET dedup:msg:{mid} 1 NX EX 600` | NX = только если нет, EX = TTL |
| Debounce buffer | `RPUSH debounce:buf:{id} text` + `EXPIRE` | список |
| Debounce lock | `SET debounce:lock:{id} 1 NX EX 10` | атомарная проверка |
| Embedding cache | `SETEX emb:{sha256} 86400 json` | 24 часа |
| Schedule cache | `SETEX schedule:doctor:{id}:{date} 300 json` | 5 минут |
| Session pause flag | `SETEX session:paused:{id} 3600 1` | быстрая проверка без БД |

**Broker Celery:** `redis://redis:6379/1` (отдельная DB, чтобы не мешать кэшу).

**Обработка недоступности:**
- Dedup → fallback в `processed_webhooks` таблицу
- Debounce → пропускаем (бот отвечает на каждое сообщение) — минорный деградейд
- Cache → miss → идём в БД

---

## PostgreSQL (основная БД + PGVector)

**URL:** `postgresql+asyncpg://user:pass@host:5432/logochat` (asyncpg driver для FastAPI/SQLAlchemy)

**Расширения:** `CREATE EXTENSION vector;` (PGVector)

**Миграции:** Alembic.

**Connection pooling:** SQLAlchemy pool: `pool_size=20, max_overflow=10, pool_pre_ping=True`.

**Обработка недоступности:** БД упала → сервис возвращает 503 на health check, Docker/K8s перезапускает. В Celery-задачах — retry с exp. backoff.

---

## Summary таблица таймаутов / retry

| Сервис | Timeout | Retry | Max retries | Backoff |
|--------|---------|-------|-------------|---------|
| Meta Send API | 15 сек | да, на 429/5xx | 5 | 60, 120, 240, 480, 600 |
| OpenAI | 30 сек | да, на 429/5xx | 3 | 2, 4, 8 |
| Anthropic | 30 сек | да, на 429/5xx | 3 | 2, 4, 8 |
| DeepSeek | 30 сек | да | 3 | 2, 4, 8 |
| Google Sheets | 30 сек | да, на 429 | 3 | 60, 120, 240 |
| OpenAI Embeddings | 15 сек | да | 2 | 2, 4 |

## Тестирование интеграций

**Unit-тесты:** мокаем HTTP-клиенты (`httpx.MockTransport`, `pytest-httpx`).

**Интеграционные:** отдельный test-аккаунт Instagram, тестовая Google Sheet, отдельные API-ключи с лимитами.

**Smoke-тесты в CI:** проверка живости endpoints без реальной отправки (dry-run флаги).
