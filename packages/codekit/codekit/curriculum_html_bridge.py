"""Sandboxed iframe CSP constants and postMessage bridge injector for HTML explorable lessons."""
from __future__ import annotations

from html.parser import HTMLParser

EXPLORABLE_SANDBOX_CSP = (
    "sandbox allow-scripts; "
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data:; "
    "font-src data:; "
    "connect-src 'none'; "
    "form-action 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'self'"
)
EXPLORABLE_META_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data:; "
    "font-src data:; "
    "connect-src 'none'; "
    "form-action 'none'; "
    "base-uri 'none'"
)

class _InjectionPointFinder(HTMLParser):
    """Locate true top-level <head>, </head>, and </body> offsets outside comments/script/style."""

    def __init__(self, doc: str) -> None:
        super().__init__(convert_charrefs=False)
        self._doc = doc
        starts = [0]
        idx = doc.find("\n")
        while idx != -1:
            starts.append(idx + 1)
            idx = doc.find("\n", idx + 1)
        self._line_starts = starts
        self.head_open_end: int | None = None
        self.head_close_start: int | None = None
        self.body_close_start: int | None = None

    def _offset(self) -> int:
        line, col = self.getpos()
        base = self._line_starts[line - 1] if 1 <= line <= len(self._line_starts) else len(self._doc)
        return min(len(self._doc), base + col)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "head" and self.head_open_end is None:
            raw = self.get_starttag_text() or "<head>"
            self.head_open_end = min(len(self._doc), self._offset() + len(raw))

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low == "head" and self.head_close_start is None:
            self.head_close_start = self._offset()
        elif low == "body":
            self.body_close_start = self._offset()


def _build_bridge_script(theme: str) -> str:
    safe_theme = "dark" if theme == "dark" else "light"
    return (
        '<script data-cp-bridge="1">'
        "(function(){"
        "var SEC_RE=/^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/;"
        "var root=document.documentElement;"
        "function applyTheme(t){var next=(t==='dark')?'dark':'light';root.setAttribute('data-theme',next);"
        "var btn=document.getElementById('themeToggle');if(btn){btn.textContent=next==='dark'?'暖纸日间':'深墨夜间';}}"
        f"applyTheme('{safe_theme}');"
        "function post(msg){try{window.parent.postMessage(msg,'*');}catch(e){}}"
        "function findSectionId(node){"
        "var el=(node&&node.nodeType===1)?node:(node?node.parentElement:null);"
        "while(el){var v=el.getAttribute('data-section')||el.id;"
        "if(v&&SEC_RE.test(v)&&/^(SECTION|H2|H3|ARTICLE)$/.test(el.tagName))return v;el=el.parentElement;}"
        "return null;}"
        "var selTimer=null;"
        "function emitSelection(){"
        "var s=window.getSelection&&window.getSelection();"
        "if(!s||s.isCollapsed||s.rangeCount===0){post({type:'cp:selection-clear'});return;}"
        "var txt=String(s.toString()||'').trim();"
        "if(txt.length<2){post({type:'cp:selection-clear'});return;}"
        "var r=s.getRangeAt(0).getBoundingClientRect();"
        "if(!r||(r.width===0&&r.height===0)){post({type:'cp:selection-clear'});return;}"
        "post({type:'cp:selection',text:txt.slice(0,900),sectionId:findSectionId(s.anchorNode),"
        "rect:{top:Math.round(r.top),bottom:Math.round(r.bottom),left:Math.round(r.left),"
        "right:Math.round(r.right),width:Math.round(r.width),height:Math.round(r.height)}});}"
        "function scheduleSel(ms){if(selTimer)clearTimeout(selTimer);selTimer=setTimeout(emitSelection,ms);}"
        "document.addEventListener('mouseup',function(){scheduleSel(20);});"
        "document.addEventListener('touchend',function(){scheduleSel(120);},{passive:true});"
        "document.addEventListener('selectionchange',function(){scheduleSel(160);});"
        "document.addEventListener('keyup',function(e){if(e.key==='Escape'){post({type:'cp:selection-clear'});}else if(e.shiftKey){emitSelection();}});"
        "window.addEventListener('scroll',function(){post({type:'cp:selection-clear'});},{passive:true});"
        "document.addEventListener('click',function(e){"
        "if(!e.isTrusted)return;"
        "var t=e.target&&e.target.closest?e.target.closest('[data-ask-prompt]'):null;"
        "if(!t)return;var p=String(t.getAttribute('data-ask-prompt')||'').trim();"
        "if(p){post({type:'cp:ask',text:p.slice(0,900),sectionId:findSectionId(t)});}});"
        "window.addEventListener('message',function(ev){"
        "if(ev.source!==window.parent||!ev.data||typeof ev.data!=='object')return;"
        "var d=ev.data;"
        "if(d.type==='cp:theme'&&(d.theme==='dark'||d.theme==='light')){applyTheme(d.theme);return;}"
        "if(d.type==='cp:clear-selection'){try{var s=window.getSelection();if(s)s.removeAllRanges();}catch(e){}return;}"
        "if(d.type==='cp:scroll-section'&&typeof d.sectionId==='string'&&SEC_RE.test(d.sectionId)){"
        "var el=document.getElementById(d.sectionId)||document.querySelector('[data-section=\"'+d.sectionId+'\"]');"
        "if(el){el.scrollIntoView({behavior:'smooth',block:'start'});"
        "el.classList.add('cp-bridge-sec-flash');setTimeout(function(){el.classList.remove('cp-bridge-sec-flash');},1800);}}});"
        "if(typeof IntersectionObserver!=='undefined'){"
        "var secs=Array.prototype.slice.call(document.querySelectorAll('section[id],h2[id],h3[id]'));"
        "if(secs.length){var lastSec=null;var io=new IntersectionObserver(function(entries){"
        "var vis=entries.filter(function(e){return e.isIntersecting;}).sort(function(a,b){return a.boundingClientRect.top-b.boundingClientRect.top;});"
        "if(!vis.length)return;var id=vis[0].target.id;"
        "if(id&&SEC_RE.test(id)&&id!==lastSec){lastSec=id;post({type:'cp:section-visible',sectionId:id});}"
        "},{rootMargin:'-8% 0px -74% 0px',threshold:[0,1]});"
        "secs.forEach(function(el){if(el.id&&SEC_RE.test(el.id))io.observe(el);});}}"
        "function reportHeight(){post({type:'cp:ready',height:Math.max(root.scrollHeight||0,document.body?document.body.scrollHeight:0)});}"
        "if(document.readyState==='complete'){reportHeight();}else{window.addEventListener('load',reportHeight);}"
        "})();"
        "</script>"
    )


