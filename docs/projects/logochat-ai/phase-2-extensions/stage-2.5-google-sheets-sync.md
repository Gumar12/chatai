# Этап 2.5: Google Sheets Sync — полная реализация

## Цель

Переписать `app/tasks/sync_sheets.py` из phase-1-заглушки в рабочую одностороннюю выгрузку: appointments и complaints из Postgres → два листа Google Sheet. Celery beat уже расписал `sync_appointments` и `sync_complaints` раз в 5 минут — оставляем это разделение. После этапа: владелец клиники видит свежие записи и жалобы в таблице без доступа к БД.

## Зависит от

- Этапы: phase-1 (`appointments`, `complaints` таблицы с `synced_to_sheets BOOLEAN`, CRUD), celery beat расписание.
- Документация:
  - [1-core/schema.md](../1-core/schema.md) — DDL `appointments` / `complaints`, колонка `synced_to_sheets`, индекс `idx_appointments_sync`
  - [1-core/state.md](../1-core/state.md) — канонический алгоритм sync (SELECT WHERE synced=false → append → UPDATE synced=true)
  - [3-yellow/integrations.md](../3-yellow/integrations.md) — Google Sheets: service account, scopes, rate limits, имена листов/колонок, retry-таблица
  - [2-red/rbac.md](../2-red/rbac.md) — хранение ключа сервис-аккаунта
  - [4-green/cicd.md](../4-green/cicd.md) — env-переменные `GOOGLE_SA_KEY_PATH`, `GOOGLE_SHEET_ID`

## Контекст (обязательно прочитать)

1. [1-core/schema.md](../1-core/schema.md) — таблицы `appointments`, `complaints`; колонка `synced_to_sheets` — источник правды.
2. [1-core/state.md](../1-core/state.md) §«sync_sheets.py» — пошаговый алгоритм, от которого **не отступаем**.
3. [3-yellow/integrations.md](../3-yellow/integrations.md) §«Google Sheets API (через gspread)» — структура листов, код service-account auth, обработка ошибок, batch-стратегия.
4. Существующий `app/tasks/celery_app.py` — beat-schedule `sync_appointments_every_5min` и `sync_complaints_every_5min` уже на месте.
5. Существующий `app/tasks/cleanup.py` — эталон паттерна «Celery sync task → asyncio.run → async DB».

## Файлы

### Будут изменены / созданы
- `app/tasks/sync_sheets.py` — полная реализация (две задачи: `sync_appointments`, `sync_complaints`).
- `app/integrations/__init__.py` — (НОВЫЙ) пустой пакет.
- `app/integrations/google_sheets.py` — (НОВЫЙ) обёртка над gspread: авторизация через service account, `get_spreadsheet`, `get_or_create_worksheet`, `append_rows_batch`. Имя модуля — по [integrations.md:13].
- `app/config.py` — добавить **только** `GOOGLE_SHEETS_ENABLED: bool = False`. Существующие `GOOGLE_SA_KEY_PATH`, `GOOGLE_SHEET_ID` **не переименовываем**.
- `.env.example` — добавить `GOOGLE_SHEETS_ENABLED=false`.

### НЕ трогаем
- **Схему БД** — `synced_to_sheets BOOLEAN` уже есть и в schema.md, и в `app/db/models.py`. Никаких новых колонок (`synced_at`, `updated_at`) и миграций.
- Имена env-переменных — `GOOGLE_SA_KEY_PATH` и `GOOGLE_SHEET_ID` уже канонические (cicd.md:77-78, rbac.md:23, config.py:48-49).
- `app/tasks/celery_app.py` beat-schedule — `sync_appointments` / `sync_complaints` раз в 5 мин уже настроены.
- Логику создания appointments / complaints — sync работает read-only с БД + флаг.
- `book_appointment`, `log_complaint` tools — без изменений.
- `requirements.txt` — `gspread>=6.1` и `google-auth>=2.35` уже есть.

## Что реализовать

### Структура Google Sheet (целевая)

По [integrations.md:321-324]:

**Лист `Appointments`:**
| created_at | client_name | ig_username | doctor | date | time | duration | status |

**Лист `Complaints`:**
| created_at | client_name | summary | resolved |

