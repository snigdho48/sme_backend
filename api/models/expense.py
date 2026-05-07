"""Expense model — the core record. Every WhatsApp message, manual
form entry, scanned receipt, voice note or PDF upload eventually lands
here as a row."""

import uuid

from django.conf import settings
from django.db import models


class Expense(models.Model):
    CATEGORY_CHOICES = [
        ("food", "Food"),
        ("transport", "Transport"),
        ("utilities", "Utilities"),
        ("medical", "Medical"),
        ("education", "Education"),
        ("shopping", "Shopping"),
        ("salary", "Salary"),
        ("rent", "Rent"),
        ("entertainment", "Entertainment"),
        ("office", "Office"),
        ("inventory", "Inventory"),
        ("other", "Other"),
    ]

    PAYMENT_CHOICES = [
        ("cash", "Cash"),
        ("bkash", "bKash"),
        ("nagad", "Nagad"),
        ("rocket", "Rocket"),
        ("card", "Card"),
        ("bank_transfer", "Bank Transfer"),
    ]

    INPUT_TYPE_CHOICES = [
        ("image", "Image"),
        ("text", "Text"),
        ("voice", "Voice"),
        ("pdf", "PDF"),
        ("whatsapp", "WhatsApp"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="expenses",
    )
    date = models.DateField()
    vendor = models.CharField(max_length=255, blank=True, null=True)
    amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    currency = models.CharField(max_length=10, default="BDT")
    category = models.CharField(
        max_length=50, choices=CATEGORY_CHOICES, default="other"
    )
    subcategory = models.CharField(max_length=100, blank=True, default="")
    payment_method = models.CharField(
        max_length=50, choices=PAYMENT_CHOICES, default="cash"
    )
    items = models.JSONField(default=list, blank=True)
    vat = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    notes = models.TextField(blank=True, default="")
    input_type = models.CharField(
        max_length=20, choices=INPUT_TYPE_CHOICES, default="whatsapp"
    )
    receipt_image = models.ImageField(
        upload_to="receipts/", null=True, blank=True
    )
    faiss_index_id = models.IntegerField(null=True, blank=True)
    ai_confidence = models.FloatField(default=0.0)
    raw_ocr_data = models.JSONField(null=True, blank=True)
    whatsapp_message_id = models.CharField(
        max_length=255, null=True, blank=True, unique=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-date", "-created_at")
        indexes = [
            models.Index(fields=["user", "-date"]),
            models.Index(fields=["user", "category"]),
            models.Index(fields=["user", "payment_method"]),
        ]

    def __str__(self) -> str:
        return f"{self.vendor or 'Unknown'} — ৳{self.amount or 0} ({self.date})"
