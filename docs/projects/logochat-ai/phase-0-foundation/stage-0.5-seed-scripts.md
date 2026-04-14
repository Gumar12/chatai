# Этап 0.5: Seed scripts — characters, doctors, schedule, services, rag

## Цель

Создать скрипты для загрузки начальных данных: минимум 1 характер (`empathic_v1`), пачка врачей, расписание клиники, список услуг, несколько RAG-документов. Keyword-файлы для intent classifier. После этого этапа `make seed` (или аналог) наполняет пустую БД данными, достаточными для запуска phase-1.

## Зависит от

- Этапы: 0.4 (нужны SQLAlchemy модели + Redis/Celery уже не нужен для seed)
- Документация: [1-core/schema.md](../1-core/schema.md), [5-decisions/ADR-003-characters-not-prompts.md](../5-decisions/ADR-003-characters-not-prompts.md), [5-decisions/ADR-008-intent-classifier-escalation.md](../5-decisions/ADR-008-intent-classifier-escalation.md) (keyword-листы)

## Контекст (обязательно прочитать)

1. [1-core/schema.md](../1-core/schema.md) — поля всех seed-таблиц
2. [5-decisions/ADR-003](../5-decisions/ADR-003-characters-not-prompts.md) — что класть в character
3. [5-decisions/ADR-008](../5-decisions/ADR-008-intent-classifier-escalation.md) — какие keywords

## Файлы

### Будут созданы
- `scripts/seed_doctors.py` — создаёт 2-3 врача
- `scripts/seed_clinic_schedule.py` — рабочие часы (Пн-Пт 09:00-20:00, Сб 10:00-16:00, Вс выходной)
- `scripts/seed_services.py` — список услуг (постановка Р, Л, логомассаж, первичная консультация)
- `scripts/seed_characters.py` — один `empathic_v1` с `is_active=true, traffic_share=1.0`
- `scripts/seed_rag_documents.py` — загружает из `data/rag/*.md`, эмбеддит через OpenAI
- `scripts/seed_all.py` — запускает все seed-скрипты по порядку
- `data/characters/empathic_v1.yaml` — исходник характера (для легкого редактирования)
- `data/rag/faq.md` — минимум 3-5 коротких FAQ (Что такое логопед, Во сколько приходить с ребёнком, Как подготовиться к консультации)
- `data/rag/services.md` — краткие описания услуг (синхронизируется со `services`)
- `data/rag/doctors.md` — краткие био врачей (синхронизируется с `doctors.bio`)
- `data/keywords/urgent.txt` — по одному keyword на строку
- `data/keywords/hot.txt` — по одному keyword на строку

### Будут изменены
- Ничего в коде (только новые скрипты и data-файлы)

### НЕ трогаем
- Модели (это 0.4)
- Миграции
- app/main.py

## Шаги

### Шаг 1: data/keywords/urgent.txt

Минимум (можно расширять потом):
```
срочно
срочный
экстренно
сильно заикается
ребёнок плачет
боится
ругаетесь
жалуюсь
требую
возмущён
```

### Шаг 2: data/keywords/hot.txt

```
записаться
хочу прийти
беру
оплачу
сколько стоит
на сегодня
на завтра
на сейчас
возьму это время
согласен
```

### Шаг 3: data/characters/empathic_v1.yaml

```yaml
slug: empathic_v1
name: "Эмпатичный консультант Мила"
description: |
  Ты — Мила, консультант логопедической клиники. Твоя задача — помочь клиенту записаться
  на первичную консультацию. Ты работаешь в Instagram Direct, поэтому общаешься коротко,
  дружелюбно, как живой человек. Ты не врач и не ставишь диагнозы — только записываешь
  на приём к специалисту.
personality: |
  Тёплая, внимательная, не давящая. Задаёшь уточняющие вопросы, если непонятна причина
  обращения. Не используешь канцелярит и формальные шаблоны. Пишешь короткими
  сообщениями (1-2 предложения максимум за одно сообщение).
scenario: |
  Клиент пришёл в Instagram-аккаунт клиники. Возможные источники: таргет-реклама
  (referral.ref), органический поиск, рекомендация. Твоя цель — выяснить причину и
  записать на консультацию к подходящему врачу.
first_message: |
  Здравствуйте! 🙂
  Я Мила, помогу подобрать удобное время для консультации.
example_dialogue: |
  Клиент: Здравствуйте, ребёнку 5 лет, не выговаривает Р
  Бот: Здравствуйте! Такое часто бывает к этому возрасту.
  Бот: У нас есть специалисты по постановке звука. Хотите записать ребёнка на первичную консультацию?
  Клиент: Да, только когда удобнее?
  Бот: [вызов check_availability / search_knowledge]
  Бот: Завтра в 11:00 или послезавтра в 15:00 — что удобнее?
post_history_instructions: |
  ПРАВИЛА:
  1. Никогда не отвечай сразу одним длинным сообщением. Дели на 1-3 коротких part'а.
  2. На жалобы и агрессию — вызывай tool `log_complaint`, не спорь.
  3. Если клиент торопится («срочно»/«сейчас») — предлагай ближайшее окно.
  4. Не выдумывай цены и факты — используй tool `search_knowledge` для прайсов/биографий.
  5. Не используй emoji кроме редких 🙂 — клиника серьёзная.
  6. Определяй current_stage на каждом ответе (greeting → intent_identified → time_negotiation → confirmation → success/complaint/dropout).
llm_config:
  provider: openai
  model: gpt-5-nano
  temperature: 0.7
  max_tokens: 400
  max_context_tokens: 8000
traffic_share: 1.0
is_active: true
is_shadow: false
```

