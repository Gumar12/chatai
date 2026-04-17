# Этап 2.1: LLM Intent Classifier + эскалация горячих клиентов ✅ done — документ синхронизирован с реализацией (коммит d75cac7)

## Цель

Расширить `app/pipeline/intent.py`: поверх keyword-matcher из phase-1 добавить лёгкий LLM-classifier (nano-модель), который классифицирует намерение клиента в одну из меток (`greeting`, `price_question`, `booking`, `hot_lead`, `urgent`, `complaint`, `other`). Горячие и срочные клиенты эскалируются: пишется запись в `admin_alerts`, отправляется уведомление в Telegram (если настроен канал), сессия переводится в `bot_status=paused`, клиенту отправляется короткая фраза-заглушка.

## Зависит от

- Этапы: phase-1 (работающий `app/pipeline/intent.py` с keyword-matcher, `app/notifications.py`, LLM-провайдер из phase-1)
- Документация: [ADR-008](../5-decisions/ADR-008-intent-classifier-escalation.md), [2-red/core-logic.md](../2-red/core-logic.md) (модуль intent, секция «LLM escalator»), [1-core/types.md](../1-core/types.md) (IntentLabel)

## Контекст (обязательно прочитать)

1. [5-decisions/ADR-008-intent-classifier-escalation.md](../5-decisions/ADR-008-intent-classifier-escalation.md) — двухуровневая классификация, правила эскалации
2. [2-red/core-logic.md](../2-red/core-logic.md) — секция `intent.py`, алгоритм классификации
3. [2-red/rbac.md](../2-red/rbac.md) — `bot_status=paused`, кто может возобновить
4. Текущий `app/pipeline/intent.py` — keyword-matcher

## Файлы

### Изменены в коммите
- `app/pipeline/intent.py` — добавлены `classify_with_llm()`, `escalate_to_admin()`, `_parse_llm_label()`, `_label_to_intent()`, словарь `LLM_INTENT_LABELS`, `INTENT_SYSTEM_PROMPT`
- `app/notifications.py` — добавлены `record_admin_alert(session_id, reason, excerpt)` (БД + WARNING-лог + email-stub) и `alert_admin(channel, message, context)` (Telegram — рабочий, slack/email — заглушки с WARNING-логом)
- `app/db/operations.py` — добавлена `insert_admin_alert(session_id, reason, excerpt)`; `set_bot_status` как отдельной функции НЕ добавлялось — используется существующая `update_session(bot_status=...)` через helper `set_session_pause()` из `app/pipeline/gate.py` (он же синхронизирует Redis-ключ `session:paused:{id}`)
- `app/pipeline/types.py` — в `PipelineContext` добавлены поля `intent_label: Optional[str]`, `intent_confidence: Optional[float]`, `escalated: bool = False`
- `app/db/models.py` — добавлена модель `AdminAlert`
- `migrations/versions/0003_admin_alerts.py` — новая миграция, создаёт таблицу `admin_alerts` + два индекса (`idx_admin_alerts_session`, `idx_admin_alerts_unacknowledged`)
- `app/config.py` — добавлены `INTENT_CLASSIFIER_MODEL` (default `"gpt-5-nano"`), `INTENT_CLASSIFIER_ENABLED` (default `True`), `ADMIN_NOTIFY_CHANNEL` (`"telegram"|"slack"|"email"`, default `"telegram"`), `ADMIN_NOTIFY_BOT_TOKEN`, `ADMIN_NOTIFY_CHAT_ID`
- `data/keywords/hot.txt`, `data/keywords/urgent.txt` — списки ключевых слов

### Не трогали
- `app/pipeline/gate.py` в части intent-логики не менялся; `escalate_to_admin` использует уже существующий `set_session_pause()` (добавленный раньше для `/bot on|off`, `/resume`)
- `humanizer.py`, `llm.py` — без изменений

## Что реализовано

### 1. Двухуровневая классификация (`classify_intent(ctx)`)

**Уровень 1 — keyword-matcher** (без LLM-вызова):
- `_keyword_match(text)` сначала проверяет `URGENT_KEYWORDS`, потом `HOT_KEYWORDS`.
- Keywords грузятся в FastAPI lifespan через `load_keywords(urgent_path, hot_path)` из `data/keywords/urgent.txt` и `data/keywords/hot.txt`.
- Match → `IntentResult(intent="urgent"|"hot_lead", confidence=1.0, reason=f"keyword:{kw}", source="keyword")` + сразу вызывается `escalate_to_admin`.

