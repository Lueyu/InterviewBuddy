"""Tree-sitter AST skeleton extraction for TypeScript/JS, Go, Rust, and Java.

Uses the optional `tree-sitter` + language grammar wheels (installed with `interviewbuddy-cli`
and `codekit[ast]`). Returns `None` cleanly whenever the optional grammar is absent or fails
to parse any symbols so callers can fall back to deterministic regex extraction.
"""
from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Any

_TS_EXTS = frozenset({".ts", ".mts", ".cts"})
_TSX_JS_EXTS = frozenset({".tsx", ".js", ".jsx", ".mjs", ".cjs"})
_SUPPORTED_EXTS = _TS_EXTS | _TSX_JS_EXTS | {".go", ".rs", ".java"}
_REACT_WRAPPER_NAMES = frozenset({"memo", "forwardRef", "createContext", "lazy"})
_MAX_AST_PARSE_BYTES = 2_000_000


def _redact(val: str, redact_fn: Callable[[str], str] | None) -> str:
    return redact_fn(val) if redact_fn is not None else val


def _node_text(source: bytes, node: Any) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _raw_sig_line(source: bytes, node: Any) -> str:
    # Expand back to line start so modifiers like `export` or `pub(crate)` stay intact.
    line_start = source.rfind(b"\n", 0, node.start_byte) + 1
    line_end = source.find(b"\n", node.start_byte)
    if line_end == -1:
        line_end = len(source)
    return source[line_start:line_end].decode("utf-8", errors="replace").strip()


def _redact_contextual(
    val: str,
    *,
    raw_line: str,
    redacted_line: str,
    redact_fn: Callable[[str], str] | None,
) -> str:
    """Redact a symbol identifier both standalone and against full-line secret context."""
    raw = val.strip()
    if not raw:
        return ""
    if redact_fn is None:
        return raw
    if raw in raw_line and raw not in redacted_line:
        return "[REDACTED]"
    return redact_fn(raw)


@lru_cache(maxsize=8)
def _load_parser(lang_key: str) -> Any | None:
    try:
        from tree_sitter import Language, Parser

        if lang_key == "ts":
            from tree_sitter_typescript import language_typescript as grammar
        elif lang_key == "tsx":
            from tree_sitter_typescript import language_tsx as grammar
        elif lang_key == "go":
            from tree_sitter_go import language as grammar
        elif lang_key == "rs":
            from tree_sitter_rust import language as grammar
        elif lang_key == "java":
            from tree_sitter_java import language as grammar
        else:
            return None
        return Parser(Language(grammar()))
    except (ImportError, OSError, ValueError, TypeError):
        return None


def tree_sitter_languages_available() -> dict[str, bool]:
    """Report which Tree-sitter AST grammars are importable in the current Python runtime."""
    return {k: (_load_parser(k) is not None) for k in ("ts", "tsx", "go", "rs", "java")}


def _lang_key_for_path(path: str) -> str | None:
    suf = PurePosixPath(path).suffix.lower() if path else ""
    if suf in _TS_EXTS:
        return "ts"
    if suf in _TSX_JS_EXTS:
        return "tsx"
    if suf == ".go":
        return "go"
    if suf == ".rs":
        return "rs"
    if suf == ".java":
        return "java"
    return None


def _emit(
    items: list[dict[str, Any]],
    *,
    kind: str,
    name: str,
    node: Any,
    source: bytes,
    redact_fn: Callable[[str], str] | None,
    receiver: str | None = None,
) -> None:
    raw_line = _raw_sig_line(source, node)
    redacted_line = _redact(raw_line, redact_fn)
    clean_name = _redact_contextual(name, raw_line=raw_line, redacted_line=redacted_line, redact_fn=redact_fn)
    if not clean_name:
        return
    entry: dict[str, Any] = {
        "kind": kind,
        "name": clean_name,
        "line": int(node.start_point.row) + 1,
        "end_line": int(node.end_point.row) + 1,
        "signature": redacted_line[:140],
    }
    if receiver is not None:
        clean_recv = _redact_contextual(receiver, raw_line=raw_line, redacted_line=redacted_line, redact_fn=redact_fn)
        if clean_recv:
            entry["receiver"] = clean_recv
    items.append(entry)


