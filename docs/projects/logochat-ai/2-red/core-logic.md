# Ядро логики — Алгоритмы

> Все бизнес-алгоритмы в псевдокоде. Используется вместе с [1-core/state.md](../1-core/state.md) (call chains) и [1-core/types.md](../1-core/types.md) (структуры данных).

## Граф зависимостей модулей

```
app/webhook.py
    └── app/pipeline/gate.py
          ├── app/db/operations.py (upsert_user, get_or_create_session)
          ├── redis (dedup)
          ├── app/pipeline/intent.py (classify_intent, escalate_to_admin)
          │     ├── keyword sets (URGENT, HOT)
          │     ├── app/pipeline/llm.py (gpt-5-nano для классификации)
          │     └── app/notifications.py (alert_admin: telegram/slack/email)
          └── app/pipeline/debounce.py
                ├── redis (buffer + lock)
                └── app/tasks/pipeline.py (Celery: process_debounced)
                      └── app/pipeline/context.py
                            ├── app/db/operations.py (load_character, get_messages)
                            ├── app/db/rag.py (PGVector search)
                            ├── tiktoken (token budgeting)
                            └── app/pipeline/llm.py
                                  ├── app/pipeline/providers/{openai,anthropic,deepseek}.py
                                  ├── app/pipeline/tools.py
                                  │     └── app/db/operations.py (appointments, complaints)
                                  └── app/pipeline/shadow.py
                                        └── app/tasks/shadow.py (Celery: run_shadow)
                                              │
                                              ▼
                                        app/pipeline/humanizer.py
                                              └── app/instagram.py (send_text, send_quick_replies, send_sender_action)
                                              │
                                              ▼
                                        app/pipeline/logger.py
                                              └── app/db/operations.py (funnel_events, update_session)
                                              │
                                              ▼
                                        app/pipeline/scheduler.py
                                              └── app/tasks/followup.py (Celery countdown=10800)
```

## Модуль: gate.py

**Назначение:** быстрая валидация входящего события, дедуп, проверка статуса сессии.

### Ключевые функции
- `process_event(event: MessagingEvent) -> Optional[PipelineContext]` — главный вход
- `is_duplicate(message_id: str) -> bool` — проверка в Redis
- `handle_echo(session_id: int) -> None` — админ перехватил
- `check_bot_commands(text: str, session_id: int) -> Optional[str]` — `/bot on|off`

### Алгоритм: process_event

```
function process_event(event):
    # 1. Проверка типа события
    if event.postback:
        text = event.postback.payload  # клиент нажал кнопку
        mid = f"postback:{event.sender.id}:{event.timestamp}"
    elif event.message:
        if event.message.is_deleted or event.message.is_unsupported:
            log_and_return("skipped: unsupported")
        text = event.message.text or ""
        mid = event.message.mid
    else:
        return None  # прочие типы (message_edit, reactions) — игнорируем в MVP

    # 2. Дедупликация (Redis primary, БД fallback)
    try:
        if redis.exists(f"dedup:msg:{mid}"):
            return None
        redis.setex(f"dedup:msg:{mid}", 600, "1")
    except RedisError:
        # Fallback: INSERT ON CONFLICT DO NOTHING в processed_webhooks
        inserted = db.insert_ignore("processed_webhooks", message_id=mid)
        if not inserted:
            return None

    # 3. is_echo — админ написал клиенту
    if event.message and event.message.is_echo:
        session = db.get_session_by_ig_user(event.recipient.id)  # получатель echo = клиент
        if session:
            db.update_session(session.id, bot_status="paused")
            redis.setex(f"session:paused:{session.id}", 3600, "1")
        return None

    # 4. UPSERT user
    user = db.upsert_user(
        ig_user_id=event.sender.id,
        metadata={"referral": event.message.referral.dict() if event.message.referral else None}
    )

    # 5. Получить или создать session (с выбором character)
    session = db.get_or_create_session(user.id)
    if session.is_new:
        character = pick_character_by_traffic_share()  # weighted random
        db.update_session(session.id, character_id=character.id)

    # 6. bot_status check (Redis кэш → БД fallback)
    if redis.exists(f"session:paused:{session.id}") or session.bot_status != "active":
        return None

    # 7. Спец-команды /bot on|off
    command = check_bot_commands(text, session.id)
    if command in ("pause", "resume"):
        return None  # команда обработана, LLM не нужен

    # 8. Собрать PipelineContext
    ctx = PipelineContext(
        ig_user_id=event.sender.id,
        ig_message_id=mid,
        user_id=user.id,
        session_id=session.id,
        session=session,
        raw_text=text,
        referral=event.message.referral if event.message else None,
        quick_reply_payload=event.message.quick_reply.payload if event.message and event.message.quick_reply else None,
        started_at=now()
    )
    return ctx
```

