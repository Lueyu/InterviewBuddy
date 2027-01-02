"""Zero-index, `.gitignore`-aware fast repository discovery, grep search, and hotspot RepoMap.

Designed for Antigravity-style autonomous coding agents:
- Zero upfront SQLite indexing, zero disk bloat, zero WAL lock contention.
- Git-first (`git ls-files --cached --others --exclude-standard -z` and `git grep --untracked`)
  so `.gitignore` and `.git/info/exclude` are obeyed natively in milliseconds.
- Hard subprocess timeouts (default 15s), flag-injection-safe (`--`), symlink-safe, and privacy-redacted.
"""
from __future__ import annotations

import re
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from codekit.fast_repo_files import (
    _ALL_SKIP_DIRS,
    DEFAULT_TOOL_TIMEOUT_S,
    MAX_REPO_FILES,
    _is_git_repo,
    _safe_resolved_file,
    _subproc_kwargs,
    _validate_path_prefix,
    list_repo_safe_files,
)
from codekit.sources import (
    MAX_FILE_READ_BYTES,
    redact_source,
    within_prefix,
)

_KEY_FILE_NAMES = frozenset({
    "readme.md",
    "readme.en.md",
    "readme.rst",
    "readme",
    "architecture.md",
    "agents.md",
    "claude.md",
    "pyproject.toml",
    "package.json",
    "go.mod",
    "cargo.toml",
    "pom.xml",
    "build.gradle",
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "makefile",
})

_EXT_LANG_MAP = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".cs": "csharp",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".c": "c",
    ".h": "c",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".sql": "sql",
    ".md": "markdown",
    ".css": "css",
    ".scss": "css",
    ".html": "html",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".sh": "shell",
    ".ps1": "powershell",
}


def git_hotspot_files(root: Path | str, *, commits: int = 40, limit: int = 25, timeout: float = 8.0) -> list[dict[str, Any]]:
    """Return recently modified hotspot files ranked by commit touch frequency."""
    resolved_root = Path(root).resolve()
    if not _is_git_repo(resolved_root):
        return []
    try:
        proc = subprocess.run(
            ["git", "-C", str(resolved_root), "log", f"-n{max(1, min(commits, 100))}", "--name-only", "--pretty=format:"],
            check=False,
            **_subproc_kwargs(timeout=timeout, repo_root=resolved_root),
        )
        if proc.returncode != 0:
            return []
    except (OSError, subprocess.SubprocessError):
        return []

    counts: Counter[str] = Counter()
    for raw in (proc.stdout or b"").decode("utf-8", errors="ignore").splitlines():
        rel = raw.strip().replace("\\", "/").lstrip("/")
        if rel and _safe_resolved_file(resolved_root, rel) is not None:
            counts[rel] += 1
    return [{"path": p, "recent_touches": n} for p, n in counts.most_common(max(1, min(limit, 50)))]


def _extract_quick_symbols(resolved_root: Path, rel_paths: Sequence[str], *, max_files: int = 24, max_syms: int = 12) -> list[dict[str, Any]]:
    """Zero-index lightweight declaration hints across Python/TS/Go/Rust (pure in-memory, <20ms)."""
    from codekit.skeletons import extract_file_skeleton

    hints: list[dict[str, Any]] = []
    for rel in rel_paths[:max_files]:
        res = _safe_resolved_file(resolved_root, rel)
        if res is None:
            continue
        try:
            if res.stat().st_size > 128 * 1024:
                continue
            raw_bytes = res.read_bytes()
            if b"\x00" in raw_bytes:
                continue
            text = raw_bytes.decode("utf-8", errors="ignore")
        except OSError:
            continue
        found: list[str] = []
        seen: set[str] = set()
        for sym in extract_file_skeleton(text, rel, max_symbols=max_syms * 2, redact_fn=redact_source):
            name = redact_source(str(sym.get("name") or ""))
            if sym.get("receiver"):
                name = f"{redact_source(str(sym['receiver']))}.{name}"
            if name and name not in seen and not name.startswith("__"):
                seen.add(name)
                found.append(name)
                if len(found) >= max_syms:
                    break
        if found:
            hints.append({"path": rel, "symbols": found})
    return hints


