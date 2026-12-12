#!/usr/bin/env node
// portal/build.mjs —— agent-interview.icu 公共知识门户 · 零依赖静态构建 (v3 Editorial Paper & Ink)
// 用法: node portal/build.mjs
// 输入: portal/content/**/*.md (frontmatter + markdown)
//       web/src/data/bank.json (公开面试题子集 64 题)
// 输出: portal/dist/ (简体中文 / 英文静态页面、搜索索引、网站地图)
import { readFileSync, writeFileSync, mkdirSync, readdirSync, statSync, existsSync } from 'node:fs';
import { join, relative, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = join(__dirname, '..');
const CONTENT = join(__dirname, 'content');
const DIST = process.env.PORTAL_DIST || join(__dirname, 'dist');
const BANK = join(ROOT, 'web', 'src', 'data', 'bank.json');
const SITE = 'https://agent-interview.icu';
const FUNNEL_ORIGIN = 'https://interview-buddy.com';
const PUBLIC_QUESTION_LIMIT = 64;
const LANGUAGES = ['zh-CN', 'en'];
const localePath = (language, page) => language === 'en' ? '/en' + page : page;
const fill = (message, values) => String(message || '').replace(/\{(\w+)\}/g, (token, key) => values[key] ?? token);

function loadLocale(language) {
  const copy = JSON.parse(readFileSync(join(__dirname, 'locales', language + '.json'), 'utf8'));
  const formatter = new Intl.DateTimeFormat(language, { dateStyle: 'medium', timeZone: 'UTC' });
  const number = new Intl.NumberFormat(language);
  const date = value => {
    if (language === 'zh-CN') return value;
    const timestamp = Date.parse(value + 'T00:00:00Z');
    return Number.isNaN(timestamp) ? value : formatter.format(timestamp);
  };
  return {
    language,
    copy,
    url: page => localePath(language, page),
    number: value => number.format(value),
    date,
  };
}

/* ---------- frontmatter + markdown ---------- */
function parseFrontmatter(raw) {
  if (!raw.startsWith('---')) return { meta: {}, body: raw };
  const end = raw.indexOf('\n---', 3);
  if (end < 0) return { meta: {}, body: raw };
  const head = raw.slice(3, end).trim();
  const body = raw.slice(raw.indexOf('\n', end + 1) + 1);
  const meta = {};
  for (const line of head.split(/\r?\n/)) {
    const m = line.match(/^(\w[\w_]*):\s*(.*)$/);
    if (!m) continue;
    let v = m[2].trim();
    if (v.startsWith('[') && v.endsWith(']')) v = v.slice(1, -1).split(',').map((s) => s.trim().replace(/^['"]|['"]$/g, ''));
    meta[m[1]] = v;
  }
  return { meta, body };
}

const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

function inline(s, href) {
  return esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
    .replace(/\*([^*]+)\*/g, '<i>$1</i>')
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_match, text, link) => '<a href="' + href(link) + '">' + text + '</a>');
}

function renderMd(md, href) {
  const renderInline = text => inline(text, href);
  const lines = md.replace(/\r\n/g, '\n').split('\n');
  const out = [];
  let i = 0;
  let inUl = false, inOl = false;
  const closeLists = () => { if (inUl) { out.push('</ul>'); inUl = false; } if (inOl) { out.push('</ol>'); inOl = false; } };
  while (i < lines.length) {
    const line = lines[i];
    if (line.startsWith('```')) {
      closeLists();
      const lang = line.slice(3).trim();
      const buf = [];
      i += 1;
      while (i < lines.length && !lines[i].startsWith('```')) { buf.push(lines[i]); i += 1; }
      i += 1;
      out.push(`<pre data-lang="${esc(lang)}"><code>${esc(buf.join('\n'))}</code></pre>`);
      continue;
    }
    if (line.trim().startsWith('|') && line.trim().endsWith('|')) {
      closeLists();
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        rows.push(lines[i].trim().slice(1, -1).split('|').map(c => c.trim()));
        i += 1;
      }
      if (rows.length >= 2) {
        const headRow = rows[0];
        const bodyRows = rows.slice(2);
        out.push('<table class="md-table"><thead><tr>' + headRow.map(c => `<th>${renderInline(c)}</th>`).join('') + '</tr></thead><tbody>' +
          bodyRows.map(r => '<tr>' + r.map(c => `<td>${renderInline(c)}</td>`).join('') + '</tr>').join('') + '</tbody></table>');
        continue;
      }
    }
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) { closeLists(); out.push(`<h${h[1].length}>${renderInline(h[2])}</h${h[1].length}>`); i += 1; continue; }
    if (/^(-{3,}|\*{3,})$/.test(line.trim())) { closeLists(); out.push('<hr>'); i += 1; continue; }
    const ul = line.match(/^\s*[-*]\s+(.*)$/);
    if (ul) { if (!inUl) { closeLists(); out.push('<ul>'); inUl = true; } out.push(`<li>${renderInline(ul[1])}</li>`); i += 1; continue; }
    const ol = line.match(/^\s*\d+\.\s+(.*)$/);
    if (ol) { if (!inOl) { closeLists(); out.push('<ol>'); inOl = true; } out.push(`<li>${renderInline(ol[1])}</li>`); i += 1; continue; }
    if (line.startsWith('>')) { closeLists(); out.push(`<blockquote>${renderInline(line.replace(/^>\s?/, ''))}</blockquote>`); i += 1; continue; }
    if (!line.trim()) { closeLists(); i += 1; continue; }
    const buf = [line];
    i += 1;
    while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|```|\s*[-*]\s|\s*\d+\.\s|>|\|)/.test(lines[i])) { buf.push(lines[i]); i += 1; }
    out.push(`<p>${renderInline(buf.join(' '))}</p>`);
  }
  closeLists();
  return out.join('\n');
}

/* ---------- Bespoke Vector Art & v3.2 Monoline Doodles (Zero Emojis / Zero Scratch Lines) ---------- */
const SVG_BRAND_PORTAL = `<svg class="brand-emblem" width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
  <path d="M4 5.5C4 4.7 4.7 4 5.5 4H11.5V19.5H5.5C4.7 19.5 4 18.8 4 18V5.5Z" stroke="var(--text-primary)" stroke-width="1.5"/>
  <path d="M20 5.5C20 4.7 19.3 4 18.5 4H12.5V19.5H18.5C19.3 19.5 20 18.8 20 18V5.5Z" stroke="var(--text-primary)" stroke-width="1.5"/>
  <path d="M7 8.5H9.5M14.5 8.5H17" stroke="var(--text-seal)" stroke-width="1.4" stroke-linecap="round"/>
</svg>`;

const SVG_HERO_NOTEBOOK_DOODLE = `<svg class="hero-notebook-doodle" width="136" height="62" viewBox="0 0 136 62" fill="none" aria-hidden="true">
  <path d="M18 46L52 42V14L18 18V46Z" stroke="var(--text-accent)" stroke-width="1.35" stroke-linejoin="round"/>
  <path d="M86 46L52 42V14L86 18V46Z" stroke="var(--text-accent)" stroke-width="1.35" stroke-linejoin="round"/>
  <path d="M25 26H44M25 33H41M60 26H78" stroke="var(--text-primary)" stroke-opacity="0.55" stroke-width="1.2" stroke-linecap="round"/>
  <path d="M98 44L118 16L124 21L104 49L96 51L98 44Z" stroke="var(--text-primary)" stroke-width="1.35" stroke-linejoin="round"/>
  <circle cx="72" cy="34" r="3" stroke="var(--text-seal)" stroke-width="1.3"/>
</svg>`;

const SVG_MARGIN_PEN_ICON = `<svg class="margin-pen-icon" width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
  <path d="M4 19L14 6L18 10L7 21L3 22L4 19Z" stroke="var(--text-seal)" stroke-width="1.4" stroke-linejoin="round"/>
  <path d="M15 17C17 15 19 19 21 16" stroke="var(--text-accent)" stroke-width="1.4" stroke-linecap="round"/>
</svg>`;

const SVG_BOOKMARK_RIBBON = `<svg class="bookmark-ribbon-icon" width="14" height="16" viewBox="0 0 14 16" fill="none" aria-hidden="true">
  <path d="M2 2H12V14L7 10.5L2 14V2Z" fill="var(--text-seal)"/>
</svg>`;

/* ---------- 导航与布局 ---------- */
const SECTIONS = ['paths', 'guides', 'labs'];
const NAV = [
  ['questions', '/questions/'],
  ['paths', '/paths/'],
  ['guides', '/guides/'],
  ['labs', '/labs/'],
  ['about', '/about/'],
  ['search', '/search/'],
];
const TOP_NAV = [
  ['questions', '/questions/'],
  ['paths', '/paths/'],
  ['guides', '/guides/'],
  ['search', '/search/'],
];

function transformAnswer(html) {
  return html
    .replace(/<a class="gl-term" href="#\/glossary">([\s\S]*?)<\/a>/g, '<span class="gl-term">$1</span>')
    .replaceAll('⭐', '★')
    .replace(/<p><b>(\d+)\. ?([^<]+)<\/b><\/p>/g, '<div class="qa-h"><span class="qa-no">$1</span><span class="qa-t">$2</span></div>');
}

const SD_MARKER_DEFS = '<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs><marker id="sd-arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="var(--text-accent)"/></marker></defs></svg>';

const PORTAL_CSS = `
:root, html[data-theme="day"] {
  color-scheme: light;
  --bg-paper: #F6F3EC;
  --bg-canvas: #FAF8F3;
  --bg-surface: #FFFEFA;
  --bg-sidebar: #EFECE3;
  --bg-subtle: #E6E0D3;
  --bg-code: #191815;
  --bg-cta-primary: #1C1A17;
  --stage-sand: #ECE4D3;
  --stage-celadon: #DCE5DF;
  --stage-amber: #EFE1C4;
  --badge-accent-bg: #E6EFF2;
  --badge-seal-bg: #F7EAE7;
  --badge-online-bg: #E6F2EC;
  --badge-warn-bg: #FBF0DD;
  --text-warn: #9A5812;
  --text-primary: #1C1A17;
  --text-secondary: #57524A;
  --text-muted: #787166;
  --text-on-primary: #FFFEFA;
  --text-on-dark: #F2EFE9;
  --text-accent: #2A5568;
  --text-seal: #A8382B;
  --text-online: #216E4E;
  --border-hairline: #DDD7C8;
  --border-subtle: #E7E1D3;
  --border-strong: #1C1A17;
  --lens-bg: #FAF7EE;
  --lens-grid: rgba(42, 85, 104, 0.13);
  --shadow-float: 0 24px 56px -14px rgba(28, 24, 18, 0.16), 0 4px 12px rgba(28, 24, 18, 0.06);
  --shadow-sheet: 0 16px 36px -12px rgba(28, 24, 18, 0.13), 0 2px 6px rgba(28, 24, 18, 0.05);
  --grain-opacity: 0.034;
}
html[data-theme="night"], html[data-theme="dark"] {
  color-scheme: dark;
  --bg-paper: #141311;
  --bg-canvas: #181714;
  --bg-surface: #201E1A;
  --bg-sidebar: #141311;
  --bg-subtle: #292620;
  --bg-code: #100F0D;
  --bg-cta-primary: #F2EFE9;
  --stage-sand: #26221B;
  --stage-celadon: #1C2623;
  --stage-amber: #2B2419;
  --badge-accent-bg: #1C2B33;
  --badge-seal-bg: #361F1C;
  --badge-online-bg: #172E24;
  --badge-warn-bg: #302617;
  --text-warn: #E5B96E;
  --text-primary: #F2EFE9;
  --text-secondary: #BAB3A7;
  --text-muted: #878074;
  --text-on-primary: #141311;
  --text-on-dark: #F2EFE9;
  --text-accent: #7AB0C7;
  --text-seal: #E47C70;
  --text-online: #5EC295;
  --border-hairline: #35312A;
  --border-subtle: #292620;
  --border-strong: #BAB3A7;
  --lens-bg: #1B252A;
  --lens-grid: rgba(122, 176, 199, 0.17);
  --shadow-float: 0 26px 60px -14px rgba(0, 0, 0, 0.58), 0 4px 14px rgba(0, 0, 0, 0.36);
  --shadow-sheet: 0 18px 40px -12px rgba(0, 0, 0, 0.48);
  --grain-opacity: 0.05;
}
:root {
  --font-serif: "Noto Serif SC", "Source Han Serif SC", "Songti SC", "STSong", Georgia, serif;
  --font-editorial: "Newsreader", "Noto Serif SC", Georgia, serif;
  --font-sans: "Noto Sans SC", "IBM Plex Sans SC", "PingFang SC", "Microsoft YaHei", -apple-system, sans-serif;
  --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  --radius-xs: 4px;
  --radius-sm: 6px;
  --radius-md: 8px;
  --radius-lg: 12px;
  --radius-xl: 16px;
  --ease-exit: cubic-bezier(0.2, 0, 1, 0.9);
  --ease-enter: cubic-bezier(0.2, 0, 0.38, 0.9);
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body {
  margin: 0;
  background: var(--bg-paper);
  color: var(--text-primary);
  font: 15.5px/1.75 var(--font-sans);
  -webkit-font-smoothing: antialiased;
  transition: background-color 220ms var(--ease-enter), color 200ms linear;
}
.paper-grain {
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: 80;
  opacity: var(--grain-opacity);
  background-image: url("data:image/svg+xml,%3Csvg viewBox='0 0 180 180' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='g'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.82' numOctaves='3' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23g)'/%3E%3C/svg%3E");
}
.reading-progress {
  position: fixed;
  top: 0;
  left: 0;
  height: 2px;
  width: 100%;
  transform-origin: 0 50%;
  transform: scaleX(0);
  background: linear-gradient(90deg, var(--text-accent), var(--text-seal));
  z-index: 95;
  pointer-events: none;
}
a { color: var(--text-accent); text-decoration: none; }
a:hover { text-decoration: underline; text-underline-offset: 3px; }
.wrap { max-width: 1240px; margin: 0 auto; padding: 0 32px; }

/* Sticky 56px Minimalist Topbar (<= 5 Controls, 100% Opaque Surface — Zero Text Bleed) */
header.site {
  position: sticky;
  top: 0;
  z-index: 60;
  background: var(--bg-paper);
  border-bottom: 1px solid var(--border-hairline);
  transform: translateY(0);
  transition: transform 220ms var(--ease-enter), background-color 200ms linear;
}
header.site[data-scroll-hidden="true"] {
  transform: translateY(-100%);
  pointer-events: none;
  transition: transform 170ms var(--ease-exit);
}
header.site .wrap {
  max-width: 1240px;
  padding-inline: 32px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px 24px;
  min-height: 56px;
  padding-block: 8px;
  flex-wrap: nowrap;
}
.brand {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  color: var(--text-primary);
  font-weight: 500;
  font-size: 15px;
  white-space: nowrap;
  flex-shrink: 0;
  text-decoration: none !important;
}
nav.main {
  display: flex;
  align-items: center;
  gap: 32px;
  flex-wrap: nowrap;
  white-space: nowrap;
}
nav.main a {
  color: var(--text-secondary);
  padding: 4px 2px;
  font-size: 14px;
  font-weight: 400;
  white-space: nowrap;
  text-decoration: none !important;
  transition: color 150ms ease;
}
nav.main a:hover { color: var(--text-primary); }
nav.main a.on { color: var(--text-primary); font-weight: 500; }

.nav-actions {
  display: flex;
  align-items: center;
  gap: 16px;
  flex-wrap: nowrap;
  white-space: nowrap;
  flex-shrink: 0;
}
.util-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 11px;
  border-radius: 999px;
  border: 1px solid var(--border-hairline);
  background: transparent;
  color: var(--text-secondary);
  font: 400 12px/1.2 var(--font-sans);
}
.theme-cycle-btn {
  border: 0;
  background: transparent;
  color: var(--text-secondary);
  font: 400 12px/1.2 var(--font-sans);
  padding: 0;
  cursor: pointer;
  transition: color 150ms ease;
}
.theme-cycle-btn:hover { color: var(--text-primary); }
.util-dot { color: var(--text-muted); user-select: none; }
.language-switch {
  color: var(--text-secondary);
  font: 400 12px/1.2 var(--font-sans);
  text-decoration: none !important;
  transition: color 150ms ease;
}
.language-switch:hover { color: var(--text-primary); }
.quiet-funnel-link {
  color: var(--text-muted);
  font: 400 13px/1.2 var(--font-sans);
  text-decoration: none !important;
  transition: color 150ms ease;
}
.quiet-funnel-link:hover { color: var(--text-primary); }

/* Pure Dry-Goods Question Bank Hero (Figma 123:197) */
.hero-drygoods {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 28px;
  padding: 36px 0 22px;
}
.hero-drygoods-copy { min-width: 0; }
.hero-drygoods h1 {
  font: 400 clamp(26px, 2.55vw, 34px)/1.28 var(--font-serif);
  letter-spacing: -0.015em;
  margin: 0 0 8px;
  color: var(--text-primary);
}
.hero-drygoods p {
  margin: 0;
  font-size: 15px;
  line-height: 1.62;
  color: var(--text-secondary);
}
.hero-notebook-doodle { flex-shrink: 0; display: block; }

.bank-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px 18px;
  flex-wrap: wrap;
  margin-bottom: 18px;
}
.live-q-search {
  width: 240px;
  max-width: 100%;
  height: 34px;
  border-radius: 999px;
  border: 1px solid var(--border-hairline);
  background: var(--bg-surface);
  color: var(--text-primary);
  padding: 6px 14px;
  font: 400 12.5px/1.3 var(--font-sans);
  outline: none;
  transition: border-color 150ms ease, box-shadow 150ms ease;
}
.live-q-search::placeholder { color: var(--text-muted); }
.live-q-search:focus { border-color: var(--text-accent); }

.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 42px;
  padding: 10px 18px;
  border-radius: var(--radius-sm);
  font: 500 13.5px/1.2 var(--font-sans);
  cursor: pointer;
  text-decoration: none !important;
  transition: transform 160ms var(--ease-enter), background-color 160ms ease, border-color 160ms ease;
}
.btn.sm { min-height: 34px; padding: 6px 13px; font-size: 12.5px; }
.btn.primary {
  background: var(--bg-cta-primary);
  color: var(--text-on-primary);
  border: 1px solid var(--bg-cta-primary);
}
.btn.secondary, .btn.ghost {
  background: var(--bg-surface);
  color: var(--text-primary);
  border: 1px solid var(--border-hairline);
}
.btn.subtle {
  background: var(--bg-subtle);
  color: var(--text-primary);
  border: 1px solid transparent;
}
.btn[data-mark-state="mastered"][aria-pressed="true"] {
  background: var(--badge-online-bg);
  color: var(--text-online);
  border-color: var(--text-online);
}
.btn[data-mark-state="retry"][aria-pressed="true"] {
  background: var(--badge-seal-bg);
  color: var(--text-seal);
  border-color: var(--text-seal);
}
.btn:hover { transform: translateY(-1px); }
.btn .arr { display: inline-block; transition: transform 160ms var(--ease-enter); }
.btn:hover .arr { transform: translateX(3px); }

