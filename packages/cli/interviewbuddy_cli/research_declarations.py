"""Local-only declaration evidence. Never infer lexical state from a mid-file excerpt."""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from codekit.sources import MAX_FILE_READ_BYTES, extract_generic_skeleton

# Additional declaration forms that the generic outline does not recognize.
_DECLARATIONS = {
    "go": re.compile(r"^\s*func\s+\([^\n)]+\)\s*([A-Za-z_]\w*)\s*[(\[]"),
    "rs": re.compile(r"^\s*pub\([^)]*\)\s+(?:async\s+)?fn\s+([A-Za-z_]\w*)"),
    "java": re.compile(
        r"^\s*(?:(?:public|protected|private|static|final|synchronized|abstract|default)\s+)+"
        r"[\w.$<>,?\[\]]+\s+([A-Za-z_$][\w$]*)\s*\("
    ),
}
_ARROW = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
    r"(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=]+)?=>"
)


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


def _code_lines(suffix: str, text: str) -> list[str]:
    # Use built-in lexers only. Keep line numbers, discarding comments and literals
    # (including multi-line raw strings) before looking at declaration syntax.
    from pygments.lexers import (
        GoLexer, JavaLexer, JavascriptLexer, JsxLexer, RustLexer, TsxLexer, TypeScriptLexer,
    )
    from pygments.token import Comment, Error, String

    lexer = {
        "js": JavascriptLexer, "mjs": JavascriptLexer, "jsx": JsxLexer,
        "ts": TypeScriptLexer, "tsx": TsxLexer, "rs": RustLexer, "go": GoLexer, "java": JavaLexer,
    }.get(suffix)
    if lexer is None:
        return []
    parts = []
    for _, token, value in lexer().get_tokens_unprocessed(text):
        if token in Error:
            return []
        parts.append(re.sub(r"[^\n]", " ", value) if token in Comment or token in String else value)
    return "".join(parts).split("\n")


def declarations(path: str, text: str, start: int, end: int) -> Iterator[tuple[int, str]]:
    """Use the same authorized read as the tool. No re-opening files after a check."""
    if len(text) > MAX_FILE_READ_BYTES or re.search(r"[\r\v\f\x1c-\x1e\x85\u2028\u2029]", text):
        return
    suffix = path.lower().rpartition(".")[2]
    if suffix in {"py", "pyi"}:
        for line, name in _python_names(text):
            if start <= line <= end:
                yield line, name
        return

    try:
        lines = _code_lines(suffix, text)[start - 1:end]
    except (ValueError, RecursionError):
        return
    for item in extract_generic_skeleton(lines):
        yield start + item["line"] - 1, item["name"]
    pattern = _ARROW if suffix in {"js", "jsx", "mjs", "ts", "tsx"} else _DECLARATIONS.get(suffix)
    if pattern:
        for line, source in enumerate(lines, start):
            if match := pattern.match(source):
                yield line, match[1]
