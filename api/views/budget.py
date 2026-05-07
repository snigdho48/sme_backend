"""Budget API. Standard CRUD plus a single batched `spent` calculation
attached as serializer context — keeps the list endpoint a single
SQL aggregate instead of N queries."""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Sum
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

from ..models import Budget, Expense
from ..serializers import BudgetSerializer


class BudgetViewSet(viewsets.ModelViewSet):
    serializer_class = BudgetSerializer
    permission_classes = (IsAuthenticated,)

    def get_queryset(self):
        return Budget.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx["spent_map"] = self._spent_map()
        return ctx

    def _spent_map(self) -> dict[str, float]:
        """Aggregate spent amount per (category, period) in one pass."""
        today = timezone.localdate()
        budgets = list(Budget.objects.filter(user=self.request.user, is_active=True))
        if not budgets:
            return {}

        starts = [_period_start(today, b.period) for b in budgets]
        start = min(starts)
        categories = {b.category for b in budgets}
        rows = (
            Expense.objects.filter(
                user=self.request.user,
                category__in=categories,
                date__gte=start,
                date__lte=today,
            )
            .values("category", "date")
            .annotate(total=Sum("amount"))
        )
        day_buckets: dict[tuple[str, date], float] = {}
        for row in rows:
            key = (row["category"], row["date"])
            day_buckets[key] = float(row["total"] or 0)

        spent_map: dict[str, float] = {}
        for budget in budgets:
            period_start = _period_start(today, budget.period)
            total = 0.0
            for (cat, day), amount in day_buckets.items():
                if cat == budget.category and period_start <= day <= today:
                    total += amount
            spent_map[f"{budget.category}:{budget.period}"] = total
        return spent_map


def _period_start(today: date, period: str) -> date:
    if period == "weekly":
        return today - timedelta(days=today.weekday())
    if period == "yearly":
        return today.replace(month=1, day=1)
    return today.replace(day=1)
