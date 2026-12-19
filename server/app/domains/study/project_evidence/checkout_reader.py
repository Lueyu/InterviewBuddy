"""工作空间本地仓库检出目录安全无符号链接读取与行级密钥脱敏。"""
from __future__ import annotations

import sys

import hashlib
import json
import os
import re
import stat
from collections import deque
from contextlib import contextmanager
from pathlib import Path


from app.config import get_settings
from app.domains.project.sources import is_safe_source_path, redact_source


def _pkg():
    return sys.modules[__package__]

MAX_ENTRIES = 8000
MAX_FILE_BYTES = 192_000
MAX_TOTAL_BYTES = 12_000_000
MAX_SCAN_BYTES = 24_000_000
MAX_CANDIDATE_FILES = 100
MAX_EXCERPTS = 8
MAX_EXCERPT_BYTES = 2400
MAX_SNAPSHOT_RECORDS = 1000
MAX_SNAPSHOT_FILES = 256
_DEFINITION = re.compile(
    r"^\s*(?:(?:(?:export|default|public|private|static|pub|async)\s+)*"
    r"(?:def|class|function|fn|func|struct|interface|type|const)\s+)([a-zA-Z_]\w*)"
)
_CALL = re.compile(r"\b([a-zA-Z_]\w*)\s*\(")
_TEST = re.compile(r"(^|[/_.-])(?:tests?|specs?|__tests__)(?=[/_.-]|$)", re.I)
_REVISION = re.compile(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}")
_SENSITIVE_PART = re.compile(r"(^|[._-])(secrets?|credentials?|tokens?|passwords?|private[._-]?keys?)([._-]|$)", re.I)
_EXTRA_SECRET = re.compile(
    r"(?i)\b(?:Bearer\s+[a-z0-9._~+/=-]{12,}|xox[baprs]-[a-z0-9-]{10,}|"
    r"eyJ[a-z0-9_-]+\.eyJ[a-z0-9_-]+\.[a-z0-9_-]+)\b"
)
# A superset of the input markers used by redact_source and _EXTRA_SECRET.
_SECRET_HINT = re.compile(
    r"://|-----BEGIN|api[_-]?key|access[_-]?key|client[_-]?secret|secret[_-]?key|"
    r"password|passwd|token|authorization|sk-|gh[pousr]_|github_pat_|akia|bearer\s|xox[baprs]-|eyj", re.I
)
_LONG_TOKEN = re.compile(r"[\w-]{256,}")
_BINARY_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MULTILINE_CREDENTIAL = re.compile(
    r"""(?:api[_-]?key|access[_-]?key|client[_-]?secret|secret[_-]?key|password|passwd|token|authorization)"""
    r"""[\w-]*["']?[^\S\n]*(?::[^=\n]{0,30})?[:=]\s*(?:[\[({][^\S\n]*(?:#[^\n]*)?\n|["']{3})""",
    re.I,
)


def _redact(text):
    return _EXTRA_SECRET.sub("[REDACTED]", redact_source(text))


def _source_lines(text, limits):
    if _BINARY_CONTROL.search(text) or "-----BEGIN" in text:
        limits.add("存在二进制或敏感源码")
        return []
    # Keep physical line positions even when a minified or oversized line is omitted.
    lines = text.splitlines()
    max_excerpt_bytes = _pkg().MAX_EXCERPT_BYTES
    kept = [line if len(line.encode("utf-8")) < max_excerpt_bytes else "" for line in lines]
    oversized = kept != lines
    if oversized:
        limits.add("省略超长源码行")
    if _SECRET_HINT.search(text):
        # Redact across physical lines. Omitting a long assignment key first
        # could leave its value exposed on a following line.
        joined = "\n".join(kept)
        if oversized or _LONG_TOKEN.search(text) or _MULTILINE_CREDENTIAL.search(joined):
            limits.add("存在无法安全脱敏的源码")
            return []
        return _redact(joined).split("\n")
    return kept


def _source(kind, identifier, label, text, provenance, *, revision=None, path=None,
            line_start=None, line_end=None, symbol=None):
    return dict(kind=kind, id=identifier, label=label, text=text, provenance=provenance,
                revision=revision, path=path, line_start=line_start, line_end=line_end, symbol=symbol)


def _gap(project_id, key, text, revision=None):
    return _source("scope_gap", f"P{project_id}:{key}", "Project evidence scope", text,
                   "scope_limitation", revision=revision)


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _allowed_path(path):
    return is_safe_source_path(path) and not any(
        part.startswith((".", "pytest-of-", "pytest-")) or part in {"output", "coverage", "acceptance"}
        or part.endswith((" ", "."))
        for part in path.casefold().split("/")
    ) and _redact(path) == path and not any(
        part.startswith(".env") or _SENSITIVE_PART.search(part) for part in path.casefold().split("/")
    )


