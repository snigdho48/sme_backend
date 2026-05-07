"""Make the Celery app importable when Django starts so @shared_task
decorators register against the right broker."""

from .celery import celery_app

__all__ = ("celery_app",)
