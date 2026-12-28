"""Static security gate, semantic Markdown/TOC extractor, and sandboxed bridge renderer for HTML explorable lessons."""
from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

from codekit.curriculum_html_bridge import (
    EXPLORABLE_META_CSP,
    EXPLORABLE_SANDBOX_CSP,
    render_explorable_html_document,
)

MAX_EXPLORABLE_HTML_BYTES = 256 * 1024
MIN_EXPLORABLE_SEMANTIC_CHARS = 40
MAX_TOC_ITEMS = 24
EXPLORABLE_CONTENT_FORMATS = frozenset({"markdown", "html_explorable"})
SAFE_SECTION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")

_FORBIDDEN_TAGS = frozenset({
    "iframe", "frame", "frameset", "object", "embed", "applet",
    "base", "form", "link", "portal", "fencedframe",
})
_FORBIDDEN_SCRIPT_TYPES = frozenset({"importmap", "speculationrules"})
_FORBIDDEN_META_HTTP_EQUIV = frozenset({
    "refresh", "content-security-policy", "content-security-policy-report-only",
    "set-cookie", "location",
})
_URI_ATTRS = frozenset({
    "href", "src", "srcset", "xlink:href", "action", "formaction",
    "poster", "data", "cite", "background", "ping", "manifest", "longdesc",
})
_SAFE_DATA_IMAGE_RE = re.compile(r"^data:image/(png|jpeg|jpg|webp|gif|avif);base64,[A-Za-z0-9+/=\s]+$", re.IGNORECASE)
_CTRL_AND_WS_RE = re.compile(r"[\x00-\x20\x7f]+")
_UNSAFE_PG_CHARS_RE = re.compile(r"[\x00\ud800-\udfff]")
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_IMPORT_RE = re.compile(r"@import\b", re.IGNORECASE)
_CSS_FORBIDDEN_RE = re.compile(r"(?<![A-Za-z0-9_-])(?:expression\s*\(|-moz-binding\s*:|behavior\s*:)", re.IGNORECASE)
_CSS_URL_RE = re.compile(r"url\s*\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE | re.DOTALL)
_JS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_JS_UNICODE_ESC_RE = re.compile(r"\\u\{([0-9a-fA-F]{1,6})\}|\\u([0-9a-fA-F]{4})|\\x([0-9a-fA-F]{2})")
_ASCII_SLUG_RE = re.compile(r"[^a-z0-9]+")

_FORBIDDEN_JS_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("HTML_FORBIDDEN_JS_FRAME_ESCAPE", re.compile(r"\bwindow\s*\.\s*(top|parent|opener|frames|open)\b"), "禁止访问 window.top/parent/opener/frames/open"),
    ("HTML_FORBIDDEN_JS_FRAME_ESCAPE", re.compile(r"\b(self|globalThis)\s*\.\s*(top|parent|opener|frames|open|fetch|XMLHttpRequest|WebSocket)\b"), "禁止通过 self/globalThis 逃逸沙盒或发起网络请求"),
    ("HTML_FORBIDDEN_JS_FRAME_ESCAPE", re.compile(r"\b(top|parent|opener)\s*\.\s*(location|document|postMessage|window|frames|eval|fetch)\b"), "禁止访问父窗口或顶层窗口对象"),
    ("HTML_FORBIDDEN_JS_POSTMESSAGE", re.compile(r"\bpostMessage\s*\("), "禁止在讲义脚本中直接调用 postMessage（请使用声明式 data-ask-prompt 属性）"),
    ("HTML_FORBIDDEN_JS_COOKIE", re.compile(r"\bdocument\s*\.\s*(cookie|domain|write|writeln)\b"), "禁止访问 document.cookie/domain 或调用 document.write"),
    ("HTML_FORBIDDEN_JS_STORAGE", re.compile(r"\b(sessionStorage|indexedDB|cookieStore|caches)\b"), "禁止访问 sessionStorage/indexedDB/cookieStore/caches"),
    ("HTML_FORBIDDEN_JS_NETWORK", re.compile(r"\b(fetch|importScripts)\s*\(|\b(XMLHttpRequest|WebSocket|EventSource|RTCPeerConnection)\b"), "禁止发起外部网络请求或加载远端脚本"),
    ("HTML_FORBIDDEN_JS_NETWORK", re.compile(r"\bnavigator\s*\.\s*(sendBeacon|clipboard|credentials|serviceWorker)\b"), "禁止调用 navigator.sendBeacon/clipboard/credentials/serviceWorker"),
    ("HTML_FORBIDDEN_JS_IMPORT", re.compile(r"\bimport\s*\(|^\s*import\s+(?:[^;]*\bfrom\b|['\"])", re.MULTILINE), "禁止动态或静态模块 import"),
    ("HTML_FORBIDDEN_JS_WORKER", re.compile(r"\bnew\s+(Worker|SharedWorker)\b"), "禁止创建 Worker/SharedWorker"),
    ("HTML_FORBIDDEN_JS_EVAL", re.compile(r"\beval\s*\(|\bnew\s+Function\b|\bFunction\s*\(|\bset(Timeout|Interval)\s*\(\s*['\"`]"), "禁止 eval/Function 或字符串定时器动态执行"),
    ("HTML_FORBIDDEN_JS_NAV", re.compile(r"\b(?:window\s*\.\s*|document\s*\.\s*)?location\s*(?:\.|=)|\bhistory\s*\.\s*(pushState|replaceState)\b"), "禁止修改页面导航或历史记录"),
    ("HTML_FORBIDDEN_JS_BRACKET", re.compile(r"\[\s*['\"`](top|parent|opener|cookie|postMessage|fetch|eval|Function|XMLHttpRequest|WebSocket|location)['\"`]\s*\]"), "禁止通过字符串索引访问受限全局属性"),
    ("HTML_EXTERNAL_URL_IN_SCRIPT", re.compile(r"(?:https?|wss?|ftp)://", re.IGNORECASE), "禁止在脚本中硬编码外链 URL"),
)