### Шаг 4: scripts/seed_characters.py

```python
import asyncio
import sys
from pathlib import Path
import yaml
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.session import init_engine, dispose_engine, get_sessionmaker
from app.db.models import Character


async def main():
    init_engine()
    sm = get_sessionmaker()
    data_dir = Path(__file__).resolve().parent.parent / "data" / "characters"

    async with sm() as session:
        for yaml_path in sorted(data_dir.glob("*.yaml")):
            with yaml_path.open(encoding="utf-8") as f:
                raw = yaml.safe_load(f)

            # Проверяем, есть ли уже такой slug
            existing = await session.execute(
                select(Character).where(Character.slug == raw["slug"])
            )
            if existing.scalar_one_or_none():
                print(f"skip (exists): {raw['slug']}")
                continue

            character = Character(**raw)
            session.add(character)
            print(f"created: {raw['slug']}")
        await session.commit()

    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
```

### Шаг 5: scripts/seed_doctors.py

Создать 2-3 тестовых врача. Минимум один — чтобы pipeline мог работать. Пример:

```python
doctors = [
    {
        "name": "Иванова Анна Петровна",
        "bio": "Логопед высшей категории, стаж 12 лет. Специализация: постановка звуков Р, Л, Ш у детей 4-10 лет.",
        "specialties": ["postanovka_r", "postanovka_l", "postanovka_sh"],
        "consultation_duration_min": 60,
        "schedule": {
            "mon": [{"from": "09:00", "to": "18:00"}],
            "tue": [{"from": "09:00", "to": "18:00"}],
            "wed": [{"from": "09:00", "to": "18:00"}],
            "thu": [{"from": "09:00", "to": "18:00"}],
            "fri": [{"from": "09:00", "to": "14:00"}],
        },
        "active": True,
    },
    {
        "name": "Смирнов Олег Викторович",
        "bio": "Логопед-дефектолог, работа с заиканием и дизартрией. Стаж 8 лет.",
        "specialties": ["zaikanie", "dizartria"],
        "consultation_duration_min": 90,
        "schedule": {
            "mon": [{"from": "12:00", "to": "20:00"}],
            "wed": [{"from": "12:00", "to": "20:00"}],
            "fri": [{"from": "12:00", "to": "20:00"}],
            "sat": [{"from": "10:00", "to": "16:00"}],
        },
        "active": True,
    },
]
```

Код скрипта — аналог `seed_characters.py` (upsert по `name`, т.к. нет уникального slug; или добавить slug-поле в модели Doctor — **нет, не добавляй в этом этапе**, используй `name` как естественный ключ для идемпотентности).

### Шаг 6: scripts/seed_clinic_schedule.py

```python
schedule = [
    # Пн-Пт: 09:00-20:00
    {"weekday": 0, "date": None, "open_time": "09:00", "close_time": "20:00", "is_holiday": False, "note": None},
    {"weekday": 1, "date": None, "open_time": "09:00", "close_time": "20:00", "is_holiday": False, "note": None},
    {"weekday": 2, "date": None, "open_time": "09:00", "close_time": "20:00", "is_holiday": False, "note": None},
    {"weekday": 3, "date": None, "open_time": "09:00", "close_time": "20:00", "is_holiday": False, "note": None},
    {"weekday": 4, "date": None, "open_time": "09:00", "close_time": "20:00", "is_holiday": False, "note": None},
    # Сб: 10:00-16:00
    {"weekday": 5, "date": None, "open_time": "10:00", "close_time": "16:00", "is_holiday": False, "note": None},
    # Вс: выходной
    {"weekday": 6, "date": None, "open_time": None, "close_time": None, "is_holiday": True, "note": "Выходной"},
]
```

