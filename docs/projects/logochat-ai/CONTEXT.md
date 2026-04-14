# LogoChat AI — ИИ-консультант для логопедической клиники

## Цель

ИИ-консультант в Instagram Direct, который общается с клиентами логопедической клиники: выявляет потребность, записывает на приём к врачу, управляет расписанием. Должен вести себя как живой человек — с паузами между сообщениями, наводящими вопросами, без давления.

## Ключевые требования (из брейнсторма 14.04.2026)

### MVP (приоритет)
1. **Ответ клиентам в Instagram** — бот в DM, понимает контекст (откуда пришёл клиент — таргет, органика), ведёт к записи
2. **База данных расписания** — интеграция с Google Таблицами как основной источник; бот читает занятость врачей, предлагает свободные слоты
3. **Карточки (quick replies)** — интерактивные кнопки в Instagram для выбора времени и услуг

### На будущее (заложить архитектурно)
4. **Панель управления оператора** — отдельный веб-интерфейс: мониторинг всех диалогов, кнопка вкл/выкл ИИ, возможность перехватить чат
5. **Обработка негатива** — скрипт: мягко вытянуть проблему, записать в лог для владельца, не вступать в конфликт
6. **Стоп-фраза / детекция оператора** — когда админ сам в чате, бот замирает на этом клиенте

### Архитектурные идеи (из брейнсторма 3, 14.04.2026)
7. **Redis-очередь** — для записи в БД без дублирования; не писать напрямую, а через очередь
8. **Логирование воронки** — каждый этап (отклик → выбор времени → уход) логируется отдельно, чтобы видеть, где теряем клиентов
9. **RAG (PGVector)** — вынести прайс-листы, биографии врачей, FAQ из системного промта в векторную БД; снимает ограничение памяти контекста
10. **Фоновые триггеры (дожим)** — бот автономно возвращает клиента в воронку через 2–3 часа, если диалог оборвался на этапе подтверждения
11. **A/B тестирование промтов** — системные инструкции хранятся в БД (не в коде); параллельный запуск разных скриптов продаж, математическое сравнение конверсии
12. **Умная маршрутизация** — легковесовый классификатор намерений до основного агента; «горячие» клиенты мгновенно эскалируются на живого администратора
13. **Теневой режим (shadow deploy)** — параллельный прогон новой версии промта на реальном трафике без отправки ответов; ответы логируются для сравнения с боевой моделью
14. **Whisper API** — конвертация аудиосообщений в текст на бэкенде (отложено, MVP только текст)

## Сценарии (из надиктовки)

### Сценарий: запись на приём
```
Клиент: «Здравствуйте»
Бот (3-4 сек пауза): «Здравствуйте!»
Бот (3-4 сек): «Вы хотели записаться на консультацию?»
  → Клиент называет время → проверка расписания → подтверждение / альтернатива
  → Клиент пришёл по другой причине → наводящий вопрос «Что вас беспокоит?»
```

### Сценарий: время занято
```
Клиент: «Мне удобно в 3 часа завтра»
Бот: проверяет → врач занят → предлагает раньше/позже
  → Клиент отказывается → расширяет диапазон (с 10 до 12)
  → Клиент: «11:20» → подтверждение
```

### Сценарий: негатив
```
Клиент ругается → бот мягко: «Если вас что-то тревожит, я готов выслушать»
  → вытягивает проблему → записывает в лог → «Мы это рассмотрим»
```

## Стек технологий (из сессии с Gemini, 14.04.2026)

| Слой | Технология | Примечание |
|------|-----------|------------|
| Бэкенд | Python (FastAPI) | async, WebSocket-ready для будущей панели |
| LLM (default) | GPT-5-nano ($0.05/$0.4 per 1M) / GPT-5.4-nano ($0.2/$1.25, 400K контекст) | Дешевле всего, Tool Use, Structured Output. GPT-4o-mini как fallback если 5-nano не справится с русским |
| LLM (альт.) | Claude Haiku 4.5 / DeepSeek | для shadow-тестов и A/B |
| Мессенджер | Meta Graph API (Instagram Messaging API) | webhook'и, Quick Replies, Generic Templates |
| БД (основная) | PostgreSQL / SQLite | таблицы: users, chat_sessions, appointments, funnel_events |
| БД (визуальная) | Google Sheets | односторонняя выгрузка из основной БД для клиента |
| Очередь / кэш | Redis | дедупликация message_id (TTL 10 мин), защита от race conditions |
| Векторная БД | PGVector | RAG: прайсы, врачи, FAQ — вне системного промта |
| Фоновые задачи | Celery / n8n | дожим (2-3 ч), синхронизация с Google Sheets |
| Туннель (dev) | ngrok | локальное тестирование webhook'ов |

## Архитектура MVP (4 узла)

