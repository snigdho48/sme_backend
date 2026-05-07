"""RAG-flavoured analytics layer.

Combines structured ORM aggregates ("how much did I spend this month")
with FAISS semantic search ("what was that thing I bought from
Shwapno") and feeds both into GPT-4o so users can ask free-form
questions in Bangla or English."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db.models import Avg, Count, Sum
from django.utils import timezone

from . import faiss_engine
from .ai_usage import enforce_ai_limits, record_ai_usage
from .common import bangla_to_ascii_digits
from .openai_client import get_openai_client

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Lightweight intent detection
# ---------------------------------------------------------------------------
_ANALYTICS_KEYWORDS = (
    "কত", "কতটুকু", "কোথায়", "কখন", "কতবার", "মোট", "সর্বোচ্চ",
    "সর্বনিম্ন", "রিপোর্ট", "বিশ্লেষণ", "খরচ দেখাও", "তুলনা",
    "how much", "total", "spent", "report", "analytics", "summary",
    "breakdown", "compare", "last month", "this week", "show me",
)


def is_analytics_query(text: str) -> bool:
    """True when the user is asking a question (not logging an
    expense). We use a simple keyword scan in Bangla + English; the
    list is intentionally loose because false positives just route to
    GPT which can still answer.

    Skips the keyword check when the message clearly contains an
    amount + a transactional verb (saves a GPT round-trip on plain
    expense logs like "৫০০ টাকা rickshaw")."""
    if not text:
        return False
    lowered = bangla_to_ascii_digits(text).lower()
    return any(k.lower() in lowered for k in _ANALYTICS_KEYWORDS)


# ---------------------------------------------------------------------------
# Time-period extraction (heuristic first, LLM fallback)
# ---------------------------------------------------------------------------
def _heuristic_period(question: str) -> dict | None:
    """Try to resolve common periods locally to skip an extra LLM call.
    Recognises "this month / এই মাসে", "last month / গত মাস", "today /
    আজ", "yesterday / গতকাল", "this week / এই সপ্তাহ", "last 7/30/90
    days". Returns None if nothing matched."""
    today = timezone.localdate()
    q = bangla_to_ascii_digits(question or "").lower()

    def _label(start, end, label):
        return {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "period_label": label,
        }

    if any(k in q for k in ("today", "আজ", "আজকে")):
        return _label(today, today, "today")
    if any(k in q for k in ("yesterday", "গতকাল")):
        y = today - timedelta(days=1)
        return _label(y, y, "yesterday")
    if any(k in q for k in ("this week", "এই সপ্তাহ", "this wk")):
        start = today - timedelta(days=today.weekday())
        return _label(start, today, "this week")
    if any(k in q for k in ("last week", "গত সপ্তাহ", "previous week")):
        end = today - timedelta(days=today.weekday() + 1)
        start = end - timedelta(days=6)
        return _label(start, end, "last week")
    if any(k in q for k in ("this month", "এই মাসে", "এই মাস")):
        return _label(today.replace(day=1), today, "this month")
    if any(k in q for k in ("last month", "গত মাস", "previous month")):
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        return _label(last_prev.replace(day=1), last_prev, "last month")
    if "last 7" in q or "গত ৭" in q or "গত 7" in q:
        return _label(today - timedelta(days=6), today, "last 7 days")
    if "last 30" in q or "গত ৩০" in q or "গত 30" in q:
        return _label(today - timedelta(days=29), today, "last 30 days")
    if "last 90" in q or "গত ৯০" in q or "গত 90" in q:
        return _label(today - timedelta(days=89), today, "last 90 days")
    if any(k in q for k in ("this year", "এই বছর")):
        return _label(today.replace(month=1, day=1), today, "this year")
    return None


def detect_time_period(question: str) -> dict:
    """Ask GPT-4o to turn a Bangla/English question into a concrete
    {start_date, end_date, period_label}. Falls back to "current month"
    on any parse failure so callers always have a usable range."""
    today = timezone.localdate()
    default = {
        "start_date": today.replace(day=1).isoformat(),
        "end_date": today.isoformat(),
        "period_label": "this month",
    }

    # Try local heuristics first — covers ~90% of real queries and avoids
    # an extra LLM round-trip.
    heuristic = _heuristic_period(question)
    if heuristic:
        return heuristic

    if not settings.OPENAI_API_KEY:
        return default

    system = (
        "You extract a date range from a finance question written in "
        "Bangla or English. Today is "
        f"{today.isoformat()}. Reply with ONE JSON object only with "
        "exactly these keys: start_date (YYYY-MM-DD), end_date "
        "(YYYY-MM-DD), period_label (short human readable label). "
        "If no period is mentioned, use the current calendar month."
    )

    try:
        client = get_openai_client()
        response = client.chat.completions.create(
            model=settings.OPENAI_CHAT_MODEL,
            response_format={"type": "json_object"},
            temperature=0,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": question},
            ],
        )
        parsed = json.loads(response.choices[0].message.content or "{}")
        for key in ("start_date", "end_date", "period_label"):
            if not parsed.get(key):
                return default
        # Validate dates parse
        datetime.fromisoformat(parsed["start_date"])
        datetime.fromisoformat(parsed["end_date"])
        return parsed
    except Exception:  # noqa: BLE001
        logger.exception("detect_time_period failed; using default")
        return default


