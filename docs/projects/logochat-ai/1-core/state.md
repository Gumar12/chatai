# Состояние — Жизненный цикл данных

## Где живут данные

| Расположение | Что хранит | Постоянство |
|-------------|-----------|-------------|
| PostgreSQL `users`, `chat_sessions`, `messages`, `appointments`, `funnel_events`, `complaints`, `characters`, `shadow_evaluations`, `rag_documents`, `doctors` | Основное состояние системы | Постоянно |
| PostgreSQL `processed_webhooks` | Fallback дедупликация (если Redis упал) | ~7 дней, чистится cron |
| Redis `dedup:msg:{mid}` | Дедупликация Instagram message_id | 600 сек TTL |
| Redis `debounce:buf:{ig_user_id}` | Буфер сообщений клиента до склейки | 10 сек TTL |
| Redis `debounce:lock:{ig_user_id}` | Маркер «Celery-задача уже стоит» | 10 сек TTL |
| Redis `schedule:doctor:{id}:{date}` | Кэш расписания врача | 300 сек TTL |
| Redis `session:paused:{session_id}` | Быстрая проверка paused без БД | 3600 сек TTL |
| Celery broker (Redis) | Очередь фоновых задач | Эфемерно |
| Google Sheets | Визуальная копия appointments и complaints для админа | Постоянно, синхронизация односторонняя |
| PipelineContext (в памяти) | Объект, текущий через всю цепочку обработки одного сообщения | Эфемерно, на время обработки |

## Поток данных: входящее сообщение клиента

### Call chain — синхронная часть (в рамках HTTP-запроса от Meta)

```
app/webhook.py: verify_webhook(query: VerificationQuery) → PlainTextResponse
    │  GET /webhook — сверяет hub.verify_token с env, возвращает hub.challenge
    ▼
app/webhook.py: handle_message(payload: WebhookPayload, bg: BackgroundTasks) → {"status":"ok"}
    │  POST /webhook — для каждого entry/messaging события → bg.add_task(process_event, event)
    │  Отвечает 200 OK немедленно (Meta реконнектит при >20 сек задержке)
    ▼
app/pipeline/gate.py: process_event(event: MessagingEvent) → None | PipelineContext
    │  Дедуп через Redis (dedup:msg:{mid})
    │  Проверка is_echo/is_deleted → при is_echo ставит bot_status='paused' → возврат None
    │  db_ops.upsert_user(ig_user_id, metadata) → User
    │  db_ops.get_or_create_session(user_id, with_character=True) → SessionState
    │  Если bot_status in ('paused','complaint') → возврат None
    │  Спец-команды /bot on|off в тексте → меняет bot_status → возврат None
    │  Собирает PipelineContext(ig_user_id, ig_message_id, user_id, session_id, session, ...)
    ▼
app/pipeline/debounce.py: enqueue(ctx: PipelineContext) → None
    │  redis.rpush("debounce:buf:{ig_user_id}", raw_text)
    │  redis.expire("debounce:buf:{ig_user_id}", 10)
    │  if not redis.exists("debounce:lock:{ig_user_id}"):
    │      redis.setex("debounce:lock:{ig_user_id}", 10, "1")
    │      tasks.process_debounced.apply_async(args=[ctx.ig_user_id, ctx.session_id], countdown=5)
    ▼
HTTP ответ Meta: 200 OK (основной поток завершён)
```

### Call chain — асинхронная часть (Celery-worker, через 5 сек)

