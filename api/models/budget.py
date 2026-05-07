"""Budget model — monthly spending cap per category. The dashboard
shows a progress bar for each one and the WhatsApp bot can warn the
user when they cross 80% / 100%."""

import uuid

from django.conf import settings
from django.db import models

from .expense import Expense


class Budget(models.Model):
    PERIOD_CHOICES = [
        ("monthly", "Monthly"),
        ("weekly", "Weekly"),
        ("yearly", "Yearly"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="budgets",
    )
    category = models.CharField(
        max_length=50, choices=Expense.CATEGORY_CHOICES
    )
    limit_amount = models.DecimalField(max_digits=12, decimal_places=2)
    period = models.CharField(
        max_length=20, choices=PERIOD_CHOICES, default="monthly"
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "category", "period")
        ordering = ("category",)

    def __str__(self) -> str:
        return f"{self.user_id} · {self.category} ≤ ৳{self.limit_amount}/{self.period}"
