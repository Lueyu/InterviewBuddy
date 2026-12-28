"""Signed single-note ticket and strict HTTP sandbox response builder for HTML explorable frames."""
from __future__ import annotations

import base64
import hmac
import time
from typing import Any
from urllib.parse import urlencode

from app.ai.eval.curriculum_validator import EXPLORABLE_SANDBOX_CSP
from app.platform.auth.security import auth_secret_bytes

_TICKET_PURPOSE = b"study_explorable_frame_v1:"
_DEFAULT_TTL_SECONDS = 1800
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEV_FRAME_ANCESTORS = " http://localhost:5173 http://127.0.0.1:5173 http://localhost:5174 http://127.0.0.1:5174"


def _sign_payload(payload_bytes: bytes) -> str:
    return hmac.digest(auth_secret_bytes(), _TICKET_PURPOSE + payload_bytes, "sha256").hex()[:32]


def issue_explorable_frame_ticket(
    *,
    workspace_id: int,
    note_id: int,
    version_id: int,
    ttl_seconds: int = _DEFAULT_TTL_SECONDS,
    now_ts: int | None = None,
) -> str:
    """Issue a short-lived HMAC ticket scoped strictly to one (workspace_id, note_id, version_id)."""
    exp = int(now_ts if now_ts is not None else time.time()) + max(60, min(ttl_seconds, 7200))
    raw = f"{int(workspace_id)}:{int(note_id)}:{int(version_id)}:{exp}".encode("ascii")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = _sign_payload(raw)
    return f"{encoded}.{sig}"


def verify_explorable_frame_ticket(
    ticket: str,
    *,
    expected_note_id: int,
    now_ts: int | None = None,
) -> tuple[int, int] | None:
    """Verify ticket signature, expiry, and note_id binding; return (workspace_id, version_id) or None."""
    if not ticket or "." not in ticket or len(ticket) > 256:
        return None
    encoded, sig = ticket.split(".", 1)
    if not encoded or len(sig) != 32:
        return None
    padded = encoded + ("=" * ((4 - len(encoded) % 4) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        parts = raw.decode("ascii").split(":")
    except Exception:
        return None
    if len(parts) != 4:
        return None
    expected_sig = _sign_payload(raw)
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        ws_id, note_id, ver_id, exp = (int(p) for p in parts)
    except ValueError:
        return None
    now = int(now_ts if now_ts is not None else time.time())
    if note_id != int(expected_note_id) or ws_id <= 0 or ver_id <= 0 or exp < now:
        return None
    return ws_id, ver_id


def build_explorable_frame_url(
    *,
    workspace_id: int,
    note_id: int,
    version_id: int,
) -> str:
    ticket = issue_explorable_frame_ticket(
        workspace_id=workspace_id,
        note_id=note_id,
        version_id=version_id,
    )
    query = urlencode({"v": str(int(version_id)), "ticket": ticket})
    return f"/api/v1/study/notes/{int(note_id)}/explorable?{query}"


def build_explorable_response_headers(
    *,
    request_host: str | None = None,
    client_host: str | None = None,
) -> dict[str, str]:
    """Return strict standalone HTTP headers for sandboxed HTML explorable documents."""
    host = (request_host or "").split(":", 1)[0].strip().lower().strip("[]")
    peer = (client_host or "").strip().lower().strip("[]")
    # Only widen frame-ancestors for local Vite dev ports when BOTH Host and client socket are loopback
    # (or testclient in unit tests), preventing spoofed Host headers over public networks.
    allow_dev_ancestors = host in _LOOPBACK_HOSTS and (
        not peer or peer in _LOOPBACK_HOSTS or peer == "testclient"
    )
    csp = EXPLORABLE_SANDBOX_CSP
    if allow_dev_ancestors:
        csp = csp.replace("frame-ancestors 'self'", f"frame-ancestors 'self'{_DEV_FRAME_ANCESTORS}")
    return {
        "Content-Security-Policy": csp,
        "X-Frame-Options": "SAMEORIGIN",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "private, no-store",
        "Cross-Origin-Resource-Policy": "same-site",
    }


def normalize_explorable_theme(raw: str | None) -> str:
    return "dark" if (raw or "").strip().lower() == "dark" else "light"


def format_html_validation_errors(issues: list[dict[str, Any]]) -> dict[str, Any]:
    messages = [str(it.get("message") or it.get("code") or "") for it in issues[:8]]
    return {
        "code": "INVALID_EXPLORABLE_HTML",
        "message": "HTML 讲义未通过安全静态门禁：" + "；".join(m for m in messages if m),
        "issues": issues[:15],
    }


__all__ = [
    "build_explorable_frame_url",
    "build_explorable_response_headers",
    "format_html_validation_errors",
    "issue_explorable_frame_ticket",
    "normalize_explorable_theme",
    "verify_explorable_frame_ticket",
]
