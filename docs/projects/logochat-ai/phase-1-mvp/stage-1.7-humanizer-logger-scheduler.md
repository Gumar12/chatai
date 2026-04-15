# Этап 1.7: Humanizer + Logger + Scheduler — отправка, логирование, дожим

## Цель

Реализовать три финальных модуля pipeline: humanizer (typing_on + паузы + отправка), logger (funnel_events + update current_stage), scheduler (дожим через Celery). После этого этапа: бот отправляет ответ с человекоподобными паузами, логирует переходы воронки, ставит дожим на 3 часа.

## Зависит от

- Этапы: 1.1 (instagram.py для отправки), 1.5 (llm.py заполняет ctx.llm_response), 1.6 (tools выполнены)
- Документация: [2-red/core-logic.md](../2-red/core-logic.md) (модули humanizer, logger, scheduler), [1-core/state.md](../1-core/state.md) (call chains)

## Контекст (обязательно прочитать)

1. [2-red/core-logic.md](../2-red/core-logic.md) — алгоритмы humanizer.send_response, logger.log_event, scheduler.schedule_followup
2. [1-core/state.md](../1-core/state.md) — финальная часть Celery call chain

## Файлы

### Будут созданы
- `app/pipeline/humanizer.py` — send_response
- `app/pipeline/logger.py` — log_event
- `app/pipeline/scheduler.py` — schedule_followup

### Будут изменены
- Ничего

## Что реализовать

### app/pipeline/humanizer.py

```python
async def send_response(ctx: PipelineContext) -> None
```

Алгоритм из core-logic.md:
1. Для каждого part в `ctx.llm_response.parts`:
   - `instagram.send_sender_action(ig_user_id, "typing_on")`
   - `delay = min(4, max(1, len(part) / 30))` — 1-4 сек пропорционально длине
   - `await asyncio.sleep(delay)`
   - Если последний part И есть quick_replies → `instagram.send_quick_replies(ig_user_id, part, quick_replies)`
   - Иначе → `instagram.send_text(ig_user_id, part)`
   - `db_ops.insert_message(session_id, role='assistant', content=part)`

2. **Также:** сохранить user message в БД (если ещё не сохранено):
   - `db_ops.insert_message(session_id, role='user', content=raw_text, ig_message_id=ig_message_id)`

### app/pipeline/logger.py

```python
async def log_event(ctx: PipelineContext) -> None
```

Алгоритм из core-logic.md:
1. `new_stage = ctx.llm_response.current_stage`
2. Если stage изменился ИЛИ stage в терминальных (success, complaint, dropout):
   - `db_ops.insert_funnel_event(session_id, stage=new_stage, metadata={"prev_stage": old_stage, "message_count": ...})`
3. `db_ops.update_session(session_id, current_stage=new_stage, updated_at=now())`
4. Structlog: `log.info("stage_transition", session_id=..., from=old_stage, to=new_stage)`

### app/pipeline/scheduler.py

```python
async def schedule_followup(ctx: PipelineContext) -> None
```

Алгоритм из core-logic.md:
1. Если `ctx.llm_response.current_stage` в `('intent_identified', 'time_negotiation', 'confirmation')`:
   - Отменить предыдущий дожим: `old_task_id = ctx.session.metadata.get("followup_task_id")` → `celery.control.revoke(old_task_id)`
   - Поставить новый: `task = tasks.followup.apply_async(args=[session_id], countdown=10800)` (3 часа)
   - Обновить metadata сессии: `{"followup_task_id": task.id}`
2. Если stage в терминальных (success, complaint, dropout) — дожим не ставить, отменить существующий

## Критерии приёмки

- [ ] `send_response(ctx)` с parts=["Привет!", "Как дела?"] → 2 сообщения отправлены с паузой между ними
- [ ] Перед каждым сообщением → typing_on отправлен
- [ ] Пауза пропорциональна длине: короткий "Да" ≈ 1 сек, длинный текст ≈ 4 сек
- [ ] Последнее сообщение с quick_replies → send_quick_replies, остальные → send_text
- [ ] User message и assistant messages сохранены в БД (messages таблица)
- [ ] `log_event(ctx)` при изменении stage → запись в funnel_events, session.current_stage обновлён
- [ ] `log_event(ctx)` при том же stage → funnel_event НЕ создаётся (кроме терминальных)
- [ ] `schedule_followup(ctx)` при stage='time_negotiation' → Celery-задача поставлена на 3ч
- [ ] `schedule_followup(ctx)` при stage='success' → предыдущий дожим отменён, новый НЕ поставлен
- [ ] Предыдущий followup revoke вызван перед постановкой нового
- [ ] Все три модуля корректно работают с async (await где нужно)

## Заметки для реализации

- InstagramAPI доступен через `ctx.instagram` или через app.state — определить в PipelineContext
- `asyncio.sleep()` — реальная пауза в Celery worker (worker работает в asyncio event loop через `asyncio.run()`)
- Celery `control.revoke()` — soft revoke, задача может уже выполняться. Это ОК — followup сам проверяет stage
- Для metadata сессии: `db_ops.update_session(session_id, metadata=session.metadata | {"followup_task_id": task.id})`
