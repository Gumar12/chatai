# Этап 0.1: Skeleton — структура проекта + Docker

## Цель

Создать репозиторий `logochat-ai/` со всей базовой структурой директорий, Dockerfile, docker-compose.yml, requirements.txt, `.env.example`, `.gitignore`. После этого этапа `docker compose up -d` поднимает контейнеры (пока с заглушечными сервисами).

## Зависит от

- Этапы: — (первый этап)
- Документация: [CONTEXT.md](../CONTEXT.md), [4-green/cicd.md](../4-green/cicd.md) (Docker секция)

## Контекст (обязательно прочитать)

1. [CONTEXT.md](../CONTEXT.md) — стек, структура проекта
2. [4-green/cicd.md](../4-green/cicd.md) — docker-compose скелет, Dockerfile, requirements.txt

## Файлы

### Будут созданы
- `Dockerfile` — образ приложения (Python 3.11-slim)
- `docker-compose.yml` — сервисы: app, worker, beat, postgres, redis, ngrok(dev profile)
- `requirements.txt` — зависимости из cicd.md
- `.env.example` — все env-переменные из cicd.md с пустыми значениями
- `.gitignore` — `.env`, `secrets/`, `__pycache__`, `.venv`, `*.pyc`
- `.dockerignore` — `.git`, `__pycache__`, `.venv`, `secrets/`
- `pyproject.toml` — ruff + black конфиг (минимум)
- `README.md` (репозиторий) — как запустить (ссылки на phase-0/README)
- `secrets/.gitkeep` — пустая папка для секретов
- Директории: `app/`, `app/db/`, `app/cache/`, `app/tasks/`, `migrations/`, `migrations/versions/`, `scripts/`, `data/characters/`, `data/rag/`, `data/keywords/`
- Пустые `__init__.py` в `app/`, `app/db/`, `app/cache/`, `app/tasks/`

### Будут изменены
- Ничего, первый этап

### НЕ трогаем
- Никакого бизнес-кода (всё в phase-1)
- Alembic init (будет в 0.2)
- app/main.py (будет в 0.3)
- Модели SQLAlchemy (будут в 0.4)
- Seed-скрипты (будут в 0.5)

## Шаги

### Шаг 1: Структура директорий

Создать все директории из секции «Будут созданы» выше. Пустые `__init__.py` в каждой Python-папке. `.gitkeep` в `secrets/`.

**Проверка:** `find . -type d | grep -v .git` показывает все директории.

### Шаг 2: requirements.txt

Ровно как в [cicd.md → requirements.txt](../4-green/cicd.md):

```
fastapi>=0.122
uvicorn[standard]>=0.32
pydantic>=2.9
pydantic-settings>=2.5
sqlalchemy[asyncio]>=2.0
asyncpg>=0.29
alembic>=1.13
pgvector>=0.3
redis[hiredis]>=5.0
celery[redis]>=5.4
httpx>=0.27
openai>=2.0
anthropic>=0.40
tiktoken>=0.8
gspread>=6.1
google-auth>=2.35
structlog>=24.4
python-multipart
```

### Шаг 3: Dockerfile

Скопировать ровно из [cicd.md → Dockerfile](../4-green/cicd.md). Без модификаций.

### Шаг 4: docker-compose.yml

Скопировать ровно из [cicd.md → docker-compose.yml](../4-green/cicd.md).

**Важно:**
- `postgres` image = `pgvector/pgvector:pg16` (не обычный `postgres:16` — нам нужен PGVector сразу)
- Healthchecks обязательны на postgres и redis
- `app` имеет `depends_on` с `condition: service_healthy` для postgres/redis
- Профиль `dev` только у ngrok

### Шаг 5: .env.example

Скопировать из [cicd.md → .env.example](../4-green/cicd.md) все переменные. Значения оставить пустыми (для всех секретов), кроме очевидных дефолтов:
```
META_API_VERSION=v21.0
VERIFY_SIGNATURE=true
POSTGRES_HOST=postgres
POSTGRES_PORT=5432
POSTGRES_DB=logochat
POSTGRES_USER=logochat
REDIS_URL=redis://redis:6379/0
CELERY_BROKER_URL=redis://redis:6379/1
CELERY_RESULT_BACKEND=redis://redis:6379/2
APP_ENV=dev
APP_PORT=8000
LOG_LEVEL=INFO
CLINIC_TZ=Asia/Almaty
DEFAULT_CONSULTATION_DURATION_MIN=60
INTENT_CLASSIFIER_MODEL=gpt-5-nano
INTENT_CONFIDENCE_THRESHOLD=0.7
INTENT_CLASSIFIER_ENABLED=true
ADMIN_NOTIFY_CHANNEL=telegram
```