Заголовки пишутся один раз при первом sync (если лист пустой). Имена листов — **латиница**, как в integrations.md; не меняем.

### Стратегия: append-only через флаг `synced_to_sheets`

Канонический алгоритм из state.md:172-176:

```
rows = SELECT ... FROM appointments JOIN users ... JOIN doctors ...
       WHERE synced_to_sheets = false
       LIMIT 100
for row in rows:
    sheet.append_row(...)
UPDATE appointments SET synced_to_sheets = true WHERE id IN (...)
```

Те же шаги для `complaints` (JOIN на users для `client_name`).

**Почему append-only, а не «найти и обновить»:**
- schema.md / state.md фиксируют именно этот механизм;
- обновление статуса appointment *после* выгрузки в Sheets — отдельная фича, вне скоупа phase-2; при необходимости — новый stage, где явно меняется 1-core;
- index `idx_appointments_sync WHERE synced_to_sheets=false` построен под append-only.

### Формат данных

- `created_at` — конвертировать UTC → `settings.CLINIC_TZ` (Asia/Almaty), выводить ISO-строкой `YYYY-MM-DD HH:MM`.
- `date` / `time` appointment — ISO-строки (`2026-04-17`, `14:30`). Не используем Excel serial numbers.
- `client_name` — `users.name` или `"без имени"` при NULL (как в примере integrations.md:308).
- `ig_username` — из `users.metadata_->>'ig_username'` если есть, иначе `users.ig_user_id`.
- `doctor` — `doctors.name`.
- `status`, `resolved` — как есть.

### Обёртка `app/integrations/google_sheets.py`

Минимум API:
- `is_enabled() -> bool` — `settings.GOOGLE_SHEETS_ENABLED and settings.GOOGLE_SHEET_ID`.
- `get_spreadsheet()` — lazy singleton, авторизация `Credentials.from_service_account_file(settings.GOOGLE_SA_KEY_PATH, scopes=[…/spreadsheets])`, `open_by_key(settings.GOOGLE_SHEET_ID)`.
- `get_or_create_worksheet(spreadsheet, title: str, headers: list[str]) -> Worksheet` — если `WorksheetNotFound` → `add_worksheet` + `append_row(headers)`. Если лист пустой → пишем заголовки.
- `append_rows_batch(ws, rows: list[list])` — `ws.append_rows(rows, value_input_option="USER_ENTERED")`. Батч ≤ 100 строк.

Синхронные вызовы — gspread синхронный, Celery-таск сам изолирован (integrations.md:348-350).

### Задачи Celery

```python
# app/tasks/sync_sheets.py (эскиз)

@celery_app.task(bind=True, name="app.tasks.sync_sheets.sync_appointments",
                 max_retries=3, default_retry_delay=60)
def sync_appointments(self):
    if not google_sheets.is_enabled():
        log.info("sync_skipped", reason="disabled", target="appointments")
        return {"skipped": True}
    try:
        return asyncio.run(_sync_appointments())
    except gspread.exceptions.APIError as e:
        if getattr(e.response, "status_code", None) == 429:
            raise self.retry(exc=e, countdown=60 * (2 ** self.request.retries))
        if getattr(e.response, "status_code", None) == 403:
            log.error("sheets_forbidden", error=str(e))
            return {"error": "forbidden"}
        raise self.retry(exc=e)
```

Аналогично `sync_complaints`. Retry-параметры — по integrations.md:394-402 (`max_retries=3`, backoff `60/120/240`).

Поведение при `GOOGLE_SHEETS_ENABLED=false`: early-return без единого вызова Sheets API. Это нужно для dev / CI, где нет service-account ключа.

### Обработка ошибок

| Код | Действие |
|-----|----------|
| `APIError 429` (quota) | `self.retry(countdown=60 * 2**retries)`, max 3 |
| `APIError 403` (нет прав) | Log ERROR `sheets_forbidden` с инструкцией «расшарь Sheet с service-account email», **не** retry |
| `WorksheetNotFound` | `get_or_create_worksheet` создаёт — не долетает до task-level |
| `APIError 5xx` / network | `self.retry`, backoff по умолчанию |
| Прочие `Exception` | Log ERROR, не retry — следующий beat-tick попробует |

### Что с ручным редактированием Sheets

