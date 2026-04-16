# Этап 1.12: Instagram Private Transport — instagrapi для работы без Meta API

## Цель

Подключить неофициальный Instagram API (instagrapi) для отправки/получения DM без одобрения Meta App Review. После этого этапа: реальные клиенты пишут в Instagram DM → бот отвечает через pipeline → ответ приходит в Instagram.

## Зависит от

- Этапы: 1.10 (transport abstraction)
- Библиотеки: `instagrapi` (новая зависимость)

## Контекст (обязательно прочитать)

1. `app/messenger/base.py` — ABC `MessengerTransport` (создан в 1.10)
2. instagrapi docs: https://subzeroid.github.io/instagrapi/
3. `app/tasks/celery_app.py` — Celery config, beat schedule

## Важные ограничения instagrapi

- **Неофициальный API** — Instagram может банить аккаунт. Использовать ТОЛЬКО для dev/staging
- **Нет webhook** — только polling. Нужна Celery beat задача для опроса DM
- **Синхронная библиотека** — `instagrapi.Client()` блокирующий. Запускать в Celery worker или `asyncio.to_thread()`
- **Challenge resolver** — Instagram может запросить код подтверждения. Нужна обработка
- **Session persistence** — сохранять сессию в файл, чтобы не логиниться каждый раз
- **Rate limits** — не опрашивать чаще чем раз в 5-10 секунд
- **Нет InlineKeyboard / Quick Replies** — Instagram DM через private API не поддерживает кнопки. Бот отправляет текст с нумерованным списком вместо кнопок

## Файлы

### Будут созданы
- `app/messenger/instagram_private.py` — `InstagrapiTransport(MessengerTransport)`
- `app/tasks/poll_instagram.py` — Celery beat задача: polling DM каждые 10 сек

### Будут изменены
- `app/config.py` — добавить `IG_USERNAME`, `IG_PASSWORD`, `IG_SESSION_PATH`, `IG_POLL_INTERVAL`
- `app/main.py` — lifespan: elif `MESSENGER_TYPE == "instagram_private"`
- `app/messenger/__init__.py` — добавить re-export
- `app/tasks/celery_app.py` — добавить beat schedule для `poll_instagram_dm`
- `requirements.txt` — добавить `instagrapi>=2.1.0`

### НЕ трогаем
- `app/pipeline/*` — pipeline не меняется
- `app/webhook.py` — Meta-роуты не трогаем
- `app/db/` — БД не затрагивается

## Что реализовать

### app/messenger/instagram_private.py

```python
import json
from pathlib import Path
from instagrapi import Client as IGClient

class InstagrapiTransport(MessengerTransport):
    """Instagram DM через неофициальный Private API (instagrapi).

    ВНИМАНИЕ: только для dev/staging. Для prod использовать instagram_official.
    Библиотека синхронная — все вызовы оборачиваем в asyncio.to_thread().
    """

    def __init__(self, username: str, password: str, session_path: str = ""):
        self.cl = IGClient()
        self._username = username
        self._password = password
        self._session_path = Path(session_path) if session_path else None
        self._logged_in = False

    def login(self) -> None:
        """Синхронный логин. Вызывать из Celery worker или startup."""
        # Попытка загрузить сохранённую сессию
        if self._session_path and self._session_path.exists():
            session_data = json.loads(self._session_path.read_text())
            self.cl.set_settings(session_data)
            try:
                self.cl.get_timeline_feed()  # проверка: сессия жива?
                self._logged_in = True
                return
            except Exception:
                pass  # сессия протухла — логинимся заново

        self.cl.login(self._username, self._password)
        self._logged_in = True

        # Сохранить сессию
        if self._session_path:
            self._session_path.write_text(
                json.dumps(self.cl.get_settings())
            )

    @property
    def transport_name(self) -> str:
        return "instagram_private"

    async def send_text(self, recipient_id: str, text: str) -> dict:
        """Отправка текста в DM через instagrapi.

        recipient_id = Instagram user PK (числовой ID).
        """
        if not self._logged_in:
            log.warning("instagrapi_not_logged_in")
            return {}
        import asyncio
        result = await asyncio.to_thread(
            self.cl.direct_send, text, user_ids=[int(recipient_id)]
        )
        return {"message_id": str(result.id) if result else None}

    async def send_buttons(
        self, recipient_id: str, text: str, buttons: list[dict]
    ) -> dict:
        """Instagram Private API не поддерживает кнопки.

        Fallback: текст + нумерованный список.
        Пример:
            Выберите время:
            1. 10:00
            2. 11:00
            3. 14:00
            (напишите номер)
        """
        lines = [text, ""]
        for i, btn in enumerate(buttons, 1):
            lines.append(f"{i}. {btn['title']}")
        lines.append("")
        lines.append("(напишите номер)")
        return await self.send_text(recipient_id, "\n".join(lines))

    async def send_typing(self, recipient_id: str) -> dict:
        """instagrapi не поддерживает typing indicator — no-op."""
        return {}

    async def close(self) -> None:
        """Сохранить сессию при shutdown."""
        if self._session_path and self._logged_in:
            try:
                self._session_path.write_text(
                    json.dumps(self.cl.get_settings())
                )
            except Exception:
                pass

    # --- Методы для polling (вызываются из Celery task) ---

    def get_new_messages(self, last_seen_ts: float = 0) -> list[dict]:
        """Получить новые DM-сообщения.

        Возвращает список:
        [{"thread_id": ..., "user_id": ..., "text": ..., "timestamp": ..., "message_id": ...}]
        """
        threads = self.cl.direct_threads(amount=20)
        new_messages = []
        for thread in threads:
            for msg in thread.messages:
                if msg.timestamp and msg.timestamp.timestamp() > last_seen_ts:
                    if msg.user_id != self.cl.user_id and msg.item_type == "text":
                        new_messages.append({
                            "thread_id": str(thread.id),
                            "user_id": str(msg.user_id),
                            "text": msg.text or "",
                            "timestamp": msg.timestamp.timestamp(),
                            "message_id": str(msg.id),
                        })
        return new_messages
```

