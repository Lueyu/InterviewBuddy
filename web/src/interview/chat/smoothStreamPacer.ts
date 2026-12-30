import { useEffect, useRef, useState } from "react";

/**
 * Pure, framework-agnostic second-order damped stream pacer.
 * Smooths bursty SSE arrival into a steady, low-jerk Claude-desktop-like flow:
 * - ~220ms elastic reservoir absorbs 150-350ms upstream LLM/TCP jitter without hard stops.
 * - First-order velocity damping (tau=140ms) eliminates sudden acceleration spikes.
 * - Soft low-backlog cushion glides smoothly into the next chunk instead of hitting a wall.
 * - Word-atomic stepping for ASCII words prevents mid-word hard-pops and kerning snaps.
 */

const TARGET_BUFFER_SECONDS = 0.22;
const MIN_BUFFER_CHARS = 4;
const MAX_BUFFER_CHARS = 56;
const PROPORTIONAL_GAIN = 2.0;
const EMA_ALPHA = 0.2;
const VELOCITY_TAU_SEC = 0.14;
const DEFAULT_INITIAL_RATE = 32; // chars/sec comfortable reading cadence
const CRUISE_FLOOR_RATE = 14; // chars/sec gentle cushion when reservoir runs low
const COMFORT_MAX_RATE = 95; // chars/sec soft ceiling during normal streaming bursts
const EXTREME_BACKLOG_CHARS = 240; // safety valve for very large bursts / resumed tabs
const EXTREME_MAX_RATE = 360; // keeps even huge code-block bursts smooth (~5-6 chars/frame)
const MAX_EMA_SAMPLE_RATE = 140;
const MIN_EMA_SAMPLE_RATE = 12;
const MAX_ATOMIC_WORD_LEN = 12;
const WORD_COST_PER_CHAR = 0.55; // matches ~0.52em Latin width vs 1em CJK width
const MIN_WORD_COST = 1.5;
const WORD_TAIL_HOLD_SEC = 0.09; // max wait for a split ASCII word at live tail
const DRAIN_TARGET_MS = 520;
const DRAIN_HARD_CAP_MS = 720;

type GraphemeSegmenter = {
  segment(input: string): Iterable<{ index: number; segment: string }>;
};

let cachedSegmenter: GraphemeSegmenter | null | undefined;

function getGraphemeSegmenter(): GraphemeSegmenter | null {
  if (cachedSegmenter !== undefined) return cachedSegmenter;
  try {
    const IntlObj = (
      globalThis as {
        Intl?: { Segmenter?: new (l?: string, o?: { granularity: string }) => GraphemeSegmenter };
      }
    ).Intl;
    cachedSegmenter = IntlObj?.Segmenter
      ? new IntlObj.Segmenter(undefined, { granularity: "grapheme" })
      : null;
  } catch {
    cachedSegmenter = null;
  }
  return cachedSegmenter;
}

function isAsciiWordChar(code: number): boolean {
  return (
    (code >= 48 && code <= 57) || // 0-9
    (code >= 65 && code <= 90) || // A-Z
    (code >= 97 && code <= 122) || // a-z
    code === 95 // _
  );
}

function isGraphemeExtendChar(code: number): boolean {
  return (
    (code >= 0x0300 && code <= 0x036f) || // Combining diacritics
    code === 0x200d || // ZWJ
    code === 0x20e3 || // Combining enclosing keycap (e.g. 1️⃣)
    (code >= 0xfe00 && code <= 0xfe0f) // Variation selectors
  );
}

