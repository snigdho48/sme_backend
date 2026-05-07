"""Celery tasks for the WhatsApp + expense pipeline.

The webhook endpoint queues :func:`process_whatsapp_message` so the
HTTP request returns to Evolution API immediately while OCR + LLM +
embedding work happens in the background. The other two tasks are
maintenance jobs (reindex, cache analytics)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from celery import shared_task
from django.core.files.base import ContentFile
from django.utils import timezone

from ..utils import evolution_service, expense_parser, faiss_engine, rag_engine
from ..utils.common import is_transient_error

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _format_confirmation(expense) -> str:
    """Pretty WhatsApp-formatted ack message with bold vendor + ৳."""
    vendor = expense.vendor or "Unknown"
    amount = float(expense.amount or 0)
    return (
        "✅ সংরক্ষিত!\n"
        f"*{vendor}*\n"
        f"৳{amount:,.0f}\n"
        f"📂 {expense.get_category_display()} · "
        f"💳 {expense.get_payment_method_display()}\n"
        f"📅 {expense.date}"
    )


def _resolve_user_for_session(phone: str):
    """Look up an existing WhatsAppSession; create one bound to a
    superuser as a dev fallback when ``WHATSAPP_PHONE_REGISTRATION_ENABLED``
    is on. Returns (user, session) or (None, None) if unregistered."""
    from django.conf import settings

    from ..models import WhatsAppSession

    session = WhatsAppSession.objects.filter(phone_number=phone).first()
    if session:
        return session.user, session

    # Security default: unknown numbers must be explicitly linked from
    # the dashboard/admin flow. Never auto-attach to privileged users.
    if not settings.WHATSAPP_PHONE_REGISTRATION_ENABLED:
        return None, None
    return None, None


def _save_expense_from_parsed(
    user, parsed: dict, *, input_type: str, message_id: str | None,
    receipt_bytes: bytes | None = None, receipt_filename: str = "receipt.jpg",
):
    """Materialise a parsed expense dict into a saved Expense row plus
    its FAISS vector. Returns the Expense or None if the parse had no
    amount (i.e. the message wasn't actually an expense)."""
    from ..models import Expense

    if parsed.get("amount") in (None, 0, "", "0"):
        return None

    raw_date = parsed.get("date")
    if isinstance(raw_date, str):
        try:
            parsed_date = datetime.fromisoformat(raw_date).date()
        except ValueError:
            parsed_date = timezone.localdate()
    else:
        parsed_date = timezone.localdate()

    # Deduplicate WhatsApp messages by message_id.
    if message_id and Expense.objects.filter(
        whatsapp_message_id=message_id
    ).exists():
        return None

    expense = Expense(
        user=user,
        date=parsed_date,
        vendor=(parsed.get("vendor") or "")[:255] or None,
        amount=parsed.get("amount"),
        currency=(parsed.get("currency") or "BDT")[:10],
        category=parsed.get("category", "other"),
        subcategory=(parsed.get("subcategory") or "")[:100],
        payment_method=parsed.get("payment_method", "cash"),
        items=parsed.get("items") or [],
        vat=parsed.get("vat"),
        notes=parsed.get("notes") or "",
        input_type=input_type,
        ai_confidence=float(parsed.get("confidence") or 0.0),
        raw_ocr_data=parsed,
        whatsapp_message_id=message_id or None,
    )

    if receipt_bytes:
        expense.receipt_image.save(
            receipt_filename, ContentFile(receipt_bytes), save=False
        )

    expense.save()

    try:
        faiss_engine.add_expense_to_index(expense)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to add expense %s to FAISS", expense.id)

    return expense


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------
@shared_task(bind=True, max_retries=3, default_retry_delay=5)
def process_whatsapp_message(self, payload: dict) -> str:
    """Top-level WhatsApp pipeline. Branches by message type and either
    saves an expense + sends an ack, or runs the analytics RAG and
    sends the answer back."""
    try:
        normalized = evolution_service.parse_incoming_webhook(payload)
        if normalized.get("from_me"):
            return "skipped:from_me"

        phone = normalized["phone"]
        if not phone:
            return "skipped:no_phone"

        user, _session = _resolve_user_for_session(phone)
        if user is None:
            evolution_service.send_text_message(
                phone,
                "👋 স্বাগতম! এই WhatsApp নম্বরটি এখনো registered নয়। "
                "অনুগ্রহ করে dashboard থেকে account তৈরি করুন।",
            )
            return "unregistered"

        evolution_service.send_typing_indicator(phone)
        msg_type = normalized["type"]
        message_id = normalized.get("message_id") or None

        if msg_type == "text":
            text = normalized["content"] or ""
            if rag_engine.is_analytics_query(text):
                answer = rag_engine.answer_expense_query(user.id, text)
                evolution_service.send_text_message(phone, answer)
                return "answered:text"

            parsed = expense_parser.parse_from_text(text, user_id=user.id)
            expense = _save_expense_from_parsed(
                user, parsed, input_type="text", message_id=message_id
            )
            if expense:
                evolution_service.send_text_message(
                    phone, _format_confirmation(expense)
                )
                return "saved:text"

            evolution_service.send_text_message(
                phone,
                "🤔 কোনো expense বুঝতে পারলাম না। উদাহরণ: "
                "'৫০০ টাকা rickshaw bkash' বা 'this month কত খরচ?'",
            )
            return "no_expense"

        if msg_type == "image":
            blob = normalized["content"] or b""
            caption = normalized.get("caption") or ""
            parsed = expense_parser.parse_from_image(blob, caption, user_id=user.id)
            expense = _save_expense_from_parsed(
                user,
                parsed,
                input_type="image",
                message_id=message_id,
                receipt_bytes=blob,
                receipt_filename=normalized.get("filename") or "receipt.jpg",
            )
            if expense:
                evolution_service.send_text_message(
                    phone, _format_confirmation(expense)
                )
                return "saved:image"
            evolution_service.send_text_message(
                phone, "🤔 ছবিতে কোনো amount বুঝতে পারলাম না।"
            )
            return "no_amount:image"

        if msg_type == "audio":
            blob = normalized["content"] or b""
            transcript = expense_parser.transcribe_audio(
                blob,
                filename=normalized.get("filename") or "voice.ogg",
                user_id=user.id,
            )
            if rag_engine.is_analytics_query(transcript):
                answer = rag_engine.answer_expense_query(user.id, transcript)
                evolution_service.send_text_message(phone, answer)
                return "answered:audio"
            parsed = expense_parser.parse_from_voice_transcript(transcript, user_id=user.id)
            expense = _save_expense_from_parsed(
                user, parsed, input_type="voice", message_id=message_id
            )
            if expense:
                evolution_service.send_text_message(
                    phone, _format_confirmation(expense)
                )
                return "saved:audio"
            evolution_service.send_text_message(
                phone, "🤔 voice থেকে expense detect করতে পারিনি।"
            )
            return "no_amount:audio"

        if msg_type == "document":
            blob = normalized["content"] or b""
            text, extraction_method = expense_parser.extract_text_from_pdf_bytes(blob)
            logger.info(
                "document_ingestion_extract user=%s message_id=%s method=%s text_len=%s",
                user.id,
                message_id,
                extraction_method,
                len(text or ""),
            )
            parsed = expense_parser.parse_from_pdf_text(text, user_id=user.id)
            expense = _save_expense_from_parsed(
                user, parsed, input_type="pdf", message_id=message_id
            )
            if expense:
                evolution_service.send_text_message(
                    phone, _format_confirmation(expense)
                )
                return "saved:pdf"
            evolution_service.send_text_message(
                phone, "📄 PDF থেকে expense extract করতে পারিনি।"
            )
            return "no_amount:pdf"

        return f"ignored:{msg_type}"

    except Exception as exc:  # noqa: BLE001
        if is_transient_error(exc):
            logger.warning(
                "process_whatsapp_message transient failure, retrying: %s", exc
            )
            try:
                raise self.retry(exc=exc, countdown=min(60, 5 * (2 ** self.request.retries)))
            except self.MaxRetriesExceededError:
                logger.error("process_whatsapp_message gave up: %s", exc)
                return "failed"
        # Programming bug — log loudly and stop. Retrying just wastes work.
        logger.exception("process_whatsapp_message permanent failure")
        return "failed"


@shared_task(bind=True, max_retries=3, default_retry_delay=5)
def rebuild_faiss_index(self, user_id: Any) -> int:
    """Rebuild a single user's FAISS index from scratch."""
    try:
        return faiss_engine.rebuild_user_index(user_id)
    except Exception as exc:  # noqa: BLE001
        if is_transient_error(exc):
            raise self.retry(exc=exc)
        logger.exception("rebuild_faiss_index permanent failure")
        return 0


@shared_task(bind=True, max_retries=2, default_retry_delay=10)
def check_budget_alerts(self, expense_id: str) -> str:
    """Fire-and-forget WhatsApp nudge when a freshly-saved expense
    pushes its category past 80% or 100% of an active monthly budget.

    Idempotent within a calendar month: we cache the highest-tier
    threshold we've already alerted on and only message again when
    the user crosses a *new* threshold."""
    from datetime import date as _date
    from decimal import Decimal

    from django.core.cache import cache
    from django.db.models import Sum

    from ..models import Budget, Expense, WhatsAppSession

    try:
        expense = Expense.objects.select_related("user").get(id=expense_id)
    except Expense.DoesNotExist:
        return "missing_expense"

    today = expense.date or timezone.localdate()
    if not isinstance(today, _date):
        today = timezone.localdate()
    month_start = today.replace(day=1)

    budget = Budget.objects.filter(
        user_id=expense.user_id,
        category=expense.category,
        period="monthly",
        is_active=True,
    ).first()
    if not budget:
        return "no_budget"

    spent = Expense.objects.filter(
        user_id=expense.user_id,
        category=expense.category,
        date__gte=month_start,
        date__lte=today,
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    spent_f = float(spent)
    limit = float(budget.limit_amount or 0)
    if not limit:
        return "no_limit"
    pct = spent_f / limit * 100

    if pct >= 100:
        threshold = 100
    elif pct >= 80:
        threshold = 80
    else:
        threshold = 0

    if not threshold:
        return "below_threshold"

    cache_key = (
        f"budget_alert:{expense.user_id}:{expense.category}"
        f":{month_start.isoformat()}"
    )
    last_sent = cache.get(cache_key) or 0
    if threshold <= last_sent:
        return f"already_alerted:{last_sent}"

    session = (
        WhatsAppSession.objects.filter(
            user_id=expense.user_id, is_active=True
        )
        .order_by("-last_active")
        .first()
    )
    if not session:
        cache.set(cache_key, threshold, timeout=40 * 24 * 3600)
        return "no_whatsapp_session"

    if threshold == 100:
        msg = (
            f"🚨 *বাজেট সীমা ছাড়িয়ে গেছে!*\n"
            f"📂 {expense.get_category_display()}\n"
            f"💸 খরচ: ৳{spent_f:,.0f} / ৳{limit:,.0f} ({pct:.0f}%)\n"
            "এই মাসের বাকিটা সাবধানে চলুন 🙏"
        )
    else:
        msg = (
            f"⚠️ *বাজেটের কাছাকাছি*\n"
            f"📂 {expense.get_category_display()}\n"
            f"💸 খরচ: ৳{spent_f:,.0f} / ৳{limit:,.0f} ({pct:.0f}%)\n"
            "এখনো সময় আছে — কন্ট্রোল রাখুন 💪"
        )

    try:
        evolution_service.send_text_message(session.phone_number, msg)
    except Exception as exc:  # noqa: BLE001
        if is_transient_error(exc):
            raise self.retry(exc=exc)
        logger.exception("budget alert send failed")
        return "send_failed"

    cache.set(cache_key, threshold, timeout=40 * 24 * 3600)
    return f"alerted:{threshold}"


@shared_task(bind=True, max_retries=3, default_retry_delay=5)
def generate_analytics_cache(self, user_id: Any, period: str) -> bool:
    """Compute analytics for a user/period and persist to
    ExpenseAnalyticsCache. ``period`` is a free-form key like
    ``2026-05`` or ``last_7_days``."""
    from ..models import ExpenseAnalyticsCache

    today = timezone.localdate()
    if period == "last_7_days":
        start = today - timedelta(days=6)
        end = today
    elif period == "last_30_days":
        start = today - timedelta(days=29)
        end = today
    elif period == "this_month":
        start = today.replace(day=1)
        end = today
    else:
        try:
            year, month = period.split("-")
            start = datetime(int(year), int(month), 1).date()
            if start.month == 12:
                end = start.replace(year=start.year + 1, month=1) - timedelta(days=1)
            else:
                end = start.replace(month=start.month + 1) - timedelta(days=1)
        except Exception:  # noqa: BLE001
            start = today.replace(day=1)
            end = today

    try:
        stats = rag_engine.get_aggregate_stats(user_id, start, end)
        ExpenseAnalyticsCache.objects.update_or_create(
            user_id=user_id,
            period_key=period,
            defaults={
                "analytics_data": stats,
                "expires_at": timezone.now() + timedelta(hours=1),
            },
        )
        return True
    except Exception as exc:  # noqa: BLE001
        if is_transient_error(exc):
            raise self.retry(exc=exc)
        logger.exception("generate_analytics_cache permanent failure")
        return False
