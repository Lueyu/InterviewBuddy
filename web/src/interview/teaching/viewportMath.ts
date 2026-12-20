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
