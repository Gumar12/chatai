# Сборка и запуск

## Стек контейнеров

```
docker-compose.yml:
  services:
    app            — FastAPI (uvicorn)
    worker         — Celery worker
    beat           — Celery beat (cron-like scheduler)
    postgres       — PostgreSQL 16 с расширением PGVector
    redis          — Redis 7
    ngrok          — только в dev-профиле, туннель для Meta webhook
```

## Dev-режим

### Предусловия
- Docker Desktop 24+ / Docker Engine 24+
- `.env` файл заполнен (см. `.env.example`)
- Service Account JSON лежит в `./secrets/google-sa.json`
- Зарегистрированное Meta Developer App, Instagram Business аккаунт подключен

### Запуск

```bash
# Первый раз: сборка образов + применение миграций
docker compose --profile dev up -d --build
docker compose exec app alembic upgrade head
docker compose exec app python scripts/seed_characters.py  # создать базовые характеры
docker compose exec app python scripts/seed_rag.py          # загрузить RAG-документы

# Проверить логи
docker compose logs -f app

# ngrok URL (для Meta webhook config)
docker compose logs ngrok | grep "Forwarding"
```

### Что где

| Сервис | Порт | URL |
|--------|------|-----|
| app (FastAPI) | 8000 | `http://localhost:8000` |
| Swagger UI | 8000 | `http://localhost:8000/docs` |
| postgres | 5432 | `localhost:5432` (для DBeaver/psql) |
| redis | 6379 | `localhost:6379` (для redis-cli) |
| ngrok web UI | 4040 | `http://localhost:4040` |

### Остановить

```bash
docker compose down                    # остановить контейнеры
docker compose down -v                 # + удалить volumes (БД, Redis данные — потеряются!)
```

## Env-переменные (`.env.example`)

```
# — Instagram / Meta —
META_APP_ID=
META_APP_SECRET=
META_PAGE_ACCESS_TOKEN=
META_VERIFY_TOKEN=random_string_you_choose
META_API_VERSION=v21.0
VERIFY_SIGNATURE=true                  # false только в dev без ngrok

# — Admin —
ADMIN_IG_IDS=                          # CSV: 123456,789012

# — LLM providers —
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
DEEPSEEK_API_KEY=

# — Google Sheets —
GOOGLE_SA_KEY_PATH=/secrets/google-sa.json
GOOGLE_SHEET_ID=

# — БД —
POSTGRES_HOST=postgres
POSTGRES_PORT=5432
POSTGRES_DB=logochat
POSTGRES_USER=logochat
POSTGRES_PASSWORD=
DATABASE_URL=postgresql+asyncpg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@${POSTGRES_HOST}:${POSTGRES_PORT}/${POSTGRES_DB}

# — Redis —
REDIS_URL=redis://redis:6379/0
CELERY_BROKER_URL=redis://redis:6379/1
CELERY_RESULT_BACKEND=redis://redis:6379/2

# — App —
APP_ENV=dev                            # dev | staging | prod
APP_PORT=8000
LOG_LEVEL=INFO
CLINIC_TZ=Asia/Almaty                  # таймзона клиники
DEFAULT_CONSULTATION_DURATION_MIN=60

# — ngrok (dev only) —
NGROK_AUTHTOKEN=
```

## docker-compose.yml (скелет)

```yaml
services:
  postgres:
    image: pgvector/pgvector:pg16
    environment:
      POSTGRES_DB: ${POSTGRES_DB}
      POSTGRES_USER: ${POSTGRES_USER}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    volumes:
      - pgdata:/var/lib/postgresql/data
    ports: ["5432:5432"]
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${POSTGRES_USER}"]
      interval: 5s
      timeout: 5s
      retries: 5

  redis:
    image: redis:7-alpine
    ports: ["6379:6379"]
    volumes:
      - redisdata:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s

  app:
    build: .
    command: uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
    env_file: .env
    ports: ["8000:8000"]
    volumes:
      - ./app:/code/app
      - ./migrations:/code/migrations
      - ./secrets:/secrets:ro
    depends_on:
      postgres: { condition: service_healthy }
      redis: { condition: service_healthy }

  worker:
    build: .
    command: celery -A app.tasks.celery_app worker --loglevel=info --concurrency=4
    env_file: .env
    volumes:
      - ./app:/code/app
      - ./secrets:/secrets:ro
    depends_on:
      - redis
      - postgres

  beat:
    build: .
    command: celery -A app.tasks.celery_app beat --loglevel=info
    env_file: .env
    volumes:
      - ./app:/code/app
    depends_on:
      - redis

  ngrok:
    image: ngrok/ngrok:latest
    profiles: ["dev"]
    command: http app:8000
    environment:
      NGROK_AUTHTOKEN: ${NGROK_AUTHTOKEN}
    ports: ["4040:4040"]
    depends_on: [app]

volumes:
  pgdata:
  redisdata:
```

