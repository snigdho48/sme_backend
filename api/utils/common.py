"""Tiny cross-module helpers — kept dependency-free so anything in the
project (Celery tasks, parsers, views) can import without pulling in
heavy modules like faiss or openai."""

from __future__ import annotations

import io
from typing import Iterable

# Bangla → ASCII digit map. Used so that "৳৫০০" and "5oo" search/parse
# the same way without forcing the LLM to do the conversion.
_BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


def bangla_to_ascii_digits(text: str) -> str:
    """Replace Bengali numerals with their ASCII counterparts. Pass-through
    for non-string input."""
    if not isinstance(text, str):
        return text
    return text.translate(_BANGLA_DIGITS)


# ---------------------------------------------------------------------------
# Image compression
# ---------------------------------------------------------------------------
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB hard upload cap
TARGET_LONG_EDGE = 1280  # plenty for OCR; cuts vision token cost ~4×
JPEG_QUALITY = 82


def compress_image_for_vision(raw: bytes) -> tuple[bytes, str]:
    """Resize + JPEG-compress an image so we don't ship 4 MB of pixels to
    GPT-4o for every receipt. Returns ``(bytes, mime)``. On any decode
    error the original bytes are returned unchanged."""
    try:
        from PIL import Image, ImageOps  # imported lazily so non-image
        # code paths don't pay for Pillow startup
    except Exception:  # noqa: BLE001
        return raw, "image/jpeg"

    try:
        img = Image.open(io.BytesIO(raw))
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        w, h = img.size
        long_edge = max(w, h)
        if long_edge > TARGET_LONG_EDGE:
            scale = TARGET_LONG_EDGE / long_edge
            img = img.resize(
                (int(w * scale), int(h * scale)), Image.Resampling.LANCZOS
            )
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        return buf.getvalue(), "image/jpeg"
    except Exception:  # noqa: BLE001
        return raw, "image/jpeg"


# ---------------------------------------------------------------------------
# Transient-vs-permanent error classification for Celery retries
# ---------------------------------------------------------------------------
_TRANSIENT_NAMES: tuple[str, ...] = (
    "RequestException", "ConnectionError", "ReadTimeout", "Timeout",
    "ChunkedEncodingError", "RemoteDisconnected", "APITimeoutError",
    "RateLimitError", "APIConnectionError", "InternalServerError",
    "ServiceUnavailableError",
)


def is_transient_error(exc: BaseException) -> bool:
    """Heuristic: retry only on network or upstream-provider hiccups.
    Avoids retry-loops on bugs like KeyError, ValueError, TypeError."""
    if exc is None:
        return False
    return _class_chain(exc).intersection(_TRANSIENT_NAMES) != set()


def _class_chain(exc: BaseException) -> set[str]:
    out: set[str] = set()
    for cls in type(exc).__mro__:
        out.add(cls.__name__)
    return out


# ---------------------------------------------------------------------------
# Cache invalidation
# ---------------------------------------------------------------------------
ANALYTICS_CACHE_PERIODS: Iterable[str] = (
    "this_month", "last_7_days", "last_30_days", "last_90_days", "this_year",
)


def analytics_cache_keys(user_id) -> list[str]:
    """All Redis keys that depend on a given user's expense rollups.
    Used by signals to invalidate every period in one go."""
    return [f"analytics:{user_id}:{p}" for p in ANALYTICS_CACHE_PERIODS]