### 1. Шлюз связи (FastAPI + Meta API)
- `GET /webhook` — верификация Meta
- `POST /webhook` — приём сообщений
- **Debounce** 3-5 сек — накопление сообщений перед отправкой в LLM
- **is_echo** перехват — если админ ответил вручную → `bot_status = paused`
- **Humanization** — `asyncio.sleep(3)` + `typing_on` между частями ответа

### 2. Управление состоянием (State Machine)
Таблица `chat_sessions`, колонка `bot_status`:
- `active` — бот работает
- `paused` — админ перехватил (через is_echo или `/bot off`)
- `complaint` — жалоба, бот замер, ждёт админа

Переключение для MVP:
- Автоматическое: `is_echo: true` → `paused`
- Ручное: секретная команда `/bot on` / `/bot off` в чате

### 3. Вычислительное ядро (LLM + Tools)
- Контекст: `[system_prompt] + db_history[-6:]` (3 пары реплик)
- Tool Calling: `check_availability()`, `book_appointment()`, `cancel_appointment()`, `log_complaint()`
- LLM возвращает JSON с текстом + кнопками для Quick Replies
- `log_complaint()` → `bot_status = complaint` + запись в Google Sheets «Жалобы»

### 4. Синхронизация данных
- БД → Google Sheets: бронирования + жалобы (односторонняя выгрузка)
- Сервисный аккаунт Google Cloud для доступа к таблицам

## Логирование воронки
Таблица `funnel_events`:
- Этапы: `greeting` → `intent_identified` → `time_negotiation` → `success` / `complaint` / `dropout`
- LLM классифицирует `current_stage` при каждом вызове Tool

## Схема БД (предварительная)

```
users (id, ig_user_id, name, created_at)
chat_sessions (id, user_id, bot_status, current_stage, created_at, updated_at)
appointments (id, user_id, doctor_id, date, time, duration, status, UNIQUE(doctor_id, date, time))
funnel_events (id, session_id, stage, timestamp, metadata)
complaints (id, session_id, summary, resolved, created_at)
```

## План запуска (первый день)

