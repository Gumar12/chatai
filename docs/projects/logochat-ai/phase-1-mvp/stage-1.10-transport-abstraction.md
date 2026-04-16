# Этап 1.10: Transport Abstraction — абстракция мессенджер-транспорта

## Цель

Вынести привязку к Instagram Meta API в абстракцию `MessengerTransport`, чтобы pipeline не зависел от конкретного мессенджера. После этого этапа: humanizer, gate и остальной pipeline работают через ABC, а не через `app.state.instagram` напрямую.

## Зависит от

- Этапы: phase-1 (1.1–1.9 завершены)
- Файлы: `app/instagram.py`, `app/pipeline/humanizer.py`, `app/pipeline/types.py`, `app/main.py`, `app/webhook.py`

## Контекст (обязательно прочитать)

1. `app/instagram.py` — текущий InstagramAPI клиент (методы: send_text, send_quick_replies, send_sender_action, send_template)
2. `app/pipeline/humanizer.py` — строки 36-39: `_get_instagram()` берёт `app.state.instagram` напрямую
3. `app/pipeline/types.py` — PipelineContext, поля `ig_user_id`, `ig_message_id`
4. `app/main.py` — lifespan: создание InstagramAPI, сохранение в `app.state.instagram`
5. `app/webhook.py` — роуты `/webhook` (формат Meta)

## Файлы

### Будут созданы
- `app/messenger/__init__.py` — re-export: `MessengerTransport`, `InstagramOfficialTransport`
- `app/messenger/base.py` — ABC `MessengerTransport` с интерфейсом
- `app/messenger/instagram_official.py` — текущий InstagramAPI, наследующий ABC

### Будут изменены
- `app/pipeline/types.py` — добавить поле `messenger_type` в PipelineContext; переименовать `ig_user_id` → оставить как есть (backward compat), добавить `sender_id: str` (универсальный ID)
- `app/pipeline/humanizer.py` — убрать `_get_instagram()`, получать транспорт из `app.state.transport`
- `app/main.py` — lifespan: создать транспорт по `MESSENGER_TYPE`, сохранить в `app.state.transport`
- `app/config.py` — добавить `MESSENGER_TYPE: Literal["instagram_official", "telegram", "instagram_private"] = "instagram_official"`
- `app/webhook.py` — вынести Meta-специфичную логику в отдельную функцию; `/webhook` остаётся для Meta

### НЕ трогаем
- `app/pipeline/gate.py`, `llm.py`, `tools.py`, `context.py` — pipeline-логика не меняется
- `app/db/` — БД не затрагивается
- `app/tasks/` — Celery-задачи не меняются

## Что реализовать

### app/messenger/base.py

```python
from abc import ABC, abstractmethod

class MessengerTransport(ABC):
    """Абстракция мессенджер-транспорта.

    Все мессенджеры (Instagram Official, Telegram, Instagram Private)
    реализуют этот интерфейс. Pipeline работает ТОЛЬКО через него.
    """

    @abstractmethod
    async def send_text(self, recipient_id: str, text: str) -> dict: ...

    @abstractmethod
    async def send_buttons(
        self, recipient_id: str, text: str, buttons: list[dict]
    ) -> dict:
        """Кнопки: Quick Replies (Instagram) / InlineKeyboard (Telegram)."""
        ...

    @abstractmethod
    async def send_typing(self, recipient_id: str) -> dict:
        """Индикатор «печатает…»."""
        ...

    @abstractmethod
    async def close(self) -> None: ...

    @property
    @abstractmethod
    def transport_name(self) -> str:
        """'instagram_official' | 'telegram' | 'instagram_private'"""
        ...
```

### app/messenger/instagram_official.py

Перенести код из `app/instagram.py` → наследовать `MessengerTransport`:
- `send_text` → без изменений
- `send_quick_replies` → переименовать в `send_buttons` (маппинг `buttons` → `quick_replies` формат Meta)
- `send_sender_action` → оставить как доп. метод, `send_typing` вызывает его с `"typing_on"`
- `send_template` → оставить как доп. метод (специфичен для Instagram)
- `transport_name` → `"instagram_official"`

### app/pipeline/humanizer.py — рефактор

Заменить:
```python
# БЫЛО (строки 36-39):
def _get_instagram():
    from app.main import app as fastapi_app
    return fastapi_app.state.instagram

# СТАЛО:
def _get_transport():
    from app.main import app as fastapi_app
    return fastapi_app.state.transport
```

В `send_response()` заменить все вызовы:
- `instagram.send_sender_action(ctx.ig_user_id, "typing_on")` → `transport.send_typing(ctx.sender_id)`
- `instagram.send_quick_replies(...)` → `transport.send_buttons(...)`
- `instagram.send_text(...)` → `transport.send_text(ctx.sender_id, ...)`

### app/pipeline/types.py — PipelineContext

Добавить поле:
```python
sender_id: str = ""          # универсальный ID отправителя (= ig_user_id для Instagram, chat_id для Telegram)
messenger_type: str = ""     # "instagram_official" | "telegram" | "instagram_private"
```

`ig_user_id` и `ig_message_id` оставить — обратная совместимость с gate.py и другими модулями.
В gate.py при создании PipelineContext заполнять `sender_id = ig_user_id`.

### app/main.py — lifespan

```python
from app.messenger import InstagramOfficialTransport

settings = get_settings()
if settings.MESSENGER_TYPE == "instagram_official":
    app.state.transport = InstagramOfficialTransport(
        settings.META_PAGE_ACCESS_TOKEN, settings.META_API_VERSION
    )
# elif для telegram и instagram_private — добавится в следующих этапах
```

Убрать `app.state.instagram`, заменить на `app.state.transport`.

### app/config.py

Добавить:
```python
MESSENGER_TYPE: Literal["instagram_official", "telegram", "instagram_private"] = "instagram_official"
```

### app/instagram.py

Оставить как тонкий re-export для обратной совместимости импортов в тестах:
```python
from app.messenger.instagram_official import InstagramOfficialTransport as InstagramAPI
```

## Критерии приёмки

- [ ] `app/messenger/base.py` содержит ABC `MessengerTransport` с методами `send_text`, `send_buttons`, `send_typing`, `close`, `transport_name`
- [ ] `app/messenger/instagram_official.py` реализует ABC, код перенесён из `app/instagram.py`
- [ ] `app/pipeline/humanizer.py` использует `app.state.transport` вместо `app.state.instagram`
- [ ] `PipelineContext` содержит поля `sender_id` и `messenger_type`
- [ ] `app/main.py` создаёт транспорт по `MESSENGER_TYPE`
- [ ] Все существующие тесты проходят без изменений (обратная совместимость)
- [ ] `docker compose up` → приложение стартует без ошибок
- [ ] `MESSENGER_TYPE=instagram_official` → поведение идентично текущему

## Заметки для реализации

- Не удалять `app/instagram.py` — оставить re-export для совместимости с тестами
- `_quick_replies_to_meta()` в humanizer.py — вынести маппинг кнопок в транспорт (каждый транспорт знает свой формат)
- Не трогать `app/schemas.py` (WebhookPayload, MessagingEvent) — это Meta-специфичные модели, пусть живут
