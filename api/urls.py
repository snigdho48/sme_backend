"""URL routing for the api app. Mounted under ``/api/`` in the root
config, so the resulting paths are e.g. /api/expenses/, /api/expenses/
analytics/, /api/expenses/ask/, /api/budgets/, /api/health/,
/api/webhook/whatsapp/."""

from django.urls import include, path
from rest_framework.routers import DefaultRouter
from .views import (
    BudgetViewSet,
    ExpenseViewSet,
    HealthView,
    ThrottledTokenObtainPairView,
    ThrottledTokenRefreshView,
    ThrottledTokenVerifyView,
    WhatsAppWebhookView,
)

router = DefaultRouter()
router.register(r"expenses", ExpenseViewSet, basename="expense")
router.register(r"budgets", BudgetViewSet, basename="budget")

urlpatterns = [
    path("", include(router.urls)),
    path(
        "webhook/whatsapp/",
        WhatsAppWebhookView.as_view(),
        name="whatsapp-webhook",
    ),
    path("health/", HealthView.as_view(), name="health"),
    path("auth/token/", ThrottledTokenObtainPairView.as_view(), name="token_obtain"),
    path("auth/token/refresh/", ThrottledTokenRefreshView.as_view(), name="token_refresh"),
    path("auth/token/verify/", ThrottledTokenVerifyView.as_view(), name="token_verify"),
]
