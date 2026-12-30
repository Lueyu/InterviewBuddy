"""Chat ingress secret scrubbing guard: strip pasted API keys & PATs before DB persistence."""
from __future__ import annotations

import re
from dataclasses import dataclass

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pem_private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
    ("interviewbuddy_dev_token", re.compile(r"\b(?:cp_dev_live_|ib_dev_|ibd_|ib_mcp_)[A-Za-z0-9_-]{12,}\b")),
    ("github_pat", re.compile(r"\b(?:github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,})\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("anthropic_api_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b")),
    ("openai_api_key", re.compile(r"\bsk-(?:proj-|svcacct-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "bearer_token",
        re.compile(r"(?i)\bBearer\s+(?:sk-|gh[pousr]_|github_pat_|AIza|cp_dev_live_|ib_dev_|ibd_|ib_mcp_)[A-Za-z0-9._-]{12,}\b"),
    ),
)

_SECRET_TO_CARD_KIND: dict[str, str] = {
    "github_pat": "github_pat",
    "google_api_key": "llm_provider",
    "anthropic_api_key": "llm_provider",
    "openai_api_key": "llm_provider",
    "bearer_token": "llm_provider",
    "interviewbuddy_dev_token": "guarded_dev_token",
}


@dataclass(frozen=True)
class SecretScrubResult:
    scrubbed_text: str
    detected_kinds: tuple[str, ...]
    redacted: bool
    suggested_card_kind: str | None = None


def scrub_chat_secrets(text: str, *, _record_probe: bool = True) -> SecretScrubResult:
    """Detect and replace raw API keys/tokens in user chat text before any persistence or logging."""
    if not text:
        return SecretScrubResult(scrubbed_text=text, detected_kinds=(), redacted=False, suggested_card_kind=None)

    scrubbed = text
    detected: list[str] = []
    for kind, pattern in _SECRET_PATTERNS:
        if pattern.search(scrubbed):
            detected.append(kind)
            scrubbed = pattern.sub(f"[REDACTED_SECRET:{kind}]", scrubbed)

    if not detected:
        return SecretScrubResult(scrubbed_text=text, detected_kinds=(), redacted=False, suggested_card_kind=None)

    if _record_probe:
        from app.platform.runtime.runtime_probes import record_security_event

        record_security_event("secret_redacted")
    suggested = next((_SECRET_TO_CARD_KIND[k] for k in detected if k in _SECRET_TO_CARD_KIND), "llm_provider")
    return SecretScrubResult(
        scrubbed_text=scrubbed,
        detected_kinds=tuple(detected),
        redacted=True,
        suggested_card_kind=suggested,
    )


SECRET_ERROR_CODES: frozenset[str] = frozenset({
    "RAW_SECRET_REJECTED",
    "SECRET_FORM_REQUIRED",
})

_EXTRA_TELEMETRY_REDACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pem_partial", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}")),
    ("bearer_generic", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}")),
    ("dsn_creds", re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,20}://)([^/\s:@]{0,80}):([^/\s@]{1,120})@")),
    (
        "kv_secret",
        re.compile(
            r'(?i)(["\']?(?:password|passwd|secret|api_key|apikey|access_token|refresh_token|auth_token|token|cookie|authorization)["\']?\s*[:=]\s*["\']?)([^"\'\s,}\]]{4,})'
        ),
    ),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("cn_phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
)


def redact_telemetry_text(text: str | None, *, max_len: int = 240) -> str:
    """Scrub provider keys, generic Bearer/DSN/kv secrets, emails, and phones BEFORE truncating."""
    raw = str(text or "")
    if not raw:
        return ""
    cleaned = scrub_chat_secrets(raw, _record_probe=False).scrubbed_text
    for kind, pat in _EXTRA_TELEMETRY_REDACTION_PATTERNS:
        if kind == "dsn_creds":
            cleaned = pat.sub(r"\1[REDACTED_DSN]@", cleaned)
        elif kind == "kv_secret":
            cleaned = pat.sub(r"\1[REDACTED]", cleaned)
        else:
            cleaned = pat.sub(f"[REDACTED:{kind}]", cleaned)
    return cleaned.strip()[:max_len]
