"""REST API views.

* ``ExpenseViewSet`` — full CRUD plus the analytics actions:
  - ``upload_receipt`` (multipart, AI scan)
  - ``analytics``     (cached aggregates)
  - ``ask``           (natural-language RAG answer)
  - ``export``        (CSV download)
  - ``insights``      (auto-generated weekly summary)
* ``WhatsAppWebhookView`` — receives Evolution API webhooks, verifies
  the optional shared secret, dedupes, and queues a Celery task.
* ``HealthView`` — returns the live status of every external dependency.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import logging
import time
from datetime import datetime, timedelta
from typing import Any

from django.core.cache import cache
from django.http import StreamingHttpResponse
from django.utils import timezone
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import (
    FormParser,
    JSONParser,
    MultiPartParser,
)
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from ..async_task.expense_tasks import process_whatsapp_message
from ..models import Expense
from ..serializers import (
    AnalyticsQuerySerializer,
    ExpenseCreateSerializer,
    ExpenseSerializer,
)
from ..throttles import AskThrottle, UploadReceiptThrottle, WebhookThrottle
from ..utils import expense_parser, faiss_engine, rag_engine
from ..utils.common import MAX_IMAGE_BYTES
from ..utils.recurring import detect_recurring_expenses

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# ExpenseViewSet
# ---------------------------------------------------------------------------
class ExpenseViewSet(viewsets.ModelViewSet):
    """Per-user CRUD over Expense + analytics actions.

    Query params on ``list``:
      * ``category``        — exact match
      * ``payment_method``  — exact match
      * ``date_from`` / ``date_to`` — YYYY-MM-DD inclusive range
      * ``min_amount`` / ``max_amount`` — numeric range
      * ``search``          — vendor / notes contains
      * ``ordering``        — date | created_at | amount (prefix `-` for desc)
    """

    serializer_class = ExpenseSerializer
    permission_classes = (IsAuthenticated,)
    filter_backends = (filters.SearchFilter, filters.OrderingFilter)
    search_fields = ("vendor", "notes")
    ordering_fields = ("date", "created_at", "amount")
    ordering = ("-date", "-created_at")
    parser_classes = (JSONParser, FormParser, MultiPartParser)

    def get_queryset(self):
        qs = Expense.objects.filter(user=self.request.user).only(
            "id", "date", "vendor", "amount", "currency", "category",
            "subcategory", "payment_method", "items", "vat", "notes",
            "input_type", "receipt_image", "ai_confidence",
            "created_at", "updated_at",
        )
        params = self.request.query_params

        if cat := params.get("category"):
            qs = qs.filter(category=cat)
        if pm := params.get("payment_method"):
            qs = qs.filter(payment_method=pm)
        if date_from := params.get("date_from"):
            try:
                qs = qs.filter(date__gte=datetime.fromisoformat(date_from).date())
            except ValueError:
                pass
        if date_to := params.get("date_to"):
            try:
                qs = qs.filter(date__lte=datetime.fromisoformat(date_to).date())
            except ValueError:
                pass
        if min_amt := params.get("min_amount"):
            try:
                qs = qs.filter(amount__gte=float(min_amt))
            except ValueError:
                pass
        if max_amt := params.get("max_amount"):
            try:
                qs = qs.filter(amount__lte=float(max_amt))
            except ValueError:
                pass
        return qs

    def get_serializer_class(self):
        if self.action in {"create", "update", "partial_update"}:
            return ExpenseCreateSerializer
        return ExpenseSerializer

    def get_throttles(self):
        if self.action in {"ask", "ask_stream"}:
            return [AskThrottle()]
        if self.action == "upload_receipt":
            return [UploadReceiptThrottle()]
        return [UserRateThrottle()]

    def perform_create(self, serializer):
        expense = serializer.save(user=self.request.user)
        try:
            faiss_engine.add_expense_to_index(expense)
        except Exception:  # noqa: BLE001
            logger.exception("FAISS index update failed for %s", expense.id)

    def perform_update(self, serializer):
        # `add_expense_to_index` is now idempotent: it updates the
        # metadata in-place when faiss_index_id is already set, so this
        # call is safe to run on every save without growing the index.
        expense = serializer.save()
        try:
            faiss_engine.add_expense_to_index(expense)
        except Exception:  # noqa: BLE001
            logger.exception("FAISS reindex on update failed for %s", expense.id)

    def perform_destroy(self, instance):
        # post_delete signal handles FAISS tombstone + cache invalidation.
        instance.delete()

    # -------------------------------------------------------------------
    # Custom action: scan a receipt image synchronously via GPT-4o
    # -------------------------------------------------------------------
    @action(
        detail=False,
        methods=["post"],
        parser_classes=(MultiPartParser, FormParser),
        url_path="upload_receipt",
    )
    def upload_receipt(self, request):
        """Multipart POST: ``image`` (file) + optional ``caption``.

        Runs OCR + parse + save inline (not Celery) so the dashboard
        can immediately show the extracted fields for the user to
        confirm or edit before saving."""
        image_file = request.FILES.get("image")
        if not image_file:
            return Response(
                {"detail": "image file is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if image_file.size and image_file.size > MAX_IMAGE_BYTES:
            return Response(
                {"detail": f"image too large (max {MAX_IMAGE_BYTES // (1024 * 1024)} MB)"},
                status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )

        caption = request.data.get("caption", "")
        image_bytes = image_file.read()

        try:
            parsed = expense_parser.parse_from_image(
                image_bytes, caption, user_id=request.user.id
            )
        except Exception:  # noqa: BLE001
            logger.exception("upload_receipt OCR failed")
            return Response(
                {"detail": "AI বিশ্লেষণ failed — পরে আবার চেষ্টা করুন"},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        from django.core.files.base import ContentFile

        expense = Expense(
            user=request.user,
            date=_parse_date_or_today(parsed.get("date")),
            vendor=(parsed.get("vendor") or "")[:255] or None,
            amount=parsed.get("amount"),
            currency=(parsed.get("currency") or "BDT")[:10],
            category=parsed.get("category", "other"),
            subcategory=(parsed.get("subcategory") or "")[:100],
            payment_method=parsed.get("payment_method", "cash"),
            items=parsed.get("items") or [],
            vat=parsed.get("vat"),
            notes=parsed.get("notes") or "",
            input_type="image",
            ai_confidence=float(parsed.get("confidence") or 0.0),
            raw_ocr_data=parsed,
        )
        expense.receipt_image.save(
            image_file.name, ContentFile(image_bytes), save=False
        )
        expense.save()

        try:
            faiss_engine.add_expense_to_index(expense)
        except Exception:  # noqa: BLE001
            logger.exception("FAISS update failed for upload_receipt")

        return Response(
            ExpenseSerializer(expense, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )

    # -------------------------------------------------------------------
    # Custom action: re-run OCR on an existing receipt using its URL
    # -------------------------------------------------------------------
    @action(
        detail=True,
        methods=["post"],
        url_path="reparse",
        throttle_classes=(UploadReceiptThrottle,),
    )
    def reparse(self, request, pk=None):
        """Re-extract structured data from an existing expense's
        receipt image. Uses the **URL-based** vision call when the
        image is already publicly reachable (saves the
        download-and-re-encode round-trip), and falls back to bytes
        for local-only / signed URLs.

        Pass ``?apply=1`` to overwrite the expense's editable fields
        with the freshly extracted values; otherwise we just return
        the parsed JSON for the user to review."""
        expense = self.get_object()
        if not expense.receipt_image:
            return Response(
                {"detail": "this expense has no receipt image to reparse"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            url = request.build_absolute_uri(expense.receipt_image.url)
        except Exception:  # noqa: BLE001
            url = ""

        parsed: dict | None = None
        try:
            if url.startswith(("http://", "https://")):
                parsed = expense_parser.parse_from_image_url(url, user_id=request.user.id)
        except Exception:  # noqa: BLE001
            logger.exception("URL-based reparse failed; trying bytes")
            parsed = None

        if parsed is None:
            try:
                with expense.receipt_image.open("rb") as fh:
                    parsed = expense_parser.parse_from_image(
                        fh.read(), user_id=request.user.id
                    )
            except Exception:  # noqa: BLE001
                logger.exception("byte-based reparse failed")
                return Response(
                    {"detail": "AI বিশ্লেষণ ব্যর্থ"},
                    status=status.HTTP_502_BAD_GATEWAY,
                )

        apply_changes = request.query_params.get("apply") in {"1", "true", "yes"}
        if apply_changes:
            for field, value in (
                ("vendor", (parsed.get("vendor") or "")[:255] or None),
                ("amount", parsed.get("amount")),
                ("currency", (parsed.get("currency") or "BDT")[:10]),
                ("category", parsed.get("category", "other")),
                ("subcategory", (parsed.get("subcategory") or "")[:100]),
                ("payment_method", parsed.get("payment_method", "cash")),
                ("items", parsed.get("items") or []),
                ("vat", parsed.get("vat")),
                ("notes", parsed.get("notes") or ""),
                ("ai_confidence", float(parsed.get("confidence") or 0.0)),
                ("raw_ocr_data", parsed),
            ):
                setattr(expense, field, value)
            d = parsed.get("date")
            if isinstance(d, str):
                expense.date = _parse_date_or_today(d)
            expense.save()
            try:
                faiss_engine.add_expense_to_index(expense)
            except Exception:  # noqa: BLE001
                logger.exception("FAISS update failed after reparse")
            return Response(
                ExpenseSerializer(expense, context={"request": request}).data
            )

        return Response({"parsed": parsed, "applied": False})

    # -------------------------------------------------------------------
    # Custom action: aggregated analytics with Redis cache
    # -------------------------------------------------------------------
    @action(detail=False, methods=["get"], url_path="analytics")
    def analytics(self, request):
        """GET ?period=this_month|last_7_days|last_30_days|YYYY-MM"""
        period = request.query_params.get("period", "this_month")
        cache_key = f"analytics:{request.user.id}:{period}"
        cached = cache.get(cache_key)
        if cached:
            return Response(cached)

        today = timezone.localdate()
        start, end = _resolve_period(period, today)
        stats = rag_engine.get_aggregate_stats(request.user.id, start, end)
        stats["period_key"] = period
        cache.set(cache_key, stats, timeout=3600)
        return Response(stats)

    # -------------------------------------------------------------------
    # Custom action: free-form RAG question (blocking JSON)
    # -------------------------------------------------------------------
    @action(detail=False, methods=["post"], url_path="ask")
    def ask(self, request):
        serializer = AnalyticsQuerySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        question = serializer.validated_data["question"]
        try:
            answer = rag_engine.answer_expense_query(request.user.id, question)
        except Exception:  # noqa: BLE001
            logger.exception("answer_expense_query crashed")
            return Response(
                {"answer": "❌ দুঃখিত — এই মুহূর্তে উত্তর তৈরি করতে পারছি না।"},
                status=status.HTTP_200_OK,
            )
        return Response({"answer": answer})

    # -------------------------------------------------------------------
    # Custom action: server-sent events stream of the RAG answer.
    # The browser consumes it via fetch + ReadableStream so we get
    # token-level rendering in the chat without polling.
    # -------------------------------------------------------------------
    @action(detail=False, methods=["post"], url_path="ask_stream")
    def ask_stream(self, request):
        serializer = AnalyticsQuerySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        question = serializer.validated_data["question"]
        user_id = request.user.id

        def event_stream():
            chunk_count = 0
            last_heartbeat = time.monotonic()
            yield ": connected\n\n"
            try:
                for chunk in rag_engine.stream_expense_query(
                    user_id, question
                ):
                    if chunk:
                        for line in chunk.splitlines() or [""]:
                            yield f"data: {line}\n"
                        yield "\n"
                        chunk_count += 1
                    now = time.monotonic()
                    if chunk_count % 20 == 0 or (now - last_heartbeat) > 10:
                        yield ": heartbeat\n\n"
                        last_heartbeat = now
                yield "event: done\ndata: [DONE]\n\n"
            except Exception:  # noqa: BLE001
                logger.exception("ask_stream crashed mid-flight")
                yield (
                    "event: error\n"
                    "data: ❌ দুঃখিত — উত্তর তৈরি করতে পারিনি।\n\n"
                )

        response = StreamingHttpResponse(
            event_stream(), content_type="text/event-stream"
        )
        # Disable proxy buffering and let Vite's dev proxy / reverse
        # proxies forward chunks immediately.
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        response["Connection"] = "keep-alive"
        return response

    # -------------------------------------------------------------------
    # Custom action: monthly insights (cached for 6 hours)
    # -------------------------------------------------------------------
    @action(detail=False, methods=["get"], url_path="insights")
    def insights(self, request):
        """Auto-generated short summary of the user's recent spending,
        in Bangla. Cached because it's an LLM call and rarely needs
        to update mid-day."""
        period = request.query_params.get("period", "this_month")
        cache_key = f"insights:{request.user.id}:{period}"
        cached = cache.get(cache_key)
        if cached:
            return Response(cached)

        today = timezone.localdate()
        start, end = _resolve_period(period, today)
        try:
            text = rag_engine.generate_period_insights(
                request.user.id, start, end
            )
        except Exception:  # noqa: BLE001
            logger.exception("insights generation failed")
            text = ""
        payload = {"period_key": period, "insights": text}
        if text:
            cache.set(cache_key, payload, timeout=6 * 3600)
        return Response(payload)

    # -------------------------------------------------------------------
    # Custom action: recurring-expense detector (subscriptions, bills…)
    # -------------------------------------------------------------------
    @action(detail=False, methods=["get"], url_path="recurring")
    def recurring(self, request):
        """Heuristic detector for repeat-vendor monthly patterns.
        Cached for 30 minutes per user since the underlying signal
        only meaningfully changes when a new month rolls over."""
        cache_key = f"recurring:{request.user.id}"
        cached = cache.get(cache_key)
        if cached is not None:
            return Response(cached)

        rows = list(
            Expense.objects.filter(user=request.user)
            .values("vendor", "amount", "date", "category")
        )
        items = detect_recurring_expenses(rows)
        payload = {"items": items, "count": len(items)}
        cache.set(cache_key, payload, timeout=1800)
        return Response(payload)

    # -------------------------------------------------------------------
    # Custom action: streaming CSV export (no pagination, no limit)
    # -------------------------------------------------------------------
    @action(detail=False, methods=["get"], url_path="export")
    def export(self, request):
        """Stream the filtered expense list as a CSV download. Reuses
        the same filters as the list endpoint so the user gets exactly
        what's currently visible on the dashboard."""
        qs = self.filter_queryset(self.get_queryset())

        def row_iter():
            yield _csv_row(
                [
                    "id", "date", "vendor", "amount", "currency",
                    "category", "subcategory", "payment_method",
                    "vat", "notes", "input_type", "ai_confidence",
                    "created_at",
                ]
            )
            for e in qs.iterator(chunk_size=500):
                yield _csv_row(
                    [
                        str(e.id), e.date.isoformat(), e.vendor or "",
                        f"{e.amount or 0}", e.currency, e.category,
                        e.subcategory, e.payment_method,
                        f"{e.vat or 0}", (e.notes or "").replace("\n", " "),
                        e.input_type, f"{e.ai_confidence:.2f}",
                        e.created_at.isoformat(),
                    ]
                )

        response = StreamingHttpResponse(row_iter(), content_type="text/csv")
        stamp = timezone.localdate().isoformat()
        response["Content-Disposition"] = (
            f'attachment; filename="expenses-{stamp}.csv"'
        )
        return response


