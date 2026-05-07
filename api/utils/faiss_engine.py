"""Per-user FAISS vector index manager.

Each user has their own IndexFlatIP (inner-product / cosine on
normalised vectors) saved as a binary file under
``settings.FAISS_INDEX_DIR``. The parallel ``UserFAISSIndex.metadata``
JSON list keeps a row-aligned mapping from FAISS positions back to
``Expense`` rows so we can reverse-lookup search hits without putting
the full Expense data into the vector store."""

from __future__ import annotations

import logging
import os
import tempfile
import time
from contextlib import contextmanager
from typing import Any

import faiss
import numpy as np
from django.conf import settings

from .openai_client import get_openai_client

logger = logging.getLogger(__name__)


def _embedding_dim() -> int:
    """Read the embedding dimension from settings every call so changes
    in the live ``django.conf.settings`` object (e.g. during tests) are
    respected without restarts."""
    return int(getattr(settings, "OPENAI_EMBEDDING_DIM", 1536) or 1536)


# ---------------------------------------------------------------------------
# Path / index file helpers
# ---------------------------------------------------------------------------
def get_user_index_path(user_id: Any) -> str:
    """Return the absolute path to a user's FAISS binary file."""
    return str(settings.FAISS_INDEX_DIR / f"user_{user_id}.faiss")


def load_or_create_index(user_id: Any) -> faiss.Index:
    """Load the user's FAISS index from disk, or create a fresh one.

    If the on-disk index has a different dimension than the currently
    configured embedding model, drop it — keeping it would raise
    ``RuntimeError: dimension mismatch`` on the next ``.add()``."""
    path = get_user_index_path(user_id)
    target_dim = _embedding_dim()
    if os.path.exists(path):
        try:
            existing = faiss.read_index(path)
            if existing.d == target_dim:
                return existing
            logger.warning(
                "FAISS index for user=%s has dim=%s but settings expect "
                "dim=%s — discarding so we can rebuild",
                user_id, existing.d, target_dim,
            )
        except Exception:  # noqa: BLE001 — corrupt file → rebuild
            logger.warning("Corrupt FAISS index for user=%s, rebuilding", user_id)
    return faiss.IndexFlatIP(target_dim)


def save_index(user_id: Any, index: faiss.Index) -> None:
    """Persist the FAISS index back to disk with atomic replace."""
    path = get_user_index_path(user_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f"user_{user_id}_", suffix=".faiss.tmp", dir=os.path.dirname(path)
    )
    os.close(fd)
    try:
        faiss.write_index(index, tmp_path)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


@contextmanager
def _user_lock(user_id: Any, timeout_sec: float = 10.0):
    """Cross-process lock for per-user FAISS read-modify-write operations."""
    lock_path = str(settings.FAISS_INDEX_DIR / f"user_{user_id}.lock")
    start = time.monotonic()
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
            break
        except FileExistsError:
            if (time.monotonic() - start) > timeout_sec:
                raise TimeoutError(f"Timed out waiting for FAISS lock for user {user_id}")
            time.sleep(0.05)
    try:
        yield
    finally:
        os.close(fd)
        try:
            os.remove(lock_path)
        except FileNotFoundError:
            pass


def _reconcile_metadata_length(metadata: list[dict], ntotal: int) -> list[dict]:
    """Make metadata length match index size to prevent position drift."""
    fixed = list(metadata)
    if len(fixed) > ntotal:
        return fixed[:ntotal]
    if len(fixed) < ntotal:
        fixed.extend({"deleted": True} for _ in range(ntotal - len(fixed)))
    return fixed


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------
def get_embedding(text: str) -> list[float]:
    """Call OpenAI embeddings and return a vector of the configured
    dimension. Passes the ``dimensions`` parameter for the 3-* family
    of models so the returned vector matches ``OPENAI_EMBEDDING_DIM``
    even when it's smaller than the model's native size (e.g. 512-d
    output from text-embedding-3-small to shrink FAISS storage)."""
    client = get_openai_client()
    model = settings.OPENAI_EMBEDDING_MODEL
    dim = _embedding_dim()

    kwargs: dict = {"model": model, "input": text or ""}
    # The `dimensions` arg is only supported by text-embedding-3-*.
    # ada-002 and earlier ignore (or reject) it.
    if model.startswith("text-embedding-3"):
        kwargs["dimensions"] = dim

    response = client.embeddings.create(**kwargs)
    vec = list(response.data[0].embedding)
    if len(vec) != dim:
        logger.warning(
            "Embedding length mismatch: model returned %d, expected %d. "
            "Adjusting OPENAI_EMBEDDING_DIM is recommended.",
            len(vec), dim,
        )
    return vec


