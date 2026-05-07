"""Budget serializers. The list endpoint adds computed `spent` and
`progress_pct` fields so the dashboard can render progress bars
without making a second API call."""

from __future__ import annotations

from rest_framework import serializers

from ..models import Budget


class BudgetSerializer(serializers.ModelSerializer):
    spent = serializers.SerializerMethodField()
    progress_pct = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    category_display = serializers.CharField(
        source="get_category_display", read_only=True
    )

    class Meta:
        model = Budget
        fields = (
            "id", "category", "category_display", "limit_amount", "period",
            "is_active", "spent", "progress_pct", "status",
            "created_at", "updated_at",
        )
        read_only_fields = (
            "id", "category_display", "spent", "progress_pct",
            "status", "created_at", "updated_at",
        )

    # The view stuffs a {"category:period": spent} map onto context.
    # so we can avoid an N+1 query while still keeping the spent figure
    # on each row.
    def get_spent(self, obj: Budget) -> float:
        key = f"{obj.category}:{obj.period}"
        return float(self.context.get("spent_map", {}).get(key, 0.0))

    def get_progress_pct(self, obj: Budget) -> float:
        spent = self.get_spent(obj)
        limit = float(obj.limit_amount or 0)
        return round((spent / limit * 100) if limit else 0.0, 1)

    def get_status(self, obj: Budget) -> str:
        pct = self.get_progress_pct(obj)
        if pct >= 100:
            return "over"
        if pct >= 80:
            return "warning"
        return "ok"
