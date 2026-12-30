"""Canonical in-app route manifest shared by `ui_navigate` and frontend parity tests (IB-31 / B-01)."""
from __future__ import annotations

import posixpath
import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

ALLOWED_ROUTE_PREFIXES: tuple[str, ...] = (
    "/chat",
    "/voice",
    "/exam",
    "/twin",
    "/library",
    "/plugins",
    "/settings",
    "/dev/telemetry",
    "/onboarding",
    "/docs",
    "/welcome",
)

LEGACY_REDIRECTS: dict[str, str] = {
    "/settings/twin": "/twin",
    "/settings/devices": "/settings?tab=devices",
    "/competency": "/twin",
}

ALLOWED_SETTINGS_TABS: tuple[str, ...] = (
    "models",
    "agent",
    "devices",
    "appearance",
    "account",
    "diagnostics",
)

ALLOWED_SETTINGS_FOCUS: tuple[str, ...] = ("llm", "asr", "tts", "voice", "rag", "web_search")

ALLOWED_SETTINGS_QUERY_KEYS: tuple[str, ...] = ("tab", "focus", "voice", "testLlm")

ALLOWED_CHAT_STUDY_TABS: tuple[str, ...] = ("read", "notes", "srs")
ALLOWED_CHAT_SRS_FILTERS: tuple[str, ...] = ("lesson", "due", "weak")

GUARDED_ROUTES: tuple[str, ...] = (
    "/dev/telemetry",
    "/settings?tab=diagnostics",
    "/settings/admin",
)

_GUARDED_PREFIXES: tuple[str, ...] = ("/dev/telemetry", "/settings/admin")
_UNSAFE_CHARS_RE = re.compile(r"[\s\x00-\x1f\x7f\\]")
_BOOL_FLAG_VALUES = frozenset({"1", "0", "true", "false"})


def _normalized_route_path(target: str) -> str:
    """Return lowercased, iteratively percent-decoded, normalized POSIX path for security/allowlist checks."""
    cleaned = (target or "").replace("\\", "/")
    if cleaned.startswith("/"):
        cleaned = re.sub(r"^/+", "/", cleaned)
    raw_path = urlsplit(cleaned).path or "/"
    for _ in range(3):
        decoded = unquote(raw_path)
        if decoded == raw_path:
            break
        raw_path = decoded
    raw_path = raw_path.replace("\\", "/")
    raw_path = re.sub(r"^/+", "/", raw_path)
    norm = posixpath.normpath(raw_path).lower()
    norm = re.sub(r"^/+", "/", norm)
    if not norm.startswith("/"):
        norm = f"/{norm}"
    return norm.rstrip("/") or "/"


def has_safe_internal_route_syntax(target: str) -> bool:
    """Reject empty, external, protocol-relative, traversal, encoded/double-slash, or control-char targets."""
    if not target or not target.startswith("/") or target.startswith("//"):
        return False
    if ".." in target or _UNSAFE_CHARS_RE.search(target):
        return False
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc:
        return False
    raw_path = parsed.path or ""
    if "//" in raw_path or "%" in raw_path:
        return False
    if any(seg in (".", "..") for seg in raw_path.split("/")):
        return False
    low = target.lower()
    if low.startswith(("/http:", "/https:", "/javascript:", "/data:")):
        return False
    return True


def normalize_legacy_route(target: str) -> str:
    """Rewrite legacy compatibility paths to canonical targets while preserving extra query/fragment."""
    parsed = urlsplit(target)
    norm_path = _normalized_route_path(target)
    replacement = LEGACY_REDIRECTS.get(norm_path)
    if replacement is None:
        return target

    dest = urlsplit(replacement)
    dest_pairs = parse_qsl(dest.query, keep_blank_values=True)
    dest_keys = {k.strip().lower() for k, _ in dest_pairs}
    extra_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.strip().lower() not in dest_keys
    ]
    merged_query = urlencode([*dest_pairs, *extra_pairs])
    fragment = dest.fragment or parsed.fragment
    out = dest.path
    if merged_query:
        out = f"{out}?{merged_query}"
    if fragment:
        out = f"{out}#{fragment}"
    return out


def is_allowed_route_prefix(target: str) -> bool:
    """Return True if the path portion matches the canonical route allowlist."""
    path_only = _normalized_route_path(target)
    if path_only == "/":
        return True
    return any(
        path_only == pfx or path_only.startswith(f"{pfx}/")
        for pfx in ALLOWED_ROUTE_PREFIXES
    )


def validate_settings_query(target: str) -> tuple[bool, str | None]:
    """Validate `/settings` query parameters against canonical tab/focus/flag allowlists."""
    parsed = urlsplit(target)
    path_only = _normalized_route_path(target)
    if path_only != "/settings" or not parsed.query:
        return True, None

    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    allowed_keys = set(ALLOWED_SETTINGS_QUERY_KEYS)
    for key, raw_val in pairs:
        if key not in allowed_keys:
            return (
                False,
                f"不支持的设置参数 {key!r}，允许参数为：{', '.join(ALLOWED_SETTINGS_QUERY_KEYS)}",
            )
        val = raw_val.strip().lower()
        if key == "tab" and val not in ALLOWED_SETTINGS_TABS:
            return (
                False,
                f"不支持的设置分页 tab={raw_val!r}，允许值为：{', '.join(ALLOWED_SETTINGS_TABS)}",
            )
        if key == "focus" and val not in ALLOWED_SETTINGS_FOCUS:
            return (
                False,
                f"不支持的设置定位参数 focus={raw_val!r}，允许值为：{', '.join(ALLOWED_SETTINGS_FOCUS)}",
            )
        if key in {"voice", "testLlm"} and val not in _BOOL_FLAG_VALUES:
            return (
                False,
                f"设置开关参数 {key}={raw_val!r} 仅支持 1/0/true/false",
            )
    return True, None


def is_guarded_route(target: str) -> bool:
    """Return True if `target` points to an owner/developer-only diagnostic or admin route."""
    parsed = urlsplit(target)
    path_only = _normalized_route_path(target)
    if any(path_only == pfx or path_only.startswith(f"{pfx}/") for pfx in _GUARDED_PREFIXES):
        return True
    if path_only == "/settings" or path_only.startswith("/settings/"):
        for key, raw_val in parse_qsl(parsed.query, keep_blank_values=True):
            if key.strip().lower() == "tab" and raw_val.strip().lower() == "diagnostics":
                return True
    return False
