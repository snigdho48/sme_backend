from django.apps import AppConfig


class ApiConfig(AppConfig):
    """Django app config for the expense / WhatsApp API."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "api"
    verbose_name = "Expense API"

    def ready(self):
        # Wire up post_save / post_delete handlers for cache + FAISS sync.
        from . import signals  # noqa: F401
