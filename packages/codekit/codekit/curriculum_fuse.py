"""Shared JSON extraction and duck-typed outer TurnFuse guard for curriculum authoring engines."""
from __future__ import annotations

import json
import re
import time
from typing import Any

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_LEADING_FENCE_RE = re.compile(r"^\s*```(?:json)?[ \t]*(?:\r?\n)?", re.IGNORECASE)
_TRAILING_FENCE_RE = re.compile(r"(?:\r?\n)?[ \t]*```\s*$")


def stitch_truncated_continuation(accumulated: str, continuation: str) -> str:
    """Seamlessly stitch a continuation chunk onto truncated JSON/text, deduplicating boundary echoes."""
    if not continuation:
        return accumulated
    cont = continuation
    if _LEADING_FENCE_RE.match(cont):
        cont = _LEADING_FENCE_RE.sub("", cont, count=1)
        cont = _TRAILING_FENCE_RE.sub("", cont, count=1)
    if not accumulated:
        return cont

    def _find_overlap(tail: str, head: str) -> int:
        max_ov = min(len(tail), len(head), 240)
        for k in range(max_ov, 7, -1):
            if tail.endswith(head[:k]):
                return k
        return 0

    overlap = _find_overlap(accumulated, cont)
    if overlap > 0:
        return accumulated + cont[overlap:]
    stripped = cont.lstrip(" \t\r\n")
    if stripped and stripped != cont:
        ws_overlap = _find_overlap(accumulated, stripped)
        if ws_overlap > 0:
            return accumulated + stripped[ws_overlap:]
    return accumulated + cont


def extract_json_object(raw: str) -> dict[str, Any] | None:
    """Extract the first valid JSON object from raw LLM output or fenced markdown."""
    text = (raw or "").strip()
    if not text:
        return None
    candidates = [text]
    for m in _JSON_FENCE_RE.finditer(text):
        inner = m.group(1).strip()
        if inner:
            candidates.insert(0, inner)
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        lo, hi = cand.find("{"), cand.rfind("}")
        if lo != -1 and hi > lo:
            try:
                obj = json.loads(cand[lo : hi + 1])
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                pass
    return None


class OuterFuseGuard:
    """Uniform wrapper delegating wall clock, cancellation, and outer token budget to TurnFuse."""

    def __init__(
        self,
        *,
        fuse: Any | None = None,
        started_at: float | None = None,
        fallback_wall_seconds: float = 600.0,
        fallback_token_fuse: int = 0,
    ) -> None:
        self._fuse = fuse
        self._t0 = time.monotonic() if started_at is None else float(started_at)
        self._fallback_wall = float(fallback_wall_seconds)
        self.token_ceiling = int(getattr(fuse, "max_total_tokens", fallback_token_fuse) or fallback_token_fuse)

    def remaining_wall_seconds(self) -> float:
        if self._fuse is not None and callable(getattr(self._fuse, "remaining_wall_seconds", None)):
            return float(self._fuse.remaining_wall_seconds())
        return max(0.0, self._fallback_wall - (time.monotonic() - self._t0))

    async def check(self, tokens_used: int) -> str | None:
        if self._fuse is not None and callable(getattr(self._fuse, "check", None)):
            reason, _rem = await self._fuse.check()
            if reason:
                return str(reason)
        elif self.remaining_wall_seconds() <= 0.0:
            return "wall_timeout"
        if self.token_ceiling > 0 and tokens_used >= self.token_ceiling:
            return "token_budget"
        return None


__all__ = ["OuterFuseGuard", "extract_json_object", "stitch_truncated_continuation"]