_SKIP_SEMANTIC_TAGS = frozenset({"script", "style", "svg", "noscript", "template", "nav"})
_BLOCK_BREAK_TAGS = frozenset({
    "section", "article", "header", "footer", "main", "aside", "div",
    "p", "li", "tr", "dt", "dd", "blockquote", "pre", "details", "summary", "br", "hr",
})
_HEADING_TAGS = frozenset({"h1", "h2", "h3"})


@dataclass(frozen=True)
class ExplorableHtmlResult:
    valid: bool
    title: str
    plain_text: str
    toc: list[dict[str, Any]]
    issues: list[dict[str, Any]]


def _decode_js_escapes(code: str) -> str:
    def _sub(match: re.Match[str]) -> str:
        hex_val = match.group(1) or match.group(2) or match.group(3)
        try:
            cp = int(hex_val, 16)
            return chr(cp) if 0 <= cp <= 0x10FFFF else match.group(0)
        except ValueError:
            return match.group(0)

    return _JS_UNICODE_ESC_RE.sub(_sub, code)


def _check_css(css_text: str, add_err: Any, *, source: str) -> None:
    cleaned = _CSS_COMMENT_RE.sub(" ", css_text or "")
    if _CSS_IMPORT_RE.search(cleaned):
        add_err("HTML_CSS_IMPORT", f"{source} 禁止使用 @import 引入外部样式。")
    if _CSS_FORBIDDEN_RE.search(cleaned):
        add_err("HTML_FORBIDDEN_CSS", f"{source} 包含禁止的 CSS 表达式/行为绑定。")
    for match in _CSS_URL_RE.finditer(cleaned):
        raw_url = (match.group(2) or "").strip()
        compact = _CTRL_AND_WS_RE.sub("", raw_url)
        if not compact or compact.startswith("#"):
            continue
        if _SAFE_DATA_IMAGE_RE.match(raw_url):
            continue
        add_err("HTML_EXTERNAL_CSS_URL", f"{source} 禁止引用外链或非图片 data URL: {raw_url[:80]}")


def _check_script(js_text: str, add_err: Any) -> None:
    candidates = [js_text]
    decoded = _decode_js_escapes(_JS_COMMENT_RE.sub(" ", js_text))
    if decoded != js_text:
        candidates.append(decoded)
    seen_codes: set[str] = set()
    for candidate in candidates:
        for code, pattern, msg in _FORBIDDEN_JS_PATTERNS:
            if code in seen_codes:
                continue
            if pattern.search(candidate):
                seen_codes.add(code)
                add_err(code, msg)


