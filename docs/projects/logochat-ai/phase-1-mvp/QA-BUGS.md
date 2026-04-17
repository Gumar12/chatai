# Phase-1 MVP — Найденные баги при ручном QA

> Собраны при прогоне через Telegram-транспорт 2026-04-17. Фиксим отдельными `fix:` коммитами после завершения QA.

## Статусы (итог stage 1.13)

| # | Приор | Коммит | Статус |
|---|---|---|---|
| BUG-001 | P0 | `4862ec4` | ✅ closed |
| BUG-002 | P1 | `aa49c51` | ✅ closed |
| BUG-003 | P1 | `85e5850` | ✅ closed |
| BUG-004 | P2 | `d884dec` | ✅ closed |
| BUG-005 | P2 | `381fb64` | ✅ closed (prompt) |
| BUG-006 | P2 | `381fb64` | ✅ closed (prompt; gate pre-filter отложен в phase-2) |
| BUG-007 | P2 | pending | 🔧 fixing — бот не уважает отказ клиента (найдено в live-QA после stage-1.13) |
| BUG-008 | P1 | pending | 🔎 pending — `book_appointment` возвращает success=True, но `appointments` пустой |
| OBS-001 | P3 | — | 🔎 pending — проверить после живого прогона TASK-1 |
| OBS-002 | P3 | — | 🔎 pending — проверить после живого прогона TASK-1 |

---

## Пост-QA находки (найдены уже в процессе stage-1.13)

### BUG-007: Бот игнорирует отказ клиента, предлагает альтернативу

**Симптом:** На «Нет» / «Нетэ» в ответ на «Хотите записаться?» бот предлагает другого врача вместо принятия отказа.

**Причина:** `character.description` содержит push-sales установку «Твоя задача — помочь клиенту записаться», и `post_history_instructions` не балансировал это правилом уважения отказа.

**Фикс:** правило #7 в `post_history_instructions` — при отказе не предлагать альтернативу, переводить в `dropout`.

**Файлы:** `data/characters/empathic_v1.yaml` + UPDATE в БД (seed-скрипт не перезаписывает существующие).

---

### BUG-008: `book_appointment` возвращает success, но запись в БД не появляется

**Симптом:** В логах `tool_executed tool_name=book_appointment success=True`, но `SELECT COUNT(*) FROM appointments` = 0.

**Статус:** требует диагностики — возможно транзакция коммитится, но `appointment.id` возвращается без реальной записи, либо целевая таблица другая. Отложен в следующий коммит.

---

## P0 — Критичные

### BUG-001: Tools не вызываются → LLM галлюцинирует данные клиники

**Симптом:** В логах worker нет ни одного `tool_call`. LLM сам придумывает слоты, врачей, адрес, а на цены отвечает «нет информации».

**Примеры галлюцинаций из прогона:**
- «сегодня до 14:00 и завтра с 10:00» — выдуманные слоты
- «Анна Петровна» — выдуманный врач
- «улица Примерная, 15» — выдуманный адрес
- Цены отсутствуют, хотя есть tool `search_knowledge`

**Где копать:**
- `app/pipeline/llm.py` (в `git status` как изменённый — подозреваемый №1)
- `app/pipeline/providers/openai.py` — передаются ли `tools=[...]` в запрос
- `app/pipeline/tools.py` — `TOOL_DISPATCH` определён, но `execute()` не зовётся

**Как повторить:** любой вопрос про слоты/цену/адрес.

**Уточнение (после 2-го прохода):** имена врачей («Иванова Анна Петровна», «Смирнов Олег Викторович») попадают в LLM через системный промпт напрямую из `doctors` — поэтому кажутся реальными. Но занятость слотов никак не проверяется: `check_availability` не зовётся, `appointments` не опрашивается. «Сегодня до 14:00» — это `doctors.schedule`, а не реальная свободность.

---

## P1 — Важные

### BUG-002: `humanizer_typing_failed: 'Event loop is closed'` на КАЖДОМ сообщении

