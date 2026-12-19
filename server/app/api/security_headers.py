"""Production security headers and strict CSP pure-ASGI middleware (H5)."""
from __future__ import annotations

import base64
import hashlib
from collections.abc import Sequence
from html.parser import HTMLParser
from pathlib import Path

from starlette.datastructures import MutableHeaders

# Exact SHA-256 hashes of `web/index.html`'s inline theme-init boot <script>:
# - LF form: canonical per WHATWG HTML5 §13.2.3.5 newline normalization (browsers)
# - CRLF form: raw Windows checkout bytes
DEFAULT_THEME_BOOT_SCRIPT_HASHES: tuple[str, ...] = (
    "'sha256-TX6zoljIvV4SDDcres25h4DTgK/e40gpB8GTxil6ENQ='",
    "'sha256-swNbhyb610XgEXUD2h0czERg0fvIctkbB3AJEaAV3DY='",
)

_EXECUTABLE_SCRIPT_TYPES = frozenset({"", "text/javascript", "application/javascript", "module"})

DEFENSE_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
    # Keep microphone allowed for Voice Mock while blocking unused device APIs.
    ("Permissions-Policy", "camera=(), geolocation=(), payment=(), usb=()"),
)


def compute_script_sha256(script_body: str) -> str:
    """Return a CSP3 quoted ``'sha256-...'`` token for ``script_body``."""
    digest = hashlib.sha256(script_body.encode("utf-8")).digest()
    return f"'sha256-{base64.b64encode(digest).decode('ascii')}'"


class _InlineScriptExtractor(HTMLParser):
    """Collect text bodies of executable inline ``<script>`` tags (no ``src``)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._in_inline_script = False
        self._buf: list[str] = []
        self.scripts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "script":
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if "src" in attr_map:
            return
        script_type = attr_map.get("type", "").strip().lower().split(";", 1)[0].strip()
        if script_type not in _EXECUTABLE_SCRIPT_TYPES:
            return
        self._in_inline_script = True
        self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_inline_script:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_inline_script:
            body = "".join(self._buf)
            if body:
                self.scripts.append(body)
            self._in_inline_script = False
            self._buf = []


def extract_inline_script_hashes(html_text: str) -> tuple[str, ...]:
    """Compute CSP3 SHA-256 tokens for all inline executable ``<script>`` tags in ``html_text``."""
    parser = _InlineScriptExtractor()
    parser.feed(html_text)
    parser.close()
    seen: list[str] = []
    for body in parser.scripts:
        lf_body = body.replace("\r\n", "\n").replace("\r", "\n")
        for candidate in (lf_body, body):
            token = compute_script_sha256(candidate)
            if token not in seen:
                seen.append(token)
    return tuple(seen)


def build_csp_header(script_hashes: Sequence[str] = DEFAULT_THEME_BOOT_SCRIPT_HASHES) -> str:
    """Build strict, production-safe Content-Security-Policy without unsafe-inline/unsafe-eval scripts."""
    unique_hashes: list[str] = []
    for token in script_hashes:
        cleaned = token.strip()
        if cleaned and cleaned not in unique_hashes:
            unique_hashes.append(cleaned)
    script_tokens = ["'self'", "'wasm-unsafe-eval'", *unique_hashes]
    directives = (
        "default-src 'self'",
        "base-uri 'self'",
        "object-src 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
        f"script-src {' '.join(script_tokens)}",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "media-src 'self' blob: data:",
        "worker-src 'self' blob:",
        "frame-src 'self' blob:",
        "connect-src 'self' ws: wss: http://127.0.0.1:* http://localhost:* https:",
    )
    return "; ".join(directives)


class SecurityHeadersMiddleware:
    """Pure-ASGI outermost header middleware adding strict CSP & defense headers.

    - Leaves WebSocket and lifespan scopes untouched.
    - Never buffers SSE or streaming bodies; only injects headers on ``http.response.start``.
    - Uses ``setdefault`` so explicit per-route headers (and CORS headers) are preserved.
    - Dynamically computes SHA-256 hashes from ``static_dir/index.html`` when present
      (cached by file mtime/size), falling back to ``DEFAULT_THEME_BOOT_SCRIPT_HASHES``.
    """

    def __init__(
        self,
        app,
        *,
        static_dir: str | Path | None = None,
        csp_override: str | None = None,
    ) -> None:
        self.app = app
        self._index_html: Path | None = (Path(static_dir).resolve() / "index.html") if static_dir else None
        self._csp_override = csp_override
        self._default_csp = csp_override or build_csp_header(DEFAULT_THEME_BOOT_SCRIPT_HASHES)
        self._cached_stat: tuple[int, int] | None = None
        self._cached_csp: str = self._default_csp

    def _resolve_csp(self) -> str:
        if self._csp_override is not None or self._index_html is None:
            return self._default_csp
        try:
            st = self._index_html.stat()
        except OSError:
            return self._default_csp
        stat_key = (st.st_mtime_ns, st.st_size)
        if stat_key == self._cached_stat:
            return self._cached_csp
        try:
            html_text = self._index_html.read_bytes().decode("utf-8", errors="ignore")
        except OSError:
            return self._default_csp
        dynamic_hashes = extract_inline_script_hashes(html_text)
        merged = (*dynamic_hashes, *DEFAULT_THEME_BOOT_SCRIPT_HASHES)
        csp = build_csp_header(merged)
        self._cached_stat = stat_key
        self._cached_csp = csp
        return csp

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        csp_value = self._resolve_csp()

        async def send_with_security_headers(message):
            if message.get("type") == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("Content-Security-Policy", csp_value)
                for header_name, header_value in DEFENSE_HEADERS:
                    headers.setdefault(header_name, header_value)
            await send(message)

        return await self.app(scope, receive, send_with_security_headers)
