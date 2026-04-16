# Этап 1.11: Telegram Transport — адаптер для тестирования pipeline

## Цель

Подключить Telegram Bot API как транспорт. После этого этапа: пишешь боту в Telegram → весь pipeline (gate → debounce → llm → tools → humanizer) отрабатывает → ответ приходит в Telegram с кнопками и паузами.

## Зависит от

- Этапы: 1.10 (transport abstraction)
- Библиотеки: `httpx` (уже есть), НЕ используем python-telegram-bot (слишком тяжёлый, у нас свой pipeline)

## Контекст (обязательно прочитать)

1. `app/messenger/base.py` — ABC `MessengerTransport` (создан в 1.10)
2. `app/webhook.py` — текущие роуты для Meta
3. `app/pipeline/gate.py` — `process_event()` принимает `MessagingEvent`
4. `app/schemas.py` — `WebhookPayload`, `MessagingEvent`, `MessageData` (Meta-формат)
5. Telegram Bot API docs: https://core.telegram.org/bots/api

## Файлы

### Будут созданы
- `app/messenger/telegram.py` — `TelegramTransport(MessengerTransport)`: send через Bot API
- `app/webhook_telegram.py` — роутер `/webhook/telegram` для приёма Telegram Update

### Будут изменены
- `app/main.py` — lifespan: elif `MESSENGER_TYPE == "telegram"` → создать TelegramTransport + подключить роутер + зарегистрировать webhook
- `app/config.py` — добавить `TELEGRAM_BOT_TOKEN: str = ""`, `TELEGRAM_WEBHOOK_SECRET: str = ""`
- `app/messenger/__init__.py` — добавить re-export `TelegramTransport`

### НЕ трогаем
- `app/pipeline/*` — pipeline не меняется (уже работает через абстракцию с 1.10)
- `app/webhook.py` — Meta-роуты остаются
- `app/db/` — БД не затрагивается

## Что реализовать

### app/messenger/telegram.py

```python
class TelegramTransport(MessengerTransport):
    """Telegram Bot API транспорт.

    Использует httpx напрямую (НЕ python-telegram-bot).
    Формат: https://api.telegram.org/bot<TOKEN>/method
    """

    def __init__(self, bot_token: str):
        self.base_url = f"https://api.telegram.org/bot{bot_token}"
        self.client = httpx.AsyncClient(timeout=15.0)
        self._token_set = bool(bot_token)

    @property
    def transport_name(self) -> str:
        return "telegram"

    async def send_text(self, recipient_id: str, text: str) -> dict:
        """POST /sendMessage — отправка текста."""
        return await self._post("sendMessage", {
            "chat_id": recipient_id,
            "text": text,
            "parse_mode": "HTML",
        })

    async def send_buttons(
        self, recipient_id: str, text: str, buttons: list[dict]
    ) -> dict:
        """POST /sendMessage с InlineKeyboardMarkup.

        buttons формат (унифицированный из pipeline):
        [{"title": "10:00", "payload": "slot_10_00"}, ...]

        Маппинг в Telegram InlineKeyboard:
        [{"text": title, "callback_data": payload}]
        """
        keyboard = [
            [{"text": btn["title"], "callback_data": btn["payload"]}]
            for btn in buttons
        ]
        return await self._post("sendMessage", {
            "chat_id": recipient_id,
            "text": text,
            "parse_mode": "HTML",
            "reply_markup": {"inline_keyboard": keyboard},
        })

    async def send_typing(self, recipient_id: str) -> dict:
        """POST /sendChatAction — typing indicator."""
        return await self._post("sendChatAction", {
            "chat_id": recipient_id,
            "action": "typing",
        })

    async def close(self) -> None:
        await self.client.aclose()

    async def _post(self, method: str, payload: dict) -> dict:
        if not self._token_set:
            log.warning("telegram_send_skipped", reason="no bot token")
            return {}
        resp = await self.client.post(
            f"{self.base_url}/{method}", json=payload
        )
        data = resp.json()
        if not data.get("ok"):
            log.error("telegram_api_error", method=method, response=data)
        return data
```

### app/webhook_telegram.py

