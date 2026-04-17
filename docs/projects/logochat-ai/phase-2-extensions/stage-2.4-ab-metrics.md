# Этап 2.4: A/B метрики — funnel-конверсия per-character

> ✅ done — документ синхронизирован с реализацией (коммит `d029bd2 feat: A/B метрики — детерминированный роутинг character по user_id + view конверсии`). Доп. мелкие правки при переиспользовании существующих колонок фиксируются здесь же.

## Цель

Подключить детерминированный A/B-роутинг (бакет = `user_id % total_weight`), чтобы characters в БД получали стабильный трафик, и собрать SQL view `ab_conversion_by_character`, показывающий конверсию funnel-стадий для каждого character. После этапа: можно запросом сравнить, какой character лучше переводит `greeting → success`.

## Зависит от

- Этапы: 2.3 (shadow-characters уже создаются, `is_shadow` канонически — см. schema.md / stage-2.3), phase-1 (`characters`, `funnel_events`, `appointments`, `chat_sessions.character_id`).
- Документация: [2-red/core-logic.md](../../2-red/core-logic.md) (logger, funnel_events), [1-core/schema.md](../../1-core/schema.md) (characters, chat_sessions, funnel_events), ADR-003, CONTEXT.md (A/B идея #11).

## Контекст (обязательно прочитать)

1. [1-core/schema.md](../../1-core/schema.md) — канонические колонки: `characters.traffic_share NUMERIC(3,2)`, `characters.is_shadow BOOLEAN`, `characters.is_active BOOLEAN`, `chat_sessions.character_id INTEGER`. Индекс `idx_characters_active (is_active, traffic_share) WHERE is_active = true` уже в модели.
2. [5-decisions/ADR-003.md](../../5-decisions/ADR-003.md) — `traffic_share` закреплён как механизм веса A/B ещё в phase-0; дубль `ab_weight INT` из черновой спеки не вводим.
3. [2-red/core-logic.md](../../2-red/core-logic.md) — `logger.log_event` пишет `metadata.character_id` в `funnel_events`.
4. Существующий `app/pipeline/gate.py` — именно здесь (а не в отдельном `context.py`, как предполагал черновик) выбирается character для сессии.

## Отклонения от первоначального черновика (важно)

| Черновик спеки | Реальность (канон schema.md / ADR-003) |
|---|---|
| Добавить `characters.is_active BOOLEAN` | Уже существует с phase-0 |
| Добавить `characters.ab_weight INT DEFAULT 1` | **Не добавлено.** Используется существующий `traffic_share NUMERIC(3,2)`, вес = `int(round(traffic_share * 100))`, минимум 1. |
| Добавить `chat_sessions.character_id INT` | Уже существует с phase-0 — используется как sticky bucket напрямую. |
| Фильтр shadow: `shadow_of IS NULL` | Реальный флаг — `is_shadow BOOLEAN` (канон schema.md + stage-2.3). Фильтр во view: `WHERE c.is_shadow = FALSE`. |
| Логика выбора в `app/pipeline/context.py` | Фактически — в `app/pipeline/gate.py` (`select_character_for_user`, `pick_character_deterministic`). Модуля `context.py` в pipeline нет. |

Итог: **реальная миграция не меняет DDL вообще** — только создаёт view. Все необходимые колонки уже были.

## Файлы (как есть в реализации)

### Изменены
- `app/pipeline/gate.py` — функции `_character_weight`, `pick_character_deterministic(user_id, characters)` (pure), `select_character_for_user(user_id)`. Интегрированы в `process_event`: если `session.character_id is None` — выбираем character по `user.id` и сохраняем через `update_session(..., character_id=...)` (sticky).
- `app/db/operations.py` — добавлены `list_active_characters(session)` (alias `get_active_characters(is_shadow=False)`) и `get_character_by_id(session, character_id)` (None-safe).

### Созданы
- `migrations/versions/0005_phase2_ab_metrics.py` — только `CREATE OR REPLACE VIEW ab_conversion_by_character`; DDL колонок не трогаем.
- `tests/test_ab_routing.py` — unit-тесты pure-функции `pick_character_deterministic`.

### logger.py
`app/pipeline/logger.py::log_event` уже пишет `metadata={"prev_stage": ..., "character_id": ctx.character.id if ctx.character else None}`. Отдельных правок в этом этапе не потребовалось — критерий «character_id в metadata» выполнен структурой context + logger.

### НЕ трогаем
- Shadow-логику из 2.3 — shadow-character выбирается отдельно (`get_shadow_character`), A/B работает только для `is_shadow = FALSE`.
- Схему `characters` и `chat_sessions` — колонки канонические, новых не добавляем.

## Что реализовано

### A/B роутинг (фактический код)

```python
# app/pipeline/gate.py

def _character_weight(c: Character) -> int:
    # traffic_share NUMERIC(3,2) → int * 100. Минимум 1, чтобы активный
    # character с traffic_share=0 всё-таки попал в выборку (не трактуем
    # 0 как неявный is_active=false — это увело бы от канона schema.md).
    return max(1, int(round(float(c.traffic_share or 0) * 100)))


def pick_character_deterministic(
    user_id: int, characters: list[Character]
) -> Optional[Character]:
    active = sorted(
        [c for c in characters if c.is_active and not c.is_shadow],
        key=lambda x: x.id,
    )
    if not active:
        return None
    weights = [_character_weight(c) for c in active]
    total = sum(weights)
    bucket = user_id % total
    cumulative = 0
    for c, w in zip(active, weights):
        cumulative += w
        if bucket < cumulative:
            return c
    return active[-1]


async def select_character_for_user(user_id: int) -> Optional[Character]:
    async with get_db_session() as db:
        characters = await list_active_characters(db)
    return pick_character_deterministic(user_id, characters)
```

**Стабильность:** у одного `user_id` всегда один и тот же character, пока не меняется множество активных и их `traffic_share`. Множитель 100 даёт целочисленные веса без float-дрейфа.

**Sticky bucket:** в `process_event` перед intent-classification:

```python
if not session_orm.character_id:
    character = await select_character_for_user(user.id)
    if character is None:
        log.error("no_active_characters", session_id=session_orm.id)
        return None
    async with get_db_session() as db:
        await update_session(db, session_orm.id, character_id=character.id)
    session_orm.character_id = character.id
```

`character_id` попадает в `chat_sessions` один раз и больше не пересчитывается — смена `traffic_share`/`is_active` не перебрасывает активные сессии.

### Миграция `0005_phase2_ab_metrics.py` (реально применяемый SQL)

Только создание view. Никаких `ALTER TABLE` — все необходимые колонки есть с phase-0.

```sql
CREATE OR REPLACE VIEW ab_conversion_by_character AS
SELECT
    c.id   AS character_id,
    c.name AS character_name,
    COUNT(DISTINCT fe_greeting.session_id) AS greetings,
    COUNT(DISTINCT fe_intent.session_id)   AS intent_identified,
    COUNT(DISTINCT fe_nego.session_id)     AS time_negotiation,
    COUNT(DISTINCT fe_success.session_id)  AS success,
    COUNT(DISTINCT fe_dropout.session_id)  AS dropout,
    ROUND(
        COUNT(DISTINCT fe_success.session_id)::NUMERIC
        / NULLIF(COUNT(DISTINCT fe_greeting.session_id), 0) * 100, 2
    ) AS greeting_to_success_pct
FROM characters c
LEFT JOIN funnel_events fe_greeting ON fe_greeting.stage = 'greeting'
    AND (fe_greeting.metadata->>'character_id')::INT = c.id
LEFT JOIN funnel_events fe_intent   ON fe_intent.stage = 'intent_identified'
    AND (fe_intent.metadata->>'character_id')::INT = c.id
LEFT JOIN funnel_events fe_nego     ON fe_nego.stage = 'time_negotiation'
    AND (fe_nego.metadata->>'character_id')::INT = c.id
LEFT JOIN funnel_events fe_success  ON fe_success.stage = 'success'
    AND (fe_success.metadata->>'character_id')::INT = c.id
LEFT JOIN funnel_events fe_dropout  ON fe_dropout.stage = 'dropout'
    AND (fe_dropout.metadata->>'character_id')::INT = c.id
WHERE c.is_shadow = FALSE
GROUP BY c.id, c.name;
```

`downgrade()` — `DROP VIEW IF EXISTS ab_conversion_by_character`.

### character_id в metadata funnel_events

`app/pipeline/logger.py::log_event` при каждой смене stage / терминальном stage вызывает:

```python
await db_ops.insert_funnel_event(
    db,
    session_id=ctx.session_id,
    stage=new_stage,
    metadata={
        "prev_stage": old_stage,
        "character_id": ctx.character.id if ctx.character else None,
    },
)
```

View использует именно `metadata->>'character_id'` — форматы совпадают.

## Что проверено (по результатам этапа)

- [x] `pick_character_deterministic` — pure-функция, детерминированная по `user_id`. Unit-тесты в `tests/test_ab_routing.py` покрывают: равномерность распределения для равных весов, стабильность при повторном вызове, корректность весов по `traffic_share`.
- [x] Sticky bucket: при наличии `chat_sessions.character_id` выбор пропускается (`if not session_orm.character_id`) — смена `traffic_share`/`is_active` не перепривязывает активную сессию.
- [x] Фильтр shadow: `pick_character_deterministic` отбрасывает `is_shadow=True`; view фильтрует `WHERE c.is_shadow = FALSE`.
- [x] `SELECT * FROM ab_conversion_by_character` возвращает `character_id, character_name, greetings, intent_identified, time_negotiation, success, dropout, greeting_to_success_pct` для всех не-shadow characters.
- [x] `character_id` гарантированно в `funnel_events.metadata` (точка записи одна — `logger.log_event`).
- [x] Если активных не-shadow characters нет — `select_character_for_user` возвращает `None`, gate логирует `no_active_characters` и прекращает обработку события (fail-fast, не создаём сессию без character).

## Потенциальные ловушки (актуальные)

- **`traffic_share=0` у активного character** — интерпретируется как вес 1 (не ноль), чтобы не смешивать A/B-вес с флагом активности. Если нужно полностью исключить character из трафика — выставляйте `is_active=FALSE`, а не `traffic_share=0`.
- **View с LEFT JOIN’ами на 5 стадий funnel** — медленно на больших объёмах. Если событий >100k — заменить на materialized view + `REFRESH` в Celery beat (раз в 10 мин). На phase-2 обычный view достаточен.
- **Shadow-characters в активном трафике** — фильтр `is_shadow = FALSE` обязателен и в `list_active_characters` (через `get_active_characters(is_shadow=False)`), и во view.
- **`character_id` в metadata** — пишется только в `logger.log_event`. Любой новый путь записи `funnel_events` должен явно прокидывать `character_id`, иначе соответствующие строки не попадут в view.
- **Смена набора активных characters меняет total_weight и, как следствие, может переназначить bucket новым user'ам** — но не существующим (их закрепил `chat_sessions.character_id`). Ожидаемое поведение; для чистоты A/B во время эксперимента набор/веса не трогать.

## Что не делать в этом этапе

- **Не делай стат-значимость** (p-value, Bayesian) — сырые числа достаточны для MVP.
- **Не делай UI для A/B-панели** — phase-3.
- **Не автоматизируй «победителя»** — ручное решение оператором/владельцем.
- **Не меняй weighted algorithm** на случайный — детерминированность по `user_id` обязательна.
- **Не добавляй `ab_weight`** — канон `traffic_share` (schema.md + ADR-003), дубль-колонку не плодим.

## Коммит (как было)

```
feat: A/B метрики — детерминированный роутинг character по user_id + view конверсии

Sticky bucket: user_id % total_weight, weights = traffic_share*100 (NUMERIC(3,2)).
Вариант "ab_weight INT" из спеки заменён на существующий traffic_share
(канон schema.md + ADR-003) — не плодим дубль-колонку.
Фильтр "shadow_of IS NULL" читается как "is_shadow = false" (канон schema.md).
character_id сохраняется в chat_sessions — смена весов не переключает
активные сессии.

View ab_conversion_by_character: greeting/intent/nego/success/dropout +
greeting_to_success_pct per-character, фильтр is_shadow = false.

Stage: 2.4
```