## Dockerfile (скелет)

```dockerfile
FROM python:3.11-slim

WORKDIR /code

# Системные зависимости (для asyncpg, tiktoken)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl \
    && rm -rf /var/lib/apt/lists/*

# Python-зависимости
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

## requirements.txt (ключевые)

```
fastapi>=0.122
uvicorn[standard]>=0.32
pydantic>=2.9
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
python-multipart
pydantic-settings>=2.5
structlog>=24.4
```

## Миграции (Alembic)

### Инициализация (один раз)
```bash
alembic init migrations
# Правим migrations/env.py: импортируем Base из app.db.models, target_metadata = Base.metadata
```

### Создать миграцию
```bash
# Автогенерация из моделей
alembic revision --autogenerate -m "initial schema"

# Ручная (для кастомного SQL, типа CREATE EXTENSION)
alembic revision -m "enable pgvector"
# и вписать op.execute("CREATE EXTENSION IF NOT EXISTS vector")
```

### Применить
```bash
alembic upgrade head        # все миграции до последней
alembic downgrade -1        # откат на одну
alembic current             # текущая версия
alembic history             # история
```

### Первая миграция
1. `CREATE EXTENSION IF NOT EXISTS vector;`
2. Все таблицы из [1-core/schema.md](../1-core/schema.md)
3. HNSW индекс: `CREATE INDEX ... USING hnsw (embedding vector_cosine_ops)` — в отдельной миграции через `op.execute()`

## Seed-скрипты

### `scripts/seed_characters.py`
Создаёт 1-2 базовых персонажа: `empathic_v1` (traffic_share=1.0, is_active=true), опционально `shadow_v2` (is_shadow=true).

### `scripts/seed_rag.py`
Загружает документы врачей, прайсов, FAQ из `data/rag/*.md`:
1. Читает файлы
2. Для каждого: эмбеддинг через OpenAI
3. `INSERT INTO rag_documents (category, title, content, embedding, metadata)`

### `scripts/seed_doctors.py`
Создаёт врачей (имя, биография, расписание). В MVP — админ делает вручную через SQL/DBeaver.

## Продакшен

### Infrastructure
- **Hosting:** VPS (Hetzner, DigitalOcean, AWS EC2 t3.small достаточно для старта)
- **TLS:** Caddy или Nginx + Let's Encrypt перед app (Meta требует HTTPS для webhook)
- **Домен:** выделенный (например, `bot.logopedchat.com`) → поставить в Meta App Dashboard
- **Backups:** `pg_dump` каждые 6 часов + retain 30 дней

### Команда деплоя
```bash
# На сервере
git pull
docker compose pull            # если образ в registry
docker compose build app worker beat
docker compose up -d --no-deps --build app worker beat
docker compose exec app alembic upgrade head
```

### Health check для балансировщика
`GET /health` — см. [monitoring.md](monitoring.md).

### Обновление без простоя
Docker Compose не умеет rolling update из коробки → для single-VPS это нормально (1-2 сек даунтайм при рестарте).

Для Kubernetes / Swarm — другая история, рассмотрим когда понадобится масштабирование.

## Артефакты

| Артефакт | Путь |
|----------|------|
| Docker образ | `logochat-ai:latest` (локально) или `registry.example.com/logochat-ai:v0.1.0` |
| DB dump | `/backups/pg_dump_YYYY-MM-DD_HH.sql.gz` |
| Логи | `/var/log/logochat/app.log`, `audit.log` (ротация logrotate) |
| Migration scripts | `migrations/versions/*.py` |
| Secrets | `/secrets/google-sa.json`, `.env` (600 права, не в git) |

## Дев-команды (Makefile-like)

```bash
# Сценарии для удобства (можно оформить в Makefile или scripts/):
make up           # docker compose --profile dev up -d
make logs         # docker compose logs -f app worker
make shell        # docker compose exec app bash
make db           # docker compose exec postgres psql -U logochat
make migrate      # docker compose exec app alembic upgrade head
make makemigration # docker compose exec app alembic revision --autogenerate -m "$$m"
make down         # docker compose down
make reset        # docker compose down -v && make up && make migrate
```
