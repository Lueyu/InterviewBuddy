"""Local-only declaration evidence. Never infer lexical state from a mid-file excerpt."""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from codekit.sources import MAX_FILE_READ_BYTES


def _python_names(text: str) -> Iterator[tuple[int, str]]:
    try:
        module = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return
    for node in ast.walk(module):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.lineno, node.name
        elif (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
              and isinstance(node.value, ast.Name) and node.value.id in {"self", "cls"}):
            yield node.lineno, node.attr
            yield node.lineno, f"{node.value.id}.{node.attr}"
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.ImportFrom) and node.module:
                yield node.lineno, node.module
            for alias in node.names:
                yield alias.lineno, alias.asname or alias.name


_DECLARATIONS = {
    "function_declaration", "generator_function_declaration", "class_declaration",
    "method_declaration", "method_definition", "constructor_declaration",
    "type_spec", "type_alias_declaration", "interface_declaration", "enum_declaration",
    "function_item", "struct_item", "enum_item", "trait_item", "type_item",
}


def _parsed_names(suffix: str, source: bytes, start: int, end: int) -> Iterator[tuple[int, str]]:
    # The TSX grammar accepts JS with JSX even when the project uses .js.
    if suffix in {"js", "jsx", "mjs", "cjs", "tsx"}:
        from tree_sitter_typescript import language_tsx as grammar
    elif suffix in {"ts", "mts", "cts"}:
        from tree_sitter_typescript import language_typescript as grammar
    elif suffix == "go":
        from tree_sitter_go import language as grammar
    elif suffix == "java":
        from tree_sitter_java import language as grammar
    elif suffix == "rs":
        from tree_sitter_rust import language as grammar
    else:
        return
    from tree_sitter import Language, Parser

    root = Parser(Language(grammar())).parse(source).root_node
    if root.has_error:
        return
    stack = [root]
    while stack:
        node = stack.pop()
        if node.end_point.row < start - 1 or node.start_point.row >= end:
            continue
        stack.extend(node.named_children)
        if node.type == "variable_declarator":
            value = node.child_by_field_name("value")
            if not value or value.type not in {"arrow_function", "function_expression"}:
                continue
        elif node.type not in _DECLARATIONS:
            continue
        name = node.child_by_field_name("name")
        if name and name.type in {"identifier", "type_identifier", "property_identifier", "field_identifier"}:
            line = name.start_point.row + 1
            if start <= line <= end:
                yield line, source[name.start_byte:name.end_byte].decode()


def declarations(path: str, text: str, start: int, end: int) -> Iterator[tuple[int, str]]:
    """Use the same authorized read as the tool. Skip ambiguous line mappings."""
    if len(text) > MAX_FILE_READ_BYTES or re.search(r"[\r\v\f\x1c-\x1e\x85\u2028\u2029]", text):
        return
    suffix = path.lower().rpartition(".")[2]
    if suffix in {"py", "pyi"}:
        for line, name in _python_names(text):
            if start <= line <= end:
                yield line, name
        return
    source = text.encode()
    if len(source) <= MAX_FILE_READ_BYTES:
        yield from _parsed_names(suffix, source, start, end)