### Шаг 6: .gitignore и .dockerignore

`.gitignore`:
```
.env
.env.*
!.env.example
secrets/*
!secrets/.gitkeep
__pycache__/
*.py[cod]
.venv/
venv/
.pytest_cache/
.ruff_cache/
.mypy_cache/
*.egg-info/
.DS_Store
```

`.dockerignore`:
```
.git
.gitignore
.env
.env.*
!.env.example
secrets/
__pycache__/
*.py[cod]
.venv/
tests/
docs/
*.md
!README.md
```

### Шаг 7: pyproject.toml (минимум)

```toml
[tool.ruff]
line-length = 120
target-version = "py311"

[tool.ruff.lint]
select = ["E", "F", "W", "I", "UP", "B"]
ignore = ["E501"]

[tool.black]
line-length = 120
target-version = ["py311"]
```

### Шаг 8: README.md репозитория

Минимум:

```markdown
# LogoChat AI

ИИ-консультант для логопедической клиники в Instagram.

## Документация

Вся документация: [docs/projects/logochat-ai/CONTEXT.md](docs/projects/logochat-ai/CONTEXT.md)

## Quick start

\```bash
cp .env.example .env
# заполнить секреты

docker compose --profile dev up -d --build
docker compose logs -f app
\```

## План реализации

- [x] Фаза 0 — фундамент
- [ ] Фаза 1 — MVP
```

**Важно:** файл `docs/projects/logochat-ai/CONTEXT.md` физически НЕ копируется в репозиторий проекта — ссылка ведёт в LLMwiki. В самом репо `logochat-ai/` только ссылка в README.

### Шаг 9: Запуск без кода

```bash
docker compose --profile dev up -d postgres redis
docker compose ps
```

**Ожидаемо:** postgres и redis в статусе `healthy` через ~10 сек. app, worker, beat не поднимаем пока — в них пока нет кода.

## Критерии приёмки

- [ ] Структура директорий создана ровно как в [README.md фазы](README.md) → Deliverable
- [ ] `docker compose config` не выдаёт ошибок (валидный YAML)
- [ ] `docker compose --profile dev up -d postgres redis` поднимает оба контейнера в `healthy`
- [ ] `docker compose exec postgres psql -U logochat -c "SELECT version();"` показывает PostgreSQL 16
- [ ] `docker compose exec redis redis-cli ping` возвращает `PONG`
- [ ] `.env.example` есть, `.env` в `.gitignore`
- [ ] `secrets/.gitkeep` закоммичен, `secrets/*` — игнор
- [ ] Нет бизнес-кода (ни одного `.py` файла с логикой)

## Потенциальные ловушки

- **Забыть `pgvector/pgvector:pg16`** → PGVector не поставится, миграции 0.2 упадут
- **Коммитить `.env`** → секреты в git. Проверить `git status` перед первым коммитом
- **Монтировать всё дерево в Docker** → медленно. Использовать точечные volumes как в cicd.md
- **Забыть healthcheck** → `depends_on: condition: service_healthy` не сработает → app стартует до готовности БД

## Что не делать

- **Не пиши app/main.py** — это 0.3
- **Не инициализируй Alembic** — это 0.2
- **Не создавай SQLAlchemy модели** — это 0.4
- **Не пиши seed-скрипты** — это 0.5
- **Не делай pre-commit hooks** — отложено, не critical path
- **Не настраивай CI** — отложено, для продакшена отдельная фаза

## Коммит

```
chore: initialize project skeleton and docker infrastructure

- Project directory structure
- Dockerfile (Python 3.11-slim)
- docker-compose.yml (app, worker, beat, postgres/pgvector, redis, ngrok)
- requirements.txt
- .env.example with all variables
- .gitignore, .dockerignore
- pyproject.toml (ruff + black)

Stage: 0.1
```