```
tasks/pipeline.py: process_debounced(ig_user_id: str, session_id: int) → None
    │  raw_messages = redis.lrange("debounce:buf:{ig_user_id}", 0, -1)
    │  redis.delete("debounce:buf:{ig_user_id}", "debounce:lock:{ig_user_id}")
    │  raw_text = "\n".join(raw_messages)
    │  ctx = reload_context(session_id, raw_text)
    ▼
app/pipeline/context.py: build_context(ctx: PipelineContext) → PipelineContext
    │  character = db_ops.load_character(ctx.session.character_id) → Character
    │  history_raw = db_ops.get_messages(session_id, limit=20) → list[Message]
    │  tokens_budget = character.llm_config.max_context_tokens - tiktoken.count(system_prompt)
    │  history_trimmed = trim_by_tokens(history_raw, tokens_budget) → list[dict]
    │  if current_stage in ('intent_identified','time_negotiation'):
    │      embedding = openai.embeddings.create(raw_text, "text-embedding-3-small")
    │      rag_docs = rag.search(embedding, limit=3) → list[RagDocument]
    │      ctx.rag_context = format_rag(rag_docs)
    │  ctx.authors_note = build_authors_note(now(), doctors_status) → str
    │  ctx.system_prompt = assemble_prompt(character, ctx.rag_context)
    │  ctx.history = history_trimmed
    ▼
app/pipeline/llm.py: call_llm(ctx: PipelineContext) → LLMResponse
    │  provider = get_provider(character.llm_config) → LLMProvider
    │  messages = [{"role":"system","content":ctx.system_prompt}, *ctx.history,
    │              {"role":"user","content":ctx.authors_note + "\n" + ctx.raw_text}]
    │  raw = provider.generate(messages, tools=TOOLS, response_format=LLM_RESPONSE_SCHEMA)
    │  response = LLMResponse.model_validate(raw)
    │  while response.tool_calls:
    │      tool_results = tools.execute_all(response.tool_calls, ctx) → list[ToolResult]
    │      messages.append(tool_results) → second LLM call
    │      response = LLMResponse.model_validate(provider.generate(messages, ...))
    │  ctx.llm_response = response
    ▼
app/pipeline/tools.py: execute(call: ToolCall, ctx: PipelineContext) → ToolResult
    │  dispatch по call.name:
    │  ├── check_availability(doctor_id, date, time) → AvailabilityResult
    │  │     SELECT id FROM appointments WHERE ... FOR UPDATE NOWAIT
    │  │     redis.setex("schedule:doctor:{id}:{date}", 300, cached)
    │  ├── book_appointment(user_id, doctor_id, date, time, duration) → BookingResult
    │  │     BEGIN; SELECT FOR UPDATE; INSERT; COMMIT
    │  │     При IntegrityError (UNIQUE) → BookingResult(success=False, error="time_taken")
    │  │     При success → UPDATE appointments SET synced_to_sheets=false (Celery подхватит)
    │  ├── log_complaint(summary) → ComplaintResult
    │  │     INSERT INTO complaints; UPDATE chat_sessions SET bot_status='complaint'
    │  │     redis.setex("session:paused:{session_id}", 3600, "1")
    │  └── search_knowledge(query, category) → KnowledgeResult
    │        embedding = openai.embeddings.create(query)
    │        SELECT content FROM rag_documents WHERE category=? ORDER BY embedding <=> $1 LIMIT 3
    ▼
app/pipeline/shadow.py: fork_shadow(ctx: PipelineContext) → None
    │  shadow_char = db_ops.find_character(is_shadow=True)
    │  if shadow_char:
    │      tasks.run_shadow.apply_async(
    │          args=[ctx.session_id, ctx.raw_text, ctx.llm_response.model_dump(), shadow_char.id]
    │      )
    │  # НЕ блокирует, основной поток продолжается
    ▼
app/pipeline/humanizer.py: send_response(ctx: PipelineContext) → None
    │  parts = ctx.llm_response.parts
    │  for i, part in enumerate(parts):
    │      instagram.send_sender_action(ig_user_id, "typing_on")
    │      delay = min(4, max(1, len(part) / 30))  # 1-4 сек по длине
    │      await asyncio.sleep(delay)
    │      if i == len(parts)-1 and ctx.llm_response.quick_replies:
    │          instagram.send_quick_replies(ig_user_id, part, ctx.llm_response.quick_replies)
    │      else:
    │          instagram.send_text(ig_user_id, part)
    │      db_ops.insert_message(session_id, role='assistant', content=part)
    ▼
app/pipeline/logger.py: log_event(ctx: PipelineContext) → None
    │  INSERT INTO funnel_events (session_id, stage, metadata)
    │  UPDATE chat_sessions SET current_stage=?, updated_at=NOW()
    ▼
app/pipeline/scheduler.py: schedule_followup(ctx: PipelineContext) → None
    │  if ctx.llm_response.current_stage in ('intent_identified','time_negotiation','confirmation'):
    │      # Отменить предыдущий дожим (если был)
    │      old_task_id = ctx.session.metadata.get("followup_task_id")
    │      if old_task_id: celery.control.revoke(old_task_id)
    │      # Поставить новый
    │      task = tasks.followup.apply_async(args=[session_id], countdown=3*60*60)
    │      UPDATE chat_sessions SET metadata = metadata || '{"followup_task_id":"..."}'::jsonb
    ▼
КОНЕЦ — клиент получил сообщение(я) в Instagram
```

### Что получает клиент (структура на границе Meta API)

**Трансформация:** `LLMResponse.parts[]` → N отдельных HTTP POST в Meta → клиент видит N сообщений с паузами.