### Алгоритм: pick_character_by_traffic_share

```
function pick_character_by_traffic_share():
    characters = db.select("characters", is_active=True, is_shadow=False)
    total = sum(c.traffic_share for c in characters)
    r = random.uniform(0, total)
    accum = 0
    for c in characters:
        accum += c.traffic_share
        if r <= accum:
            return c
    return characters[0]  # fallback
```

### Правила валидации
- **mid отсутствует** → игнорируем событие
- **ig_user_id пустой** → лог ошибки, игнорируем
- **bot_status = 'complaint'** → игнорируем (админ разбирается)
- **character пустой в активной БД** → лог критический, бот молчит (нельзя продолжать без персонажа)

---

## Модуль: intent.py (Intent Classifier)

**Назначение:** быстро определить намерение клиента ДО пайплайна, эскалировать срочные случаи, ускорить обработку горячих клиентов. См. [ADR-008](../5-decisions/ADR-008-intent-classifier-escalation.md).

### Ключевые функции
- `classify_intent(text: str) -> IntentResult` — двухуровневый классификатор
- `keyword_match(text: str) -> Optional[str]` — быстрый keyword-matcher
- `llm_classify(text: str) -> IntentResult` — LLM-классификация (fallback)
- `escalate_to_admin(ctx: PipelineContext, reason: str, urgency: str) -> None` — эскалация
- `alert_admin(channel: str, message: str, context: dict) -> None` — уведомление в Telegram/Slack/Email

### Типы

```python
class IntentResult(BaseModel):
    intent: Literal["urgent", "hot_lead", "normal", "spam", "off_topic"]
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = ""
    source: Literal["keyword", "llm"] = "llm"
```

### Алгоритм: classify_intent

```
function classify_intent(text):
    # Уровень 1: keyword matcher (мгновенно, бесплатно)
    lower_text = text.lower()
    for keyword in URGENT_KEYWORDS:
        if keyword in lower_text:
            return IntentResult(intent="urgent", confidence=1.0, reason=f"keyword:{keyword}", source="keyword")

    for keyword in HOT_KEYWORDS:
        if keyword in lower_text:
            return IntentResult(intent="hot_lead", confidence=1.0, reason=f"keyword:{keyword}", source="keyword")

    # Если классификатор отключён в env — всё normal
    if not env.INTENT_CLASSIFIER_ENABLED:
        return IntentResult(intent="normal", confidence=1.0, source="keyword")

    # Уровень 2: LLM-классификатор (gpt-5-nano, ~100-300 мс, ~$0.00001)
    return llm_classify(text)
```

### Алгоритм: llm_classify

```
function llm_classify(text):
    messages = [
        {"role": "system", "content": INTENT_SYSTEM_PROMPT},
        {"role": "user", "content": text}
    ]
    response = openai.chat.completions.create(
        model=env.INTENT_CLASSIFIER_MODEL,  # gpt-5-nano
        messages=messages,
        response_format={"type": "json_schema", "json_schema": INTENT_RESPONSE_SCHEMA},
        temperature=0.0,
        max_tokens=100,
        timeout=5
    )
    parsed = json.loads(response.choices[0].message.content)
    result = IntentResult(**parsed, source="llm")

    # Низкая уверенность → считаем normal (безопасный default)
    if result.confidence < env.INTENT_CONFIDENCE_THRESHOLD:
        result.intent = "normal"

    return result
```

### Системный промт классификатора (INTENT_SYSTEM_PROMPT)