def build_zero_index_repo_map(
    root: Path | str,
    *,
    path_prefix: str = "",
    max_depth: int = 3,
    limit: int = 200,
) -> dict[str, Any]:
    """Build an instant `.gitignore`-aware repository overview with directory counts and Git hotspots."""
    resolved_root = Path(root).resolve()
    entries, truncated = list_repo_safe_files(
        resolved_root,
        path_prefix=path_prefix,
        max_depth=16,
        max_files=MAX_REPO_FILES,
    )
    cap = max(1, min(int(limit), 500))
    depth_cap = max(1, min(int(max_depth), 12))

    lang_counts: Counter[str] = Counter()
    dir_counts: Counter[str] = Counter()
    key_files: list[str] = []
    tree_entries: list[dict[str, Any]] = []

    for rel, _res, sz in entries:
        suf = PurePosixPath(rel).suffix.lower()
        lang = _EXT_LANG_MAP.get(suf)
        if lang:
            lang_counts[lang] += 1
        parts = rel.split("/")
        top_dir = "/".join(parts[: min(2, len(parts) - 1)]) if len(parts) > 1 else "(root)"
        dir_counts[top_dir] += 1
        if parts[-1].casefold() in _KEY_FILE_NAMES and len(parts) <= 3 and len(key_files) < 25:
            key_files.append(rel)
        if len(parts) - 1 <= depth_cap and len(tree_entries) < cap:
            tree_entries.append({"path": rel, "size": sz})

    hotspots = git_hotspot_files(resolved_root) if not path_prefix else []
    sym_candidates: list[str] = []
    seen_cand: set[str] = set()
    for h in hotspots[:20]:
        hp = str(h.get("path") or "")
        if hp and hp not in seen_cand:
            seen_cand.add(hp)
            sym_candidates.append(hp)
    for e in tree_entries[:24]:
        ep = str(e.get("path") or "")
        if ep and ep not in seen_cand:
            seen_cand.add(ep)
            sym_candidates.append(ep)
    symbol_hints = _extract_quick_symbols(resolved_root, sym_candidates, max_files=24)

    return {
        "ok": True,
        "repo": resolved_root.name,
        "total": len(entries),
        "truncated": truncated or len(entries) > len(tree_entries),
        "languages": [lang for lang, _ in lang_counts.most_common(10)],
        "directory_summary": [{"dir": d, "files": c} for d, c in dir_counts.most_common(30)],
        "key_files": key_files,
        "hotspot_files": hotspots,
        "symbol_hints": symbol_hints,
        "entries": tree_entries,
    }


def _verify_line_without_redaction_oracle(raw_line: str, redacted_line: str) -> str:
    """Mask newly injected `[REDACTED]` markers during match verification so queries cannot oracle redacted secrets."""
    if redacted_line == raw_line:
        return redacted_line
    return redacted_line.replace('"[REDACTED]"', "\x00").replace("[REDACTED]", "\x00")


_GIT_EXCLUDE_PATHSPECS: tuple[str, ...] = tuple(
    f":(top,exclude,glob,icase)**/{d}/**" for d in (*sorted(_ALL_SKIP_DIRS), "pytest-of-*")
)
_PEM_MARKER_RE = re.compile(r"-----(BEGIN|END) [^-]*PRIVATE KEY-----")
_PEM_END_RE = re.compile(r"-----END [^-]*PRIVATE KEY-----")
_GREP_LINE_RE = re.compile(r"^([^:\r\n]+):(\d+):(.*)$")


def _grep_timeout_result(timeout: float) -> dict[str, Any]:
    label = f"{timeout:.1f}s" if timeout < 1.0 else f"{timeout:.0f}s"
    return {
        "ok": False,
        "error_code": "GREP_TIMEOUT",
        "message": f"搜索超时（>{label}），请通过 path_prefix 缩小目录范围或细化关键词。",
        "matches": [],
    }


def _update_pem_state(line: str, pem_start: int | None, idx: int) -> tuple[int | None, int | None]:
    """Track enclosing PEM private-key block boundaries on a single line."""
    hit_pem_start: int | None = None
    if "PRIVATE KEY-----" in line:
        for m in _PEM_MARKER_RE.finditer(line):
            if m.group(1) == "BEGIN" and pem_start is None:
                pem_start = idx
            elif m.group(1) == "END" and pem_start is not None:
                hit_pem_start = pem_start
                pem_start = None
    return pem_start, hit_pem_start