```
Внутренний LLMResponse:
  parts: ["Здравствуйте!", "Вы по поводу постановки звука Р?"]
  quick_replies: [{title:"Да", payload:"yes"}, {title:"Нет", payload:"no"}]

Что реально отправляется клиенту (instagram.send_text → ... → send_quick_replies):
  Сообщение 1: {"recipient":{"id":IGSID}, "message":{"text":"Здравствуйте!"}}
  Сообщение 2: {"recipient":{"id":IGSID}, "message":{
      "text":"Вы по поводу постановки звука Р?",
      "quick_replies":[{"content_type":"text","title":"Да","payload":"yes"}, ...]
  }}
```

## Поток данных: фоновые задачи

### Call chain — дожим через 2-3 часа

```
tasks/followup.py: followup(session_id: int) → None
    │  session = db_ops.get_session(session_id) → SessionState
    │  if session.current_stage in ('success','complaint','dropout'): return  # поздно
    │  if session.bot_status != 'active': return
    │  ctx = build_followup_context(session) → PipelineContext
    │       [система: "Напиши дожимающее сообщение, клиент оборвался на стадии {stage}"]
    ▼
(повтор цепочки) context.py:build_context → llm.py:call_llm → humanizer.py:send_response
    ▼
db_ops.update_session_metadata(session_id, {"followup_sent_at": now()})
```

### Call chain — синхронизация в Google Sheets

```
tasks/sync_sheets.py: sync_appointments() → None  (Celery beat, каждые 5 мин)
    │  rows = SELECT * FROM appointments WHERE synced_to_sheets=false LIMIT 100
    │  for row in rows:
    │      google_sheets.append("appointments_sheet", row.to_dict())
    │  UPDATE appointments SET synced_to_sheets=true WHERE id IN (...)
    ▼
КОНЕЦ — строки видны админу в Google Таблицах
```

### Call chain — shadow evaluation

```
tasks/shadow.py: run_shadow(session_id: int, raw_text: str, primary_response: dict, shadow_character_id: int) → None
    │  shadow_char = db_ops.load_character(shadow_character_id) → Character
    │  ctx = PipelineContext(...) с shadow_char вместо обычного
    ▼
context.py: build_context(ctx)  # с shadow-персонажем
    ▼
llm.py: call_llm(ctx) → LLMResponse
    ▼
db_ops.insert_shadow_evaluation(
    session_id=session_id,
    user_message=raw_text,
    primary_character_id=primary.id,
    primary_response=primary_response,
    shadow_character_id=shadow_char.id,
    shadow_response=ctx.llm_response.model_dump()
)
    ▼
КОНЕЦ — запись в shadow_evaluations, клиенту НЕ отправляется
```

### Call chain — очистка processed_webhooks

```
tasks/cleanup.py: cleanup_old_webhooks() → None  (Celery beat, раз в сутки)
    │  DELETE FROM processed_webhooks WHERE processed_at < NOW() - INTERVAL '7 days'
```

## Трансформации на границах

### История сообщений: БД → контекст LLM

**Трансформация:** `db_ops.get_messages()` → `trim_by_tokens()` → формат OpenAI messages[].

```
Внутренний результат db_ops.get_messages(session_id, limit=20):
  [Message(role='user', content='...', tool_calls=None, created_at=...), ...]

Что реально подаётся в LLM (после trim_by_tokens):
  [{"role": "user", "content": "..."},
   {"role": "assistant", "content": "...", "tool_calls": [...]},
   {"role": "tool", "tool_call_id": "...", "content": "..."}]
```

`tool_calls` и `tool` роли присутствуют только для ассистентских сообщений, где LLM вызвал функцию.

### Webhook → PipelineContext

**Трансформация:** сырой JSON от Meta → валидированный Pydantic → `PipelineContext`.

```
Что приходит от Meta:
  {"object":"instagram","entry":[{"messaging":[{sender,recipient,timestamp,message:{mid,text,...}}]}]}

Что получает pipeline:
  PipelineContext(
      ig_user_id=sender.id,
      ig_message_id=message.mid,
      raw_text=message.text,
      referral=message.referral,
      quick_reply_payload=message.quick_reply.payload if message.quick_reply else None,
      ...
  )
```

### LLMResponse → сообщения в Instagram

**Трансформация:** `LLMResponse.parts[]` → цикл в `humanizer.send_response()` → N отдельных HTTP запросов.

Один `LLMResponse` = 1..5 независимых `POST /me/messages`.
