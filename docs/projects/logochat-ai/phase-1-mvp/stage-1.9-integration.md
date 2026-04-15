# Этап 1.9: Integration — сквозной тест через ngrok

## Цель

Протестировать полный end-to-end цикл: реальное сообщение в Instagram DM → webhook → pipeline → ответ в Instagram. Также: базовые автотесты для критических модулей. После этого этапа: MVP работает и готов к демонстрации.

## Зависит от

- Этапы: 1.8 (все Celery-задачи готовы, pipeline работает)
- Необходимо: аккаунт Meta Developer, Instagram Business/Creator аккаунт, ngrok

## Контекст (обязательно прочитать)

1. [CONTEXT.md](../CONTEXT.md) — план запуска (первый день), ограничения
2. [4-green/cicd.md](../4-green/cicd.md) — ngrok конфиг
3. [2-red/rbac.md](../2-red/rbac.md) — настройка Meta App, получение токенов

## Подготовка (ручные шаги)

### Meta App Setup
1. Зайти в [Meta for Developers](https://developers.facebook.com/)
2. Создать Business App → добавить продукт Instagram
3. Привязать Instagram Business/Creator аккаунт
4. Получить Page Access Token → записать в `.env` как `META_PAGE_ACCESS_TOKEN`
5. Записать App Secret → `.env` как `META_APP_SECRET`
6. Выбрать Verify Token (любая строка) → `.env` как `META_VERIFY_TOKEN`

### ngrok
1. Установить ngrok, записать `NGROK_AUTHTOKEN` в `.env`
2. `docker compose --profile dev up -d` → ngrok контейнер стартует
3. Получить публичный URL: `curl http://localhost:4040/api/tunnels` → `public_url`
4. В Meta App Dashboard → Webhook → указать `{ngrok_url}/webhook` + verify_token

## Тест-план (ручной)

### Smoke-тесты (все обязательные)

| # | Сценарий | Ожидание | Как проверить |
|---|---------|----------|---------------|
| 1 | Отправить "Привет" в DM | Бот отвечает с паузой (typing → текст) | Instagram DM |
| 2 | Отправить два сообщения за 2 сек | Бот ответил один раз на склеенный текст | Instagram DM + logs |
| 3 | Спросить "Хочу записаться на завтра в 10:00" | Бот вызывает check_availability → предлагает слот | Instagram DM |
| 4 | Подтвердить запись (нажать Quick Reply) | Бот вызывает book_appointment → подтверждение | Instagram DM + `SELECT * FROM appointments` |
| 5 | Попробовать записать на тот же слот другого | Бот предлагает альтернативу | Instagram DM |
| 6 | Написать "У меня жалоба, плохой сервис" | Бот замолкает, запись в complaints | `SELECT * FROM complaints`, session.bot_status='complaint' |
| 7 | Админ пишет "/bot off" | Бот молчит на последующие сообщения | Instagram DM |
| 8 | Админ пишет "/bot on" | Бот возобновляет ответы | Instagram DM |
| 9 | Админ отвечает вручную (is_echo) | Бот замирает на этом клиенте | Logs: "bot_paused" |
| 10 | Подождать 3+ часа (или уменьшить countdown для теста) | Бот присылает мягкое напоминание | Instagram DM |

### Проверка данных

| Запрос | Ожидание |
|--------|----------|
| `SELECT * FROM funnel_events ORDER BY created_at` | Видны переходы: greeting → intent_identified → time_negotiation → ... |
| `SELECT * FROM messages WHERE session_id=1 ORDER BY created_at` | Полная история диалога (user + assistant) |
| `SELECT * FROM appointments` | Записи на приём |
| `SELECT * FROM complaints` | Жалобы |
| Логи app: `docker compose logs app --tail=100` | Нет ERROR, есть stage_transition, intent_classified |
| Логи worker: `docker compose logs worker --tail=100` | process_debounced executed, нет ошибок |

## Автотесты

### Будут созданы
- `tests/conftest.py` — фикстуры: async session, test client, mocked Instagram API
- `tests/test_webhook.py` — GET verify, POST HMAC check, POST с невалидной подписью
- `tests/test_gate.py` — дедуп, is_echo, bot_commands, bot_status check
- `tests/test_tools.py` — check_availability, book_appointment race condition

### Что покрыть автотестами

**Минимум для phase-1 (критические пути):**

1. **Webhook HMAC** — валидная подпись → 200, невалидная → 403
2. **Gate дедуп** — один и тот же mid дважды → второй вызов возвращает None
3. **Gate /bot off** — текст "/bot off" от admin → bot_status='paused'
4. **Tools book_appointment** — INSERT + UNIQUE constraint → SlotTakenError при конфликте
5. **Tools check_availability** — holiday → clinic_closed

**Фреймворк:** pytest + pytest-asyncio + httpx (TestClient)

**Мок внешних API:**
- Instagram API: `httpx.MockTransport` или `respx`
- OpenAI API: `unittest.mock.AsyncMock` на provider.generate

## Критерии приёмки

Эти критерии == критерии завершения всей фазы 1:

- [ ] ngrok → Meta → POST /webhook → бот отвечает в Instagram DM
- [ ] Debounce: 2 сообщения за 2с → один ответ на склеенный текст
- [ ] Tool check_availability → реальная проверка расписания из БД
- [ ] Tool book_appointment → запись в appointments, подтверждение клиенту
- [ ] Повторная запись на тот же слот → "время занято", предложение альтернативы
- [ ] log_complaint → complaints + bot_status='complaint' + бот молчит
- [ ] /bot off → бот молчит, /bot on → бот отвечает
- [ ] is_echo → бот замирает на клиенте
- [ ] Followup через 3ч → мягкое напоминание (тест с уменьшенным countdown)
- [ ] funnel_events показывают переходы стадий
- [ ] `pytest tests/` — все тесты проходят
- [ ] Нет ERROR в логах app и worker при нормальном сценарии
- [ ] CONTEXT.md обновлён: «Фаза 1 завершена»

## Заметки для реализации

- Для быстрого тестирования followup: временно уменьшить countdown до 30 сек, после теста вернуть 10800
- Instagram API в тестовом режиме может ограничивать скорость — делать паузы между тестами
- Meta webhook верификация: при первой подписке Meta пошлёт GET, потом начнёт слать POST
- Логи: `docker compose logs -f app worker` для live-наблюдения