def _check_uri_attr(tag: str, attr: str, value: str, add_err: Any) -> None:
    raw = (value or "").strip()
    if not raw:
        return
    if attr == "srcset":
        parts = [p.strip().split()[0] for p in raw.split(",") if p.strip()]
    else:
        parts = [raw]
    for item in parts:
        compact = _CTRL_AND_WS_RE.sub("", item)
        lower = compact.lower()
        if not lower or lower.startswith("#"):
            continue
        if lower.startswith(("javascript:", "vbscript:", "file:", "blob:", "filesystem:")):
            add_err("HTML_FORBIDDEN_URI_SCHEME", f"<{tag} {attr}> 禁止危险协议: {item[:64]}")
            continue
        if lower.startswith("data:"):
            if attr in ("src", "poster", "srcset") and _SAFE_DATA_IMAGE_RE.match(item):
                continue
            add_err("HTML_FORBIDDEN_DATA_URI", f"<{tag} {attr}> 仅允许图片 base64 data URI: {item[:64]}")
            continue
        if lower.startswith(("http://", "https://", "ws://", "wss://", "ftp://", "//")):
            add_err("HTML_EXTERNAL_URL", f"<{tag} {attr}> 禁止引用外部 URL: {item[:80]}")
            continue
        if attr in ("src", "href", "action", "formaction", "poster", "srcset", "data", "xlink:href"):
            add_err("HTML_EXTERNAL_URL", f"<{tag} {attr}> 仅允许页内 #anchor 链接，禁止相对/外部资源地址: {item[:80]}")