/* Asymmetric 7:5 Editorial Hero + Option A Fountain-Pen Sketch & -4deg Lens */
.hero-editorial {
  padding: 56px 0 48px;
  border-bottom: 1px solid var(--border-hairline);
  overflow-x: clip;
}
.hero-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.38fr) minmax(320px, 1fr);
  gap: 48px;
  align-items: center;
}
.kicker {
  font: italic 500 15.5px/1.4 var(--font-editorial);
  color: var(--text-accent);
  margin: 0 0 12px;
}
.hero-editorial h1 {
  font: 500 clamp(29px, 2.95vw, 42px)/1.28 var(--font-serif);
  letter-spacing: -0.015em;
  margin: 0 0 18px;
  text-wrap: balance;
}
.red-loop-word {
  position: relative;
  display: inline-block;
  padding: 0 4px;
  white-space: nowrap;
}
.red-loop-svg {
  position: absolute;
  inset: -6px -8px;
  width: calc(100% + 16px);
  height: calc(100% + 12px);
  pointer-events: none;
  overflow: visible;
}
.mentor-note-row {
  display: flex;
  align-items: center;
  gap: 14px;
  margin: 0 0 18px;
}
.carved-seal { flex-shrink: 0; transform: rotate(-3.8deg); }
.mentor-note-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.mentor-note-copy span {
  font: italic 500 14.5px/1.45 var(--font-editorial);
  color: var(--text-seal);
}
.hero-lead {
  color: var(--text-secondary);
  font-size: 15.5px;
  line-height: 1.75;
  margin: 0 0 22px;
  max-width: 680px;
}
.cta-row { display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 20px; }
.hero-stats {
  display: flex;
  gap: 10px 22px;
  flex-wrap: wrap;
  font: 500 11.5px/1.4 var(--font-mono);
  color: var(--text-muted);
}
.hero-stats .seal-stat { color: var(--text-seal); }

/* Fountain-Pen Animation & Lens Stage */
.art-stage {
  position: relative;
  user-select: none;
  cursor: crosshair;
}
.art-stage svg.hero-sketch-svg {
  display: block;
  width: 100%;
  height: auto;
  overflow: hidden;
}
.pen-sketch-path {
  stroke-dasharray: 1;
  stroke-dashoffset: 1;
  animation: variablePenDraw 2.5s linear(
    0 0%,
    0.18 20%, 0.22 20.6%,
    0.39 38%, 0.44 38.7%,
    0.63 59%, 0.68 59.6%,
    0.84 81%, 0.88 81.5%,
    1 100%
  ) forwards;
}
.red-pen-stroke {
  stroke-dasharray: 1;
  stroke-dashoffset: 1;
  animation: variablePenDraw 480ms cubic-bezier(0.22, 0.72, 0.24, 1) 140ms forwards;
}
@keyframes variablePenDraw { to { stroke-dashoffset: 0; } }