```
Ты классификатор намерений для ИИ-консультанта логопедической клиники.
Определи категорию входящего сообщения клиента и верни JSON:
- "urgent": клиент в эмоциональном состоянии, упоминает срочность, сильное заикание,
  ребёнок плачет/боится, жалуется на качество
- "hot_lead": готов записаться, прямо просит время/цену, «хочу прийти», «возьму это время»
- "normal": обычный вопрос, изучает, уточняет, здоровается
- "spam": не по теме (приветствия без контекста, случайные сообщения, боты)
- "off_topic": по теме речи, но не клиент клиники (другой город, не к нам)

Отвечай строго JSON: {"intent": "...", "confidence": 0.0-1.0, "reason": "1-3 слова почему"}
```

### Действия по классам в gate.process_event (обновление)

```
function process_event(event):
    # ... (дедуп, is_echo, upsert_user, get_or_create_session)
    # ... (ctx построен)

    # НОВОЕ: intent classification
    intent_result = intent.classify_intent(ctx.raw_text)
    ctx.intent = intent_result

    log.info("intent_classified", session_id=ctx.session_id, intent=intent_result.intent, source=intent_result.source)

    if intent_result.intent == "urgent":
        intent.escalate_to_admin(ctx, reason=intent_result.reason, urgency="urgent")
        return None  # pipeline не запускаем

    if intent_result.intent == "hot_lead":
        # Пропускаем debounce, запускаем pipeline мгновенно с high priority
        tasks.process_hot_lead.apply_async(
            args=[ctx.session_id, ctx.raw_text],
            queue="high_priority"
        )
        return None

    if intent_result.intent in ("spam", "off_topic"):
        # Сокращённый pipeline: минимальный контекст, ответ из шаблонов
        ctx.skip_rag = True
        ctx.skip_authors_note = True
        debounce.enqueue(ctx)
        return ctx

    # normal → обычный flow
    debounce.enqueue(ctx)
    return ctx
```

### Алгоритм: escalate_to_admin

```
function escalate_to_admin(ctx, reason, urgency="urgent"):
    # 1. Замолкаем на клиенте. current_stage НЕ трогаем — "escalated" это действие
    # (бот передал админу), а не стадия воронки. Сохранённая prev_stage нужна
    # для аналитики «на каком этапе чаще всего эскалируем».
    db.update_session(ctx.session_id, bot_status="paused")
    redis.setex(f"session:paused:{ctx.session_id}", 3600, "1")

    # 2. Короткое сообщение клиенту
    instagram.send_text(
        ctx.ig_user_id,
        "Благодарю за обращение! Администратор подключится к вам в ближайшие минуты."
    )

    # 3. Alert админу
    alert_admin(
        channel=env.ADMIN_NOTIFY_CHANNEL,
        message=f"🔥 {urgency.upper()} | session {ctx.session_id}",
        context={
            "session_id": ctx.session_id,
            "ig_user_id": ctx.ig_user_id,
            "user_message": ctx.raw_text[:200],
            "reason": reason,
            "stage": ctx.session.current_stage
        }
    )

    # 4. Audit
    log.audit("client_escalated", session_id=ctx.session_id, reason=reason, urgency=urgency)

    # 5. Funnel event
    db.insert("funnel_events", {
        "session_id": ctx.session_id,
        "stage": "escalated",
        "metadata": {"reason": reason, "urgency": urgency, "prev_stage": ctx.session.current_stage}
    })
```

### Алгоритм: alert_admin (через app/notifications.py)

```
function alert_admin(channel, message, context):
    payload = f"{message}\n\n" + format_context(context)

    if channel == "telegram":
        httpx.post(
            f"https://api.telegram.org/bot{env.ADMIN_NOTIFY_BOT_TOKEN}/sendMessage",
            json={"chat_id": env.ADMIN_NOTIFY_CHAT_ID, "text": payload}
        )
    elif channel == "slack":
        httpx.post(env.SLACK_WEBHOOK_URL, json={"text": payload})
    elif channel == "email":
        smtp_send(env.ADMIN_EMAIL, subject=message, body=payload)
    # Retry через Celery при сбое — нельзя терять алерт
```

