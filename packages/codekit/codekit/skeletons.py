"""Language-aware zero-index code outline extraction for Python, TypeScript/JS, Go, Rust & generic languages."""
from __future__ import annotations

import ast
import re
from collections.abc import Callable, Sequence
from pathlib import PurePosixPath
from typing import Any

from codekit.ts_skeletons import extract_treesitter_skeleton, tree_sitter_languages_available

MAX_SKELETON_SYMBOLS = 120

_GO_METHOD_RE = re.compile(
    r"^\s*func\s*\(\s*(?:[A-Za-z_]\w*\s+)?\*?([A-Za-z_]\w*)(?:\[[^\]]+\])?\s*\)\s*([A-Za-z_]\w*)\s*(?:\[[^\]]+\])?\s*\("
)
_GO_FUNC_RE = re.compile(r"^\s*func\s+([A-Za-z_]\w*)\s*(?:\[[^\]]+\])?\s*\(")
_GO_TYPE_RE = re.compile(r"^\s*type\s+([A-Za-z_]\w*)(?:\[[^\]]+\])?\s+(struct|interface|\S+)")

_RUST_ITEM_RE = re.compile(
    r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?"
    r"(?:(?:default|const|async|unsafe)\s+)*"
    r"(?:extern\s+(?:\"[^\"]*\"\s+)?)?"
    r"(fn|struct|enum|trait|type|mod)\s+([A-Za-z_]\w*)"
)
_RUST_IMPL_RE = re.compile(
    r"^\s*(?:unsafe\s+)?impl(?:<[^>]+>)?\s+"
    r"([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*(?:<[^>]+>)?(?:\s+for\s+[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*(?:<[^>]+>)?)?)\s*(?:where\b|\{|$)"
)
_RUST_MACRO_RE = re.compile(r"^\s*macro_rules!\s+([A-Za-z_]\w*)")

_TS_DECL_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
    r"(function|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)"
)
_TS_CONST_FN_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*"
    r"(?:(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=>|"
    r"(?:async\s+)?function\b|"
    r"(?:React\.)?(?:memo|forwardRef|createContext|lazy)\s*\()"
)
_TS_METHOD_RE = re.compile(
    r"^[ \t]+(?:(?:public|private|protected|readonly|static|override|async|get|set)\s+)*"
    r"([A-Za-z_$][\w$]*)\s*(?:<[^>]+>)?\s*\([^)]*\)\s*(?::\s*[^={\n]+)?\s*\{"
)
_TS_CONTROL_KW = frozenset({
    "if", "else", "for", "while", "switch", "catch", "try", "finally", "return",
    "new", "throw", "typeof", "await", "yield", "do", "case", "default", "with", "function",
})

_GENERIC_SYM_RE = re.compile(
    r"^\s*(?:(?:export|default|public|private|protected|static|final|abstract|override|pub|async|const|unsafe)\s+)*"
    r"(?:def|class|function|fn|func|struct|interface|type|enum|trait|record|protocol)\s+([A-Za-z_]\w*)"
)


def _redact_text(val: str, redact_fn: Callable[[str], str] | None) -> str:
    return redact_fn(val) if redact_fn is not None else val


def _clean_sig(line: str, redact_fn: Callable[[str], str] | None) -> str:
    raw = line.strip()
    return (_redact_text(raw, redact_fn))[:140]


