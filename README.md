# Backend — Universal AI Expense Platform

Production-ready Django backend for expense ingestion, AI extraction, analytics, WhatsApp automation, and vector retrieval.

## Architecture

```text
Clients (Web + WhatsApp)
        |
        v
   Django/DRF API  ---> Redis cache
        |                 |
        |                 v
        |            Celery workers
        v                 |
      MySQL <------ async tasks
        |
        v
   FAISS per-user vectors
        |
        v
     OpenAI services
```

## Stack

- Python 3.13
- Django 6 + Django REST Framework
- JWT auth (`simplejwt`)
- MySQL
- Redis
- Celery
- OpenAI (chat/vision/whisper/embeddings)
- FAISS

## Folder Architecture (What is used for what)

```text
backend/
  manage.py
  requirements.txt
  .env.example
  server/
    settings.py         # runtime config, security, db/cache/celery/openai
    urls.py             # root route wiring (/admin, /api, docs)
    celery.py           # celery app bootstrap
    asgi.py / wsgi.py   # process entrypoints
  api/
    apps.py             # app startup hooks
    urls.py             # API routes
    admin.py            # Django admin registrations
    throttles.py        # scoped throttle classes
    middleware.py       # request latency/request-id headers
    signals.py          # cache invalidation + side effects on save/delete
    models/
      expense.py        # core expense entity
      budget.py         # budget limits and period metadata
      whatsapp.py       # whatsapp user/session mapping
      faiss_index.py    # FAISS metadata tracking
      analytics.py      # persisted analytics cache
      ai_usage.py       # per-user/day AI usage accounting
    serializers/
      expense.py        # API contract for expense endpoints
      budget.py         # API contract for budgets + computed fields
    views/
      expense.py        # CRUD + upload/reparse + ask/stream + health + webhook
      budget.py         # budget endpoints and spend aggregation context
      auth.py           # throttled JWT views
    utils/
      expense_parser.py # OCR/text/voice/pdf parsing pipeline
      rag_engine.py     # analytics answer generation + stream path
      faiss_engine.py   # vector index lifecycle
      ai_usage.py       # usage guardrails/recording
      recurring.py      # recurring pattern detection
      evolution_service.py # WhatsApp gateway integration helpers
      openai_client.py  # OpenAI client wrapper
      common.py         # shared helpers/constants
    async_task/
      expense_tasks.py  # webhook processing, alerts, rebuild/cache jobs
    management/commands/
      setup_whatsapp.py # integration bootstrap
      seed_expenses.py  # demo/test data
    tests/
      test_webhook_security.py
      test_budget_periods.py
    migrations/         # schema history
```

## Functionality → Module Placement (Where to edit)

| Functionality | Edit here first | Also review |
|---|---|---|
| Auth token behavior | `api/views/auth.py` | `api/urls.py`, `server/settings.py` |
| Expense CRUD/filter rules | `api/views/expense.py` | `api/serializers/expense.py`, `api/models/expense.py` |
| Receipt OCR/reparse behavior | `api/utils/expense_parser.py` | `api/views/expense.py`, `api/async_task/expense_tasks.py` |
| AI answer quality/streaming | `api/utils/rag_engine.py` | `api/views/expense.py`, `api/utils/faiss_engine.py` |
| FAISS indexing/search | `api/utils/faiss_engine.py` | `api/models/faiss_index.py` |
| Webhook trust/processing | `api/views/expense.py` | `api/async_task/expense_tasks.py`, `api/utils/evolution_service.py` |
| Budget calculations/alerts | `api/views/budget.py` | `api/serializers/budget.py`, `api/async_task/expense_tasks.py` |
| Cache consistency | `api/signals.py` | `api/utils/common.py` |
| Throttling rules | `api/throttles.py` | `server/settings.py` |
| Health/telemetry | `api/middleware.py`, `api/views/expense.py` | `server/settings.py` |
| DB schema change | `api/models/*` | `api/migrations/*`, serializers/tests |