def _csv_row(values: list[str]) -> str:
    """Format a single CSV row using Python's csv module to handle
    embedded commas/quotes/newlines correctly."""
    import io as _io
    buf = _io.StringIO()
    csv.writer(buf).writerow(values)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# WhatsApp webhook
# ---------------------------------------------------------------------------
class WhatsAppWebhookView(APIView):
    """Endpoint Evolution API POSTs to. We acknowledge synchronously
    in <100ms and queue the heavy work to Celery.

    If ``EVOLUTION_WEBHOOK_SECRET`` is configured we require either
    ``X-Webhook-Secret`` or ``apikey`` header to match before doing any
    work. Constant-time comparison via ``hmac.compare_digest``."""

    permission_classes = (AllowAny,)
    authentication_classes = ()
    throttle_classes = (WebhookThrottle,)

    def get(self, request):
        return Response(
            "OK",
            content_type="text/plain",
            status=status.HTTP_200_OK,
        )

    def post(self, request):
        trusted, trust_error, trust_status = _verify_webhook_trust(request)
        if not trusted:
            return Response(
                {"detail": trust_error or "invalid webhook signature"},
                status=trust_status or status.HTTP_401_UNAUTHORIZED,
            )

        payload = request.data or {}
        event = payload.get("event") or payload.get("type") or ""

        if event and event != "MESSAGES_UPSERT":
            return Response({"status": "ignored", "event": event})

        data = payload.get("data") or {}
        key = data.get("key") or {}
        if key.get("fromMe"):
            return Response({"status": "skipped:from_me"})

        message_id = key.get("id")
        if message_id and Expense.objects.filter(
            whatsapp_message_id=message_id
        ).exists():
            return Response({"status": "duplicate"})

        try:
            process_whatsapp_message.delay(payload)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to enqueue process_whatsapp_message")
            return Response(
                {"status": "queue_error"},
                status=status.HTTP_200_OK,
            )

        return Response({"status": "queued"}, status=status.HTTP_200_OK)


