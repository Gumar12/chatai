# Этап 1.4: Context + RAG — сборка контекста для LLM

## Цель

Реализовать `app/pipeline/context.py` — модуль, который собирает полный контекст для вызова LLM: персонаж + обрезанная история + RAG-документы + Author's Note + системный промт. После этого этапа: `build_context(ctx)` возвращает PipelineContext с заполненными полями system_prompt, history, authors_note.

## Зависит от

- Этапы: 1.2 (db_ops: load_character, get_messages; rag: embed_text, rag_search)
- Документация: [2-red/core-logic.md](../2-red/core-logic.md) (модуль context.py), [1-core/state.md](../1-core/state.md) (call chain Celery-часть)

## Контекст (обязательно прочитать)

1. [2-red/core-logic.md](../2-red/core-logic.md) — алгоритмы build_context, trim_by_tokens, assemble_system_prompt, build_authors_note
2. [5-decisions/ADR-003-characters-not-prompts.md](../5-decisions/ADR-003-characters-not-prompts.md) — структура Character Card
3. [5-decisions/ADR-006-sillytavern-character-pattern.md](../5-decisions/ADR-006-sillytavern-character-pattern.md) — Author's Note
4. [5-decisions/ADR-004-pgvector-rag.md](../5-decisions/ADR-004-pgvector-rag.md) — RAG-стратегия

## Файлы

### Будут созданы
- `app/pipeline/context.py` — build_context, trim_by_tokens, assemble_system_prompt, build_authors_note

### Будут изменены
- Ничего

## Что реализовать

### app/pipeline/context.py

```python
async def build_context(ctx: PipelineContext) -> PipelineContext
async def trim_by_tokens(history: list[Message], budget: int, model: str) -> list[dict]
def assemble_system_prompt(character: Character, rag_context: str) -> str
async def build_authors_note(session: ChatSession) -> str
```

**Алгоритм build_context** (из core-logic.md):

1. Загрузить character через `db_ops.load_character(session.character_id)`
2. Загрузить историю: `db_ops.get_messages(session_id, limit=20, order="asc")`
3. Построить Author's Note: `build_authors_note(session)`
4. Собрать черновой system_prompt: `assemble_system_prompt(character, "")` (без RAG пока)
5. **Token budgeting** через tiktoken:
   - `budget = max_context_tokens - system_tokens - note_tokens - user_tokens - max_tokens`
6. **RAG** (если current_stage в `intent_identified`, `time_negotiation`):
   - Эмбеддинг raw_text → rag_search(embedding, limit=3) → format_rag_context
   - Пересобрать system_prompt с RAG-контекстом, пересчитать бюджет
7. **Обрезка истории** по бюджету: с конца (новейшие приоритетнее), минимум 2 сообщения
8. Записать в ctx: system_prompt, history, authors_note, character

**Алгоритм assemble_system_prompt** (из core-logic.md):
- Части: description → personality → scenario → example_dialogue → RAG → post_history_instructions → STAGE_CLASSIFIER_INSTRUCTION
- `"\n\n".join(parts)`

**Алгоритм build_authors_note** (из core-logic.md):
- Текущая дата/время в CLINIC_TZ
- Статус каждого врача (из кэша Redis или вычисление по schedule + appointments)
- Формат: `"[Текущая ситуация: сегодня понедельник, 14.04.2026 10:30 | Иванова: свободна с 14:00 | Смирнов: занят до 16:00]"`

**Алгоритм trim_by_tokens**:
- Используем `tiktoken.encoding_for_model(model)` для подсчёта
- Идём с конца истории (reverse), добавляем сообщения пока влезает в бюджет
- +10 токенов overhead на каждое сообщение (JSON structure)
- Минимум 2 последних сообщения — если не влезают, логируем warning (ошибка конфигурации)
- Конвертация Message → dict формат OpenAI: `{"role": "user", "content": "..."}` или с tool_calls

**Константа STAGE_CLASSIFIER_INSTRUCTION:**
```
Определи текущий этап воронки (current_stage) на основе контекста диалога:
- greeting: первое сообщение, знакомство
- intent_identified: клиент обозначил что хочет (запись, вопрос)
- time_negotiation: обсуждение конкретного времени/даты
- confirmation: клиент согласен, финальное подтверждение
- success: запись подтверждена
- complaint: клиент недоволен
- dropout: клиент ушёл / отказался
```

## Критерии приёмки

- [ ] `build_context(ctx)` → ctx.system_prompt содержит character description + personality + stage instruction
- [ ] ctx.history — список dict в OpenAI-формате, обрезанный по токенам
- [ ] ctx.authors_note содержит текущую дату и статус врачей
- [ ] При current_stage='time_negotiation' → RAG-контекст включён в system_prompt
- [ ] При current_stage='greeting' → RAG-контекст НЕ включён (экономия токенов)
- [ ] История из 50 сообщений обрезается до бюджета, новейшие сохраняются
- [ ] При пустой истории (новая сессия) → history=[], без ошибок
- [ ] `tiktoken.encoding_for_model("gpt-4o-mini")` не падает (модель поддерживается)
- [ ] RAG вернул 0 документов → rag_context="" (молчим, не галлюцинируем)

## Заметки для реализации

- `tiktoken` уже в requirements.txt
- Для Author's Note: расписание врача в поле `doctors.schedule` (JSONB, формат `{'mon': [{'from':'09:00','to':'18:00'}]}`)
- Кэш расписания: `redis.get/setex(f"schedule:doctor:{id}:{date}", 300, json)` — 5 мин
- CLINIC_TZ из settings: `zoneinfo.ZoneInfo(settings.CLINIC_TZ)` (default "Asia/Almaty")