### Правила валидации
- **URGENT_KEYWORDS / HOT_KEYWORDS** загружаются при старте FastAPI (lifespan) из файлов `data/*_keywords.txt`
- **При сбое LLM-классификатора** → fallback на `normal` (не блокируем pipeline из-за классификатора)
- **confidence < threshold** → `normal` (безопасный default)
- **Одна и та же сессия эскалирована дважды за час** → второй алерт не шлём (проверяем `session:escalated_at:{id}` в Redis)

---

## Модуль: debounce.py

**Назначение:** склеивает серию коротких сообщений клиента в один запрос.

### Ключевые функции
- `enqueue(ctx: PipelineContext) -> None` — добавить в Redis-буфер
- `flush(ig_user_id: str) -> str` — забрать буфер, очистить

### Алгоритм: enqueue

```
function enqueue(ctx):
    redis.rpush(f"debounce:buf:{ctx.ig_user_id}", ctx.raw_text)
    redis.expire(f"debounce:buf:{ctx.ig_user_id}", 10)

    # Ставим Celery-задачу ТОЛЬКО если её ещё нет
    if redis.set(f"debounce:lock:{ctx.ig_user_id}", "1", nx=True, ex=10):
        tasks.process_debounced.apply_async(
            args=[ctx.ig_user_id, ctx.session_id],
            countdown=5
        )
```

**Почему NX (SET if Not Exists):** атомарная проверка-и-установка lock'а. Исключает race: два сообщения пришли одновременно → только один запустит задачу.

### Алгоритм: flush (в Celery-worker)

```
function flush(ig_user_id):
    messages = redis.lrange(f"debounce:buf:{ig_user_id}", 0, -1)
    redis.delete(f"debounce:buf:{ig_user_id}", f"debounce:lock:{ig_user_id}")
    return "\n".join(messages)
```

---

## Модуль: context.py

**Назначение:** собрать полный контекст для LLM: персонаж + история + RAG + Author's Note.

### Ключевые функции
- `build_context(ctx: PipelineContext) -> PipelineContext`
- `trim_by_tokens(history: list, budget: int, model: str) -> list`
- `build_authors_note(session: SessionState) -> str`
- `assemble_system_prompt(character: Character, rag_context: str) -> str`

### Алгоритм: build_context

```
function build_context(ctx):
    character = db.load_character(ctx.session.character_id)

    # 1. Загрузка истории
    raw_history = db.get_messages(ctx.session_id, limit=20, order="asc")
    # [Message(role, content, tool_calls, created_at), ...]

    # 2. Author's Note (динамический блок)
    ctx.authors_note = build_authors_note(ctx.session)

    # 3. Системный промт (статичная часть)
    system_prompt = assemble_system_prompt(character, "")  # без RAG пока

    # 4. Token budgeting
    enc = tiktoken.encoding_for_model(character.llm_config.model)
    system_tokens = len(enc.encode(system_prompt))
    note_tokens = len(enc.encode(ctx.authors_note))
    user_tokens = len(enc.encode(ctx.raw_text))
    budget = character.llm_config.max_context_tokens - system_tokens - note_tokens - user_tokens - character.llm_config.max_tokens
    # max_tokens — зарезервировано на ответ модели

    # 5. RAG (только для определённых стадий)
    if ctx.session.current_stage in ("intent_identified", "time_negotiation"):
        embedding = openai_embed(ctx.raw_text, model="text-embedding-3-small")  # vector(1536)
        rag_docs = db.rag_search(embedding, limit=3)
        rag_context = format_rag_context(rag_docs)  # "## База знаний\n- ...\n- ..."
        rag_tokens = len(enc.encode(rag_context))
        budget -= rag_tokens
        system_prompt = assemble_system_prompt(character, rag_context)  # пересобираем

    # 6. Обрезка истории по бюджету токенов (с конца)
    history_trimmed = []
    current = 0
    for msg in reversed(raw_history):
        msg_tokens = len(enc.encode(msg.content or "")) + 10  # +10 на JSON overhead
        if current + msg_tokens > budget:
            break
        history_trimmed.insert(0, msg.to_dict())
        current += msg_tokens

    ctx.character = character
    ctx.system_prompt = system_prompt
    ctx.history = history_trimmed
    return ctx
```