class _ExplorableHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.issues: list[dict[str, Any]] = []
        self._seen_issue_keys: set[tuple[str, str]] = set()
        self._in_style = False
        self._in_script = False
        self._in_title = False
        self._style_buf: list[str] = []
        self._script_buf: list[str] = []
        self._title_buf: list[str] = []
        self._skip_depth = 0
        self._skip_stack: list[str] = []
        self._section_stack: list[str | None] = []
        self._used_section_ids: set[str] = set()
        self._heading_tag: str | None = None
        self._heading_id: str | None = None
        self._heading_buf: list[str] = []
        self._heading_ordinal = 0
        self._first_h1 = ""
        self._md_chunks: list[str] = []
        self._table_cell_open = False

    def add_err(self, code: str, message: str) -> None:
        key = (code, message)
        if key in self._seen_issue_keys or len(self.issues) >= 30:
            return
        self._seen_issue_keys.add(key)
        self.issues.append({"severity": "error", "code": code, "message": message})

    def _next_section_id(self, candidate: str | None, clean_title: str) -> str:
        self._heading_ordinal += 1
        base = candidate if (candidate and SAFE_SECTION_ID_RE.fullmatch(candidate)) else None
        if base is None:
            slug = _ASCII_SLUG_RE.sub("_", clean_title.lower()).strip("_")[:40]
            base = f"sec_{self._heading_ordinal}_{slug}" if slug else f"sec_{self._heading_ordinal}"
        out = base
        suffix = 2
        while out in self._used_section_ids:
            out = f"{base}_{suffix}"
            suffix += 1
        self._used_section_ids.add(out)
        return out

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map: dict[str, str] = {}
        for raw_k, raw_v in attrs:
            k = (raw_k or "").strip().lower()
            v = raw_v or ""
            attr_map[k] = v
            if k.startswith("on"):
                self.add_err("HTML_INLINE_EVENT_HANDLER", f"<{t}> 禁止内联事件处理器属性 {k}=")
            elif k in _URI_ATTRS:
                _check_uri_attr(t, k, v, self.add_err)
            elif k == "style":
                _check_css(v, self.add_err, source=f"<{t} style>")

        if t in _FORBIDDEN_TAGS:
            self.add_err("HTML_FORBIDDEN_TAG", f"禁止使用 <{t}> 标签。")
        if t == "meta":
            heq = attr_map.get("http-equiv", "").strip().lower()
            if heq in _FORBIDDEN_META_HTTP_EQUIV:
                self.add_err("HTML_FORBIDDEN_META", f"禁止使用 <meta http-equiv=\"{heq}\">。")
        if t == "script":
            if "src" in attr_map:
                self.add_err("HTML_EXTERNAL_SCRIPT", "禁止使用 <script src=...> 加载外部脚本。")
            stype = attr_map.get("type", "").strip().lower().split(";", 1)[0].strip()
            if stype in _FORBIDDEN_SCRIPT_TYPES:
                self.add_err("HTML_FORBIDDEN_SCRIPT_TYPE", f"禁止脚本类型 type=\"{stype}\"。")
            self._in_script = True
            self._script_buf = []
        elif t == "style":
            self._in_style = True
            self._style_buf = []
        elif t == "title":
            self._in_title = True
            self._title_buf = []

        if t in _SKIP_SEMANTIC_TAGS:
            self._skip_depth += 1
            self._skip_stack.append(t)
            return

        if t == "section":
            sec_id = attr_map.get("id", "").strip() or attr_map.get("data-section", "").strip() or None
            self._section_stack.append(sec_id)

        if self._skip_depth > 0:
            return

        if t in _HEADING_TAGS:
            self._heading_tag = t
            self._heading_buf = []
            own_id = attr_map.get("id", "").strip() or None
            enclosing_id = next((s for s in reversed(self._section_stack) if s and s not in self._used_section_ids), None)
            self._heading_id = own_id or (enclosing_id if t == "h2" else None)
            self._md_chunks.append("\n\n")
        elif t == "li":
            self._md_chunks.append("\n- ")
        elif t in ("td", "th"):
            if self._table_cell_open:
                self._md_chunks.append(" | ")
            self._table_cell_open = True
        elif t == "tr":
            self._table_cell_open = False
            self._md_chunks.append("\n")
        elif t in _BLOCK_BREAK_TAGS:
            self._md_chunks.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "script" and self._in_script:
            _check_script("".join(self._script_buf), self.add_err)
            self._in_script = False
            self._script_buf = []
        elif t == "style" and self._in_style:
            _check_css("".join(self._style_buf), self.add_err, source="<style>")
            self._in_style = False
            self._style_buf = []
        elif t == "title" and self._in_title:
            self._in_title = False

        if self._skip_depth > 0 and self._skip_stack and self._skip_stack[-1] == t:
            self._skip_stack.pop()
            self._skip_depth -= 1
            return

        if t == "section" and self._section_stack:
            self._section_stack.pop()

        if self._skip_depth > 0:
            return

        if t in _HEADING_TAGS and self._heading_tag == t:
            heading_text = re.sub(r"\s+", " ", "".join(self._heading_buf)).strip()
            if heading_text:
                if t == "h1":
                    if not self._first_h1:
                        self._first_h1 = heading_text
                    self._md_chunks.append(f"# {heading_text}\n\n")
                else:
                    hashes = "##" if t == "h2" else "###"
                    sec_id = self._next_section_id(self._heading_id, heading_text)
                    self._md_chunks.append(f"{hashes} {heading_text} {{#{sec_id}}}\n\n")
            self._heading_tag = None
            self._heading_id = None
            self._heading_buf = []
        elif t == "tr":
            self._table_cell_open = False
        elif t in ("p", "blockquote", "pre", "summary", "details", "section"):
            self._md_chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._script_buf.append(data)
            return
        if self._in_style:
            self._style_buf.append(data)
            return
        if self._in_title:
            self._title_buf.append(data)
            return
        if self._skip_depth > 0:
            return
        if self._heading_tag is not None:
            self._heading_buf.append(data)
            return
        if data:
            self._md_chunks.append(data)

    def finalize(self) -> None:
        """Fail closed on unclosed <script>/<style> blocks at EOF and scan residual buffers."""
        tail = getattr(self, "rawdata", "") or ""
        if self._in_script:
            self.add_err("HTML_UNCLOSED_SCRIPT", "存在未闭合的 <script> 标签，拒绝入库。")
            _check_script("".join(self._script_buf) + tail, self.add_err)
            self._in_script = False
            self._script_buf = []
        if self._in_style:
            self.add_err("HTML_UNCLOSED_STYLE", "存在未闭合的 <style> 标签，拒绝入库。")
            _check_css("".join(self._style_buf) + tail, self.add_err, source="<style>")
            self._in_style = False
            self._style_buf = []

    def build_plain_markdown(self) -> tuple[str, str]:
        title = re.sub(r"\s+", " ", "".join(self._title_buf)).strip() or self._first_h1
        raw = "".join(self._md_chunks)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        compacted: list[str] = []
        blank_run = 0
        for line in lines:
            if not line:
                blank_run += 1
                if blank_run <= 1 and compacted:
                    compacted.append("")
                continue
            blank_run = 0
            compacted.append(line)
        return title[:160], "\n".join(compacted).strip()