def _normalise(vec: np.ndarray) -> np.ndarray:
    """L2-normalise so inner-product == cosine similarity."""
    norm = np.linalg.norm(vec)
    if norm == 0:
        return vec
    return vec / norm


def _build_text_for_expense(expense) -> str:
    """Serialise an Expense into a human-readable line that captures
    everything semantically relevant for similarity search."""
    item_names = []
    for it in (expense.items or []):
        if isinstance(it, dict):
            name = it.get("name")
            if name:
                item_names.append(str(name))
    parts = [
        f"date={expense.date}",
        f"vendor={expense.vendor or ''}",
        f"amount={expense.amount or 0} {expense.currency}",
        f"category={expense.category}",
        f"subcategory={expense.subcategory or ''}",
        f"payment={expense.payment_method}",
        f"notes={expense.notes or ''}",
        f"items={', '.join(item_names)}",
    ]
    return " | ".join(parts)


# ---------------------------------------------------------------------------
# Add / search / rebuild
# ---------------------------------------------------------------------------
def add_expense_to_index(expense) -> int:
    """Embed a single Expense, append the vector to the user's FAISS
    index, and append a metadata entry so we can reverse-lookup later.

    Idempotent: if the expense already has a ``faiss_index_id`` we just
    refresh its metadata row rather than appending a duplicate vector.
    Re-embedding on every edit would silently grow the index forever
    and pollute search results with stale rows.

    Returns the FAISS position (row index) of the (new or existing)
    vector."""
    from ..models import UserFAISSIndex

    meta_entry = _meta_entry(expense)
    dim = _embedding_dim()
    prepared_vec: np.ndarray | None = None
    if expense.faiss_index_id is None:
        text = _build_text_for_expense(expense)
        vec = np.asarray(get_embedding(text), dtype=np.float32)
        if vec.size != dim:
            raise ValueError(
                f"Embedding dimension mismatch: got {vec.size}, expected {dim}"
            )
        prepared_vec = _normalise(vec).reshape(1, dim)

    with _user_lock(expense.user_id):
        # ── In-place update path ────────────────────────────────────────
        if expense.faiss_index_id is not None:
            try:
                user_index = UserFAISSIndex.objects.get(user_id=expense.user_id)
                metadata = _reconcile_metadata_length(
                    list(user_index.metadata or []),
                    int(user_index.total_vectors or 0),
                )
                pos = expense.faiss_index_id
                if 0 <= pos < len(metadata):
                    metadata[pos] = meta_entry
                    user_index.metadata = metadata
                    user_index.save(update_fields=["metadata", "last_updated"])
                    return pos
            except UserFAISSIndex.DoesNotExist:
                pass  # fall through to append path

        # ── Append-new-vector path ──────────────────────────────────────
        index = load_or_create_index(expense.user_id)
        if prepared_vec is None:
            raise RuntimeError("Missing prepared embedding for append path")
        index.add(prepared_vec)
        new_position = index.ntotal - 1

        user_index, _ = UserFAISSIndex.objects.get_or_create(
            user_id=expense.user_id,
            defaults={
                "index_file_path": get_user_index_path(expense.user_id),
                "metadata": [],
                "total_vectors": 0,
            },
        )
        metadata = _reconcile_metadata_length(list(user_index.metadata or []), index.ntotal - 1)
        metadata.append(meta_entry)
        metadata = _reconcile_metadata_length(metadata, index.ntotal)
        user_index.metadata = metadata
        user_index.total_vectors = index.ntotal
        user_index.index_file_path = get_user_index_path(expense.user_id)
        user_index.save(
            update_fields=[
                "metadata", "total_vectors", "index_file_path", "last_updated",
            ]
        )

        save_index(expense.user_id, index)

        expense.faiss_index_id = new_position
        expense.save(update_fields=["faiss_index_id", "updated_at"])

        return new_position


