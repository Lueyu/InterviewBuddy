"""Local-only declaration evidence. Never infer lexical state from a mid-file excerpt."""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from codekit.sources import MAX_FILE_READ_BYTES


_PLAIN_LINE = re.compile(r"[\w \t=;:,.?!+*-]*")


def _python_names(text: str) -> Iterator[tuple[int, str]]:
    try:
        module = ast.parse(text)
    except SyntaxError as exc:
        if not exc.lineno:
            return
        # Repair only an isolated lexically plain line. For an open string or
        # block use at most the independently parseable prefix.
        lines = text.split("\n")
        index = exc.lineno - 1
        prefix = lines[:index]
        if index < len(lines) and _PLAIN_LINE.fullmatch(lines[index]):
            prefix += ["", *lines[index + 1:]]
        try:
            module = ast.parse("\n".join(prefix))
        except (SyntaxError, ValueError, RecursionError):
            return
    except (ValueError, RecursionError):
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


def _parser(suffix: str):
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

    return Parser(Language(grammar()))


def _parse_file(parser, source: bytes):
    root = parser.parse(source).root_node
    if root.has_error:
        # A broken assignment can absorb the next function as its value. Try
        # removing one independently malformed, delimiter-free top-level row.
        broken = next((node for node in root.named_children if node.has_error), None)
        if broken and broken.start_point.row < broken.end_point.row:
            start = source.rfind(b"\n", 0, broken.start_byte) + 1
            end = source.index(b"\n", broken.start_byte)
            line = source[start:end]
            if _PLAIN_LINE.fullmatch(line.decode()) and parser.parse(line).root_node.has_error:
                masked = source[:start] + b" " * len(line) + source[end:]
                return parser.parse(masked).root_node
    return root


def _parsed_names(suffix: str, source: bytes, start: int, end: int) -> Iterator[tuple[int, str]]:
    try:
        parser = _parser(suffix)
        if parser is None:
            return
        root = _parse_file(parser, source)
    except (ImportError, OSError, ValueError, TypeError):
        # Older installations, a missing native wheel or incompatible grammar.
        # Keep filtering prose without inventing references from partial lines.
        return
    if root.is_error:
        return
    stack = []
    for statement in root.named_children:
        if statement.has_error:
            # A parser can recover a plausible declaration *inside* a broken
            # comment, string or JSX element. Do not trust its following text.
            if not _PLAIN_LINE.fullmatch(statement.text.decode()):
                break
            continue
        stack.append(statement)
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
    text = text.replace("\r\n", "\n")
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
