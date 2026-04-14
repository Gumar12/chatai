# Этап 0.6: Верификация фазы 0

## Цель

Убедиться, что все этапы 0.1-0.5 работают вместе. После этого этапа фаза 0 считается закрытой, и можно переходить к phase-1.

## Smoke-тесты

### 1. Чистый старт с нуля

```bash
# Убеждаемся в чистоте
docker compose down -v
rm -f secrets/google-sa.json  # если тестируем идемпотентность без Google Sheets
```

Затем:
```bash
docker compose --profile dev up -d --build
docker compose ps
```

**Ожидаемо:** через ~30 сек все контейнеры в `healthy`:
- `postgres` — healthy
- `redis` — healthy
- `app` — healthy
- `worker` — Up (Celery не имеет healthcheck по умолчанию)
- `beat` — Up
- `ngrok` — Up

### 2. Миграции

```bash
docker compose exec app alembic current
```

**Ожидаемо:** `0002 (head)` — обе миграции применены.

```bash
docker compose exec app alembic check
```

**Ожидаемо:** «No new upgrade operations detected.» (модели в sync с миграциями)

Посмотреть таблицы:
```bash
docker compose exec postgres psql -U logochat -c "\dt"
```

**Ожидаемо:** 13 таблиц + `alembic_version`.

Проверить PGVector:
```bash
docker compose exec postgres psql -U logochat -c "SELECT extname FROM pg_extension WHERE extname='vector';"
```

**Ожидаемо:** одна строка `vector`.

### 3. Seed

```bash
docker compose exec app python scripts/seed_all.py
```

**Ожидаемо:** все 5 seed-скриптов завершились без ошибок.

Повторный запуск:
```bash
docker compose exec app python scripts/seed_all.py
```

**Ожидаемо:** все скрипты показывают `skip` — идемпотентность работает.

Проверка данных:
```bash
docker compose exec postgres psql -U logochat <<SQL
SELECT 'characters' AS tbl, count(*) FROM characters
UNION ALL SELECT 'doctors', count(*) FROM doctors
UNION ALL SELECT 'clinic_schedule', count(*) FROM clinic_schedule
UNION ALL SELECT 'services', count(*) FROM services
UNION ALL SELECT 'rag_documents', count(*) FROM rag_documents;
SQL
```

**Ожидаемо (минимум):**
- `characters` ≥ 1
- `doctors` ≥ 1
- `clinic_schedule` = 7
- `services` ≥ 3
- `rag_documents` ≥ 3 (если был OPENAI_API_KEY, иначе 0 — допустимо в dev)

### 4. Endpoints FastAPI

```bash
curl -s http://localhost:8000/health | jq .
```

**Ожидаемо:**
```json
{"status": "ok", "version": "0.0.1"}
```

```bash
curl -s http://localhost:8000/readiness | jq .
```

**Ожидаемо:**
```json
{"status": "ready", "checks": {"db": "ok", "redis": "ok"}}
```

### 5. Swagger UI

Открыть `http://localhost:8000/docs` в браузере (или `curl` с `Accept: text/html`).

**Ожидаемо:** Swagger UI показывает два эндпоинта: `GET /health`, `GET /readiness`. Больше эндпоинтов быть не должно в phase-0.

### 6. Лог FastAPI

```bash
docker compose logs app | head -20
```

**Ожидаемо:**
- Строка `app_starting env=dev version=0.0.1`
- Строка `subsystems_ready` (или через structlog как JSON/console)
- Нет ERROR/CRITICAL уровня при старте

### 7. Celery worker + beat

```bash
docker compose logs worker | grep -i "ready\|beat"
docker compose logs beat | grep -i "scheduler\|cleanup"
```

**Ожидаемо:**
- worker: `celery@<id> ready.`
- beat: `Scheduler: Sending due task cleanup_processed_webhooks_daily` (при первом запуске таймер отмеряется, так что в логе может не быть немедленно — это ок; проверь расписание в `beat_schedule`)