### Алгоритм: assemble_system_prompt

```
function assemble_system_prompt(character, rag_context):
    parts = []

    parts.append(character.description)  # "Ты консультант логопедической клиники..."

    if character.personality:
        parts.append(f"## Тон общения\n{character.personality}")

    if character.scenario:
        parts.append(f"## Ситуация\n{character.scenario}")

    if character.example_dialogue:
        parts.append(f"## Примеры диалогов\n{character.example_dialogue}")

    if rag_context:
        parts.append(f"## Актуальные данные клиники\n{rag_context}")

    if character.post_history_instructions:
        # В конце — чтобы не потерялось при длинной истории
        parts.append(f"## Правила поведения\n{character.post_history_instructions}")

    parts.append(STAGE_CLASSIFIER_INSTRUCTION)
    # "Определи current_stage: greeting / intent_identified / time_negotiation / confirmation / success / complaint / dropout"

    return "\n\n".join(parts)
```

### Алгоритм: build_authors_note

```
function build_authors_note(session):
    now_dt = datetime.now(tz=CLINIC_TZ)
    weekday_ru = ["понедельник","вторник","среда","четверг","пятница","суббота","воскресенье"][now_dt.weekday()]

    lines = [f"[Текущая ситуация: сегодня {weekday_ru}, {now_dt:%d.%m.%Y %H:%M}"]

    # Статус врачей (из кэша Redis или БД)
    doctors = db.get_active_doctors()
    for doc in doctors:
        # Кэш расписания: schedule:doctor:{id}:{date}
        cached = redis.get(f"schedule:doctor:{doc.id}:{now_dt.date()}")
        if not cached:
            cached = calculate_doctor_status(doc, now_dt)
            redis.setex(f"schedule:doctor:{doc.id}:{now_dt.date()}", 300, cached)
        lines.append(f"{doc.name}: {cached}")

    # Особые заметки (акции, праздники) — из таблицы с флагом active=true
    notes = db.get_active_notes(now_dt)
    for n in notes:
        lines.append(n.text)

    return " | ".join(lines) + "]"
```

### Правила валидации
- **history пустая, new session** → используем `character.first_message` как первое сообщение ассистента перед пользователем
- **RAG вернул 0 документов** → rag_context = "" (молчим, не галлюцинируем)
- **Токены истории > бюджет** → обрезаем старые, но минимум 2 последних сообщения всегда должны влезть (иначе ошибка конфигурации)

---

## Модуль: llm.py + providers/

**Назначение:** единый интерфейс вызова LLM с поддержкой нескольких провайдеров.

### Ключевые функции
- `LLMProvider.generate(messages, tools, response_format, config) -> LLMResponse` — абстрактный метод
- `get_provider(config: LLMConfig) -> LLMProvider` — фабрика
- `call_llm(ctx: PipelineContext) -> LLMResponse` — высокоуровневая обёртка

### Алгоритм: call_llm

```
function call_llm(ctx):
    provider = get_provider(ctx.character.llm_config)

    messages = [{"role": "system", "content": ctx.system_prompt}]
    messages.extend(ctx.history)
    messages.append({
        "role": "user",
        "content": ctx.authors_note + "\n\n" + ctx.raw_text
    })

    # Первый вызов
    response = provider.generate(
        messages=messages,
        tools=TOOLS,
        response_format=LLM_RESPONSE_SCHEMA,
        config=ctx.character.llm_config
    )

    # Итеративный tool loop (максимум 3 итерации)
    iteration = 0
    while response.tool_calls and iteration < 3:
        iteration += 1
        # Добавляем assistant-сообщение с tool_calls
        messages.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [tc.to_dict() for tc in response.tool_calls]
        })
        # Выполняем tools
        for call in response.tool_calls:
            result = tools.execute(call, ctx)
            messages.append({
                "role": "tool",
                "tool_call_id": call.call_id,
                "content": json.dumps(result.dict(), ensure_ascii=False)
            })
        # Повторный вызов LLM
        response = provider.generate(messages=messages, tools=TOOLS, response_format=LLM_RESPONSE_SCHEMA, config=ctx.character.llm_config)

    if iteration >= 3:
        log.warning("tool loop limit reached", session_id=ctx.session_id)

    ctx.llm_response = response
    return response
```

