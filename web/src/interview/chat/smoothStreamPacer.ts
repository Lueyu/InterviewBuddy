import { useEffect, useRef, useState } from "react";

/**
 * Pure, framework-agnostic adaptive stream pacer (EMA velocity + proportional catch-up).
 * Smooths bursty SSE arrival into steady 60/120fps grapheme-safe visual steps
 * targeting a Claude/Gemini-like silky feel (~75ms micro-buffer, ~180ms fast-drain).
 */

const TARGET_BUFFER_SECONDS = 0.075;
const MIN_BUFFER_CHARS = 2;
const MAX_BUFFER_CHARS = 24;
const PROPORTIONAL_GAIN = 5.0;
const EMA_ALPHA = 0.25;
const DEFAULT_INITIAL_RATE = 48; // chars/sec warm start
const MIN_ACTIVE_RATE = 18; // chars/sec gentle floor when buffer holds text
const IDLE_GLIDE_WINDOW_SEC = 0.32;
const DRAIN_TARGET_MS = 190;
const DRAIN_HARD_CAP_MS = 260;

type GraphemeSegmenter = {
  segment(input: string): Iterable<{ index: number; segment: string }>;
};

let cachedSegmenter: GraphemeSegmenter | null | undefined;

function getGraphemeSegmenter(): GraphemeSegmenter | null {
  if (cachedSegmenter !== undefined) return cachedSegmenter;
  try {
    const IntlObj = (globalThis as { Intl?: { Segmenter?: new (l?: string, o?: { granularity: string }) => GraphemeSegmenter } }).Intl;
    cachedSegmenter = IntlObj?.Segmenter
      ? new IntlObj.Segmenter(undefined, { granularity: "grapheme" })
      : null;
  } catch {
    cachedSegmenter = null;
  }
  return cachedSegmenter;
}

/**
 * Advance `fromIndex` forward by `count` grapheme clusters without splitting surrogate pairs or ZWJ emoji.
 */
export function advanceGraphemes(text: string, fromIndex: number, count: number): number {
  const len = text.length;
  if (count <= 0 || fromIndex >= len) return Math.min(fromIndex, len);

  // Fast ASCII / plain BMP path when the window has no surrogates, combining marks, or ZWJ.
  const scanEnd = Math.min(len, fromIndex + count * 4 + 8);
  let needsSegmenter = false;
  for (let i = fromIndex; i < scanEnd; i++) {
    const code = text.charCodeAt(i);
    if (
      (code >= 0xd800 && code <= 0xdfff) || // UTF-16 surrogate
      (code >= 0x0300 && code <= 0x036f) || // Combining diacritics
      code === 0x200d || // ZWJ
      (code >= 0xfe00 && code <= 0xfe0f) // Variation selectors
    ) {
      needsSegmenter = true;
      break;
    }
  }
  if (!needsSegmenter) {
    return Math.min(len, fromIndex + count);
  }

  const segmenter = getGraphemeSegmenter();
  if (segmenter) {
    const slice = text.slice(fromIndex, Math.min(len, fromIndex + count * 12 + 32));
    let seen = 0;
    let offset = 0;
    for (const seg of segmenter.segment(slice)) {
      offset = seg.index + seg.segment.length;
      seen += 1;
      if (seen >= count) break;
    }
    return Math.min(len, fromIndex + Math.max(offset, 1));
  }

  // Fallback: step by Unicode code points (Array.from / codePointAt)
  let pos = fromIndex;
  let seen = 0;
  while (pos < len && seen < count) {
    const cp = text.codePointAt(pos);
    pos += cp !== undefined && cp > 0xffff ? 2 : 1;
    seen += 1;
  }
  return Math.min(len, pos);
}

function commonPrefixLength(a: string, b: string): number {
  const limit = Math.min(a.length, b.length);
  let i = 0;
  while (i < limit && a.charCodeAt(i) === b.charCodeAt(i)) i += 1;
  // Never slice inside a UTF-16 surrogate pair when two emoji share a high surrogate.
  if (i > 0) {
    const prevCode = a.charCodeAt(i - 1);
    if (prevCode >= 0xd800 && prevCode <= 0xdbff) {
      i -= 1;
    }
  }
  return i;
}

export class SmoothPacerCore {
  private target = "";
  private displayedLen = 0;
  private finished = false;
  private finishStartMs: number | null = null;
  private lastArrivalMs: number | null = null;
  private lastFrameMs: number | null = null;
  private emaRate = DEFAULT_INITIAL_RATE;
  private budget = 0;