def extract_python_skeleton(
    text: str,
    *,
    max_symbols: int = MAX_SKELETON_SYMBOLS,
    redact_fn: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """Extract top-level classes and functions via Python AST with regex fallback on SyntaxError."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return extract_generic_skeleton(
            text.splitlines(), path="fallback.py", max_symbols=max_symbols, redact_fn=redact_fn
        )
    items: list[dict[str, Any]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [_redact_text(a.arg, redact_fn) for a in node.args.args[:6]]
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            safe_name = _redact_text(node.name, redact_fn)
            items.append({
                "kind": "function",
                "name": safe_name,
                "line": node.lineno,
                "end_line": getattr(node, "end_lineno", node.lineno),
                "signature": _redact_text(f"{prefix} {safe_name}({', '.join(args)})", redact_fn)[:140],
            })
        elif isinstance(node, ast.ClassDef):
            methods = [
                _redact_text(n.name, redact_fn)
                for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            ][:16]
            items.append({
                "kind": "class",
                "name": _redact_text(node.name, redact_fn),
                "line": node.lineno,
                "end_line": getattr(node, "end_lineno", node.lineno),
                "methods": methods,
            })
        if len(items) >= max_symbols:
            break
    return items[:max_symbols]


def _extract_go_skeleton(
    lines: Sequence[str], *, max_symbols: int, redact_fn: Callable[[str], str] | None
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for idx, line in enumerate(lines, start=1):
        m = _GO_METHOD_RE.match(line)
        if m:
            recv, name = _redact_text(m.group(1), redact_fn), _redact_text(m.group(2), redact_fn)
            items.append({
                "kind": "method",
                "name": name,
                "receiver": recv,
                "line": idx,
                "signature": _clean_sig(line, redact_fn),
            })
        elif m := _GO_FUNC_RE.match(line):
            items.append({
                "kind": "function",
                "name": _redact_text(m.group(1), redact_fn),
                "line": idx,
                "signature": _clean_sig(line, redact_fn),
            })
        elif m := _GO_TYPE_RE.match(line):
            raw_kind = m.group(2)
            kind = raw_kind if raw_kind in ("struct", "interface") else "type"
            items.append({
                "kind": kind,
                "name": _redact_text(m.group(1), redact_fn),
                "line": idx,
                "signature": _clean_sig(line, redact_fn),
            })
        if len(items) >= max_symbols:
            break
    return items


def _extract_rust_skeleton(
    lines: Sequence[str], *, max_symbols: int, redact_fn: Callable[[str], str] | None
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for idx, line in enumerate(lines, start=1):
        m = _RUST_ITEM_RE.match(line)
        if m:
            kind_tok, name = m.group(1), _redact_text(m.group(2), redact_fn)
            kind = "function" if kind_tok == "fn" else kind_tok
            items.append({
                "kind": kind,
                "name": name,
                "line": idx,
                "signature": _clean_sig(line, redact_fn),
            })
        elif m := _RUST_IMPL_RE.match(line):
            target = _redact_text(re.sub(r"\s+", " ", m.group(1)).strip(), redact_fn)
            items.append({
                "kind": "impl",
                "name": target,
                "line": idx,
                "signature": _clean_sig(line, redact_fn),
            })
        elif m := _RUST_MACRO_RE.match(line):
            items.append({
                "kind": "macro",
                "name": _redact_text(m.group(1), redact_fn),
                "line": idx,
                "signature": _clean_sig(line, redact_fn),
            })
        if len(items) >= max_symbols:
            break
    return items


def _extract_ts_js_skeleton(
    lines: Sequence[str], *, max_symbols: int, redact_fn: Callable[[str], str] | None
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    class_brace_depth = 0
    awaiting_class_brace = False
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith(("//", "*", "/*")):
            continue
        m = _TS_DECL_RE.match(line)
        if m:
            kind, name = m.group(1), _redact_text(m.group(2), redact_fn)
            items.append({
                "kind": kind,
                "name": name,
                "line": idx,
                "signature": _clean_sig(line, redact_fn),
            })
            if kind == "class":
                opens = stripped.count("{")
                closes = stripped.count("}")
                if opens > 0:
                    class_brace_depth = max(0, opens - closes)
                    awaiting_class_brace = False
                else:
                    class_brace_depth = 0
                    awaiting_class_brace = True
        elif m := _TS_CONST_FN_RE.match(line):
            items.append({
                "kind": "function",
                "name": _redact_text(m.group(1), redact_fn),
                "line": idx,
                "signature": _clean_sig(line, redact_fn),
            })
        elif class_brace_depth == 1 and (m := _TS_METHOD_RE.match(line)):
            raw_name = m.group(1)
            if raw_name not in _TS_CONTROL_KW:
                items.append({
                    "kind": "method",
                    "name": _redact_text(raw_name, redact_fn),
                    "line": idx,
                    "signature": _clean_sig(line, redact_fn),
                })
            class_brace_depth = max(0, class_brace_depth + stripped.count("{") - stripped.count("}"))
        elif awaiting_class_brace:
            opens = stripped.count("{")
            if opens > 0:
                class_brace_depth = max(0, opens - stripped.count("}"))
                awaiting_class_brace = False
        elif class_brace_depth > 0:
            class_brace_depth = max(0, class_brace_depth + stripped.count("{") - stripped.count("}"))
        if len(items) >= max_symbols:
            break
    return items


def _extract_regex_skeleton(
    lines: Sequence[str],
    *,
    path: str = "",
    max_symbols: int = MAX_SKELETON_SYMBOLS,
    redact_fn: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    suf = PurePosixPath(path).suffix.lower() if path else ""
    if suf == ".go":
        return _extract_go_skeleton(lines, max_symbols=max_symbols, redact_fn=redact_fn)
    if suf == ".rs":
        return _extract_rust_skeleton(lines, max_symbols=max_symbols, redact_fn=redact_fn)
    if suf in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        return _extract_ts_js_skeleton(lines, max_symbols=max_symbols, redact_fn=redact_fn)

    items: list[dict[str, Any]] = []
    for idx, line in enumerate(lines, start=1):
        m = _GENERIC_SYM_RE.match(line)
        if m:
            items.append({
                "kind": "symbol",
                "name": _redact_text(m.group(1), redact_fn),
                "line": idx,
                "signature": _clean_sig(line, redact_fn),
            })
            if len(items) >= max_symbols:
                break
    return items


def extract_generic_skeleton(
    lines: Sequence[str],
    *,
    path: str = "",
    max_symbols: int = MAX_SKELETON_SYMBOLS,
    redact_fn: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """Extract language-aware symbol outlines (Tree-sitter AST when available, else regex)."""
    if path:
        ts_items = extract_treesitter_skeleton(
            "\n".join(lines), path=path, max_symbols=max_symbols, redact_fn=redact_fn
        )
        if ts_items is not None:
            return ts_items
    return _extract_regex_skeleton(lines, path=path, max_symbols=max_symbols, redact_fn=redact_fn)


def extract_file_skeleton(
    text: str,
    rel_path: str,
    *,
    max_symbols: int = MAX_SKELETON_SYMBOLS,
    redact_fn: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """Dispatch Python AST vs Tree-sitter AST (with regex fallback) for `rel_path`."""
    if rel_path.endswith((".py", ".pyi")):
        return extract_python_skeleton(text, max_symbols=max_symbols, redact_fn=redact_fn)
    ts_items = extract_treesitter_skeleton(
        text, path=rel_path, max_symbols=max_symbols, redact_fn=redact_fn
    )
    if ts_items is not None:
        return ts_items
    return _extract_regex_skeleton(
        text.splitlines(), path=rel_path, max_symbols=max_symbols, redact_fn=redact_fn
    )


__all__ = [
    "MAX_SKELETON_SYMBOLS",
    "extract_file_skeleton",
    "extract_generic_skeleton",
    "extract_python_skeleton",
    "tree_sitter_languages_available",
]
