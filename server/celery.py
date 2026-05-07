"""Celery application bootstrap.

Loads Django settings, picks up tasks from any installed app's
`async_task` package, and exposes a `celery_app` symbol that the rest of
the project can import."""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "server.settings")

celery_app = Celery("expense")
celery_app.config_from_object("django.conf:settings", namespace="CELERY")
celery_app.autodiscover_tasks(["api.async_task"])


@celery_app.task(bind=True)
def debug_task(self):
    """Sanity-check task — useful for confirming the worker is alive."""
    print(f"Request: {self.request!r}")
