"""Shared redaction and byte-bounding primitives for Online Judge payload snapshots."""
from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping
from typing import Any

from app.platform.security.chat_secret_guard import redact_telemetry_text, scrub_chat_secrets

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_CN_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_DSN_CRED_RE = re.compile(
    r"\b(?:rediss?|mysql|mariadb|mongodb(?:\+srv)?|amqps?|https?)://[^/\s:@]*:[^/\s@]+@",
    re.IGNORECASE,
)
_KV_SECRET_RE = re.compile(
    r"\b(?:access_token|refresh_token|id_token|token|passwd|password|secret|api_key)\s*[:=]\s*['\"]?[^\s,'\";]{4,}",
    re.IGNORECASE,
)


def _clean_text(value: Any, *, limit: int = 240, strip_html: bool = False) -> str:
    raw = str(value or "")[: max(limit * 4, 16_384)]
    if not raw.strip():
        return ""
    if strip_html:
        raw = html.unescape(_HTML_TAG_RE.sub(" ", raw))
    compact = _WS_RE.sub(" ", raw).strip()
    scrubbed = scrub_chat_secrets(compact).scrubbed_text
    scrubbed = redact_telemetry_text(scrubbed, max_len=max(limit * 4, 4096)) or ""
    scrubbed = _JWT_RE.sub("[REDACTED_JWT]", scrubbed)
    scrubbed = _DSN_CRED_RE.sub("[REDACTED_DSN]@", scrubbed)
    scrubbed = _KV_SECRET_RE.sub("[REDACTED_SECRET]", scrubbed)
    scrubbed = _EMAIL_RE.sub("[REDACTED_EMAIL]", scrubbed)
    scrubbed = _CN_PHONE_RE.sub("[REDACTED_PHONE]", scrubbed)
    if len(scrubbed) > limit:
        return scrubbed[: max(1, limit - 1)] + "…"
    return scrubbed


def _sanitize_bounded_obj(
    value: Any,
    *,
    max_depth: int = 3,
    max_items: int = 16,
    max_str: int = 200,
    max_bytes: int = 1500,
) -> Any:
    def _walk(node: Any, depth: int) -> Any:
        if node is None or isinstance(node, (bool, int, float)):
            return node
        if isinstance(node, str):
            return _clean_text(node, limit=max_str)
        if depth <= 0:
            return _clean_text(node, limit=min(max_str, 120))
        if isinstance(node, Mapping):
            out: dict[str, Any] = {}
            for idx, (k, v) in enumerate(node.items()):
                if idx >= max_items:
                    break
                key = _clean_text(k, limit=64)
                if key:
                    out[key] = _walk(v, depth - 1)
            return out
        if isinstance(node, (list, tuple)):
            return [_walk(item, depth - 1) for item in list(node)[:max_items]]
        return _clean_text(node, limit=max_str)

    cleaned = _walk(value, max_depth)
    if isinstance(cleaned, dict):
        bounded: dict[str, Any] = {}
        used = 2
        for k, v in cleaned.items():
            part = len(json.dumps({k: v}, ensure_ascii=False, default=str).encode("utf-8"))
            if bounded and used + part > max_bytes:
                break
            if not bounded and part > max_bytes:
                bounded[k] = _clean_text(v, limit=min(max_str, 160))
                break
            bounded[k] = v
            used += part
        return bounded
    return cleaned


def _bounded_list_by_bytes(items: list[dict[str, Any]], max_bytes: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    used = 2
    for item in items:
        encoded = len(json.dumps(item, ensure_ascii=False, default=str).encode("utf-8")) + 2
        if out and used + encoded > max_bytes:
            break
        if not out and encoded > max_bytes:
            out.append(item)
            break
        out.append(item)
        used += encoded
    return out


__all__ = ["_bounded_list_by_bytes", "_clean_text", "_sanitize_bounded_obj"]