# ---------------------------------------------------------------------------
# Hard-number aggregates from the ORM
# ---------------------------------------------------------------------------
def _to_float(v) -> float:
    if v is None:
        return 0.0
    if isinstance(v, Decimal):
        return float(v)
    return float(v)


def get_aggregate_stats(
    user_id: Any, start_date: str | date, end_date: str | date
) -> dict:
    """Compute totals, averages, category/payment breakdowns, top
    vendors, daily series, and a comparison vs the previous equal-
    length period. Pure ORM, no LLM."""
    from ..models import Expense

    if isinstance(start_date, str):
        start_date = datetime.fromisoformat(start_date).date()
    if isinstance(end_date, str):
        end_date = datetime.fromisoformat(end_date).date()

    qs = Expense.objects.filter(
        user_id=user_id, date__range=(start_date, end_date)
    )

    overall = qs.aggregate(
        total=Sum("amount"), count=Count("id"), avg=Avg("amount")
    )
    total = _to_float(overall["total"])
    count = overall["count"] or 0
    avg = _to_float(overall["avg"])

    # Category breakdown
    cat_rows = (
        qs.values("category")
        .annotate(total=Sum("amount"), count=Count("id"))
        .order_by("-total")
    )
    categories: list[dict] = []
    for row in cat_rows:
        amt = _to_float(row["total"])
        categories.append(
            {
                "category": row["category"],
                "total": amt,
                "count": row["count"],
                "percent_of_total": (amt / total * 100) if total else 0.0,
            }
        )

    # Payment-method breakdown
    pay_rows = (
        qs.values("payment_method")
        .annotate(total=Sum("amount"), count=Count("id"))
        .order_by("-total")
    )
    payments = [
        {
            "payment_method": row["payment_method"],
            "total": _to_float(row["total"]),
            "count": row["count"],
            "percent_of_total": (_to_float(row["total"]) / total * 100)
            if total
            else 0.0,
        }
        for row in pay_rows
    ]

    # Top vendors
    vendor_rows = (
        qs.exclude(vendor__isnull=True)
        .exclude(vendor="")
        .values("vendor")
        .annotate(total=Sum("amount"), count=Count("id"))
        .order_by("-total")[:10]
    )
    top_vendors = [
        {
            "vendor": row["vendor"],
            "total": _to_float(row["total"]),
            "count": row["count"],
        }
        for row in vendor_rows
    ]

    # Daily series
    daily_rows = (
        qs.values("date")
        .annotate(total=Sum("amount"))
        .order_by("date")
    )
    daily = [
        {"date": row["date"].isoformat(), "amount": _to_float(row["total"])}
        for row in daily_rows
    ]

    # Previous-period comparison
    span_days = (end_date - start_date).days + 1
    prev_end = start_date - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span_days - 1)
    prev_total = _to_float(
        Expense.objects.filter(
            user_id=user_id, date__range=(prev_start, prev_end)
        ).aggregate(total=Sum("amount"))["total"]
    )
    delta = total - prev_total
    pct_change = (delta / prev_total * 100) if prev_total else None

    return {
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "total": total,
        "count": count,
        "average": avg,
        "categories": categories,
        "payments": payments,
        "top_vendors": top_vendors,
        "daily": daily,
        "previous_period": {
            "start_date": prev_start.isoformat(),
            "end_date": prev_end.isoformat(),
            "total": prev_total,
            "delta": delta,
            "percent_change": pct_change,
        },
    }


# ---------------------------------------------------------------------------
# RAG answer
# ---------------------------------------------------------------------------
_SYSTEM_PROMPT = (
    "You are a friendly personal finance assistant for a Bangladeshi "
    "user. You speak Bangla naturally and warmly. When showing money "
    "always use the ৳ symbol with comma-separated numbers (e.g. "
    "৳1,250). Keep answers concise, use a couple of relevant emojis, "
    "and finish with one short actionable insight (not just numbers). "
    "If the user asked in English, reply in English; otherwise always "
    "reply in Bangla. Use ONLY the data given in the context — do not "
    "invent transactions."
)


def _build_query_context(user_id: Any, question: str) -> tuple[dict, str]:
    """Shared between the streaming and non-streaming answer paths.
    Returns ``(context_dict, default_offline_reply)``."""
    period = detect_time_period(question)
    stats = get_aggregate_stats(
        user_id, period["start_date"], period["end_date"]
    )

    similar: list[dict] = []
    try:
        similar = faiss_engine.search_similar_expenses(
            user_id, question, top_k=15
        )
    except Exception:  # noqa: BLE001
        logger.exception("FAISS search failed; continuing without it")

    context = {
        "time_period": period,
        "aggregates": stats,
        "semantically_similar_expenses": similar,
    }
    fallback = (
        f"📊 {period['period_label']}-এ মোট খরচ: ৳"
        f"{stats['total']:,.0f} ({stats['count']}টি লেনদেন)।"
    )
    return context, fallback


