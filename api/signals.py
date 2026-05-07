"""Signal handlers that keep derived state (FAISS index metadata,
Redis analytics cache, durable ExpenseAnalyticsCache rows) in sync
with the canonical Expense table. Without these, edits and deletes
would leave the dashboard stuck on cached numbers for up to an hour."""

from __future__ import annotations

import logging

from django.core.cache import cache
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import Expense, ExpenseAnalyticsCache
from .utils.common import analytics_cache_keys

logger = logging.getLogger(__name__)


def _invalidate(user_id) -> None:
    """Drop every cached rollup for a user, in both Redis and the
    durable ExpenseAnalyticsCache fallback table."""
    keys = list(analytics_cache_keys(user_id))
    keys.extend(
        [
            f"insights:{user_id}:this_month",
            f"insights:{user_id}:last_7_days",
            f"insights:{user_id}:last_30_days",
            f"insights:{user_id}:last_90_days",
            f"insights:{user_id}:this_year",
            f"recurring:{user_id}",
        ]
    )
    try:
        cache.delete_many(keys)
    except Exception:  # noqa: BLE001
        logger.debug("Redis delete_many failed (non-fatal)")
    try:
        ExpenseAnalyticsCache.objects.filter(user_id=user_id).delete()
    except Exception:  # noqa: BLE001
        logger.debug("ExpenseAnalyticsCache delete failed (non-fatal)")


@receiver(post_save, sender=Expense)
def expense_saved(sender, instance: Expense, created: bool, **_kwargs):
    _invalidate(instance.user_id)
    # Only nudge on *new* expenses — editing an existing row shouldn't
    # spam alerts. The Celery task itself is also de-duped per month
    # so this is belt-and-braces.
    if created:
        try:
            from .async_task.expense_tasks import check_budget_alerts
            check_budget_alerts.delay(str(instance.id))
        except Exception:  # noqa: BLE001
            logger.debug("budget alert enqueue failed (non-fatal)")


@receiver(post_delete, sender=Expense)
def expense_deleted(sender, instance: Expense, **_kwargs):
    _invalidate(instance.user_id)
    try:
        from .utils import faiss_engine
        faiss_engine.remove_expense_from_index(instance)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to tombstone FAISS row for %s", instance.id)
