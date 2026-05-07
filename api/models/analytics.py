"""Cached analytics rollups so we don't recompute heavy aggregates on
every dashboard load. Keyed by (user, period_key) where period_key is a
human label like "2026-05" or "last_7_days"."""

import uuid

from django.conf import settings
from django.db import models


class ExpenseAnalyticsCache(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="analytics_cache",
    )
    period_key = models.CharField(max_length=50)
    analytics_data = models.JSONField()
    generated_at = models.DateTimeField(auto_now=True)
    expires_at = models.DateTimeField()

    class Meta:
        unique_together = ("user", "period_key")
        ordering = ("-generated_at",)
        verbose_name = "Expense analytics cache"
        verbose_name_plural = "Expense analytics caches"

    def __str__(self) -> str:
        return f"Cache({self.user_id} · {self.period_key})"
