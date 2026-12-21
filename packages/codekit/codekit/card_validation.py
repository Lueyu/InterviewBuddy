"""ProjectCard v1 schema validation, excerpt budget trimming, and redaction helpers."""
from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from codekit.sources import is_safe_source_path, redact_source

_AUDIT_SECRET_RE = re.compile(
    r"(?:-----BEGIN [^-]*PRIVATE KEY-----|"
    r"\b(?:sk-(?:ant-|proj-|svcacct-|live-|test-)?[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{16,}|"
    r"github_pat_[a-z0-9_]{16,}|AKIA[A-Z0-9]{16}|AIza[0-9A-Za-z_-]{20,}|LTAI[0-9A-Za-z]{12,24}|"
    r"cp_dev_live_[A-Za-z0-9_-]{16,})\b|"
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]{10,}\.[A-Za-z0-9._-]{10,}\b|"
    r"\bBearer\s+[A-Za-z0-9._\-]{16,})",
    re.IGNORECASE,
)

SCHEMA_VERSION = "project-card.v1"
MAX_CARD_BYTES = 256 * 1024  # 256 KB strict upper bound
MAX_EXCERPT_LINES = 50
MAX_CARD_TOTAL_EXCERPT_LINES = 300


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _detect_git_head(repo_root: Path) -> tuple[str, str | None]:
    if not (repo_root / ".git").exists():
        return "workspace-local", None
    win_extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
    try:
        sha_proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            **win_extra,
        )
        branch_proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            **win_extra,
        )
        sha = sha_proc.stdout.strip() if sha_proc.returncode == 0 and sha_proc.stdout.strip() else "workspace-local"
        branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 and branch_proc.stdout.strip() else None
        return sha, branch
    except (OSError, subprocess.SubprocessError):
        return "workspace-local", None


def _language_from_path(path: str) -> str | None:
    ext = Path(path).suffix.lower()
    mapping = {
        ".py": "python",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".js": "javascript",
        ".jsx": "javascript",
        ".go": "go",
        ".rs": "rust",
        ".java": "java",
        ".sql": "sql",
        ".sh": "shell",
    }
    return mapping.get(ext)


def _scan_secret_patterns(texts: Sequence[str]) -> tuple[int, list[str]]:
    count = 0
    matched: list[str] = []
    for text in texts:
        if not text:
            continue
        redacted = redact_source(text)
        added = max(0, redacted.count("[REDACTED]") - text.count("[REDACTED]"))
        if added:
            count += added
            for hit in _AUDIT_SECRET_RE.finditer(text):
                token = hit.group(0)
                prefix = token[:8].lower()
                label = "private_key" if prefix.startswith("-----beg") else "secret_token"
                if label not in matched:
                    matched.append(label)
            if not matched:
                matched.append("key_assignment")
    return count, matched


def _slice_excerpt(repo_root: Path, rel_path: str, line_start: int, line_end: int) -> str | None:
    if not is_safe_source_path(rel_path):
        return None
    full = repo_root / rel_path
    if not full.is_file():
        return None
    try:
        lines = full.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    lo = max(1, line_start)
    hi = min(len(lines), line_end, lo + MAX_EXCERPT_LINES - 1)
    if lo > hi:
        return None
    snippet = "\n".join(lines[lo - 1 : hi])
    return redact_source(snippet)


