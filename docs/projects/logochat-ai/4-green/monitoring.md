# Мониторинг и наблюдаемость

## Логирование

**Библиотека:** `structlog` — структурированные логи в JSON. Легко парсить в Loki/ELK.

**Формат строки:**
```json
{"timestamp": "2026-04-14T15:20:30Z", "level": "INFO", "logger": "app.pipeline.gate", "event": "message_received", "session_id": 42, "ig_user_id": "123", "mid": "abc", "duration_ms": 12}
```

**Конфигурация:** `app/logging.py` настраивает `structlog` + пишет в stdout (Docker соберёт, logrotate отдельно на prod).

### Именованные логгеры

| Логгер | Что логирует |
|--------|-------------|
| `app.webhook` | Получение webhook, верификация подписи |
| `app.pipeline.gate` | Дедуп, is_echo, /bot команды |
| `app.pipeline.debounce` | Буферизация, Celery dispatch |
| `app.pipeline.context` | Сборка контекста, token budgeting, RAG поиск |
| `app.pipeline.llm` | LLM вызов: модель, токены, latency |
| `app.pipeline.tools` | Вызовы tools, результаты, ошибки |
| `app.pipeline.humanizer` | Отправка в Meta: текст, quick_replies, задержки |
| `app.pipeline.shadow` | Shadow fork, сравнения |
| `app.pipeline.scheduler` | Дожим: schedule, revoke, выполнение |
| `app.instagram` | HTTP-вызовы Meta API: endpoint, status, latency |
| `app.db` | SQL-запросы (только slow > 100 мс) |
| `app.tasks` | Celery задачи: старт, успех, retry, error |
| `app.audit` | Отдельный канал для audit-событий (см. [rbac.md](../2-red/rbac.md)) |

### Уровни логирования

| Уровень | Когда | Примеры |
|---------|-------|---------|
| DEBUG | Детали разработки | SQL-запросы, полный payload webhook'а |
| INFO | Обычный поток | message_received, llm_called, message_sent, task_completed |
| WARNING | Подозрительное, но не фатальное | signature_missing (в dev), rag_empty, tool_loop_limit, rate_limit_retry |
| ERROR | Сбой операции, продолжаем работать | llm_api_error, meta_send_failed (после всех retries), db_query_failed |
| CRITICAL | Нужно немедленное вмешательство | token_expired (Meta/OpenAI), db_unavailable, audit_log_failed |

### Что НЕ логируем
- **Содержимое сообщений клиентов** (PII) — только `session_id` + `length` + `stage`
- **API ключи** в любых формах — даже в DEBUG
- **Полные ответы LLM** на INFO уровне — только `tokens_used`, `stage`, `tool_calls_count`. Полный JSON — только DEBUG (и не в prod)
- **HMAC-подписи** и `raw_body` webhook'ов

### Контекстные поля (через structlog context)

Добавляются автоматически ко всем логам в рамках обработки одного сообщения:
```python
with log.bind(session_id=ctx.session_id, ig_user_id=ctx.ig_user_id, mid=ctx.ig_message_id):
    log.info("pipeline_started")
    # ... вся обработка
    log.info("pipeline_completed", duration_ms=...)
```

### Audit-лог (отдельный канал)

Пишется в файл `/var/log/logochat/audit.log` (или отдельный Loki label), хранится дольше обычных логов:

| Событие | Поля |
|---------|------|
| `webhook_received` | mid, ig_user_id, event_type |
| `signature_failed` | headers_snapshot, body_len, remote_ip |
| `bot_status_changed` | session_id, old, new, reason |
| `appointment_booked` | id, user_id, doctor_id, datetime |
| `appointment_failed` | reason, user_id, slot |
| `complaint_logged` | id, session_id |
| `token_rotated` | service (meta/openai/...) |
| `admin_action` | action, admin_ig_id, target |

**Retention:** audit — 1 год, обычные логи — 30 дней.

## Health / Readiness

### Endpoint: GET /health

Liveness — сервис жив?

```python
@app.get("/health")
async def health():
    return {"status": "ok", "version": __version__}
```

Возвращает 200 всегда, если процесс отвечает. Для Docker/K8s healthcheck.

### Endpoint: GET /readiness

Готовность обслуживать запросы (все зависимости доступны).

```python
@app.get("/readiness")
async def readiness():
    checks = {}
    # DB
    try:
        await db.execute("SELECT 1")
        checks["db"] = "ok"
    except Exception as e:
        checks["db"] = f"fail: {e}"
    # Redis
    try:
        await redis.ping()
        checks["redis"] = "ok"
    except Exception as e:
        checks["redis"] = f"fail: {e}"
    # Meta token (кэшируем результат 5 мин)
    checks["meta_token"] = await check_meta_token_cached()

    all_ok = all(v == "ok" for v in checks.values())
    return JSONResponse(
        content={"status": "ready" if all_ok else "not_ready", "checks": checks},
        status_code=200 if all_ok else 503
    )
```

**Для балансировщика/K8s:** liveness использует `/health`, readiness — `/readiness`.