.tape-collage-note {
  position: relative;
  margin: -6px 0 0 auto;
  max-width: 320px;
  background: var(--bg-surface);
  border: 1px solid var(--border-hairline);
  border-radius: var(--radius-xs);
  padding: 8px 13px;
  font: 500 11px/1.4 var(--font-mono);
  color: var(--text-primary);
  box-shadow: var(--shadow-sheet);
  transform: rotate(-1.6deg);
}
.tape-strip {
  width: 54px;
  height: 10px;
  margin: -13px auto 5px;
  background: color-mix(in srgb, var(--stage-amber) 80%, transparent);
  border: 1px solid var(--border-hairline);
  transform: rotate(-2deg);
}

/* Sections & 0->1 Roadmap Strip */
section.block { padding: 52px 0; border-bottom: 1px solid var(--border-hairline); }
section.block:last-child { border-bottom: 0; }
.sec-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px 24px;
  flex-wrap: wrap;
  margin-bottom: 26px;
}
.sec-head h2 {
  font: 500 clamp(24px, 2.4vw, 32px)/1.28 var(--font-serif);
  letter-spacing: -0.01em;
  margin: 0;
}
.sec-sub {
  font: 500 11.5px/1.4 var(--font-mono);
  color: var(--text-muted);
}
.roadmap-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 24px;
}
.stage-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 14px;
  padding: 24px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-hairline);
  color: var(--text-primary);
  text-decoration: none !important;
  transition: transform 220ms var(--ease-enter), box-shadow 220ms ease;
}
.stage-card:hover { transform: translateY(-3px); box-shadow: var(--shadow-sheet); }
.stage-card.s1 { background: var(--stage-sand); }
.stage-card.s2 { background: var(--stage-celadon); }
.stage-card.s3 { background: var(--stage-amber); }
.stage-top { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.stage-tag { font: 500 11.5px/1 var(--font-mono); color: var(--text-primary); letter-spacing: 0.05em; }
.stage-card h3 { font: 500 21px/1.38 var(--font-serif); margin: 0 0 8px; }
.stage-card p { margin: 0; color: var(--text-secondary); font-size: 13.8px; line-height: 1.65; }
.stage-foot { font: 500 11.5px/1.3 var(--font-mono); color: var(--text-accent); }

/* Swiss De-Boxed Hairline Question & Essay Directory (Figma 123:207..270) */
.filter-pills {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.filter-pill {
  border: 1px solid var(--border-hairline);
  background: var(--bg-surface);
  color: var(--text-secondary);
  padding: 6px 14px;
  border-radius: 999px;
  font: 400 12.5px/1.3 var(--font-sans);
  cursor: pointer;
  transition: background-color 160ms ease, color 160ms ease, border-color 160ms ease;
}
.filter-pill:hover { color: var(--text-primary); border-color: var(--border-strong); }
.filter-pill[aria-pressed="true"] {
  background: var(--bg-cta-primary);
  color: var(--text-on-primary);
  border-color: var(--bg-cta-primary);
  font-weight: 500;
}
.ghost-list-wrap {
  overflow-anchor: none;
}
.swiss-table {
  display: flex;
  flex-direction: column;
}
.swiss-row {
  display: flex;
  flex-direction: column;
  padding: 18px 0;
  border-bottom: 1px solid var(--border-hairline);
  transition: background-color 180ms ease, border-color 180ms ease;
}
.swiss-row[hidden] { display: none !important; }
.swiss-row.is-open {
  background: var(--bg-surface);
  border: 1px solid var(--border-hairline);
  border-radius: 16px;
  padding: 22px 26px;
  margin: 4px 0 12px;
}
.swiss-row-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
}
.swiss-row-left {
  display: flex;
  align-items: baseline;
  gap: 20px;
  min-width: 0;
  flex: 1;
}
.swiss-no {
  font: 400 14.5px/1.3 var(--font-mono);
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}
.swiss-row.is-open .swiss-no {
  font-weight: 500;
  font-size: 15px;
  color: var(--text-seal);
}
.swiss-title-stack {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.swiss-title-stack h3 {
  font: 500 15.5px/1.42 var(--font-sans);
  margin: 0;
}
.swiss-row.is-open .swiss-title-stack h3 {
  font-size: 17px;
}
.swiss-title-stack h3 a {
  color: var(--text-primary);
  text-decoration: none;
}
.swiss-title-stack h3 a:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}
.swiss-sub {
  margin: 0;
  color: var(--text-secondary);
  font: 400 13px/1.5 var(--font-sans);
}
.swiss-sub[hidden] { display: none !important; }
.swiss-row-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
  flex-wrap: wrap;
}
.topic-meta {
  font: 400 12.5px/1.3 var(--font-sans);
  color: var(--text-muted);
  white-space: nowrap;
}
.swiss-row.is-open .topic-meta {
  background: var(--bg-canvas);
  color: var(--text-secondary);
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
}
.status-pill-inline {
  padding: 4px 10px;
  border-radius: 999px;
  font: 500 12px/1.25 var(--font-sans);
  white-space: nowrap;
}
.status-pill-inline.is-retry {
  background: var(--badge-warn-bg);
  color: var(--text-warn);
}
.status-pill-inline.is-mastered {
  background: var(--badge-online-bg);
  color: var(--text-online);
}
.status-pill-inline[hidden] { display: none !important; }
.mask-pill-btn {
  border: 1px solid var(--border-hairline);
  background: var(--bg-surface);
  color: var(--text-primary);
  border-radius: 999px;
  padding: 6px 14px;
  font: 400 12.5px/1.25 var(--font-sans);
  cursor: pointer;
  white-space: nowrap;
  transition: border-color 150ms ease, background-color 150ms ease;
}
.mask-pill-btn:hover { border-color: var(--border-strong); }
.weak-pill-btn, .mastered-pill-btn {
  border: 1px solid var(--border-hairline);
  background: var(--bg-canvas);
  color: var(--text-secondary);
  border-radius: 999px;
  padding: 4px 12px;
  font: 500 12px/1.25 var(--font-sans);
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 150ms ease, color 150ms ease, border-color 150ms ease;
}
.weak-pill-btn[aria-pressed="true"] {
  background: var(--badge-warn-bg);
  color: var(--text-warn);
  border-color: transparent;
}
.mastered-pill-btn[aria-pressed="true"] {
  background: var(--badge-online-bg);
  color: var(--text-online);
  border-color: transparent;
}
.swiss-empty-hint {
  padding: 28px 18px;
  border-bottom: 1px solid var(--border-hairline);
  color: var(--text-muted);
  font-size: 14px;
  text-align: center;
}
.swiss-empty-hint[hidden] { display: none !important; }
.swiss-kicker {
  font: 400 13px/1.3 var(--font-mono);
  color: var(--text-muted);
  flex-shrink: 0;
}
.badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  width: fit-content;
  padding: 3px 8px;
  border-radius: var(--radius-xs);
  font: 500 11px/1.35 var(--font-mono);
}
.badge.seal { background: var(--badge-seal-bg); color: var(--text-seal); }
.badge.online { background: var(--badge-online-bg); color: var(--text-online); }
.badge.accent { background: var(--badge-accent-bg); color: var(--text-accent); }
.badge.muted { background: var(--bg-subtle); color: var(--text-secondary); }

/* Unveiled Answer Breakdown & Xuan-Paper End-of-Answer Margin Note */
.rubric-sheet {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  animation: sheetReveal 200ms var(--ease-enter);
}
.rubric-sheet[hidden] { display: none !important; }
@keyframes sheetReveal {
  from { opacity: 0; transform: translateY(3px); }
  to { opacity: 1; transform: translateY(0); }
}
.core-takeaway {
  margin: 0;
  font: 400 14px/1.72 var(--font-sans);
  color: var(--text-secondary);
}
.core-takeaway strong {
  color: var(--text-primary);
  font-weight: 500;
}
.rubric-sheet ol {
  margin: 0;
  padding-left: 18px;
  color: var(--text-primary);
  font-size: 13.6px;
  line-height: 1.65;
}
.rubric-sheet li { margin-bottom: 4px; }
.rubric-actions-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px 14px;
  flex-wrap: wrap;
}
.mastery-btns { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.full-breakdown-link {
  font: 400 12.5px/1.3 var(--font-sans);
  color: var(--text-accent);
  text-decoration: none;
}
.margin-funnel-note {
  margin-top: 4px;
  padding: 12px 18px;
  border-radius: 12px;
  background: var(--stage-amber);
  border: 1px solid var(--border-hairline);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px 18px;
  flex-wrap: wrap;
}
.margin-funnel-left {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
  flex: 1;
  font: 400 13.5px/1.5 var(--font-sans);
  color: var(--text-primary);
}
.margin-pen-icon { flex-shrink: 0; display: block; }
.margin-funnel-cta {
  font: 500 13px/1.3 var(--font-sans);
  color: var(--text-seal);
  white-space: nowrap;
  text-decoration: none !important;
}
.margin-funnel-cta:hover { opacity: 0.85; }

/* Dismissible >=3 Weak-Questions Bottom-Right Bookmark (Figma 123:271) */
.weak-bookmark-toast {
  position: fixed;
  right: 28px;
  bottom: 24px;
  z-index: 85;
  max-width: calc(100vw - 24px);
  background: var(--bg-surface);
  border: 1px solid var(--border-strong);
  border-radius: 999px;
  padding: 10px 14px 10px 16px;
  box-shadow: var(--shadow-sheet);
  display: flex;
  align-items: center;
  gap: 12px;
}
.weak-bookmark-toast[hidden] { display: none !important; }
.bookmark-ribbon-icon { flex-shrink: 0; display: block; }
.weak-bookmark-link {
  font: 500 12.5px/1.35 var(--font-sans);
  color: var(--text-primary);
  text-decoration: none !important;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.weak-bookmark-link:hover { color: var(--text-seal); }
.weak-bookmark-close {
  border: 0;
  background: transparent;
  color: var(--text-muted);
  font-size: 15px;
  line-height: 1;
  padding: 2px 4px;
  cursor: pointer;
  flex-shrink: 0;
}
.weak-bookmark-close:hover { color: var(--text-primary); }

/* Section Cards & Funnel Banner */
.grid3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 20px; }
.card {
  display: block;
  background: var(--bg-surface);
  border: 1px solid var(--border-hairline);
  border-radius: var(--radius-lg);
  padding: 22px 24px;
  color: var(--text-primary);
  text-decoration: none !important;
  transition: transform 200ms var(--ease-enter), border-color 180ms ease, box-shadow 200ms ease;
}
.card:hover { border-color: var(--border-strong); transform: translateY(-2px); box-shadow: var(--shadow-sheet); }
.card h3 { font: 500 18.5px/1.4 var(--font-serif); margin: 0 0 8px; color: var(--text-primary); }
.card p { margin: 0; color: var(--text-secondary); font-size: 13.8px; line-height: 1.65; }
.meta { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 14px; }
.tag {
  font: 500 11.5px/1.3 var(--font-mono);
  color: var(--text-muted);
  background: var(--bg-paper);
  border: 1px solid var(--border-hairline);
  border-radius: 999px;
  padding: 3px 10px;
}
.tag.lv { color: var(--text-online); background: var(--badge-online-bg); }

.cp-cta {
  background: var(--stage-celadon);
  border: 1px solid var(--border-hairline);
  border-radius: var(--radius-xl);
  padding: 36px 40px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 28px;
  flex-wrap: wrap;
}
.cp-cta-copy { max-width: 720px; }
.cp-cta h2 { font: 500 26px/1.32 var(--font-serif); margin: 0 0 10px; }
.cp-cta p { margin: 0; color: var(--text-secondary); font-size: 14.5px; }

footer.site {
  border-top: 1px solid var(--border-hairline);
  padding: 32px 0 40px;
  color: var(--text-muted);
  font-size: 13px;
}
footer.site .wrap { display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; }

/* Long-Form Editorial Article & Question Breakdown */
.list-head { padding: 44px 0 12px; }
.list-head h1 { font: 500 34px/1.28 var(--font-serif); margin: 0 0 8px; }
.list-head p { color: var(--text-secondary); margin: 0; }

article.page {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 48px;
  padding: 44px 0 68px;
  align-items: start;
}
article.page.with-toc {
  grid-template-columns: minmax(0, 1fr) 280px;
}
aside.toc {
  position: sticky;
  top: 92px;
  order: 2;
  background: var(--bg-surface);
  border: 1px solid var(--border-hairline);
  border-radius: var(--radius-lg);
  padding: 20px;
  font-size: 13px;
}
article.page.with-toc .doc { order: 1; }
aside.toc .t {
  font: 500 11.5px/1.3 var(--font-mono);
  color: var(--text-muted);
  letter-spacing: 0.06em;
  text-transform: uppercase;
  margin-bottom: 10px;
}
aside.toc a {
  display: block;
  color: var(--text-secondary);
  padding: 5px 0 5px 10px;
  border-left: 2px solid var(--border-subtle);
  text-decoration: none;
}
aside.toc a:hover { color: var(--text-accent); border-left-color: var(--text-accent); }
aside.toc .toc-rel {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--border-hairline);
}
aside.toc .toc-rel a {
  border-left-color: var(--text-seal);
  font-size: 12.5px;
  line-height: 1.45;
  margin-top: 4px;
}

