"""Keep verbatim tool output out of the free-text fields of a ProjectCard."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Mapping
from typing import Any

# Match spans inside long lines, plus shorter complete lines, literals and comments.
_WINDOW = 10
_SHORT = 5
_FRAGMENTS = re.compile(r"""(?:#|//|/\*|--)\s*(.+)|['"\x60]([^'"\x60\n]+)['"\x60]""")


def _letters(text: str) -> Iterator[tuple[str, int]]:
    for pos, char in enumerate(text):
        for folded in unicodedata.normalize("NFKC", char).casefold():
            if folded.isalnum():
                yield folded, pos


class ResearchSources:
    """Request-scoped copy check. Nothing from this index belongs in a trace or a card."""

    def __init__(self) -> None:
        self._spans: dict[int, set[str]] = {}

    def add(self, text: str) -> None:
        for line in text.splitlines():
            value = "".join(ch for ch, _ in _letters(line))
            if len(value) >= _WINDOW:
                self._spans.setdefault(_WINDOW, set()).update(
                    value[i:i + _WINDOW] for i in range(len(value) - _WINDOW + 1)
                )
            elif len(value) >= _SHORT:
                self._spans.setdefault(len(value), set()).add(value)
            for match in _FRAGMENTS.finditer(line):
                short = "".join(ch for ch, _ in _letters(match[1] or match[2]))
                if _SHORT <= len(short) < _WINDOW:
                    self._spans.setdefault(len(short), set()).add(short)

    def observe(self, result: Mapping[str, Any], limit: int) -> None:
        """Index only source-bearing fields within the tool's observation budget."""
        def passages() -> Iterator[str]:
            for item in result.get("slices", ()):
                yield re.sub(r"(?m)^\d+: ", "", item.get("content", ""))
            for item in result.get("matches", ()):
                yield item.get("snippet", "")
            for outline in result.get("skeletons", ()):
                for symbol in outline.get("symbols", ()):
                    yield symbol.get("signature", "")
            yield result.get("stdout", "")
            yield result.get("stderr", "")

        for passage in passages():
            if passage:
                self.add(passage[:limit])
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