function clampSafeIndex(text: string, index: number): number {
  let len = Math.max(0, Math.min(index, text.length));
  if (len > 0 && len < text.length) {
    const prevCode = text.charCodeAt(len - 1);
    if (prevCode >= 0xd800 && prevCode <= 0xdbff) {
      len -= 1;
    }
  }
  return len;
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
      isGraphemeExtendChar(code)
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

  // Fallback: step by Unicode code points (codePointAt)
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
  private finishElapsedSec = 0;
  private lastArrivalMs: number | null = null;
  private lastFrameMs: number | null = null;
  private emaRate = DEFAULT_INITIAL_RATE;
  private currentRate = DEFAULT_INITIAL_RATE;
  private budget = 0;
  private tailHoldSec = 0;
  private firstReleasePending = true;

  constructor(initialText = "", initialDisplayedLen = 0) {
    this.target = initialText;
    this.displayedLen = clampSafeIndex(initialText, initialDisplayedLen);
    this.firstReleasePending = this.displayedLen === 0;
  }

  get displayedLength(): number {
    return this.displayedLen;
  }

  get isCaughtUp(): boolean {
    return this.displayedLen >= this.target.length;
  }

  reset(text = "", displayedLen = 0, finished = false): void {
    this.target = text;
    this.displayedLen = clampSafeIndex(text, displayedLen);
    this.finished = finished;
    this.finishStartMs = null;
    this.finishElapsedSec = 0;
    this.lastArrivalMs = null;
    this.lastFrameMs = null;
    this.emaRate = DEFAULT_INITIAL_RATE;
    this.currentRate = DEFAULT_INITIAL_RATE;
    this.budget = 0;
    this.tailHoldSec = 0;
    this.firstReleasePending = this.displayedLen === 0;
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
        this.tailHoldSec = 0;
        if (this.lastArrivalMs !== null) {
          const dtMs = Math.max(24, Math.min(1200, nowMs - this.lastArrivalMs));
          const instRate = Math.max(
            MIN_EMA_SAMPLE_RATE,
            Math.min(MAX_EMA_SAMPLE_RATE, (deltaChars * 1000) / dtMs),
          );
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
      // Anchor in the rAF clock domain (reusing lastFrameMs if already stepping so tab-sleep wakes snap cleanly).
      this.finishStartMs = this.lastFrameMs;
      this.finishElapsedSec = 0;
    } else if (!finished && this.finished) {
      this.finished = false;
      this.finishStartMs = null;
      this.finishElapsedSec = 0;
    }
  }

  step(nowMs: number): { text: string; done: boolean } {
    const totalLen = this.target.length;
    const backlog = totalLen - this.displayedLen;

    const dtSec =
      this.lastFrameMs === null
        ? 1 / 60
        : Math.max(0.001, Math.min(0.05, (nowMs - this.lastFrameMs) / 1000));
    this.lastFrameMs = nowMs;

    if (backlog <= 0) {
      this.budget = 0;
      this.tailHoldSec = 0;
      // Gently relax velocity back toward calm baseline during upstream pauses.
      const relax = 1 - Math.exp(-dtSec / (VELOCITY_TAU_SEC * 2));
      this.currentRate += (DEFAULT_INITIAL_RATE * 0.8 - this.currentRate) * relax;
      return { text: this.target, done: this.finished };
    }

    if (this.finished) {
      if (this.finishStartMs === null) {
        this.finishStartMs = nowMs;
      }
      this.finishElapsedSec += dtSec;
      const wallElapsedMs = nowMs >= this.finishStartMs ? nowMs - this.finishStartMs : 0;
      const elapsedMs = Math.max(this.finishElapsedSec * 1000, wallElapsedMs);
      if (elapsedMs >= DRAIN_HARD_CAP_MS || backlog <= 1) {
        this.displayedLen = totalLen;
        this.budget = 0;
        this.firstReleasePending = false;
        return { text: this.target, done: true };
      }
      const remSec = Math.max(0.06, (DRAIN_TARGET_MS - elapsedMs) / 1000);
      const desiredDrain = Math.max(this.currentRate * 1.15, DEFAULT_INITIAL_RATE, backlog / remSec);
      const alpha = 1 - Math.exp(-dtSec / (VELOCITY_TAU_SEC * 0.7));
      this.currentRate += (desiredDrain - this.currentRate) * alpha;
      this.budget += this.currentRate * dtSec;
    } else {
      const targetBuf = Math.max(
        MIN_BUFFER_CHARS,
        Math.min(MAX_BUFFER_CHARS, this.emaRate * TARGET_BUFFER_SECONDS),
      );
      const cruiseAnchor = Math.min(
        COMFORT_MAX_RATE,
        Math.max(DEFAULT_INITIAL_RATE * 0.85, this.emaRate),
      );
      const excess = backlog - targetBuf;
      let desiredRate: number;
      if (excess >= 0) {
        const dynamicCap =
          backlog > EXTREME_BACKLOG_CHARS
            ? Math.min(EXTREME_MAX_RATE, Math.max(COMFORT_MAX_RATE, backlog / 3.0))
            : COMFORT_MAX_RATE;
        desiredRate = Math.min(dynamicCap, cruiseAnchor + PROPORTIONAL_GAIN * excess);
      } else {
        // Low reservoir: smoothly cushion down toward CRUISE_FLOOR_RATE so we glide into the next chunk.
        const fillRatio = Math.max(0, Math.min(1, backlog / targetBuf));
        desiredRate = CRUISE_FLOOR_RATE + (cruiseAnchor - CRUISE_FLOOR_RATE) * fillRatio;
      }

      const alpha = 1 - Math.exp(-dtSec / VELOCITY_TAU_SEC);
      this.currentRate += (desiredRate - this.currentRate) * alpha;
      this.budget += this.currentRate * dtSec;

      // Release the very first visible unit immediately on frame 1 (zero extra TTFB lag).
      if (this.firstReleasePending && this.budget < 1) {
        this.budget = 1;
      }
    }

    this.consumeBudget(dtSec);

    const caughtUp = this.displayedLen >= totalLen;
    if (caughtUp) {
      this.budget = 0;
      this.tailHoldSec = 0;
    }
    return {
      text: caughtUp ? this.target : this.target.slice(0, this.displayedLen),
      done: caughtUp && this.finished,
    };
  }

  private consumeBudget(dtSec: number): void {
    const len = this.target.length;
    while (this.displayedLen < len && this.budget >= 1) {
      const code = this.target.charCodeAt(this.displayedLen);
      if (isAsciiWordChar(code)) {
        let wordEnd = this.displayedLen + 1;
        const capEnd = Math.min(len, this.displayedLen + MAX_ATOMIC_WORD_LEN);
        while (wordEnd < capEnd && isAsciiWordChar(this.target.charCodeAt(wordEnd))) {
          wordEnd += 1;
        }
        // Keep trailing combining marks / keycap / variation selectors attached to the grapheme (e.g. "1️⃣", "cafe\u0301").
        if (wordEnd < len && isGraphemeExtendChar(this.target.charCodeAt(wordEnd))) {
          if (wordEnd - this.displayedLen === 1) {
            const nextIdx = advanceGraphemes(this.target, this.displayedLen, 1);
            if (nextIdx <= this.displayedLen) break;
            this.budget -= 1;
            this.displayedLen = nextIdx;
            this.tailHoldSec = 0;
            this.firstReleasePending = false;
            continue;
          }
          wordEnd = advanceGraphemes(this.target, wordEnd - 1, 1);
        }
        const wordLen = wordEnd - this.displayedLen;
        const wordCost = this.firstReleasePending
          ? 1
          : Math.min(wordLen, Math.max(MIN_WORD_COST, wordLen * WORD_COST_PER_CHAR));
        const touchesLiveEnd = wordEnd === len && wordLen < MAX_ATOMIC_WORD_LEN && !this.finished;
        if (touchesLiveEnd && this.tailHoldSec < WORD_TAIL_HOLD_SEC) {
          // Hold a split ASCII word briefly at live tail so it mounts atomically once complete.
          this.tailHoldSec += dtSec;
          this.budget = Math.min(this.budget, wordCost);
          break;
        }
        if (this.budget < wordCost) {
          break;
        }
        this.budget -= wordCost;
        this.displayedLen = wordEnd;
        this.tailHoldSec = 0;
        this.firstReleasePending = false;
      } else {
        const nextIdx = advanceGraphemes(this.target, this.displayedLen, 1);
        if (nextIdx <= this.displayedLen) break;
        this.budget -= 1;
        this.displayedLen = nextIdx;
        this.tailHoldSec = 0;
        this.firstReleasePending = false;
      }
    }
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
// so post-terminal session refresh() never visually snaps away the graceful finish drain.
// Expires after RESUME_CURSOR_TTL_MS so returning to a previously left session shows settled history directly.
const recentCursorByKey = new Map<string, { len: number; active: boolean; updatedAt: number }>();
const MAX_TRACKED_KEYS = 24;
const RESUME_CURSOR_TTL_MS = 5000;

function isFreshActiveCursor(
  entry: { len: number; active: boolean; updatedAt: number } | undefined,
): entry is { len: number; active: boolean; updatedAt: number } {
  return Boolean(entry && entry.active && Date.now() - entry.updatedAt < RESUME_CURSOR_TTL_MS);
}

function rememberCursor(key: string, len: number, active: boolean): void {
  if (recentCursorByKey.size >= MAX_TRACKED_KEYS && !recentCursorByKey.has(key)) {
    const oldest = recentCursorByKey.keys().next().value;
    if (oldest !== undefined) recentCursorByKey.delete(oldest);
  }
  recentCursorByKey.set(key, { len, active, updatedAt: Date.now() });
}

export interface SmoothStreamState {
  text: string;
  isAnimating: boolean;
  canAnimate: boolean;
}

/**
 * React hook wrapping `SmoothPacerCore` with rAF scheduling, reduced-motion bypass,
 * and seamless graceful drain across `generating -> completed` handoff.
 */
export function useSmoothStreamText(
  targetText: string,
  streaming: boolean,
  streamKey?: string,
): SmoothStreamState {
  const canAnimate = supportsBrowserAnimation();
  const prevCursor = streamKey ? recentCursorByKey.get(streamKey) : undefined;
  const freshCursor = isFreshActiveCursor(prevCursor) ? prevCursor : undefined;
  const shouldResumeDrain = Boolean(
    canAnimate && !streaming && freshCursor && freshCursor.len < targetText.length,
  );
  const needsPacer = canAnimate && (streaming || shouldResumeDrain);

  const pacerRef = useRef<SmoothPacerCore | null>(null);
  const keyRef = useRef<string | undefined>(streamKey);
  const streamingRef = useRef<boolean>(streaming);
  const rafRef = useRef<number | null>(null);
  streamingRef.current = streaming;

  const [displayed, setDisplayed] = useState<string>(() => {
    if (!needsPacer) return targetText;
    const initLen = freshCursor ? clampSafeIndex(targetText, freshCursor.len) : 0;
    return targetText.slice(0, initLen);
  });

  if (pacerRef.current === null) {
    const initLen = needsPacer
      ? clampSafeIndex(targetText, freshCursor?.len ?? 0)
      : targetText.length;
    pacerRef.current = new SmoothPacerCore(targetText, initLen);
  }

  // Cancel any in-flight rAF only on unmount, avoiding cancel/reschedule jitter on <16ms/token SSE.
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
      const freshSaved = isFreshActiveCursor(saved) ? saved : undefined;
      const initLen =
        canAnimate && (streaming || (freshSaved && freshSaved.len < targetText.length))
          ? clampSafeIndex(targetText, freshSaved?.len ?? 0)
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
