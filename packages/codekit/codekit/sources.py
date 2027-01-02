"""Shared CodeSourceProvider protocol, LocalRepoSourceProvider, EphemeralUploadProvider, and path/redaction helpers."""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Protocol, runtime_checkable

from codekit.skeletons import (
    extract_file_skeleton,
    extract_generic_skeleton,
    extract_python_skeleton,
)

MAX_DOWNLOAD_BYTES = 768_000
MAX_TREE_FILES = 4000
MAX_SLICE_LINES = 150
MAX_SLICES_PER_CALL = 12
MAX_SKELETON_PATHS = 20
MAX_FILE_READ_BYTES = 2_000_000

_TEXT_EXTENSIONS = frozenset({
    ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".java",
    ".go", ".rs", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php",
    ".swift", ".kt", ".kts", ".scala", ".sh", ".ps1", ".sql", ".proto",
    ".graphql", ".vue", ".svelte", ".html", ".css", ".scss", ".md", ".rst",
    ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg", ".xml", ".gradle",
})
_SKIP_PARTS = frozenset({
    ".git", ".venv", "venv", "node_modules", "vendor", "dist", "build", ".next",
    "__pycache__", ".idea", ".vscode", ".ssh", ".aws", ".azure", "credentials",
    "secrets", "personal", "attachments", "exports", "backups", "data", "datasets",
    "logs", ".tmp", ".codex", ".agents",
    ".agent-runs", ".worktrees", ".gemini", ".pytest_cache", ".ruff_cache",
    ".mypy_cache", ".turbo", ".cache", ".audit", ".playwright-cli",
    ".playwright-mcp", ".backup-rewrite", "target", "coverage", "htmlcov",
})
_SKIP_NAMES = frozenset({
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock",
    "id_rsa", "id_ed25519", ".npmrc", ".pypirc", ".netrc",
})
_LOCKS = frozenset({
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock",
    "uv.lock", "cargo.lock", "composer.lock", "go.sum",
})
_SECRET_NAME = re.compile(r"(^|[._-])(secrets?|credentials?|tokens?|passwords?)([._-]|$)", re.IGNORECASE)


def is_safe_source_path(path: str) -> bool:
    """Return True if a relative POSIX path is safe, non-secret, and supported text/code."""
    if not isinstance(path, str) or not path or len(path) > 512 or path.endswith("/"):
        return False
    if "\\" in path or any(ord(c) < 32 for c in path) or ":" in path or path.startswith("/"):
        return False
    parts = path.split("/")
    if any(p in ("", ".", "..") or p.casefold() in _SKIP_PARTS or p.casefold().startswith("pytest-of-") for p in parts):
        return False
    name = parts[-1].casefold()
    if name.startswith(".env") or name in _SKIP_NAMES or _SECRET_NAME.search(name):
        return False
    return PurePosixPath(name).suffix in _TEXT_EXTENSIONS or name in {
        "readme", "dockerfile", "makefile", "cmakelists.txt", "containerfile",
    }


def classify_path(path: str, kind: str = "blob", mode: str | None = None) -> tuple[bool, str, str]:
    """Classify a repository entry into (included, category, reason) without leaking secrets."""
    if (
        not isinstance(path, str)
        or not path
        or len(path) > 512
        or path.startswith("/")
        or any(p in ("", ".", "..") for p in path.split("/"))
        or any(c in path for c in "\\:\r\n")
    ):
        return False, "unsafe_path", "路径不合法"
    name = path.rsplit("/", 1)[-1].lower()
    if kind != "blob" or mode == "120000":
        label = "submodule" if kind == "commit" else "directory" if kind == "tree" else "symlink"
        return False, label, "仅处理普通文本文件"
    if name in _LOCKS:
        fake = path.rsplit("/", 1)[0] + "/dependencies.json" if "/" in path else "dependencies.json"
        return (True, "dependency_lock", "依赖版本资料") if is_safe_source_path(fake) else (False, "excluded", "敏感或生成目录")
    if name in ("requirements.txt", "requirements-dev.txt", "go.mod"):
        fake = path.rsplit("/", 1)[0] + "/dependencies.json" if "/" in path else "dependencies.json"
        if is_safe_source_path(fake):
            return True, "dependency_config", "依赖配置"
    if not is_safe_source_path(path):
        return False, "excluded", "敏感、生成、二进制或非支持文本路径"
    category = (
        "documentation" if name.endswith((".md", ".rst")) else
        "test" if "/test" in "/" + path.lower() else
        "configuration" if name.endswith((".json", ".toml", ".yaml", ".yml", ".ini", ".cfg")) else
        "source"
    )
    return True, category, "项目文本资料"


