from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from ..models import AIUsageDaily


@dataclass
class UsageLimits:
    max_requests: int
    max_tokens: int


def _limits() -> UsageLimits:
    return UsageLimits(
        max_requests=int(getattr(settings, "AI_DAILY_REQUEST_LIMIT", 200) or 200),
        max_tokens=int(getattr(settings, "AI_DAILY_TOKEN_LIMIT", 300000) or 300000),
    )


def enforce_ai_limits(user_id: int) -> None:
    today = timezone.localdate()
    agg = AIUsageDaily.objects.filter(user_id=user_id, usage_date=today).aggregate(
        requests=Sum("request_count"),
        tokens=Sum("total_tokens"),
    )
    requests = int(agg["requests"] or 0)
    tokens = int(agg["tokens"] or 0)
    limits = _limits()
    if requests >= limits.max_requests:
        raise RuntimeError("daily AI request limit reached")
    if tokens >= limits.max_tokens:
        raise RuntimeError("daily AI token limit reached")


def record_ai_usage(
    *,
    user_id: int,
    feature: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    request_count: int = 1,
) -> None:
    usage_date = timezone.localdate()
    prompt_tokens = max(int(prompt_tokens or 0), 0)
    completion_tokens = max(int(completion_tokens or 0), 0)
    total_tokens = prompt_tokens + completion_tokens
    with transaction.atomic():
        row, _ = AIUsageDaily.objects.select_for_update().get_or_create(
            user_id=user_id,
            usage_date=usage_date,
            feature=feature,
            defaults={
                "request_count": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "model": model[:100],
            },
        )
        row.request_count += max(int(request_count or 0), 0)
        row.prompt_tokens += prompt_tokens
        row.completion_tokens += completion_tokens
        row.total_tokens += total_tokens
        row.model = model[:100]
        row.save(
            update_fields=[
                "request_count",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "model",
                "updated_at",
            ]
        )
