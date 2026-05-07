import hashlib
import hmac
import json
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase


class WebhookSecurityTests(APITestCase):
    @override_settings(
        WEBHOOK_REQUIRE_SIGNATURE=True,
        EVOLUTION_WEBHOOK_SECRET="super-secret",
        WEBHOOK_MAX_SKEW_SECONDS=300,
    )
    @patch("api.views.expense.process_whatsapp_message.delay")
    def test_rejects_replayed_signature(self, mocked_delay):
        payload = {
            "event": "MESSAGES_UPSERT",
            "data": {"key": {"id": "m1", "fromMe": False}},
        }
        body = json.dumps(payload).encode("utf-8")
        ts = str(int(timezone.now().timestamp()))
        signature = hmac.new(
            b"super-secret", f"{ts}.{body.decode()}".encode(), hashlib.sha256
        ).hexdigest()
        headers = {
            "HTTP_X_WEBHOOK_TIMESTAMP": ts,
            "HTTP_X_WEBHOOK_SIGNATURE": f"sha256={signature}",
            "content_type": "application/json",
        }
        first = self.client.post("/api/webhook/whatsapp/", data=payload, **headers)
        second = self.client.post("/api/webhook/whatsapp/", data=payload, **headers)
        assert first.status_code == 200
        assert second.status_code == 409
        mocked_delay.assert_called_once()
