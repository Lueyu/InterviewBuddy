"""In-memory ephemeral multimodal media carrier for a single study_chat turn.

Raw base64 image payloads live ONLY in process memory for the active turn and are
never written to PostgreSQL JSONB, trajectories, or disk.
"""
from __future__ import annotations

import time
from typing import Any

_DEFAULT_TTL_SECONDS = 600.0
_MAX_ENTRIES = 64

_STORE: dict[tuple[int, int], tuple[float, list[dict[str, Any]]]] = {}


def _prune_expired(now: float) -> None:
    expired = [key for key, (expires_at, _parts) in _STORE.items() if expires_at <= now]
    for key in expired:
        _STORE.pop(key, None)


def register_ephemeral_image_parts(
    message_id: int,
    attempt: int,
    parts: list[dict[str, Any]],
    *,
    ttl_seconds: float = _DEFAULT_TTL_SECONDS,
) -> None:
    """Attach bounded OpenAI `image_url` parts to a specific `(message_id, attempt)` turn."""
    now = time.monotonic()
    _prune_expired(now)
    if not parts:
        _STORE.pop((int(message_id), int(attempt)), None)
        return
    if len(_STORE) >= _MAX_ENTRIES and (int(message_id), int(attempt)) not in _STORE:
        oldest_key = min(_STORE.items(), key=lambda item: item[1][0])[0]
        _STORE.pop(oldest_key, None)
    _STORE[(int(message_id), int(attempt))] = (
        now + max(30.0, float(ttl_seconds)),
        [dict(p) for p in parts],
    )


def peek_ephemeral_image_parts(message_id: int, attempt: int) -> list[dict[str, Any]]:
    """Return a shallow copy of registered image parts for `(message_id, attempt)` if unexpired."""
    now = time.monotonic()
    _prune_expired(now)
    entry = _STORE.get((int(message_id), int(attempt)))
    if entry is None:
        return []
    expires_at, parts = entry
    if expires_at <= now:
        _STORE.pop((int(message_id), int(attempt)), None)
        return []
    return [dict(p) for p in parts]


def clear_ephemeral_image_parts(message_id: int, attempt: int | None = None) -> None:
    """Release ephemeral image payloads immediately when a turn finishes, fails, or cancels."""
    mid = int(message_id)
    if attempt is not None:
        _STORE.pop((mid, int(attempt)), None)
        return
    for key in [k for k in _STORE if k[0] == mid]:
        _STORE.pop(key, None)


__all__ = [
    "clear_ephemeral_image_parts",
    "peek_ephemeral_image_parts",
    "register_ephemeral_image_parts",
]