## Routes

Root Django routes:
- `/admin/`
- `/api/`
- `/api/schema/`
- `/api/docs/`

API routes under `/api`:
- `/auth/token/`, `/auth/token/refresh/`, `/auth/token/verify/`
- `/expenses/`, `/expenses/upload_receipt/`, `/expenses/{id}/reparse/`
- `/expenses/ask/`, `/expenses/ask_stream/`
- `/expenses/analytics/`, `/expenses/insights/`, `/expenses/recurring/`, `/expenses/export/`
- `/budgets/`
- `/webhook/whatsapp/`
- `/health/`

Static/media:
- Development: Django can serve `/static/` and `/media/` when `DEBUG=True`
- Production: Nginx should serve `/static/` and `/media/`

## Environment

```bash
cp .env.example .env
```

Critical groups:
- Django: `ENVIRONMENT`, `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_BASE_URL`
- DB: `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`
- Redis/Celery: `REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`
- OpenAI: `OPENAI_API_KEY`, `OPENAI_CHAT_MODEL`, `OPENAI_EMBEDDING_MODEL`, `OPENAI_EMBEDDING_DIM`, `OPENAI_WHISPER_MODEL`
- Limits: `AI_DAILY_REQUEST_LIMIT`, `AI_DAILY_TOKEN_LIMIT`
- Integration: `EVOLUTION_API_URL`, `EVOLUTION_API_KEY`, `EVOLUTION_INSTANCE_NAME`, `EVOLUTION_WEBHOOK_SECRET`, `WEBHOOK_REQUIRE_SIGNATURE`, `WEBHOOK_MAX_SKEW_SECONDS`

## Local Development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Celery worker:

```bash
source .venv/bin/activate
celery -A server worker -l info -Q high,default,low
```

## Quality Checks

```bash
python manage.py check
python manage.py test
python manage.py test api.tests.test_budget_periods api.tests.test_webhook_security
```

## Production Steps (Gunicorn + Nginx)

Assumptions:
- App path: `/srv/backend`
- Gunicorn socket: `/run/gunicorn-backend.sock`

1) Install system packages:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip nginx redis-server
```

2) Setup app:

```bash
cd /srv/backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check
```

3) Create Gunicorn service (`/etc/systemd/system/gunicorn-backend.service`):

```ini
[Unit]
Description=Gunicorn backend
After=network.target

[Service]
User=www-data
Group=www-data
WorkingDirectory=/srv/backend
EnvironmentFile=/srv/backend/.env
ExecStart=/usr/bin/bash -lc 'source /srv/backend/.venv/bin/activate && gunicorn server.wsgi:application --bind unix:/run/gunicorn-backend.sock --workers 3 --timeout 120'
Restart=always

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now gunicorn-backend
sudo systemctl status gunicorn-backend
```

4) Nginx server block:

```nginx
server {
    listen 80;
    server_name example.com;

    location /api/ {
        include proxy_params;
        proxy_pass http://unix:/run/gunicorn-backend.sock:;
    }

    location /admin/ {
        include proxy_params;
        proxy_pass http://unix:/run/gunicorn-backend.sock:;
    }

    location /static/ { alias /srv/backend/staticfiles/; }
    location /media/  { alias /srv/backend/media/; }
}
```

```bash
sudo ln -sf /etc/nginx/sites-available/backend.conf /etc/nginx/sites-enabled/backend.conf
sudo nginx -t
sudo systemctl reload nginx
```

5) HTTPS:

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d example.com
sudo certbot renew --dry-run
```

## Production Checklist

- [ ] `ENVIRONMENT=production`
- [ ] `DJANGO_DEBUG=False`
- [ ] Strong `DJANGO_SECRET_KEY`
- [ ] Correct `DJANGO_ALLOWED_HOSTS`
- [ ] Webhook signature verification enabled
- [ ] Redis + Celery healthy
- [ ] Gunicorn + Nginx active
- [ ] SSL enabled and renewal tested