```python
"""Роутер для приёма Telegram webhook updates."""

router = APIRouter(prefix="/webhook/telegram")

@router.post("")
async def handle_telegram_update(
    request: Request, background_tasks: BackgroundTasks
) -> JSONResponse:
    """Принимает Telegram Update, конвертирует в MessagingEvent, передаёт в gate."""
    raw = await request.json()

    # Проверка secret_token (Telegram webhook security)
    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    settings = get_settings()
    if settings.TELEGRAM_WEBHOOK_SECRET and secret != settings.TELEGRAM_WEBHOOK_SECRET:
        return JSONResponse({"error": "forbidden"}, status_code=403)

    # Извлечь сообщение
    message = raw.get("message") or raw.get("callback_query", {}).get("message")
    callback_query = raw.get("callback_query")

    if not message:
        return JSONResponse({"status": "ok"})

    chat_id = str(message["chat"]["id"])
    from_user = message.get("from", {})
    user_id = str(from_user.get("id", chat_id))

    # Текст: или из message.text, или из callback_query.data
    text = ""
    quick_reply_payload = None
    if callback_query:
        text = callback_query.get("data", "")
        quick_reply_payload = text
        # Ответить на callback чтобы убрать loading
        # (делается в background)
    elif message.get("text"):
        text = message["text"]

    if not text:
        return JSONResponse({"status": "ok"})

    # Конвертация в MessagingEvent (совместимый с pipeline)
    event = MessagingEvent(
        sender=SenderRecipient(id=user_id),
        recipient=SenderRecipient(id="bot"),
        timestamp=int(message.get("date", 0)) * 1000,
        message=MessageData(
            mid=f"tg_{raw.get('update_id', '')}",
            text=text,
        ),
    )

    # Пробросить sender_id и messenger_type через доп. контекст
    # gate.process_event прочитает эти поля
    event._telegram_chat_id = chat_id
    event._messenger_type = "telegram"
    if quick_reply_payload:
        event.postback = PostbackData(payload=quick_reply_payload)

    background_tasks.add_task(_process_telegram_event, event, chat_id)
    return JSONResponse({"status": "ok"})
```

**Важно:** `MessagingEvent` — Pydantic-модель из `app/schemas.py`. Нужно либо:
- (а) расширить её полем `_extra_context: dict` для мета-данных транспорта, либо
- (б) создать обёртку `TelegramEvent` с теми же полями + `chat_id`, `messenger_type`

Выбрать подход (а) или (б) при реализации — оба работают. Главное: `gate.process_event` должен получить `sender_id` и `messenger_type` для `PipelineContext`.

### app/main.py — дополнения

В lifespan, после 1.10:
```python
elif settings.MESSENGER_TYPE == "telegram":
    from app.messenger import TelegramTransport
    app.state.transport = TelegramTransport(settings.TELEGRAM_BOT_TOKEN)
```

Подключение роутера (условно):
```python
if settings.MESSENGER_TYPE == "telegram":
    from app.webhook_telegram import router as tg_router
    app.include_router(tg_router)
```

### Регистрация webhook в Telegram

При старте приложения (в lifespan, после создания транспорта):
```python
if settings.MESSENGER_TYPE == "telegram":
    # Зарегистрировать webhook URL в Telegram
    # POST https://api.telegram.org/bot<TOKEN>/setWebhook
    # body: {"url": "https://<ngrok>/webhook/telegram", "secret_token": "..."}
    # Для dev: делаем вручную или через startup-задачу
    pass
```

### app/config.py — новые поля

```python
# Telegram
TELEGRAM_BOT_TOKEN: str = ""
TELEGRAM_WEBHOOK_SECRET: str = ""
```

## Критерии приёмки

- [ ] `TelegramTransport` реализует все методы `MessengerTransport`
- [ ] `POST /webhook/telegram` принимает Telegram Update JSON → передаёт в pipeline
- [ ] Callback query (нажатие кнопки) обрабатывается как quick_reply_payload
- [ ] `MESSENGER_TYPE=telegram` + `TELEGRAM_BOT_TOKEN=<token>` → приложение стартует
- [ ] Отправить сообщение боту в Telegram → получить ответ с паузами (typing + delay)
- [ ] LLM-ответ с quick_replies → отображается как InlineKeyboard в Telegram
- [ ] Нажатие кнопки → pipeline получает payload, обрабатывает как выбор
- [ ] `X-Telegram-Bot-Api-Secret-Token` проверяется при наличии `TELEGRAM_WEBHOOK_SECRET`
- [ ] При `TELEGRAM_BOT_TOKEN=""` → приложение стартует, send_* логирует warning
- [ ] Существующие тесты не ломаются

## Заметки для реализации

- НЕ использовать `python-telegram-bot` — это целый фреймворк со своим event loop. У нас свой pipeline, нужен только HTTP-клиент к Bot API
- `httpx.AsyncClient` — тот же подход, что и в InstagramAPI
- Telegram InlineKeyboard: максимум 8 кнопок в ряду, рекомендуется по 1-2 в ряду. `callback_data` ≤ 64 байт (у нас payload ≤ 1000 — нужно обрезать или хэшировать)
- `parse_mode: "HTML"` — безопаснее чем Markdown (меньше конфликтов с спецсимволами)
- Telegram не имеет аналога `typing_off` / `mark_seen` — только `typing`, длится 5 сек или до следующего сообщения
- `callback_query` нужно answer-ить (`answerCallbackQuery`) чтобы убрать loading-спиннер на кнопке