_REDACT_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----",
    re.DOTALL,
)
_REDACT_TOKEN_RE = re.compile(
    r"(?i)\b(?:sk-(?:ant-|proj-|svcacct-|live-|test-)?[a-z0-9_-]{16,}|"
    r"gh[pousr]_[a-z0-9]{16,}|github_pat_[a-z0-9_]{16,}|"
    r"AKIA[A-Z0-9]{16}|AIza[0-9A-Za-z_-]{20,}|LTAI[0-9A-Za-z]{12,24}|"
    r"cp_dev_live_[A-Za-z0-9_-]{16,})\b"
)
_REDACT_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]{10,}\.[A-Za-z0-9._-]{10,}\b")
_REDACT_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{16,}")
_REDACT_URL_CRED_RE = re.compile(r"""(?i)([a-z][a-z0-9+.-]*://)[^\s/'"]+:[^\s/@'"]+@""")
_REDACT_ASSIGN_HINT_RE = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?key|client[_-]?secret|secret[_-]?key|password|passwd|token|authorization)"
)
_REDACT_ASSIGN_RE = re.compile(
    r"""(?im)((?:["'][\w-]{0,64}|(?<![\w-])[\w-]{0,64})(?:api[_-]?key|access[_-]?key|client[_-]?secret|secret[_-]?key|password|passwd|token|authorization)[\w-]{0,64}["']?[ \t]*(?::[^=\n]{0,30})?[ \t]*=\s*)([^\n]+)"""
)
_REDACT_YAML_MULTILINE_COLON_RE = re.compile(
    r"""(?im)(^[ \t]*["']?[\w-]{0,64}(?:api[_-]?key|access[_-]?key|client[_-]?secret|secret[_-]?key|password|passwd|token|authorization)[\w-]{0,64}["']?[ \t]*:[ \t]*\r?\n[ \t]+)([^\r\n]+)"""
)
_REDACT_INLINE_COLON_RE = re.compile(
    r"""(?im)((?:["'][\w-]{0,64}|(?<![\w.-])[\w-]{0,64})(?:api[_-]?key|access[_-]?key|client[_-]?secret|secret[_-]?key|password|passwd|token|authorization)[\w-]{0,64}["']?[ \t]*:[ \t]*)([^\s\n][^\n]*)"""
)
_NON_SECRET_TOKEN_KEY_RE = re.compile(
    r"""(?i)^["'\s]*(?:(?:default_outer_|outer_|subagent_|per_call_|daily_|monthly_|round_|turn_|base_|raw_|max_|min_|total_|prompt_|input_|output_|completion_|cached_|cache_|budget_|used_|remaining_|estimated_|target_|effective_|context_|window_|chunk_)+tokens(?:_(?:used|limit|cap|budget|count|delta|fuse|rate|ratio|reserve|headroom|allowance|margin|per_turn|per_call|saved|savings|created|creation))?|tokens_(?:used|limit|cap|budget|count|delta|fuse|rate|ratio|reserve|headroom|allowance|margin|per_turn|per_call|saved|savings)|(?:[a-z0-9_-]{1,32}_)?token_(?:budget|count|counts|limit|limits|cap|caps|delta|deltas|fuse|rate|only|bucket|buckets|window|usage|cost|price|pricing|per|length|len|size|estimator|counter|threshold|ratio|reserve|headroom|allowance|margin)|fencing_token|tokenizer(?:_[a-z0-9_-]{1,32})?)["'\s]*$"""
)
_HARD_SECRET_KEY_RE = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?key|client[_-]?secret|secret[_-]?key|private[_-]?key|password|passwd|authorization|secret|auth|access|refresh|bearer|session|github|gitlab|gitee|pat|oauth|jwt|csrf|xsrf|api|login|signing|webhook|verify|reset|invite|cookie|cred|key|pass)"
)
_TYPE_ANNOTATION_VAL_RE = re.compile(
    r"""^(?:int|str|float|bool|bytes|Any|None|Optional|Union|Sequence|Mapping|Literal|Callable|list|dict|tuple|set|number|string|boolean|unknown|never|object|void)\b""",
)
_FUNC_SIG_TAIL_RE = re.compile(r"""\)\s*(?:->\s*[^:\n]+)?:\s*$""")


