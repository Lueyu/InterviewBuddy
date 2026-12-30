/**
 * Standalone, framework-agnostic damped auto-scroll controller for streaming containers.
 * Smoothly interpolates small line-wrap height increments (~24-160px) via rAF instead of
 * snapping `scrollTop` by a full line height every wrap, while immediately yielding on user scroll-up.
 */

const SMOOTH_MAX_GAP_PX = 160;
const FOLLOW_TAU_SEC = 0.075;
const SETTLE_EPSILON_PX = 0.75;

function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false;
  }
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

export interface SmoothAutoScroller {
  /** Smoothly glides toward bottom for small streaming line-wraps; snaps on large jumps. */
  follow(): void;
  /** Immediately snaps to bottom and cancels any active glide loop. */
  snap(): void;
  /** Cancels any active glide loop immediately (e.g. user scrolled upward or unmount). */
  cancel(): void;
}

export interface SmoothAutoScrollerOptions {
  getElement: () => HTMLElement | null;
  isPinned: () => boolean;
  onSync?: (el: HTMLElement) => void;
}

export function createSmoothAutoScroller(options: SmoothAutoScrollerOptions): SmoothAutoScroller {
  let rafId: number | null = null;
  let lastFrameMs: number | null = null;

  const cancel = () => {
    if (rafId !== null && typeof window !== "undefined" && typeof window.cancelAnimationFrame === "function") {
      window.cancelAnimationFrame(rafId);
    }
    rafId = null;
    lastFrameMs = null;
  };

  const snapNow = () => {
    cancel();
    const el = options.getElement();
    if (!el || !options.isPinned()) return;
    el.scrollTop = Math.max(0, el.scrollHeight - el.clientHeight);
    options.onSync?.(el);
  };

  const tick = (ts: number) => {
    rafId = null;
    const el = options.getElement();
    if (!el || !options.isPinned()) {
      lastFrameMs = null;
      return;
    }

    const maxTop = Math.max(0, el.scrollHeight - el.clientHeight);
    const dist = maxTop - el.scrollTop;
    if (dist <= SETTLE_EPSILON_PX) {
      if (dist > 0) {
        el.scrollTop = maxTop;
      }
      // Always sync even when dist <= 0 (e.g. after content height shrinks) so onScroll never holds stale scrollHeight.
      options.onSync?.(el);
      lastFrameMs = null;
      return;
    }

    if (dist > SMOOTH_MAX_GAP_PX || prefersReducedMotion()) {
      el.scrollTop = maxTop;
      options.onSync?.(el);
      lastFrameMs = null;
      return;
    }

    const dtSec =
      lastFrameMs === null ? 1 / 60 : Math.max(0.001, Math.min(0.05, (ts - lastFrameMs) / 1000));
    lastFrameMs = ts;

    const factor = 1 - Math.exp(-dtSec / FOLLOW_TAU_SEC);
    const stepPx = Math.min(dist, Math.max(1, Math.round(dist * factor)));
    const beforeTop = el.scrollTop;
    el.scrollTop = Math.min(maxTop, beforeTop + stepPx);
    options.onSync?.(el);

    // Guard against browser subpixel/clamping stagnation so rAF always terminates cleanly.
    const remaining = maxTop - el.scrollTop;
    if (el.scrollTop === beforeTop || remaining <= SETTLE_EPSILON_PX) {
      if (remaining > 0) {
        el.scrollTop = maxTop;
        options.onSync?.(el);
      }
      lastFrameMs = null;
      return;
    }

    rafId = window.requestAnimationFrame(tick);
  };

  const follow = () => {
    if (!options.isPinned()) return;
    if (
      typeof window === "undefined" ||
      typeof window.requestAnimationFrame !== "function" ||
      prefersReducedMotion()
    ) {
      snapNow();
      return;
    }
    if (rafId === null) {
      lastFrameMs = null;
      rafId = window.requestAnimationFrame(tick);
    }
  };

  return { follow, snap: snapNow, cancel };
}
