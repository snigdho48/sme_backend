"""Universal expense parser.

All four input modalities (image, text, voice, PDF) funnel through GPT-4o
and return the same JSON shape — :data:`EXPENSE_JSON_SCHEMA` — so every
downstream consumer (Celery, REST, WhatsApp bot) can treat them
identically."""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import tempfile
from typing import Any

from django.conf import settings

from .ai_usage import enforce_ai_limits, record_ai_usage
from .common import bangla_to_ascii_digits, compress_image_for_vision
from .openai_client import get_openai_client

logger = logging.getLogger(__name__)


EXPENSE_JSON_SCHEMA: dict[str, Any] = {
    "amount": "float — total amount of the expense, null if not found",
    "currency": "string — ISO/short code, default 'BDT'",
    "date": "string — YYYY-MM-DD; if missing default to today",
    "vendor": "string — merchant or counter-party name",
    "category": (
        "string — one of: food, transport, utilities, medical, education, "
        "shopping, salary, rent, entertainment, office, inventory, other"
    ),
    "subcategory": "string — optional finer label, '' if unknown",
    "payment_method": (
        "string — one of: cash, bkash, nagad, rocket, card, bank_transfer"
    ),
    "items": [
        {"name": "string", "qty": "float", "unit_price": "float"}
    ],
    "vat": "float or null",
    "notes": "string — short free-form note, '' if unknown",
    "confidence": "float between 0 and 1",
}


_VALID_CATEGORIES = {
    "food", "transport", "utilities", "medical", "education", "shopping",
    "salary", "rent", "entertainment", "office", "inventory", "other",
}
_VALID_PAYMENTS = {
    "cash", "bkash", "nagad", "rocket", "card", "bank_transfer",
}


def _normalise(parsed: dict, default_confidence: float = 0.85) -> dict:
    """Coerce GPT output into a safe shape. Drops invalid enum values
    and stringifies numbers when they come back unexpectedly typed."""
    if not isinstance(parsed, dict):
        return {"amount": None, "confidence": 0.0}

    out: dict[str, Any] = dict(parsed)
    out.setdefault("currency", "BDT")
    out.setdefault("vendor", "")
    out.setdefault("subcategory", "")
    out.setdefault("notes", "")
    out.setdefault("items", [])
    out.setdefault("vat", None)

    cat = (out.get("category") or "other").strip().lower()
    out["category"] = cat if cat in _VALID_CATEGORIES else "other"

    pm = (out.get("payment_method") or "cash").strip().lower()
    out["payment_method"] = pm if pm in _VALID_PAYMENTS else "cash"

    if out.get("confidence") is None:
        out["confidence"] = default_confidence

    return out


def _chat_json(
    system_prompt: str,
    user_content: list | str,
    *,
    user_id: int | None = None,
    feature: str = "parse",
) -> dict:
    """Call GPT-4o asking for a strict JSON object back. Wraps both the
    text-only and vision call shapes."""
    if user_id is not None and settings.OPENAI_API_KEY:
        enforce_ai_limits(int(user_id))
    client = get_openai_client()
    messages = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": user_content
            if isinstance(user_content, list)
            else [{"type": "text", "text": user_content}],
        },
    ]
    response = client.chat.completions.create(
        model=settings.OPENAI_CHAT_MODEL,
        response_format={"type": "json_object"},
        messages=messages,
        temperature=0,
    )
    if user_id is not None and settings.OPENAI_API_KEY:
        usage = getattr(response, "usage", None)
        record_ai_usage(
            user_id=int(user_id),
            feature=feature,
            model=settings.OPENAI_CHAT_MODEL,
            prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        )
    raw = response.choices[0].message.content or "{}"
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("GPT returned non-JSON: %s", raw)
        return {"amount": None, "confidence": 0.0}


# ---------------------------------------------------------------------------
# Public parsers
# ---------------------------------------------------------------------------
_BASE_INSTRUCTION = (
    "You are a precise receipt and expense parser for a Bangladeshi user. "
    "Always reply with a single valid JSON object that follows EXACTLY "
    "this schema:\n"
    f"{json.dumps(EXPENSE_JSON_SCHEMA, indent=2)}\n"
    "The user may write in Bangla, English or mixed. Money may be in "
    "BDT (৳, taka, টাকা). Categories MUST be one of the listed enum "
    "values; default to 'other' if unsure. Payment method MUST be one "
    "of the enum values; default to 'cash'. If the input is not an "
    "expense, return {\"amount\": null, \"confidence\": 0.0}. Output "
    "ONLY the JSON, no prose."
)


_VISION_USER_PROMPT = (
    "Extract all expense / receipt information from this image. "
    "এই রসিদ বা ছবি থেকে সব তথ্য বের করো। "
    "User caption: {caption}"
)


def _vision_content(image_url: str, caption: str) -> list[dict]:
    """Build the user-message ``content`` array that GPT-4o Vision
    accepts. Used for both the data-URL and remote-URL paths so the
    rest of the pipeline doesn't care which one was used."""
    return [
        {"type": "text", "text": _VISION_USER_PROMPT.format(
            caption=caption or "(none)"
        )},
        {"type": "image_url", "image_url": {"url": image_url}},
    ]