### Алгоритм: OpenAIProvider.generate

```
class OpenAIProvider(LLMProvider):
    async def generate(self, messages, tools, response_format, config):
        try:
            resp = await openai.chat.completions.create(
                model=config.model,
                messages=messages,
                tools=tools,
                tool_choice="auto",
                response_format=response_format,
                temperature=config.temperature,
                max_tokens=config.max_tokens,
                timeout=30
            )
        except APITimeoutError:
            raise RetryableError("openai_timeout")
        except RateLimitError as e:
            raise RetryableError("openai_rate_limit", retry_after=e.retry_after or 30)
        except APIError as e:
            raise NonRetryableError(f"openai_api: {e}")

        choice = resp.choices[0]
        # Parse tool_calls
        tool_calls = []
        if choice.message.tool_calls:
            for tc in choice.message.tool_calls:
                tool_calls.append(ToolCall(
                    name=tc.function.name,
                    arguments=json.loads(tc.function.arguments),
                    call_id=tc.id
                ))
            # Когда LLM просит tools — response.parts пустой
            return LLMResponse(parts=[], current_stage="", tool_calls=tool_calls)

        # Parse structured output
        parsed = json.loads(choice.message.content)
        return LLMResponse.model_validate(parsed)
```

### AnthropicProvider / DeepSeekProvider

Аналогично OpenAI, но:
- **Anthropic**: system prompt выносится в отдельный параметр, не в messages
- **DeepSeek**: полностью OpenAI-совместимый, использует тот же клиент с `base_url="https://api.deepseek.com"`

### Retry-стратегия
```
RetryableError → Celery task retries с exponential backoff:
    self.retry(countdown=2**retry_count, max_retries=3)
NonRetryableError → не повторяем, отправляем fallback-сообщение клиенту
```

### Правила валидации
- **Respond_format не поддерживается моделью** → fallback на обычный completion + парсинг JSON из текста
- **tool_call с неизвестным name** → лог ошибки, пропускаем
- **JSON от LLM не валидируется по схеме** → Pydantic ValidationError → retry 1 раз с инструкцией «ответь строго JSON»

---

## Модуль: tools.py

**Назначение:** функции, вызываемые LLM.

### Ключевые функции
- `execute(call: ToolCall, ctx: PipelineContext) -> ToolResult`
- `check_availability(...)`, `book_appointment(...)`, `log_complaint(...)`, `search_knowledge(...)`

### Алгоритм: check_availability

```
function check_availability(doctor_id, date, time):
    # Проверяем что врач активен и в рабочее время
    doctor = db.get_doctor(doctor_id)
    if not doctor or not doctor.active:
        return AvailabilityResult(is_free=False, alternatives=[])

    # Проверяем расписание (JSONB в doctors.schedule)
    weekday = date.strftime("%a").lower()  # "mon"
    work_slots = doctor.schedule.get(weekday, [])
    if not is_time_in_slots(time, work_slots):
        return AvailabilityResult(is_free=False, alternatives=suggest_slots(doctor, date))

    # Проверяем занятость
    existing = db.select_one("""
        SELECT id FROM appointments
        WHERE doctor_id=? AND appointment_date=? AND appointment_time=?
    """, [doctor_id, date, time])

    if existing:
        return AvailabilityResult(is_free=False, alternatives=suggest_slots(doctor, date))

    return AvailabilityResult(is_free=True, doctor_id=doctor_id, date=date, time=time)
```

### Алгоритм: book_appointment

