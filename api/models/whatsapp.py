"""WhatsAppSession model — one row per phone number we know how to
respond to. Holds the Evolution API instance name plus a small JSON
state blob the bot uses to remember pending confirmations, etc."""

import uuid

from django.conf import settings
from django.db import models


class WhatsAppSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="whatsapp_sessions",
    )
    phone_number = models.CharField(max_length=20, unique=True)
    instance_name = models.CharField(max_length=100)
    session_data = models.JSONField(default=dict, blank=True)
    last_active = models.DateTimeField(auto_now=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-last_active",)
        verbose_name = "WhatsApp session"
        verbose_name_plural = "WhatsApp sessions"

    def __str__(self) -> str:
        return f"{self.phone_number} → {self.user_id}"