def _normalize_evidence(
    repo_root: Path,
    refs: Sequence[Mapping[str, Any]],
    *,
    allow_excerpts: bool,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ref in refs[:12]:
        path = str(ref.get("path") or "").strip()
        if not path:
            continue
        ls = max(1, int(ref.get("line_start") or ref.get("start_line") or 1))
        le = max(ls, int(ref.get("line_end") or ref.get("end_line") or ls))
        ev: dict[str, Any] = {"path": path, "line_start": ls, "line_end": le}
        if allow_excerpts:
            raw_excerpt = ref.get("excerpt")
            if isinstance(raw_excerpt, str) and raw_excerpt.strip():
                clipped = "\n".join(raw_excerpt.splitlines()[:MAX_EXCERPT_LINES])
                ev["excerpt"] = redact_source(clipped)
            else:
                sliced = _slice_excerpt(repo_root, path, ls, le)
                if sliced:
                    ev["excerpt"] = sliced
        out.append(ev)
    return out


def _enforce_total_excerpt_budget(card: dict[str, Any]) -> dict[str, Any]:
    """Ensure cumulative excerpt lines across decisions and weak_points stay within MAX_CARD_TOTAL_EXCERPT_LINES."""
    remaining = MAX_CARD_TOTAL_EXCERPT_LINES
    max_lines = 0
    for group_key, ref_key in (("decisions", "citations"), ("weak_points", "evidence")):
        for entry in card.get(group_key) or ():
            if not isinstance(entry, dict):
                continue
            for ev in entry.get(ref_key) or ():
                if not isinstance(ev, dict):
                    continue
                ex = ev.get("excerpt")
                if not isinstance(ex, str) or not ex:
                    continue
                lines = ex.splitlines()[:MAX_EXCERPT_LINES]
                if remaining <= 0:
                    ev.pop("excerpt", None)
                    continue
                if len(lines) > remaining:
                    lines = lines[:remaining]
                ev["excerpt"] = "\n".join(lines)
                remaining -= len(lines)
                max_lines = max(max_lines, len(lines))
    rep = card.get("redaction_report")
    if isinstance(rep, dict):
        rep["excerpts_included"] = max_lines > 0
        rep["max_excerpt_lines"] = min(MAX_EXCERPT_LINES, max_lines)
    return card


def _fit_card_size(card: dict[str, Any]) -> dict[str, Any]:
    """Ensure card payload fits within `MAX_CARD_BYTES` without breaking required schema."""
    _enforce_total_excerpt_budget(card)

    def _measure(obj: dict[str, Any]) -> int:
        return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    card["redaction_report"]["byte_size"] = 1
    if _measure(card) <= MAX_CARD_BYTES:
        card["redaction_report"]["byte_size"] = _measure(card)
        return card

    # Deterministically trim optional narratives / excerpts / excessive tails first
    if isinstance(card.get("narratives"), dict):
        card["narratives"] = None
    if _measure(card) > MAX_CARD_BYTES:
        for wp in card.get("weak_points", []):
            for ev in wp.get("evidence", []):
                ev.pop("excerpt", None)
        card["redaction_report"]["excerpts_included"] = False
        card["redaction_report"]["max_excerpt_lines"] = 0
    while _measure(card) > MAX_CARD_BYTES and len(card.get("weak_points", [])) > 5:
        card["weak_points"].pop()
    while _measure(card) > MAX_CARD_BYTES and len(card.get("decisions", [])) > 5:
        card["decisions"].pop()
    if _measure(card) > MAX_CARD_BYTES and len(card.get("summary", "")) > 800:
        card["summary"] = card["summary"][:800]
    card["redaction_report"]["byte_size"] = min(MAX_CARD_BYTES, _measure(card))
    return card


def validate_project_card_v1(card: Mapping[str, Any]) -> dict[str, Any]:
    """Validate structural invariants shared with docs/schemas/project-card.v1.json."""
    required = (
        "card_id",
        "schema_version",
        "phase",
        "generated_at",
        "repo",
        "summary",
        "modules",
        "decisions",
        "weak_points",
        "coverage",
        "answerability",
        "authorship",
        "risks",
        "redaction_report",
        "provenance",
    )
    for key in required:
        if key not in card:
            raise ValueError(f"Missing required ProjectCard field: {key}")
    if card["schema_version"] != SCHEMA_VERSION:
        raise ValueError(f"Invalid schema_version: {card['schema_version']!r}")
    if card["phase"] not in ("fast", "deep"):
        raise ValueError(f"Invalid phase: {card['phase']!r}")
    if card["provenance"] != "repository_observation":
        raise ValueError(f"Invalid provenance: {card['provenance']!r}")
    total_excerpt_lines = 0
    for group_key, ref_key in (("decisions", "citations"), ("weak_points", "evidence")):
        for entry in card.get(group_key, ()):
            for ev in entry.get(ref_key, ()):
                excerpt = ev.get("excerpt")
                if isinstance(excerpt, str) and excerpt:
                    line_cnt = len(excerpt.splitlines())
                    if line_cnt > MAX_EXCERPT_LINES:
                        raise ValueError(f"Excerpt exceeds {MAX_EXCERPT_LINES} lines for {ev.get('path')}")
                    total_excerpt_lines += line_cnt
    if total_excerpt_lines > MAX_CARD_TOTAL_EXCERPT_LINES:
        raise ValueError(
            f"Total card excerpt lines {total_excerpt_lines} exceeds {MAX_CARD_TOTAL_EXCERPT_LINES}"
        )
    raw_bytes = len(json.dumps(card, ensure_ascii=False).encode("utf-8"))
    if raw_bytes > MAX_CARD_BYTES:
        raise ValueError(f"ProjectCard byte size {raw_bytes} exceeds {MAX_CARD_BYTES}")
    return dict(card)


__all__ = [
    "MAX_CARD_BYTES",
    "MAX_CARD_TOTAL_EXCERPT_LINES",
    "MAX_EXCERPT_LINES",
    "SCHEMA_VERSION",
    "_AUDIT_SECRET_RE",
    "_detect_git_head",
    "_enforce_total_excerpt_budget",
    "_fit_card_size",
    "_language_from_path",
    "_normalize_evidence",
    "_scan_secret_patterns",
    "_slice_excerpt",
    "_utc_now",
    "validate_project_card_v1",
]
