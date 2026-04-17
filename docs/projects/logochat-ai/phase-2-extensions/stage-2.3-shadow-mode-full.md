# Этап 2.3: Shadow Mode — полная реализация

## Цель

Переписать `app/tasks/shadow.py` из заглушки phase-1 в рабочую реализацию: после основного ответа LLM параллельно генерируется ответ от shadow-character (`characters.shadow_of = main_id`), оба ответа записываются в таблицу `shadow_evaluations`. Клиенту уходит только основной ответ. После этапа: можно безопасно тестировать новые характеры на живом трафике.

## Зависит от

- Этапы: 2.2 (DeepSeek работает), phase-1 (pipeline, characters, `shadow_evaluations` таблица из миграции, `characters.shadow_of`)
- Документация: [ADR-007](../5-decisions/ADR-007-shadow-mode.md), [2-red/core-logic.md](../2-red/core-logic.md) (модуль shadow), [1-core/schema.md](../1-core/schema.md) (shadow_evaluations), [1-core/types.md](../1-core/types.md) (PipelineContext)

## Контекст (обязательно прочитать)

1. [5-decisions/ADR-007-shadow-mode.md](../5-decisions/ADR-007-shadow-mode.md) — зачем shadow, инварианты безопасности
2. [2-red/core-logic.md](../2-red/core-logic.md) — `run_shadow(session_id, original_context, original_response)` алгоритм
3. [1-core/schema.md](../1-core/schema.md) — `shadow_evaluations` поля, индексы
4. Существующий `app/tasks/shadow.py` — stub из phase-1 (удалить/переписать)

## Файлы

### Будут изменены / созданы
- `app/tasks/shadow.py` — полная реализация `run_shadow` Celery-таски
- `app/pipeline/shadow.py` — helper `enqueue_shadow(ctx, original_response)` (вызывается из pipeline после основного llm, перед humanizer)
- `app/pipeline/llm.py` — после успешного `call_llm` вызвать `enqueue_shadow(ctx, ctx.llm_response)` если у character есть shadow-версия
- `app/db/operations.py` — `insert_shadow_evaluation(...)`, `get_shadow_character(main_character_id)`

### НЕ трогаем
- `humanizer.py` — клиенту уходит только основной ответ, humanizer не знает о shadow
- `openai.py`, `deepseek.py` — provider-уровень не меняется

## Что реализовать

### Инварианты (из ADR-007)

1. **Shadow никогда не отвечает клиенту.** Единственный side-effect — запись в БД.
2. **Shadow не блокирует основной поток.** Асинхронная Celery-таска (`.delay()`), основной pipeline не ждёт.
3. **Shadow не вызывает реальные tools** (`book_appointment` не должен создавать запись). Передавать флаг `dry_run=True` в tool executor; tools возвращают мок-результат, не пишут в БД.
4. **Если shadow падает — это не влияет на клиента.** Все исключения в `run_shadow` ловим и логируем WARNING.

### run_shadow Celery task

```python
@celery_app.task(bind=True, max_retries=1)
def run_shadow(self, session_id: int, original_context_serialized: dict, original_response_serialized: dict):
    try:
        shadow_char = get_shadow_character(main_character_id=...)
        if not shadow_char:
            return  # нет shadow — ничего не делаем
        
        # Пересобираем ctx с shadow-character
        shadow_ctx = rebuild_context(original_context_serialized, character=shadow_char)
        
        # Вызов LLM (с dry_run tools)
        shadow_response = await call_llm(shadow_ctx, dry_run_tools=True)
        
        # Запись
        insert_shadow_evaluation(
            session_id=session_id,
            main_character_id=original_ctx.character.id,
            shadow_character_id=shadow_char.id,
            main_response=original_response_serialized,
            shadow_response=shadow_response.model_dump(),
            input_messages=original_ctx.messages_snapshot,
            created_at=now()
        )
    except Exception as e:
        logger.warning("shadow_failed", session_id=session_id, error=str(e))
```

### enqueue_shadow helper

```python
def enqueue_shadow(ctx: PipelineContext, response: LLMResponse) -> None:
    shadow_char = get_shadow_character(ctx.character.id)
    if not shadow_char:
        return
    run_shadow.delay(
        session_id=ctx.session.id,
        original_context_serialized=ctx.serialize_for_shadow(),
        original_response_serialized=response.model_dump()
    )
```

`ctx.serialize_for_shadow()` — сериализует только нужное (messages, user metadata, system_prompt_input), без кэшей и транзакционных объектов.

### Dry-run tools

В `app/pipeline/tools.py`:
- `execute(tool_call, ctx, dry_run=False)` — добавить параметр.
- `book_appointment(dry_run=True)` → возвращает `{"status": "ok", "appointment_id": "dry-run-mock", "dry_run": True}` без записи в БД.
- `check_availability` — безопасен, работает одинаково.
- `log_complaint(dry_run=True)` → не меняет `bot_status`, не пишет в complaints.
- `search_knowledge` — безопасен.

### insert_shadow_evaluation

Запись содержит (из schema.md): `session_id`, `main_character_id`, `shadow_character_id`, JSON-поля `main_response`, `shadow_response`, `input_messages`, timestamps.

## Критерии приёмки

- [ ] Character без shadow (shadow_of IS NULL) → `enqueue_shadow` → return без очереди (нет задачи в Celery)
- [ ] Character с shadow → после `call_llm` → Celery task зашедулен
- [ ] Task выполнена → запись в `shadow_evaluations` с обоими response’ами
- [ ] Shadow `book_appointment` → dry_run, запись в `appointments` НЕ создана
- [ ] Shadow `log_complaint` → `bot_status` НЕ переведён в complaint, запись в `complaints` НЕ создана
- [ ] Shadow task падает (симулируй исключение) → WARNING лог, основной response клиенту уже ушёл (проверяется через интеграционный тест: `instagram.send_text` вызван, т.к. humanizer не ждёт shadow)
- [ ] Время запроса пользователя НЕ увеличилось от shadow (метрика `request_duration_ms` сравнивается с/без shadow)
- [ ] SQL: `SELECT COUNT(*) FROM shadow_evaluations WHERE created_at > NOW() - INTERVAL '1 hour'` растёт при работе

## Потенциальные ловушки

- **Shadow ctx случайно пишет в БД через tools** — обязательно `dry_run=True` для всех write-tools. Тест с ассертом «shadow не увеличил count(appointments)».
- **Двойной биллинг токенов** — каждый клиентский запрос стоит 2x LLM-вызова. Добавь env-флаг `SHADOW_ENABLED` (default true), чтобы быстро отключить.
- **Shadow серилизация ctx** — не тащи SQLAlchemy-объекты в Celery, только примитивы (dict/list/str/int). Иначе pickle взорвётся.
- **Гонка: основной ctx уже закоммичен, shadow только стартует** — shadow работает со snapshot’ом, не с live-объектом. Используй `serialize_for_shadow()`.

## Что не делать в этом этапе

- **Не делай сравнительные метрики** (какой character лучше) — это 2.4.
- **Не делай UI для просмотра** shadow_evaluations — это phase-3.
- **Не меняй main response** на основе shadow — это нарушение ADR-007.
- **Не добавляй retry на shadow-задаче** больше `max_retries=1` — если не работает, пропусти, не задерживай очередь.

## Коммит

```
feat: shadow mode — параллельное исполнение shadow-character

run_shadow Celery task пишет в shadow_evaluations.
Tools поддерживают dry_run для безопасного прогона.
Основной поток не ждёт shadow; при падении — WARNING.

Stage: 2.3
```
