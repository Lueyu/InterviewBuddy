"""Keep verbatim tool output out of the free-text fields of a ProjectCard."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Mapping
from typing import Any

# Compare shorter spans inside prose and literals, where even a short code name is sensitive.
_CODE_WINDOW = 10
_TEXT_WINDOW = 4
_COMMENT = re.compile(r"(?:#|//|/\*|--|<!--)\s*(.+)")
_QUOTED = re.compile(r"""['"\x60“‘「『]([^'"\x60”’」』\n]+)['"\x60”’」』]""")


def _letters(text: str) -> Iterator[tuple[str, int]]:
    for pos, char in enumerate(text):
        for folded in unicodedata.normalize("NFKC", char).casefold():
            if folded.isalnum():
                yield folded, pos


class ResearchSources:
    """Request-scoped copy check. Nothing from this index belongs in a trace or a card."""

    def __init__(self) -> None:
        self._spans: dict[int, set[str]] = {}

    def _index(self, text: str, window: int) -> None:
        flat = "".join(ch for ch, _ in _letters(text))
        width = min(window, len(flat))
        if width >= 2:
            self._spans.setdefault(width, set()).update(
                flat[i:i + width] for i in range(len(flat) - width + 1)
            )

    def add(self, text: str, *, code: bool = False) -> None:
        for line in text.splitlines():
            self._index(line, _CODE_WINDOW if code else _TEXT_WINDOW)
            if code and (comment := _COMMENT.search(line)):
                self._index(comment[1], _TEXT_WINDOW)
            # Parse independently: a quoted name can be nested inside a longer comment.
            for quoted in _QUOTED.finditer(line):
                self._index(quoted[1], _TEXT_WINDOW)

    def observe(self, result: Mapping[str, Any], limit: int) -> None:
        """Index only source-bearing fields within the tool's observation budget."""
        def passages() -> Iterator[tuple[str, bool]]:
            for item in result.get("slices", ()):
                is_text = item["path"].lower().endswith((".md", ".markdown", ".rst", ".txt"))
                yield re.sub(r"(?m)^\d+: ", "", item.get("content", "")), not is_text
            for item in result.get("matches", ()):
                yield item.get("snippet", ""), False
            for outline in result.get("skeletons", ()):
                for symbol in outline.get("symbols", ()):
                    yield symbol.get("signature", ""), True
            yield result.get("stdout", ""), False
            yield result.get("stderr", ""), False

        for passage, code in passages():
            if passage:
                self.add(passage[:limit], code=code)
                limit -= len(passage)
                if limit <= 0:
                    break

    def prose(self, value: Any) -> str:
        """Mask copied spans, leaving citations and independently worded analysis intact."""
        if not isinstance(value, str) or not value.strip():
            return ""
        letters = list(_letters(value))
        flat = "".join(ch for ch, _ in letters)
        pieces = []
        end = 0
        for i in range(len(flat)):
            for width, spans in self._spans.items():
                if flat[i:i + width] not in spans:
                    continue
                start = letters[i][1]
                if not pieces or start > end:
                    pieces.append(value[end:start])
                end = max(end, letters[i + width - 1][1] + 1)
        pieces.append(value[end:])
        if not any(ch.isalnum() for piece in pieces for ch in piece):
            return ""
        return "〔原文省略〕".join(pieces).strip()