```
function book_appointment(user_id, doctor_id, date, time, duration_min=None):
    doctor = db.get_doctor(doctor_id)
    if not doctor:
        return BookingResult(success=False, error="doctor_not_found")

    duration = duration_min or doctor.consultation_duration_min

    try:
        with db.transaction():
            # Блокировка строки или UNIQUE constraint спасёт от race
            db.execute("""
                INSERT INTO appointments
                (user_id, doctor_id, appointment_date, appointment_time, duration_min, status)
                VALUES (?, ?, ?, ?, ?, 'booked')
                RETURNING id
            """, [user_id, doctor_id, date, time, duration])
            appointment_id = db.last_insert_id
    except IntegrityError:
        return BookingResult(success=False, error="time_taken")

    # Инвалидируем кэш расписания
    redis.delete(f"schedule:doctor:{doctor_id}:{date}")

    return BookingResult(success=True, appointment_id=appointment_id)
```

### Алгоритм: log_complaint

```
function log_complaint(ctx, summary):
    with db.transaction():
        complaint_id = db.execute("""
            INSERT INTO complaints (session_id, user_id, summary)
            VALUES (?, ?, ?) RETURNING id
        """, [ctx.session_id, ctx.user_id, summary])

        db.execute("""
            UPDATE chat_sessions SET bot_status='complaint', current_stage='complaint'
            WHERE id=?
        """, [ctx.session_id])

    redis.setex(f"session:paused:{ctx.session_id}", 3600, "1")
    return ComplaintResult(logged=True, complaint_id=complaint_id)
```

### Алгоритм: search_knowledge

```
function search_knowledge(query, category=None):
    embedding = openai_embed(query, model="text-embedding-3-small")

    sql = """
        SELECT id, title, content, 1 - (embedding <=> $1) AS score
        FROM rag_documents
        {category_filter}
        ORDER BY embedding <=> $1
        LIMIT 3
    """
    params = [embedding]
    category_filter = ""
    if category:
        category_filter = "WHERE category = $2"
        params.append(category)

    rows = db.execute(sql.format(category_filter=category_filter), params)
    docs = [{"title": r.title, "content": r.content, "score": float(r.score)} for r in rows]
    return KnowledgeResult(found=len(docs) > 0, documents=docs)
```

---

## Модуль: humanizer.py

**Назначение:** превратить `LLMResponse.parts[]` в серию Instagram-сообщений с задержками.

### Ключевые функции
- `send_response(ctx: PipelineContext) -> None`
- `calculate_delay(text: str) -> float` — сколько ждать перед отправкой

### Алгоритм: send_response

```
function send_response(ctx):
    parts = ctx.llm_response.parts
    is_last = lambda i: i == len(parts) - 1

    for i, part in enumerate(parts):
        # Индикатор набора
        await instagram.send_sender_action(ctx.ig_user_id, "typing_on")

        # Пауза перед отправкой (зависит от длины)
        delay = calculate_delay(part)
        await asyncio.sleep(delay)

        # Отправка (последний с quick_replies, остальные — текст)
        if is_last(i) and ctx.llm_response.quick_replies:
            await instagram.send_quick_replies(
                ctx.ig_user_id,
                text=part,
                quick_replies=ctx.llm_response.quick_replies
            )
        else:
            await instagram.send_text(ctx.ig_user_id, part)

        # Сохраняем в БД (для истории)
        db.insert_message(
            session_id=ctx.session_id,
            role="assistant",
            content=part
        )
```

### Алгоритм: calculate_delay

```
function calculate_delay(text):
    # Базовая формула: чтение ~30 символов/сек + базовая задержка 1 сек
    base = 1.0
    length_delay = len(text) / 30.0
    # Кэпим в 1..4 секунды, чтобы не затянуть диалог
    return min(4.0, max(1.0, base + length_delay))
```

### Правила валидации
- **parts пустой после tool_loop** → отправляем fallback «Секунду, уточняю»
- **Сбой при отправке отдельной части** → логируем, продолжаем со следующей (не роняем весь ответ)
- **Rate limit от Meta 429** → откладываем через Celery retry `countdown=60`

---

## Модуль: shadow.py

**Назначение:** параллельный прогон shadow-персонажа без отправки клиенту.

### Алгоритм: fork_shadow

```
function fork_shadow(ctx):
    shadow_char = db.select_one("characters", is_shadow=True, is_active=True)
    if not shadow_char:
        return

    # Запускаем Celery-задачу (не блокирует основной поток)
    tasks.run_shadow.apply_async(args=[
        ctx.session_id,
        ctx.raw_text,
        ctx.llm_response.model_dump(),
        ctx.character.id,
        shadow_char.id
    ])
```

