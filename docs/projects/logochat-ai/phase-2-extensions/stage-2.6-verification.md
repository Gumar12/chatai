# Этап 2.6: Verification — e2e-проверка phase-2

## Цель

Прогнать smoke-тесты фазы 2 на живой системе (локально через ngrok + реальный DeepSeek + тестовый Google Sheet), убедиться, что все фичи 2.1–2.5 работают вместе. Обновить статусы в README и CONTEXT.md.

## Предусловие — все этапы фазы в статусе done

По [phase-2-extensions/README.md](README.md):

- [ ] 2.1 llm-intent-classifier → ✅ done
- [ ] 2.2 deepseek-provider → ✅ done
- [ ] 2.3 shadow-mode-full → ✅ done
- [ ] 2.4 ab-metrics → ✅ done
- [ ] 2.5 google-sheets-sync → ✅ done

Если хотя бы один в `pending` — **не запускать 2.6**. Сначала закрыть пропущенный этап.

## Зависит от

- Этапы: 2.1, 2.2, 2.3, 2.4, 2.5 — все done.
- Документация: [README.md этой фазы](README.md), [CONTEXT.md](../CONTEXT.md), [1-core/schema.md](../1-core/schema.md) (актуальные имена колонок `characters`).

## Контекст (обязательно прочитать)

1. [phase-2-extensions/README.md](README.md) — критерии завершения фазы.
2. [CONTEXT.md](../CONTEXT.md) — секция «Текущий статус».
3. [1-core/schema.md](../1-core/schema.md) + `app/db/models.py` — реальные имена колонок таблицы `characters` (`is_active`, `is_shadow`, `traffic_share`). Stage-2.3/2.4 упоминают `shadow_of`/`ab_weight`; на момент исполнения 2.6 опираться на то, что реально есть в `models.py` после 2.4.

## Требования к стенду

- Локальная БД Postgres с применёнными миграциями всех этапов фазы 2.
- Redis + Celery worker + Celery beat запущены.
- `ngrok` туннель на FastAPI (для Instagram webhook) **или** Telegram-транспорт как альтернативный канал.
- `DEEPSEEK_API_KEY` — реальный рабочий ключ.
- Google Sheets: service-account JSON по пути `GOOGLE_SA_KEY_PATH`, тестовый Spreadsheet расшарен с email сервис-аккаунта, `GOOGLE_SHEET_ID` и `GOOGLE_SHEETS_ENABLED=true` в `.env`.
- Тестовый Instagram/Telegram аккаунт и админ-аккаунт (для проверки `is_echo` и `/bot on|off`).

Исполнитель 2.6 **не поднимает этот стенд сам** без явной команды пользователя — это ручной e2e, не автотест.

## Что проверить

### 1. Intent classifier + эскалация (2.1)

- [ ] Отправить DM: «у меня ребёнок не говорит совсем, срочно помогите» → сессия переводится в `bot_status=paused`, появляется запись в `admin_alerts`, пользователю отправлена фраза-заглушка.
- [ ] Отправить: «сколько стоит консультация?» → LLM-classifier сработал (лог с `intent_classifier_called=true`, label типа `price_question`), бот отвечает нормально.
- [ ] Отправить: «здравствуйте» → keyword-matcher не эскалирует, LLM классифицирует как `greeting`, бот отвечает.

### 2. DeepSeek primary (2.2)

- [ ] У активного основного character `llm_config->>'provider' = 'deepseek'`. Запрос:
  ```sql
  SELECT id, name, llm_config->>'provider' AS provider
  FROM characters
  WHERE is_active = true AND is_shadow = false;
  ```
  Все строки → `deepseek`.
- [ ] Отправить сообщение → логи показывают `provider=deepseek`, `model=deepseek-chat`.
- [ ] Tool call (например, check-schedule или book_appointment) → tool loop отработал, результат записан в БД.

### 3. Shadow mode (2.3)

- [ ] В `characters` есть хотя бы один shadow-персонаж (`is_active=true, is_shadow=true`); связь с main-character сделана способом, принятым в 2.3 (колонка или convention — см. stage-2.3 + `models.py`).
- [ ] Прогнать 5 сообщений → `SELECT COUNT(*) FROM shadow_evaluations` увеличился на 5.
- [ ] `SELECT COUNT(*) FROM appointments` не изменился из-за shadow (shadow не создаёт реальных записей — `dry_run=True` в tools).
- [ ] Сломать shadow (невалидный `llm_config`) → клиент всё равно получает ответ, в логах WARNING `shadow_failed`.

