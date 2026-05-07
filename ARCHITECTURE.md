# Backend Architecture Reference

Detailed folder-by-folder guide for the backend repository.

## Top-Level Layout

```text
backend/
  manage.py
  requirements.txt
  .env.example
  README.md
  ARCHITECTURE.md
  server/
  api/
```

## Root Files

- `manage.py` — Django management entrypoint.
- `requirements.txt` — Python dependency lock baseline for runtime and tooling.
- `.env.example` — environment variable template for local/prod setup.
- `README.md` — operational guide (setup, run, deployment).
- `ARCHITECTURE.md` — this deep architecture map.

## `server/` (Django Project Config)

- `server/settings.py`
  - central runtime config
  - env loading, security flags, DB/cache/celery/openai/webhook settings
  - REST framework defaults, throttling, CORS/CSRF, static/media.
- `server/urls.py`
  - root URL wiring (includes `api/urls.py`, docs/admin if configured).
- `server/celery.py`
  - Celery app initialization and task auto-discovery.
- `server/asgi.py`, `server/wsgi.py`
  - process entrypoints for ASGI/WSGI servers.
- `server/__init__.py`
  - celery app import exposure.

## `api/` (Business Domain)

### Core module files

- `api/apps.py` — app config and startup hooks.
- `api/admin.py` — Django admin registrations.
- `api/urls.py` — API router and endpoint paths.
- `api/signals.py` — model signal handlers for cache/derived-state consistency.
- `api/throttles.py` — scoped DRF throttle classes.
- `api/middleware.py` — request metrics instrumentation middleware.

### `api/models/` (Data model layer)

- `expense.py` — canonical expense entity and core schema.
- `budget.py` — budget limits by category/period.
- `whatsapp.py` — phone/session linkage for WhatsApp integration.
- `faiss_index.py` — user FAISS metadata tracking.
- `analytics.py` — persisted analytics cache rows.
- `ai_usage.py` — per-user/day AI usage accounting and guardrail data.
- `__init__.py` — model exports.

### `api/serializers/` (API contract layer)

- `expense.py` — expense request/response validation + representation.
- `budget.py` — budget serialization with computed fields (spent/progress/status).
- `__init__.py` — serializer exports.

### `api/views/` (HTTP controller layer)

- `expense.py`
  - expense CRUD + custom actions
  - AI endpoints (`ask`, `ask_stream`, insights, recurring)
  - upload/reparse flows
  - webhook trust checks
  - health endpoint.
- `budget.py` — budget CRUD and period-aware spend aggregation context.
- `auth.py` — JWT views with throttle wrappers.
- `__init__.py` — view exports.

### `api/utils/` (Service/helper layer)

- `expense_parser.py`
  - multimodal parsing (text/image/pdf/voice transcript path)
  - OCR/vision and extraction normalization.
- `rag_engine.py`
  - analytics query interpretation + response generation
  - stream and non-stream answer paths.
- `faiss_engine.py`
  - per-user FAISS index create/load/save/search/rebuild lifecycle.
- `ai_usage.py`
  - daily request/token accounting and limit enforcement.
- `evolution_service.py`
  - outbound/inbound WhatsApp gateway helpers.
- `openai_client.py`
  - OpenAI client construction wrapper.
- `recurring.py`
  - recurring expense detection heuristics.
- `common.py`
  - shared utility primitives (digits normalization, image compression, cache keys, etc.).

### `api/async_task/` (Background jobs)

- `expense_tasks.py`
  - webhook message processing pipeline
  - cache warming/rebuild tasks
  - budget alert dispatch logic.

### `api/management/commands/` (Ops scripts)

- `setup_whatsapp.py` — integration bootstrap helper.
- `seed_expenses.py` — local/demo data generator.

### `api/tests/` (Regression gates)

- `test_budget_periods.py` — budget period correctness coverage.
- `test_webhook_security.py` — webhook trust/replay tests.

### `api/migrations/` (Schema history)

- `0001_initial.py`, `0002_budget.py`, `0003_aiusagedaily.py` — DB evolution timeline.

## Request Flow (High Level)

1. Request hits DRF view.
2. Serializer validates input/output schema.
3. View delegates business logic to utility/service layer.
4. Model write/read occurs (MySQL) and/or cache lookup (Redis).
5. Async work is queued to Celery where needed.
6. Signals maintain cache and derived consistency after model mutations.
7. Response is returned to client (JSON/SSE/CSV as appropriate).

## Functionality → Module Placement (Where To Edit)

| Functionality | Primary Files | What To Update |
|---|---|---|
| Auth login/refresh/verify | `api/views/auth.py`, `api/urls.py`, `server/settings.py` | Auth view behavior, throttle scope, auth route wiring |
| Expense CRUD/filter behavior | `api/views/expense.py`, `api/serializers/expense.py`, `api/models/expense.py` | Validation, query filters, output schema |
| Receipt OCR parsing | `api/utils/expense_parser.py`, `api/views/expense.py` | Prompt/normalization logic, upload/reparse flow |
| WhatsApp webhook ingestion | `api/views/expense.py`, `api/async_task/expense_tasks.py`, `api/utils/evolution_service.py` | Signature trust, payload parsing, async processing |
| AI analytics answer quality | `api/utils/rag_engine.py`, `api/utils/faiss_engine.py`, `api/utils/ai_usage.py` | Context construction, retrieval, guardrails |
| FAISS index lifecycle | `api/utils/faiss_engine.py`, `api/models/faiss_index.py` | Locking, indexing, metadata consistency |
| Budget math and alerts | `api/views/budget.py`, `api/serializers/budget.py`, `api/async_task/expense_tasks.py` | Period spend logic, status computation, alert rules |
| Cache invalidation behavior | `api/signals.py`, `api/utils/common.py` | Cache key strategy and invalidation triggers |
| Request throttling | `api/throttles.py`, `server/settings.py` | New throttle classes/scopes and rate values |
| Health/observability | `api/views/expense.py` (`HealthView`), `api/middleware.py` | Probe fields, request metrics headers/logging |
| Admin visibility | `api/admin.py`, `api/models/*` | Admin list/filter/search and model registration |
| DB schema changes | `api/models/*`, `api/migrations/*` | Model field changes + new migration files |
| Tests/regression coverage | `api/tests/*` | Add tests near changed feature area |

## Change Playbook (Quick)

1. **Locate feature row** in the table above.
2. **Edit primary file first** (view/service/model depending on behavior).
3. **Update adjacent contract files**:
   - model change → serializer + tests + migration
   - API behavior change → serializer + tests + docs
4. **Run checks**:
   - `python manage.py check`
   - `python manage.py test`
5. **If async involved**, validate worker path (`api/async_task/expense_tasks.py`) and retries.

## Ownership By Layer

- **Transport/API layer:** `api/views/*`, `api/serializers/*`, `api/urls.py`
- **Business logic layer:** `api/utils/*`
- **Persistence layer:** `api/models/*`, `api/migrations/*`
- **Async/integration layer:** `api/async_task/*`, `api/utils/evolution_service.py`
- **Platform/runtime layer:** `server/settings.py`, `api/middleware.py`, `api/throttles.py`