def _is_non_secret_token_identifier(raw_key: str) -> bool:
    key = raw_key.strip().strip("\"'")
    return bool(key) and not _HARD_SECRET_KEY_RE.search(key) and bool(_NON_SECRET_TOKEN_KEY_RE.match(key))


def _redact_assign(match: re.Match[str]) -> str:
    prefix, rhs = match.group(1), match.group(2)
    lhs = prefix.split("=", 1)[0].split(":", 1)[0].strip()
    if _is_non_secret_token_identifier(lhs):
        return prefix + _REDACT_ASSIGN_RE.sub(_redact_assign, rhs)
    return prefix + '"[REDACTED]"'


def _redact_yaml_multiline(match: re.Match[str]) -> str:
    prefix = match.group(1)
    lhs = prefix.split(":", 1)[0].strip()
    return match.group(0) if _is_non_secret_token_identifier(lhs) else prefix + '"[REDACTED]"'


def _redact_inline_colon(match: re.Match[str]) -> str:
    prefix, val = match.group(1), match.group(2)
    key_part = prefix.split(":", 1)[0].strip()
    is_quoted = len(key_part) >= 2 and key_part[0] in ("'", '"') and key_part[-1] == key_part[0]
    if val.strip() == '"[REDACTED]"':
        return match.group(0)
    if _is_non_secret_token_identifier(key_part) or (
        not is_quoted and (_TYPE_ANNOTATION_VAL_RE.match(val) or _FUNC_SIG_TAIL_RE.search(val))
    ):
        return prefix + _REDACT_INLINE_COLON_RE.sub(_redact_inline_colon, val)
    return prefix + '"[REDACTED]"'


def _redacted_lines(match: re.Match[str]) -> str:
    return "[REDACTED]" + "\n" * match.group(0).count("\n")


def redact_source(text: str) -> str:
    """Best-effort credential filtering that preserves source line numbering."""
    if not text:
        return text
    if "PRIVATE KEY-----" in text:
        text = _REDACT_PRIVATE_KEY_RE.sub(_redacted_lines, text)
    text = _REDACT_TOKEN_RE.sub("[REDACTED]", text)
    if "eyJ" in text:
        text = _REDACT_JWT_RE.sub("[REDACTED]", text)
    if "bearer" in text.lower():
        text = _REDACT_BEARER_RE.sub("Bearer [REDACTED]", text)
    if "://" in text and "@" in text:
        text = _REDACT_URL_CRED_RE.sub(r"\1[REDACTED]@", text)
    if _REDACT_ASSIGN_HINT_RE.search(text):
        text = _REDACT_ASSIGN_RE.sub(_redact_assign, text)
        text = _REDACT_YAML_MULTILINE_COLON_RE.sub(_redact_yaml_multiline, text)
        text = _REDACT_INLINE_COLON_RE.sub(_redact_inline_colon, text)
    return text


