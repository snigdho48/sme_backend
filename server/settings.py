"""
Django settings for the Universal AI Expense & Receipt Management System.

Loads environment variables from a `.env` file at the project root using
python-dotenv. All secrets and integration endpoints (OpenAI, Evolution API,
MySQL, Redis) are read from the environment so the same code can run locally
and in production without modification.
"""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


def env(key: str, default: str | None = None) -> str | None:
    """Tiny helper around os.environ.get with a default fallback."""
    value = os.environ.get(key)
    if value is None or value == "":
        return default
    return value


def env_bool(key: str, default: bool = False) -> bool:
    raw = env(key)
    if raw is None:
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


ENVIRONMENT = (env("ENVIRONMENT", "development") or "development").lower()
IS_PRODUCTION = ENVIRONMENT in {"production", "prod", "staging"}

_fallback_secret = "django-insecure-fh+e1d^_(wbg)#(bknump$*92v(_clll-l-mjce(aiihvz&dme"
SECRET_KEY = env("DJANGO_SECRET_KEY", _fallback_secret)
if IS_PRODUCTION and (not SECRET_KEY or SECRET_KEY == _fallback_secret):
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be set to a strong value in production/staging."
    )

DEBUG = env_bool("DJANGO_DEBUG", not IS_PRODUCTION)
if IS_PRODUCTION and DEBUG:
    raise ImproperlyConfigured("DJANGO_DEBUG=True is not allowed in production/staging.")

ALLOWED_HOSTS = [
    h.strip()
    for h in env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if h.strip()
]

DJANGO_BASE_URL = env("DJANGO_BASE_URL", "http://localhost:8000")


# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third-party
    "rest_framework",
    "rest_framework_simplejwt",
    "corsheaders",
    "django_filters",
    "drf_spectacular",
    # Local apps
    "api",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "api.middleware.RequestMetricsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "server.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "server.wsgi.application"
ASGI_APPLICATION = "server.asgi.application"


# ---------------------------------------------------------------------------
# Database — MySQL via mysqlclient (sqlite fallback for dev convenience)
# ---------------------------------------------------------------------------
if env("DB_NAME"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.mysql",
            "NAME": env("DB_NAME"),
            "USER": env("DB_USER", "root"),
            "PASSWORD": env("DB_PASSWORD", ""),
            "HOST": env("DB_HOST", "127.0.0.1"),
            "PORT": env("DB_PORT", "3306"),
            "OPTIONS": {
                "charset": "utf8mb4",
                "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
            },
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }


AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Dhaka"
USE_I18N = True
USE_TZ = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# ---------------------------------------------------------------------------
# Static & Media
# ---------------------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"] if (BASE_DIR / "static").exists() else []

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
os.makedirs(MEDIA_ROOT, exist_ok=True)


# ---------------------------------------------------------------------------
# Django REST Framework + JWT + drf-spectacular
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
    # Throttling — guards expensive AI endpoints from accidental flood / abuse.
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.AnonRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        "user": "240/min",
        "anon": "60/min",
        "ai_ask": "30/min",
        "ai_upload": "20/min",
        "api_auth": "30/min",
        "webhook": "120/min",
    },
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Universal AI Expense API",
    "DESCRIPTION": "WhatsApp + RAG powered expense tracking",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}


# ---------------------------------------------------------------------------
# CORS — open in dev so the Vite frontend at :5173 can hit /api/*
# ---------------------------------------------------------------------------
CORS_ALLOW_ALL_ORIGINS = DEBUG
CORS_ALLOWED_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]
CORS_ALLOW_CREDENTIALS = False
CSRF_TRUSTED_ORIGINS = [
    v.strip()
    for v in (env("CSRF_TRUSTED_ORIGINS", "") or "").split(",")
    if v.strip()
]


# ---------------------------------------------------------------------------
# Redis & Celery
# ---------------------------------------------------------------------------
REDIS_URL = env("REDIS_URL", "redis://localhost:6379/0")

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
    }
}

CELERY_BROKER_URL = env("CELERY_BROKER_URL", "redis://localhost:6379/1")
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", "redis://localhost:6379/2")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_ROUTES = {
    "api.async_task.expense_tasks.process_whatsapp_message": {"queue": "high"},
    "api.async_task.expense_tasks.rebuild_faiss_index": {"queue": "low"},
    "api.async_task.expense_tasks.generate_analytics_cache": {"queue": "default"},
    "api.async_task.expense_tasks.check_budget_alerts": {"queue": "default"},
}


# ---------------------------------------------------------------------------
# OpenAI
# ---------------------------------------------------------------------------
OPENAI_API_KEY = env("OPENAI_API_KEY", "")
OPENAI_EMBEDDING_MODEL = env("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small")
OPENAI_CHAT_MODEL = env("OPENAI_CHAT_MODEL", "gpt-4o")
OPENAI_WHISPER_MODEL = env("OPENAI_WHISPER_MODEL", "whisper-1")

# Embedding vector dimension. Native sizes:
#   text-embedding-3-small → 1536  (default, can be reduced to ≥ 512)
#   text-embedding-3-large → 3072  (can be reduced to ≥ 256)
#   text-embedding-ada-002 → 1536  (legacy, fixed)
# When set, the value is also passed as the OpenAI `dimensions` param
# on the 3-* models so vectors come back at exactly this size — handy
# for shrinking storage if 1536 is overkill for your data volume.
OPENAI_EMBEDDING_DIM = int(env("OPENAI_EMBEDDING_DIM", "1536") or 1536)
AI_DAILY_REQUEST_LIMIT = int(env("AI_DAILY_REQUEST_LIMIT", "200") or 200)
AI_DAILY_TOKEN_LIMIT = int(env("AI_DAILY_TOKEN_LIMIT", "300000") or 300000)


# ---------------------------------------------------------------------------
# Evolution API (self-hosted WhatsApp gateway)
# ---------------------------------------------------------------------------
EVOLUTION_API_URL = env("EVOLUTION_API_URL", "http://localhost:8080")
EVOLUTION_API_KEY = env("EVOLUTION_API_KEY", "")
EVOLUTION_INSTANCE_NAME = env("EVOLUTION_INSTANCE_NAME", "expense-bot")
# Optional shared secret. When set, the webhook view requires the
# matching value in the `X-Webhook-Secret` (or apikey) header before
# enqueueing work — protects /api/webhook/whatsapp/ from public floods.
EVOLUTION_WEBHOOK_SECRET = env("EVOLUTION_WEBHOOK_SECRET", "")
WEBHOOK_REQUIRE_SIGNATURE = env_bool(
    "WEBHOOK_REQUIRE_SIGNATURE",
    IS_PRODUCTION,
)
WEBHOOK_MAX_SKEW_SECONDS = int(env("WEBHOOK_MAX_SKEW_SECONDS", "300") or 300)


if IS_PRODUCTION:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = int(env("SECURE_HSTS_SECONDS", "31536000") or 31536000)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True


# ---------------------------------------------------------------------------
# FAISS — per-user index files live on disk
# ---------------------------------------------------------------------------
FAISS_INDEX_DIR = BASE_DIR / "faiss_indexes"
os.makedirs(FAISS_INDEX_DIR, exist_ok=True)


# Feature flags
WHATSAPP_PHONE_REGISTRATION_ENABLED = env_bool(
    "WHATSAPP_PHONE_REGISTRATION_ENABLED", False
)