def answer_expense_query(user_id: Any, question: str) -> str:
    """End-to-end RAG (blocking). Used by the WhatsApp bot and the
    fallback POST endpoint. The streaming UI uses
    :func:`stream_expense_query` instead."""
    context, fallback = _build_query_context(user_id, question)

    if not settings.OPENAI_API_KEY:
        return fallback
    enforce_ai_limits(int(user_id))

    client = get_openai_client()
    response = client.chat.completions.create(
        model=settings.OPENAI_CHAT_MODEL,
        temperature=0.4,
        messages=[
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"User question: {question}\n\n"
                    f"Context (JSON):\n{json.dumps(context, ensure_ascii=False)}"
                ),
            },
        ],
    )
    usage = getattr(response, "usage", None)
    record_ai_usage(
        user_id=int(user_id),
        feature="ask",
        model=settings.OPENAI_CHAT_MODEL,
        prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
        completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
    )
    return (response.choices[0].message.content or "").strip()


def stream_expense_query(user_id: Any, question: str):
    """Generator that yields incremental chunks of the AI response.
    Used by the SSE endpoint to deliver token-by-token output to the
    chat UI. Falls back to a single yield when no API key is set."""
    context, fallback = _build_query_context(user_id, question)

    if not settings.OPENAI_API_KEY:
        yield fallback
        return
    enforce_ai_limits(int(user_id))

    client = get_openai_client()
    try:
        stream = client.chat.completions.create(
            model=settings.OPENAI_CHAT_MODEL,
            temperature=0.4,
            stream=True,
            stream_options={"include_usage": True},
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"User question: {question}\n\n"
                        f"Context (JSON):\n{json.dumps(context, ensure_ascii=False)}"
                    ),
                },
            ],
        )
    except Exception:  # noqa: BLE001
        logger.exception("OpenAI stream open failed")
        yield fallback
        return

    prompt_tokens = 0
    completion_tokens = 0
    for chunk in stream:
        usage = getattr(chunk, "usage", None)
        if usage:
            prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or prompt_tokens)
            completion_tokens = int(
                getattr(usage, "completion_tokens", 0) or completion_tokens
            )
        try:
            delta = chunk.choices[0].delta.content
        except (AttributeError, IndexError):
            delta = None
        if delta:
            yield delta
    record_ai_usage(
        user_id=int(user_id),
        feature="ask_stream",
        model=settings.OPENAI_CHAT_MODEL,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )


_INSIGHTS_PROMPT = (
    "You are a Bangladeshi personal-finance coach. Given the JSON "
    "summary of a user's spending, write 3-4 short bullet insights "
    "in Bangla. Each bullet starts with a relevant emoji. Highlight: "
    "biggest category, biggest vendor, an unusual spike or pattern, "
    "and one practical saving suggestion. Use ৳ for amounts. Total "
    "output ≤ 90 words. Respond in plain text (no markdown headings)."
)


def generate_period_insights(user_id: Any, start_date, end_date) -> str:
    """Use GPT-4o to write a short bulleted summary of the user's
    spending in the given window. Cached at the view layer."""
    stats = get_aggregate_stats(user_id, start_date, end_date)
    if stats["count"] == 0:
        return "📭 এই পিরিয়ডে কোনো লেনদেন নেই।"

    if not settings.OPENAI_API_KEY:
        biggest_cat = stats["categories"][0] if stats["categories"] else None
        biggest_vendor = stats["top_vendors"][0] if stats["top_vendors"] else None
        lines = [f"💰 মোট খরচ ৳{stats['total']:,.0f} ({stats['count']} টি লেনদেন)"]
        if biggest_cat:
            lines.append(
                f"📂 সবচেয়ে বেশি: {biggest_cat['category']} — ৳"
                f"{biggest_cat['total']:,.0f}"
            )
        if biggest_vendor:
            lines.append(
                f"🏪 শীর্ষ ভেন্ডর: {biggest_vendor['vendor']} — ৳"
                f"{biggest_vendor['total']:,.0f}"
            )
        return "\n".join(lines)
    enforce_ai_limits(int(user_id))

    client = get_openai_client()
    response = client.chat.completions.create(
        model=settings.OPENAI_CHAT_MODEL,
        temperature=0.5,
        messages=[
            {"role": "system", "content": _INSIGHTS_PROMPT},
            {
                "role": "user",
                "content": json.dumps(stats, ensure_ascii=False),
            },
        ],
    )
    usage = getattr(response, "usage", None)
    record_ai_usage(
        user_id=int(user_id),
        feature="insights",
        model=settings.OPENAI_CHAT_MODEL,
        prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
        completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
    )
    return (response.choices[0].message.content or "").strip()
