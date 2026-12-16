"""Keep verbatim tool output out of the free-text fields of a ProjectCard."""
from __future__ import annotations

import ast
import builtins
import keyword
import re
import textwrap
import unicodedata
from collections.abc import Iterator, Mapping
from typing import Any

from codekit.sources import extract_generic_skeleton

# Read windows can start inside a docstring, a block comment or a string literal.
# Apply the same copy check to all lines, including ones without syntax markers.
_WINDOW = 8
_WORD = re.compile(r"[A-Za-z0-9]+|[^\W\d_a-zA-Z]+")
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
_QUOTED = re.compile(r"""['"\x60“‘「『]([^'"\x60”’」』\n]+)['"\x60”’」』]""")


def _letters(text: str) -> Iterator[tuple[str, int]]:
    for pos, char in enumerate(text):
        for folded in unicodedata.normalize("NFKC", char).casefold():
            if folded.isalnum():
                yield folded, pos


def _continues_word(a: str, b: str) -> bool:
    return a.isalnum() and b.isalnum() and a.isascii() == b.isascii()


class ResearchSources:
    """Request-scoped copy check. Nothing from this index belongs in a trace or a card."""

    def __init__(self) -> None:
        self._spans: dict[int, set[str]] = {}
        self._paths: set[str] = set()
        self._repo_terms: set[str] = set()
        self._names = set(keyword.kwlist) | set(dir(builtins))

    def _index(self, text: str) -> None:
        flat = "".join(ch for ch, _ in _letters(text))
        width = min(_WINDOW, len(flat))
        if width >= 2:
            self._spans.setdefault(width, set()).update(
                flat[i:i + width] for i in range(len(flat) - width + 1)
            )

    def add(self, text: str) -> None:
        for line in text.splitlines():
            self._index(line)
            # Short tokens must stand on their own. Do not synthesize a match
            # by stitching unrelated four-character fragments together.
            for token in _WORD.findall(line):
                if 4 <= len(token) < _WINDOW:
                    self._index(token)
            for quoted in _QUOTED.finditer(line):
                self._index(quoted[1])

    def _python_names(self, text: str) -> None:
        try:
            module = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return
        for node in ast.walk(module):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self._names.add(node.name)
            elif (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                  and isinstance(node.value, ast.Name) and node.value.id in {"self", "cls"}):
                self._names.update((node.attr, f"{node.value.id}.{node.attr}"))
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.ImportFrom) and node.module:
                    self._names.add(node.module)
                self._names.update(alias.asname or alias.name for alias in node.names)

    def _declared_names(self, path: str, body: str) -> None:
        suffix = path.lower().rpartition(".")[2]
        if suffix in {"py", "pyi"}:
            self._python_names(textwrap.dedent(body))
        elif suffix not in {"js", "jsx", "mjs", "ts", "tsx", "rs", "go", "java"}:
            return
        lines = body.splitlines()
        self._names.update(item["name"] for item in extract_generic_skeleton(lines))
        pattern = _ARROW if suffix in {"js", "jsx", "mjs", "ts", "tsx"} else _DECLARATIONS.get(suffix)
        if pattern:
            self._names.update(m[1] for line in lines if (m := pattern.match(line)))

    def observe(self, result: Mapping[str, Any], limit: int) -> None:
        """Only exact paths and symbol names from structural observations are references."""
        # The repository name already appears on the card. Keep its individual
        # terms readable in prose without allowing a quoted value or a statement.
        self._repo_terms.update(re.findall(r"[a-z0-9]+", str(result.get("repo") or "").casefold()))

        def passages() -> Iterator[str]:
            for item in result.get("slices", ()):
                if item.get("found"):
                    self._paths.add(item["path"])
                body = re.sub(r"(?m)^\d+: ", "", item.get("content", ""))
                if item.get("found"):
                    self._declared_names(item["path"], body[:limit])
                yield body
            for item in result.get("matches", ()):
                if item.get("symbol"):
                    self._names.update(item["symbol"].split("."))
                yield item.get("snippet", "")
            for outline in result.get("skeletons", ()):
                for symbol in outline.get("symbols", ()):
                    if symbol.get("name"):
                        self._names.add(symbol["name"])
                    self._names.update(symbol.get("methods", ()))
                    yield symbol.get("signature", "")
            yield result.get("stdout", "")
            yield result.get("stderr", "")

        for passage in passages():
            if passage:
                self.add(passage[:limit])
                limit -= len(passage)
                if limit <= 0:
                    break

    def _reference(self, text: str) -> bool:
        return (text in self._names or text.casefold() in self._repo_terms
                or all(part in self._names for part in text.split(".")))

    def prose(self, value: Any) -> str:
        """Mask copied spans, leaving citations and independently worded analysis intact."""
        if not isinstance(value, str) or not value.strip():
            return ""
        letters = list(_letters(value))
        flat = "".join(ch for ch, _ in letters)
        matches: list[tuple[int, int]] = []
        for i, (_, start) in enumerate(letters):
            for width, spans in self._spans.items():
                if flat[i:i + width] not in spans:
                    continue
                end = letters[i + width - 1][1] + 1
                if width < _WINDOW:
                    # Latin identifiers can be adjacent to Chinese prose, but
                    # quoted "en" inside "agent" is not a disclosed value.
                    if start and _continues_word(value[start - 1], value[start]):
                        continue
                    if end < len(value) and _continues_word(value[end - 1], value[end]):
                        continue
                if matches and matches[-1][1] > start:
                    prev, old_end = matches.pop()
                    matches.append((prev, max(end, old_end)))
                else:
                    matches.append((start, end))
        paths = [m.span() for path in self._paths for m in re.finditer(re.escape(path), value)]
        pieces = []
        last = 0
        for start, end in matches:
            if any(lo <= start and end <= hi for lo, hi in paths):
                continue
            if not self._reference(value[start:end]):
                pieces.append(value[last:start])
                last = end
        pieces.append(value[last:])
        if not any(ch.isalnum() for piece in pieces for ch in piece):
            return ""
        return "〔原文省略〕".join(pieces).strip()
