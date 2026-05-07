"""DRF serializers for the Expense API surface.

`ExpenseSerializer` is the primary read shape with display helpers
(formatted amount, human category label). `ExpenseCreateSerializer`
accepts multipart uploads for receipts. `AnalyticsQuerySerializer` is
a thin wrapper for the natural-language /ask endpoint."""

from __future__ import annotations

from rest_framework import serializers

from ..models import Expense


class ExpenseSerializer(serializers.ModelSerializer):
    amount_display = serializers.SerializerMethodField()
    category_display = serializers.CharField(
        source="get_category_display", read_only=True
    )
    payment_method_display = serializers.CharField(
        source="get_payment_method_display", read_only=True
    )
    receipt_image_url = serializers.SerializerMethodField()

    class Meta:
        model = Expense
        fields = (
            "id",
            "date",
            "vendor",
            "amount",
            "amount_display",
            "currency",
            "category",
            "category_display",
            "subcategory",
            "payment_method",
            "payment_method_display",
            "items",
            "vat",
            "notes",
            "input_type",
            "receipt_image",
            "receipt_image_url",
            "ai_confidence",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "amount_display",
            "category_display",
            "payment_method_display",
            "receipt_image_url",
            "ai_confidence",
            "created_at",
            "updated_at",
        )

    def get_amount_display(self, obj: Expense) -> str:
        if obj.amount is None:
            return "৳0"
        return f"৳{float(obj.amount):,.0f}"

    def get_receipt_image_url(self, obj: Expense) -> str | None:
        request = self.context.get("request")
        if not obj.receipt_image:
            return None
        url = obj.receipt_image.url
        return request.build_absolute_uri(url) if request else url


class ExpenseCreateSerializer(serializers.ModelSerializer):
    """Permissive create form used by the manual-entry UI."""

    receipt_image = serializers.ImageField(required=False, allow_null=True)

    class Meta:
        model = Expense
        fields = (
            "date",
            "vendor",
            "amount",
            "currency",
            "category",
            "subcategory",
            "payment_method",
            "items",
            "vat",
            "notes",
            "receipt_image",
            "input_type",
        )

    def create(self, validated_data):
        validated_data.setdefault("input_type", "text")
        return super().create(validated_data)


class AnalyticsQuerySerializer(serializers.Serializer):
    question = serializers.CharField(max_length=2000)


class WhatsAppWebhookSerializer(serializers.Serializer):
    """Permissive shape — Evolution sends a deeply nested payload that
    we normalise inside the view, so we only validate the envelope."""

    data = serializers.JSONField(required=False)
    event = serializers.CharField(required=False, allow_blank=True)
