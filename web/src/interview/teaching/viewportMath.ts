export interface ViewportTransform {
  scale: number;
  tx: number;
  ty: number;
}

export const MIN_VIEWPORT_ZOOM = 0.15;
export const MAX_VIEWPORT_ZOOM = 4;
const MIN_INLINE_FIT_SCALE = 0.2;

export function clamp(value: number, min: number, max: number): number {
  if (Number.isNaN(value)) return min;
  if (value === Infinity) return max;
  if (value === -Infinity) return min;
  return Math.min(max, Math.max(min, value));
}

/**
 * Compute scale factor so an inline visual fits completely inside its card width
 * with zero horizontal overflow. Never enlarges past 1.0 inline.
 */
export function computeInlineFitScale(
  contentWidth: number,
  containerWidth: number | null | undefined,
  minScale = MIN_INLINE_FIT_SCALE,
): number {
  if (
    !Number.isFinite(contentWidth) ||
    contentWidth <= 0 ||
    containerWidth == null ||
    !Number.isFinite(containerWidth) ||
    containerWidth <= 0
  ) {
    return 1;
  }
  if (contentWidth <= containerWidth) return 1;
  return clamp(containerWidth / contentWidth, minScale, 1);
}

/**
 * Compute scale + translation that fits and centers content inside a fullscreen stage.
 */
export function computeFitTransform(
  contentW: number,
  contentH: number,
  stageW: number,
  stageH: number,
  opts?: { pad?: number; minScale?: number; maxScale?: number },
): ViewportTransform {
  const safeW = Number.isFinite(contentW) && contentW > 0 ? contentW : 640;
  const safeH = Number.isFinite(contentH) && contentH > 0 ? contentH : 320;
  const viewW = Number.isFinite(stageW) && stageW > 0 ? stageW : 960;
  const viewH = Number.isFinite(stageH) && stageH > 0 ? stageH : 600;
  const pad = opts?.pad ?? (viewW < 520 ? 18 : 40);
  const minScale = opts?.minScale ?? MIN_VIEWPORT_ZOOM;
  const maxScale = opts?.maxScale ?? 1.35;

  const availW = Math.max(80, viewW - pad * 2);
  const availH = Math.max(80, viewH - pad * 2);
  const rawScale = Math.min(availW / safeW, availH / safeH);
  const scale = clamp(rawScale, minScale, maxScale);
  return computeCenteredTransform(safeW, safeH, viewW, viewH, scale);
}

/**
 * Center content inside a stage at a specific scale (used for 1:1 reset and fit).
 */
export function computeCenteredTransform(
  contentW: number,
  contentH: number,
  stageW: number,
  stageH: number,
  scale: number,
): ViewportTransform {
  const safeW = Number.isFinite(contentW) && contentW > 0 ? contentW : 640;
  const safeH = Number.isFinite(contentH) && contentH > 0 ? contentH : 320;
  const viewW = Number.isFinite(stageW) && stageW > 0 ? stageW : 960;
  const viewH = Number.isFinite(stageH) && stageH > 0 ? stageH : 600;
  const safeScale = clamp(scale, MIN_VIEWPORT_ZOOM, MAX_VIEWPORT_ZOOM);
  const tx = (viewW - safeW * safeScale) / 2;
  const ty = (viewH - safeH * safeScale) / 2;
  return { scale: safeScale, tx, ty };
}

/**
 * Zoom to targetScale while keeping the content point under (anchorX, anchorY) stationary.
 */
export function zoomAroundPoint(
  state: ViewportTransform,
  targetScale: number,
  anchorX: number,
  anchorY: number,
  minScale = MIN_VIEWPORT_ZOOM,
  maxScale = MAX_VIEWPORT_ZOOM,
): ViewportTransform {
  const curScale = Number.isFinite(state.scale) && state.scale > 0 ? state.scale : 1;
  const curTx = Number.isFinite(state.tx) ? state.tx : 0;
  const curTy = Number.isFinite(state.ty) ? state.ty : 0;
  const ax = Number.isFinite(anchorX) ? anchorX : 0;
  const ay = Number.isFinite(anchorY) ? anchorY : 0;
  const nextScale = clamp(targetScale, minScale, maxScale);
  const worldX = (ax - curTx) / curScale;
  const worldY = (ay - curTy) / curScale;
  return {
    scale: nextScale,
    tx: ax - worldX * nextScale,
    ty: ay - worldY * nextScale,
  };
}

/**
 * Extract natural pixel dimensions from an SVG markup string via viewBox or numeric width/height.
 */