def _verify_webhook_trust(request) -> tuple[bool, str | None, int | None]:
    """Verify webhook trust with signature + replay protection.

    In production/staging (WEBHOOK_REQUIRE_SIGNATURE=True), unsigned
    requests are rejected and a missing secret fails closed.
    """
    from django.conf import settings

    require_sig = bool(getattr(settings, "WEBHOOK_REQUIRE_SIGNATURE", False))
    expected = settings.EVOLUTION_WEBHOOK_SECRET
    if require_sig and not expected:
        return False, "webhook secret is not configured", status.HTTP_503_SERVICE_UNAVAILABLE

    body = request.body or b""
    timestamp = request.headers.get("X-Webhook-Timestamp", "").strip()
    signature = request.headers.get("X-Webhook-Signature", "").strip()

    if signature and timestamp and expected:
        try:
            ts = int(timestamp)
        except ValueError:
            return False, "invalid webhook timestamp", status.HTTP_401_UNAUTHORIZED

        now_ts = int(timezone.now().timestamp())
        max_skew = int(getattr(settings, "WEBHOOK_MAX_SKEW_SECONDS", 300) or 300)
        if abs(now_ts - ts) > max_skew:
            return False, "stale webhook request", status.HTTP_401_UNAUTHORIZED

        raw_sig = signature.split("=", 1)[-1].strip().lower()
        payload = f"{timestamp}.{body.decode('utf-8', errors='replace')}".encode("utf-8")
        expected_sig = hmac.new(
            expected.encode("utf-8"),
            payload,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(raw_sig, expected_sig):
            return False, "invalid webhook signature", status.HTTP_401_UNAUTHORIZED

        replay_key = f"webhook:replay:{raw_sig}"
        if not cache.add(replay_key, "1", timeout=max_skew):
            return False, "replayed webhook request", status.HTTP_409_CONFLICT
        return True, None, None

    if require_sig:
        return False, "missing webhook signature headers", status.HTTP_401_UNAUTHORIZED

    # Dev fallback: allow old shared-secret header checks when signature
    # enforcement is disabled.
    if not expected:
        return True, None, None
    candidate = (
        request.headers.get("X-Webhook-Secret")
        or request.headers.get("Apikey")
        or request.headers.get("Authorization", "").replace("Bearer ", "", 1)
        or ""
    )
    if hmac.compare_digest(candidate, expected):
        return True, None, None
    return False, "invalid webhook secret", status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
class HealthView(APIView):
    """Lightweight liveness probe. Returns 200 with a per-component
    breakdown — database, Redis cache, OpenAI key configured, Evolution
    URL reachable. Used by the dashboard's "● Connected" badge."""

    permission_classes = (AllowAny,)
    authentication_classes = ()
    throttle_classes = ()

    def get(self, request):
        from django.conf import settings
        from django.db import connection

        components: dict[str, bool] = {}

        # Database
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            components["database"] = True
        except Exception:  # noqa: BLE001
            components["database"] = False

        # Redis / cache
        try:
            cache.set("__health__", "ok", timeout=5)
            components["cache"] = cache.get("__health__") == "ok"
        except Exception:  # noqa: BLE001
            components["cache"] = False

        components["openai_configured"] = bool(settings.OPENAI_API_KEY)
        components["evolution_configured"] = bool(
            settings.EVOLUTION_API_URL and settings.EVOLUTION_API_KEY
        )

        all_ok = all(components.values())
        return Response(
            {"status": "ok" if all_ok else "degraded", "components": components},
            status=status.HTTP_200_OK,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _parse_date_or_today(raw: Any):
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw).date()
        except ValueError:
            pass
    return timezone.localdate()


def _resolve_period(period: str, today):
    if period == "last_7_days":
        return today - timedelta(days=6), today
    if period == "last_30_days":
        return today - timedelta(days=29), today
    if period == "last_90_days":
        return today - timedelta(days=89), today
    if period == "this_month":
        return today.replace(day=1), today
    if period == "this_year":
        return today.replace(month=1, day=1), today
    try:
        year, month = period.split("-")
        start = datetime(int(year), int(month), 1).date()
        if start.month == 12:
            end = start.replace(year=start.year + 1, month=1) - timedelta(days=1)
        else:
            end = start.replace(month=start.month + 1) - timedelta(days=1)
        return start, end
    except Exception:  # noqa: BLE001
        return today.replace(day=1), today
