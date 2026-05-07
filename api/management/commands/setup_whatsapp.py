"""One-shot Evolution API bootstrap.

Creates (or confirms) the WhatsApp instance and registers our Django
webhook so MESSAGES_UPSERT events get POSTed to /api/webhook/whatsapp/.
Run this once per deployment after the Evolution API service is up:

    python manage.py setup_whatsapp
"""

from __future__ import annotations

import requests
from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Create the Evolution API instance and register our webhook URL."

    def add_arguments(self, parser):
        parser.add_argument(
            "--webhook-url",
            default=None,
            help="Override the webhook URL (defaults to "
                 "DJANGO_BASE_URL + /api/webhook/whatsapp/).",
        )

    def handle(self, *args, **options):
        base = settings.EVOLUTION_API_URL.rstrip("/")
        instance = settings.EVOLUTION_INSTANCE_NAME
        api_key = settings.EVOLUTION_API_KEY
        webhook_url = options["webhook_url"] or (
            settings.DJANGO_BASE_URL.rstrip("/") + "/api/webhook/whatsapp/"
        )

        headers = {
            "Authorization": f"Bearer {api_key}",
            "apikey": api_key,
            "Content-Type": "application/json",
        }

        # Step 1 — create the instance (idempotent: server returns 409 if it exists)
        create_url = f"{base}/instance/create"
        create_payload = {
            "instanceName": instance,
            "qrcode": True,
            "integration": "WHATSAPP-BAILEYS",
        }
        self.stdout.write(f"→ POST {create_url}")
        try:
            r = requests.post(
                create_url, json=create_payload, headers=headers, timeout=30
            )
            self.stdout.write(f"  status={r.status_code}\n  body={r.text[:300]}")
        except requests.RequestException as exc:
            self.stderr.write(self.style.ERROR(f"create failed: {exc}"))

        # Step 2 — register the webhook
        webhook_set_url = f"{base}/webhook/set/{instance}"
        webhook_payload = {
            "url": webhook_url,
            "enabled": True,
            "events": ["MESSAGES_UPSERT", "SEND_MESSAGE"],
            "webhook_by_events": False,
        }
        self.stdout.write(f"→ POST {webhook_set_url}")
        try:
            r = requests.post(
                webhook_set_url,
                json=webhook_payload,
                headers=headers,
                timeout=30,
            )
            self.stdout.write(f"  status={r.status_code}\n  body={r.text[:300]}")
        except requests.RequestException as exc:
            self.stderr.write(self.style.ERROR(f"webhook set failed: {exc}"))

        self.stdout.write(self.style.SUCCESS("✓ setup_whatsapp finished."))
        self.stdout.write(
            "Next: open the Evolution dashboard, scan the QR code with "
            "your WhatsApp app, then send a test message to the bot."
        )