### 4. A/B метрики (2.4)

> Конкретные имена колонок (`traffic_share` vs `ab_weight`) — смотри в `app/db/models.py` **после** исполнения 2.4. Формулировка проверки — через интерфейс, не через внутренние имена.

- [ ] В БД как минимум два активных основных character (`is_active=true, is_shadow=false`) с ненулевым весом.
- [ ] 20 синтетических `user_id` через `select_character_for_user` → распределение между характерами примерно соответствует весам (±10%).
- [ ] Один и тот же `user_id` в 3 последовательных сессиях → один и тот же `character_id` (sticky-роутинг).
- [ ] VIEW/запрос A/B-конверсии (имя, закреплённое в 2.4) возвращает строки per-character со стадиями funnel.

### 5. Google Sheets sync (2.5)

- [ ] `.env`: `GOOGLE_SHEETS_ENABLED=true`, `GOOGLE_SHEET_ID` заполнен, key-файл на месте.
- [ ] Первый прогон `sync_appointments` / `sync_complaints` на пустом spreadsheet → созданы листы `Appointments` и `Complaints` с заголовками (по [3-yellow/integrations.md §«Структура листов»](../3-yellow/integrations.md)).
- [ ] Создать appointment через pipeline → через ≤5 мин строка появляется в `Appointments`; `SELECT synced_to_sheets FROM appointments WHERE id=<new>` = `true`.
- [ ] Создать complaint → строка в `Complaints`; `synced_to_sheets=true`.
- [ ] Повторный beat-tick **не дублирует** уже выгруженные строки.
- [ ] Поставить `GOOGLE_SHEETS_ENABLED=false` → лог `sync_skipped reason=disabled`, никаких обращений к Sheets API.
- [ ] **Append-only ограничение (явно):** изменение статуса appointment после первой выгрузки НЕ отражается в Sheets. Это не регрессия, это зафиксированное поведение в stage-2.5 по канону [state.md](../1-core/state.md). Если нужно двустороннее обновление — отдельная фича вне phase-2.

### 6. Регрессия phase-1

- [ ] Базовый сценарий (запись на приём) работает end-to-end через выбранный транспорт.
- [ ] `/bot off` заставляет бота молчать, `/bot on` возобновляет.
- [ ] `is_echo=true` от админа → сессия переходит в `paused`.
- [ ] Дожим (followup) через настроенный интервал по-прежнему приходит.

## Финальные действия

1. Проставить ✅ done всем этапам 2.1–2.5 в `phase-2-extensions/README.md` (если ещё не).
2. Обновить корневой `CLAUDE.md`: «Текущий этап» → «✅ Фаза 2 завершена. Готов к phase-3».
3. Обновить `CONTEXT.md` (секция «Текущий статус» / «План реализации») — фаза 2 помечена как завершённая, упомянуть ключевые deliverables (intent-эскалация, DeepSeek primary, shadow, A/B view, Sheets sync).
4. Коммит:
   ```
   chore: complete phase 2 verification

   Все критерии phase-2 пройдены: intent escalation, DeepSeek primary,
   shadow mode, A/B метрики, Google Sheets sync (append-only).
   Регрессия phase-1 чистая.

   Stage: 2.6
   ```

## Критерии приёмки

- [ ] Все 6 разделов выше пройдены (чек-боксы стоят по факту).
- [ ] Регрессия phase-1 не сломана.
- [ ] Статусы в README и CONTEXT.md / CLAUDE.md обновлены.
- [ ] Финальный коммит `chore: complete phase 2 verification` сделан.

## Что не делать в этом этапе

- **Не фиксить найденные баги в этом же коммите** — заводи отдельный `stage-2.N-bugfix` или запись в `QA-BUGS.md` (паттерн phase-1).
- **Не начинать phase-3.**
- **Не обновлять зоны документации** (1-core, 2-red и т.д.). Расхождение → TODO, отдельный этап.
- **Не помечать верификацию пройденной без реального прогона** — чекбоксы ставятся только по факту живых DM / SQL / Sheet-проверок. Автоматизировать эту страницу нельзя.
- **Не переименовывать env-переменные или колонки БД** «заодно» — это вне скоупа.

## Коммит

```
chore: complete phase 2 verification

Все критерии phase-2 пройдены: intent escalation, DeepSeek primary,
shadow mode, A/B метрики, Google Sheets sync (append-only).
Регрессия phase-1 чистая.

Stage: 2.6
```
