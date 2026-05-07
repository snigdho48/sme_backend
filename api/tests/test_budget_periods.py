from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Budget, Expense


User = get_user_model()


class BudgetPeriodTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="budget_u", password="x")
        self.client.force_authenticate(self.user)

    def test_weekly_budget_spent_uses_week_boundary(self):
        today = timezone.localdate()
        start_week = today - timedelta(days=today.weekday())
        older = start_week - timedelta(days=1)
        Expense.objects.create(
            user=self.user,
            category="food",
            payment_method="cash",
            amount=Decimal("100"),
            date=older,
            currency="BDT",
            input_type="text",
        )
        Expense.objects.create(
            user=self.user,
            category="food",
            payment_method="cash",
            amount=Decimal("250"),
            date=today,
            currency="BDT",
            input_type="text",
        )
        Budget.objects.create(
            user=self.user,
            category="food",
            period="weekly",
            limit_amount=Decimal("1000"),
            is_active=True,
        )
        r = self.client.get("/api/budgets/")
        assert r.status_code == 200
        rows = r.data.get("results", r.data)
        assert len(rows) == 1
        assert float(rows[0]["spent"]) == 250.0
