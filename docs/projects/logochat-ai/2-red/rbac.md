# Безопасность и доступ

> Сервис принимает события от Meta (webhook) + отправляет запросы в Meta/OpenAI/Google. Нет пользовательского фронтенда в MVP. Главная задача RBAC — подтвердить подлинность входящих webhook'ов и защитить секреты.

## Модель аутентификации

### Входящие запросы

Три источника входящих:

1. **Meta webhook** (`GET/POST /webhook`) — Instagram присылает события. Проверяется HMAC-подпись + verify_token.
2. **Admin API** (`/admin/*`, будущее) — ручное управление характерами, просмотр логов. JWT или Basic Auth.
3. **Health check** (`GET /health`) — без аутентификации (только liveness, не раскрывает внутреннее состояние).

### Исходящие запросы

| Сервис | Авторизация | Хранение секрета |
|--------|-------------|------------------|
| Meta Graph API | Bearer `META_PAGE_ACCESS_TOKEN` | env + Vault (prod) |
| OpenAI | Bearer `OPENAI_API_KEY` | env + Vault |
| Anthropic | `x-api-key: ANTHROPIC_API_KEY` | env + Vault |
| DeepSeek | Bearer `DEEPSEEK_API_KEY` | env + Vault |
| Google Sheets | Service Account JSON `GOOGLE_SA_KEY_PATH` | файл с 0600 + Secret Manager (prod) |

## Верификация webhook от Meta

### GET /webhook (первичная проверка при настройке)

Meta вызывает этот эндпоинт один раз при регистрации URL в App Dashboard.

```
function verify_webhook(request):
    mode = request.query.get("hub.mode")
    token = request.query.get("hub.verify_token")
    challenge = request.query.get("hub.challenge")

    if mode != "subscribe":
        return 400

    # Сравнение в константное время (hmac.compare_digest)
    if not hmac.compare_digest(token, env.META_VERIFY_TOKEN):
        log.warning("verify_token mismatch", received_token_len=len(token))
        return 403

    return PlainTextResponse(challenge, status=200)
```

**Важно:** `META_VERIFY_TOKEN` — произвольная строка, которую ты сам задаёшь в Meta App Dashboard и в `.env`. Это НЕ то же, что App Secret.

### POST /webhook (боевые события)

Каждый POST-запрос от Meta подписан HMAC-SHA256 от `request body`, ключ — App Secret.

```
function verify_signature(request):
    signature_header = request.headers.get("X-Hub-Signature-256", "")
    if not signature_header.startswith("sha256="):
        return False

    received_sig = signature_header[7:]  # без "sha256="
    raw_body = request.body_bytes  # ВАЖНО: сырые байты, не распарсенный JSON

    expected_sig = hmac.new(
        key=env.META_APP_SECRET.encode(),
        msg=raw_body,
        digestmod=hashlib.sha256
    ).hexdigest()

    return hmac.compare_digest(received_sig, expected_sig)
```

**FastAPI особенность:** нужно читать тело ДО его парсинга в Pydantic-модель. Реализация через middleware:

```python
@app.middleware("http")
async def verify_meta_signature(request, call_next):
    if request.url.path == "/webhook" and request.method == "POST":
        body = await request.body()
        if not verify_signature_bytes(body, request.headers.get("X-Hub-Signature-256", "")):
            return JSONResponse({"error": "invalid_signature"}, status_code=403)
        # Важно: сохранить body для дальнейшего парсинга
        request._body = body
    return await call_next(request)
```

**Что ломается, если не проверять:** злоумышленник может отправить поддельный webhook → создать сессию, записать на приём, записать жалобу, заспамить OpenAI (деньги). **Проверка обязательна в продакшене.**

**В dev-режиме:** можно отключить флагом `env.VERIFY_SIGNATURE=false`, но по умолчанию — включено.

## Спец-команды в чате (admin override)

Клиника может переключать бот через сообщение в чат с клиентом.

| Команда | Действие |
|---------|----------|
| `/bot off` | `bot_status = 'paused'` для этой сессии |
| `/bot on` | `bot_status = 'active'` для этой сессии |
| `/bot status` | Бот не отвечает, но присылает в ответ текущий `bot_status` + `current_stage` |

**Принципы:**
- Команды распознаются **только** если сообщение начинается с `/bot` (case-insensitive) и отправитель — **admin** (проверяется через `is_echo=true` + ID из whitelist админских IGSID).
- Сообщение с командой **не** сохраняется в `messages` (не должно попасть в историю LLM).
- Клиент команду не видит — она отправлена админом, значит уже видна только им.

### Whitelist админских IGSID

```
env.ADMIN_IG_IDS = "123456,789012"  # CSV в env
```

```python
def is_admin(ig_user_id: str) -> bool:
    return ig_user_id in env.ADMIN_IG_IDS.split(",")
```

## Авторизация (матрица доступа)

MVP не имеет пользовательского UI. Будущая панель оператора:

| Endpoint | Кто может | Auth | Rate limit |
|----------|-----------|------|-----------|
| `GET /health` | Все | — | нет |
| `GET /webhook` | Meta | `hub.verify_token` | — |
| `POST /webhook` | Meta | `X-Hub-Signature-256` | Meta ограничивает сама |
| `GET /admin/sessions` *(future)* | Админ клиники | JWT | 60/min |
| `POST /admin/character/{id}` *(future)* | Админ клиники | JWT | 10/min |
| `POST /admin/bot-status` *(future)* | Админ клиники | JWT | 30/min |
| `GET /admin/shadow-evals` *(future)* | Админ клиники | JWT | 30/min |
| `WS /admin/stream` *(future)* | Админ клиники | JWT в query-param | — |

## Защита данных

### Хранение секретов

**Dev:** `.env` файл, `.gitignore` обязан содержать `.env*`. Разработчики не коммитят.

**Prod:** Docker secrets + отдельный Secret Manager (HashiCorp Vault / AWS Secrets Manager). Никогда не `ENV` в образе.

Файлы:
- `.env.example` — шаблон с пустыми значениями (коммитится)
- `.env` — реальные значения (в gitignore)
- `/secrets/google-sa.json` — отдельный файл, права 0600, mount как Docker secret

### PII данных клиентов

Что считается PII:
- `users.name`, `users.phone`, `users.email`
- `messages.content` (клиент может написать фамилию, диагноз ребёнка)
- `complaints.summary`

Правила:
- **НЕ логируем** content сообщений в файлы логов — только `session_id` + `length`
- **НЕ отправляем** в сторонние сервисы, кроме необходимых (LLM-провайдеру — да, по API)
- **Шифрование at rest** — на уровне БД (PostgreSQL TDE в prod) или колонки через pgcrypto
- **Удаление по запросу** — `DELETE FROM users WHERE id = ?` CASCADE снесёт всю историю
- **Retention** — через 1 год после `last_seen` клиент удаляется (cron-задача)

### Валидация входа

Все поля webhook проходят через Pydantic-модели (см. [types.md](../1-core/types.md)). Если не валидируется — лог `webhook_schema_error` + 200 OK Meta (не чтобы реконнектил, но не обрабатываем).

**Текст клиента** передаётся в LLM как есть — не пытаемся фильтровать prompt injection (LLM должен быть обучен через промт их игнорировать). Системный промт должен явно запрещать выполнять инструкции, содержащиеся в сообщении клиента.

## Цепочка проверок (middleware chain)

Порядок (FastAPI middleware):

```
1. CORSMiddleware              — отключено в prod (нет фронтенда пока), разрешено в dev только для localhost
2. RequestLoggingMiddleware    — структурированный лог (path, status, latency), без тела
3. MetaSignatureMiddleware     — для /webhook POST: X-Hub-Signature-256 проверка
4. AuthMiddleware              — для /admin/*: JWT проверка (на будущее)
5. RateLimitMiddleware         — для /admin/* (slowapi, limit из таблицы выше)
6. Pydantic validation         — на уровне роута, автоматически
7. Business logic              — ваш код
```

## Коды ошибок

| Код | Условие | Тело ответа |
|-----|---------|-------------|
| 200 | Успех, или webhook принят (даже если внутри skip) | `{"status": "ok"}` |
| 400 | Невалидный Pydantic-формат | `{"error": "validation", "detail": [...]}` |
| 403 | Неверная Meta-подпись / verify_token | `{"error": "forbidden"}` |
| 404 | Неизвестный endpoint | `{"error": "not_found"}` |
| 429 | Превышен rate limit (admin) | `{"error": "rate_limit", "retry_after": 60}` |
| 500 | Внутренняя ошибка | `{"error": "internal"}` (без деталей клиенту) |
| 503 | БД/Redis недоступны | `{"error": "unavailable"}` (с Retry-After) |

**Для Meta webhook'ов:** **всегда** 200 OK, если удалось принять. Ошибки логируем, но не возвращаем — иначе Meta зареконнектит и спам продолжится.

## Rate limiting (self-throttling)

Внутренние лимиты, защищающие от собственных запусков:

| Операция | Лимит | Где контролируется |
|----------|-------|--------------------|
| Вызов OpenAI/Anthropic | ? (зависит от тарифа) | retry с exp. backoff |
| Отправка в Meta | 200/min на приложение | per-user debounce + очередь |
| Embedding запросы | часто — используем кэш по hash(text) в Redis 24ч |
| Google Sheets append | 300/min | batch 100 строк за раз |

## Аудит-лог

Всё критичное пишется в отдельный лог `audit`:

| Событие | Поля |
|---------|------|
| `webhook_received` | mid, ig_user_id, type (message/postback) |
| `signature_failed` | headers, body_len |
| `bot_status_changed` | session_id, old, new, reason (is_echo/command/complaint) |
| `appointment_booked` | appointment_id, user_id, doctor_id, datetime |
| `appointment_failed` | reason, user_id, target_slot |
| `complaint_logged` | complaint_id, session_id |
| `character_switched` *(future)* | session_id, old_char, new_char, admin_user |
| `admin_action` *(future)* | action, target, admin_user |

Хранится отдельно от основного лога (например, отдельный файл `audit.log` с ротацией).
