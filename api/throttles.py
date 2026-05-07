"""Per-endpoint throttle scopes. Tuned in settings.DEFAULT_THROTTLE_RATES.
Picked separately from the global `user`/`anon` throttles so we can keep
normal CRUD generous while clamping the AI-heavy actions."""

from rest_framework.throttling import AnonRateThrottle, UserRateThrottle


class AskThrottle(UserRateThrottle):
    """Limits the natural-language /expenses/ask/ endpoint."""

    scope = "ai_ask"


class UploadReceiptThrottle(UserRateThrottle):
    """Limits /expenses/upload_receipt/ which calls GPT-4o vision."""

    scope = "ai_upload"


class AuthThrottle(AnonRateThrottle):
    """Limits repeated JWT login attempts."""

    scope = "api_auth"


class WebhookThrottle(AnonRateThrottle):
    """Caps webhook flood traffic before signature validation."""

    scope = "webhook"
