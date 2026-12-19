"""Zero-index, `.gitignore`-aware fast repository discovery, grep search, and hotspot RepoMap.

Designed for Antigravity-style autonomous coding agents:
- Zero upfront SQLite indexing, zero disk bloat, zero WAL lock contention.
- Git-first (`git ls-files --cached --others --exclude-standard -z` and `git grep --untracked`)
  so `.gitignore` and `.git/info/exclude` are obeyed natively in milliseconds.
- Hard subprocess timeouts (default 15s), flag-injection-safe (`--`), symlink-safe, and privacy-redacted.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from codekit.sources import (
    _SKIP_PARTS,
    MAX_FILE_READ_BYTES,
    is_safe_source_path,
    redact_source,
    within_prefix,
)

MAX_REPO_FILES = 20_000
DEFAULT_TOOL_TIMEOUT_S = 15.0

_EXTRA_SKIP_DIRS = frozenset({
    ".agent-runs",
    ".worktrees",
    ".gemini",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".turbo",
    ".cache",
    ".audit",
    ".playwright-cli",
    ".playwright-mcp",
    ".backup-rewrite",
    ".archify",
    ".codebuddy",
    ".fragments",
    ".opencode",
    ".pyright-tmp",
    ".runtime",
    "target",
    "coverage",
    "htmlcov",
    "__pypackages__",
    ".tox",
    ".nox",
})
_ALL_SKIP_DIRS = _SKIP_PARTS | _EXTRA_SKIP_DIRS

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


def _subproc_kwargs(*, timeout: float = DEFAULT_TOOL_TIMEOUT_S, repo_root: Path | None = None) -> dict[str, Any]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    if repo_root is not None:
        ceiling = str(repo_root.resolve().parent)
        existing = env.get("GIT_CEILING_DIRECTORIES", "").strip()
        env["GIT_CEILING_DIRECTORIES"] = f"{ceiling}{os.pathsep}{existing}" if existing else ceiling
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "timeout": max(1.0, float(timeout)),
        "shell": False,
        "env": env,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return kwargs


def _is_git_repo(root: Path) -> bool:
    git_entry = root / ".git"
    return (git_entry / "HEAD").is_file() or git_entry.is_file()


def _validate_path_prefix(path_prefix: str) -> str | None:
    """Validate relative path prefix; reject traversal, colon pathspec magic, control chars, and skip dirs."""
    raw = str(path_prefix or "").replace("\\", "/").strip()
    if not raw:
        return ""
    if ":" in raw or any(ord(ch) < 32 for ch in raw):
        return None
    clean = raw.strip("/")
    if not clean:
        return ""
    parts = clean.split("/")
    if any(seg in ("", ".", "..") or seg.casefold() in _ALL_SKIP_DIRS for seg in parts):
        return None
    return clean


def _has_symlink_component(resolved_root: Path, parts: Sequence[str]) -> bool:
    cur = resolved_root
    for seg in parts:
        cur = cur / seg
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return True
    return False


def _safe_resolved_file(resolved_root: Path, rel_posix: str) -> Path | None:
    if not is_safe_source_path(rel_posix):
        return None
    parts = rel_posix.split("/")
    if any(seg in ("", ".", "..") for seg in parts):
        return None
    if any(p.casefold() in _ALL_SKIP_DIRS for p in parts[:-1]):
        return None
    if _has_symlink_component(resolved_root, parts):
        return None
    cand = resolved_root.joinpath(*parts)
    try:
        res = cand.resolve(strict=True)
    except OSError:
        return None
    if not res.is_file() or not res.is_relative_to(resolved_root):
        return None
    resolved_rel = res.relative_to(resolved_root).as_posix()
    if not is_safe_source_path(resolved_rel):
        return None
    if any(p.casefold() in _ALL_SKIP_DIRS for p in resolved_rel.split("/")[:-1]):
        return None
    return res


def list_repo_safe_files(
    root: Path | str,
    *,
    path_prefix: str = "",
    max_depth: int = 16,
    max_files: int = MAX_REPO_FILES,
    timeout: float = 10.0,
) -> tuple[list[tuple[str, Path, int]], bool]:
    """Enumerate safe source files obeying `.gitignore` (Git-first) with bounded non-Git fallback.

    Returns `(entries, truncated)` where each entry is `(rel_posix, resolved_path, size_bytes)`.
    """
    resolved_root = Path(root).resolve()
    if not resolved_root.is_dir():
        return [], False

    clean_prefix = _validate_path_prefix(path_prefix)
    if clean_prefix is None:
        return [], False
    cap = max(1, min(int(max_files), MAX_REPO_FILES))
    depth_cap = max(1, min(int(max_depth), 32))

    # Fast path: Git-native listing natively respects .gitignore & .git/info/exclude
    if _is_git_repo(resolved_root):
        cmd = ["git", "-C", str(resolved_root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"]
        if clean_prefix:
            cmd.extend(["--", clean_prefix])
        try:
            proc = subprocess.run(cmd, check=False, **_subproc_kwargs(timeout=timeout, repo_root=resolved_root))
            if proc.returncode == 0:
                entries: list[tuple[str, Path, int]] = []
                seen: set[str] = set()
                truncated = False
                for raw_item in (proc.stdout or b"").split(b"\x00"):
                    if not raw_item:
                        continue
                    rel = raw_item.decode("utf-8", errors="ignore").replace("\\", "/").strip("/")
                    if not rel or rel in seen:
                        continue
                    if clean_prefix and not within_prefix(rel, clean_prefix):
                        continue
                    if rel.count("/") > depth_cap:
                        continue
                    res = _safe_resolved_file(resolved_root, rel)
                    if res is None:
                        continue
                    try:
                        sz = int(res.stat().st_size)
                    except OSError:
                        continue
                    seen.add(rel)
                    entries.append((rel, res, sz))
                    if len(entries) >= cap:
                        truncated = True
                        break
                entries.sort(key=lambda item: item[0])
                return entries, truncated
        except (OSError, subprocess.SubprocessError):
            pass

    # Fallback: bounded non-Git filesystem walk with expanded skip dirs
    entries_fb: list[tuple[str, Path, int]] = []
    truncated_fb = False
    if clean_prefix:
        prefix_parts = clean_prefix.split("/")
        if _has_symlink_component(resolved_root, prefix_parts):
            return [], False
        start_dir = resolved_root.joinpath(*prefix_parts)
        try:
            start_resolved = start_dir.resolve(strict=True)
        except OSError:
            return [], False
        if not start_resolved.is_relative_to(resolved_root):
            return [], False
    else:
        start_dir = resolved_root
    if start_dir.is_file():
        res = _safe_resolved_file(resolved_root, clean_prefix)
        if res is None:
            return [], False
        try:
            return [(clean_prefix, res, int(res.stat().st_size))], False
        except OSError:
            return [], False
    if not start_dir.is_dir():
        return [], False
    start_depth = clean_prefix.count("/") + (1 if clean_prefix else 0)
    stack: list[tuple[Path, int]] = [(start_dir, start_depth)]
    while stack:
        cur, depth = stack.pop()
        if depth > depth_cap:
            continue
        try:
            children = sorted(cur.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for child in reversed(children):
            if child.is_symlink():
                continue
            try:
                res = child.resolve()
            except OSError:
                continue
            if not res.is_relative_to(resolved_root):
                continue
            if res.is_dir():
                if child.name.casefold() in _ALL_SKIP_DIRS or depth + 1 > depth_cap:
                    continue
                stack.append((res, depth + 1))
            elif res.is_file():
                rel = res.relative_to(resolved_root).as_posix()
                if clean_prefix and not within_prefix(rel, clean_prefix):
                    continue
                if not is_safe_source_path(rel):
                    continue
                try:
                    sz = int(res.stat().st_size)
                except OSError:
                    continue
                entries_fb.append((rel, res, sz))
                if len(entries_fb) >= cap:
                    truncated_fb = True
                    break
        if truncated_fb:
            break
    entries_fb.sort(key=lambda item: item[0])
    return entries_fb, truncated_fb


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


def _parse_grep_lines(
    raw_bytes: bytes,
    resolved_root: Path,
    *,
    path_prefix: str,
    limit: int,
    allowed: Callable[[Path], bool] | None,
) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
        # Format: relative/path.py:123:matched text
        m = re.match(r"^([^:\r\n]+):(\d+):(.*)$", line)
        if not m:
            continue
        rel = m.group(1).replace("\\", "/").lstrip("/")
        if path_prefix and not within_prefix(rel, path_prefix):
            continue
        res = _safe_resolved_file(resolved_root, rel)
        if res is None:
            continue
        if allowed is not None and not allowed(res):
            continue
        ln = int(m.group(2))
        if (rel, ln) in seen:
            continue
        seen.add((rel, ln))
        snippet = redact_source(m.group(3).strip())[:240]
        matches.append({"path": rel, "line": ln, "snippet": snippet})
        if len(matches) >= limit:
            break
    return matches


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
    deadline = time.monotonic() + max(1.0, float(timeout))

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
        if clean_prefix:
            cmd.extend(["--", clean_prefix])
        try:
            proc = subprocess.run(cmd, check=False, **_subproc_kwargs(timeout=timeout, repo_root=resolved_root))
            if proc.returncode in (0, 1):
                matches = _parse_grep_lines(
                    proc.stdout or b"",
                    resolved_root,
                    path_prefix=clean_prefix,
                    limit=cap,
                    allowed=allowed,
                )
                return {
                    "ok": True,
                    "query": clean_q,
                    "matches": matches,
                    "truncated": len(matches) >= cap,
                    "engine": "git_grep",
                }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "error_code": "GREP_TIMEOUT",
                "message": f"搜索超时（>{timeout:.0f}s），请通过 path_prefix 缩小目录范围或细化关键词。",
                "matches": [],
            }
        except OSError:
            pass

    # Engine 2: bounded streaming Python search over safe files (for non-Git repos)
    compiled: re.Pattern[str] | None = None
    if is_regex:
        try:
            compiled = re.compile(clean_q, re.IGNORECASE)
        except re.error as exc:
            return {"ok": False, "error_code": "INVALID_REGEX", "message": f"正则表达式无效：{exc}", "matches": []}
    needle_cf = clean_q.casefold()

    entries, _ = list_repo_safe_files(resolved_root, path_prefix=clean_prefix, max_files=MAX_REPO_FILES, timeout=min(8.0, timeout))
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
        for ln, line in enumerate(text.splitlines(), start=1):
            hit = bool(compiled.search(line)) if compiled is not None else (needle_cf in line.casefold())
            if hit:
                matches_py.append({"path": rel, "line": ln, "snippet": redact_source(line.strip())[:240]})
                if len(matches_py) >= cap:
                    break
        if len(matches_py) >= cap:
            break

    return {
        "ok": True,
        "query": clean_q,
        "matches": matches_py,
        "truncated": timed_out or len(matches_py) >= cap,
        "engine": "python_scan",
    }


__all__ = [
    "DEFAULT_TOOL_TIMEOUT_S",
    "MAX_REPO_FILES",
    "build_zero_index_repo_map",
    "fast_grep_repo",
    "git_hotspot_files",
    "list_repo_safe_files",
]