### Алгоритм: run_shadow (в Celery-worker)

```
function run_shadow(session_id, user_message, primary_response, primary_char_id, shadow_char_id):
    session = db.get_session(session_id)
    shadow_ctx = PipelineContext(
        session=session,
        raw_text=user_message,
        character=db.load_character(shadow_char_id),
        started_at=now()
    )

    # Повторяем цепочку: context → llm (без отправки клиенту)
    shadow_ctx = context.build_context(shadow_ctx)
    shadow_response = llm.call_llm(shadow_ctx)

    # Записываем для сравнения
    db.insert("shadow_evaluations", {
        "session_id": session_id,
        "user_message": user_message,
        "primary_character_id": primary_char_id,
        "primary_response": primary_response,
        "shadow_character_id": shadow_char_id,
        "shadow_response": shadow_response.model_dump()
    })
```

---

## Модуль: logger.py

```
function log_event(ctx):
    new_stage = ctx.llm_response.current_stage

    # Лог в funnel_events (если стадия поменялась или это важное событие)
    if new_stage != ctx.session.current_stage or new_stage in ("success", "complaint", "dropout"):
        db.insert("funnel_events", {
            "session_id": ctx.session_id,
            "stage": new_stage,
            "metadata": {
                "prev_stage": ctx.session.current_stage,
                "character_id": ctx.character.id
            }
        })

    # Обновляем session
    db.update_session(ctx.session_id, current_stage=new_stage, updated_at=now())
```

---

## Модуль: scheduler.py

### Алгоритм: schedule_followup

```
function schedule_followup(ctx):
    # Нужен ли дожим?
    if ctx.llm_response.current_stage not in ("intent_identified", "time_negotiation", "confirmation"):
        return

    # Отменяем предыдущий дожим (если был)
    old_task_id = ctx.session.metadata.get("followup_task_id")
    if old_task_id:
        celery.control.revoke(old_task_id)

    # Ставим новый (3 часа)
    task = tasks.followup.apply_async(
        args=[ctx.session_id],
        countdown=3 * 60 * 60
    )

    db.update_session_metadata(ctx.session_id, {"followup_task_id": task.id})
```

### Алгоритм: followup (Celery-задача через 3 часа)

```
function followup(session_id):
    session = db.get_session(session_id)

    # Проверки актуальности
    if session.current_stage in ("success", "complaint", "dropout"):
        return  # дожим не нужен
    if session.bot_status != "active":
        return  # админ перехватил

    # Не дожимаем больше одного раза за сессию
    if session.metadata.get("followup_sent"):
        db.update_session(session_id, current_stage="dropout")
        return

    # Формируем «виртуальный» контекст с системной инструкцией дожима
    ctx = PipelineContext(
        session_id=session_id,
        session=session,
        raw_text="[system: клиент не отвечает 3 часа на стадии " + session.current_stage + ". Напиши мягкое напоминание без давления]",
        character=db.load_character(session.character_id),
        started_at=now()
    )

    ctx = context.build_context(ctx)
    ctx.llm_response = llm.call_llm(ctx)
    humanizer.send_response(ctx)

    db.update_session_metadata(session_id, {"followup_sent": True, "followup_sent_at": now().isoformat()})
```

---

## Выходные метрики / статистика

Что считается из таблиц для админ-дашборда (MVP — SQL-запросы, панель на будущее):

| Метрика | Запрос |
|---------|--------|
| Конверсия в запись | `COUNT(stage='success') / COUNT(DISTINCT session_id)` по `funnel_events` |
| Точка отвала | `GROUP BY prev_stage` для `stage='dropout'` |
| Средняя длительность диалога | `AVG(success.timestamp - greeting.timestamp)` |
| Количество жалоб | `COUNT(*) FROM complaints WHERE created_at > NOW() - INTERVAL '7 days'` |
| A/B сравнение характеров | `JOIN characters ON funnel_events.session.character_id GROUP BY character_id` |
| Shadow VS Primary | `SELECT primary_response, shadow_response FROM shadow_evaluations` (ручной просмотр) |