export function parseSvgIntrinsicSize(svgHtml: string): { width: number; height: number } | null {
  if (!svgHtml) return null;
  const svgOpen = svgHtml.match(/<svg\b[^>]*>/i)?.[0];
  if (!svgOpen) return null;

  const vbMatch = svgOpen.match(/\bviewBox\s*=\s*["']([^"']+)["']/i);
  if (vbMatch) {
    const parts = vbMatch[1]
      .trim()
      .split(/[\s,]+/)
      .map((n) => Number.parseFloat(n));
    if (
      parts.length === 4 &&
      Number.isFinite(parts[2]) &&
      Number.isFinite(parts[3]) &&
      parts[2] > 0 &&
      parts[3] > 0
    ) {
      return { width: Math.ceil(parts[2]), height: Math.ceil(parts[3]) };
    }
  }

  const wMatch = svgOpen.match(/\bwidth\s*=\s*["']\s*([0-9]+(?:\.[0-9]+)?)(?:px)?\s*["']/i);
  const hMatch = svgOpen.match(/\bheight\s*=\s*["']\s*([0-9]+(?:\.[0-9]+)?)(?:px)?\s*["']/i);
  if (wMatch && hMatch) {
    const w = Number.parseFloat(wMatch[1]);
    const h = Number.parseFloat(hMatch[1]);
    if (Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0) {
      return { width: Math.ceil(w), height: Math.ceil(h) };
    }
  }
  return null;
}

const RELATION_COMMANDS = new Set([
  "approx",
  "equiv",
  "propto",
  "le",
  "ge",
  "leq",
  "geq",
  "simeq",
  "sim",
  "ne",
  "neq",
  "to",
  "rightarrow",
  "Rightarrow",
  "iff",
  "Leftrightarrow",
  "triangleq",
]);

const OPEN_DELIM_COMMANDS = new Set(["langle", "lfloor", "lceil", "lbrace", "lbrack"]);
const CLOSE_DELIM_COMMANDS = new Set(["rangle", "rfloor", "rceil", "rbrace", "rbrack"]);

const EDGE_SPACING_TOKENS = ["\\qquad", "\\quad", "\\,", "\\;", "\\:", "\\!", "\\ ", "~"];

function stripEdgeLatexSpacing(part: string): string {
  let out = part.trim();
  let changed = true;
  while (changed && out.length > 0) {
    changed = false;
    for (const tok of EDGE_SPACING_TOKENS) {
      if (out.startsWith(tok)) {
        out = out.slice(tok.length).trimStart();
        changed = true;
      }
      if (out.endsWith(tok)) {
        out = out.slice(0, out.length - tok.length).trimEnd();
        changed = true;
      }
    }
  }
  return out;
}

function consumeLatexDelimiter(src: string, start: number): number {
  let i = start;
  while (i < src.length && /\s/.test(src[i])) i += 1;
  if (i >= src.length) return i;
  if (src[i] === "\\") {
    i += 1;
    if (i < src.length && /[A-Za-z]/.test(src[i])) {
      while (i < src.length && /[A-Za-z]/.test(src[i])) i += 1;
    } else if (i < src.length) {
      i += 1;
    }
    return i;
  }
  return i + 1;
}

/**
 * Formats long single-line multi-equation LaTeX (e.g. "BM25 = ..., S_RRF = ..., S_final = ...")
 * into vertically stacked display equations using `\begin{gathered}...\end{gathered}` while
 * respecting nested braces/brackets/parentheses and `\left...\right` delimiters.
 */
export function formatDisplayLatex(rawLatex: string): string {
  const src = String(rawLatex || "").trim();
  if (!src) return rawLatex;
  if (/\\\\|\\begin\s*\{/.test(src) || /(^|[^\\])%/.test(src)) return rawLatex;
  if (src.length < 56 && !src.includes("\\frac") && !src.includes("\\sum")) {
    return rawLatex;
  }

  let braceDepth = 0;
  let bracketDepth = 0;
  let parenDepth = 0;
  let leftRightDepth = 0;
  let delimDepth = 0;

  const relationPositions: number[] = [];
  const separatorPositions: number[] = [];
  const atTopLevel = () =>
    braceDepth === 0 &&
    bracketDepth === 0 &&
    parenDepth === 0 &&
    leftRightDepth === 0 &&
    delimDepth === 0;

  for (let i = 0; i < src.length; ) {
    const ch = src[i];
    if (ch === "\\") {
      let j = i + 1;
      if (j < src.length && /[A-Za-z]/.test(src[j])) {
        while (j < src.length && /[A-Za-z]/.test(src[j])) j += 1;
        const cmd = src.slice(i + 1, j);
        if (cmd === "left") {
          leftRightDepth += 1;
          i = consumeLatexDelimiter(src, j);
          continue;
        }
        if (cmd === "right") {
          leftRightDepth = Math.max(0, leftRightDepth - 1);
          i = consumeLatexDelimiter(src, j);
          continue;
        }
        if (OPEN_DELIM_COMMANDS.has(cmd)) {
          delimDepth += 1;
        } else if (CLOSE_DELIM_COMMANDS.has(cmd)) {
          delimDepth = Math.max(0, delimDepth - 1);
        } else if (atTopLevel() && RELATION_COMMANDS.has(cmd)) {
          relationPositions.push(i);
        }
        i = j;
        continue;
      }
      if (j < src.length) {
        if (src[j] === "{") {
          braceDepth += 1;
        } else if (src[j] === "}") {
          braceDepth = Math.max(0, braceDepth - 1);
        }
      }
      i = Math.min(src.length, j + 1);
      continue;
    }

    if (ch === "{") {
      braceDepth += 1;
    } else if (ch === "}") {
      braceDepth = Math.max(0, braceDepth - 1);
    } else if (ch === "[") {
      bracketDepth += 1;
    } else if (ch === "]") {
      bracketDepth = Math.max(0, bracketDepth - 1);
    } else if (ch === "(") {
      parenDepth += 1;
    } else if (ch === ")") {
      parenDepth = Math.max(0, parenDepth - 1);
    } else if (atTopLevel()) {
      if (ch === "=" || ch === "<" || ch === ">") {
        relationPositions.push(i);
      } else if (ch === "," || ch === ";") {
        separatorPositions.push(i);
      }
    }
    i += 1;
  }

  if (separatorPositions.length === 0 || relationPositions.length < 2) {
    return rawLatex;
  }

  const hasRelationInRange = (start: number, end: number) =>
    relationPositions.some((pos) => pos >= start && pos < end);
  const isSubstantial = (segment: string) =>
    segment.length >= 34 || /\\(?:frac|dfrac|tfrac|sum|prod|int)\b/.test(segment);

  const segments: string[] = [];
  let sliceStart = 0;

  for (let sIdx = 0; sIdx < separatorPositions.length; sIdx += 1) {
    const sepPos = separatorPositions[sIdx];
    const nextSepPos =
      sIdx + 1 < separatorPositions.length ? separatorPositions[sIdx + 1] : src.length;
    const leftRaw = src.slice(sliceStart, sepPos);
    const rightLookahead = src.slice(sepPos + 1, nextSepPos);
    const leftClean = stripEdgeLatexSpacing(leftRaw);
    const rightClean = stripEdgeLatexSpacing(rightLookahead);

    if (
      leftClean &&
      hasRelationInRange(sliceStart, sepPos) &&
      hasRelationInRange(sepPos + 1, src.length)
    ) {
      // Keep tiny trailing parameter note (e.g. ", \tau = 0.50") attached when both halves are short
      const isShortTrailingNote =
        sIdx === separatorPositions.length - 1 &&
        rightClean.length <= 24 &&
        leftClean.length <= 68 &&
        !/\\(?:frac|dfrac|tfrac|sum|prod|int)\b/.test(rightClean) &&
        !/\\(?:frac|dfrac|tfrac|sum|prod|int)\b/.test(leftClean);
      if (!isShortTrailingNote && (isSubstantial(leftClean) || isSubstantial(rightClean))) {
        segments.push(leftClean);
        sliceStart = sepPos + 1;
      }
    }
  }

  const tail = stripEdgeLatexSpacing(src.slice(sliceStart));
  if (tail) {
    segments.push(tail);
  }

  if (segments.length < 2) {
    return rawLatex;
  }

  return `\\begin{gathered}\n${segments.join(" \\\\[10pt]\n")}\n\\end{gathered}`;
}

/**
 * Estimates CJK-aware visual glyph width in em-like units for SVG label fitting.
 */
export function measureVisualCharUnits(ch: string): number {
  if (/[il.,:;|!\s]/.test(ch)) return 0.36;
  if (/[a-z0-9_()/=-]/.test(ch)) return 0.6;
  if (/[A-LN-VX-Z]/.test(ch)) return 0.76;
  return 1.02;
}

/**
 * Truncates text cleanly to a CJK-aware visual unit budget with an ellipsis when needed.
 */
export function truncateVisualText(text: string, maxUnits: number): string {
  const clean = String(text || "").trim();
  if (!clean || !Number.isFinite(maxUnits) || maxUnits <= 1) return clean;
  let used = 0;
  let out = "";
  const chars = Array.from(clean);
  for (let i = 0; i < chars.length; i += 1) {
    const u = measureVisualCharUnits(chars[i]);
    if (used + u > maxUnits) {
      const trimmed = Array.from(out.trimEnd());
      let trimUnits = trimmed.reduce((s, c) => s + measureVisualCharUnits(c), 0);
      while (trimmed.length > 1 && trimUnits + 0.9 > maxUnits) {
        const popped = trimmed.pop();
        if (popped) trimUnits -= measureVisualCharUnits(popped);
      }
      return `${trimmed.join("")}…`;
    }
    out += chars[i];
    used += u;
  }
  return clean;
}