def _go_receiver_type(source: bytes, params_node: Any) -> str:
    """Extract base struct/type name from a Go method receiver parameter list."""
    if params_node is None:
        return ""
    for child in params_node.named_children:
        if child.type == "parameter_declaration":
            t_node = child.child_by_field_name("type")
            if t_node is None:
                continue
            cur = t_node
            while cur is not None:
                if cur.type == "pointer_type":
                    cur = cur.named_children[0] if cur.named_children else None
                elif cur.type in ("generic_type", "type_instantiation_expression"):
                    cur = cur.child_by_field_name("type") or (cur.named_children[0] if cur.named_children else None)
                else:
                    return _node_text(source, cur).strip()
    return ""


def _has_node_error(node: Any) -> bool:
    return bool(getattr(node, "is_error", False) or getattr(node, "has_error", False))


def _walk_go(root: Any, source: bytes, max_symbols: int, redact_fn: Callable[[str], str] | None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for node in root.named_children:
        if len(items) >= max_symbols:
            break
        if node.type == "function_declaration":
            name_node = node.child_by_field_name("name")
            if name_node is not None and not _has_node_error(name_node):
                _emit(items, kind="function", name=_node_text(source, name_node), node=node, source=source, redact_fn=redact_fn)
        elif node.type == "method_declaration":
            name_node = node.child_by_field_name("name")
            recv = _go_receiver_type(source, node.child_by_field_name("receiver"))
            if name_node is not None and not _has_node_error(name_node):
                _emit(items, kind="method", name=_node_text(source, name_node), node=node, source=source, redact_fn=redact_fn, receiver=recv or None)
        elif node.type == "type_declaration":
            for child in node.named_children:
                if len(items) >= max_symbols:
                    break
                if child.type in ("type_spec", "type_alias"):
                    name_node = child.child_by_field_name("name")
                    type_node = child.child_by_field_name("type")
                    if name_node is None or _has_node_error(name_node):
                        continue
                    t_kind = "type"
                    if type_node is not None:
                        if type_node.type == "struct_type":
                            t_kind = "struct"
                        elif type_node.type == "interface_type":
                            t_kind = "interface"
                    _emit(items, kind=t_kind, name=_node_text(source, name_node), node=child, source=source, redact_fn=redact_fn)
    return items


def _walk_rust_nodes(nodes: list[Any], source: bytes, items: list[dict[str, Any]], max_symbols: int, redact_fn: Callable[[str], str] | None) -> None:
    kind_map = {
        "function_item": "function",
        "struct_item": "struct",
        "enum_item": "enum",
        "trait_item": "trait",
        "type_item": "type",
        "mod_item": "mod",
    }
    for node in nodes:
        if len(items) >= max_symbols:
            return
        if node.type in kind_map:
            name_node = node.child_by_field_name("name")
            if name_node is not None and not _has_node_error(name_node):
                _emit(items, kind=kind_map[node.type], name=_node_text(source, name_node), node=node, source=source, redact_fn=redact_fn)
            if node.type == "mod_item":
                body = node.child_by_field_name("body")
                if body is not None:
                    _walk_rust_nodes(list(body.named_children), source, items, max_symbols, redact_fn)
        elif node.type == "impl_item":
            body = node.child_by_field_name("body")
            header_has_err = any(
                _has_node_error(ch) for ch in node.children if body is None or ch.start_byte < body.start_byte
            )
            if not header_has_err:
                trait_node = node.child_by_field_name("trait")
                type_node = node.child_by_field_name("type")
                raw_line = _raw_sig_line(source, node)
                redacted_line = _redact(raw_line, redact_fn)
                parts: list[str] = []
                if trait_node is not None and not _has_node_error(trait_node):
                    parts.append(_redact_contextual(_node_text(source, trait_node), raw_line=raw_line, redacted_line=redacted_line, redact_fn=redact_fn))
                if type_node is not None and not _has_node_error(type_node):
                    parts.append(_redact_contextual(_node_text(source, type_node), raw_line=raw_line, redacted_line=redacted_line, redact_fn=redact_fn))
                target = " for ".join(p for p in parts if p)
                if target:
                    _emit(items, kind="impl", name=" ".join(target.split()), node=node, source=source, redact_fn=redact_fn)
            if body is not None:
                _walk_rust_nodes(list(body.named_children), source, items, max_symbols, redact_fn)
        elif node.type == "macro_definition":
            name_node = node.child_by_field_name("name")
            if name_node is not None and not _has_node_error(name_node):
                _emit(items, kind="macro", name=_node_text(source, name_node), node=node, source=source, redact_fn=redact_fn)


def _is_ts_callable_init(value_node: Any, source: bytes) -> bool:
    if value_node is None:
        return False
    if value_node.type in ("arrow_function", "function_expression", "generator_function"):
        return True
    if value_node.type == "call_expression":
        fn = value_node.child_by_field_name("function")
        if fn is not None:
            txt = _node_text(source, fn).strip()
            tail = txt.rsplit(".", 1)[-1]
            if tail in _REACT_WRAPPER_NAMES:
                return True
    return False


def _walk_ts_nodes(nodes: list[Any], source: bytes, items: list[dict[str, Any]], max_symbols: int, redact_fn: Callable[[str], str] | None) -> None:
    decl_kinds = {
        "function_declaration": "function",
        "generator_function_declaration": "function",
        "class_declaration": "class",
        "abstract_class_declaration": "class",
        "interface_declaration": "interface",
        "type_alias_declaration": "type",
        "enum_declaration": "enum",
    }
    for node in nodes:
        if len(items) >= max_symbols:
            return
        if node.type == "export_statement":
            _walk_ts_nodes(list(node.named_children), source, items, max_symbols, redact_fn)
            continue
        if node.type in decl_kinds:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                _emit(items, kind=decl_kinds[node.type], name=_node_text(source, name_node), node=node, source=source, redact_fn=redact_fn)
            if node.type in ("class_declaration", "abstract_class_declaration"):
                body = node.child_by_field_name("body")
                if body is not None:
                    for member in body.named_children:
                        if len(items) >= max_symbols:
                            return
                        if member.type in ("method_definition", "abstract_method_signature"):
                            m_name = member.child_by_field_name("name")
                            if m_name is not None:
                                _emit(items, kind="method", name=_node_text(source, m_name), node=member, source=source, redact_fn=redact_fn)
        elif node.type in ("lexical_declaration", "variable_declaration"):
            for decl in node.named_children:
                if len(items) >= max_symbols:
                    return
                if decl.type == "variable_declarator":
                    name_node = decl.child_by_field_name("name")
                    val_node = decl.child_by_field_name("value")
                    if (
                        name_node is not None
                        and name_node.type == "identifier"
                        and not _has_node_error(name_node)
                        and _is_ts_callable_init(val_node, source)
                    ):
                        _emit(items, kind="function", name=_node_text(source, name_node), node=decl, source=source, redact_fn=redact_fn)


def _walk_java_nodes(nodes: list[Any], source: bytes, items: list[dict[str, Any]], max_symbols: int, redact_fn: Callable[[str], str] | None) -> None:
    type_kinds = {
        "class_declaration": "class",
        "interface_declaration": "interface",
        "enum_declaration": "enum",
        "record_declaration": "record",
    }
    for node in nodes:
        if len(items) >= max_symbols:
            return
        if node.type in type_kinds:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                _emit(items, kind=type_kinds[node.type], name=_node_text(source, name_node), node=node, source=source, redact_fn=redact_fn)
            body = node.child_by_field_name("body")
            if body is not None:
                _walk_java_nodes(list(body.named_children), source, items, max_symbols, redact_fn)
        elif node.type in ("method_declaration", "constructor_declaration"):
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                _emit(items, kind="method", name=_node_text(source, name_node), node=node, source=source, redact_fn=redact_fn)


def extract_treesitter_skeleton(
    text: str,
    *,
    path: str,
    max_symbols: int = 120,
    redact_fn: Callable[[str], str] | None = None,
) -> list[dict[str, Any]] | None:
    """Extract AST symbols via Tree-sitter for TS/JS/Go/Rust/Java; returns None on fallback."""
    if "\x00" in text:
        return None
    lang_key = _lang_key_for_path(path)
    if lang_key is None:
        return None
    parser = _load_parser(lang_key)
    if parser is None:
        return None
    source = text.encode("utf-8", errors="replace")
    if len(source) > _MAX_AST_PARSE_BYTES:
        return None
    try:
        root = parser.parse(source).root_node
    except Exception:
        return None
    if root is None or root.is_error:
        return None

    items: list[dict[str, Any]] = []
    if lang_key == "go":
        items = _walk_go(root, source, max_symbols, redact_fn)
    elif lang_key == "rs":
        _walk_rust_nodes(list(root.named_children), source, items, max_symbols, redact_fn)
    elif lang_key in ("ts", "tsx"):
        _walk_ts_nodes(list(root.named_children), source, items, max_symbols, redact_fn)
    elif lang_key == "java":
        _walk_java_nodes(list(root.named_children), source, items, max_symbols, redact_fn)

    # If the file had syntax errors and AST recovery yielded nothing, let regex fallback try.
    if not items and root.has_error:
        return None
    return items[:max_symbols]


__all__ = [
    "extract_treesitter_skeleton",
    "tree_sitter_languages_available",
]
