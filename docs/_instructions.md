# Техническая документация — Главная инструкция

## Язык

Основной язык документации — **русский**. Технические термины (API, SSE, HWID, Tauri, FastAPI и т.д.) допустимы на английском.

## Назначение

Документация — единственный источник правды для ИИ-агента.

**Критерий качества:** агент должен предложить точный план реализации новой фичи (с именами функций, точками входа, HTML-элементами) **только по документации, без чтения исходного кода**.

Если для ответа на вопрос «куда вставить новую фичу?» агенту нужно читать код — документация неполная.

## Структура инструкций

| Файл | Назначение |
|------|-----------|
| `_instructions.md` | Ядро: структура, зоны, порядок чтения, правила (этот файл) |
| [`_detail-requirements.md`](_detail-requirements.md) | Что ОБЯЗАТЕЛЬНО должно быть в каждом файле зоны |
| [`_templates.md`](_templates.md) | Шаблоны-скелеты для каждого файла зоны |
| [`_checklist.md`](_checklist.md) | Чеклист валидации: «готово / не готово» |
| [`_workflows.md`](_workflows.md) | Workflow: создание доков с нуля по ТЗ, по существующему коду, обновление |
| [`_implementation.md`](_implementation.md) | Для ИИ-**планировщика**: как разбить спецификацию на фазы → этапы |
| [`_executor.md`](_executor.md) | Для ИИ-**исполнителя**: правила работы при выполнении одного `stage-*.md` |

## Reading order

When working with a project, ALWAYS read files in this order:

1. `CONTEXT.md` — read FIRST. Project goal, stack, constraints, current status.
2. `1-core/` — data foundation. Everything else depends on this.
3. `2-red/` — security and core business logic.
4. `3-yellow/` — frontend and integrations.
5. `4-green/` — CI/CD, monitoring.
6. `5-decisions/` — ADRs. Read when you need to understand WHY.
7. `glossary.md` — project-specific terms.

## Масштабирование

Не каждому проекту нужны все файлы. Правила:

- **CONTEXT.md + 1-core/ — фундамент. Создаются ВСЕГДА**, для любого проекта.
- Остальные зоны — по потребности. Если зона не отвечает на реальный вопрос проекта — не создавать пустой файл.
- Если пользователь говорит «не надо» — не создавать, не спорить.
- Для простых проектов (скрипт, парсер, утилита) — достаточно CONTEXT.md + core-logic.md + state.md. Не раздувать.

Агент **сам** оценивает сложность проекта и предлагает набор файлов. Не навязывает полную структуру маленькому проекту.

## Project structure (максимальная)

```
docs/projects/<project-name>/
│
├── CONTEXT.md                        ← entry point, read first (ОБЯЗАТЕЛЬНО)
│
├── 1-core/                           ← foundation (ОБЯЗАТЕЛЬНО)
│   ├── schema.md                     ← DB tables, data structures
│   ├── types.md                      ← API types + SSE/WS events + frontend contracts
│   └── state.md                      ← data lifecycle + call chains
│
├── 2-red/                            ← security + core logic (по потребности)
│   ├── rbac.md                       ← access matrix, auth, middleware
│   └── core-logic.md                 ← algorithms, module graph, function signatures
│
├── 3-yellow/                         ← frontend + integrations (по потребности)
│   ├── frontend.md                   ← screens, functions, HTML IDs, state
│   └── integrations.md               ← external APIs, protocols, auth
│
├── 4-green/                          ← deploy + observability (по потребности)
│   ├── cicd.md                       ← build, packaging, dev mode
│   └── monitoring.md                 ← logging, health checks
│
├── 5-decisions/                      ← architectural decisions (по потребности)
│   ├── ADR-001-<topic>.md
│   └── ...
│
└── glossary.md                       ← domain terms (по потребности)
```

## Zone dependency rules

- **1-core** — no dependencies. Foundation.
- **2-red** — depends on 1-core.
- **3-yellow** — depends on 1-core. Can be parallel with 2-red.
- **4-green** — depends on 2-red and 3-yellow.
- **5-decisions** — independent. ADRs anytime.

Cross-zone links: `See [schema.md](../1-core/schema.md)`.

## CONTEXT.md contents

Every project MUST have a CONTEXT.md with:

- **Project name and goal** — one paragraph
- **Tech stack** — table: layer → technology (with versions where critical)
- **Architecture diagram** — ASCII-art: processes, connections, protocols
- **Zone map** — files in each zone, one-line description per file
- **Project file structure** — tree of source directories and key files
- **Current status** — version, known bugs
- **Constraints** — platform, limits, non-negotiables

## ADR format

Each ADR answers:
- **What** decision was made
- **Why** (and what alternatives were rejected)
- **Consequences** — enables and limits

Naming: `ADR-NNN-<short-topic>.md`.

## Cross-project references

Link, don't duplicate: `See [docs/projects/other-project/1-core/schema.md]`.

## Agent behavior

- Read CONTEXT.md FIRST before any work.
- Follow zone dependency order.
- When adding a feature — identify zone, update relevant file.
- When a decision is made — create ADR.
- Keep CONTEXT.md up to date after changes.
- When ALL information is documented — act autonomously.

## Tools

- **MCP context7** — for library/framework docs. Always `resolve-library-id` first, then `query-docs`.
- **Sequential thinking** — for complex architectural decisions.
