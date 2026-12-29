"""O(1)-per-delta incremental secret & internal-ID stream scrubber for Plan C timeline deltas."""
from __future__ import annotations

import re
from collections.abc import Callable

from app.platform.security.chat_secret_guard import scrub_chat_secrets

_INTERNAL_ID_RE = re.compile(r"\b(?:card|mem|doc|chunk|src)_[0-9a-f]{8,}\b", re.I)
_PARTIAL_SECRET_TAIL_RE = re.compile(
    r"(?:-----BEGIN\s+[A-Z0-9 ]*PRIVATE KEY-----[\s\S]*$|"
    r"(?:Bearer\s+|sk-|pk-|gh[pousr]_|github_pat_|AIza|AKIA|xox[baprs]-|"
    r"cp_dev_live_|ib_dev_|ibd_|ib_mcp_|(?:card|mem|doc|chunk|src)_)[A-Za-z0-9._\-]{0,256}$)",
    re.I,
)
_SAFE_BOUNDARY_CHARS = frozenset(" \t\r\n，。；：、！？,.!?;:)]}）】」》")


def sanitize_user_text(text: object) -> str:
    return _INTERNAL_ID_RE.sub("", scrub_chat_secrets(str(text or "")).scrubbed_text)


def safe_stream_prefix(raw_text: str) -> str:
    """Scrub `raw_text` and hold back an unfinished trailing secret/ID token so split secrets never leak."""
    m = _PARTIAL_SECRET_TAIL_RE.search(raw_text)
    return sanitize_user_text(raw_text[: m.start()] if m else raw_text)


class IncrementalTextScrubber:
    """Bounded-tail streaming scrubber achieving O(1) CPU per delta while preserving exact cross-chunk redaction."""

    _TAIL_KEEP = 320
    _FLUSH_TRIGGER = 640

    def __init__(
        self,
        *,
        sanitize_fn: Callable[[str], str] = sanitize_user_text,
        safe_prefix_fn: Callable[[str], str] = safe_stream_prefix,
    ) -> None:
        self._sanitize = sanitize_fn
        self._safe_prefix = safe_prefix_fn
        self._committed: list[str] = []
        self._tail_raw: str = ""
        self._tail_emitted: str = ""

    def _is_safe_cut_prefix(self, prefix: str) -> bool:
        if not prefix:
            return False
        stripped = prefix.rstrip()
        if stripped.lower().endswith("bearer"):
            return False
        return _PARTIAL_SECRET_TAIL_RE.search(prefix) is None

    def _find_safe_cut(self, buf: str) -> int:
        pem_idx = buf.find("-----BEGIN")
        if pem_idx >= 0:
            close_pos = buf.find("-----END", pem_idx + 10)
            if close_pos >= 0:
                finish_end = buf.find("PRIVATE KEY-----", close_pos)
                if finish_end >= 0:
                    return finish_end + len("PRIVATE KEY-----")
            if pem_idx > self._FLUSH_TRIGGER:
                target = pem_idx - 16
                for pos in range(target, max(0, target - 256), -1):
                    if buf[pos - 1] in _SAFE_BOUNDARY_CHARS and self._is_safe_cut_prefix(buf[:pos]):
                        return pos
            return 0
        if len(buf) < self._FLUSH_TRIGGER:
            return 0
        limit = len(buf) - self._TAIL_KEEP
        for pos in range(limit, max(0, limit - 256), -1):
            if buf[pos - 1] in _SAFE_BOUNDARY_CHARS and self._is_safe_cut_prefix(buf[:pos]):
                return pos
        # Continuous non-ASCII text (e.g. long CJK prose without spaces/punctuation) cannot sit inside an ASCII secret.
        for pos in range(limit, max(0, limit - 256), -1):
            ch = buf[pos - 1]
            if not (ch.isascii() and (ch.isalnum() or ch in "_-.")):
                if self._is_safe_cut_prefix(buf[:pos]):
                    return pos
        return 0

    def feed(self, delta: str) -> tuple[str | None, str | None]:
        """Append raw `delta`. Returns `(append_delta, full_replace_text)` with at most one non-None."""
        if not delta:
            return None, None
        self._tail_raw += delta
        cut = self._find_safe_cut(self._tail_raw)
        committed_now = ""
        if cut > 0:
            committed_now = self._sanitize(self._tail_raw[:cut])
            self._tail_raw = self._tail_raw[cut:]
        safe_tail = self._safe_prefix(self._tail_raw)
        combined = committed_now + safe_tail
        if combined == self._tail_emitted:
            if cut > 0:
                self._committed.append(committed_now)
                self._tail_emitted = safe_tail
            return None, None
        if combined.startswith(self._tail_emitted):
            out_delta = combined[len(self._tail_emitted) :]
            if cut > 0:
                self._committed.append(committed_now)
                self._tail_emitted = safe_tail
            else:
                self._tail_emitted = combined
            return out_delta, None
        if cut > 0:
            self._committed.append(committed_now)
        self._tail_emitted = safe_tail
        return None, self.current_text()

    def current_text(self) -> str:
        return "".join(self._committed) + self._tail_emitted

    def finalize(self) -> str:
        if self._tail_raw:
            self._committed.append(self._sanitize(self._tail_raw))
            self._tail_raw = ""
            self._tail_emitted = ""
        return "".join(self._committed)

    def reset(self, full_raw: str) -> str:
        self._committed.clear()
        self._tail_raw = ""
        self._tail_emitted = ""
        if full_raw:
            self._tail_raw = full_raw
            cut = self._find_safe_cut(self._tail_raw)
            if cut > 0:
                self._committed.append(self._sanitize(self._tail_raw[:cut]))
                self._tail_raw = self._tail_raw[cut:]
            self._tail_emitted = self._safe_prefix(self._tail_raw)
        return self.current_text()


__all__ = ["IncrementalTextScrubber", "safe_stream_prefix", "sanitize_user_text"]
