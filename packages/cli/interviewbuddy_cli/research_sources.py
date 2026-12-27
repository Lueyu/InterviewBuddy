"""Request-scoped prose sanitizer for ProjectCard & evidence summaries (Option B: secret-only scrubbing, zero 〔原文省略〕 text shredding)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from interviewbuddy_cli.privacy_guard import scrub_outbound_text


class ResearchSources:
    """Lightweight request-scoped prose guard (retains API compatibility; relies on privacy_guard secret scrubbing)."""

    def __init__(self) -> None:
        self._observed_paths: set[str] = set()

    def add(self, text: str) -> None:
        """No-op hook retained for caller compatibility (paired local device grants read-only code access)."""
        del text

    def inspect_slice(self, path: str, source: str, start: int, end: int) -> None:
        """Record observed file path for traceability without shredding technical prose."""
        del source, start, end
        if path:
            self._observed_paths.add(str(path))

    def observe(self, result: Mapping[str, Any], limit: int) -> None:
        """Record observed paths from tool results without building an anti-copy shredder index."""
        del limit
        for key in ("slices", "matches", "skeletons"):
            for item in result.get(key, ()) or ():
                if isinstance(item, Mapping) and item.get("path"):
                    self._observed_paths.add(str(item["path"]))

    def prose(self, value: Any) -> str:
        """Return readable prose with secrets/credentials scrubbed via privacy_guard (never inserts 〔原文省略〕)."""
        if not isinstance(value, str) or not value.strip():
            return ""
        cleaned = scrub_outbound_text(value).strip()
        if not any(ch.isalnum() for ch in cleaned):
            return ""
        return cleaned