def _read_raw_lines_up_to(res: Path, max_line: int) -> tuple[list[str], bool] | None:
    """Stream raw lines up to `max_line` (extending through any unclosed PEM block), rejecting oversized/binary files."""
    try:
        if res.stat().st_size > MAX_FILE_READ_BYTES:
            return None
        lines: list[str] = []
        total_bytes = 0
        pem_start: int | None = None
        has_pem = False
        with res.open("rb") as fh:
            while len(lines) < max_line or pem_start is not None:
                remaining = MAX_FILE_READ_BYTES + 1 - total_bytes
                if remaining <= 0:
                    return None
                raw_b = fh.readline(remaining)
                if not raw_b:
                    break
                if b"\x00" in raw_b:
                    return None
                total_bytes += len(raw_b)
                if total_bytes > MAX_FILE_READ_BYTES:
                    return None
                line = raw_b.decode("utf-8", errors="replace").rstrip("\r\n")
                idx = len(lines)
                if "PRIVATE KEY-----" in line:
                    has_pem = True
                pem_start, _ = _update_pem_state(line, pem_start, idx)
                lines.append(line)
    except OSError:
        return None
    return lines, has_pem


def _verify_line_in_window(raw_lines: list[str], ln: int, *, has_pem: bool) -> tuple[str, str]:
    """Redact only the matched line plus any enclosing multi-line secret context (PEM, YAML, blank-gap assign, Bearer)."""
    idx = ln - 1
    win_start = max(0, idx - 1)
    while win_start > 0 and not raw_lines[win_start - 1].strip():
        win_start -= 1
    if win_start > 0 and not raw_lines[win_start].strip():
        win_start -= 1
    win_end = idx + 1
    if has_pem:
        pem_start: int | None = None
        hit_pem_start: int | None = None
        for i in range(idx + 1):
            pem_start, closed_start = _update_pem_state(raw_lines[i], pem_start, i)
            if i == idx and closed_start is not None:
                hit_pem_start = closed_start
        if hit_pem_start is not None:
            win_start = min(win_start, hit_pem_start)
        if pem_start is not None:
            for j in range(idx + 1, len(raw_lines)):
                if "PRIVATE KEY-----" in raw_lines[j] and _PEM_END_RE.search(raw_lines[j]):
                    win_start = min(win_start, pem_start)
                    win_end = j + 1
                    break
    redacted_window = redact_source("\n".join(raw_lines[win_start:win_end])).split("\n")
    rel_idx = idx - win_start
    redacted_line = redacted_window[rel_idx] if rel_idx < len(redacted_window) else ""
    return raw_lines[idx], redacted_line


