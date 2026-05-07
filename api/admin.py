"""Django admin registration for every model the api app exposes."""

from django.contrib import admin

from .models import (
    AIUsageDaily,
    Budget,
    Expense,
    ExpenseAnalyticsCache,
    UserFAISSIndex,
    WhatsAppSession,
)


@admin.register(WhatsAppSession)
class WhatsAppSessionAdmin(admin.ModelAdmin):
    list_display = (
        "phone_number",
        "user",
        "instance_name",
        "is_active",
        "last_active",
    )
    search_fields = ("phone_number", "user__username", "instance_name")
    list_filter = ("is_active", "instance_name")
    readonly_fields = ("created_at", "last_active")


@admin.register(Expense)
class ExpenseAdmin(admin.ModelAdmin):
    list_display = (
        "date",
        "vendor",
        "amount",
        "currency",
        "category",
        "payment_method",
        "input_type",
        "user",
    )
    search_fields = ("vendor", "notes", "user__username", "whatsapp_message_id")
    list_filter = (
        "category",
        "payment_method",
        "input_type",
        "currency",
        "date",
    )
    date_hierarchy = "date"
    readonly_fields = (
        "faiss_index_id",
        "ai_confidence",
        "raw_ocr_data",
        "whatsapp_message_id",
        "created_at",
        "updated_at",
    )


@admin.register(UserFAISSIndex)
class UserFAISSIndexAdmin(admin.ModelAdmin):
    list_display = ("user", "total_vectors", "last_updated", "index_file_path")
    search_fields = ("user__username", "index_file_path")
    list_filter = ("last_updated",)


@admin.register(ExpenseAnalyticsCache)
class ExpenseAnalyticsCacheAdmin(admin.ModelAdmin):
    list_display = ("user", "period_key", "generated_at", "expires_at")
    search_fields = ("user__username", "period_key")
    list_filter = ("period_key",)


@admin.register(Budget)
class BudgetAdmin(admin.ModelAdmin):
    list_display = (
        "user", "category", "limit_amount", "period", "is_active", "updated_at",
    )
    search_fields = ("user__username", "category")
    list_filter = ("category", "period", "is_active")


@admin.register(AIUsageDaily)
class AIUsageDailyAdmin(admin.ModelAdmin):
    list_display = (
        "usage_date",
        "user",
        "feature",
        "request_count",
        "total_tokens",
        "model",
        "updated_at",
    )
    search_fields = ("user__username", "feature", "model")
    list_filter = ("usage_date", "feature")