**Симптом:** Typing indicator в Telegram не показывается. В логах на каждый ответ:
```
warning humanizer_typing_failed error='Event loop is closed' session_id=8
```

**Причина (гипотеза):** Celery prefork pool создаёт новый процесс, а `httpx.AsyncClient` в `TelegramTransport` был инициализирован в main event loop, который закрыт в форке. Нужен либо свой loop в worker, либо пересоздание клиента per-task.

**Где копать:** `app/pipeline/humanizer.py` (typing call), `app/messenger/telegram.py` (httpx client lifetime).

---

### BUG-003: Telegram API 400 «message text is empty»

**Симптом:** После «Сколько стоит?» LLM вернул:
```json
"parts": ["К сожалению...", "Записываю вас...", ""]
```
Бот попытался отправить пустую третью часть → Telegram вернул 400.

**Лог:**
```
error telegram_api_error method=sendMessage
  response={'ok': False, 'error_code': 400, 'description': 'Bad Request: message text is empty'}
```

**Фикс:** фильтровать `parts` — убирать пустые и whitespace-only строки перед отправкой. Место — где парсятся `parts` после LLM-ответа (скорее всего `app/pipeline/humanizer.py` или `app/pipeline/llm.py`).

---

## P2 — Средние

### BUG-004: Нет механизма возврата сессии из паузы после эскалации

**Симптом:** После `intent=urgent` сессия уходит в `session_paused_gate_returns_none`. Все последующие сообщения игнорируются. Admin release не реализован / не задокументирован в рамках phase-1.

**Ожидание:** либо команда `/resume` от админа, либо TTL паузы, либо ручной UPDATE в БД. Нужно уточнить по спеке — это бэклог или in-scope.

**Обход для QA (нужны ОБА шага — пауза дублируется в Redis):**
```sql
UPDATE chat_sessions SET bot_status='active' WHERE id = <session_id>;
```
```bash
docker compose exec redis redis-cli DEL "session:paused:<session_id>"
```

**Дополнение:** `gate._is_session_paused()` сначала читает БД, потом проверяет Redis-ключ `session:paused:{id}` с TTL=3600. При эскалации оба пишутся, но admin-release должен чистить оба. В коде есть `/bot on`/`/bot off` (gate.py:119) — но только для админов из `ADMIN_IG_IDS`, а `ADMIN_IG_IDS` в `.env` пустой → команды недоступны никому.

---

### BUG-005: Нет humanizer variance между повторами

**Симптом:** На «ваыоларлыоуа», ❤️, «фалооларфола» бот трижды подряд вернул дословно одинаковое: «Завтра в 10:00 свободна Анна Петровна. Записываю?». Второй и третий ответы — 1-в-1 копия первого.

**Ожидание:** humanizer должен перефразировать/варьировать ответ при повторах.

**Где копать:** `app/pipeline/humanizer.py` — paraphrase-механизм, если он задуман.

---

### BUG-006: LLM игнорирует невалидный ввод, держит старый контекст

**Симптом:** На бессмысленные строки («ваыоларлыоуа», «фалооларфола») и одиночное эмодзи (❤️) бот **не переспрашивает**, а продолжает диалог из предыдущего состояния (предлагает слот/врача).

**Ожидание:** «Не совсем понял, уточните?» или аналог.

**Где копать:** системный промпт LLM + пре-валидация текста в gate (фильтр мусора до отправки в LLM).

---

## P3 — Мелкие / наблюдения

### OBS-001: `has_parsed=False` в openai_response_debug

В каждом логе `openai_response_debug` видим `has_parsed=False`. Возможно structured output (Pydantic через `response_format`) не применяется — парсится вручную из текста. Проверить нужен ли `beta.chat.completions.parse` или `response_format={"type": "json_schema", ...}`.

### OBS-002: stage transitions "intent_identified → intent_identified"

Несколько раз видно `from_stage=intent_identified to_stage=intent_identified` — переход сам в себя. Возможно индикатор бага в state machine, возможно норма (no-op транзишн). Проверить логику в `app/pipeline/context.py`.