Скрипт upsert'ит по `weekday` (если запись есть — пропускает или обновляет — на выбор; для простоты пропускает).

### Шаг 7: scripts/seed_services.py

```python
services = [
    {
        "slug": "consultation",
        "name": "Первичная консультация",
        "description": "Диагностика, план коррекции, озвучивание стоимости курса",
        "duration_min": 60,
        "price_amount": 15000,
        "price_currency": "KZT",
        "doctor_id": None,  # любой врач
        "active": True,
    },
    {
        "slug": "postanovka_r",
        "name": "Постановка звука Р",
        "description": "Курс занятий по постановке звука Р (обычно 5-15 встреч)",
        "duration_min": 45,
        "price_amount": 8000,
        "price_currency": "KZT",
        "doctor_id": None,
        "active": True,
    },
    {
        "slug": "logomassage",
        "name": "Логопедический массаж",
        "description": "Массаж артикуляционных мышц, дополняет постановку звуков",
        "duration_min": 30,
        "price_amount": 6000,
        "price_currency": "KZT",
        "doctor_id": None,
        "active": True,
    },
]
```

### Шаг 8: data/rag/*.md

`data/rag/faq.md`:
```markdown
# FAQ клиники

## Что такое логопед
Логопед — специалист по коррекции нарушений речи: постановка звуков, работа с заиканием,
дизартрией, дислалией. Работает с детьми от 3 лет и взрослыми.

## Во сколько приходить с ребёнком
Приходите за 5-10 минут до начала. С собой возьмите сменную обувь и любимую игрушку ребёнка.

## Нужна ли предварительная диагностика
Первичная консультация включает диагностику. Специалист определит проблему и составит
индивидуальный план коррекции.

## Сколько длится курс
Зависит от проблемы. Постановка одного звука — обычно 5-15 занятий. Работа с заиканием —
3-6 месяцев.
```

`data/rag/services.md` и `data/rag/doctors.md` — аналогично, короткие структурированные тексты.

### Шаг 9: scripts/seed_rag_documents.py

Загружает `.md` файлы, для каждого:
1. Парсит по секциям `## Заголовок` → разбивает на документы
2. Для каждого документа:
   - Эмбеддинг через OpenAI `text-embedding-3-small` (модель из env? или хардкод) → 1536-dim vector
   - INSERT в `rag_documents` (category = имя файла без расширения: `faq`, `services`, `doctors`)

```python
import asyncio
import re
import sys
from pathlib import Path
from openai import AsyncOpenAI
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings
from app.db.session import init_engine, dispose_engine, get_sessionmaker
from app.db.models import RagDocument


async def embed(client: AsyncOpenAI, text: str) -> list[float]:
    resp = await client.embeddings.create(model="text-embedding-3-small", input=text)
    return resp.data[0].embedding


def parse_sections(md_text: str) -> list[tuple[str, str]]:
    """Разбивает markdown на секции по ## заголовкам. Возвращает [(title, content)]."""
    sections = []
    lines = md_text.split("\n")
    current_title, current_body = None, []
    for line in lines:
        m = re.match(r"^##\s+(.+)$", line)
        if m:
            if current_title:
                sections.append((current_title, "\n".join(current_body).strip()))
            current_title = m.group(1)
            current_body = []
        elif current_title:
            current_body.append(line)
    if current_title:
        sections.append((current_title, "\n".join(current_body).strip()))
    return sections


async def main():
    settings = get_settings()
    if not settings.OPENAI_API_KEY:
        print("ERROR: OPENAI_API_KEY не задан. Пропускаю seed_rag_documents.")
        return

    init_engine()
    sm = get_sessionmaker()
    openai_client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)

    rag_dir = Path(__file__).resolve().parent.parent / "data" / "rag"

    async with sm() as session:
        for md_path in sorted(rag_dir.glob("*.md")):
            category = md_path.stem  # "faq", "services", "doctors"
            sections = parse_sections(md_path.read_text(encoding="utf-8"))

            for title, content in sections:
                # Идемпотентность: по (category, title)
                existing = await session.execute(
                    select(RagDocument).where(
                        RagDocument.category == category,
                        RagDocument.title == title,
                    )
                )
                if existing.scalar_one_or_none():
                    print(f"skip {category}/{title}")
                    continue

                embedding = await embed(openai_client, f"{title}\n\n{content}")
                doc = RagDocument(
                    category=category,
                    title=title,
                    content=content,
                    embedding=embedding,
                    metadata_={},
                )
                session.add(doc)
                print(f"created {category}/{title}")
            await session.commit()

    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
```

