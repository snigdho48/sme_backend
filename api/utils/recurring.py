"""Heuristic recurring-expense detector.

We look at the last N months of expenses and flag any vendor that
appears in at least ``min_months`` distinct months with a relatively
stable amount (coefficient of variation ≤ 0.5). This catches typical
subscriptions, rent, mobile recharges, internet bills, etc. without
needing ML or a separate schedule table."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, timedelta
from typing import Iterable


def detect_recurring_expenses(
    rows: Iterable[dict],
    *,
    months_window: int = 4,
    min_months: int = 3,
    cv_threshold: float = 0.5,
    today: date | None = None,
) -> list[dict]:
    """Group ``rows`` by vendor and return likely-recurring ones.

    ``rows`` is expected to be an iterable of dicts with at least
    ``vendor``, ``amount``, ``date``, ``category`` keys (the shape
    returned by ``Expense.objects.values(...)`` works as-is).

    Returned entries:
        {
          "vendor", "category", "months_seen", "occurrences",
          "average_amount", "min_amount", "max_amount",
          "cv" (coefficient of variation 0–1),
          "next_due_estimate" (YYYY-MM-DD)
        }
    """
    today = today or date.today()
    cutoff = (today.replace(day=1)) - timedelta(days=1)
    # Walk back enough days to cover ``months_window`` complete months.
    start = today.replace(day=1)
    for _ in range(months_window):
        start = (start - timedelta(days=1)).replace(day=1)

    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        vendor = (r.get("vendor") or "").strip()
        if not vendor:
            continue
        d = r.get("date")
        if not isinstance(d, date) or d < start:
            continue
        amt = r.get("amount")
        if amt is None:
            continue
        try:
            amount = float(amt)
        except (TypeError, ValueError):
            continue
        category = r.get("category") or "other"
        grouped[(vendor, category)].append({"date": d, "amount": amount})

    out: list[dict] = []
    for (vendor, category), entries in grouped.items():
        months_seen = {(e["date"].year, e["date"].month) for e in entries}
        if len(months_seen) < min_months:
            continue
        amounts = [e["amount"] for e in entries]
        if len(amounts) < min_months:
            continue
        avg = statistics.fmean(amounts)
        if avg <= 0:
            continue
        # Coefficient of variation = stdev / mean; lower = more regular.
        cv = (statistics.pstdev(amounts) / avg) if avg else 1.0
        if cv > cv_threshold:
            continue

        last_date = max(e["date"] for e in entries)
        # Naive next-due estimate: same day-of-month one month later.
        try:
            next_month = last_date.replace(
                month=last_date.month % 12 + 1,
                year=last_date.year + (1 if last_date.month == 12 else 0),
            )
        except ValueError:
            next_month = last_date + timedelta(days=30)

        out.append(
            {
                "vendor": vendor,
                "category": category,
                "months_seen": len(months_seen),
                "occurrences": len(entries),
                "average_amount": round(avg, 2),
                "min_amount": min(amounts),
                "max_amount": max(amounts),
                "cv": round(cv, 3),
                "last_seen": last_date.isoformat(),
                "next_due_estimate": next_month.isoformat(),
            }
        )

    out.sort(key=lambda r: r["average_amount"], reverse=True)
    return out
