# ADR-008: Intent classifier и эскалация «горячих» клиентов

## Статус

Принято (2026-04-14)

## Контекст

Не все клиенты одинаковы по ценности и срочности:
- **Горячий клиент** — готов заплатить, прямо просит запись: «Хочу сегодня записаться на постановку звука Р». Высокий шанс сделки, нельзя терять на LLM-задержках (5 сек debounce + 3 сек humanizer = 8 сек до ответа).
- **Срочный случай** — клиент в эмоциональном состоянии, упоминает триггеры («срочно», «сильное заикание», «ребёнок боится»). Нужен живой человек, чтобы не спугнуть.
- **Обычный клиент** — изучает, спрашивает про цены, выбирает время. Бот справится.
- **Спам / не по теме** — «привет», «как дела», тесты. Бот закроет за пару вопросов.

Прогонять всех через full pipeline (debounce + context + LLM + RAG + humanizer) — неоптимально для горячих и срочных. Задача: **быстро классифицировать намерение** и либо пустить в основной pipeline, либо сразу эскалировать на живого оператора.

## Решение

Ввести **легковесный intent classifier** между Gate и Debounce — до того, как сообщение пойдёт в основной pipeline.

### Архитектура

```
webhook → gate → [intent_classifier] → ветвление:
                        │
                        ├── urgent      → escalate_to_admin() + alert + bot_status=paused
                        ├── hot_lead    → высокий приоритет Celery queue, skip debounce
                        ├── normal      → обычный pipeline через debounce
                        └── spam/off_topic → минимальный ответ, не тратим токены на full context
```

### Реализация intent_classifier

**Два уровня:** быстрый keyword-matcher (мгновенно) + LLM-классификатор (100-300 мс).

**Уровень 1 — keyword-matcher (Python regex/set):**
- `URGENT_KEYWORDS = {"срочно", "срочный", "экстренно", "сильно заикается", "ребёнок плачет", "боится", ...}`
- `HOT_KEYWORDS = {"записаться", "хочу прийти", "беру это время", "оплачу", "сколько стоит", "на сегодня", "на завтра"}`

Если хоть одно совпадение → соответствующий класс. Это почти бесплатно (<1 мс).

**Уровень 2 — LLM-классификатор (только если keyword-matcher не сработал):**

Используем самую дешёвую модель (**gpt-5-nano**, $0.05/$0.4 per 1M) с коротким промтом и Structured Output:

```
intent: "urgent" | "hot_lead" | "normal" | "spam"
confidence: 0.0-1.0
reason: string (2-3 слова, почему)
```

Системный промт ~200 токенов, вход ~50 токенов → стоимость классификации ~$0.00001 за сообщение. Вызов ~100-300 мс.

### Действия по классам

