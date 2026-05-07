"""Thin wrapper around the self-hosted Evolution API (WhatsApp gateway).

Only the subset of endpoints we actually use is wrapped: send text,
typing indicator, download media, and a payload normaliser for the
``MESSAGES_UPSERT`` webhook so the rest of the codebase doesn't have
to know about Evolution's nested JSON shape."""

from __future__ import annotations

import logging
import re
from typing import Any

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.EVOLUTION_API_KEY}",
        "apikey": settings.EVOLUTION_API_KEY,
        "Content-Type": "application/json",
    }


def _instance() -> str:
    return settings.EVOLUTION_INSTANCE_NAME


def _base() -> str:
    return settings.EVOLUTION_API_URL.rstrip("/")


# ---------------------------------------------------------------------------
# Outbound
# ---------------------------------------------------------------------------
def send_text_message(phone: str, message: str) -> bool:
    """POST a plain-text WhatsApp message. Returns True on 2xx."""
    url = f"{_base()}/message/sendText/{_instance()}"
    payload = {"number": phone, "text": message}
    try:
        r = requests.post(url, json=payload, headers=_headers(), timeout=15)
        if r.status_code in (200, 201):
            return True
        logger.warning(
            "Evolution sendText failed status=%s body=%s",
            r.status_code,
            r.text[:300],
        )
        return False
    except requests.RequestException:
        logger.exception("Evolution sendText network error")
        return False


def send_typing_indicator(phone: str) -> None:
    """Show the "typing…" presence on the recipient's chat. Best-effort —
    failure here should never block the main message flow."""
    url = f"{_base()}/chat/sendPresence/{_instance()}"
    payload = {"number": phone, "presence": "composing", "delay": 1500}
    try:
        requests.post(url, json=payload, headers=_headers(), timeout=10)
    except requests.RequestException:
        logger.debug("typing indicator failed (non-fatal)")


def download_media(media_url: str) -> bytes:
    """Fetch raw bytes of a media URL. The Evolution API auth header is
    sent so signed/private URLs returned in webhooks still work."""
    r = requests.get(media_url, headers=_headers(), timeout=30)
    r.raise_for_status()
    return r.content


# ---------------------------------------------------------------------------
# Inbound webhook normalisation
# ---------------------------------------------------------------------------
_PHONE_CLEAN_RE = re.compile(r"@s\.whatsapp\.net|@c\.us|@g\.us")


def _clean_phone(jid: str) -> str:
    """Strip WhatsApp JID suffixes, leaving just the digits."""
    if not jid:
        return ""
    return _PHONE_CLEAN_RE.sub("", jid).split("@")[0]


def _safe_get(d: dict | None, *path: str, default: Any = None) -> Any:
    cur: Any = d
    for key in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
        if cur is None:
            return default
    return cur


def parse_incoming_webhook(payload: dict) -> dict:
    """Normalise a MESSAGES_UPSERT webhook into a flat dict.

    Returned keys: ``phone``, ``message_id``, ``type`` (text|image|audio|
    document|unknown), ``content`` (text or raw bytes), ``caption``,
    ``filename``, ``timestamp``, ``from_me``."""
    data = payload.get("data") or {}
    key = data.get("key") or {}
    msg = data.get("message") or {}

    phone = _clean_phone(key.get("remoteJid") or "")
    message_id = key.get("id") or ""
    from_me = bool(key.get("fromMe"))
    timestamp = data.get("messageTimestamp")

    # Text message
    text = (
        msg.get("conversation")
        or _safe_get(msg, "extendedTextMessage", "text")
        or _safe_get(msg, "ephemeralMessage", "message", "conversation")
    )
    if text:
        return {
            "phone": phone,
            "message_id": message_id,
            "type": "text",
            "content": text,
            "caption": "",
            "filename": "",
            "timestamp": timestamp,
            "from_me": from_me,
        }

    # Image
    image = msg.get("imageMessage") or _safe_get(
        msg, "ephemeralMessage", "message", "imageMessage"
    )
    if image:
        url = image.get("url") or image.get("directPath") or ""
        caption = image.get("caption") or ""
        try:
            blob = download_media(url) if url else b""
        except Exception:  # noqa: BLE001
            logger.exception("Failed to download image media")
            blob = b""
        return {
            "phone": phone,
            "message_id": message_id,
            "type": "image",
            "content": blob,
            "caption": caption,
            "filename": image.get("fileName") or "receipt.jpg",
            "timestamp": timestamp,
            "from_me": from_me,
        }

    # Audio / voice note
    audio = msg.get("audioMessage") or _safe_get(
        msg, "ephemeralMessage", "message", "audioMessage"
    )
    if audio:
        url = audio.get("url") or audio.get("directPath") or ""
        try:
            blob = download_media(url) if url else b""
        except Exception:  # noqa: BLE001
            logger.exception("Failed to download audio media")
            blob = b""
        return {
            "phone": phone,
            "message_id": message_id,
            "type": "audio",
            "content": blob,
            "caption": "",
            "filename": audio.get("fileName") or "voice.ogg",
            "timestamp": timestamp,
            "from_me": from_me,
        }

    # Document / PDF
    doc = msg.get("documentMessage") or _safe_get(
        msg, "ephemeralMessage", "message", "documentMessage"
    )
    if doc:
        url = doc.get("url") or doc.get("directPath") or ""
        try:
            blob = download_media(url) if url else b""
        except Exception:  # noqa: BLE001
            logger.exception("Failed to download document media")
            blob = b""
        return {
            "phone": phone,
            "message_id": message_id,
            "type": "document",
            "content": blob,
            "caption": doc.get("caption") or "",
            "filename": doc.get("fileName") or "document.pdf",
            "timestamp": timestamp,
            "from_me": from_me,
        }

    return {
        "phone": phone,
        "message_id": message_id,
        "type": "unknown",
        "content": "",
        "caption": "",
        "filename": "",
        "timestamp": timestamp,
        "from_me": from_me,
    }