  constructor(initialText = "", initialDisplayedLen = 0) {
    this.target = initialText;
    this.displayedLen = Math.max(0, Math.min(initialDisplayedLen, initialText.length));
  }

  get displayedLength(): number {
    return this.displayedLen;
  }

  get targetLength(): number {
    return this.target.length;
  }

  get isCaughtUp(): boolean {
    return this.displayedLen >= this.target.length;
  }

  reset(text = "", displayedLen = 0, finished = false): void {
    this.target = text;
    this.displayedLen = Math.max(0, Math.min(displayedLen, text.length));
    this.finished = finished;
    this.finishStartMs = null;
    this.lastArrivalMs = null;
    this.lastFrameMs = null;
    this.emaRate = DEFAULT_INITIAL_RATE;
    this.budget = 0;
  }

  setTarget(nextText: string, nowMs: number, finished: boolean): void {
    const prevTarget = this.target;
    if (nextText !== prevTarget) {
      if (!nextText.startsWith(prevTarget.slice(0, this.displayedLen))) {
        // Non-prefix edit (e.g. scrubber replace or citation rewrite): anchor safely at LCP.
        const lcp = commonPrefixLength(prevTarget, nextText);
        this.displayedLen = Math.min(this.displayedLen, lcp);
      }
      const deltaChars = nextText.length - prevTarget.length;
      if (deltaChars > 0) {
        if (this.lastArrivalMs !== null) {
          const dtMs = Math.max(16, Math.min(1000, nowMs - this.lastArrivalMs));
          const instRate = (deltaChars * 1000) / dtMs;
          this.emaRate = this.emaRate * (1 - EMA_ALPHA) + instRate * EMA_ALPHA;
        }
        this.lastArrivalMs = nowMs;
      }
      this.target = nextText;
      if (this.displayedLen > nextText.length) {
        this.displayedLen = nextText.length;
      }
    }

    if (finished && !this.finished) {
      this.finished = true;
      this.finishStartMs = nowMs;
    } else if (!finished && this.finished) {
      this.finished = false;
      this.finishStartMs = null;
    }
  }

  step(nowMs: number): { text: string; done: boolean } {
    const totalLen = this.target.length;
    const backlog = totalLen - this.displayedLen;

    if (backlog <= 0) {
      this.lastFrameMs = nowMs;
      this.budget = 0;
      return { text: this.target, done: this.finished };
    }

    const dtSec =
      this.lastFrameMs === null
        ? 1 / 60
        : Math.max(0.001, Math.min(0.05, (nowMs - this.lastFrameMs) / 1000));
    this.lastFrameMs = nowMs;

    if (this.finished) {
      const start = this.finishStartMs ?? nowMs;
      const elapsedMs = Math.max(0, nowMs - start);
      if (elapsedMs >= DRAIN_HARD_CAP_MS || backlog <= 2) {
        this.displayedLen = totalLen;
        this.budget = 0;
        return { text: this.target, done: true };
      }
      const remSec = Math.max(0.04, (DRAIN_TARGET_MS - elapsedMs) / 1000);
      const drainRate = Math.max(this.emaRate * 1.8, backlog / remSec);
      this.budget += drainRate * dtSec;
    } else {
      const targetBuf = Math.max(
        MIN_BUFFER_CHARS,
        Math.min(MAX_BUFFER_CHARS, this.emaRate * TARGET_BUFFER_SECONDS),
      );
      const excess = backlog - targetBuf;
      const rate = Math.max(
        MIN_ACTIVE_RATE,
        backlog / IDLE_GLIDE_WINDOW_SEC,
        this.emaRate + PROPORTIONAL_GAIN * excess,
      );
      this.budget += rate * dtSec;
    }

    const wholeSteps = Math.floor(this.budget);
    if (wholeSteps > 0) {
      this.budget -= wholeSteps;
      this.displayedLen = advanceGraphemes(this.target, this.displayedLen, wholeSteps);
    }

    const caughtUp = this.displayedLen >= totalLen;
    return {
      text: caughtUp ? this.target : this.target.slice(0, this.displayedLen),
      done: caughtUp && this.finished,
    };
  }

  snap(): string {
    this.displayedLen = this.target.length;
    this.budget = 0;
    return this.target;
  }
}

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

function supportsBrowserAnimation(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.requestAnimationFrame === "function" &&
    typeof window.cancelAnimationFrame === "function" &&
    !prefersReducedMotion()
  );
}

// Preserves displayed cursor across live-to-settled transitions for the same message key
// so post-terminal session refresh() never visually snaps away the final 150ms fast-drain.
const recentCursorByKey = new Map<string, { len: number; active: boolean }>();
const MAX_TRACKED_KEYS = 24;

