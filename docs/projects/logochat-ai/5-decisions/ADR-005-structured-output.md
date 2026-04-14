# ADR-005: Строгий JSON-ответ LLM через Structured Output

## Статус

Принято (2026-04-14)

## Контекст

LLM должен не просто вернуть текст, а:
1. Разбить ответ на несколько сообщений (для имитации человека через Humanizer)
2. Приложить кнопки Quick Replies (если уместны)
3. Классифицировать текущий этап воронки (`current_stage`)

Если парсить это из свободного текста — ненадёжно: модель забудет формат, вставит лишнее, сломает парсер. Нужен гарантированный контракт.

## Решение

Использовать **OpenAI Structured Output** через `response_format: json_schema` с `strict: true` — это гарантирует, что модель вернёт JSON, строго соответствующий заданной схеме.

Схема `LLM_RESPONSE_SCHEMA` определяет:
```json
{
  "parts": ["...", "..."],                 // массив сообщений
  "quick_replies": [{"title":"...","payload":"..."}],  // опционально
  "current_stage": "greeting|intent_identified|..."     // enum
}
```

Парсим через Pydantic `LLMResponse.model_validate()` — двойная проверка: от LLM (strict schema) + наша (Pydantic constraints).

## Альтернативы

### A. Свободный текст + regex-парсер
- **Плюсы:** простота
- **Минусы:** ломается на нестандартных ответах (модель добавила markdown, написала лишнее), нужен fallback на каждый случай
- **Отклонено:** фрагильность

### B. Tool Use с обязательным вызовом «respond_to_user»
- **Плюсы:** работает везде, где есть tool calling (включая Anthropic)
- **Минусы:** менее эргономично (tool_call + tool_result вместо прямого ответа), +1 вызов в некоторых провайдерах
- **Отклонено как основной** — используем как fallback в Anthropic, где Structured Output работает по-другому

### C. Function calling с JSON Schema
- **Плюсы:** похоже на Structured Output
- **Минусы:** требует «вызвать» функцию, хотя по сути это «ответить». Путает семантику
- **Отклонено:** Structured Output чище

## Последствия

**Даёт:**
- 100% парсинг в OpenAI/DeepSeek (strict mode гарантирует)
- Семантика `parts[]` → напрямую используется Humanizer'ом
- `current_stage` классифицируется самой моделью на основе контекста диалога → не нужен отдельный классификатор

**Ограничивает:**
- Некоторые модели не поддерживают Structured Output (старые версии) → нужен fallback на Tool Use
- Anthropic Claude не имеет native Structured Output в виде OpenAI — используем tool «respond_with_structure»
- Strict schema требует `additionalProperties: false` и `required` для всех полей → жёсткий контракт, но меньше гибкости для эволюции

## Миграция схемы

При изменении `LLM_RESPONSE_SCHEMA`:
1. Добавление поля с `default` значением — безопасно, схема `strict` требует только перечислить в `required` если обязательно
2. Удаление поля — опасно, если старые характеры ссылаются
3. Изменение enum `current_stage` — нужна миграция `funnel_events.stage` одновременно

## Связи

- Схема `LLM_RESPONSE_SCHEMA` и `LLMResponse` Pydantic — см. [1-core/types.md](../1-core/types.md)
- Валидация и парсинг — см. `OpenAIProvider.generate()` в [2-red/core-logic.md](../2-red/core-logic.md)
