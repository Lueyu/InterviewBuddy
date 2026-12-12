"""Hardcoded Host Privacy Blocklist & Mandatory Outbound Secret Scrubber.

Physically enforced at every local CLI / WSS Daemon / Tier-C Plugin boundary,
even when `policy mode global` is active. Never configurable or disableable from cloud.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from codekit.sources import redact_source

PolicyMode = Literal["ask", "workspace", "global"]
VALID_POLICY_MODES: frozenset[str] = frozenset({"ask", "workspace", "global"})
PRIVACY_BLOCKLIST_ERROR_CODE = "PRIVACY_BLOCKLIST_DENIED"

_BLOCKED_DIR_SEGMENTS: frozenset[str] = frozenset(
    {
        ".ssh",
        ".aws",
        ".aliyun",
        ".kube",
        ".gnupg",
        ".codex",
        ".azure",
        ".gcloud",
        "wechat files",
        "xwechat_files",
        "micromsg",
        "dingtalk",
        "feishu",
        "larkshell",
    }
)

_BROWSER_CONTEXT_SEGMENTS: frozenset[str] = frozenset(
    {
        "chrome",
        "chromium",
        "edge",
        "bravesoftware",
        "brave-browser",
        "firefox",
        "mozilla",
        "safari",
        "vivaldi",
        "opera",
        "user data",
        "profiles",
    }
)

_ALWAYS_BLOCKED_FILENAMES: frozenset[str] = frozenset(
    {
        ".env",
        "cookies",
        "cookies.sqlite",
        "cookies.binarycookies",
        "login data",
        "login data for account",
        "logins.json",
        "key4.db",
        "web data",
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".git-credentials",
        ".credentials",
    }
)

_BROWSER_SENSITIVE_FILENAMES: frozenset[str] = frozenset(
    {
        "history",
        "history.db",
        "places.sqlite",
        "local state",
        "favicons",
    }
)

_BLOCKED_SUFFIXES: frozenset[str] = frozenset(
    {
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".jks",
        ".keystore",
        ".kdbx",
    }
)

_SSH_KEY_NAME_RE = re.compile(r"^(?:id_rsa|id_ed25519|id_ecdsa|id_dsa)(?:\..+|_.+|-cert.*)?$", re.I)
_WECHAT_DB_NAME_RE = re.compile(r"^msg\d*\.db$", re.I)
_GIT_CRED_RE = re.compile(
    r"(?:https?://[^\s/@'\"]+:[^\s/@'\"]+@|(?:extraheader|password|oauth_token|private_token)\s*=|"
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{16,})\b)",
    re.I,
)

_OUTBOUND_TOKEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----", re.S),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{12,}"),
        "Bearer [REDACTED]",
    ),
    (
        re.compile(
            r"\b(?:sk-(?:ant-|proj-|svcacct-|live-|test-)?[A-Za-z0-9_-]{12,}|"
            r"ib_dev_[A-Za-z0-9_-]{12,}|ibd_[A-Za-z0-9_-]{12,}|ib_mcp_[A-Za-z0-9_-]{12,}|"
            r"(?:AKIA|ASIA)[0-9A-Z]{16}|LTAI[A-Za-z0-9]{12,30}|"
            r"gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{16,}|"
            r"AIza[0-9A-Za-z_-]{20,})\b"
        ),
        "[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)\b(aws_secret_access_key|secret_access_key|api[_-]?key|client[_-]?secret|access[_-]?token|password)"
            r"(\s*[:=]\s*)(['\"]?)[^\s'\",;]{8,}\3"
        ),
        r"\1\2[REDACTED]",
    ),
)


class PrivacyBlocklistError(PermissionError):
    """Raised when a local path violates the hardcoded host privacy blocklist."""

    def __init__(self, message: str, *, rule: str = "privacy_blocklist") -> None:
        super().__init__(message)
        self.error_code = PRIVACY_BLOCKLIST_ERROR_CODE
        self.rule = rule


@dataclass(frozen=True)
class PrivacyCheckResult:
    allowed: bool
    error_code: str | None = None
    reason: str = ""
    matched_rule: str | None = None


def _candidate_segment_lists(raw_path: Path | str, *, home_dir: Path | None = None) -> list[tuple[list[str], Path]]:
    raw_str = str(raw_path or "").strip()
    home = (home_dir or Path.home()).resolve()
    expanded_str = raw_str
    if raw_str == "~":
        expanded_str = str(home)
    elif raw_str.startswith(("~/", "~\\")):
        expanded_str = str(home / raw_str[2:])

    p_raw = Path(expanded_str)
    candidates: list[Path] = [p_raw]
    try:
        resolved = p_raw.resolve(strict=False)
        if p_raw.is_absolute() and resolved != p_raw:
            candidates.append(resolved)
    except OSError:
        pass

    out: list[tuple[list[str], Path]] = []
    for cand in candidates:
        norm = str(cand).replace("\\", "/")
        segs = [s.strip().casefold() for s in norm.split("/") if s.strip() and s.strip() != "."]
        out.append((segs, cand))
    return out


def check_privacy_blocklist(target_path: Path | str, *, home_dir: Path | None = None) -> PrivacyCheckResult:
    """Evaluate a path against the immutable physical host privacy blocklist."""
    raw_str = str(target_path or "").strip()
    if not raw_str or "\x00" in raw_str:
        return PrivacyCheckResult(
            allowed=False,
            error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
            reason="Empty or null-byte path rejected by privacy guard.",
            matched_rule="invalid_path",
        )

    for segs, cand_path in _candidate_segment_lists(target_path, home_dir=home_dir):
        if not segs:
            continue
        for seg in segs:
            if seg in _BLOCKED_DIR_SEGMENTS:
                return PrivacyCheckResult(
                    allowed=False,
                    error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                    reason=f"Physical privacy blocklist denied access to protected directory '{seg}'.",
                    matched_rule=f"dir:{seg}",
                )

        leaf = segs[-1]
        if leaf in _ALWAYS_BLOCKED_FILENAMES or leaf.startswith(".env."):
            return PrivacyCheckResult(
                allowed=False,
                error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                reason=f"Physical privacy blocklist denied access to sensitive file '{leaf}'.",
                matched_rule=f"file:{leaf}",
            )

        suffix = Path(leaf).suffix.lower()
        if suffix in _BLOCKED_SUFFIXES:
            return PrivacyCheckResult(
                allowed=False,
                error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                reason=f"Physical privacy blocklist denied access to key/certificate file '*{suffix}'.",
                matched_rule=f"ext:{suffix}",
            )

        if _SSH_KEY_NAME_RE.match(leaf):
            return PrivacyCheckResult(
                allowed=False,
                error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                reason=f"Physical privacy blocklist denied access to SSH private/key file '{leaf}'.",
                matched_rule="ssh_key",
            )

        if _WECHAT_DB_NAME_RE.match(leaf):
            return PrivacyCheckResult(
                allowed=False,
                error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                reason="Physical privacy blocklist denied access to chat database file.",
                matched_rule="chat_db",
            )

        if leaf in _BROWSER_SENSITIVE_FILENAMES and any(b in segs for b in _BROWSER_CONTEXT_SEGMENTS):
            return PrivacyCheckResult(
                allowed=False,
                error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                reason=f"Physical privacy blocklist denied access to browser profile store '{leaf}'.",
                matched_rule=f"browser:{leaf}",
            )

        if len(segs) >= 2 and segs[-2] == ".git" and leaf == "config":
            try:
                if cand_path.is_file():
                    git_cfg = cand_path.read_text(encoding="utf-8", errors="ignore")[:32_768]
                    if _GIT_CRED_RE.search(git_cfg):
                        return PrivacyCheckResult(
                            allowed=False,
                            error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                            reason="Physical privacy blocklist denied access to .git/config containing embedded credentials.",
                            matched_rule="git_config_credentials",
                        )
            except OSError:
                return PrivacyCheckResult(
                    allowed=False,
                    error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                    reason="Physical privacy blocklist denied unreadable .git/config.",
                    matched_rule="git_config_unreadable",
                )

    return PrivacyCheckResult(allowed=True)


def enforce_privacy_blocklist(target_path: Path | str, *, home_dir: Path | None = None) -> Path:
    """Resolve path and raise `PrivacyBlocklistError` if blocked."""
    res = check_privacy_blocklist(target_path, home_dir=home_dir)
    if not res.allowed:
        raise PrivacyBlocklistError(res.reason, rule=res.matched_rule or "privacy_blocklist")
    raw_str = str(target_path).strip()
    if home_dir is not None and (raw_str == "~" or raw_str.startswith(("~/", "~\\"))):
        suffix = raw_str[2:] if len(raw_str) > 1 else ""
        return (home_dir.resolve() / suffix).resolve(strict=False)
    resolved = Path(target_path).expanduser().resolve(strict=False)
    check = check_privacy_blocklist(resolved, home_dir=home_dir)
    if not check.allowed:
        raise PrivacyBlocklistError(check.reason, rule=check.matched_rule or "privacy_blocklist")
    return resolved


def scrub_outbound_text(text: str) -> str:
    """Deterministically scrub credentials, tokens, private keys, and Bearer headers before transmission."""
    if not text:
        return text
    cleaned = redact_source(text)
    for pattern, replacement in _OUTBOUND_TOKEN_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def scrub_outbound_payload(value: Any) -> Any:
    """Recursively scrub all strings in an outbound RPC / plugin / ProjectCard payload."""
    if isinstance(value, str):
        return scrub_outbound_text(value)
    if isinstance(value, Mapping):
        return {str(k): scrub_outbound_payload(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_outbound_payload(item) for item in value]
    if isinstance(value, tuple):
        return [scrub_outbound_payload(item) for item in value]
    return value


def scan_arguments_for_blocked_paths(arguments: Any, *, home_dir: Path | None = None) -> PrivacyCheckResult:
    """Inspect plugin/RPC JSON arguments for any path-like string touching the privacy blocklist."""
    if isinstance(arguments, str):
        candidate = arguments.strip()
        if candidate and (
            "/" in candidate
            or "\\" in candidate
            or candidate.startswith((".", "~"))
            or candidate.lower().endswith((".pem", ".key", ".p12", ".pfx", ".sqlite", ".db"))
            or candidate.lower() in _ALWAYS_BLOCKED_FILENAMES
        ):
            chk = check_privacy_blocklist(candidate, home_dir=home_dir)
            if not chk.allowed:
                return chk
    elif isinstance(arguments, Mapping):
        for val in arguments.values():
            chk = scan_arguments_for_blocked_paths(val, home_dir=home_dir)
            if not chk.allowed:
                return chk
    elif isinstance(arguments, (list, tuple)):
        for item in arguments:
            chk = scan_arguments_for_blocked_paths(item, home_dir=home_dir)
            if not chk.allowed:
                return chk
    return PrivacyCheckResult(allowed=True)


__all__ = [
    "PRIVACY_BLOCKLIST_ERROR_CODE",
    "PolicyMode",
    "PrivacyBlocklistError",
    "PrivacyCheckResult",
    "VALID_POLICY_MODES",
    "check_privacy_blocklist",
    "enforce_privacy_blocklist",
    "scan_arguments_for_blocked_paths",
    "scrub_outbound_payload",
    "scrub_outbound_text",
]