def _meta_entry(expense) -> dict:
    """Compact reverse-lookup row stored alongside the FAISS vector."""
    return {
        "expense_id": str(expense.id),
        "date": str(expense.date),
        "vendor": expense.vendor or "",
        "amount": float(expense.amount or 0),
        "category": expense.category,
        "payment_method": expense.payment_method,
        "notes": (expense.notes or "")[:200],
    }


def search_similar_expenses(
    user_id: Any, query_text: str, top_k: int = 15
) -> list[dict]:
    """Embed the query and return the top-k metadata entries by cosine
    similarity. Returns an empty list when the index is empty."""
    from ..models import UserFAISSIndex

    index = load_or_create_index(user_id)
    if index.ntotal == 0:
        return []

    vec = np.asarray(get_embedding(query_text), dtype=np.float32)
    vec = _normalise(vec).reshape(1, _embedding_dim())

    k = min(top_k, index.ntotal)
    _scores, positions = index.search(vec, k)

    try:
        user_index = UserFAISSIndex.objects.get(user_id=user_id)
    except UserFAISSIndex.DoesNotExist:
        return []

    metadata = _reconcile_metadata_length(list(user_index.metadata or []), index.ntotal)
    out: list[dict] = []
    for pos in positions[0].tolist():
        if 0 <= pos < len(metadata):
            entry = metadata[pos]
            if isinstance(entry, dict) and entry.get("deleted"):
                continue
            out.append(entry)
    return out


def remove_expense_from_index(expense) -> None:
    """Mark a deleted expense as a tombstone in the metadata. We keep
    the actual FAISS vector position (rebuilding the binary index on
    every delete would be costly) but blank out the metadata so
    `search_similar_expenses` skips it. A periodic
    ``rebuild_faiss_index`` job is the right way to compact later."""
    from ..models import UserFAISSIndex

    if expense.faiss_index_id is None:
        return
    with _user_lock(expense.user_id):
        try:
            user_index = UserFAISSIndex.objects.get(user_id=expense.user_id)
        except UserFAISSIndex.DoesNotExist:
            return
        metadata = _reconcile_metadata_length(
            list(user_index.metadata or []),
            int(user_index.total_vectors or 0),
        )
        pos = expense.faiss_index_id
        if 0 <= pos < len(metadata):
            metadata[pos] = {"deleted": True}
            user_index.metadata = metadata
            user_index.save(update_fields=["metadata", "last_updated"])


def rebuild_user_index(user_id: Any) -> int:
    """Drop the user's index file and rebuild from scratch by walking
    every Expense row in chronological order. Returns the new vector
    count. Useful after bulk imports or schema changes."""
    from ..models import Expense, UserFAISSIndex

    path = get_user_index_path(user_id)
    with _user_lock(user_id):
        if os.path.exists(path):
            os.remove(path)

        fresh = faiss.IndexFlatIP(_embedding_dim())
        save_index(user_id, fresh)

        UserFAISSIndex.objects.update_or_create(
            user_id=user_id,
            defaults={
                "index_file_path": path,
                "metadata": [],
                "total_vectors": 0,
            },
        )

    qs = Expense.objects.filter(user_id=user_id).order_by("created_at")
    count = 0
    for expense in qs.iterator():
        try:
            add_expense_to_index(expense)
            count += 1
        except Exception:  # noqa: BLE001
            logger.exception("Failed to index expense %s", expense.id)

    # Final consistency reconciliation.
    with _user_lock(user_id):
        user_index = UserFAISSIndex.objects.filter(user_id=user_id).first()
        if user_index:
            index = load_or_create_index(user_id)
            metadata = _reconcile_metadata_length(list(user_index.metadata or []), index.ntotal)
            user_index.metadata = metadata
            user_index.total_vectors = index.ntotal
            user_index.save(update_fields=["metadata", "total_vectors", "last_updated"])
    return count
