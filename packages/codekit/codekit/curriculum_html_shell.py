"""Fixed Editorial Design System CSS shell, HTML assembler, and JS syntax + explorable lesson validator."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from html import escape
from html.parser import HTMLParser
from typing import Any

from codekit.curriculum_html import (
    SAFE_SECTION_ID_RE,
    validate_and_extract_explorable_html,
)

# Locked Warm-Paper (#F8F6F1) & Dark-Ink (#141318) Editorial Design System CSS shell
# Distilled from pilot 05a-prefix-kv-cache.html with explicit dark-mode button & control contrast fixes.
EDITORIAL_EXPLORABLE_CSS = """
:root {
  color-scheme: light;
  --bg: #F8F6F1; --stage: #FFFDF9; --surface: #F2EFE7; --surface-strong: #EAE4D8;
  --ink: #1E1B26; --ink-soft: #4A4458; --muted: #766E85; --rule: #DFD9CC;
  --hit: #137356; --hit-bg: #E5F4EE; --hit-border: #8CCFB8;
  --miss: #B9382C; --miss-bg: #FDECE9; --miss-border: #E8A097;
  --warn: #A16207; --warn-bg: #FEF6E0; --warn-border: #E5C470;
  --accent: #274C77; --accent-bg: #EBF1F8; --accent-border: #9EB8D8;
  --font-serif: "Songti SC", "Noto Serif SC", "STSong", Georgia, serif;
  --font-sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Segoe UI", sans-serif;
  --font-mono: "JetBrains Mono", "Cascadia Mono", Consolas, "SFMono-Regular", Menlo, monospace;
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --bg: #141318; --stage: #1C1B22; --surface: #23212B; --surface-strong: #2C2A36;
  --ink: #EDE9E0; --ink-soft: #C4BEB3; --muted: #8E8899; --rule: #312F3C;
  --hit: #52C79B; --hit-bg: #142B24; --hit-border: #28634E;
  --miss: #F08074; --miss-bg: #321A1A; --miss-border: #783530;
  --warn: #EAB348; --warn-bg: #2D2312; --warn-border: #6B501D;
  --accent: #7EB1E8; --accent-bg: #192434; --accent-border: #334F73;
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body { margin: 0; background: var(--bg); color: var(--ink); font: 16px/1.8 var(--font-sans); -webkit-font-smoothing: antialiased; }
body::before {
  content: ""; position: fixed; inset: 0; pointer-events: none; z-index: -1;
  background-image: radial-gradient(var(--rule) 1px, transparent 1px); background-size: 28px 28px; opacity: 0.28;
  mask-image: radial-gradient(ellipse 68% 92% at 50% 40%, transparent 55%, black 100%);
  -webkit-mask-image: radial-gradient(ellipse 68% 92% at 50% 40%, transparent 55%, black 100%);
}
button { font: inherit; color: var(--ink); background: var(--stage); border: 1px solid var(--rule); cursor: pointer; }
.topbar { position: sticky; top: 0; z-index: 30; background: color-mix(in srgb, var(--bg) 92%, transparent); backdrop-filter: blur(10px); border-bottom: 1px solid var(--rule); }
.topbar-inner { max-width: 920px; margin: 0 auto; padding: 11px 22px; display: flex; align-items: center; gap: 18px; }
.brand-mark { font: 600 13px/1 var(--font-mono); letter-spacing: 0.04em; color: var(--ink); white-space: nowrap; }
.nav-links { display: flex; gap: 16px; overflow-x: auto; scrollbar-width: none; font-size: 13px; }
.nav-links::-webkit-scrollbar { display: none; }
.nav-links a { color: var(--muted); text-decoration: none; white-space: nowrap; }
.nav-links a:hover { color: var(--ink); }
.spacer { flex: 1; }
.theme-btn { border-radius: 999px; padding: 5px 12px; font-size: 12.5px; background: var(--surface); color: var(--ink); }
main { max-width: 920px; margin: 0 auto; padding: 36px 22px 72px; }
.hero { padding-bottom: 28px; border-bottom: 1px solid var(--rule); margin-bottom: 36px; }
.hero-tag { font: 600 11.5px/1.4 var(--font-mono); letter-spacing: 0.08em; text-transform: uppercase; color: var(--accent); margin-bottom: 10px; }
h1 { margin: 0 0 14px; font: 700 clamp(26px, 4.2vw, 38px)/1.22 var(--font-serif); letter-spacing: -0.015em; }
.hero-lead { margin: 0 0 22px; color: var(--ink-soft); font-size: 16.5px; max-width: 72ch; }
.hero-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; }
.metric-item { background: var(--stage); border: 1px solid var(--rule); border-radius: 12px; padding: 14px 16px; }
.m-val { font: 700 22px/1.2 var(--font-mono); margin-bottom: 4px; color: var(--ink); }
.m-val.good { color: var(--hit); }
.m-val.warn { color: var(--warn); }
.m-val.bad { color: var(--miss); }
.m-val.accent { color: var(--accent); }
.m-label { font-size: 12.5px; line-height: 1.5; color: var(--muted); }
section { margin: 0 0 44px; scroll-margin-top: 64px; }
.act-kicker { font: 600 11.5px/1 var(--font-mono); letter-spacing: 0.08em; color: var(--muted); margin-bottom: 8px; }
h2 { margin: 0 0 14px; font: 700 clamp(21px, 3vw, 27px)/1.3 var(--font-serif); }
h3 { margin: 22px 0 10px; font: 600 16.5px/1.4 var(--font-sans); color: var(--ink); }
p { margin: 0 0 14px; color: var(--ink-soft); }
strong { color: var(--ink); }
code { font-family: var(--font-mono); font-size: 0.88em; background: var(--surface); padding: 1px 6px; border-radius: 5px; color: var(--ink); }
.stage { background: var(--stage); border: 1px solid var(--rule); border-radius: 14px; padding: 20px 22px; margin: 18px 0 22px; }
.stage-head { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
.stage-title { margin: 0; font: 600 15.5px/1.4 var(--font-sans); color: var(--ink); }
.stage-sub { margin: 0 0 14px; font-size: 13.5px; color: var(--muted); }
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 14px; }
.ctrl-btn { padding: 7px 13px; border-radius: 9px; font-size: 13px; font-weight: 600; background: var(--surface); color: var(--ink); border: 1px solid var(--rule); transition: border-color 0.14s, background 0.14s; }
.ctrl-btn:hover { border-color: var(--accent); }
.ctrl-btn.primary, .ctrl-btn.active { background: var(--accent); border-color: var(--accent); color: #FFFDF9; }
:root[data-theme="dark"] .ctrl-btn.primary, :root[data-theme="dark"] .ctrl-btn.active { color: #141318; }
.kpi-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; margin: 12px 0; }
.kpi { background: var(--surface); border: 1px solid var(--rule); border-radius: 10px; padding: 10px 12px; }
.kpi .k-label { font-size: 11.5px; color: var(--muted); }
.kpi .k-val { font: 700 19px/1.25 var(--font-mono); color: var(--ink); margin-top: 2px; }
.kpi .k-val.good { color: var(--hit); }
.kpi .k-val.bad { color: var(--miss); }
.kpi .k-val.warn { color: var(--warn); }
.range-row { display: flex; align-items: center; gap: 12px; margin: 10px 0; font-size: 13.5px; flex-wrap: wrap; }
.range-row input[type="range"] { flex: 1; min-width: 140px; accent-color: var(--accent); }
.token-strip { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0; }
.token-blk { padding: 8px 11px; border-radius: 9px; font-size: 12.5px; font-weight: 600; background: var(--surface); color: var(--ink); border: 1px solid var(--rule); text-align: left; }
.token-blk.hit { background: var(--hit-bg); border-color: var(--hit-border); color: var(--hit); }
.token-blk.miss { background: var(--miss-bg); border-color: var(--miss-border); color: var(--miss); }
.callout { padding: 13px 16px; border-radius: 10px; border: 1px solid var(--accent-border); background: var(--accent-bg); color: var(--ink); font-size: 14px; margin: 14px 0; }
.callout.is-warn { border-color: var(--warn-border); background: var(--warn-bg); }
.callout.is-hit { border-color: var(--hit-border); background: var(--hit-bg); }
.callout.is-miss { border-color: var(--miss-border); background: var(--miss-bg); }
.grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 14px; margin: 14px 0; }
.card { background: var(--stage); border: 1px solid var(--rule); border-radius: 12px; padding: 15px 17px; }
.funnel-layout { display: grid; grid-template-columns: minmax(210px, 0.9fr) minmax(0, 1.3fr); gap: 14px; }
.funnel-steps { display: flex; flex-direction: column; gap: 8px; }
.funnel-btn { width: 100%; text-align: left; padding: 11px 13px; border-radius: 10px; background: var(--surface); color: var(--ink); border: 1px solid var(--rule); display: flex; flex-direction: column; gap: 3px; }
.funnel-btn.active { background: var(--accent-bg); border-color: var(--accent-border); }
.funnel-btn .f-step { font: 600 11px/1.2 var(--font-mono); color: var(--muted); }
.funnel-btn .f-title { font-size: 13.5px; font-weight: 600; color: var(--ink); }
.funnel-detail { background: var(--surface); border: 1px solid var(--rule); border-radius: 12px; padding: 16px 18px; }
.detail-kv { display: grid; grid-template-columns: 88px 1fr; gap: 8px 12px; margin: 10px 0 0; font-size: 13.5px; }
.detail-kv dt { color: var(--muted); font-weight: 600; }
.detail-kv dd { margin: 0; color: var(--ink-soft); }
table.kv-table { width: 100%; border-collapse: collapse; margin: 14px 0; font-size: 13.5px; overflow-wrap: anywhere; }
table.kv-table th, table.kv-table td { padding: 9px 11px; border-bottom: 1px solid var(--rule); text-align: left; vertical-align: top; }
table.kv-table th { color: var(--muted); font-weight: 600; background: var(--surface); }
.ask-chip { display: inline-flex; align-items: center; gap: 5px; margin-top: 8px; padding: 5px 11px; border-radius: 999px; font-size: 12px; font-weight: 600; background: var(--accent-bg); border: 1px solid var(--accent-border); color: var(--accent); }
.source-anchor { margin-top: 26px; border: 1px dashed var(--rule); border-radius: 10px; padding: 11px 15px; background: var(--surface); font-size: 13px; color: var(--muted); }
.source-anchor summary { cursor: pointer; font-weight: 600; color: var(--ink-soft); }
.anchor-list { margin: 10px 0 0; padding-left: 18px; line-height: 1.7; font-family: var(--font-mono); font-size: 12px; }
footer { margin-top: 40px; padding-top: 16px; border-top: 1px solid var(--rule); display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; font-size: 12px; color: var(--muted); }
@media (max-width: 720px) {
  .topbar-inner { padding: 10px 14px; gap: 12px; }
  main { padding: 24px 14px 56px; }
  .stage { padding: 15px 14px; }
  .funnel-layout { grid-template-columns: 1fr; }
  .detail-kv { grid-template-columns: 1fr; gap: 4px; }
  table.kv-table { display: block; overflow-x: auto; -webkit-overflow-scrolling: touch; }
}
""".strip()

_VALID_CARD_KINDS = frozenset({"concept", "tradeoff", "code_mechanism", "failure_mode", "metric"})
_SCRIPT_END_RE = re.compile(r"</script", re.IGNORECASE)
_TONE_CLASSES = frozenset({"good", "warn", "bad", "accent"})
_MAX_SCRIPTS_TO_CHECK = 16
_REGEX_PREV_CHARS = frozenset("([{,;:!=?&|+-*%^~<>")
_REGEX_PREV_WORDS = frozenset({"return", "case", "throw", "typeof", "in", "of", "delete", "void", "new", "else"})
_LEFT_STRIP_RE = re.compile(
    r"border-left(?:-width|-color|-style)?\s*:|border-inline-start(?:-width|-color|-style)?\s*:"
    r"|box-shadow\s*:[^;\n]*\binset\s+(?:0\.[1-9]\d*|[1-9]\d*(?:\.\d+)?)(?:px|rem|em)\s+0(?:px|rem|em)?\b"
    r"|box-shadow\s*:[^;\n]*\b(?:0\.[1-9]\d*|[1-9]\d*(?:\.\d+)?)(?:px|rem|em)\s+0(?:px|rem|em)?\s+[^;\n]*\binset\b",
    re.IGNORECASE,
)
_DECORATIVE_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


class _ScriptCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._in_script = False
        self._buf: list[str] = []
        self.scripts: list[str] = []
        self.unclosed_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            self._in_script = True
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_script:
            body = "".join(self._buf).strip()
            if body:
                self.scripts.append(body)
            self._in_script = False
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._buf.append(data)

    def finalize(self) -> None:
        if self._in_script:
            self.unclosed_script = True
            body = ("".join(self._buf) + (getattr(self, "rawdata", "") or "")).strip()
            if body:
                self.scripts.append(body)
            self._in_script = False
            self._buf = []


def _check_js_brackets_python(js_code: str) -> str | None:
    """Fast pure-Python lexical balance fallback when Node.js is unavailable."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    closing = {")", "]", "}"}
    stack: list[str] = []
    i, n = 0, len(js_code)
    prev_sig = ""
    prev_word = ""
    while i < n:
        ch = js_code[i]
        nxt = js_code[i + 1] if i + 1 < n else ""
        if ch.isspace():
            i += 1
            continue
        if ch == "/" and nxt == "/":
            nl = js_code.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and nxt == "*":
            end = js_code.find("*/", i + 2)
            if end == -1:
                return "Unterminated /* block comment"
            i = end + 2
            continue
        if ch == "/" and (not prev_sig or prev_sig in _REGEX_PREV_CHARS or prev_word in _REGEX_PREV_WORDS):
            i += 1
            in_class = False
            while i < n:
                c = js_code[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    i += 1
                    while i < n and js_code[i].isalpha():
                        i += 1
                    break
                elif c == "\n":
                    return "Unterminated regex literal"
                i += 1
            else:
                return "Unterminated regex literal"
            prev_sig, prev_word = ")", ""
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                c = js_code[i]
                if c == "\\":
                    i += 2
                    continue
                if c == quote:
                    i += 1
                    break
                if c == "\n" and quote != "`":
                    return f"Unterminated string literal ({quote})"
                i += 1
            else:
                return f"Unterminated string literal ({quote})"
            prev_sig, prev_word = ")", ""
            continue
        if ch.isalpha() or ch in ("_", "$"):
            j = i + 1
            while j < n and (js_code[j].isalnum() or js_code[j] in ("_", "$")):
                j += 1
            prev_word = js_code[i:j]
            prev_sig = prev_word[-1]
            i = j
            continue
        if ch in pairs:
            stack.append(pairs[ch])
        elif ch in closing:
            if not stack or stack[-1] != ch:
                return f"Unexpected closing token '{ch}'"
            stack.pop()
        prev_sig, prev_word = ch, ""
        i += 1
    if stack:
        return f"Unclosed delimiter, expected '{stack[-1]}'"
    return None


def check_js_syntax(js_code: str) -> str | None:
    """Validate JS syntax without executing code (uses `node --check` when available, else lexical checker)."""
    code = (js_code or "").strip()
    if not code:
        return None
    lex_err = _check_js_brackets_python(code)
    node_bin = shutil.which("node")
    if not node_bin:
        return lex_err
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(code)
            tmp_path = tf.name
        proc = subprocess.run(
            [node_bin, "--check", tmp_path],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            err_lines = [ln.strip() for ln in (proc.stderr or proc.stdout or "").splitlines() if ln.strip()]
            return " | ".join(err_lines[:4])[:320] or (lex_err or "JavaScript syntax error")
        return None
    except Exception:
        return lex_err
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def assemble_explorable_html_from_spec(
    spec: dict[str, Any],
    *,
    anchor_summary: str | None = None,
) -> str:
    """Assemble a self-contained single-file HTML explorable lesson using the locked Editorial CSS shell."""
    title = str(spec.get("title") or "可探索精讲").strip()[:160]
    brand = str(spec.get("brand_mark") or "EXPLORABLE").strip()[:48]
    kicker = str(spec.get("kicker") or "INTERACTIVE ARCHITECTURE · 零源码可探索精讲").strip()[:120]
    lead = str(spec.get("lead") or "").strip()[:800]

    raw_metrics = spec.get("hero_metrics") if isinstance(spec.get("hero_metrics"), list) else []
    metrics_html_parts: list[str] = []
    for item in raw_metrics[:4]:
        if not isinstance(item, dict):
            continue
        val = escape(str(item.get("value") or "").strip()[:64])
        lbl = escape(str(item.get("label") or "").strip()[:180])
        tone = str(item.get("tone") or "").strip().lower()
        tone_cls = f" {tone}" if tone in _TONE_CLASSES else ""
        if val or lbl:
            metrics_html_parts.append(
                f'<div class="metric-item"><div class="m-val{tone_cls}">{val}</div><div class="m-label">{lbl}</div></div>'
            )
    metrics_block = f'<div class="hero-metrics">{"".join(metrics_html_parts)}</div>' if metrics_html_parts else ""

    raw_sections = spec.get("sections") if isinstance(spec.get("sections"), list) else []
    nav_links: list[str] = []
    section_blocks: list[str] = []
    used_ids: set[str] = set()
    for idx, sec in enumerate(raw_sections[:10], start=1):
        if not isinstance(sec, dict):
            continue
        cand_id = str(sec.get("id") or f"act-{idx}").strip()
        if not SAFE_SECTION_ID_RE.fullmatch(cand_id) or cand_id in used_ids:
            seq = idx
            while f"act-{seq}" in used_ids:
                seq += 1
            cand_id = f"act-{seq}"
        used_ids.add(cand_id)
        sec_title = str(sec.get("title") or f"第 {idx} 节").strip()[:140]
        nav_label = str(sec.get("nav_label") or f"{idx:02d} {sec_title[:14]}").strip()[:36]
        sec_kicker = str(sec.get("kicker") or f"ACT {idx:02d}").strip()[:48]
        body_frag = str(sec.get("body_html") or "").strip()
        nav_links.append(f'<a href="#{escape(cand_id)}">{escape(nav_label)}</a>')
        section_blocks.append(
            f'<section id="{escape(cand_id)}">\n'
            f'  <div class="act-kicker">{escape(sec_kicker)}</div>\n'
            f'  <h2>{escape(sec_title)}</h2>\n'
            f'  {body_frag}\n'
            f"</section>"
        )

    anchors = [str(a).strip() for a in (spec.get("source_anchors") or []) if isinstance(a, str) and a.strip()][:12]
    anchor_block = ""
    if anchors:
        li_items = "".join(f"<li>{escape(a[:240])}</li>" for a in anchors)
        summary_label = anchor_summary or "▸ 源码与证据锚点（默认折叠 · 按需核验）"
        anchor_block = (
            '<details class="source-anchor">'
            f"<summary>{escape(summary_label)}</summary>"
            f'<ul class="anchor-list">{li_items}</ul>'
            "</details>"
        )

    raw_js = str(spec.get("interactive_script") or "").strip()
    if raw_js and _SCRIPT_END_RE.search(raw_js):
        raw_js = _SCRIPT_END_RE.sub(r"<\/script", raw_js)
    script_block = f"<script>\n{raw_js}\n</script>" if raw_js else ""

    return (
        "<!doctype html>\n"
        '<html lang="zh-CN" data-theme="light">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{escape(title)}</title>\n"
        f"<style>\n{EDITORIAL_EXPLORABLE_CSS}\n</style>\n"
        "</head>\n"
        "<body>\n"
        '<nav class="topbar"><div class="topbar-inner">'
        f'<span class="brand-mark">{escape(brand)}</span>'
        f'<div class="nav-links">{"".join(nav_links)}</div>'
        '<span class="spacer"></span>'
        '<button type="button" class="theme-btn" id="themeToggle">深墨夜间</button>'
        "</div></nav>\n"
        "<main>\n"
        '  <header class="hero">\n'
        f'    <div class="hero-tag">{escape(kicker)}</div>\n'
        f"    <h1>{escape(title)}</h1>\n"
        f'    <p class="hero-lead">{escape(lead)}</p>\n'
        f"    {metrics_block}\n"
        "  </header>\n"
        f'  {"".join(section_blocks)}\n'
        f"  {anchor_block}\n"
        "  <footer><span>InterviewBuddy · Explorable Lesson</span>"
        "<span>100% 离线单文件 · 严格沙盒隔离</span></footer>\n"
        "</main>\n"
        f"{script_block}\n"
        "</body>\n"
        "</html>\n"
    )


def validate_explorable_lesson(
    lesson: dict[str, Any],
    *,
    min_sections: int = 2,
    min_cards: int = 2,
    strict_editorial: bool = True,
) -> dict[str, Any]:
    """Validate an AI-generated or submitted `html_explorable` curriculum lesson (security + JS syntax + v3 editorial + structure)."""
    errors: list[str] = []
    warnings: list[str] = []
    body_html = str(lesson.get("body_html") or "")
    html_res = validate_and_extract_explorable_html(body_html)
    for issue in html_res.issues:
        errors.append(f"[{issue.get('code', 'HTML_ERR')}] {issue.get('message', '')}")

    if strict_editorial and body_html:
        if _LEFT_STRIP_RE.search(body_html):
            errors.append(
                "[HTML_FORBIDDEN_LEFT_STRIP] 违反可交互精讲视觉铁律：禁止使用 border-left / border-inline-start / inset 左色条。"
            )
        if _DECORATIVE_EMOJI_RE.search(body_html):
            errors.append(
                "[HTML_FORBIDDEN_EMOJI] 违反可交互精讲视觉铁律：禁止使用 Emoji 装饰图标或列表符号。"
            )

    collector = _ScriptCollector()
    if body_html:
        try:
            collector.feed(body_html)
            collector.close()
            collector.finalize()
        except Exception as exc:
            errors.append(f"[HTML_PARSE_ERR] HTML 解析异常: {exc}")

    if collector.unclosed_script and not any("HTML_UNCLOSED_SCRIPT" in e for e in errors):
        errors.append("[HTML_UNCLOSED_SCRIPT] 存在未闭合的 <script> 标签。")
    if len(collector.scripts) > _MAX_SCRIPTS_TO_CHECK:
        errors.append(f"[HTML_TOO_MANY_SCRIPTS] 内联 <script> 数量超过上限 {_MAX_SCRIPTS_TO_CHECK}。")
    for idx, js_code in enumerate(collector.scripts[:_MAX_SCRIPTS_TO_CHECK], start=1):
        js_err = check_js_syntax(js_code)
        if js_err:
            errors.append(f"[JS_SYNTAX_ERROR] Script #{idx} 语法错误: {js_err}")

    if len(html_res.toc) < min_sections:
        errors.append(f"[HTML_TOC_TOO_FEW] 至少需要 {min_sections} 个章节标题（当前 {len(html_res.toc)} 个）。")
    if len(html_res.plain_text) < 200:
        errors.append(f"[HTML_CONTENT_THIN] 剥离样式脚本后的语义正文过短（当前 {len(html_res.plain_text)} 字，至少 200 字）。")
    if not collector.scripts:
        warnings.append("未检测到交互实验脚本（建议至少包含 1 个可操作交互实验）。")

    cards = lesson.get("cards") if isinstance(lesson.get("cards"), list) else []
    if len(cards) < min_cards:
        errors.append(f"[CARDS_TOO_FEW] 至少需要 {min_cards} 张 SRS 抽查卡片（当前 {len(cards)} 张）。")
    for idx, c in enumerate(cards, start=1):
        if not isinstance(c, dict):
            errors.append(f"[CARD_INVALID] 第 {idx} 张卡片不是对象。")
            continue
        for req in ("external_card_key", "question", "answer", "knowledge_point"):
            if not str(c.get(req) or "").strip():
                errors.append(f"[CARD_MISSING_FIELD] 第 {idx} 张卡片缺少 {req}。")
        ck = str(c.get("card_kind") or "concept")
        if ck not in _VALID_CARD_KINDS:
            errors.append(f"[CARD_BAD_KIND] 第 {idx} 张卡片 card_kind={ck!r} 非法。")

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "content_format": "html_explorable",
            "html_bytes": len(body_html.encode("utf-8", errors="ignore")),
            "semantic_chars": len(html_res.plain_text),
            "sections": len(html_res.toc),
            "scripts": len(collector.scripts),
            "cards": len(cards),
        },
    }


__all__ = [
    "EDITORIAL_EXPLORABLE_CSS",
    "assemble_explorable_html_from_spec",
    "check_js_syntax",
    "validate_explorable_lesson",
]