def redact_value(value: Any) -> Any:
    """Sanitize string/list/dict values without running source regexes over JSON syntax."""
    if isinstance(value, str):
        return redact_source(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, dict):
        return {
            key: (
                "[REDACTED]"
                if _REDACT_ASSIGN_HINT_RE.search(str(key)) and not _is_non_secret_token_identifier(str(key))
                else redact_value(item)
            )
            for key, item in value.items()
        }
    return value


def visible_nuls(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Escape sparse actual NULs with a reversible coordinate map after redaction."""
    rendered: list[str] = []
    normalizations: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(keepends=True), 1):
        parts: list[str] = []
        display_column = 1
        for source_column, char in enumerate(line, 1):
            replacement = "\\u0000" if char == "\x00" else char
            if char == "\x00":
                normalizations.append({
                    "kind": "visible_control_escape",
                    "codepoint": "U+0000",
                    "line": line_number,
                    "source_column": source_column,
                    "display_column": display_column,
                    "replacement": replacement,
                })
            parts.append(replacement)
            display_column += len(replacement)
        rendered.append("".join(parts))
    return "".join(rendered), normalizations


@runtime_checkable
class CodeSourceProvider(Protocol):
    """Unified 4-primitive read-only source access contract."""

    def list_tree(
        self,
        *,
        path: str = "",
        max_depth: int = 3,
        limit: int = 200,
    ) -> dict[str, Any]: ...

    def read_skeletons(self, *, paths: Sequence[str] = ()) -> dict[str, Any]: ...

    def read_slices(self, *, slices: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]: ...

    def search_text(
        self,
        *,
        query: str,
        path_prefix: str = "",
        limit: int = 30,
    ) -> dict[str, Any]: ...


def _normalize_rel_path(raw: str) -> str:
    norm = str(raw or "").replace("\\", "/").strip().lstrip("/")
    if not norm or ".." in norm.split("/") or not is_safe_source_path(norm):
        raise ValueError(f"不安全或受限制的代码路径：{raw!r}")
    return norm


def within_prefix(path: str, prefix: str) -> bool:
    """A selector is an exact file or directory, never a partial sibling name."""
    root = prefix.rstrip("/")
    return not root or path == root or path.startswith(root + "/")


def _normalize_prefix(prefix: str) -> str:
    clean = str(prefix or "").replace("\\", "/").strip().lstrip("/")
    if clean and (".." in clean.split("/") or not is_safe_source_path(clean.rstrip("/") + "/a.py")):
        raise ValueError(f"不安全路径前缀：{prefix!r}")
    return clean


def _validate_slice_specs(slices: Sequence[Mapping[str, Any]]) -> list[tuple[str, int, int]]:
    validated: list[tuple[str, int, int]] = []
    for sl in list(slices)[:MAX_SLICES_PER_CALL]:
        p = _normalize_rel_path(str(sl.get("path") or ""))
        s_ln = max(1, int(sl.get("start_line") or 1))
        e_ln = max(s_ln, int(sl.get("end_line") or (s_ln + 79)))
        if e_ln - s_ln > MAX_SLICE_LINES:
            raise ValueError(f"单次代码片段读取上限为 {MAX_SLICE_LINES} 行。")
        validated.append((p, s_ln, e_ln))
    return validated


def _skeletons_from_reader(paths: Sequence[str], reader: Any) -> list[dict[str, Any]]:
    skeletons: list[dict[str, Any]] = []
    for raw in list(paths)[:MAX_SKELETON_PATHS]:
        norm = _normalize_rel_path(raw)
        text = reader(norm)
        if text is None:
            continue
        lines = text.splitlines()
        syms = extract_file_skeleton(text, norm, redact_fn=redact_source)
        skeletons.append({"path": norm, "total_lines": len(lines), "symbols": syms})
    return skeletons


def _slices_from_reader(
    validated: list[tuple[str, int, int]],
    reader: Any,
    *,
    allow_excerpts: bool = True,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p, s_ln, e_ln in validated:
        text = reader(p)
        if text is None:
            out.append({"path": p, "found": False, "content": ""})
            continue
        lines = redact_source(text).splitlines()
        total = len(lines)
        end_c = min(e_ln, total)
        if allow_excerpts:
            chunk = [f"{ln}: {lines[ln - 1]}" for ln in range(s_ln, end_c + 1)] if s_ln <= total else []
            content = "\n".join(chunk)
        else:
            content = ""
        out.append({
            "path": p,
            "found": True,
            "start_line": s_ln,
            "end_line": end_c,
            "total_lines": total,
            "excerpt_omitted": not allow_excerpts,
            "content": content,
        })
    return out


class LocalRepoSourceProvider:
    """Safe read-only CodeSourceProvider over a local repository directory."""

    def __init__(self, root: Path | str, *, allow_excerpts: bool = True) -> None:
        self.root = Path(root).resolve()
        self.allow_excerpts = allow_excerpts

    def _safe_file(self, rel_posix: str) -> Path | None:
        norm = _normalize_rel_path(rel_posix)
        candidate = self.root.joinpath(*norm.split("/"))
        if candidate.is_symlink():
            return None
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            return None
        if not resolved.is_file() or not resolved.is_relative_to(self.root):
            return None
        return resolved

    def _read_text(
        self,
        rel_posix: str,
        *,
        inspect_source: Callable[[str, str, int, int], None] | None = None,
        redact: bool = True,
    ) -> str | None:
        fpath = self._safe_file(rel_posix)
        if fpath is None:
            return None
        try:
            if fpath.stat().st_size > MAX_FILE_READ_BYTES:
                return None
            raw = fpath.read_bytes()
        except OSError:
            return None
        if b"\x00" in raw:
            return None
        try:
            source = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
        if inspect_source is not None:
            inspect_source(rel_posix, source, 1, source.count("\n") + 1)
        return redact_source(source) if redact else source

    def _iter_safe_paths(self, prefix: str = "", max_depth: int = 8) -> list[tuple[str, int]]:
        from codekit.fast_repo import list_repo_safe_files

        entries, _ = list_repo_safe_files(
            self.root,
            path_prefix=prefix,
            max_depth=max_depth,
            max_files=MAX_TREE_FILES,
        )
        return [(rel, sz) for rel, _path, sz in entries]

    def list_tree(
        self,
        *,
        path: str = "",
        max_depth: int = 3,
        limit: int = 200,
    ) -> dict[str, Any]:
        prefix = _normalize_prefix(path)
        cap = max(1, min(int(limit), 500))
        depth_cap = max(1, min(int(max_depth), 12))
        entries = self._iter_safe_paths(prefix=prefix, max_depth=depth_cap)
        return {
            "ok": True,
            "total": len(entries),
            "truncated": len(entries) > cap,
            "entries": [{"path": p, "size": sz} for p, sz in entries[:cap]],
        }

    def read_skeletons(
        self, *, paths: Sequence[str] = (),
        inspect_source: Callable[[str, str, int, int], None] | None = None,
    ) -> dict[str, Any]:
        # Parse raw source in-memory so `redact_source` never injects SyntaxError into Python AST;
        # every emitted outline signature is still redacted via `redact_fn=redact_source`.
        def read_raw(path: str) -> str | None:
            return self._read_text(path, inspect_source=inspect_source, redact=False)

        return {"ok": True, "skeletons": _skeletons_from_reader(paths, read_raw)}

    def read_slices(self, *, slices: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
        validated = _validate_slice_specs(slices)
        return {
            "ok": True,
            "slices": _slices_from_reader(validated, self._read_text, allow_excerpts=self.allow_excerpts),
        }

    def search_text(
        self,
        *,
        query: str,
        path_prefix: str = "",
        limit: int = 30,
        allowed: Callable[[Path], bool] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            raise ValueError("search_text 需要非空 query。")
        prefix, cap = _normalize_prefix(path_prefix), max(1, min(int(limit), 100))
        from codekit.fast_repo import DEFAULT_TOOL_TIMEOUT_S, fast_grep_repo

        eff_timeout = DEFAULT_TOOL_TIMEOUT_S if timeout is None else max(0.05, min(DEFAULT_TOOL_TIMEOUT_S, float(timeout)))
        res = fast_grep_repo(self.root, q, path_prefix=prefix, is_regex=False, limit=cap, timeout=eff_timeout, allowed=allowed)
        if not res.get("ok", True):
            return {"ok": False, "error_code": res.get("error_code"), "message": res.get("message"), "matches": []}
        matches = [
            {"path": str(item.get("path") or ""), "line": int(item.get("line") or 1), "excerpt": str(item.get("snippet") or "")[:240] if self.allow_excerpts else ""}
            for item in (res.get("matches") or ())
            if item.get("path")
        ]
        return {"ok": True, "matches": matches}


class EphemeralUploadProvider:
    """In-memory CodeSourceProvider for RAM-only small ZIP/file uploads (zero disk writes)."""

    def __init__(self, files: Mapping[str, str], *, allow_excerpts: bool = True) -> None:
        self.allow_excerpts = allow_excerpts
        clean: dict[str, str] = {}
        for raw_path, content in files.items():
            if not isinstance(content, str) or "\x00" in content:
                continue
            norm = str(raw_path or "").replace("\\", "/").strip().lstrip("/")
            if is_safe_source_path(norm):
                clean[norm] = redact_source(content)
        self._files = clean

    def list_tree(
        self,
        *,
        path: str = "",
        max_depth: int = 3,
        limit: int = 200,
    ) -> dict[str, Any]:
        del max_depth
        prefix = _normalize_prefix(path)
        cap = max(1, min(int(limit), 500))
        paths = [p for p in sorted(self._files) if within_prefix(p, prefix)]
        return {
            "ok": True,
            "total": len(paths),
            "truncated": len(paths) > cap,
            "entries": [{"path": p, "size": len(self._files[p].encode("utf-8"))} for p in paths[:cap]],
        }

    def read_skeletons(self, *, paths: Sequence[str] = ()) -> dict[str, Any]:
        return {"ok": True, "skeletons": _skeletons_from_reader(paths, self._files.get)}

    def read_slices(self, *, slices: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
        validated = _validate_slice_specs(slices)
        return {
            "ok": True,
            "slices": _slices_from_reader(validated, self._files.get, allow_excerpts=self.allow_excerpts),
        }

    def search_text(
        self,
        *,
        query: str,
        path_prefix: str = "",
        limit: int = 30,
    ) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            raise ValueError("search_text 需要非空 query。")
        prefix = _normalize_prefix(path_prefix)
        cap = max(1, min(int(limit), 100))
        q_low = q.lower()
        matches: list[dict[str, Any]] = []
        for rel in sorted(self._files):
            if not within_prefix(rel, prefix):
                continue
            for idx, line in enumerate(self._files[rel].splitlines(), start=1):
                if q_low in line.lower():
                    matches.append({
                        "path": rel,
                        "line": idx,
                        "excerpt": line[:240] if self.allow_excerpts else "",
                    })
                    if len(matches) >= cap:
                        return {"ok": True, "matches": matches}
        return {"ok": True, "matches": matches}


__all__ = [
    "MAX_DOWNLOAD_BYTES",
    "MAX_FILE_READ_BYTES",
    "MAX_SKELETON_PATHS",
    "MAX_SLICES_PER_CALL",
    "MAX_SLICE_LINES",
    "MAX_TREE_FILES",
    "CodeSourceProvider",
    "EphemeralUploadProvider",
    "LocalRepoSourceProvider",
    "classify_path",
    "extract_file_skeleton",
    "extract_generic_skeleton",
    "extract_python_skeleton",
    "is_safe_source_path",
    "redact_source",
    "redact_value",
    "visible_nuls",
    "within_prefix",
]