def _extract_markdown_toc(markdown: str) -> list[dict[str, Any]]:
    heading_re = re.compile(r"^(#{2,3})\s+(.+?)\s*\{#([A-Za-z0-9][A-Za-z0-9_.-]{0,79})\}\s*$")
    lines = markdown.splitlines()
    hits: list[tuple[int, int, str, str]] = []
    for idx, line in enumerate(lines):
        m = heading_re.match(line)
        if m:
            hits.append((idx, len(m.group(1)), m.group(3), m.group(2).strip()))
    toc: list[dict[str, Any]] = []
    total = len(lines)
    for pos, (start_idx, level, sec_id, title) in enumerate(hits[:MAX_TOC_ITEMS]):
        end_idx = total
        for next_idx, next_level, _, _ in hits[pos + 1 :]:
            if next_level <= level:
                end_idx = next_idx
                break
        body = "\n".join(lines[start_idx:end_idx]).strip()
        toc.append({
            "section_id": sec_id,
            "title": title[:120],
            "level": level,
            "start_line": start_idx + 1,
            "end_line": end_idx,
            "char_count": len(body),
        })
    return toc


def validate_and_extract_explorable_html(raw_html: str) -> ExplorableHtmlResult:
    """Run static security gate + extract pure semantic Markdown and TOC from an HTML lesson."""
    if not isinstance(raw_html, str) or not raw_html.strip():
        return ExplorableHtmlResult(
            valid=False,
            title="",
            plain_text="",
            toc=[],
            issues=[{"severity": "error", "code": "HTML_EMPTY", "message": "HTML 讲义内容不能为空。"}],
        )
    if _UNSAFE_PG_CHARS_RE.search(raw_html):
        return ExplorableHtmlResult(
            valid=False,
            title="",
            plain_text="",
            toc=[],
            issues=[{"severity": "error", "code": "HTML_INVALID_CHARS", "message": "HTML 含非法空字节或无效 Unicode 代理字符。"}],
        )
    byte_size = len(raw_html.encode("utf-8", errors="strict"))
    if byte_size > MAX_EXPLORABLE_HTML_BYTES:
        return ExplorableHtmlResult(
            valid=False,
            title="",
            plain_text="",
            toc=[],
            issues=[{
                "severity": "error",
                "code": "HTML_TOO_LARGE",
                "message": f"单讲 HTML 体积 {byte_size} B 超过上限 {MAX_EXPLORABLE_HTML_BYTES} B（256 KB）。",
            }],
        )

    parser = _ExplorableHtmlParser()
    parser.feed(raw_html)
    parser.close()
    parser.finalize()
    title, plain_text = parser.build_plain_markdown()
    if len(plain_text) < MIN_EXPLORABLE_SEMANTIC_CHARS:
        parser.add_err(
            "HTML_SEMANTIC_TOO_SHORT",
            f"剥离样式与脚本后的纯语义正文仅 {len(plain_text)} 字符（至少需 {MIN_EXPLORABLE_SEMANTIC_CHARS} 字符）。",
        )
    toc = _extract_markdown_toc(plain_text)
    return ExplorableHtmlResult(
        valid=len(parser.issues) == 0,
        title=title,
        plain_text=plain_text,
        toc=toc,
        issues=parser.issues,
    )


__all__ = [
    "EXPLORABLE_CONTENT_FORMATS",
    "EXPLORABLE_META_CSP",
    "EXPLORABLE_SANDBOX_CSP",
    "MAX_EXPLORABLE_HTML_BYTES",
    "MIN_EXPLORABLE_SEMANTIC_CHARS",
    "SAFE_SECTION_ID_RE",
    "ExplorableHtmlResult",
    "render_explorable_html_document",
    "validate_and_extract_explorable_html",
]