def parse_from_image(image_bytes: bytes, user_caption: str = "", user_id: int | None = None) -> dict:
    """Send a receipt **as raw bytes** to GPT-4o Vision via a data URL.

    The image is downscaled to ~1280px on the long edge and re-encoded
    as JPEG before upload. This typically cuts the vision-token cost
    by 3–5× without losing OCR fidelity."""
    compressed, mime = compress_image_for_vision(image_bytes)
    b64 = base64.b64encode(compressed).decode("ascii")
    data_url = f"data:{mime};base64,{b64}"
    parsed = _chat_json(
        _BASE_INSTRUCTION,
        _vision_content(data_url, user_caption),
        user_id=user_id,
        feature="parse_image",
    )
    return _normalise(parsed, default_confidence=0.85)


def parse_from_image_url(
    image_url: str, user_caption: str = "", user_id: int | None = None
) -> dict:
    """Send a receipt **by URL** to GPT-4o Vision.

    Use this when the image is already hosted somewhere OpenAI can
    fetch — our own ``/media/`` URLs once exposed publicly, S3 / CDN
    objects, etc. Skips the download-and-re-encode round-trip the
    bytes path requires.

    Returns the same normalised expense JSON shape as ``parse_from_image``."""
    if not image_url or not image_url.startswith(("http://", "https://")):
        raise ValueError(
            "parse_from_image_url requires a public http(s) URL; "
            "use parse_from_image() for local bytes."
        )
    parsed = _chat_json(
        _BASE_INSTRUCTION,
        _vision_content(image_url, user_caption),
        user_id=user_id,
        feature="parse_image_url",
    )
    return _normalise(parsed, default_confidence=0.8)


def parse_from_text(text: str, user_id: int | None = None) -> dict:
    """Pull structured expense data out of a free-form text message
    (Bangla, English, or mixed). Bangla numerals are normalised to
    ASCII digits before hitting the LLM so amounts come back as proper
    numbers regardless of input style."""
    normalised = bangla_to_ascii_digits(text)
    user = (
        "Extract expense info from this message which may be in Bangla, "
        "English or mixed. Examples: 'আজকে ৳৫০০ bkash দিলাম Karim-কে', "
        "'paid 200 taka for rickshaw', '500 grocery'.\n"
        f"Message: {normalised}"
    )
    parsed = _chat_json(_BASE_INSTRUCTION, user, user_id=user_id, feature="parse_text")
    return _normalise(parsed, default_confidence=0.8)


def parse_from_voice_transcript(transcript: str, user_id: int | None = None) -> dict:
    """Voice transcripts share the same shape as text — delegate."""
    return parse_from_text(transcript, user_id=user_id)


def parse_from_pdf_text(text: str, user_id: int | None = None) -> dict:
    """Specialised prompt for invoice / bank-statement style PDFs where
    the layout has line items and totals."""
    instruction = (
        _BASE_INSTRUCTION
        + " The user will paste extracted PDF text from an invoice or "
        "bank statement. Pull a single overall expense; itemise lines "
        "into the items[] array."
    )
    parsed = _chat_json(
        instruction, f"PDF text:\n{text}", user_id=user_id, feature="parse_pdf"
    )
    return _normalise(parsed, default_confidence=0.75)


def extract_text_from_pdf_bytes(pdf_bytes: bytes) -> tuple[str, str]:
    """Extract text from raw PDF bytes.

    Returns `(text, method)` where method is one of:
    - `pypdf` for normal extraction
    - `decode-fallback` when parser is unavailable or failed
    """
    text = ""
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages: list[str] = []
        for page in reader.pages:
            pages.append(page.extract_text() or "")
        text = "\n".join(pages).strip()
        if text:
            return text, "pypdf"
    except Exception:  # noqa: BLE001
        logger.exception("PDF text extraction via pypdf failed")

    # Last-resort fallback: best-effort byte decode so the pipeline
    # still returns a graceful "no amount found" message.
    text = pdf_bytes.decode("utf-8", errors="ignore").strip()
    return text, "decode-fallback"


def transcribe_audio(
    audio_bytes: bytes, filename: str = "audio.ogg", user_id: int | None = None
) -> str:
    """Whisper transcription. Saves to a temp file because the OpenAI
    SDK expects a file-like object with a real filename for MIME
    sniffing. Hints Bangla but Whisper auto-detects mixed speech well."""
    suffix = os.path.splitext(filename)[1] or ".ogg"
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    try:
        tmp.write(audio_bytes)
        tmp.flush()
        tmp.close()

        if user_id is not None and settings.OPENAI_API_KEY:
            enforce_ai_limits(int(user_id))
        client = get_openai_client()
        with open(tmp.name, "rb") as fh:
            resp = client.audio.transcriptions.create(
                model=settings.OPENAI_WHISPER_MODEL,
                file=fh,
                language="bn",
            )
        if user_id is not None and settings.OPENAI_API_KEY:
            text_out = getattr(resp, "text", "") or ""
            # Whisper responses usually do not include token usage.
            # Use a rough estimate so request-based guardrails still work.
            est_completion = max(len(text_out) // 4, 1) if text_out else 1
            record_ai_usage(
                user_id=int(user_id),
                feature="transcribe_audio",
                model=settings.OPENAI_WHISPER_MODEL,
                prompt_tokens=0,
                completion_tokens=est_completion,
            )
        return getattr(resp, "text", "") or ""
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
