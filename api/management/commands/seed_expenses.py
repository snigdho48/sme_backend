"""Seed 60 realistic Bangladeshi expenses for a test user and rebuild
the FAISS index. Useful for demoing the dashboard without WhatsApp.

    python manage.py seed_expenses --username demo --password demo
"""

from __future__ import annotations

import random
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from api.models import Expense
from api.utils import faiss_engine

User = get_user_model()


SAMPLES = [
    # (vendor, category, payment, amount_range, notes)
    ("Shwapno", "shopping", "bkash", (450, 3500), "weekly grocery"),
    ("Meena Bazar", "food", "card", (300, 2200), "groceries"),
    ("Pathao", "transport", "bkash", (90, 480), "ride"),
    ("Shohoz", "transport", "nagad", (120, 540), "bus ticket"),
    ("Uber", "transport", "card", (180, 700), "ride home"),
    ("Grameenphone", "utilities", "bkash", (300, 999), "mobile recharge"),
    ("Robi", "utilities", "nagad", (150, 700), "mobile recharge"),
    ("DESCO", "utilities", "bkash", (1100, 4200), "electricity bill"),
    ("WASA", "utilities", "bkash", (400, 1800), "water bill"),
    ("Apollo Hospital", "medical", "card", (800, 6500), "consultation"),
    ("Square Hospital", "medical", "card", (1200, 8500), "tests"),
    ("Lazz Pharma", "medical", "cash", (120, 1500), "medicine"),
    ("Scholastica", "education", "bank_transfer", (8000, 35000), "tuition fees"),
    ("Bashundhara City", "shopping", "card", (600, 6500), "clothes"),
    ("Star Kabab", "food", "cash", (180, 950), "lunch"),
    ("Pizza Hut Bangladesh", "food", "card", (650, 2400), "dinner"),
    ("KFC Dhaka", "food", "bkash", (350, 1500), "lunch"),
    ("Coffee World", "food", "bkash", (180, 720), "coffee"),
    ("Rickshaw", "transport", "cash", (30, 150), "neighbourhood"),
    ("CNG", "transport", "cash", (80, 320), "to office"),
    ("Daraz", "shopping", "bkash", (250, 5800), "online order"),
    ("Chaldal", "food", "bkash", (400, 2700), "groceries"),
    ("Foodpanda", "food", "card", (220, 1800), "delivery"),
    ("Aarong", "shopping", "card", (650, 5800), "gift"),
    ("Yellow", "shopping", "card", (1500, 4200), "shirt"),
    ("Star Cineplex", "entertainment", "bkash", (350, 950), "movie"),
    ("Banglalink", "utilities", "rocket", (200, 700), "mobile"),
    ("Office Stationery", "office", "cash", (120, 950), "supplies"),
    ("Wholesale Market", "inventory", "cash", (4500, 22000), "stock"),
    ("Landlord", "rent", "bank_transfer", (12000, 28000), "monthly rent"),
]


class Command(BaseCommand):
    help = "Seed 60 realistic Bangladeshi expenses + rebuild FAISS."

    def add_arguments(self, parser):
        parser.add_argument("--username", default="demo")
        parser.add_argument("--password", default="demo12345")
        parser.add_argument("--count", type=int, default=60)

    def handle(self, *args, **options):
        username = options["username"]
        password = options["password"]
        count = options["count"]

        user, created = User.objects.get_or_create(
            username=username,
            defaults={"is_staff": True, "email": f"{username}@example.com"},
        )
        if created:
            user.set_password(password)
            user.save()
            self.stdout.write(
                self.style.SUCCESS(
                    f"Created user '{username}' / password '{password}'"
                )
            )
        else:
            self.stdout.write(f"Reusing existing user '{username}'")

        Expense.objects.filter(user=user).delete()

        today = timezone.localdate()
        rng = random.Random(42)

        for i in range(count):
            vendor, cat, pm, (lo, hi), note = rng.choice(SAMPLES)
            day = today - timedelta(days=rng.randint(0, 89))
            amount = Decimal(str(rng.randint(lo, hi)))
            Expense.objects.create(
                user=user,
                date=day,
                vendor=vendor,
                amount=amount,
                currency="BDT",
                category=cat,
                payment_method=pm,
                notes=note,
                input_type="text",
                ai_confidence=0.95,
            )

        self.stdout.write(self.style.SUCCESS(f"Seeded {count} expenses."))

        self.stdout.write("Rebuilding FAISS index…")
        try:
            n = faiss_engine.rebuild_user_index(user.id)
            self.stdout.write(
                self.style.SUCCESS(f"✓ FAISS index rebuilt with {n} vectors.")
            )
        except Exception as exc:  # noqa: BLE001
            self.stderr.write(
                self.style.WARNING(
                    f"FAISS rebuild skipped (likely missing OPENAI_API_KEY): {exc}"
                )
            )
