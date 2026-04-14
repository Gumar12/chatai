# Фаза 0: Фундамент (Foundation)

## Цель

Поднять инфраструктуру проекта: контейнеры, БД с миграциями, скелет FastAPI, клиенты внешних сервисов, seed-данные. После этой фазы проект не делает ничего полезного — но все подсистемы запускаются и готовы принять бизнес-логику из фазы 1.

## Границы

**В скоупе:**
- Dockerfile + docker-compose (app, worker, beat, postgres/pgvector, redis, ngrok-dev)
- Alembic + первая миграция со всей схемой из [1-core/schema.md](../1-core/schema.md)
- FastAPI скелет: `/health`, `/readiness`, lifespan
- SQLAlchemy async engine + session maker
- Redis async client
- Celery app + beat скелет
- Seed-скрипты: characters, doctors, clinic_schedule, services, rag_documents (минимум для старта)
- Логирование (structlog)
- Конфиг (pydantic-settings) + `.env.example`

**Вне скоупа (в phase-1):**
- Приём webhook'ов от Meta
- Бизнес-логика pipeline (gate, debounce, context, llm, tools, humanizer и т.д.)
- Интеграция с Google Sheets
- Интеграция с Instagram Send API
- Celery-задачи кроме cleanup

## Этапы

| # | Этап | Зависит от | Время | Статус |
|---|------|-----------|-------|--------|
| 0.1 | [skeleton — структура проекта + Docker](stage-0.1-skeleton.md) | — | M | ⏸ pending |
| 0.2 | [database — Alembic + первая миграция](stage-0.2-database.md) | 0.1 | M | ⏸ pending |
| 0.3 | [fastapi-skeleton — /health, /readiness, lifespan](stage-0.3-fastapi-skeleton.md) | 0.1 | S | ⏸ pending |
| 0.4 | [models-clients — SQLAlchemy models + Redis + Celery](stage-0.4-models-clients.md) | 0.2, 0.3 | M | ⏸ pending |
| 0.5 | [seed-scripts — characters, doctors, schedule, services, rag](stage-0.5-seed-scripts.md) | 0.4 | M | ⏸ pending |
| 0.6 | [verification — финальная проверка фазы](stage-0.6-verification.md) | 0.5 | S | ⏸ pending |

**Обозначения:** S = до 1ч, M = 1-3ч, L = 3+ч (такое дели дальше).

## Порядок

Линейный. 0.3 может идти параллельно с 0.2 (не зависят друг от друга), но рекомендую последовательно — меньше переключений контекста.

## Критерий завершения фазы

Фаза закрыта, когда:
- [ ] Все 6 этапов прошли свои критерии приёмки
- [ ] `stage-0.6-verification.md` пройден целиком
- [ ] `docker compose --profile dev up -d` поднимает все контейнеры в статусе `healthy` за <30 сек
- [ ] `GET http://localhost:8000/health` возвращает 200
- [ ] `GET http://localhost:8000/readiness` возвращает 200 (все подсистемы доступны)
- [ ] `SELECT count(*) FROM characters` возвращает ≥1 (seed сработал)
- [ ] CONTEXT.md обновлён: «Текущий статус» → «Фаза 0 завершена»

## Связи с документацией

- Следует: [CONTEXT.md](../CONTEXT.md), [1-core/schema.md](../1-core/schema.md), [4-green/cicd.md](../4-green/cicd.md), [4-green/monitoring.md](../4-green/monitoring.md), [3-yellow/integrations.md](../3-yellow/integrations.md) (секции Redis, PostgreSQL)
- Создаёт базу для: phase-1 (MVP бизнес-логики)

## Deliverable

Репозиторий `logochat-ai/` с:
```
logochat-ai/
├── app/
│   ├── __init__.py
│   ├── main.py                  — FastAPI app
│   ├── config.py                — pydantic Settings
│   ├── logging.py               — structlog setup
│   ├── db/
│   │   ├── __init__.py
│   │   ├── models.py            — SQLAlchemy модели всех таблиц
│   │   └── session.py           — async engine + session maker
│   ├── cache/
│   │   ├── __init__.py
│   │   └── redis.py             — async Redis client
│   └── tasks/
│       ├── __init__.py
│       ├── celery_app.py        — Celery config
│       └── cleanup.py           — задача очистки processed_webhooks (единственный Celery task в фазе 0)
├── migrations/
│   ├── env.py
│   ├── script.py.mako
│   └── versions/
│       ├── 0001_enable_pgvector.py
│       └── 0002_initial_schema.py
├── scripts/
│   ├── seed_characters.py
│   ├── seed_doctors.py
│   ├── seed_clinic_schedule.py
│   ├── seed_services.py
│   └── seed_rag_documents.py
├── data/                        — исходники для seed
│   ├── characters/
│   │   └── empathic_v1.yaml
│   ├── rag/
│   │   └── faq.md
│   └── keywords/
│       ├── urgent.txt
│       └── hot.txt
├── secrets/                     — .gitignore
│   └── .gitkeep
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
├── alembic.ini
├── pyproject.toml               — форматтер/линтер конфиг
├── .env.example
├── .gitignore
├── .dockerignore
└── README.md
```