| Класс | Действие |
|-------|----------|
| `urgent` | Пропускаем debounce, `escalate_to_admin()` мгновенно. Бот пишет клиенту короткое «Администратор уже подключается» и замолкает. Алерт админу в Telegram/email/Slack. `bot_status=paused`. |
| `hot_lead` | Пропускаем debounce (не ждём 5 сек). Запускаем основной pipeline сразу, с приоритетной Celery очередью. Клиент получает ответ через ~3 сек. |
| `normal` | Обычный flow: debounce 5 сек → full pipeline. |
| `spam` / `off_topic` | Сокращённый pipeline: минимальный контекст (без RAG, без Author's Note), ответ из шаблонов «Добрый день! Вы пришли записаться на консультацию? Если нет — чем могу помочь?». Через 3 неответа стадия → `dropout`. |

### Функция escalate_to_admin

```python
async def escalate_to_admin(ctx: PipelineContext, reason: str, urgency: str = "urgent"):
    # 1. Замолкаем на клиенте. current_stage НЕ трогаем: "escalated" это действие
    # (бот передал админу), а не стадия воронки. prev_stage сохраняется — полезно
    # для аналитики. Факт эскалации пишем отдельно в funnel_events.stage='escalated'
    # (funnel_events.stage без CHECK-констрейнта).
    db.update_session(ctx.session_id, bot_status="paused")
    redis.setex(f"session:paused:{ctx.session_id}", 3600, "1")

    # 2. Отправляем клиенту короткое сообщение
    await instagram.send_text(
        ctx.ig_user_id,
        "Благодарю за обращение! Администратор подключится к вам в ближайшие минуты."
    )

    # 3. Алерт админу (через ADMIN_NOTIFY_CHANNEL из env: telegram/slack/email)
    alert_admin(
        channel=env.ADMIN_NOTIFY_CHANNEL,
        message=f"🔥 {urgency.upper()}: новый клиент требует оператора",
        context={
            "session_id": ctx.session_id,
            "ig_user_id": ctx.ig_user_id,
            "user_message": ctx.raw_text,
            "reason": reason,
            "instagram_direct_url": f"https://business.facebook.com/latest/inbox/..."
        }
    )

    # 4. Audit log
    log.audit("client_escalated", session_id=ctx.session_id, reason=reason, urgency=urgency)
```

## Альтернативы

### A. Без классификации, всё через pipeline
- **Плюсы:** простота, один путь
- **Минусы:** теряем горячих клиентов на задержках, тратим токены на спам
- **Отклонено:** пользователь явно попросил эскалацию

### B. Только keyword-matcher, без LLM
- **Плюсы:** бесплатно, мгновенно
- **Минусы:** пропустит перефразированные варианты («хочу ребёнка отвести к специалисту прямо сейчас»)
- **Отклонено как единственный уровень:** используем как первый фильтр перед LLM

### C. Вынести классификацию в основную LLM через tool_call
- **Плюсы:** один вызов
- **Минусы:** основная LLM вызывается на полном контексте — 10x дороже для классификации. И поздно — debounce уже случился
- **Отклонено:** классифицировать нужно ДО debounce

### D. Использовать Tool Use у основной LLM (generate → escalate если hot)
- **Плюсы:** нет отдельного слоя
- **Минусы:** то же что C — поздно, дорого
- **Отклонено:** это другой сценарий (эскалация по ходу диалога, не при входе)

## Последствия

**Даёт:**
- Горячие клиенты получают ответ за ~3 сек вместо ~8 сек (убираем debounce)
- Срочные случаи сразу идут к живому администратору — не теряем репутацию
- Экономия токенов на спаме (нет full RAG + Author's Note)
- Данные для аналитики: сколько классов входит, какая конверсия по каждому

**Ограничивает:**
- +1 LLM-вызов на каждое сообщение, которое не попало в keyword-matcher (минорно, nano-модель)
- Keyword-listы нужно поддерживать и обновлять
- Ложноположительные эскалации (клиент пишет «срочно» в смысле «быстро отпишите цены») — оператор будет отвлекаться. Mitigation: настраивать confidence threshold, логировать и анализировать
- Усложнение pipeline: +1 узел, +1 путь ветвления

## Настройки в env

```
ADMIN_NOTIFY_CHANNEL=telegram        # telegram | slack | email
ADMIN_NOTIFY_BOT_TOKEN=
ADMIN_NOTIFY_CHAT_ID=
URGENT_KEYWORDS_PATH=data/urgent_keywords.txt   # CSV или JSON для гибкого редактирования
HOT_KEYWORDS_PATH=data/hot_keywords.txt
INTENT_CLASSIFIER_MODEL=gpt-5-nano
INTENT_CONFIDENCE_THRESHOLD=0.7
INTENT_CLASSIFIER_ENABLED=true       # можно отключить, если экономим даже на nano
```

## Связи

- Модуль `app/pipeline/intent.py` — новый файл (см. обновлённый [2-red/core-logic.md](../2-red/core-logic.md))
- Функция `escalate_to_admin()` — в `app/pipeline/intent.py`, использует `app/notifications.py`
- Audit-log события `client_escalated` — см. [2-red/rbac.md](../2-red/rbac.md)