Ручной тест таска:
```bash
docker compose exec worker celery -A app.tasks.celery_app call app.tasks.cleanup.cleanup_processed_webhooks
```

**Ожидаемо:** возвращает task_id. Дальше:
```bash
docker compose logs worker --tail 50 | grep -i "cleanup"
```
Должно появиться `cleanup_done deleted=0` (ничего не было для чистки — это нормально).

### 8. Falling Redis → /readiness = 503

```bash
docker compose stop redis
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8000/readiness
```

**Ожидаемо:** `503`.

```bash
curl -s http://localhost:8000/readiness | jq .
```

**Ожидаемо:**
```json
{"status": "not_ready", "checks": {"db": "ok", "redis": "fail: ConnectionError"}}
```

Восстановить:
```bash
docker compose start redis
# подождать ~5 сек
curl -s http://localhost:8000/readiness
```

**Ожидаемо:** снова 200.

### 9. ngrok

```bash
docker compose logs ngrok | grep "Forwarding"
```

**Ожидаемо:** строка с публичным URL (например, `https://xxxxxxxx.ngrok.io -> http://app:8000`).

Проверить снаружи:
```bash
curl -s https://<ngrok-url>/health
```

**Ожидаемо:** тот же ответ, что и локально.

## Проверка документации

- [ ] `CONTEXT.md` секция «Текущий статус» обновлена на «Фаза 0 завершена, phase-1 готов к старту»
- [ ] Если в процессе принимались решения, отличные от документации — создан ADR-009 (или выше) с объяснением
- [ ] `glossary.md` дополнен (если появились новые термины)

## Обновление карты фазы

В `phase-0-foundation/README.md` отметить все этапы:

```markdown
| # | Этап | Статус |
|---|------|--------|
| 0.1 | skeleton | ✅ done |
| 0.2 | database | ✅ done |
| 0.3 | fastapi-skeleton | ✅ done |
| 0.4 | models-clients | ✅ done |
| 0.5 | seed-scripts | ✅ done |
| 0.6 | verification | ✅ done |
```

## Создание phase-1

Если фаза 0 прошла верификацию — можно создавать `phase-1-mvp/` по шаблону из [`_implementation.md`](../../../_implementation.md).

Минимальный набор этапов phase-1 (предварительный — детализируется при создании):
- 1.1 — webhook приёмник + Meta signature middleware
- 1.2 — gate.py (дедуп, is_echo, /bot команды)
- 1.3 — intent.py (classifier + escalate_to_admin)
- 1.4 — debounce + Celery dispatch
- 1.5 — context.py (history + tokens + Author's Note)
- 1.6 — rag.py (PGVector поиск) + embeddings кэш
- 1.7 — llm.py + OpenAIProvider
- 1.8 — tools.py (check_availability, book_appointment, log_complaint, search_knowledge)
- 1.9 — humanizer.py (typing_on + parts)
- 1.10 — instagram.py (Meta Send API обёртка)
- 1.11 — logger.py + scheduler.py (followup)
- 1.12 — интеграция всего в app/tasks/pipeline.py (Celery-таск process_debounced)
- 1.X — верификация phase-1 (e2e: клиент в IG → бот отвечает → запись в БД)

## Критерии приёмки этапа 0.6

- [ ] Все smoke-тесты выше выполнены ✓
- [ ] README.md фазы обновлён (все этапы done)
- [ ] CONTEXT.md обновлён (статус)
- [ ] Коммит-сообщение по формату ниже

## Коммит

```
chore: complete phase 0 verification

All stages 0.1-0.5 passed smoke tests:
- Clean docker compose --profile dev up starts all services healthy in ~30s
- Alembic applies both migrations (pgvector + schema)
- All 13 tables created matching schema.md
- Seed scripts populate characters, doctors, clinic_schedule, services, rag_documents
- /health and /readiness return 200
- Redis fail -> readiness 503, restore -> 200
- Celery worker + beat running

Phase: 0
```
