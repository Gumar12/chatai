# Фаза 2: Расширения — Shadow, A/B, Sheets, умная маршрутизация

## Цель

Расширить работающий MVP phase-1: добавить LLM-intent-classifier с эскалацией, реализацию DeepSeek-провайдера (основной LLM проекта), полноценный shadow mode с shadow_evaluations, A/B метрики per-character, односторонюю выгрузку в Google Sheets. После этой фазы: можно параллельно тестировать разные характеры на живом трафике, измерять конверсию, владелец клиники видит записи и жалобы в Google Таблицах.

## Границы

**В скоупе:**
- LLM-intent-classifier (nano-LLM поверх keyword-matcher) + эскалация горячих/срочных → alert_admin + `bot_status=paused`
- DeepSeek-провайдер (реализация `DeepSeekProvider`) + config-переключатель: DeepSeek становится primary
- Shadow mode полная реализация: `run_shadow` сравнивает основной и shadow-character, запись в `shadow_evaluations`
- A/B метрики: характеры выбираются из БД по правилу (user_id % N), funnel-конверсия per-character через SQL view
- Google Sheets sync: реализация `sync_sheets` для appointments + complaints (Celery beat каждые 5 минут)

**Вне скоупа (откладывается):**
- **Anthropic-провайдер** — отменён, проект работает только на DeepSeek (+ унаследованный OpenAI из phase-1 как fallback, без активной работы)
- **Admin panel (web UI)** → phase-3 (отдельная когнитивная зона: FastAPI + фронт)
- **Whisper / аудио** → phase-3
- **Реал-тайм мониторинг диалогов** → phase-3

## Этапы

| #   | Этап                                                                  | Зависит от | Время | Статус |
|-----|-----------------------------------------------------------------------|------------|-------|--------|
| 2.1 | [llm-intent-classifier — nano-LLM + эскалация](stage-2.1-llm-intent-classifier.md) | phase-1    | M     | ⏸ pending |
| 2.2 | [deepseek-provider — реализация + primary переключатель](stage-2.2-deepseek-provider.md) | phase-1    | M     | ✅ done |
| 2.3 | [shadow-mode-full — сравнение характеров, запись evaluations](stage-2.3-shadow-mode-full.md) | 2.2        | L     | ⏸ pending |
| 2.4 | [ab-metrics — характеры из БД, funnel per-character](stage-2.4-ab-metrics.md) | 2.3        | M     | ⏸ pending |
| 2.5 | [google-sheets-sync — sync_sheets полностью](stage-2.5-google-sheets-sync.md) | phase-1    | M     | ⏸ pending |
| 2.6 | [verification — e2e фазы](stage-2.6-verification.md)                 | 2.1–2.5    | S     | ⏸ pending |

S = до 1ч, M = 1–3ч, L = 3+ч.

## Порядок

```
phase-1 (done)
   ├── 2.1 intent-classifier  ──┐
   ├── 2.2 deepseek-provider ───┤
   │        │                    │
   │        └── 2.3 shadow-full ─┤
   │              │              │
   │              └── 2.4 ab ────┤
   │                             │
   └── 2.5 sheets-sync ──────────┤
                                 │
                         2.6 verification
```

2.1, 2.2, 2.5 — независимы, могут идти параллельно. 2.3 зависит от 2.2 (shadow гоняет второй вызов DeepSeek). 2.4 зависит от 2.3 (evaluations нужны для метрик).

## Критерий завершения фазы

- [ ] Все этапы 2.1–2.5 прошли свои критерии приёмки
- [ ] stage-2.6-verification.md пройден
- [ ] Intent-classifier: «горячий» клиент (по hot.txt + LLM-escalation) → alert_admin вызван, сессия `paused`
- [ ] DeepSeek: `provider=deepseek` в `character.llm_config` → реальный ответ от DeepSeek API
- [ ] Shadow: два character'а активны (`main` + `shadow`) → после каждого call_llm запись в `shadow_evaluations` с обоими ответами
- [ ] A/B: SQL-запрос показывает конверсию `greeting → success` отдельно для каждого character
- [ ] Sheets sync: после appointment запись появляется в Google Sheet через ≤5 мин (Celery beat)
- [ ] Complaint: запись появляется в отдельном листе Google Sheets
- [ ] CONTEXT.md обновлён: «Фаза 2 завершена»

## Связи с документацией

- Следует: [CONTEXT.md](../CONTEXT.md), [2-red/core-logic.md](../2-red/core-logic.md) (shadow, logger, intent), [3-yellow/integrations.md](../3-yellow/integrations.md) (DeepSeek, Google Sheets), [1-core/schema.md](../1-core/schema.md) (shadow_evaluations, characters), [5-decisions/ADR-007-shadow-mode.md](../5-decisions/ADR-007-shadow-mode.md), [5-decisions/ADR-008-intent-classifier-escalation.md](../5-decisions/ADR-008-intent-classifier-escalation.md)
- Опирается на: phase-1 (работающий pipeline, OpenAIProvider как эталон, характеры в БД, characters.shadow_of колонка)
- Создаёт базу для: phase-3 (admin panel читает shadow_evaluations + funnel_events для UI)

## Deliverable

```
logochat-ai/
├── app/
│   ├── pipeline/
│   │   ├── intent.py            — расширяется: + LLM-escalator
│   │   ├── providers/
│   │   │   └── deepseek.py      — (НОВЫЙ) DeepSeekProvider
│   │   └── shadow.py            — (НОВЫЙ / переписан) run_shadow + запись в shadow_evaluations
│   ├── notifications.py         — расширяется: alert_admin для горячих клиентов
│   └── tasks/
│       ├── shadow.py            — (ПЕРЕПИСАН) run_shadow(session_id, original_response)
│       └── sync_sheets.py       — (ПЕРЕПИСАН) полная реализация
├── migrations/versions/
│   └── XXXX_phase2_metrics_view.py  — SQL view ab_conversion_by_character
├── data/keywords/
│   └── hot.txt                  — (уже есть из phase-1, может дополняться)
└── tests/
    ├── test_intent_classifier.py
    ├── test_deepseek_provider.py
    ├── test_shadow.py
    └── test_sheets_sync.py
```