## Метрики (future: Prometheus)

Пока не реализуем — старт без метрик допустим. Когда будем добавлять:

| Метрика | Тип | Labels |
|---------|-----|--------|
| `http_requests_total` | Counter | path, status |
| `http_request_duration_seconds` | Histogram | path |
| `pipeline_duration_seconds` | Histogram | stage |
| `llm_requests_total` | Counter | provider, model, status |
| `llm_tokens_used_total` | Counter | provider, model, type (prompt/completion) |
| `llm_request_duration_seconds` | Histogram | provider, model |
| `celery_task_duration_seconds` | Histogram | task_name, status |
| `celery_queue_length` | Gauge | queue |
| `active_sessions` | Gauge | — |
| `appointments_total` | Counter | status (booked/cancelled) |
| `funnel_stage_events_total` | Counter | stage |

Экспортируются через `prometheus_client` на `/metrics`.

## Таймауты и cleanup-интервалы

| Параметр | Значение | Где |
|----------|----------|-----|
| Webhook HTTP timeout (Meta expects response) | <20 сек (Meta требование) | Сами укладываемся в <1 сек |
| Debounce Celery countdown | 5 сек | `debounce.py` |
| Dedup TTL (Redis) | 600 сек | `dedup:msg:{mid}` |
| Debounce buffer TTL | 10 сек | `debounce:buf:{id}` |
| Schedule cache TTL | 300 сек | `schedule:doctor:*` |
| Embedding cache TTL | 86400 сек (24 ч) | `emb:{hash}` |
| Session paused flag TTL | 3600 сек (1 ч) | `session:paused:{id}` |
| LLM call timeout | 30 сек | HTTP client |
| Meta Send API timeout | 15 сек | HTTP client |
| Google Sheets timeout | 30 сек | gspread |
| Celery task soft limit | 60 сек | на задачу |
| Celery task hard limit | 120 сек | kill task |
| Followup countdown | 3 часа | `scheduler.py` |
| Sync to Sheets (beat) | 5 мин | `celery beat` |
| Cleanup processed_webhooks | раз в сутки | `celery beat` |
| `processed_webhooks` retention | 7 дней | cleanup-таск |
| DB connection pool | 20 (+ 10 overflow) | SQLAlchemy |
| Tool iteration loop | max 3 | защита от бесконечного цикла |

## Алерты (future)

Когда подключим мониторинг (Grafana + Alertmanager):

| Алерт | Условие | Severity |
|-------|---------|----------|
| LLM API down | `llm_requests_total{status="error"}` > 5/min | WARNING |
| Meta token expired | logrgrep `token_expired` | CRITICAL |
| DB unavailable | readiness check fails 3 times | CRITICAL |
| Redis unavailable | readiness check fails 3 times | WARNING (есть fallback) |
| Funnel drop surge | `funnel_stage_events_total{stage="dropout"}` > threshold | WARNING |
| Complaints surge | `complaints` > 10/day | WARNING |
| Celery queue backup | queue length > 100 for 5 min | WARNING |
| Signature validation fails | >10/hour | WARNING (возможна атака) |

## Observability в dev

В dev используем:
- **Docker logs** — `docker compose logs -f app worker beat`
- **Structlog** → красивый вывод в консоль (ConsoleRenderer вместо JSON)
- **Swagger UI** для ручных запросов: `http://localhost:8000/docs`
- **ngrok web UI** для просмотра webhook'ов в реальном времени: `http://localhost:4040`

## Полезные запросы для дебага

### Текущие сессии по статусу
```sql
SELECT bot_status, current_stage, COUNT(*)
FROM chat_sessions
WHERE updated_at > NOW() - INTERVAL '24 hours'
GROUP BY bot_status, current_stage
ORDER BY bot_status, current_stage;
```

### Воронка за последние 7 дней
```sql
SELECT stage, COUNT(DISTINCT session_id) as sessions
FROM funnel_events
WHERE created_at > NOW() - INTERVAL '7 days'
GROUP BY stage
ORDER BY sessions DESC;
```

### Конверсия по персонажам
```sql
SELECT
    c.slug,
    COUNT(DISTINCT s.id) as sessions,
    COUNT(DISTINCT CASE WHEN fe.stage='success' THEN s.id END) as successes,
    ROUND(100.0 * COUNT(DISTINCT CASE WHEN fe.stage='success' THEN s.id END) / NULLIF(COUNT(DISTINCT s.id), 0), 2) as conversion_pct
FROM chat_sessions s
JOIN characters c ON s.character_id = c.id
LEFT JOIN funnel_events fe ON fe.session_id = s.id
WHERE s.created_at > NOW() - INTERVAL '30 days'
GROUP BY c.slug;
```

### Топ точек отвала
```sql
SELECT metadata->>'prev_stage' as drop_from_stage, COUNT(*)
FROM funnel_events
WHERE stage = 'dropout'
  AND created_at > NOW() - INTERVAL '7 days'
GROUP BY drop_from_stage
ORDER BY COUNT(*) DESC;
```