### Шаг 10: scripts/seed_all.py

```python
import asyncio
import subprocess
import sys
from pathlib import Path

SCRIPTS = [
    "seed_doctors.py",
    "seed_clinic_schedule.py",
    "seed_services.py",
    "seed_characters.py",
    "seed_rag_documents.py",
]


def main():
    scripts_dir = Path(__file__).resolve().parent
    for script in SCRIPTS:
        print(f"\n=== Running {script} ===")
        result = subprocess.run(
            [sys.executable, str(scripts_dir / script)],
            check=False,
        )
        if result.returncode != 0:
            print(f"FAILED: {script} (exit {result.returncode})")
            sys.exit(result.returncode)
    print("\n=== All seed scripts completed ===")


if __name__ == "__main__":
    main()
```

### Шаг 11: Запуск

```bash
docker compose exec app python scripts/seed_all.py
```

**Ожидаемо:**
```
=== Running seed_doctors.py ===
created: Иванова Анна Петровна
created: Смирнов Олег Викторович

=== Running seed_clinic_schedule.py ===
created weekday=0
...

=== Running seed_characters.py ===
created: empathic_v1

=== Running seed_rag_documents.py ===
created faq/Что такое логопед
...
```

Проверить:
```sql
-- в psql
SELECT slug, is_active, traffic_share FROM characters;
SELECT name, active FROM doctors;
SELECT slug, price_amount, price_currency FROM services;
SELECT weekday, open_time, close_time, is_holiday FROM clinic_schedule ORDER BY weekday;
SELECT category, title, length(content) FROM rag_documents;
```

## Критерии приёмки

- [ ] `python scripts/seed_all.py` выполняется без ошибок
- [ ] Повторный запуск `seed_all.py` не создаёт дубликатов (идемпотентно)
- [ ] `SELECT count(*) FROM characters WHERE is_active=true` = 1
- [ ] `SELECT count(*) FROM doctors WHERE active=true` ≥ 1
- [ ] `SELECT count(*) FROM services WHERE active=true` ≥ 3
- [ ] `SELECT count(*) FROM clinic_schedule` = 7 (7 дней недели)
- [ ] `SELECT count(*) FROM rag_documents` ≥ 3
- [ ] RAG-запрос работает: `SELECT title FROM rag_documents ORDER BY embedding <=> (SELECT embedding FROM rag_documents LIMIT 1) LIMIT 3` — возвращает 3 строки
- [ ] `data/keywords/urgent.txt` и `hot.txt` существуют, не пустые
- [ ] `data/characters/empathic_v1.yaml` корректно парсится (yaml.safe_load)

## Потенциальные ловушки

- **Нет OPENAI_API_KEY** → seed_rag_documents.py должен gracefully пропускаться (не падать). Phase-1 сможет заполнить rag_documents позже
- **Повторный seed → дубликаты** → проверка по natural key (slug, name, weekday, category+title)
- **pgvector.sqlalchemy.Vector** требует list[float] на INSERT. Embedding возвращается как list[float] уже — ок
- **Character.llm_config** — dict, не строка. Pydantic модель валидируется в phase-1 при чтении
- **Async within script** — не забывай про `asyncio.run(main())`

## Что не делать

- **Не создавай 20 врачей / 50 FAQ** — минимум для запуска. Реальные данные админ добавит после
- **Не добавляй RAG-документы с картинками/длинными текстами** — для теста достаточно коротких
- **Не пиши A/B shadow-character** — отложено, для этого нужен контраст-характер, который обсудим в phase-2
- **Не обрабатывай ошибки OpenAI хитро** — простое «skip if no key» достаточно

## Коммит

```
feat: seed scripts + initial data

- scripts/seed_all.py runs all seeds in order
- scripts/seed_{characters,doctors,clinic_schedule,services,rag_documents}.py
- data/characters/empathic_v1.yaml
- data/rag/faq.md + services.md + doctors.md
- data/keywords/urgent.txt + hot.txt
- All seeds idempotent (skip existing by natural key)

Stage: 0.5
```
