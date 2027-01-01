"""Git-aware safe file discovery, symlink/path guards, and subprocess helpers for fast_repo."""
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from codekit.sources import (
    _SKIP_PARTS,
    is_safe_source_path,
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


def _is_skipped_dir(name: str) -> bool:
    cf = name.casefold()
    return cf in _ALL_SKIP_DIRS or cf.startswith("pytest-of-")


def _subproc_kwargs(*, timeout: float = DEFAULT_TOOL_TIMEOUT_S, repo_root: Path | None = None) -> dict[str, Any]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    if repo_root is not None:
        ceiling = str(repo_root.resolve().parent)
        existing = env.get("GIT_CEILING_DIRECTORIES", "").strip()
        env["GIT_CEILING_DIRECTORIES"] = f"{ceiling}{os.pathsep}{existing}" if existing else ceiling
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "timeout": max(0.05, float(timeout)),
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
    if any(seg in ("", ".", "..") or _is_skipped_dir(seg) for seg in parts):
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
    if any(_is_skipped_dir(p) for p in parts[:-1]):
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
    if any(_is_skipped_dir(p) for p in resolved_rel.split("/")[:-1]):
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
                if _is_skipped_dir(child.name) or depth + 1 > depth_cap:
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


__all__ = [
    "DEFAULT_TOOL_TIMEOUT_S",
    "MAX_REPO_FILES",
    "_ALL_SKIP_DIRS",
    "_EXTRA_SKIP_DIRS",
    "_has_symlink_component",
    "_is_git_repo",
    "_safe_resolved_file",
    "_subproc_kwargs",
    "_validate_path_prefix",
    "list_repo_safe_files",
]
