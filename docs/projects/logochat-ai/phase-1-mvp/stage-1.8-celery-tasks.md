# Этап 1.8: Celery Tasks — process_debounced, followup, stubs

## Цель

Реализовать Celery-задачи, которые связывают pipeline в единый поток: process_debounced (главный worker), followup (дожим), run_shadow (stub), sync_sheets (stub). После этого этапа: полный цикл работает end-to-end через Celery.

## Зависит от

- Этапы: 1.3 (debounce ставит задачу process_debounced), 1.7 (humanizer/logger/scheduler вызываются из process_debounced)
- Документация: [1-core/state.md](../1-core/state.md) (Celery call chains), [2-red/core-logic.md](../2-red/core-logic.md)

## Контекст (обязательно прочитать)

1. [1-core/state.md](../1-core/state.md) — асинхронная часть call chain: process_debounced → context → llm → tools → shadow → humanizer → logger → scheduler
2. [1-core/state.md](../1-core/state.md) — call chain followup
3. Существующий `app/tasks/celery_app.py` — Celery config, beat schedule

## Файлы

### Будут созданы
- `app/tasks/pipeline.py` — process_debounced, process_hot_lead
- `app/tasks/followup.py` — followup (дожим через 3ч)
- `app/tasks/shadow.py` — run_shadow (stub, логирует "shadow not implemented")
- `app/tasks/sync_sheets.py` — sync_appointments, sync_complaints (stubs)

### Будут изменены
- `app/tasks/celery_app.py` — добавить include новых модулей, beat schedule для sync_sheets (stub)

## Что реализовать

### app/tasks/pipeline.py

```python
@celery_app.task(bind=True, max_retries=3, soft_time_limit=30, time_limit=60)
def process_debounced(self, ig_user_id: str, session_id: int) -> None
```

Алгоритм из state.md:
1. `raw_text = debounce.flush(ig_user_id)` — забрать буфер из Redis
2. Если raw_text пустой → return (все сообщения уже обработаны)
3. Перезагрузить сессию: `session = db_ops.get_session(session_id)`
4. Проверить bot_status — если не 'active' → return
5. Построить PipelineContext с raw_text
6. `context.build_context(ctx)` — собрать контекст для LLM
7. `llm.call_llm(ctx)` — вызвать LLM (с tool loop)
8. `shadow.fork_shadow(ctx)` — запустить shadow в фоне (stub в phase-1)
9. `humanizer.send_response(ctx)` — отправить ответ с паузами
10. `logger.log_event(ctx)` — залогировать переход воронки
11. `scheduler.schedule_followup(ctx)` — поставить дожим

**Retry:** при RetryableError → `self.retry(countdown=2**self.request.retries, exc=exc)`

```python
@celery_app.task(bind=True, max_retries=2, soft_time_limit=30, time_limit=60)
def process_hot_lead(self, session_id: int, raw_text: str) -> None
```
То же, но без debounce flush — работает с raw_text напрямую, high priority queue.

### app/tasks/followup.py

```python
@celery_app.task(bind=True, max_retries=2, soft_time_limit=30, time_limit=60)
def followup(self, session_id: int) -> None
```

Алгоритм из state.md:
1. `session = db_ops.get_session(session_id)`
2. Если `session.current_stage` в ('success', 'complaint', 'dropout') → return (поздно)
3. Если `session.bot_status != 'active'` → return
4. Построить PipelineContext с системным сообщением: "клиент не отвечает 3 часа на стадии {stage}. Напиши мягкое напоминание без давления"
5. `context.build_context(ctx)` → `llm.call_llm(ctx)` → `humanizer.send_response(ctx)`
6. `db_ops.update_session_metadata(session_id, {"followup_sent_at": now()})`

### app/tasks/shadow.py

```python
@celery_app.task
def run_shadow(session_id: int, raw_text: str, primary_response: dict, shadow_character_id: int) -> None:
    log.info("shadow_evaluation_skipped", reason="not_implemented_phase1", session_id=session_id)
```

Stub — полная реализация в phase-2.

### app/tasks/sync_sheets.py

```python
@celery_app.task
def sync_appointments() -> None:
    log.info("sync_sheets_skipped", reason="not_implemented_phase1")

@celery_app.task
def sync_complaints() -> None:
    log.info("sync_sheets_skipped", reason="not_implemented_phase1")
```

Stubs — полная реализация в phase-2.

### app/tasks/celery_app.py — изменения

```python
include=[
    "app.tasks.cleanup",
    "app.tasks.pipeline",     # НОВОЕ
    "app.tasks.followup",     # НОВОЕ
    "app.tasks.shadow",       # НОВОЕ
    "app.tasks.sync_sheets",  # НОВОЕ
]
```

## Критерии приёмки

- [ ] `process_debounced("ig123", 1)` → полный цикл: flush → context → llm → humanizer → logger → scheduler
- [ ] При пустом буфере Redis → task завершается без ошибок
- [ ] При bot_status='paused' → task завершается без вызова LLM
- [ ] При RetryableError от LLM → task ретраится с exponential backoff
- [ ] `followup(session_id)` → бот отправляет мягкое напоминание
- [ ] `followup(session_id)` при stage='success' → ничего не делает
- [ ] `run_shadow(...)` → log "not_implemented", без ошибок
- [ ] `sync_appointments()` → log "not_implemented", без ошибок
- [ ] `docker compose ps` → worker и beat running, все задачи зарегистрированы
- [ ] `celery -A app.tasks.celery_app inspect registered` → показывает все 6 задач (cleanup + 5 новых)

## Заметки для реализации

- process_debounced работает в sync Celery worker, но вызывает async код — обернуть в `asyncio.run(async_main(...))`
- Для high_priority queue в process_hot_lead: добавить `CELERY_TASK_ROUTES` в celery_app.py
- soft_time_limit=30 означает: через 30 сек Celery пошлёт SoftTimeLimitExceeded, через 60 сек — убьёт
- При ошибке Instagram API в humanizer → залогировать, НЕ ретраить весь pipeline (сообщение уже частично отправлено)