article .doc h1 { font: 500 clamp(28px, 3vw, 38px)/1.28 var(--font-serif); margin: 0 0 12px; }
article .doc .pmeta {
  font: 500 12px/1.5 var(--font-mono);
  color: var(--text-muted);
  margin-bottom: 28px;
  padding-bottom: 16px;
  border-bottom: 1px solid var(--border-hairline);
}
article .doc h2 { font: 500 23px/1.35 var(--font-serif); margin-top: 38px; padding-bottom: 6px; border-bottom: 1px solid var(--border-subtle); }
article .doc h3 { font: 600 17px/1.45 var(--font-sans); margin-top: 26px; }
article .doc code, .bank-answer code {
  font-family: var(--font-mono);
  background: var(--bg-subtle);
  border-radius: 4px;
  padding: 1.5px 6px;
  font-size: 0.88em;
}
article .doc pre, .bank-answer pre {
  background: var(--bg-code);
  color: var(--text-on-dark);
  border: 1px solid var(--border-hairline);
  border-radius: var(--radius-md);
  padding: 16px 18px;
  overflow-x: auto;
  font: 13px/1.65 var(--font-mono);
}
article .doc pre code, .bank-answer pre code { background: none; padding: 0; color: inherit; }
article .doc blockquote, .bank-answer blockquote {
  border-left: 3px solid var(--text-seal);
  margin: 16px 0;
  padding: 10px 18px;
  color: var(--text-secondary);
  background: var(--stage-sand);
  border-radius: 0 var(--radius-md) var(--radius-md) 0;
}
.md-table, .bank-answer table {
  border-collapse: collapse;
  width: 100%;
  margin: 16px 0;
  font-size: 13.8px;
}
.md-table th, .bank-answer th {
  background: var(--bg-sidebar);
  color: var(--text-primary);
  text-align: left;
  font-weight: 600;
}
.md-table th, .md-table td, .bank-answer th, .bank-answer td {
  border: 1px solid var(--border-hairline);
  padding: 9px 12px;
}

/* Interactive Counterfactual Sandbox inside Blog Reader */
.interactive-fig {
  margin: 28px 0;
  padding: 22px 24px;
  background: var(--bg-surface);
  border: 1px solid var(--border-hairline);
  border-radius: var(--radius-xl);
}
.interactive-fig-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.interactive-fig pre { margin: 0; }

/* Theme-Adapted Architecture SVG Diagrams inside bank-answer (Zero Raw White Glare in Night Mode!) */
.bank-answer .sdiagram {
  display: block;
  width: 100%;
  height: auto;
  max-width: 880px;
  margin: 18px auto;
  background: var(--bg-surface);
  border: 1px solid var(--border-hairline);
  border-radius: var(--radius-lg);
  padding: 12px 10px;
}
.bank-answer .sd-layer { fill: var(--bg-paper); stroke: var(--border-hairline); stroke-width: 1.2; }
.bank-answer .sd-l { fill: var(--text-accent); font-size: 15px; font-weight: 700; }
.bank-answer .sd-box, .bank-answer .sd-box2 { fill: var(--bg-surface); stroke: var(--border-strong); stroke-width: 1.2; }
.bank-answer .sd-box-amber { fill: var(--stage-amber); stroke: var(--border-hairline); stroke-width: 1.2; }
.bank-answer .sd-box-rose { fill: var(--badge-seal-bg); stroke: var(--text-seal); stroke-width: 1.2; }
.bank-answer .sd-box-teal { fill: var(--stage-celadon); stroke: var(--text-online); stroke-width: 1.2; }
.bank-answer .sd-t { fill: var(--text-primary); font-size: 13px; font-weight: 600; }
.bank-answer .sd-ts { fill: var(--text-muted); font-size: 10.5px; }
.bank-answer .sd-a { fill: none; stroke: var(--text-accent); stroke-width: 1.6; }
.bank-answer .sd-an { fill: none; stroke: var(--text-muted); stroke-width: 1.2; stroke-dasharray: 4 3; }
.bank-answer .q-no { font: 500 12px/1.4 var(--font-mono); color: var(--text-muted); margin-bottom: 10px; }
.bank-answer .q-meta { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 10px 0 18px; font-size: 12.5px; color: var(--text-muted); }
.bank-answer .tag { display: inline-block; background: var(--bg-paper); border: 1px solid var(--border-hairline); border-radius: 20px; padding: 2px 10px; font-size: 12px; color: var(--text-secondary); }
.bank-answer .company { color: var(--text-seal); font-weight: 600; }
.bank-answer .note { background: var(--stage-sand); border: 1px solid var(--border-hairline); border-left: 3px solid var(--text-seal); border-radius: 0 10px 10px 0; padding: 12px 16px; margin: 14px 0; color: var(--text-primary); }
.bank-answer .block { border: 1px solid var(--border-hairline); border-radius: 12px; padding: 16px 18px; margin: 16px 0; background: var(--bg-surface); }
.bank-answer .badge { display: inline-block; font-size: 12px; font-weight: 700; border-radius: 6px; padding: 3px 10px; margin-bottom: 10px; background: var(--badge-accent-bg); color: var(--text-accent); }
.bank-answer details.qa { position: relative; border: 1px solid var(--border-hairline); border-radius: 10px; margin: 10px 0; background: var(--bg-surface); }
.bank-answer details.qa summary.qu { cursor: pointer; padding: 11px 14px 11px 34px; font-weight: 600; color: var(--text-primary); list-style: none; }
.bank-answer details.qa summary.qu::-webkit-details-marker { display: none; }
.bank-answer details.qa summary.qu::before { content: '▸'; position: absolute; left: 14px; color: var(--text-accent); transition: transform 0.16s ease; }
.bank-answer details.qa[open] summary.qu { border-bottom: 1px solid var(--border-hairline); }
.bank-answer details.qa[open] summary.qu::before { transform: rotate(90deg); }
.bank-answer details.qa .an { padding: 12px 14px; color: var(--text-secondary); }
.bank-answer .terms-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 10px; }
.bank-answer .term-item { background: var(--bg-surface); border: 1px solid var(--border-hairline); border-radius: 10px; padding: 10px 12px; font-size: 13.5px; color: var(--text-secondary); }
.bank-answer .term-item b { display: block; color: var(--text-primary); margin-bottom: 3px; }
.bank-answer .qa-h { display: flex; align-items: baseline; gap: 10px; margin: 26px 0 12px; padding: 10px 14px; background: var(--bg-sidebar); border-left: 3px solid var(--text-accent); border-radius: 0 10px 10px 0; font-size: 15.5px; font-weight: 600; color: var(--text-primary); }
.bank-answer .qa-no { flex-shrink: 0; font: 600 12px/1.4 var(--font-mono); color: var(--text-on-primary); background: var(--bg-cta-primary); border-radius: 5px; padding: 2px 8px; }

.search-form { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 18px; }
.search-form input {
  flex: 1;
  min-width: min(240px, 100%);
  background: var(--bg-surface);
  border: 1px solid var(--border-hairline);
  border-radius: var(--radius-sm);
  padding: 10px 14px;
  color: var(--text-primary);
  font: inherit;
}
.search-results { list-style: none; padding: 0; margin: 0; border-top: 1px solid var(--border-hairline); }
.search-results li { padding: 16px 0; border-bottom: 1px solid var(--border-hairline); }
.source-title, .source-language { color: var(--text-muted); font-size: 13px; }