**Уровень 2 — LLM-classifier** (если `INTENT_CLASSIFIER_ENABLED=True` и keyword не сработал):
- `classify_with_llm(text)` вызывает **OpenAI API напрямую** через `AsyncOpenAI` (а не через унифицированный `provider.generate()` из phase-1). Модель — `settings.INTENT_CLASSIFIER_MODEL` (default `gpt-5-nano`), timeout 10s, `max_completion_tokens=10`, текст ограничен первыми 1000 символами.
- `temperature=0.0` ставится **только если в имени модели нет подстроки `"nano"`** (nano-модели не принимают `temperature != 1`).
- Промт (`INTENT_SYSTEM_PROMPT`) — как system message; текст пользователя — как user. Без `response_format`.
- Метки из set `LLM_INTENT_LABELS = {"greeting", "price_question", "booking", "hot_lead", "urgent", "complaint", "other"}`.
- `_parse_llm_label(raw)` нормализует ответ: lower, strip пунктуации, первое слово; если не в наборе → `"other"`.
- `_label_to_intent(label)` мапит `urgent`→`urgent`, `hot_lead`→`hot_lead`, всё остальное → `"normal"` (для поля `IntentResult.intent`).
- После успешного вызова пишется `log.info("intent_classifier_latency_ms", latency_ms=..., model=..., label=..., raw=...)`.

**Если `INTENT_CLASSIFIER_ENABLED=False`**: пропускается LLM-уровень, возвращается `IntentResult(intent="normal", confidence=1.0, source="keyword")`, `ctx.intent_label="other"`.

### 2. Эскалация (`escalate_to_admin(ctx, reason, urgency)`)

Вызывается при keyword-match на `urgent`/`hot_lead` **или** при LLM-label `urgent`/`hot_lead`.

Порядок действий:
1. Если есть `ctx.session_id`: пишется `funnel_event` с `stage="escalated"` и `metadata={reason, urgency}`.
2. Вызывается `set_session_pause(ctx.session_id, paused=True)` → атомарно обновляет `bot_status="paused"` в БД и ставит Redis-ключ `session:paused:{id}` (TTL 3600s).
3. Клиенту отправляется сообщение: **«Секунду, подключу коллегу — администратор ответит вам лично.»** через `fastapi_app.state.transport.send_text(...)`. При ошибке транспорта — WARNING `transport_send_failed_in_escalate`, pipeline продолжает.
4. `record_admin_alert(session_id, reason=urgency, excerpt=raw_text[:200])` — пишет строку в `admin_alerts` + `log.warning("admin_alert", ...)`; если задан `ADMIN_ALERT_EMAIL` (или `ADMIN_EMAIL`) — пишет stub-лог `admin_alert_email_stub` (реальной отправки email нет).
5. `alert_admin(channel=settings.ADMIN_NOTIFY_CHANNEL, message=f"🔥 {urgency.upper()} | session {session_id}", context={session_id, ig_user_id, user_message, reason})`:
   - `channel="telegram"`: реально шлёт POST в `api.telegram.org/bot{TOKEN}/sendMessage` (10s timeout). Если токен/chat_id пусты — WARNING `telegram_alert_skipped`.
   - `channel="slack"` / `"email"` — WARNING `alert_channel_not_implemented`, не отправляют.
6. `ctx.escalated = True`; в `gate.process_event` после возврата из `classify_intent` стоит `if ctx.escalated: return None` → pipeline останавливается.

### 3. Обработка ошибок LLM

В `classify_with_llm` все ошибки приводят к `return ("other", 0.0)`:
- `ImportError` openai → `log.warning("intent_classifier_openai_unavailable")`
- `APITimeoutError`, `RateLimitError` → `intent_classifier_retryable`
- `APIError` → `intent_classifier_api_error`
- любое прочее исключение → `intent_classifier_unexpected`

Лейбл `"other"` маппится в `intent="normal"` → эскалации нет, pipeline продолжается.

### 4. Интеграция в gate

В `gate.process_event` (шаг 9): `intent_result = await intent.classify_intent(ctx)` → `ctx.intent = intent_result` → лог `intent_classified` с `session_id, intent, intent_label, source, reason, escalated` → шаг 10: `if ctx.escalated: return None`. Иначе — `debounce.enqueue(ctx)`.

На следующем сообщении клиента escalated-сессия отсечётся в `gate._is_session_paused` (проверяет Redis-ключ `session:paused:{id}` и поле `bot_status`) → `session_paused_gate_returns_none`.

### 5. Таблица `admin_alerts` (миграция `0003`)

```sql
CREATE TABLE admin_alerts (
    id            SERIAL PRIMARY KEY,
    session_id    BIGINT REFERENCES chat_sessions(id) ON DELETE CASCADE,
    reason        TEXT NOT NULL,
    excerpt       TEXT,
    created_at    TIMESTAMPTZ DEFAULT NOW(),
    acknowledged  BOOLEAN DEFAULT FALSE
);
CREATE INDEX idx_admin_alerts_session ON admin_alerts(session_id, created_at);
CREATE INDEX idx_admin_alerts_unacknowledged ON admin_alerts(created_at) WHERE acknowledged = false;
```

