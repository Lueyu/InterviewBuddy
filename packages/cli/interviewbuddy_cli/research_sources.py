"""Keep verbatim tool output out of the free-text fields of a ProjectCard."""
from __future__ import annotations

import builtins
import keyword
import re
import threading
import unicodedata
from collections.abc import Iterator, Mapping
from typing import Any

from interviewbuddy_cli.research_declarations import declarations

# Read windows can start inside a docstring, a block comment or a string literal.
# Apply the same copy check to all lines, including ones without syntax markers.
_WINDOW = 8
_WORD = re.compile(r"[A-Za-z0-9_]+|[^\W\d_a-zA-Z]+")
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
        self._lock = threading.RLock()
        self._spans: dict[int, set[str]] = {}
        self._literals: set[str] = set()
        self._pending: dict[tuple[str, int], set[str]] = {}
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
        with self._lock:
            for line in text.splitlines():
                self._index(line)
                # Short tokens must stand on their own. Do not synthesize a match
                # by stitching unrelated four-character fragments together.
                # Match the copy guard's normalized length. Underscores bind a
                # single identifier but do not contribute to its letter count.
                for token in _WORD.findall(unicodedata.normalize("NFKC", line)):
                    if 4 <= sum(1 for _ in _letters(token)) < _WINDOW:
                        self._index(token)
                for quoted in _QUOTED.finditer(line):
                    self._index(quoted[1])
                    flat = "".join(ch for ch, _ in _letters(quoted[1]))
                    if 4 <= len(flat) < _WINDOW:
                        self._literals.add(flat)

    def inspect_slice(self, path: str, source: str, start: int, end: int) -> None:
        """Keep only candidates, pending the final visibility and redaction checks."""
        found = list(declarations(path, source, start, end))
        with self._lock:
            for line, name in found:
                self._pending.setdefault((path, line), set()).add(name)

    def observe(self, result: Mapping[str, Any], limit: int) -> None:
        """Only exact paths and symbol names from structural observations are references."""
        with self._lock:
            # The repository name already appears on the card. Keep its individual
            # terms readable in prose without allowing a quoted value or a statement.
            self._repo_terms.update(re.findall(r"[a-z0-9]+", str(result.get("repo") or "").casefold()))

            # Consume only pending declarations belonging to paths in THIS observation so
            # concurrent parallel tool calls / subagents never wipe each other's pending buffer.
            result_paths: set[str] = set()
            for item in result.get("slices", ()):
                if item.get("path"):
                    result_paths.add(str(item["path"]))
            for item in result.get("matches", ()):
                if item.get("path"):
                    result_paths.add(str(item["path"]))
            for outline in result.get("skeletons", ()):
                if outline.get("path"):
                    result_paths.add(str(outline["path"]))

            candidates: dict[tuple[str, int], set[str]] = {}
            if result_paths:
                for key in list(self._pending.keys()):
                    if key[0] in result_paths:
                        candidates[key] = self._pending.pop(key)

            def references(path: str, line: int, passage: str, symbol: str | None) -> None:
                if path:
                    self._paths.add(path)
                # A regex-based outline or a search hit may be a comment. Only
                # accept names parsed from the same authorized bytes, on this line.
                for name in candidates.get((path, line), ()):
                    if name in passage[:limit] and (not symbol or name == symbol or symbol.endswith("." + name)):
                        self._names.add(name)

            def passages() -> Iterator[str]:
                for item in result.get("slices", ()):
                    if item.get("found"):
                        self._paths.add(item["path"])
                    body = re.sub(r"(?m)^\d+: ", "", item.get("content", ""))
                    if item.get("found"):
                        start = item.get("start_line", 1)
                        visible = body[:limit].splitlines()
                        if start == 1 and "total_lines" not in item:
                            # A standalone full-file observation has its own lexical context.
                            for line, name in declarations(item["path"], body[:limit], 1, len(visible)):
                                candidates.setdefault((item["path"], line), set()).add(name)
                        for number, line in enumerate(visible, start):
                            for name in candidates.get((item["path"], number), ()):
                                if name in line:
                                    self._names.add(name)
                    yield body
                for item in result.get("matches", ()):
                    snippet = item.get("snippet", "")
                    references(item.get("path", ""), item.get("line", 0), snippet, item.get("symbol"))
                    yield snippet
                for outline in result.get("skeletons", ()):
                    for symbol in outline.get("symbols", ()):
                        signature = symbol.get("signature") or symbol.get("name", "")
                        references(outline.get("path", ""), symbol.get("line", 0), signature, symbol.get("name"))
                        yield signature
                yield result.get("stdout", "")
                yield result.get("stderr", "")

            rem = limit
            for passage in passages():
                if passage:
                    self.add(passage[:rem])
                    rem -= len(passage)
                    if rem <= 0:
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
                if width < _WINDOW and flat[i:i + width] not in self._literals:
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