@media (max-width: 980px) {
  .hero-grid, .roadmap-grid, .grid3 { grid-template-columns: minmax(0, 1fr); }
  article.page.with-toc { grid-template-columns: minmax(0, 1fr); }
  aside.toc { position: static; order: 0; }
  .hero-drygoods { flex-direction: column; align-items: flex-start; gap: 16px; }
  .hero-notebook-doodle { display: none; }
}
@media (max-width: 760px) {
  .md-table, .bank-answer table {
    display: block;
    width: 100%;
    max-width: 100%;
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
    scrollbar-width: thin;
  }
  .live-q-search { width: 100%; }
  .swiss-row-bar { flex-direction: column; align-items: flex-start; gap: 10px; }
  .swiss-row-right { width: 100%; justify-content: flex-start; padding-left: 36px; }
  .swiss-row.is-open { padding: 18px 16px; }
  .swiss-row.is-open .swiss-row-right { padding-left: 0; }
}
@media (max-width: 640px) {
  .wrap, header.site .wrap { padding-inline: 16px; }
  header.site .wrap { flex-wrap: wrap; gap: 6px 12px; padding-block: 8px; }
  .nav-actions { gap: 10px; }
  nav.main {
    order: 3;
    flex-basis: 100%;
    min-width: 0;
    gap: 18px;
    overflow-x: auto;
    flex-wrap: nowrap;
    padding-bottom: 2px;
    scrollbar-width: none;
    -ms-overflow-style: none;
  }
  nav.main::-webkit-scrollbar { display: none; }
  nav.main a { white-space: nowrap; font-size: 13px; }
  .swiss-row-left { gap: 12px; }
  .swiss-row-right { padding-left: 0; }
  .weak-bookmark-toast { right: 12px; left: 12px; bottom: 14px; justify-content: space-between; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: 0.01ms !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
`;

const PORTAL_RUNTIME_JS = `
(function() {
  const THEME_KEY = 'ib-portal-theme-v3';
  const MASTERY_KEY = 'ib-portal-mastery-v3';
  const DISMISS_KEY = 'ib-portal-weak-dismiss-v32';
  const root = document.documentElement;
  let activeCat = 'all';

  function applyTheme(mode) {
    const clean = mode === 'night' ? 'night' : 'day';
    root.setAttribute('data-theme', clean);
    document.querySelectorAll('[data-set-theme]').forEach(btn => {
      btn.setAttribute('aria-pressed', String(btn.getAttribute('data-set-theme') === clean));
    });
    document.querySelectorAll('[data-cycle-theme]').forEach(btn => {
      const lbl = clean === 'night' ? btn.getAttribute('data-night-label') : btn.getAttribute('data-day-label');
      if (lbl) btn.textContent = lbl;
      btn.setAttribute('aria-pressed', String(clean === 'night'));
    });
  }
  applyTheme(root.getAttribute('data-theme') || 'day');

  document.addEventListener('click', (e) => {
    const cBtn = e.target.closest('[data-cycle-theme]');
    if (cBtn) {
      const cur = root.getAttribute('data-theme') === 'night' ? 'night' : 'day';
      const next = cur === 'night' ? 'day' : 'night';
      try { localStorage.setItem(THEME_KEY, next); } catch {}
      applyTheme(next);
      return;
    }

    const tBtn = e.target.closest('[data-set-theme]');
    if (tBtn) {
      const next = tBtn.getAttribute('data-set-theme');
      try { localStorage.setItem(THEME_KEY, next); } catch {}
      applyTheme(next);
      return;
    }

    const dismissBtn = e.target.closest('[data-dismiss-weak-bookmark]');
    if (dismissBtn) {
      const store = readMastery();
      const retryCount = Object.values(store).filter(v => v === 'retry').length;
      try { sessionStorage.setItem(DISMISS_KEY, String(retryCount)); } catch {}
      const bm = document.getElementById('weakQuestionsBookmark');
      if (bm) bm.setAttribute('hidden', '');
      return;
    }

    const unveilBtn = e.target.closest('[data-toggle-mask]');
    if (unveilBtn) {
      const qid = unveilBtn.getAttribute('data-toggle-mask');
      const sheet = document.getElementById('rubric-' + qid);
      const hint = document.getElementById('hint-' + qid);
      const row = unveilBtn.closest('.swiss-row');
      if (sheet) {
        const opening = sheet.hasAttribute('hidden');
        if (opening) {
          sheet.removeAttribute('hidden');
          if (hint) hint.setAttribute('hidden', '');
          if (row) row.classList.add('is-open');
          unveilBtn.textContent = unveilBtn.getAttribute('data-hide-label');
          unveilBtn.setAttribute('aria-expanded', 'true');
        } else {
          sheet.setAttribute('hidden', '');
          if (hint) hint.removeAttribute('hidden');
          if (row) row.classList.remove('is-open');
          unveilBtn.textContent = unveilBtn.getAttribute('data-show-label');
          unveilBtn.setAttribute('aria-expanded', 'false');
        }
      }
      return;
    }

    const mBtn = e.target.closest('[data-mark-q]');
    if (mBtn) {
      const qid = mBtn.getAttribute('data-mark-q');
      const status = mBtn.getAttribute('data-mark-state');
      const store = readMastery();
      if (store[qid] === status) delete store[qid];
      else store[qid] = status;
      writeMastery(store);
      syncMasteryUI();
      return;
    }

    const fBtn = e.target.closest('[data-filter-cat]');
    if (fBtn) {
      activeCat = fBtn.getAttribute('data-filter-cat') || 'all';
      applyBankFilters();
      return;
    }

    const cfBtn = e.target.closest('[data-cf-tab]');
    if (cfBtn) {
      const mode = cfBtn.getAttribute('data-cf-tab');
      document.querySelectorAll('[data-cf-tab]').forEach(b => b.setAttribute('aria-pressed', String(b === cfBtn)));
      document.querySelectorAll('[data-cf-pane]').forEach(p => {
        if (p.getAttribute('data-cf-pane') === mode) p.removeAttribute('hidden');
        else p.setAttribute('hidden', '');
      });
    }
  });

  document.addEventListener('input', (e) => {
    if (e.target && e.target.matches('[data-live-q-search]')) {
      applyBankFilters();
    }
  });

  function readMastery() {
    try { return JSON.parse(localStorage.getItem(MASTERY_KEY) || '{}') || {}; }
    catch { return {}; }
  }
  function writeMastery(obj) {
    try { localStorage.setItem(MASTERY_KEY, JSON.stringify(obj)); } catch {}
  }

  function syncMasteryUI() {
    const store = readMastery();
    const rows = document.querySelectorAll('.swiss-row[data-qid]');
    const retryCount = Object.values(store).filter(v => v === 'retry').length;

    rows.forEach(row => {
      const qid = row.getAttribute('data-qid');
      const st = store[qid] || 'none';
      row.setAttribute('data-mastery', st);

      const pill = row.querySelector('[data-status-badge]');
      if (pill) {
        if (st === 'mastered') {
          pill.hidden = false;
          pill.className = 'status-pill-inline is-mastered';
          pill.textContent = pill.getAttribute('data-lbl-mastered');
        } else if (st === 'retry') {
          pill.hidden = false;
          pill.className = 'status-pill-inline is-retry';
          pill.textContent = pill.getAttribute('data-lbl-retry');
        } else {
          pill.hidden = true;
        }
      }
    });

    document.querySelectorAll('[data-mark-q]').forEach(btn => {
      const qid = btn.getAttribute('data-mark-q');
      const targetState = btn.getAttribute('data-mark-state');
      const active = (store[qid] || 'none') === targetState;
      btn.setAttribute('aria-pressed', String(active));
      const activeLbl = btn.getAttribute('data-active-label');
      const idleLbl = btn.getAttribute('data-idle-label');
      if (activeLbl && idleLbl) btn.textContent = active ? activeLbl : idleLbl;
    });

    const bm = document.getElementById('weakQuestionsBookmark');
    if (bm) {
      let dismissedAt = 0;
      try { dismissedAt = Number(sessionStorage.getItem(DISMISS_KEY) || '0') || 0; } catch {}
      if (retryCount < 3) {
        try { sessionStorage.removeItem(DISMISS_KEY); } catch {}
        bm.setAttribute('hidden', '');
      } else if (retryCount > dismissedAt) {
        const link = bm.querySelector('[data-weak-bookmark-link]');
        if (link) {
          const tpl = link.getAttribute('data-tpl') || '';
          link.textContent = tpl.replace('{count}', String(retryCount));
          const baseHref = link.getAttribute('data-base-href') || 'https://interview-buddy.com/';
          link.setAttribute('href', baseHref + '?from=portal_weak_bookmark&count=' + retryCount);
        }
        bm.removeAttribute('hidden');
      } else {
        bm.setAttribute('hidden', '');
      }
    }

    if (activeCat === 'retry') applyBankFilters();
  }

  function applyBankFilters() {
    document.querySelectorAll('[data-filter-cat]').forEach(b => {
      b.setAttribute('aria-pressed', String(b.getAttribute('data-filter-cat') === activeCat));
    });
    const searchInput = document.querySelector('[data-live-q-search]');
    const query = (searchInput && searchInput.value ? searchInput.value : '').trim().toLowerCase();
    const table = document.querySelector('[data-question-table]');
    if (!table) return;
    const store = readMastery();
    let visibleCount = 0;

    table.querySelectorAll('.swiss-row').forEach(row => {
      const rCat = row.getAttribute('data-cat');
      const qid = row.getAttribute('data-qid');
      let catMatch = false;
      if (activeCat === 'all') catMatch = true;
      else if (activeCat === 'retry') catMatch = Boolean(qid && store[qid] === 'retry');
      else catMatch = rCat === activeCat;

      let queryMatch = true;
      if (query) {
        const hay = (row.getAttribute('data-search') || row.textContent || '').toLowerCase();
        queryMatch = query.split(/\\s+/).every(term => hay.includes(term));
      }

      if (catMatch && queryMatch) {
        row.removeAttribute('hidden');
        visibleCount += 1;
      } else {
        row.setAttribute('hidden', '');
      }
    });

    const emptyHint = table.querySelector('.swiss-empty-hint');
    if (emptyHint) {
      if (visibleCount === 0) emptyHint.removeAttribute('hidden');
      else emptyHint.setAttribute('hidden', '');
    }
  }

  const header = document.querySelector('header.site');
  const progress = document.querySelector('.reading-progress');
  let lastY = window.scrollY;
  window.addEventListener('scroll', () => {
    const y = window.scrollY;
    if (header) {
      if (y > 220 && y - lastY > 14) header.setAttribute('data-scroll-hidden', 'true');
      else if (lastY - y > 14 || y <= 120) header.setAttribute('data-scroll-hidden', 'false');
    }
    if (progress) {
      const max = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
      progress.style.transform = 'scaleX(' + Math.min(1, Math.max(0, y / max)).toFixed(4) + ')';
    }
    lastY = y;
  }, { passive: true });

  syncMasteryUI();
})();
`;

function layout(locale, { page, title, desc, body, activeNav = '', extraHead = '', showReadingBar = false }) {
  const { copy, language, url } = locale;
  const other = language === 'en' ? 'zh-CN' : 'en';
  return `<!doctype html>
<html lang="${language}" data-theme="day">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(title)} · agent-interview.icu</title>
<meta name="description" content="${esc(desc || copy.defaultDescription)}">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="canonical" href="${SITE}${url(page)}">
${LANGUAGES.map(code => `<link rel="alternate" hreflang="${code}" href="${SITE}${localePath(code, page)}">`).join('\n')}
<link rel="alternate" hreflang="x-default" href="${SITE}${localePath('zh-CN', page)}">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500&family=Newsreader:ital,wght@0,400;0,500;1,500&family=Noto+Sans+SC:wght@400;500;700&family=Noto+Serif+SC:wght@400;500;600;700&display=swap" rel="stylesheet">
<script>(function(){try{var s=localStorage.getItem('ib-portal-theme-v3');if(s==='night'||s==='day'){document.documentElement.setAttribute('data-theme',s);}}catch(e){}})();</script>
${extraHead}
<style>${PORTAL_CSS}</style>
</head>
<body>
<div class="paper-grain" aria-hidden="true"></div>
${showReadingBar ? '<div class="reading-progress" aria-hidden="true"></div>' : ''}
<header class="site"><div class="wrap">
  <a class="brand" href="${url('/')}">${SVG_BRAND_PORTAL}<span>${esc(copy.brandName)}</span></a>
  <nav class="main" aria-label="${esc(copy.navLabel)}">${TOP_NAV.map(([name, href]) => {
    const isCurrent = activeNav === href || (page === '/' && href === '/questions/');
    return `<a href="${url(href)}"${isCurrent ? ' class="on"' + (page === href ? ' aria-current="page"' : '') : ''}>${esc(copy.navSections[name] || copy.sections[name])}</a>`;
  }).join('')}</nav>
  <div class="nav-actions">
    <div class="util-pill">
      <button type="button" class="theme-cycle-btn" data-cycle-theme data-day-label="${esc(copy.themeDayLabel)}" data-night-label="${esc(copy.themeNightLabel)}" aria-label="${esc(copy.themeSwitchLabel)}" aria-pressed="false">${esc(copy.themeDayLabel)}</button>
      <span class="util-dot" aria-hidden="true">·</span>
      <a class="language-switch" href="${localePath(other, page)}" lang="${other}" hreflang="${other}" aria-label="${esc(copy.languageSwitch)}">${esc(copy.otherLangShort)}</a>
    </div>
    <a class="quiet-funnel-link" href="${copy.funnelUrl}?from=portal_nav" target="_blank" rel="noopener">${esc(copy.quietFunnelNav)}</a>
  </div>
</div></header>
<main>${body}</main>
<div id="weakQuestionsBookmark" class="weak-bookmark-toast" role="region" aria-live="polite" hidden>
  ${SVG_BOOKMARK_RIBBON}
  <a class="weak-bookmark-link" data-weak-bookmark-link data-tpl="${esc(copy.weakBookmarkTpl)}" data-base-href="${copy.funnelUrl}" href="${copy.funnelUrl}?from=portal_weak_bookmark" target="_blank" rel="noopener">${esc(fill(copy.weakBookmarkTpl, { count: '3' }))}</a>
  <button type="button" class="weak-bookmark-close" data-dismiss-weak-bookmark aria-label="${esc(copy.weakBookmarkDismissLabel)}">×</button>
</div>
<footer class="site"><div class="wrap">
  <span>${esc(copy.footerName)}</span>
  <span>${esc(copy.footerLicense)} · <a href="${url('/labs/')}">${esc(copy.sections.labs)}</a> · <a href="${url('/about/')}">${esc(copy.footerAbout)}</a> · <a href="${FUNNEL_ORIGIN}/?from=portal_footer" target="_blank" rel="noopener">${esc(copy.footerCredit)}</a></span>
</div></footer>
<script>window.__IB_Q_STAGES__=${JSON.stringify(Object.fromEntries(questions.map(q => [q.id, q.stageKey])))};</script>
<script>${PORTAL_RUNTIME_JS}</script>
</body>
</html>`;
}

const slug = text => esc(text).toLowerCase().replace(/[^\w\u4e00-\u9fa5]+/g, '-');
const stripHtml = text => String(text ?? '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

function write(filename, content) {
  const path = join(DIST, filename);
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, content, 'utf8');
}

function writePage(locale, page, options) {
  write(locale.url(page).slice(1) + 'index.html', layout(locale, { page, ...options }));
}

function walk(dir) {
  const files = [];
  for (const name of readdirSync(dir).sort()) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) files.push(...walk(path));
    else if (name.endsWith('.md')) files.push(path);
  }
  return files;
}

const docs = walk(CONTENT).map(path => {
  const { meta, body } = parseFrontmatter(readFileSync(path, 'utf8'));
  const rel = relative(CONTENT, path).replace(/\\/g, '/').replace(/\.md$/, '');
  const legacyUrl = '/' + rel + '/';
  const url = legacyUrl.replace(/\/index\/$/, '/');
  const title = meta.title || body.match(/^# (.+)$/m)?.[1]?.trim() || rel;
  const category = meta.category || (rel.includes('/') ? rel.split('/')[0] : 'articles');
  return { meta, body, url, legacyUrl, title, category };
});

/* ---------- Extract 64 Public Questions & Authentic Rubric Checkpoints ---------- */
function extractQuestionDigest(question) {
  let lead = '';
  const fastMatch = question.html.match(/<div class="block fast">[\s\S]*?<p>([\s\S]*?)<\/p>/);
  const noteMatch = question.html.match(/<div class="note">([\s\S]*?)<\/div>/);
  if (fastMatch) {
    lead = stripHtml(fastMatch[1]).replace(/^[“"']|[”"']$/g, '').trim();
  } else if (noteMatch) {
    lead = stripHtml(noteMatch[1]).replace(/^先说人话[:：]\s*/, '').trim();
  }
  const coreTakeaway = lead
    ? (lead.length > 175 ? lead.slice(0, 174) + '…' : lead)
    : question.title;
  const firstClause = (noteMatch ? stripHtml(noteMatch[1]).replace(/^先说人话[:：]\s*/, '').trim() : lead)
    .split(/[。！？；]/)[0]
    .trim();
  const oneLine = firstClause.length > 48 ? firstClause.slice(0, 47) + '…' : (firstClause || coreTakeaway.slice(0, 46));
  return { oneLine, coreTakeaway };
}

function extractCheckpoints(question) {
  const pts = [];
  const summaries = [...question.html.matchAll(/<summary[^>]*>([\s\S]*?)<\/summary>/g)]
    .map(m => stripHtml(m[1]).replace(/^Q[:：]\s*/, '').trim())
    .filter(Boolean);
  for (const s of summaries) {
    if (pts.length >= 3) break;
    pts.push(s);
  }
  if (pts.length < 3) {
    const bolds = [...question.html.matchAll(/<b>(\d+\.\s*[^<]{4,68})<\/b>/g)].map(m => stripHtml(m[1]));
    for (const b of bolds) {
      if (pts.length >= 3) break;
      pts.push(b);
    }
  }
  if (pts.length === 0 && question.kw) {
    pts.push(question.kw);
  }
  return pts.slice(0, 3);
}

function mapFilterBucket(topic) {
  if (topic === 'harness') return { cat: 'harness', stage: 's1' };
  if (['infer', 'algo'].includes(topic)) return { cat: 'infer', stage: 's1' };
  if (['rag', 'ctx'].includes(topic)) return { cat: 'rag', stage: 's2' };
  return { cat: 'eval', stage: 's3' };
}

const bank = existsSync(BANK) ? JSON.parse(readFileSync(BANK, 'utf8')).questions : [];
const questions = [];
const seen = new Set();
for (const question of bank) {
  if (questions.length >= PUBLIC_QUESTION_LIMIT) break;
  const key = question.title.slice(0, 18);
  if (seen.has(key)) continue;
  seen.add(key);
  const { cat, stage } = mapFilterBucket(question.topic);
  const { oneLine, coreTakeaway } = extractQuestionDigest(question);
  questions.push({
    ...question,
    num: questions.length + 1,
    url: '/questions/q-' + (questions.length + 1) + '/',
    excerpt: stripHtml(question.html),
    oneLine,
    coreTakeaway,
    checkpoints: extractCheckpoints(question),
    filterCat: cat,
    stageKey: stage,
  });
}

const pages = [...NAV.map(([, url]) => url), '/', ...docs.map(doc => doc.url), ...questions.map(question => question.url)];
const urls = [...new Set(pages)];
const aliases = new Map(docs.filter(doc => doc.url !== doc.legacyUrl).map(doc => [doc.legacyUrl, doc.url]));

function localLink(href, locale) {
  const match = href.match(/^(\/(?!\/)[^?#]*)(.*)$/);
  if (!match) return href;
  const [, path, rest] = match;
  const canonical = aliases.get(path) || path;
  return urls.includes(canonical) ? locale.url(canonical) + rest : href;
}

const latest = [...docs].sort((a, b) => (b.meta.published_at || '').localeCompare(a.meta.published_at || ''));
const essays = latest.filter(doc => doc.category === 'guides');

function documentView(doc, locale) {
  const translated = locale.copy.articles[doc.url] ?? {};
  return {
    title: translated.title || doc.title,
    description: translated.description || doc.meta.description || '',
  };
}

function articleTags(doc, locale) {
  const tags = Array.isArray(doc.meta.tags) ? doc.meta.tags : [];
  return tags.map(tag => locale.copy.articleTags[tag] || tag);
}

function documentCard(doc, locale, showTags = false) {
  const { copy, url, number } = locale;
  const view = documentView(doc, locale);
  const level = copy.levels[doc.meta.level];
  const tags = showTags ? articleTags(doc, locale) : [];
  const minutes = fill(copy.readingTime, { minutes: number(doc.meta.estimated_reading_minutes || 10) });
  return `<a class="card"${showTags ? ' style="margin-bottom:14px"' : ''} href="${url(doc.url)}">
    <h3>${esc(view.title)}</h3><p>${esc(view.description)}</p>
    <div class="meta">${level ? `<span class="tag lv">${esc(level)}</span>` : ''}<span class="tag">${esc(minutes)}</span>${tags.map(tag => `<span class="tag">#${esc(tag)}</span>`).join('')}</div>
  </a>`;
}

function timeMarkup(value, locale) {
  return `<time datetime="${esc(value)}">${esc(locale.date(value))}</time>`;
}

function sourceLanguageNotice(locale) {
  return locale.language === 'en' ? `<p class="source-language">${esc(locale.copy.sourceLanguage)}</p>` : '';
}

function renderMarginFunnelNote(locale, href, isDoc = false) {
  const { copy } = locale;
  const prompt = isDoc ? copy.docMarginFunnelCopy : copy.marginFunnelCopy;
  const cta = isDoc ? copy.docMarginFunnelCta : copy.marginFunnelCta;
  return `<div class="margin-funnel-note">
    <div class="margin-funnel-left">${SVG_MARGIN_PEN_ICON}<span>${esc(prompt)}</span></div>
    <a class="margin-funnel-cta" href="${href}" target="_blank" rel="noopener">${esc(cta)}</a>
  </div>`;
}

function renderSwissQuestionRow(question, locale, defaultOpen = false) {
  const { copy, url } = locale;
  const shortTopic = copy.shortQuestionTopics[question.topic] || copy.questionTopics[question.topic] || question.topic;
  const freq = question.difficulty >= 5 ? copy.freqHigh : (question.difficulty >= 4 ? copy.freqCore : copy.freqFrequent);
  const topicMeta = `${shortTopic} · ${freq}`;
  const idxStr = String(question.num).padStart(2, '0');
  const qid = esc(question.id);
  const openClass = defaultOpen ? ' is-open' : '';
  const openAttr = defaultOpen ? '' : ' hidden';
  const hintAttr = defaultOpen ? ' hidden' : '';
  const btnText = defaultOpen ? copy.collapseBtnLabel : copy.maskBtnLabel;
  const searchHay = esc([question.title, shortTopic, question.oneLine, question.coreTakeaway, ...question.checkpoints].join(' '));

  return `<div class="swiss-row${openClass}" data-qid="${qid}" data-cat="${question.filterCat}" data-stage="${question.stageKey}" data-search="${searchHay}">
    <div class="swiss-row-bar">
      <div class="swiss-row-left">
        <span class="swiss-no">${idxStr}</span>
        <div class="swiss-title-stack">
          <h3><a href="${url(question.url)}" lang="zh-CN">${esc(question.title)}</a></h3>
          <p id="hint-${qid}" class="swiss-sub" lang="zh-CN"${hintAttr}>${esc(question.oneLine)}</p>
        </div>
      </div>
      <div class="swiss-row-right">
        <span class="topic-meta">${esc(topicMeta)}</span>
        <span class="status-pill-inline" data-status-badge data-lbl-mastered="${esc(copy.markedMasteredBadge)}" data-lbl-retry="${esc(copy.markedRetryBadge)}" hidden></span>
        <button type="button" class="mask-pill-btn" data-toggle-mask="${qid}" data-show-label="${esc(copy.maskBtnLabel)}" data-hide-label="${esc(copy.collapseBtnLabel)}" aria-expanded="${defaultOpen ? 'true' : 'false'}">${esc(btnText)}</button>
      </div>
    </div>
    <div id="rubric-${qid}" class="rubric-sheet"${openAttr}>
      <p class="core-takeaway" lang="zh-CN"><strong>${esc(copy.coreTakeawayPrefix)}</strong>${esc(question.coreTakeaway)}</p>
      ${question.checkpoints.length > 0 ? `<ol lang="zh-CN">${question.checkpoints.map(pt => `<li>${esc(pt)}</li>`).join('')}</ol>` : ''}
      <div class="rubric-actions-row">
        <div class="mastery-btns">
          <button type="button" class="weak-pill-btn" data-mark-q="${qid}" data-mark-state="retry" data-idle-label="${esc(copy.markRetryShort)}" data-active-label="${esc(copy.markedRetryBadge)}" aria-pressed="false">${esc(copy.markRetryShort)}</button>
          <button type="button" class="mastered-pill-btn" data-mark-q="${qid}" data-mark-state="mastered" data-idle-label="${esc(copy.markMasteredShort)}" data-active-label="${esc(copy.markedMasteredBadge)}" aria-pressed="false">${esc(copy.markMasteredShort)}</button>
        </div>
        <a class="full-breakdown-link" href="${url(question.url)}">${esc(copy.readFullBreakdown)}</a>
      </div>
      ${renderMarginFunnelNote(locale, `${FUNNEL_ORIGIN}/?from=portal_q&amp;q=${encodeURIComponent(question.id)}`)}
    </div>
  </div>`;
}

function renderSwissEssayRow(doc, idx, locale) {
  const { copy, url, number } = locale;
  const view = documentView(doc, locale);
  const minutes = fill(copy.readingTime, { minutes: number(doc.meta.estimated_reading_minutes || 10) });
  return `<div class="swiss-row" data-cat="essays">
    <div class="swiss-row-bar">
      <div class="swiss-row-left">
        <span class="swiss-kicker">${String(idx + 1).padStart(2, '0')}</span>
        <div class="swiss-title-stack">
          <h3><a href="${url(doc.url)}">${esc(view.title)}</a></h3>
          <p class="swiss-sub">${esc(view.description)}</p>
        </div>
      </div>
      <div class="swiss-row-right">
        <span class="topic-meta">${esc(minutes)}</span>
        <a class="mask-pill-btn" href="${url(doc.url)}">${esc(copy.readEssay)}</a>
      </div>
    </div>
  </div>`;
}

function interactiveEvalSandbox(locale) {
  const isEn = locale.language === 'en';
  return `<div class="interactive-fig">
    <div class="interactive-fig-head">
      <span class="badge accent">${isEn ? 'Counterfactual Evaluation Gate' : '交互对比 · 反事实真调用门禁'}</span>
      <div class="filter-pills">
        <button type="button" class="filter-pill" data-cf-tab="gate" aria-pressed="true">${isEn ? '✓ Counterfactual Gate' : '✓ 反事实真调用门禁'}</button>
        <button type="button" class="filter-pill" data-cf-tab="trap" aria-pressed="false">${isEn ? '✕ Fake-AI Template Trap' : '✕ 壳通脑假填空陷阱'}</button>
      </div>
    </div>
    <div data-cf-pane="gate">
      <pre><code># 真调用硬证据 + 跨输入语义差异度 (剥离项目名后重合率必须 < 0.25)
assert res_edge.generation_mode == "llm" and res_edge.tokens_used > 0
assert jaccard_overlap(strip_names(res_edge.questions), strip_names(res_rag.questions)) &lt; 0.25</code></pre>
    </div>
    <div data-cf-pane="trap" hidden>
      <pre><code># 典型伪 AI 反模式：吞掉 llm_adapter，不管什么架构永远返回同一套固定模板 (0 Token 消耗)
def generate_followups(project_name: str, **_kwargs):
    return {"tokens_used": 0, "questions": [f"你在 {project_name} 中遇到的最大挑战是什么？"]}</code></pre>
    </div>
  </div>`;
}

function docPage(doc, locale) {
  const { copy, url, number } = locale;
  const { title, description } = documentView(doc, locale);
  const category = copy.sections[doc.category] || copy.sections.articles;
  const categoryPage = SECTIONS.includes(doc.category) ? '/' + doc.category + '/' : null;
  const heading = doc.meta.title
    ? `<h1>${esc(title)}</h1>${title !== doc.title ? `<p class="source-title" lang="zh-CN">${esc(doc.title)}</p>` : ''}`
    : '';
  const html = renderMd(doc.body, href => localLink(href, locale)).replace(/<h2>(.*?)<\/h2>/g, (_match, text) =>
    `<h2 id="${slug(text.replace(/<[^>]+>/g, ''))}">${text}</h2>`);
  const toc = [...html.matchAll(/<h2 id="([^"]+)">(.*?)<\/h2>/g)]
    .map(([, id, text]) => `<a href="#${id}" lang="zh-CN">${text}</a>`).join('');
  const updated = doc.meta.updated_at || doc.meta.published_at;
  const metadata = [
    esc(category),
    copy.levels[doc.meta.level] && esc(copy.levels[doc.meta.level]),
    esc(fill(copy.estimatedReadingTime, { minutes: number(doc.meta.estimated_reading_minutes || 10) })),
    updated && fill(esc(copy.updated), { date: timeMarkup(updated, locale) }),
    articleTags(doc, locale).map(esc).join(' / '),
  ].filter(Boolean).join(' · ');

  const extraSandbox = (doc.url.includes('eval') || doc.url.includes('hallucination')) ? interactiveEvalSandbox(locale) : '';
  const isEn = locale.language === 'en';
  const targetBucket = (doc.url.includes('eval') || doc.url.includes('hallucination'))
    ? 'eval'
    : (doc.url.includes('rag') || doc.url.includes('memory')) ? 'rag' : 'harness';
  const relatedQs = questions.filter(q => q.filterCat === targetBucket).slice(0, 2);
  const tocRelatedHtml = relatedQs.length > 0
    ? `<div class="toc-rel"><div class="t">${isEn ? 'Related Self-Test Qs' : '关联遮罩自测题'}</div>${relatedQs.map(q => `<a href="${url(q.url)}" lang="zh-CN">Q${String(q.num).padStart(2, '0')} · ${esc(q.title)}</a>`).join('')}</div>`
    : '';

  const body = `<div class="wrap"><article class="page${toc ? ' with-toc' : ''}">
    ${toc ? `<aside class="toc" aria-label="${esc(copy.toc)}"><div class="t">${esc(copy.toc)}</div>${toc}${tocRelatedHtml}</aside>` : ''}
    <div class="doc">
      ${heading}
      <div class="pmeta">${metadata}</div>
      ${sourceLanguageNotice(locale)}
      <div lang="zh-CN">${html}</div>
      ${extraSandbox}
      <div style="margin-top:32px">${renderMarginFunnelNote(locale, `${FUNNEL_ORIGIN}/?from=portal_doc`, true)}</div>
      ${categoryPage ? `<p style="margin-top:24px"><a href="${url(categoryPage)}">${esc(fill(copy.backToSection, { section: category }))}</a></p>` : ''}
    </div>
  </article></div>`;
  writePage(locale, doc.url, {
    title,
    desc: description,
    body,
    activeNav: categoryPage ?? (doc.category === 'about' ? '/about/' : ''),
    showReadingBar: true,
  });
}

function renderQuestionBankSection(locale) {
  const { copy, number } = locale;
  const isEn = locale.language === 'en';
  const emptyRetryText = isEn
    ? 'No matching questions found — adjust your filter or mark questions as "Mark Weak" inside any unveiled card.'
    : '暂无匹配的题目 — 请调整筛选词，或在展开题卡后点击「标为待重练」加入待攻克清单。';

  return `<div class="bank-toolbar">
    <div class="filter-pills" role="toolbar" aria-label="Question category filter">
      <button type="button" class="filter-pill" data-filter-cat="all" aria-pressed="true">${esc(copy.filterAllV32)} (${number(questions.length)})</button>
      <button type="button" class="filter-pill" data-filter-cat="harness" aria-pressed="false">${esc(copy.filterHarnessV32)}</button>
      <button type="button" class="filter-pill" data-filter-cat="rag" aria-pressed="false">${esc(copy.filterRagV32)}</button>
      <button type="button" class="filter-pill" data-filter-cat="infer" aria-pressed="false">${esc(copy.filterInferV32)}</button>
      <button type="button" class="filter-pill" data-filter-cat="eval" aria-pressed="false">${esc(copy.filterEvalV32)}</button>
      <button type="button" class="filter-pill" data-filter-cat="retry" aria-pressed="false">${esc(copy.filterRetryV32)}</button>
    </div>
    <input type="search" class="live-q-search" data-live-q-search placeholder="${esc(copy.liveSearchPlaceholder)}" aria-label="${esc(copy.liveSearchPlaceholder)}">
  </div>
  <div class="ghost-list-wrap">
    <div class="swiss-table" data-question-table>
      ${questions.map((q, idx) => renderSwissQuestionRow(q, locale, idx === 0)).join('\n')}
      <div class="swiss-empty-hint" hidden>${esc(emptyRetryText)}</div>
    </div>
  </div>`;
}

function homePage(locale) {
  const { copy, url } = locale;
  const pathDocs = docs.filter(d => d.category === 'paths');
  const companionDocs = [...pathDocs, ...essays.slice(0, 5)];

  const body = `<div class="wrap">
  <section class="hero-drygoods">
    <div class="hero-drygoods-copy">
      <h1>${esc(copy.heroTitleV32)}</h1>
      <p>${esc(copy.heroSubtitleV32)}</p>
    </div>
    ${SVG_HERO_NOTEBOOK_DOODLE}
  </section>

  <section class="block" id="self-test-directory" style="padding-top:8px">
    ${renderQuestionBankSection(locale)}
  </section>

  <section class="block" id="companion-guides">
    <div class="sec-head">
      <h2>${esc(copy.companionSectionTitle)}</h2>
      <a class="mask-pill-btn" href="${url('/guides/')}">${esc(copy.companionSectionLink)}</a>
    </div>
    <div class="swiss-table">
      ${companionDocs.map((doc, idx) => renderSwissEssayRow(doc, idx, locale)).join('\n')}
    </div>
  </section>
</div>`;
  writePage(locale, '/', { title: copy.heroTitleV32, desc: copy.homeDescription, body, activeNav: '/questions/' });
}

function sectionPage(category, locale) {
  const { copy } = locale;
  const page = '/' + category + '/';
  const title = copy.sections[category];
  const desc = copy.sectionDescriptions[category];
  const items = docs.filter(doc => doc.category === category);
  const body = `<div class="wrap"><div class="list-head"><h1>${esc(title)}</h1><p>${esc(desc)}</p></div>
  <section class="block"><div class="swiss-table">${items.map((doc, idx) => renderSwissEssayRow(doc, idx, locale)).join('\n')}</div></section></div>`;
  writePage(locale, page, { title, desc, body, activeNav: page });
}

function questionDifficulty(question, locale) {
  const count = Math.min(5, question.difficulty || 3);
  return `<span aria-label="${esc(fill(locale.copy.difficulty, { count: locale.number(count) }))}">${'★'.repeat(count)}</span>`;
}

function questionPages(locale) {
  const { copy, url, number } = locale;
  const topicName = question => copy.questionTopics[question.topic] || question.topic;
  const title = copy.sections.questions;
  const body = `<div class="wrap">
    <section class="hero-drygoods">
      <div class="hero-drygoods-copy">
        <h1>${esc(copy.heroTitleV32)}</h1>
        <p>${esc(copy.heroSubtitleV32)}</p>
      </div>
      ${SVG_HERO_NOTEBOOK_DOODLE}
    </section>
    <section class="block" style="padding-top:8px">
      ${renderQuestionBankSection(locale)}
    </section>
  </div>`;
  writePage(locale, '/questions/', { title, desc: copy.questionListDescription, body, activeNav: '/questions/' });

  questions.forEach((question, i) => {
    const topic = topicName(question);
    const qid = esc(question.id);
    const body = `<div class="wrap"><article class="page"><div class="doc">
      <h1 lang="zh-CN">${esc(question.title)}</h1>
      <div class="pmeta">${esc(copy.sections.questions)} · ${esc(topic)} · ${questionDifficulty(question, locale)}${question.company ? ' · ' + esc(question.company) : ''}</div>
      ${sourceLanguageNotice(locale)}
      <div class="mastery-btns" style="margin-bottom:22px">
        <button type="button" class="weak-pill-btn" data-mark-q="${qid}" data-mark-state="retry" data-idle-label="${esc(copy.markRetryShort)}" data-active-label="${esc(copy.markedRetryBadge)}" aria-pressed="false">${esc(copy.markRetryShort)}</button>
        <button type="button" class="mastered-pill-btn" data-mark-q="${qid}" data-mark-state="mastered" data-idle-label="${esc(copy.markMasteredShort)}" data-active-label="${esc(copy.markedMasteredBadge)}" aria-pressed="false">${esc(copy.markMasteredShort)}</button>
      </div>
      <div class="bank-answer" lang="zh-CN">${SD_MARKER_DEFS}${transformAnswer(question.html)}</div>
      <p style="margin-top:26px"><a href="${url('/questions/')}">${esc(copy.backToQuestions)}</a></p>
      <div style="margin-top:20px">${renderMarginFunnelNote(locale, `${FUNNEL_ORIGIN}/?from=portal_q_detail&amp;q=${encodeURIComponent(question.id)}`)}</div>
    </div></article></div>`;
    writePage(locale, question.url, {
      title: fill(copy.questionTitle, { number: number(i + 1), title: question.title }),
      desc: fill(copy.questionDescription, { number: number(i + 1), topic }),
      body,
      activeNav: '/questions/',
      showReadingBar: true,
    });
  });
}

function searchIndex(locale) {
  const { copy, url, language } = locale;
  return [
    ...docs.map(doc => {
      const view = documentView(doc, locale);
      const tags = Array.isArray(doc.meta.tags) ? doc.meta.tags : [];
      return {
        t: view.title, d: view.description, u: url(doc.url), c: doc.category,
        k: [doc.title, doc.meta.description, ...tags, ...articleTags(doc, locale), stripHtml(renderMd(doc.body, href => href))].filter(Boolean).join(' '),
        l: view.title === doc.title ? 'zh-CN' : language,
      };
    }),
    ...questions.map(question => ({
      t: question.title, d: question.excerpt.slice(0, 80), u: url(question.url), c: 'questions',
      k: [question.excerpt, question.company, copy.questionTopics[question.topic], question.topic].filter(Boolean).join(' '),
      l: 'zh-CN',
    })),
  ];
}

function searchPage(locale) {
  const { copy, url, language } = locale;
  const config = JSON.stringify({
    language, index: url('/search.json'), categories: copy.sections, loading: copy.searchLoading,
    empty: copy.searchNoResults, one: copy.searchOneResult, many: copy.searchManyResults, unavailable: copy.searchUnavailable,
  }).replace(/</g, '\\u003c');
  const body = `<div class="wrap"><div class="list-head"><h1>${esc(copy.sections.search)}</h1>
    <p>${esc(copy.searchDescription)}</p>
    <form class="search-form" action="${url('/search/')}" role="search">
      <input name="q" type="search" required aria-label="${esc(copy.searchLabel)}" placeholder="${esc(copy.searchPlaceholder)}">
      <button class="btn primary">${esc(copy.searchAction)}</button>
    </form>
  </div>
  <section class="block">
    <p id="search-status" role="status">${esc(copy.searchPrompt)}</p>
    <ul id="search-results" class="search-results"></ul>
  </section>
</div>
<script type="module">
const settings = ${config};
const search = new URLSearchParams(location.search);
const query = search.get('q')?.trim() || '';
const status = document.querySelector('#search-status');
if (query) {
  document.querySelector('input[name="q"]').value = query;
  document.querySelector('.language-switch').search = '?' + new URLSearchParams({ q: query });
  status.textContent = settings.loading;
  try {
    const response = await fetch(settings.index);
    if (!response.ok) throw new Error('Search index unavailable');
    const terms = query.toLocaleLowerCase(settings.language).split(/\\s+/);
    const rows = (await response.json()).filter(row => {
      const text = [row.t, row.d, settings.categories[row.c], row.k].join(' ').toLocaleLowerCase(settings.language);
      return terms.every(term => text.includes(term));
    });
    if (rows.length) {
      const label = rows.length === 1 ? settings.one : settings.many;
      status.textContent = label.replace('{count}', new Intl.NumberFormat(settings.language).format(rows.length));
    } else {
      status.textContent = settings.empty.replace('{query}', () => query);
    }
    const fragment = document.createDocumentFragment();
    for (const row of rows) {
      const item = document.createElement('li');
      const link = document.createElement('a');
      link.href = row.u;
      link.lang = row.l;
      link.style.fontFamily = 'var(--font-serif)';
      link.style.fontSize = '18px';
      link.textContent = row.t;
      const category = document.createElement('small');
      category.style.fontFamily = 'var(--font-mono)';
      category.style.color = 'var(--text-muted)';
      category.textContent = ' · ' + (settings.categories[row.c] || settings.categories.articles);
      const description = document.createElement('div');
      if (row.c === 'questions') description.lang = 'zh-CN';
      description.style.color = 'var(--text-secondary)';
      description.style.fontSize = '13.5px';
      description.style.marginTop = '4px';
      description.textContent = row.d;
      item.append(link, category, description);
      fragment.append(item);
    }
    document.querySelector('#search-results').replaceChildren(fragment);
  } catch {
    status.textContent = settings.unavailable;
  }
}
</script>`;
  writePage(locale, '/search/', { title: copy.sections.search, desc: copy.searchDescription, body, activeNav: '/search/' });
  write(url('/search.json').slice(1), JSON.stringify(searchIndex(locale)));
}

for (const language of LANGUAGES) {
  const locale = loadLocale(language);
  homePage(locale);
  for (const category of SECTIONS) sectionPage(category, locale);
  for (const doc of docs) docPage(doc, locale);
  questionPages(locale);
  searchPage(locale);
  for (const [legacy, canonical] of aliases) {
    const title = documentView(docs.find(doc => doc.url === canonical), locale).title;
    const target = locale.url(canonical);
    write(locale.url(legacy).slice(1) + 'index.html', layout(locale, {
      page: canonical, title, extraHead: `<meta http-equiv="refresh" content="0; url=${target}">`,
      body: `<div class="wrap"><a href="${target}">${esc(title)}</a></div>`,
    }));
  }
}

write('sitemap.xml', `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">
${urls.flatMap(page => LANGUAGES.map(language => `  <url>
    <loc>${esc(SITE + localePath(language, page))}</loc>
    ${LANGUAGES.map(code => `<xhtml:link rel="alternate" hreflang="${code}" href="${esc(SITE + localePath(code, page))}"/>`).join('\n    ')}
  </url>`)).join('\n')}
</urlset>
`);
write('robots.txt', `User-agent: *\nAllow: /\nSitemap: ${SITE}/sitemap.xml\n`);
write('favicon.svg', `<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32" fill="none">
  <rect width="32" height="32" rx="7" fill="#F6F3EC"/>
  <path d="M6 8.5C6 7.4 6.9 6.5 8 6.5H15.2V25H8C6.9 25 6 24.1 6 23V8.5Z" stroke="#1C1A17" stroke-width="1.8"/>
  <path d="M26 8.5C26 7.4 25.1 6.5 24 6.5H16.8V25H24C25.1 25 26 24.1 26 23V8.5Z" stroke="#1C1A17" stroke-width="1.8"/>
  <path d="M9.5 12H13M19 12H22.5" stroke="#A8382B" stroke-width="1.7" stroke-linecap="round"/>
</svg>`);

console.log(`[portal] ${urls.length} pages per language, ${docs.length} articles and ${questions.length} public questions → ${DIST}`);
