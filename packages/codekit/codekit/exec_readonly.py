"""Strict read-only command executor (`git` read-only subcommands and `rg`) for registered local repositories."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import os
from pathlib import Path
import re
import subprocess
from typing import Any

from codekit.sources import redact_source

ALLOWED_BINARIES: frozenset[str] = frozenset({"git", "rg"})
ALLOWED_GIT_SUBCOMMANDS: frozenset[str] = frozenset({
    "log",
    "show",
    "diff",
    "blame",
    "ls-files",
    "rev-parse",
    "shortlog",
})

_EXACT_DANGEROUS_FLAGS: frozenset[str] = frozenset({
    "-c",
    "--config",
    "--config-env",
    "--exec",
    "--exec-path",
    "--upload-pack",
    "--receive-pack",
    "--output",
    "--ext-diff",
    "-o",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--pre",
    "--pre-glob",
    "--hostname-bin",
})

_PREFIX_DANGEROUS_FLAGS: tuple[str, ...] = (
    "-c=",
    "--config=",
    "--config-env=",
    "--exec=",
    "--exec-path=",
    "--upload-pack=",
    "--receive-pack=",
    "--output=",
    "--ext-diff=",
    "-o=",
    "--git-dir=",
    "--work-tree=",
    "--namespace=",
    "--super-prefix=",
    "--pre=",
    "--pre-glob=",
    "--hostname-bin=",
)

_SHELL_META_TOKENS: tuple[str, ...] = ("\x00", "\n", "\r", ";", "|", "&", ">", "<", "`", "$(")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_MAX_ARGV_LEN = 20
_MAX_TOKEN_LEN = 512


def _has_traversal_segment(value: str) -> bool:
    if value == ".." or value.startswith("~"):
        return True
    parts = re.split(r"[/\\:]", value)
    return any(part == ".." for part in parts)


def _looks_absolute_path(value: str) -> bool:
    if not value:
        return False
    if value.startswith(("/", "\\")):
        return True
    return bool(_WIN_DRIVE_RE.match(value))


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _validate_candidate_path(candidate: str, repo_resolved: Path | None) -> str | None:
    if not candidate:
        return None
    if _has_traversal_segment(candidate):
        return f"Path traversal is forbidden in readonly argv: {candidate!r}"
    if _looks_absolute_path(candidate):
        if repo_resolved is None:
            return f"External absolute paths are forbidden in readonly argv: {candidate!r}"
        resolved = Path(candidate).resolve(strict=False)
        if not _is_relative_to(resolved, repo_resolved):
            return f"Absolute path outside registered repo is forbidden: {candidate!r}"
    elif repo_resolved is not None and not candidate.startswith("-"):
        # Check relative path / symlink escape for existing paths or slash-containing tokens
        rel_candidate = candidate.split(":", 1)[-1] if ":" in candidate else candidate
        if rel_candidate and not _has_traversal_segment(rel_candidate):
            joined = repo_resolved / rel_candidate
            if "/" in rel_candidate or "\\" in rel_candidate or joined.exists() or joined.is_symlink():
                resolved = joined.resolve(strict=False)
                if not _is_relative_to(resolved, repo_resolved):
                    return f"Path escapes repository root: {candidate!r}"
    return None


def validate_readonly_argv_syntax(
    argv: Sequence[str],
    *,
    repo_resolved: Path | None = None,
) -> tuple[bool, str | None]:
    """Validate strict allowlist & injection rules for a read-only command argv."""
    if not isinstance(argv, Sequence) or isinstance(argv, (str, bytes)):
        return False, "argv must be a non-empty list of strings"
    if not argv or len(argv) > _MAX_ARGV_LEN:
        return False, f"argv length must be between 1 and {_MAX_ARGV_LEN}"

    for idx, tok in enumerate(argv):
        if not isinstance(tok, str) or len(tok) > _MAX_TOKEN_LEN:
            return False, f"Invalid argv token at index {idx}"
        if any(meta in tok for meta in _SHELL_META_TOKENS):
            return False, f"Disallowed shell/control token in argv[{idx}]: {tok!r}"

    binary = argv[0]
    if binary not in ALLOWED_BINARIES:
        return False, f"Disallowed binary {binary!r}; only {sorted(ALLOWED_BINARIES)} are permitted"

    if binary == "git":
        if len(argv) < 2 or argv[1] not in ALLOWED_GIT_SUBCOMMANDS:
            sub = argv[1] if len(argv) >= 2 else "<missing>"
            return False, f"Disallowed git subcommand {sub!r}; allowed: {sorted(ALLOWED_GIT_SUBCOMMANDS)}"

    for idx, tok in enumerate(argv):
        if idx == 0:
            continue
        low = tok.lower()
        if tok in _EXACT_DANGEROUS_FLAGS or low in _EXACT_DANGEROUS_FLAGS:
            return False, f"Disallowed flag {tok!r}"
        if any(low.startswith(pfx) for pfx in _PREFIX_DANGEROUS_FLAGS):
            return False, f"Disallowed flag {tok!r}"
        if not tok.startswith("--") and (tok.startswith("-c") or tok.startswith("-o")):
            return False, f"Disallowed short flag {tok!r}"

        if tok.startswith("-") and "=" in tok:
            _, flag_val = tok.split("=", 1)
            err = _validate_candidate_path(flag_val, repo_resolved)
            if err is not None:
                return False, err
        else:
            err = _validate_candidate_path(tok, repo_resolved)
            if err is not None:
                return False, err

    return True, None


def _resolve_registered_roots(registered_repos: Mapping[str, str | Path] | Iterable[str | Path]) -> set[Path]:
    values = registered_repos.values() if isinstance(registered_repos, Mapping) else registered_repos
    roots: set[Path] = set()
    for item in values:
        if item:
            try:
                roots.add(Path(item).resolve())
            except OSError:
                continue
    return roots


def validate_readonly_argv(
    repo_path: str | os.PathLike[str],
    argv: Sequence[str],
    *,
    registered_repos: Mapping[str, str | Path] | Iterable[str | Path] | None = None,
) -> tuple[bool, str | None]:
    """Validate repository registration, directory existence, and strict read-only argv."""
    if not repo_path or (isinstance(repo_path, str) and "\x00" in repo_path):
        return False, "Invalid repo_path"
    try:
        repo_resolved = Path(repo_path).resolve()
    except OSError as exc:
        return False, f"Invalid repo_path: {exc}"
    if not repo_resolved.exists() or not repo_resolved.is_dir():
        return False, f"Repository directory does not exist: {repo_resolved}"
    if registered_repos is not None:
        roots = _resolve_registered_roots(registered_repos)
        if repo_resolved not in roots:
            return False, f"Repository is not registered: {repo_resolved}"
    return validate_readonly_argv_syntax(argv, repo_resolved=repo_resolved)


def _decode_and_scrub(raw: bytes | str | None) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = str(raw)
    return redact_source(text)


def _truncate_utf8_bytes(text: str, max_bytes: int) -> tuple[str, bool]:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text, False
    suffix = "\n...[truncated]"
    suffix_bytes = suffix.encode("utf-8")
    if max_bytes > len(suffix_bytes) + 16:
        cut = max_bytes - len(suffix_bytes)
        clipped = encoded[:cut].decode("utf-8", errors="ignore") + suffix
    else:
        clipped = encoded[: max(0, max_bytes)].decode("utf-8", errors="ignore")
    return clipped, True


def run_readonly_command(
    repo_path: str | os.PathLike[str],
    argv: Sequence[str],
    *,
    registered_repos: Mapping[str, str | Path] | Iterable[str | Path] | None = None,
    timeout_seconds: float = 10.0,
    max_output_bytes: int = 32_768,
) -> dict[str, Any]:
    """Execute an allowlisted read-only `git` or `rg` argv directly without a shell."""
    if not repo_path or (isinstance(repo_path, str) and "\x00" in repo_path):
        return {
            "ok": False,
            "exit_code": None,
            "stdout": "",
            "stderr": "Invalid repo_path",
            "truncated": False,
            "error_code": "INVALID_REPO_PATH",
        }
    try:
        repo_resolved = Path(repo_path).resolve()
    except OSError as exc:
        return {
            "ok": False,
            "exit_code": None,
            "stdout": "",
            "stderr": f"Invalid repo_path: {exc}",
            "truncated": False,
            "error_code": "INVALID_REPO_PATH",
        }
    if not repo_resolved.exists() or not repo_resolved.is_dir():
        return {
            "ok": False,
            "exit_code": None,
            "stdout": "",
            "stderr": f"Repository directory does not exist: {repo_resolved}",
            "truncated": False,
            "error_code": "INVALID_REPO_PATH",
        }
    if registered_repos is not None:
        roots = _resolve_registered_roots(registered_repos)
        if repo_resolved not in roots:
            return {
                "ok": False,
                "exit_code": None,
                "stdout": "",
                "stderr": f"Repository is not registered: {repo_resolved}",
                "truncated": False,
                "error_code": "UNREGISTERED_REPO",
            }

    valid, reason = validate_readonly_argv_syntax(argv, repo_resolved=repo_resolved)
    if not valid:
        return {
            "ok": False,
            "exit_code": None,
            "stdout": "",
            "stderr": reason or "Disallowed command argument",
            "truncated": False,
            "error_code": "DISALLOWED_ARGUMENT",
        }

    clamped_timeout = max(0.5, min(30.0, float(timeout_seconds)))
    clamped_output = max(64, min(262_144, int(max_output_bytes)))
    safe_env = dict(os.environ)
    safe_env["GIT_PAGER"] = "cat"
    safe_env["PAGER"] = "cat"
    safe_env["GIT_TERMINAL_PROMPT"] = "0"

    win_extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
    try:
        proc = subprocess.run(
            list(argv),
            cwd=str(repo_resolved),
            shell=False,
            capture_output=True,
            timeout=clamped_timeout,
            env=safe_env,
            **win_extra,
        )
    except subprocess.TimeoutExpired as exc:
        out_s, out_trunc = _truncate_utf8_bytes(_decode_and_scrub(exc.stdout), clamped_output)
        err_body = _decode_and_scrub(exc.stderr)
        timeout_msg = f"Command timed out after {clamped_timeout:.2f}s"
        combined_err = f"{err_body}\n{timeout_msg}".strip() if err_body else timeout_msg
        err_s, err_trunc = _truncate_utf8_bytes(combined_err, clamped_output)
        return {
            "ok": False,
            "exit_code": None,
            "stdout": out_s,
            "stderr": err_s,
            "truncated": out_trunc or err_trunc,
            "error_code": "TIMEOUT",
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "exit_code": None,
            "stdout": "",
            "stderr": f"Command binary not found: {argv[0]}",
            "truncated": False,
            "error_code": "COMMAND_NOT_FOUND",
        }

    out_s, out_trunc = _truncate_utf8_bytes(_decode_and_scrub(proc.stdout), clamped_output)
    err_s, err_trunc = _truncate_utf8_bytes(_decode_and_scrub(proc.stderr), clamped_output)
    rc = int(proc.returncode)
    # Note: ripgrep exits with 1 when no matches found; exit_code carries exact code.
    ok = rc == 0 or (argv[0] == "rg" and rc == 1)
    result: dict[str, Any] = {
        "ok": ok,
        "exit_code": rc,
        "stdout": out_s,
        "stderr": err_s,
        "truncated": out_trunc or err_trunc,
    }
    if not ok:
        result["error_code"] = "COMMAND_FAILED"
    return result


__all__ = [
    "ALLOWED_BINARIES",
    "ALLOWED_GIT_SUBCOMMANDS",
    "run_readonly_command",
    "validate_readonly_argv",
    "validate_readonly_argv_syntax",
]
