# LogoChat AI

ИИ-консультант для логопедической клиники в Instagram Direct.

## Статус

**Фаза 0 — Фундамент** (ещё не начата).

## Документация

Полная спецификация и план: [docs/projects/logochat-ai/CONTEXT.md](docs/projects/logochat-ai/CONTEXT.md)

Текущий план реализации: [docs/projects/logochat-ai/phase-0-foundation/README.md](docs/projects/logochat-ai/phase-0-foundation/README.md)

## Для Claude Code

Правила работы: [CLAUDE.md](CLAUDE.md)

## Как запустить этап

В Claude Code, открыв эту директорию:

```
Выполни @docs/projects/logochat-ai/phase-0-foundation/stage-0.1-skeleton.md

Следуй правилам из @docs/_executor.md и @CLAUDE.md.
```

## Стек

Python 3.11 + FastAPI + PostgreSQL 16 (PGVector) + Redis + Celery + OpenAI (GPT-5-nano).

## Quick start (после phase-0)

```bash
cp .env.example .env
# заполни секреты
docker compose --profile dev up -d --build
docker compose exec app alembic upgrade head
docker compose exec app python scripts/seed_all.py
```