### app/tasks/poll_instagram.py

```python
"""Celery beat задача: polling Instagram DM через instagrapi.

Каждые N секунд (IG_POLL_INTERVAL) проверяет новые сообщения
и передаёт их в pipeline через gate.process_event().
"""

from app.tasks.celery_app import celery_app

# Redis ключ для хранения last_seen timestamp
LAST_SEEN_KEY = "ig_private:last_seen_ts"

@celery_app.task(name="poll_instagram_dm", bind=True, max_retries=3)
def poll_instagram_dm(self):
    """Синхронная задача — instagrapi блокирующий."""
    import asyncio
    from app.config import get_settings
    from app.cache.redis import get_sync_redis  # нужен sync redis для Celery

    settings = get_settings()
    if settings.MESSENGER_TYPE != "instagram_private":
        return

    redis = get_sync_redis()
    last_seen = float(redis.get(LAST_SEEN_KEY) or 0)

    # Инициализация клиента
    from app.messenger.instagram_private import InstagrapiTransport
    transport = InstagrapiTransport(
        username=settings.IG_USERNAME,
        password=settings.IG_PASSWORD,
        session_path=settings.IG_SESSION_PATH,
    )
    transport.login()

    # Получить новые сообщения
    messages = transport.get_new_messages(last_seen_ts=last_seen)
    if not messages:
        return

    # Обновить last_seen
    max_ts = max(m["timestamp"] for m in messages)
    redis.set(LAST_SEEN_KEY, str(max_ts))

    # Конвертировать в MessagingEvent и отправить в pipeline
    from app.schemas import MessagingEvent, SenderRecipient, MessageData

    for msg in messages:
        event = MessagingEvent(
            sender=SenderRecipient(id=msg["user_id"]),
            recipient=SenderRecipient(id="bot"),
            timestamp=int(msg["timestamp"] * 1000),
            message=MessageData(
                mid=f"igp_{msg['message_id']}",
                text=msg["text"],
            ),
        )
        # Запустить gate.process_event синхронно через asyncio
        from app.pipeline.gate import process_event
        asyncio.get_event_loop().run_until_complete(process_event(event))
```

### app/tasks/celery_app.py — beat schedule

Добавить в `beat_schedule`:
```python
"poll-instagram-dm": {
    "task": "poll_instagram_dm",
    "schedule": float(os.environ.get("IG_POLL_INTERVAL", 10)),  # секунд
}
```

Задача запускается только если `MESSENGER_TYPE == "instagram_private"` (проверка внутри задачи).

### app/config.py — новые поля

```python
# Instagram Private (instagrapi)
IG_USERNAME: str = ""
IG_PASSWORD: str = ""
IG_SESSION_PATH: str = "data/ig_session.json"
IG_POLL_INTERVAL: int = 10  # секунд между опросами DM
```

### requirements.txt

Добавить:
```
instagrapi>=2.1.0
```

## Критерии приёмки

- [ ] `InstagrapiTransport` реализует все методы `MessengerTransport`
- [ ] `transport.login()` — логин + сохранение сессии в файл
- [ ] Повторный запуск — подхватывает сессию без re-login
- [ ] `send_text()` — отправляет DM реальному пользователю
- [ ] `send_buttons()` — fallback: текст с нумерованным списком
- [ ] `send_typing()` — no-op (не падает)
- [ ] `get_new_messages()` — возвращает новые сообщения с timestamp > last_seen
- [ ] Celery beat задача `poll_instagram_dm` — опрашивает каждые 10 сек
- [ ] Новое сообщение в DM → появляется в pipeline → ответ приходит в Instagram
- [ ] При `IG_USERNAME=""` → приложение стартует, polling не запускается
- [ ] `MESSENGER_TYPE=instagram_official` → poll_instagram_dm — no-op (не мешает)
- [ ] Сессия переживает рестарт контейнера (volume mount для `data/ig_session.json`)

## Риски и митигация

| Риск | Вероятность | Митигация |
|------|------------|-----------|
| Instagram бан аккаунта | Средняя | Proxy, session persistence, не опрашивать <5с, warm-up |
| Challenge (код подтверждения) | Высокая при первом логине | `challenge_code_handler` в instagrapi, ручной ввод кода |
| Изменение Private API | Низкая (instagrapi обновляется) | Pinned version, мониторинг |
| Синхронный клиент блокирует | — | `asyncio.to_thread()` + Celery worker |

## Заметки для реализации

- instagrapi — синхронная библиотека. В FastAPI endpoint использовать `asyncio.to_thread()`. В Celery — напрямую (worker и так синхронный)
- Session файл (`data/ig_session.json`) — добавить в `.gitignore` и в Docker volume
- При первом логине Instagram потребует подтверждение — предусмотреть challenge handler или ручной ввод
- `direct_threads(amount=20)` — берёт 20 последних тредов. Для MVP достаточно
- `cl.user_id` — ID залогиненного аккаунта. Фильтровать свои сообщения при polling
- Кнопки: Instagram Private API не поддерживает Quick Replies/кнопки. Альтернатива — нумерованный список + в gate/intent распознавать числовые ответы как выбор кнопки
- **Нумерованный выбор:** если пользователь отвечает "1", "2", "3" — gate должен маппить на соответствующий payload. Это доработка gate.py — вынести в отдельный TODO, не делать в этом этапе
