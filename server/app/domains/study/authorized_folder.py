"""Strictly RAM-only session-scoped authorized folder storage (<= 1h TTL, zero disk persistence)."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

MAX_FOLDER_FILES = 200
MAX_FILE_CHARS = 200_000
MAX_TOTAL_CHARS = 4_000_000
MAX_READ_WINDOW = 220
MAX_RAM_TTL_SECONDS = 3600
_MAX_RAM_FOLDERS = 64

_SHARED_FOLDER_FILTER: dict[str, Any] = (
    json.loads(Path(__file__).with_name("builtin_skills_v1.json").read_text(encoding="utf-8")).get("folder_filter")
    or {}
)
_IGNORED_DIRS = frozenset(str(x).lower() for x in _SHARED_FOLDER_FILTER.get("ignored_dirs", ()))
_SENSITIVE_FILENAMES = frozenset(str(x).lower() for x in _SHARED_FOLDER_FILTER.get("sensitive_filenames", ()))
_SENSITIVE_PREFIXES = tuple(str(x).lower() for x in _SHARED_FOLDER_FILTER.get("sensitive_filename_prefixes", (".env.",)))
_SENSITIVE_EXTS = frozenset(str(x).lower() for x in _SHARED_FOLDER_FILTER.get("blocked_extensions", ()))

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]+ PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]+ PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]{1,20}://)([^/\s:@\"']{0,80}):([^/\s@\"']{1,120})@"), r"\1\2:[REDACTED]@"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}"), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"), "sk-[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{24,}"), "AIza[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "gh_[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "github_pat_[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"), "xox-[REDACTED]"),
    (re.compile(r"\bhf_[A-Za-z0-9]{16,}"), "hf_[REDACTED]"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{16,}"), "npm_[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AKIA[REDACTED]"),
    (re.compile(r"\bLTAI[0-9A-Za-z]{12,24}\b"), "LTAI[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]{10,}\.[A-Za-z0-9._-]{10,}\b"), "[REDACTED_JWT]"),
)

_SECRET_ASSIGN_RE = re.compile(
    r"(?im)"
    r"((?:^|[\s{,.])(?:(?:export|const|let|var|final|val)\s+)?"
    r"[\"']?[A-Za-z0-9_]*"
    r"(?:API_KEY|SECRET|PASSWORD|PASSWD|PRIVATE_KEY|ACCESS_KEY|DATABASE_URL|TOKEN(?!S\b))"
    r"[A-Za-z0-9_]*[\"']?"
    r"(?:\s*:\s*[A-Za-z_][A-Za-z0-9_\[\]| .]*\s*=\s*|\s*[:=]\s*))"
    r"([^\r\n]+)"
)
_QUOTED_VALUE_HEAD_RE = re.compile(r"""^(["'])((?:\\.|(?!\1)[^\r\n])+)\1(.*)$""")
_SAFE_CODE_VALUE_RE = re.compile(
    r"^(?:-?\d+(?:\.\d+)?|True|False|None|null|true|false|undefined|\[REDACTED[^\]]*\]|\{\}|\[\])(?:\s*[,;}]?\s*(?:(?:#|//).*)?)$"
)
_DSN_VALUE_RE = re.compile(r"(?i)^[a-z][a-z0-9+.-]*://[^\s\"']+")
_DOTTED_CALL_OR_ENV_RE = re.compile(
    r"^(?:process\.env\.[A-Za-z0-9_]+|os\.environ\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\([^)]*\))"
    r"(?:\s*(?:\|\||\?\?|\bor\b)\s*.*|\s*[,;}]?\s*(?:(?:#|//).*)?)?$"
)
_ENV_FALLBACK_LITERAL_RE = re.compile(r"""((?:,\s*(?:default\s*=\s*)?|\|\|\s*|\?\?\s*|\bor\s+))(["'])([^"'\r\n]{6,})\2""")
_INLINE_COMMENT_RE = re.compile(r"\s+(?:#|//).*$")
_PLACEHOLDER_SECRET_RE = re.compile(r"(?i)^(?:<[^>]+>|your[_-].*|todo|changeme|placeholder|example|dummy|test|none|null)$")


def _redact_env_fallback(expr: str) -> str:
    def _repl(m: re.Match[str]) -> str:
        inner = m.group(3).strip()
        if _PLACEHOLDER_SECRET_RE.match(inner) or _SAFE_CODE_VALUE_RE.match(inner):
            return m.group(0)
        return f"{m.group(1)}{m.group(2)}[REDACTED]{m.group(2)}"

    return _ENV_FALLBACK_LITERAL_RE.sub(_repl, expr)


def _redact_secret_assignment(match: re.Match[str]) -> str:
    prefix, raw_val = match.group(1), match.group(2).strip()
    if not raw_val or _SAFE_CODE_VALUE_RE.match(raw_val):
        return match.group(0)
    quoted = _QUOTED_VALUE_HEAD_RE.match(raw_val)
    if quoted:
        inner, tail = quoted.group(2).strip(), quoted.group(3)
        scrubbed_tail = _SECRET_ASSIGN_RE.sub(_redact_secret_assignment, tail) if tail else ""
        if len(inner) >= 6 and not _PLACEHOLDER_SECRET_RE.match(inner) and not _SAFE_CODE_VALUE_RE.match(inner):
            return f"{prefix}{quoted.group(1)}[REDACTED]{quoted.group(1)}{scrubbed_tail}"
        return f"{prefix}{quoted.group(1)}{quoted.group(2)}{quoted.group(1)}{scrubbed_tail}"
    # Preserve safe dotted method calls / env lookups (e.g. `token = self.redis.incr(...)`, `api_key = os.getenv("KEY")`),
    # while still redacting any hardcoded fallback literal (e.g. `os.getenv("KEY", "live_secret_123")`).
    if _DOTTED_CALL_OR_ENV_RE.match(raw_val) and not _DSN_VALUE_RE.match(raw_val):
        return f"{prefix}{_redact_env_fallback(raw_val)}"
    # Redact unquoted .env / YAML secret literals (e.g. `PASSWORD=abc1234`, `API_KEY=live.abc123`, `PASSWORD=my(pass)123`)
    uncommented = _INLINE_COMMENT_RE.sub("", raw_val).strip()
    comment_tail = raw_val[len(uncommented):]
    first_tok = uncommented.split()[0].rstrip(",;}") if uncommented else ""
    rest_after_tok = uncommented[len(first_tok):]
    scrubbed_rest = _SECRET_ASSIGN_RE.sub(_redact_secret_assignment, rest_after_tok) if rest_after_tok else ""
    if _DSN_VALUE_RE.match(first_tok) or (len(first_tok) >= 6 and not _PLACEHOLDER_SECRET_RE.match(first_tok)):
        return f"{prefix}[REDACTED]{scrubbed_rest}{comment_tail}"
    return f"{prefix}{first_tok}{scrubbed_rest}{comment_tail}"

_RAM_LOCK = threading.Lock()
_RAM_FOLDERS: dict[tuple[int, int], dict[str, Any]] = {}


def _legacy_dir_path() -> Path:
    override = (
        os.environ.get("INTERVIEWBUDDY_AUTHORIZED_FOLDER_DIR")
        or os.environ.get("CAREERPILOT_AUTHORIZED_FOLDER_DIR")
        or ""
    ).strip()
    return Path(override) if override else (Path(__file__).resolve().parents[4] / ".runtime" / "authorized_folders")


_LEGACY_FOLDER_DIR: Path | None = None


def _normalize_rel_path(raw: str) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.replace("\\", "/").strip().lstrip("/")
    if not cleaned or "\x00" in cleaned or re.match(r"^[A-Za-z]:", cleaned):
        return None
    parts = [p for p in PurePosixPath(cleaned).parts if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    if any(p.lower() in _IGNORED_DIRS for p in parts[:-1]):
        return None
    leaf = parts[-1].lower()
    if leaf in _SENSITIVE_FILENAMES or any(leaf.startswith(p) for p in _SENSITIVE_PREFIXES):
        return None
    if Path(leaf).suffix.lower() in _SENSITIVE_EXTS:
        return None
    return "/".join(parts)[:300]


def redact_folder_text(text: str) -> str:
    out = text.replace("\x00", "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return _SECRET_ASSIGN_RE.sub(_redact_secret_assignment, out)


def _sweep_ram_locked(now_ts: float, ttl_seconds: int) -> int:
    ttl = min(MAX_RAM_TTL_SECONDS, max(0, int(ttl_seconds)))
    expired = [k for k, v in _RAM_FOLDERS.items() if ttl <= 0 or (now_ts - float(v.get("stored_at", 0.0))) >= ttl]
    for key in expired:
        _RAM_FOLDERS.pop(key, None)
    return len(expired)


def _sweep_legacy_disk(ttl_seconds: int) -> int:
    """Delete any leftover legacy disk snapshots without creating directories or writing files."""
    legacy_root = _LEGACY_FOLDER_DIR if _LEGACY_FOLDER_DIR is not None else _legacy_dir_path()
    if not legacy_root.is_dir():
        return 0
    cutoff = time.time() - max(0, int(ttl_seconds))
    removed = 0
    try:
        for entry in legacy_root.glob("ws_*_sess_*.json"):
            try:
                if ttl_seconds <= 0 or entry.stat().st_mtime <= cutoff:
                    entry.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
    except OSError:
        return removed
    return removed


def save_authorized_folder(
    workspace_id: int,
    session_id: int,
    folder_name: str,
    raw_files: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Validate, redact, and hold a session-scoped authorized folder strictly in bounded RAM (never disk)."""
    clean_name = re.sub(r"[\x00-\x1f/\\]+", "", (folder_name or "").strip())[:120] or "local-folder"
    files_map: dict[str, str] = {}
    skipped = 0
    total_chars = 0

    for item in raw_files:
        if len(files_map) >= MAX_FOLDER_FILES:
            skipped += 1
            continue
        if not isinstance(item, Mapping):
            skipped += 1
            continue
        rel = _normalize_rel_path(str(item.get("path") or ""))
        if not rel:
            skipped += 1
            continue
        content = item.get("content")
        if not isinstance(content, str):
            skipped += 1
            continue
        if len(content) > MAX_FILE_CHARS:
            content = content[:MAX_FILE_CHARS] + "\n... [truncated]"
        safe_content = redact_folder_text(content)
        if total_chars + len(safe_content) > MAX_TOTAL_CHARS:
            skipped += 1
            continue
        files_map[rel] = safe_content
        total_chars += len(safe_content)

    if not files_map:
        raise ValueError("文件夹内没有可读取的受支持文本或代码文件（已自动跳过敏感文件、依赖目录与二进制文件）。")

    now_iso = datetime.now(timezone.utc).isoformat()
    now_mono = time.time()
    sorted_paths = sorted(files_map.keys())
    key = (int(workspace_id), int(session_id))
    payload = {
        "workspace_id": key[0],
        "session_id": key[1],
        "folder_name": clean_name,
        "authorized_at": now_iso,
        "stored_at": now_mono,
        "files": files_map,
    }
    with _RAM_LOCK:
        _sweep_ram_locked(now_mono, MAX_RAM_TTL_SECONDS)
        if len(_RAM_FOLDERS) >= _MAX_RAM_FOLDERS and key not in _RAM_FOLDERS:
            oldest_key = min(_RAM_FOLDERS.items(), key=lambda kv: kv[1].get("stored_at", 0.0))[0]
            _RAM_FOLDERS.pop(oldest_key, None)
        _RAM_FOLDERS[key] = payload
    _sweep_legacy_disk(0)

    return {
        "folder_name": clean_name,
        "file_count": len(sorted_paths),
        "skipped_count": skipped,
        "total_bytes": total_chars,
        "sample_paths": sorted_paths[:50],
        "authorized_at": now_iso,
    }


def sweep_expired_authorized_folders(ttl_seconds: int = MAX_RAM_TTL_SECONDS) -> int:
    """Purge expired in-RAM snapshots (capped <= 1h) plus any legacy leftover files on disk."""
    capped = min(MAX_RAM_TTL_SECONDS, max(0, int(ttl_seconds)))
    now_mono = time.time()
    with _RAM_LOCK:
        removed = _sweep_ram_locked(now_mono, capped)
    removed += _sweep_legacy_disk(capped)
    return removed


def delete_authorized_folder(workspace_id: int, session_id: int) -> bool:
    key = (int(workspace_id), int(session_id))
    with _RAM_LOCK:
        existed = _RAM_FOLDERS.pop(key, None) is not None
    legacy = (_LEGACY_FOLDER_DIR if _LEGACY_FOLDER_DIR is not None else _legacy_dir_path()) / f"ws_{key[0]}_sess_{key[1]}.json"
    if legacy.exists():
        legacy.unlink(missing_ok=True)
        existed = True
    return existed


def live_session_context(row: Any) -> dict[str, Any]:
    """A saved folder label is not a grant after expiry, process restart or a topology change."""
    from app.platform.runtime.profile import get_profile_defaults

    ctx = dict(row.context) if isinstance(row.context, dict) else {}
    if "authorized_folder" in ctx and (
        not get_profile_defaults().can_accept_code_archives or not has_authorized_folder(row.workspace_id, row.id)
    ):
        ctx.pop("authorized_folder")
    return ctx


def has_authorized_folder(workspace_id: int, session_id: int | None) -> bool:
    return _load_snapshot(workspace_id, session_id) is not None


def _load_snapshot(workspace_id: int, session_id: int | None) -> dict[str, Any] | None:
    if not session_id:
        return None
    key = (int(workspace_id), int(session_id))
    now_mono = time.time()
    with _RAM_LOCK:
        snap = _RAM_FOLDERS.get(key)
        if snap is None:
            return None
        if now_mono - float(snap.get("stored_at", 0.0)) >= MAX_RAM_TTL_SECONDS:
            _RAM_FOLDERS.pop(key, None)
            return None
        return snap


def list_authorized_folder_files(
    workspace_id: int,
    session_id: int | None,
    *,
    prefix: str | None = None,
    limit: int = 80,
) -> dict[str, Any]:
    snap = _load_snapshot(workspace_id, session_id)
    if snap is None:
        return {"ok": False, "status": "error", "error_code": "authorized_folder_not_mounted"}
    norm_prefix = (prefix or "").replace("\\", "/").strip().lstrip("/").lower()
    files: dict[str, str] = snap["files"]
    paths = sorted(p for p in files.keys() if not norm_prefix or p.lower().startswith(norm_prefix))
    cap = max(1, min(int(limit), 200))
    return {
        "ok": True,
        "status": "ok",
        "folder_name": snap.get("folder_name"),
        "total_matching": len(paths),
        "truncated": len(paths) > cap,
        "files": [
            {"path": p, "lines": len(files[p].splitlines()), "chars": len(files[p])}
            for p in paths[:cap]
        ],
    }


def search_authorized_folder_files(
    workspace_id: int,
    session_id: int | None,
    *,
    query: str,
    path_prefix: str | None = None,
    max_results: int = 12,
) -> dict[str, Any]:
    snap = _load_snapshot(workspace_id, session_id)
    if snap is None:
        return {"ok": False, "status": "error", "error_code": "authorized_folder_not_mounted"}
    q = (query or "").strip()
    if not q:
        return {"ok": False, "status": "error", "error_code": "empty_query"}
    q_low = q.lower()
    tokens = [tok for tok in re.split(r"[\s,，、/]+", q_low) if len(tok) >= 2] or [q_low]
    norm_prefix = (path_prefix or "").replace("\\", "/").strip().lstrip("/").lower()
    cap = max(1, min(int(max_results), 30))
    matches: list[dict[str, Any]] = []

    for path in sorted(snap["files"].keys()):
        if norm_prefix and not path.lower().startswith(norm_prefix):
            continue
        lines = snap["files"][path].splitlines()
        path_hit = any(tok in path.lower() for tok in tokens)
        for idx, line in enumerate(lines, start=1):
            low = line.lower()
            if q_low in low or all(tok in low for tok in tokens[:3]):
                start = max(1, idx - 2)
                end = min(len(lines), idx + 3)
                excerpt = "\n".join(f"{ln}: {lines[ln - 1]}" for ln in range(start, end + 1))
                matches.append({
                    "path": path,
                    "line": idx,
                    "start_line": start,
                    "end_line": end,
                    "excerpt": excerpt[:600],
                })
                if len(matches) >= cap:
                    break
        if len(matches) >= cap:
            break
        if path_hit and not any(m["path"] == path for m in matches):
            excerpt = "\n".join(f"{ln}: {lines[ln - 1]}" for ln in range(1, min(len(lines), 10) + 1))
            matches.append({"path": path, "start_line": 1, "end_line": min(len(lines), 10), "excerpt": excerpt[:600]})
            if len(matches) >= cap:
                break

    return {
        "ok": True,
        "status": "ok",
        "folder_name": snap.get("folder_name"),
        "returned": len(matches),
        "items": matches,
    }


def read_authorized_folder_lines(
    workspace_id: int,
    session_id: int | None,
    *,
    path: str,
    start_line: int = 1,
    end_line: int = 120,
) -> dict[str, Any]:
    snap = _load_snapshot(workspace_id, session_id)
    if snap is None:
        return {"ok": False, "status": "error", "error_code": "authorized_folder_not_mounted"}
    norm = _normalize_rel_path(path)
    if not norm:
        return {"ok": False, "status": "error", "error_code": "unsafe_path_blocked"}
    files: dict[str, str] = snap["files"]
    resolved = norm if norm in files else next((p for p in files if p.lower() == norm.lower()), None)
    if resolved is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "file_not_found",
            "path": norm,
            "recovery_hint": "Call code_list_tree first to see exact relative file paths.",
        }
    lines = files[resolved].splitlines()
    total = len(lines)
    start = max(1, int(start_line))
    end = min(total, max(start, min(int(end_line), start + MAX_READ_WINDOW - 1)))
    numbered = "\n".join(f"{ln}: {lines[ln - 1]}" for ln in range(start, end + 1)) if total > 0 else ""
    return {
        "ok": True,
        "status": "ok",
        "folder_name": snap.get("folder_name"),
        "path": resolved,
        "start_line": start,
        "end_line": end,
        "total_lines": total,
        "truncated": end < total,
        "content": numbered,
    }
