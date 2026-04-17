# Этап 2.2: DeepSeek Provider — реализация + primary переключатель

## Цель

Реализовать `app/pipeline/providers/deepseek.py` (`DeepSeekProvider`), подключить его в фабрику `get_provider`, обновить дефолтный `character.llm_config` в seed-данных: DeepSeek становится основным провайдером проекта. OpenAI остаётся в коде как есть (из phase-1), без активной работы.

## Зависит от

- Этапы: phase-1 (OpenAIProvider как эталон реализации, `LLMProvider` ABC, `call_llm` tool loop)
- Документация: [ADR-001](../5-decisions/ADR-001-llm-provider-abstraction.md), [3-yellow/integrations.md](../3-yellow/integrations.md) (секция DeepSeek), [2-red/core-logic.md](../2-red/core-logic.md) (providers)

## Контекст (обязательно прочитать)

1. [3-yellow/integrations.md](../3-yellow/integrations.md) — DeepSeek: base_url, auth, модели, tool use, structured output, лимиты, retry
2. [5-decisions/ADR-001-llm-provider-abstraction.md](../5-decisions/ADR-001-llm-provider-abstraction.md) — контракт `LLMProvider.generate`
3. Существующий `app/pipeline/providers/openai.py` — использовать как эталон структуры

## Файлы

### Будут созданы
- `app/pipeline/providers/deepseek.py` — `DeepSeekProvider`
- `tests/test_deepseek_provider.py`

### Будут изменены
- `app/pipeline/providers/__init__.py` — раскомментировать ветку `deepseek`, убрать `NotImplementedError`
- `app/config.py` — добавить `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL` (дефолт `https://api.deepseek.com`)
- Миграция / seed — обновить `characters.llm_config` дефолтного character’а: `{"provider": "deepseek", "model": "deepseek-chat", ...}`
- `.env.example` — добавить переменные DeepSeek

### НЕ трогаем
- `app/pipeline/providers/openai.py` — без изменений, остаётся как fallback в коде
- `app/pipeline/llm.py` — контракт `call_llm` не меняется, tool loop работает через ABC

## Что реализовать

### DeepSeekProvider

DeepSeek API совместим с OpenAI SDK → используй тот же `openai.AsyncOpenAI`, но с `base_url=settings.DEEPSEEK_BASE_URL` и `api_key=settings.DEEPSEEK_API_KEY`.

Структура зеркалирует `OpenAIProvider`:
- `__init__`: клиент с timeout=30s
- `async generate(messages, tools, response_format, config) -> LLMResponse`
  - `chat.completions.create(model=config.model, messages=..., tools=..., temperature=..., max_tokens=..., response_format=...)`
  - Парсинг `tool_calls` из `response.choices[0].message.tool_calls`
  - Парсинг structured JSON из `content` → `LLMResponse.model_validate`
  - Логирование usage tokens + duration_ms
- Маппинг ошибок (через `openai.*` исключения, т.к. SDK тот же):
  - `APITimeoutError` → `RetryableError(reason="timeout", retry_after=30)`
  - `RateLimitError` → `RetryableError(reason="rate_limit", retry_after=60)`
  - `APIError` (5xx) → `RetryableError(reason="server_error", retry_after=15)`
  - `APIError` (4xx) → `NonRetryableError(reason=...)` 

### Структурированный ответ

Проверь по integrations.md: DeepSeek поддерживает `response_format={"type": "json_object"}` (не `json_schema`, в отличие от OpenAI). Если json_schema не поддержан:
- Передавай `response_format={"type": "json_object"}`
- В system-promт добавляется описание схемы LLMResponse
- Валидация через `LLMResponse.model_validate_json()` — как и раньше

**Если** на момент реализации DeepSeek начал поддерживать json_schema — используй его (проверь актуальность в integrations.md перед этапом).

### Фабрика

```python
# app/pipeline/providers/__init__.py
def get_provider(config: LLMConfig) -> LLMProvider:
    if config.provider == "openai":
        return OpenAIProvider()
    elif config.provider == "deepseek":
        return DeepSeekProvider()
    elif config.provider == "anthropic":
        raise NotImplementedError("Anthropic provider отменён — см. phase-2/README.md")
    raise ValueError(f"Unknown provider: {config.provider}")
```

### Дефолтный character

Миграция или seed-скрипт: обновить дефолтный `character.llm_config`:
```json
{
  "provider": "deepseek",
  "model": "deepseek-chat",
  "temperature": 0.7,
  "max_tokens": 800
}
```

## Критерии приёмки

- [ ] `get_provider(LLMConfig(provider="deepseek"))` → `DeepSeekProvider` instance
- [ ] Моком `openai.AsyncOpenAI` (т.к. SDK общий) замоканы ответы → `call_llm(ctx)` проходит полный путь → `ctx.llm_response` валидный
- [ ] Tool call в моке → tool loop срабатывает (из llm.py, без изменений) → второй generate вызван
- [ ] Timeout → `RetryableError`; 429 → `RetryableError(retry_after≥60)`; 401 → `NonRetryableError`
- [ ] Логи: `provider=deepseek, model=deepseek-chat, prompt_tokens, completion_tokens, duration_ms`
- [ ] Seed: `SELECT llm_config FROM characters WHERE is_default=TRUE` → provider=deepseek
- [ ] `.env.example` содержит `DEEPSEEK_API_KEY=` и `DEEPSEEK_BASE_URL=https://api.deepseek.com`
- [ ] Реальный e2e (smoke, в локальной среде с валидным ключом): отправить сообщение → ответ от DeepSeek, появляется в БД

## Потенциальные ловушки

- **Response format различие** — DeepSeek может не поддерживать `json_schema`. Сверь с integrations.md; при json_object валидацию делает Pydantic на стороне клиента.
- **Модель `deepseek-chat` vs `deepseek-reasoner`** — reasoner дороже и медленнее, для диалога не нужен. Используй `deepseek-chat` по умолчанию.
- **Tool calls format** — проверь на реальном ответе, что структура `tool_calls` совпадает с OpenAI (должна, т.к. SDK совместим). Если различается — маппер в provider.
- **Rate limits DeepSeek** — уточнить по integrations.md; retry_after в `RateLimitError` может приходить из заголовков, не хардкодь 60.

## Что не делать в этом этапе

- **Не удаляй OpenAIProvider** — остаётся в коде как есть.
- **Не делай автопереключение primary→fallback** — это отдельный ADR, не решено.
- **Не трогай Anthropic** — провайдер отменён, ветка в фабрике — только `NotImplementedError`.
- **Не меняй сигнатуру `LLMProvider.generate`** — ABC фиксирован ADR-001.

## Коммит

```
feat: DeepSeek provider — primary LLM проекта

Реализация DeepSeekProvider через openai SDK с base_url.
Фабрика get_provider поддерживает provider=deepseek.
Дефолтный character переключён на deepseek-chat.

Stage: 2.2
```