def _checkout(workspace_id, project_id):
    try:
        raw_config = os.environ.get("STUDY_PROJECT_ROOTS")
        roots = json.loads(raw_config) if raw_config is not None else get_settings().study_project_roots
        raw = roots.get(f"{workspace_id}:{project_id}") if isinstance(roots, dict) else None
        if not isinstance(raw, str) or not raw or raw.startswith(("//", "\\\\")):
            return None
        root = Path(raw)
        if (not root.is_absolute() or ".." in root.parts or root == root.parent
                or any(":" in part for part in root.parts[1:])):
            return None
        if os.name == "nt":
            from ctypes import windll

            if windll.kernel32.GetDriveTypeW(str(root.anchor)) not in (2, 3, 6):
                return None
        for part in (*reversed(root.parents), root):
            info = part.lstat()
            if _linked(info) or not stat.S_ISDIR(info.st_mode):
                return None
        return root
    except (OSError, ValueError, RecursionError):
        return None


@contextmanager
def _open_directory(path):
    if os.name == "nt":
        if any(_linked(parent.lstat()) for parent in (path, *path.parents)):
            raise OSError("linked checkout directory")
        yield path
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            next_descriptor = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        yield descriptor
    finally:
        os.close(descriptor)


def _windows_file_matches(stream, path):
    from ctypes import create_unicode_buffer, windll
    from ctypes.wintypes import HANDLE
    from msvcrt import get_osfhandle

    buffer = create_unicode_buffer(32768)
    count = windll.kernel32.GetFinalPathNameByHandleW(
        HANDLE(get_osfhandle(stream.fileno())), buffer, len(buffer), 0,
    )
    return 0 < count < len(buffer) and Path(buffer.value.removeprefix("\\\\?\\")) == path


def _read_file(path, directory_handle, info, limit):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    descriptor = (os.open(path, flags) if os.name == "nt"
                  else os.open(path.name, flags, dir_fd=directory_handle))
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or not os.path.samestat(info, opened)):
            return None
        if os.name == "nt" and not _windows_file_matches(stream, path):
            return None
        raw = stream.read(limit + 1)
        ended = os.fstat(stream.fileno())
    if len(raw) > limit or (opened.st_size, opened.st_mtime_ns) != (ended.st_size, ended.st_mtime_ns):
        return None
    return raw


def _read_checkout(root, search, hints):
    # Enumerate paths, prefilter by bounded content scan, then retain top matching files.
    files, candidates, limitations = {}, [], set()
    entries = 0
    max_entries = _pkg().MAX_ENTRIES
    pending = deque([root])
    while pending and entries < max_entries:
        directory = pending.popleft()
        try:
            with _open_directory(directory) as handle, os.scandir(handle) as children:
                for child in children:
                    entries += 1
                    if entries >= max_entries:
                        limitations.add("directory entry limit")
                        break
                    path = directory / child.name
                    relative = path.relative_to(root).as_posix()
                    if not (_allowed_path(relative) or _allowed_path(relative + "/source.py")):
                        continue
                    info = child.stat(follow_symlinks=False)
                    if _linked(info):
                        limitations.add("linked paths")
                    elif stat.S_ISDIR(info.st_mode):
                        pending.append(path)
                    elif (_allowed_path(relative) and stat.S_ISREG(info.st_mode)
                          and (not search.paths or search.named_path(relative))):
                        candidates.append((-search.path_rank(relative), relative not in hints, relative, path))
        except OSError:
            limitations.add("unreadable checkout entries")
    candidates.sort()
    if pending:
        limitations.add("directory entry limit")

    matched_files = []
    scanned_bytes = 0
    max_scan_bytes = _pkg().MAX_SCAN_BYTES
    max_candidate_files = _pkg().MAX_CANDIDATE_FILES
    for neg_path_rank, not_hint, relative, path in candidates:
        if scanned_bytes >= max_scan_bytes:
            limitations.add("scan byte budget reached")
            break
        try:
            info = path.lstat()
            limit = min(_pkg().MAX_FILE_BYTES, max_scan_bytes - scanned_bytes)
            if _linked(info) or info.st_size > limit or info.st_nlink != 1:
                limitations.add("oversized or linked files")
                continue
            with _open_directory(path.parent) as handle:
                raw = _read_file(path, handle, info, limit)
            if raw is None:
                limitations.add("unreadable or changing files")
                continue
            scanned_bytes += len(raw)
            value = raw.decode("utf-8")
            named = search.named_path(relative)
            if not named and not search.might_match(value):
                continue
            lines = _source_lines(value, limitations)
            if not lines:
                continue
            max_line_score = max((search.score(line) for line in lines), default=0)
            if not max_line_score and not named:
                continue
            matched_files.append((
                neg_path_rank * 10 - max_line_score,
                not_hint,
                relative,
                len(raw),
                f"sha256:{hashlib.sha256(raw).hexdigest()}",
                lines,
            ))
        except (OSError, UnicodeError):
            limitations.add("unreadable source files")

    matched_files.sort(key=lambda item: item[:3])
    if len(matched_files) > max_candidate_files:
        limitations.add("file shortlist limited to 100 paths")
    total = 0
    for _, _, relative, raw_len, digest, lines in matched_files[:max_candidate_files]:
        if total + raw_len > _pkg().MAX_TOTAL_BYTES:
            limitations.add("retained source byte limit")
            continue
        total += raw_len
        files[relative] = (digest, lines)
    return files, limitations