Если админ руками редактирует ячейку — она **не** перезапишется (append-only, мы не ищем строку по id). Это компромисс: источник правды — БД, но ручные пометки в Sheets сохранятся. Двусторонняя синхра — отдельная фича, не в этом этапе.

## Критерии приёмки

- [ ] `GOOGLE_SHEETS_ENABLED` появилось в `config.py` и `.env.example`, значение по умолчанию — `false`.
- [ ] `app/integrations/google_sheets.py` создан; содержит `is_enabled`, `get_spreadsheet`, `get_or_create_worksheet`, `append_rows_batch`.
- [ ] `app/tasks/sync_sheets.py` — две Celery-задачи с реальной логикой, паттерн `asyncio.run(_sync_*())` как в `cleanup.py`.
- [ ] `GOOGLE_SHEETS_ENABLED=false` → task early-return, нет вызовов Sheets API (ни импорт gspread-клиента, ни `open_by_key`).
- [ ] `GOOGLE_SHEETS_ENABLED=true` + пустой spreadsheet: первый прогон создаёт два листа с заголовками.
- [ ] Создаём appointment в БД → через ≤5 мин строка появляется в `Appointments`, поля соответствуют integrations.md:305-316.
- [ ] Повторный прогон **не** дублирует строку — `synced_to_sheets=true` после успешного append.
- [ ] Создаём complaint → строка в `Complaints`.
- [ ] Симуляция `APIError 429` → Celery retry с countdown ≥ 60 с.
- [ ] Симуляция `APIError 403` → лог `sheets_forbidden`, без retry, следующий beat-tick пробует снова.
- [ ] Batch ≤ 100 строк за `append_rows` вызов.
- [ ] Timezone: `created_at` в листе в `Asia/Almaty`, не UTC.

## Потенциальные ловушки

- **Google Sheets quota** — 60 requests/minute/user. Используем `append_rows` (batch), не `append_row` в цикле.
- **Service account не имеет доступа** — README / `.env.example` должны указать: Sheet нужно расшарить с `<service_account_email>@project.iam.gserviceaccount.com` как Editor. Легко пропустить → получим 403.
- **credentials.json в репо** — КРИТИЧНО: файл в `.gitignore`, путь через `GOOGLE_SA_KEY_PATH`. Не коммитить.
- **Race**: между `SELECT WHERE synced_to_sheets=false` и `UPDATE SET synced_to_sheets=true` новая запись может быть добавлена — её подхватит следующий tick, всё нормально (append-only безопасно).
- **Длинные транзакции**: не держим БД-сессию открытой во время вызова Google API. Сначала читаем LIMIT 100 и закрываем сессию-чтение, затем пишем в Sheets, затем открываем новую сессию для UPDATE. Иначе gspread таймаут блокирует connection pool.
- **Celery-таск sync, БД — async**: используем `asyncio.run(...)` как в `cleanup.py`. Один вызов `init_engine()` → `dispose_engine()` на таск.

## Что не делать в этом этапе

- **Не менять схему БД** — никаких `synced_at`, `updated_at`, триггеров. Источник правды — 1-core/schema.md.
- **Не переименовывать env-переменные** (`GOOGLE_SA_KEY_PATH`, `GOOGLE_SHEET_ID`) — работающий config не ломаем.
- **Не объединять две задачи в одну** — beat-schedule уже настроен на раздельные, и так разнесена нагрузка.
- **Не добавлять daily full-resync** — append-only + флаг самодостаточны.
- **Не делать двустороннюю синхронизацию** — отдельная фича, риск конфликтов.
- **Не делать UI настройки spreadsheet_id** — через env.
- **Не добавлять новые листы** (funnel, shadow_evaluations) — материал для phase-3 admin panel.
- **Не писать тесты** — тесты Sheets требуют живого Google API; unit-моки — отдельный вопрос, в рамках stage-2.6 verification.

## Коммит

```
feat: Google Sheets sync — appointments + complaints

Append-only выгрузка раз в 5 минут (Celery beat), флаг synced_to_sheets.
Service account auth, два листа (Appointments/Complaints), батч append_rows.
GOOGLE_SHEETS_ENABLED=false по умолчанию — early-return для dev/CI.

Stage: 2.5
```