1. Регистрация в Meta for Developers → создать Business App → привязать Instagram → получить Page Access Token
2. FastAPI: два эндпоинта (GET верификация + POST приём webhook'ов)
3. ngrok → публичный URL → указать в Meta Developer Portal
4. Проверить: сообщение в Instagram DM → print() в консоли

## Открытые вопросы

- [ ] Какой LLM оптимален по цене/качеству для диалогов на русском?
- [ ] Instagram API — лимиты на сообщения, требования к бизнес-аккаунту
- [ ] Google Sheets vs чистая БД — нужен ли Google Sheets вообще, или достаточно панели?
- [ ] Длительность консультаций — фиксированная или настраиваемая по врачам?
- [ ] n8n vs чистый код — что делегировать в n8n?

## Архитектура процессов

```
┌───────────────────────────────────────────────────────────┐
│  Instagram клиент                                         │
│  (DM в бизнес-аккаунт клиники)                            │
└──────────────────────────┬────────────────────────────────┘
                           │ webhook (POST JSON)
                           ▼
┌───────────────────────────────────────────────────────────┐
│  FastAPI (app/webhook.py) — главный вход                  │
│  • GET /webhook  — верификация Meta                       │
│  • POST /webhook — приём событий, BackgroundTasks         │
│  • Отвечает 200 OK немедленно (<20 сек требование Meta)   │
└──────────────────────────┬────────────────────────────────┘
                           │ PipelineContext
                           ▼
┌───────────────────────────────────────────────────────────┐
│  Pipeline (app/pipeline/)                                 │
│  gate → debounce(Redis+Celery 5с) → context(RAG+история)  │
│       → llm(с Tools) → shadow(в фон) → humanizer(отправка)│
│       → logger → scheduler(дожим 3ч)                      │
└──────┬──────────────────────┬───────────────────┬─────────┘
       │ SQL                  │ векторный поиск   │ кэш/очередь
       ▼                      ▼                   ▼
┌──────────────┐     ┌─────────────────┐    ┌─────────────┐
│ PostgreSQL   │     │ PostgreSQL +    │    │ Redis       │
│ (основная)   │     │ PGVector        │    │ (dedup,     │
│ users,       │     │ rag_documents   │    │  debounce,  │
│ sessions,    │     │ (врачи, FAQ,    │    │  cache)     │
│ appointments │     │  прайсы)        │    │             │
└──────┬───────┘     └─────────────────┘    └──────┬──────┘
       │ Celery beat (5 мин)                       │ broker
       │                                           ▼
       │                              ┌──────────────────────┐
       │                              │ Celery worker        │
       │                              │ • дожим через 3ч     │
       │                              │ • shadow eval        │
       │                              │ • sync to Sheets     │
       │                              │ • cleanup webhooks   │
       │                              └──────┬───────────────┘
       │                                     │
       ▼                                     ▼
┌──────────────────┐                ┌──────────────────┐
│ Google Sheets    │                │ Instagram Send   │
│ (визуализация    │                │ API (POST в Meta)│
│  для админа)     │                │ typing_on + text │
└──────────────────┘                └──────────────────┘
```

## Карта зон

### 1-core/ — Фундамент данных
- [schema.md](1-core/schema.md) — PostgreSQL таблицы (users, chat_sessions, messages, appointments, characters, funnel_events, complaints, shadow_evaluations, rag_documents) + Redis-структуры (dedup, debounce, cache) + защита от race conditions
- [types.md](1-core/types.md) — Pydantic-модели webhook Meta, Send API форматы, PipelineContext, Character, LLMResponse с JSON Schema, Tools definitions, LLMProvider абстракция, Author's Note
- [state.md](1-core/state.md) — жизненный цикл данных + call chains (webhook → pipeline, фоновые задачи) с именами функций, трансформации на границах

### 2-red/ — Безопасность и ядро логики
- [core-logic.md](2-red/core-logic.md) — все модули pipeline с сигнатурами и алгоритмами в псевдокоде: gate, debounce, context, llm+providers, tools, humanizer, shadow, logger, scheduler
- [rbac.md](2-red/rbac.md) — верификация Meta webhook (X-Hub-Signature-256, verify_token), хранение секретов, PII-политика, admin-команды, rate limits

### 3-yellow/ — Интеграции
- [integrations.md](3-yellow/integrations.md) — Meta Graph API, OpenAI, Anthropic, DeepSeek, Google Sheets, Redis, PGVector: endpoints, auth, ошибки, retry-стратегии, таймауты

### 4-green/ — Сборка и наблюдаемость
- [cicd.md](4-green/cicd.md) — docker-compose (FastAPI + Postgres/pgvector + Redis + Celery worker/beat + ngrok), Dockerfile, Alembic миграции, env-переменные, seed-скрипты, продакшен-деплой
- [monitoring.md](4-green/monitoring.md) — structlog + именованные логгеры, уровни, audit-лог, health/readiness, таймауты/TTL, SQL-запросы для дашбордов

### 5-decisions/ — Архитектурные решения (ADR)
- [ADR-001-llm-provider-abstraction.md](5-decisions/ADR-001-llm-provider-abstraction.md) — абстракция LLM-провайдеров (OpenAI/Anthropic/DeepSeek) через общий интерфейс
- [ADR-002-debounce-via-redis-celery.md](5-decisions/ADR-002-debounce-via-redis-celery.md) — склейка сообщений через Redis NX-lock + Celery countdown
- [ADR-003-characters-not-prompts.md](5-decisions/ADR-003-characters-not-prompts.md) — структурированные персонажи вместо плоских промтов
- [ADR-004-pgvector-rag.md](5-decisions/ADR-004-pgvector-rag.md) — RAG в PGVector (одна БД с основными данными), HNSW индекс
- [ADR-005-structured-output.md](5-decisions/ADR-005-structured-output.md) — строгий JSON-ответ LLM через Structured Output + Pydantic валидация
- [ADR-006-sillytavern-character-pattern.md](5-decisions/ADR-006-sillytavern-character-pattern.md) — что взяли и не взяли из SillyTavern (Character Card + Author's Note)
- [ADR-007-shadow-mode.md](5-decisions/ADR-007-shadow-mode.md) — безопасное тестирование новых характеров на живом трафике
- [ADR-008-intent-classifier-escalation.md](5-decisions/ADR-008-intent-classifier-escalation.md) — двухуровневый intent classifier (keyword + nano LLM) + эскалация горячих/срочных клиентов на живого администратора

### Справка
- [glossary.md](glossary.md) — терминология: предметная область (логопедия, воронка), проектные понятия (Character, Pipeline, Humanizer), Meta API (IGSID, webhook), LLM (token, tool loop, RAG)

## План реализации

### [phase-0-foundation/](phase-0-foundation/README.md) — Фундамент
Docker + БД с миграциями + FastAPI скелет + модели SQLAlchemy + Redis + Celery + seed-скрипты. После фазы проект запускается, но не содержит бизнес-логики.
- 0.1 skeleton → 0.2 database → 0.3 fastapi-skeleton → 0.4 models-clients → 0.5 seed-scripts → 0.6 verification

### [phase-1-mvp/](phase-1-mvp/README.md) — MVP Pipeline
Минимальный работающий пайплайн: webhook → gate → intent → debounce → context → llm → tools → humanizer → отправка в Instagram.
- 1.1 webhook+instagram → 1.2 db-operations → 1.3 gate+intent+debounce → 1.4 context+rag → 1.5 llm+providers → 1.6 tools → 1.7 humanizer+logger+scheduler → 1.8 celery-tasks → 1.9 integration

### phase-2-* *(TBD)*
Расширения: shadow evaluations, A/B метрики, Google Sheets sync, admin panel.

## Структура проекта (планируемая)

```
logochat-ai/
├── app/
│   ├── main.py                  — FastAPI app, lifespan, startup/shutdown
│   ├── webhook.py               — GET верификация + POST приём от Meta
│   ├── config.py                — env-переменные, настройки
│   ├── pipeline/                — pipeline обработки одного сообщения
│   │   ├── gate.py              — дедуп, bot_status, is_echo, /bot commands
│   │   ├── debounce.py          — Redis буфер + отложенный Celery launch
│   │   ├── context.py           — сборка: character + history + RAG + Author's Note
│   │   ├── llm.py               — call_llm(), абстракция провайдеров
│   │   ├── providers/           — реализации LLMProvider
│   │   │   ├── openai.py
│   │   │   ├── anthropic.py
│   │   │   └── deepseek.py
│   │   ├── tools.py             — check_availability, book_appointment, log_complaint, search_knowledge
│   │   ├── shadow.py            — fork запроса на shadow-персонажа
│   │   ├── humanizer.py         — typing_on + sleep + разбивка на отправки
│   │   ├── logger.py            — funnel_events, обновление current_stage
│   │   └── scheduler.py         — дожим через Celery countdown
│   ├── instagram.py             — обёртка Meta Graph API (send_text, send_quick_replies, send_sender_action)
│   ├── db/
│   │   ├── models.py            — SQLAlchemy модели (соответствуют schema.md)
│   │   ├── session.py           — PostgreSQL engine, async sessions
│   │   ├── operations.py        — db_ops: upsert_user, get_or_create_session, load_character, ...
│   │   └── rag.py               — PGVector: embed, search, загрузка документов
│   └── tasks/                   — Celery задачи
│       ├── celery_app.py        — Celery config (Redis broker, beat schedule)
│       ├── pipeline.py          — process_debounced (основной входной worker)
│       ├── followup.py          — дожим через 3 часа
│       ├── shadow.py            — run_shadow
│       ├── sync_sheets.py       — выгрузка в Google Sheets
│       └── cleanup.py           — очистка processed_webhooks
├── migrations/                  — Alembic
│   └── versions/
├── docker-compose.yml           — FastAPI + PostgreSQL(pgvector) + Redis + Celery worker + beat
├── Dockerfile
├── requirements.txt
├── .env.example
└── README.md
```

## Ограничения

- **Только Instagram Business/Creator аккаунт** — Meta Messaging API недоступен для личных
- **Webhook отвечать <20 сек** — Meta реконнектит при задержке, поэтому BackgroundTasks + Celery
- **Quick Replies** — максимум 13 кнопок, title ≤ 20 символов, payload ≤ 1000
- **Generic Templates** — максимум 10 карточек в карусели
- **Python 3.11+** — для совместимости с async-стеком, typing, PGVector-клиентом
- **PostgreSQL 16+** — для HNSW индекса PGVector, стабильного JSONB, `SELECT ... FOR UPDATE NOWAIT`
- **Rate limits Meta** — 200 сообщений в минуту на приложение (достаточно для старта)
- **MVP только текст** — аудио/картинки обрабатываются как `is_unsupported`, Whisper отложен

## Текущий статус

**Версия:** 0.0.1 (фаза 0 завершена)
**Код:** фундамент готов — Docker, миграции, FastAPI скелет, SQLAlchemy модели, Redis, Celery, seed-скрипты
**Документация:** все обязательные зоны заполнены — CONTEXT.md + 1-core (schema, types, state) + 2-red (core-logic, rbac) + 3-yellow (integrations) + 4-green (cicd, monitoring) + 5-decisions (8 ADR) + glossary. Frontend зона (3-yellow/frontend.md) не создана — MVP без UI, панель оператора отложена
**Следующий шаг:** phase-1-mvp — webhook приёмник, pipeline обработки сообщений, интеграция с Instagram

## Источники

- [[wiki/raw-thoughts/2026-04-14-logochat-ai-поток-мыслей]] — дословная надиктовка с первоначальным видением
- [[raw/2026-04-14-logochat-ai-brainstorm-1]] — запись 1: описание проекта
- [[raw/2026-04-14-logochat-ai-brainstorm-2]] — запись 2: управление ботом
- [[raw/2026-04-14-logochat-ai-brainstorm-3]] — запись 3: реакция на архитектурные предложения (Redis, RAG, A/B, shadow deploy)
- [[raw/2026-04-14-logochat-ai-gemini-session]] — полная сессия с Gemini: структурирование MVP, архитектура, план действий
