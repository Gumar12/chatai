# Фаза 1: MVP — Минимальный работающий пайплайн

## Цель

Полный цикл обработки сообщения: клиент пишет в Instagram DM → бот отвечает с паузами, записывает на приём, логирует воронку. После этой фазы продукт можно тестировать на реальных клиентах через ngrok.

## Границы

**В скоупе:**
- Webhook-приёмник (GET верификация + POST обработка) с HMAC-подписью
- Instagram API клиент (send_text, send_quick_replies, send_sender_action)
- DB operations (upsert_user, get_or_create_session, load_character, get_messages, insert_message, appointments CRUD, funnel_events)
- Pipeline: gate → intent (keyword-only) → debounce → context → llm → tools → humanizer → logger → scheduler
- LLM-провайдер OpenAI (основной) + абстракция для будущих
- Tools: check_availability, book_appointment, log_complaint, search_knowledge
- RAG-поиск (PGVector cosine similarity)
- Celery-задачи: process_debounced, followup, run_shadow (stub), sync_sheets (stub)
- Admin-команды /bot on|off, is_echo → paused

**Вне скоупа (phase-2):**
- Anthropic / DeepSeek провайдеры (только заглушки)
- Shadow evaluations (полная реализация)
- Google Sheets sync (полная реализация)
- LLM-классификатор intent (только keyword-matcher в phase-1)
- Панель оператора
- Whisper / аудио

## Этапы

| # | Этап | Зависит от | Время | Статус |
|---|------|-----------|-------|--------|
| 1.1 | [webhook + instagram — приём и отправка сообщений](stage-1.1-webhook-instagram.md) | phase-0 | M | ⏸ pending |
| 1.2 | [db-operations — CRUD-слой для pipeline](stage-1.2-db-operations.md) | phase-0 | M | ⏸ pending |
| 1.3 | [gate + intent + debounce — входная часть pipeline](stage-1.3-gate-intent-debounce.md) | 1.1, 1.2 | L | ⏸ pending |
| 1.4 | [context + rag — сборка контекста для LLM](stage-1.4-context-rag.md) | 1.2 | M | ✅ done |
| 1.5 | [llm + providers — вызов LLM с tool loop](stage-1.5-llm-providers.md) | 1.4 | M | ✅ done |
| 1.6 | [tools — check_availability, book_appointment, log_complaint, search_knowledge](stage-1.6-tools.md) | 1.2, 1.5 | M | ✅ done |
| 1.7 | [humanizer + logger + scheduler — отправка, логирование, дожим](stage-1.7-humanizer-logger-scheduler.md) | 1.1, 1.5, 1.6 | M | ✅ done |
| 1.8 | [celery-tasks — process_debounced, followup, stubs](stage-1.8-celery-tasks.md) | 1.3, 1.7 | M | ✅ done |
| 1.9 | [integration — сквозной тест через ngrok](stage-1.9-integration.md) | 1.8 | M | ⏸ pending |
| 1.10 | [transport abstraction — абстракция мессенджер-транспорта](stage-1.10-transport-abstraction.md) | 1.1–1.9 | M | ⏸ pending |
| 1.11 | [telegram transport — адаптер для тестирования pipeline](stage-1.11-telegram-transport.md) | 1.10 | M | ⏸ pending |
| 1.12 | [instagram private — instagrapi для работы без Meta API](stage-1.12-instagram-private-transport.md) | 1.10 | M | ⏸ pending |

**Обозначения:** S = до 1ч, M = 1-3ч, L = 3+ч.

## Порядок

```
phase-0 (done)
    ├── 1.1 webhook + instagram  ──┐
    └── 1.2 db-operations  ────────┤
                                   ├── 1.3 gate + intent + debounce
                                   │
    1.2 ──── 1.4 context + rag     │
                  │                 │
                  └── 1.5 llm + providers
                        │
    1.2 + 1.5 ── 1.6 tools        │
                                   │
    1.1 + 1.5 + 1.6 ── 1.7 humanizer + logger + scheduler
                            │
    1.3 + 1.7 ──── 1.8 celery-tasks
                        │
                    1.9 integration
```

1.1 и 1.2 могут идти параллельно. 1.4 может идти параллельно с 1.3 (обе зависят от 1.2).

```
                    1.9 integration
                        │
                    1.10 transport abstraction
                      ├────────────┐
                      │            │
              1.11 telegram    1.12 instagram private
```

1.11 и 1.12 могут идти параллельно (обе зависят только от 1.10).

## Критерий завершения фазы

Фаза закрыта, когда:
- [ ] Все 9 этапов прошли свои критерии приёмки
- [ ] Через ngrok: отправить сообщение в Instagram DM → получить ответ бота с паузами
- [ ] Записать клиента на приём через бот → запись появилась в appointments
- [ ] Повторная запись на тот же слот → бот предлагает другое время
- [ ] Написать «жалоба» → бот замолкает, запись в complaints
- [ ] /bot off → бот молчит, /bot on → бот возобновляет
- [ ] Админ ответил вручную (is_echo) → бот замирает на этом клиенте
- [ ] Дожим: клиент не отвечает 3ч → бот присылает мягкое напоминание
- [ ] Логи воронки: SELECT * FROM funnel_events показывает переходы стадий
- [ ] CONTEXT.md обновлён: «Фаза 1 завершена»

## Связи с документацией

- Следует: [CONTEXT.md](../CONTEXT.md), [1-core/state.md](../1-core/state.md) (call chains), [2-red/core-logic.md](../2-red/core-logic.md) (алгоритмы), [2-red/rbac.md](../2-red/rbac.md) (безопасность), [3-yellow/integrations.md](../3-yellow/integrations.md) (API спеки), [1-core/types.md](../1-core/types.md) (Pydantic модели)
- Опирается на: phase-0 (инфраструктура)
- Создаёт базу для: phase-2 (shadow, A/B, Sheets, admin panel)

## Deliverable

```
logochat-ai/
├── app/
│   ├── webhook.py               — GET/POST /webhook (НОВЫЙ)
│   ├── instagram.py             — InstagramAPI клиент (НОВЫЙ)
│   ├── notifications.py         — alert_admin (НОВЫЙ, stub для email/slack)
│   ├── pipeline/                — (НОВАЯ ПАПКА)
│   │   ├── __init__.py
│   │   ├── gate.py
│   │   ├── intent.py
│   │   ├── debounce.py
│   │   ├── context.py
│   │   ├── llm.py
│   │   ├── providers/
│   │   │   ├── __init__.py
│   │   │   ├── base.py          — LLMProvider ABC
│   │   │   └── openai.py        — OpenAIProvider
│   │   ├── tools.py
│   │   ├── humanizer.py
│   │   ├── logger.py
│   │   └── scheduler.py
│   ├── db/
│   │   ├── operations.py        — CRUD-слой (НОВЫЙ)
│   │   └── rag.py               — PGVector search (НОВЫЙ)
│   └── tasks/
│       ├── pipeline.py          — process_debounced (НОВЫЙ)
│       ├── followup.py          — дожим (НОВЫЙ)
│       ├── shadow.py            — run_shadow stub (НОВЫЙ)
│       └── sync_sheets.py       — sync stub (НОВЫЙ)
├── data/
│   ├── keywords/urgent.txt      — (уже есть)
│   └── keywords/hot.txt         — (уже есть)
└── tests/                       — (НОВАЯ ПАПКА)
    ├── conftest.py
    ├── test_webhook.py
    ├── test_gate.py
    └── test_tools.py
```