def _parse_grep_lines(
    raw_bytes: bytes,
    resolved_root: Path,
    *,
    path_prefix: str,
    limit: int,
    allowed: Callable[[Path], bool] | None,
    literal_cf: str | None = None,
    regex_pat: re.Pattern[str] | None = None,
    deadline: float | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    matches: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    file_cache: dict[str, tuple[list[str], bool] | None] = {}
    parsed_hits: list[tuple[str, int]] = []
    max_ln_by_rel: dict[str, int] = {}
    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
        # Format: relative/path.py:123:matched text
        m = _GREP_LINE_RE.match(line)
        if not m:
            continue
        rel = m.group(1).replace("\\", "/").lstrip("/")
        if path_prefix and not within_prefix(rel, path_prefix):
            continue
        ln = int(m.group(2))
        parsed_hits.append((rel, ln))
        if ln > max_ln_by_rel.get(rel, 0):
            max_ln_by_rel[rel] = ln

    for rel, ln in parsed_hits:
        if deadline is not None and time.monotonic() > deadline:
            return matches, True
        res = _safe_resolved_file(resolved_root, rel)
        if res is None:
            continue
        if allowed is not None and not allowed(res):
            continue
        if deadline is not None and time.monotonic() > deadline:
            return matches, True
        if (rel, ln) in seen:
            continue
        if rel not in file_cache:
            file_cache[rel] = _read_raw_lines_up_to(res, max_ln_by_rel.get(rel, ln))
        cached = file_cache[rel]
        if cached is None:
            continue
        raw_lines, has_pem = cached
        if ln < 1 or ln > len(raw_lines):
            continue
        raw_line, redacted_line = _verify_line_in_window(raw_lines, ln, has_pem=has_pem)
        verify_line = _verify_line_without_redaction_oracle(raw_line, redacted_line)
        if literal_cf is not None and literal_cf not in verify_line.casefold():
            continue
        if regex_pat is not None and not regex_pat.search(verify_line):
            continue
        seen.add((rel, ln))
        snippet = redacted_line.strip()[:240]
        matches.append({"path": rel, "line": ln, "snippet": snippet})
        if len(matches) >= limit:
            break
    return matches, False


def fast_grep_repo(
    root: Path | str,
    query: str,
    *,
    path_prefix: str = "",
    is_regex: bool = False,
    limit: int = 40,
    timeout: float = DEFAULT_TOOL_TIMEOUT_S,
    allowed: Callable[[Path], bool] | None = None,
) -> dict[str, Any]:
    """Zero-index instant grep over safe `.gitignore`-obeying files (`git grep` -> bounded Python fallback)."""
    resolved_root = Path(root).resolve()
    clean_q = str(query or "").strip()
    if not clean_q:
        return {"ok": True, "query": "", "matches": [], "engine": "none"}
    clean_prefix = _validate_path_prefix(path_prefix)
    if clean_prefix is None:
        return {"ok": True, "query": clean_q, "matches": [], "truncated": False, "engine": "rejected_prefix"}
    cap = max(1, min(int(limit), 100))
    deadline = time.monotonic() + max(0.05, float(timeout))

    compiled: re.Pattern[str] | None = None
    if is_regex:
        try:
            compiled = re.compile(clean_q, re.IGNORECASE)
        except re.error as exc:
            return {"ok": False, "error_code": "INVALID_REGEX", "message": f"正则表达式无效：{exc}", "matches": []}
    needle_cf = clean_q.casefold()

    # Engine 1: `git grep --untracked` (handles tracked + untracked non-ignored files in ~40ms)
    if _is_git_repo(resolved_root):
        cmd = [
            "git",
            "-C",
            str(resolved_root),
            "grep",
            "-n",
            "-I",
            "-i",
            "--no-color",
            "--untracked",
            "-m",
            str(min(max(5, cap), 10)),
            "-E" if is_regex else "-F",
            "-e",
            clean_q,
        ]
        pathspecs = ([clean_prefix] if clean_prefix else []) + list(_GIT_EXCLUDE_PATHSPECS)
        cmd.extend(["--", *pathspecs])
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _grep_timeout_result(timeout)
        try:
            proc = subprocess.run(cmd, check=False, **_subproc_kwargs(timeout=remaining, repo_root=resolved_root))
            if proc.returncode in (0, 1):
                matches, timed_out = _parse_grep_lines(
                    proc.stdout or b"",
                    resolved_root,
                    path_prefix=clean_prefix,
                    limit=cap,
                    allowed=allowed,
                    literal_cf=None if is_regex else needle_cf,
                    regex_pat=compiled,
                    deadline=deadline,
                )
                if timed_out:
                    return _grep_timeout_result(timeout)
                return {
                    "ok": True,
                    "query": clean_q,
                    "matches": matches,
                    "truncated": len(matches) >= cap,
                    "engine": "git_grep",
                }
        except subprocess.TimeoutExpired:
            return _grep_timeout_result(timeout)
        except OSError:
            pass

    # Engine 2: bounded streaming Python search over safe files (for non-Git repos)
    remaining_py = deadline - time.monotonic()
    if remaining_py <= 0:
        return _grep_timeout_result(timeout)
    entries, _ = list_repo_safe_files(
        resolved_root,
        path_prefix=clean_prefix,
        max_files=MAX_REPO_FILES,
        timeout=min(8.0, remaining_py),
    )
    matches_py: list[dict[str, Any]] = []
    timed_out = False
    for rel, fpath, sz in entries:
        if time.monotonic() > deadline:
            timed_out = True
            break
        if sz > MAX_FILE_READ_BYTES:
            continue
        if allowed is not None and not allowed(fpath):
            continue
        try:
            raw = fpath.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw:
            continue
        text = raw.decode("utf-8", errors="ignore")
        redacted_text = redact_source(text)
        raw_lines = text.splitlines()
        redacted_lines = redacted_text.splitlines()
        for ln, redacted_line in enumerate(redacted_lines, start=1):
            raw_line = raw_lines[ln - 1] if ln <= len(raw_lines) else redacted_line
            verify_line = _verify_line_without_redaction_oracle(raw_line, redacted_line)
            hit = bool(compiled.search(verify_line)) if compiled is not None else (needle_cf in verify_line.casefold())
            if hit:
                matches_py.append({"path": rel, "line": ln, "snippet": redacted_line.strip()[:240]})
                if len(matches_py) >= cap:
                    break
        if len(matches_py) >= cap:
            break

    if timed_out:
        return _grep_timeout_result(timeout)

    return {
        "ok": True,
        "query": clean_q,
        "matches": matches_py,
        "truncated": len(matches_py) >= cap,
        "engine": "python_scan",
    }


__all__ = [
    "DEFAULT_TOOL_TIMEOUT_S",
    "MAX_REPO_FILES",
    "_is_git_repo",
    "_subproc_kwargs",
    "build_zero_index_repo_map",
    "fast_grep_repo",
    "git_hotspot_files",
    "list_repo_safe_files",
]