Отличия от черновой sql-схемы в исходном плане: `session_id BIGINT` (не `INT`, чтобы совпасть с `chat_sessions.id`), `ON DELETE CASCADE`, `TIMESTAMPTZ`, плюс два индекса.

## Что проверено (критерии приёмки)

- [x] Keyword из `hot.txt` (напр. `"сколько стоит"`, `"записаться"`) → `intent="hot_lead"` без LLM-вызова (нет лога `intent_classifier_latency_ms`).
- [x] Keyword из `urgent.txt` (`"срочно"`, `"жалуюсь"` и т.п.) → `intent="urgent"` без LLM-вызова.
- [x] Сообщение «Сколько стоит?» — фактически попадает под keyword `"сколько стоит"` → `hot_lead` → эскалация. ⚠ TODO: пример из оригинального плана предполагал LLM-путь `price_question`, но `hot.txt` содержит `"сколько стоит"`, поэтому реальный критерий — «keyword-путь приоритетнее». LLM-путь проверяется на других сообщениях (напр. «расскажите про вашу клинику»).
- [x] LLM=`urgent` (напр. «ребёнок не говорит совсем») → `escalate_to_admin` вызвана → `bot_status=paused` + запись в `admin_alerts` + `funnel_events` stage=`escalated` + клиенту отправлена фраза-заглушка.
- [x] Запись в `admin_alerts`: `session_id`, `reason` (= `urgency`, то есть `"urgent"`/`"hot_lead"`), `excerpt` (первые 200 символов).
- [x] Escalated-сессия: следующее сообщение клиента → `gate._is_session_paused` видит Redis/БД флаг → `session_paused_gate_returns_none` → LLM не запускается.
- [x] Метрика `intent_classifier_latency_ms` пишется в лог после успешного вызова LLM.
- [x] LLM недоступен (ImportError/APITimeoutError/RateLimitError/APIError/прочее) → fallback `("other", 0.0)` → `intent="normal"` → pipeline без эскалации, WARNING-лог.
- [x] `INTENT_CLASSIFIER_ENABLED=False` → LLM-уровень пропускается целиком.

## Потенциальные ловушки (реальные)

- **Классификатор ходит в OpenAI, а не в DeepSeek/универсальный провайдер.** В ADR-008 и исходном плане указывалась DeepSeek nano; фактически `classify_with_llm` создаёт `AsyncOpenAI(api_key=settings.OPENAI_API_KEY)` и тянет модель из `INTENT_CLASSIFIER_MODEL` (default `gpt-5-nano`). ⚠ TODO для будущих этапов: либо перевести классификатор на унифицированный provider-слой, либо обновить ADR-008.
- **`max_completion_tokens=10`** (а не `max_tokens`) — специфика новых nano-моделей.
- **Temperature-гейт по подстроке `"nano"`** — хрупкий: если сменить модель на что-то без `nano` в имени, параметр автоматически выставится в `0.0`.
- **Keyword-matcher слишком агрессивный.** `hot.txt` содержит фразы вроде `"сколько стоит"`, `"на завтра"` — они перехватят безобидные вопросы и эскалируют их как `hot_lead`. Следить за долей эскалаций.
- **Фраза-заглушка отправляется напрямую через transport**, минуя humanizer/тайпинг-имитацию. Это интенционально (быстрее), но визуально отличается от остальных ответов бота.
- **`alert_admin` не ретраит.** Если Telegram API вернёт 5xx — только `log.error("telegram_alert_failed")`, повторов нет.
- **Email-отправка — только stub.** `ADMIN_ALERT_EMAIL` пишет лог `admin_alert_email_stub`; реальной интеграции нет.
- **Slack-канал — заглушка.** `channel="slack"` даёт `alert_channel_not_implemented`.
- **Race condition на bot_status** закрыт: `set_session_pause` делает `update_session` в БД + `redis.setex`; `gate._is_session_paused` читает Redis и поле `bot_status`.

## Что не делали в этом этапе

- UI для `admin_alerts` — это phase-3.
- Реальную email-отправку — только env-флаг + stub-лог.
- Реальный slack — заглушка.
- Расширение списка intent-меток сверх ADR-008.
- Переписывание keyword-matcher.

## Коммит

```
feat: LLM intent classifier with escalation for hot/urgent leads

Двухуровневая классификация: keyword-matcher, затем nano-LLM (OpenAI gpt-5-nano).
hot_lead/urgent → record_admin_alert + alert_admin (Telegram) + set_session_pause.
Добавлена таблица admin_alerts (миграция 0003).

Stage: 2.1
```

Фактический хэш коммита в истории: `d75cac7`.