function rememberCursor(key: string, len: number, active: boolean): void {
  if (recentCursorByKey.size >= MAX_TRACKED_KEYS && !recentCursorByKey.has(key)) {
    const oldest = recentCursorByKey.keys().next().value;
    if (oldest !== undefined) recentCursorByKey.delete(oldest);
  }
  recentCursorByKey.set(key, { len, active });
}

export interface SmoothStreamState {
  text: string;
  isAnimating: boolean;
  canAnimate: boolean;
}

/**
 * React hook wrapping `SmoothPacerCore` with rAF scheduling, reduced-motion bypass,
 * and seamless fast-drain across `generating -> completed` handoff.
 */
export function useSmoothStreamText(
  targetText: string,
  streaming: boolean,
  streamKey?: string,
): SmoothStreamState {
  const canAnimate = supportsBrowserAnimation();
  const prevCursor = streamKey ? recentCursorByKey.get(streamKey) : undefined;
  const shouldResumeDrain = Boolean(
    canAnimate && !streaming && prevCursor?.active && prevCursor.len < targetText.length,
  );
  const needsPacer = canAnimate && (streaming || shouldResumeDrain);

  const pacerRef = useRef<SmoothPacerCore | null>(null);
  const keyRef = useRef<string | undefined>(streamKey);
  const streamingRef = useRef<boolean>(streaming);
  const rafRef = useRef<number | null>(null);
  streamingRef.current = streaming;

  const [displayed, setDisplayed] = useState<string>(() => {
    if (!needsPacer) return targetText;
    const initLen = prevCursor ? Math.min(prevCursor.len, targetText.length) : 0;
    return targetText.slice(0, initLen);
  });

  if (pacerRef.current === null) {
    const initLen = needsPacer
      ? Math.min(prevCursor?.len ?? 0, targetText.length)
      : targetText.length;
    pacerRef.current = new SmoothPacerCore(targetText, initLen);
  }

  // Cancel any in-flight rAF only on unmount (or when animation becomes disabled),
  // avoiding cancel/reschedule jitter on high-throughput <16ms/token SSE streams.
  useEffect(() => {
    return () => {
      if (rafRef.current !== null && typeof window !== "undefined") {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    const pacer = pacerRef.current!;

    if (keyRef.current !== streamKey) {
      keyRef.current = streamKey;
      if (rafRef.current !== null && typeof window !== "undefined") {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      const saved = streamKey ? recentCursorByKey.get(streamKey) : undefined;
      const initLen =
        canAnimate && (streaming || (saved?.active && saved.len < targetText.length))
          ? Math.min(saved?.len ?? 0, targetText.length)
          : targetText.length;
      pacer.reset(targetText, initLen, !streaming);
      setDisplayed(initLen >= targetText.length ? targetText : targetText.slice(0, initLen));
    }

    if (!canAnimate) {
      if (rafRef.current !== null && typeof window !== "undefined") {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      pacer.reset(targetText, targetText.length, true);
      if (streamKey && recentCursorByKey.has(streamKey)) {
        rememberCursor(streamKey, targetText.length, false);
      }
      setDisplayed(targetText);
      return;
    }

    const now = typeof performance !== "undefined" ? performance.now() : Date.now();
    pacer.setTarget(targetText, now, !streaming);

    if (pacer.isCaughtUp) {
      if (streamKey && (streaming || recentCursorByKey.has(streamKey))) {
        rememberCursor(streamKey, targetText.length, streaming);
      }
      setDisplayed(targetText);
      return;
    }

    const pump = (ts: number) => {
      rafRef.current = null;
      const res = pacer.step(ts);
      const activeKey = keyRef.current;
      if (activeKey && (streamingRef.current || recentCursorByKey.has(activeKey))) {
        rememberCursor(activeKey, pacer.displayedLength, !res.done);
      }
      setDisplayed(res.text);
      if (!res.done && !pacer.isCaughtUp) {
        rafRef.current = window.requestAnimationFrame(pump);
      }
    };

    if (rafRef.current === null) {
      rafRef.current = window.requestAnimationFrame(pump);
    }
  }, [targetText, streaming, streamKey, canAnimate]);

  if (!canAnimate) {
    return { text: targetText, isAnimating: streaming, canAnimate: false };
  }

  const caughtUp = displayed.length >= targetText.length && displayed === targetText;
  return {
    text: !streaming && caughtUp ? targetText : displayed,
    isAnimating: streaming || !caughtUp,
    canAnimate: true,
  };
}