def render_explorable_html_document(
    raw_html: str,
    *,
    initial_theme: str = "light",
    hide_builtin_theme_toggle: bool = True,
) -> str:
    """Inject defense-in-depth meta CSP, host theme boot, and postMessage bridge into validated HTML."""
    safe_theme = "dark" if initial_theme == "dark" else "light"
    meta_csp = f'<meta http-equiv="Content-Security-Policy" content="{EXPLORABLE_META_CSP}">'
    hide_css = "#themeToggle,[data-cp-theme-toggle]{display:none!important;}" if hide_builtin_theme_toggle else ""
    head_tail = (
        f'<style data-cp-bridge="1">{hide_css}'
        ".cp-bridge-sec-flash{outline:2px solid var(--accent,#274C77);outline-offset:6px;"
        "border-radius:8px;transition:outline-color .4s ease;}</style>"
        f"<script data-cp-bridge=\"1\">document.documentElement.setAttribute('data-theme','{safe_theme}');</script>"
    )
    bridge_script = _build_bridge_script(safe_theme)

    finder = _InjectionPointFinder(raw_html)
    finder.feed(raw_html)
    finder.close()

    # Apply insertions from right to left so earlier offsets never shift later insertion points.
    insertions: list[tuple[int, str]] = []
    if finder.head_open_end is not None:
        insertions.append((finder.head_open_end, "\n" + meta_csp))
    else:
        insertions.append((0, meta_csp + "\n"))

    if finder.head_close_start is not None:
        insertions.append((finder.head_close_start, head_tail + "\n"))
    elif finder.head_open_end is not None:
        insertions.append((finder.head_open_end, "\n" + head_tail))
    else:
        insertions.append((0, head_tail + "\n"))

    if finder.body_close_start is not None:
        insertions.append((finder.body_close_start, bridge_script + "\n"))
    else:
        insertions.append((len(raw_html), "\n" + bridge_script))

    doc = raw_html
    for pos, snippet in sorted(insertions, key=lambda item: item[0], reverse=True):
        doc = doc[:pos] + snippet + doc[pos:]
    return doc


__all__ = [
    "EXPLORABLE_META_CSP",
    "EXPLORABLE_SANDBOX_CSP",
    "render_explorable_html_document",
]
