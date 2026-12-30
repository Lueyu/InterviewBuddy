import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  fetchAudioCapabilities,
  openSpeechAudioStream,
  synthesizeSpeechAudio,
} from "../../api/client";
import { LocalSpeech, prepareLocalSpeech } from "./useLocalSpeech";
import { PcmChunkQueue, WebAudioStreamPlayer } from "./webAudioStreamPlayer";

export const DEFAULT_TTS_TIMEOUT_MS = 8000;
export const DEFAULT_TTS_PREFETCH_AHEAD = 2;
const CAPABILITY_TRUE_CACHE_MS = 30_000;

/**
 * Paragraph-level true-streaming read-aloud preset for completed messages
 * (Chat replies, spoken examples, coach scripts):
 * - Keeps full 260–650 char paragraphs together in a single streaming PCM request so
 *   CosyVoice2 / MiniMax maintain natural cross-sentence prosody instead of choppy breaks.
 * - Starts audio on the first streamed PCM chunk (~250–400ms TTFA) without comma-chopping.
 */
export const CHAT_READ_ALOUD_TTS_OPTIONS: Omit<SentenceTtsControllerOptions, "onStateChange"> = {
  timeoutMs: 18_000,
  prefetchAhead: 2,
  maxRetriesPerItem: 1,
  consecutiveFailuresBeforeDegrade: 2,
  mergeClauses: true,
  mergeFirstSegment: true,
  clauseMinChars: 260,
  clauseMaxChars: 650,
  fastFirstClauseMinChars: 0,
  reuseAudioElement: true,
};

export interface SentenceTtsState {
  active: boolean;
  speaking: boolean;
  paused: boolean;
  failure: "empty" | "busy" | "unavailable" | null;
  activeIndex: number;
  totalCount: number;
  currentText: string;
  degradedToBrowser: boolean;
  degradeReason: string | null;
  ttfaMs: number | null;
}

export interface PlaybackProgressSnapshot {
  spokenUpTo: string;
  remainingText: string;
  activeIndex: number;
  totalCount: number;
}

export type SynthesizeFn = (
  text: string,
  opts: { speed: number; signal: AbortSignal },
) => Promise<Blob>;

export interface SentenceTtsControllerOptions {
  speed?: number;
  voice?: string;
  timeoutMs?: number;
  prefetchAhead?: number;
  maxRetriesPerItem?: number;
  consecutiveFailuresBeforeDegrade?: number;
  mergeClauses?: boolean;
  mergeFirstSegment?: boolean;
  clauseMinChars?: number;
  clauseMaxChars?: number;
  fastFirstClauseMinChars?: number;
  maxInternalPauseMs?: number;
  reuseAudioElement?: boolean;
  synthesize?: SynthesizeFn;
  onStateChange?: (state: SentenceTtsState) => void;
}

const FENCED_CODE_RE = /```[\s\S]*?(?:```|$)/g;
const TAG_BLOCK_RE =
  /<(untrusted_[a-zA-Z0-9_-]*|system|context|tool_call|dsml[^>\s]*)[^>]*>[\s\S]*?<\/\1>/gi;
const XML_TAG_RE = /<\/?[a-zA-Z][a-zA-Z0-9_-]*(?:\s[^<>]*)?\/?>/g;
const MD_LINK_RE = /\[([^\]]+)\]\((?:https?:\/\/|\/)[^)]+\)/g;
const URL_RE = /https?:\/\/[^\s<>()]+/g;
const CITATION_RE = /\[\^?\d+(?:\s*,\s*\d+)*\]/g;
const INLINE_CODE_RE = /`([^`\n]{1,80})`/g;
const TABLE_LINE_RE = /^\s*\|.*\|\s*$/;
const TABLE_SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$/;
const MD_LINE_PREFIX_RE = /^\s*(?:#{1,6}\s+|>\s+|[-*•]\s+)/;
const MD_ORDERED_LIST_CJK_RE = /^\s*(\d{1,2})\.\s+(?=[\u3400-\u9fff])/;
const MD_EMPHASIS_RE = /(?:\*\*|__|~~|\*)/g;
const CJK_PUNCT_SPACE_RE = /[ \t]*([，。！？；：、])[ \t]*/g;
const ELLIPSIS_OR_DASH_RE = /(?:…+|\.{3,}|—{2,})/g;
const ARROW_CJK_MIXED_RE =
  /(?:(?<=[\u3400-\u9fff])\s*(?:->|=>|→|↔)\s*(?=[\u3400-\u9fffA-Za-z0-9])|(?<=[A-Za-z0-9])\s*(?:->|=>|→|↔)\s*(?=[\u3400-\u9fff]))/g;
const ARROW_LATIN_RE = /(?<=[A-Za-z0-9])\s*(?:->|=>|→|↔)\s*(?=[A-Za-z0-9])/g;
const ARROW_ANY_RE = /\s*(?:->|=>|→|↔)\s*/g;
const REPEAT_TERMINAL_RE = /([。！？])\1+/g;

const CJK_END_OR_PUNCT_RE = /[\u3400-\u9fff。！？；：，、》）】”’]$/;
const CJK_START_RE = /^[\u3400-\u9fff]/;
const TERMINAL_PUNCT_RE = /[。！？；：，、.!?;:,][”’」』）)"]?$/;

/**
 * Join two adjacent speech segments without injecting ASCII spaces after Chinese periods
 * (which trigger abnormally long pauses on BPE-based TTS models like CosyVoice2).
 */
export function joinSpeechSegments(left: string, right: string): string {
  const a = left.trim();
  const b = right.trim();
  if (!a) return b;
  if (!b) return a;
  const cjkJoin = CJK_END_OR_PUNCT_RE.test(a) || CJK_START_RE.test(b);
  if (cjkJoin) {
    if (!TERMINAL_PUNCT_RE.test(a)) {
      return `${a}。${b}`;
    }
    return `${a}${b}`;
  }
  if (!TERMINAL_PUNCT_RE.test(a)) {
    return `${a}. ${b}`;
  }
  return `${a} ${b}`;
}

export function cleanTextForSpeech(raw: string): string {
  if (!raw) return "";
  const text = raw
    .replace(FENCED_CODE_RE, " ")
    .replace(TAG_BLOCK_RE, " ")
    .replace(XML_TAG_RE, " ")
    .replace(MD_LINK_RE, "$1")
    .replace(URL_RE, "")
    .replace(CITATION_RE, "");

  const keptLines: string[] = [];
  for (const rawLine of text.split(/\r?\n/)) {
    let line = rawLine.trim();
    if (!line) continue;
    if (TABLE_LINE_RE.test(line) || TABLE_SEP_RE.test(line)) continue;
    if (/^[-*_]{3,}$/.test(line)) continue;
    line = line
      .replace(MD_LINE_PREFIX_RE, "")
      .replace(INLINE_CODE_RE, "$1")
      .replace(/`/g, "")
      .replace(MD_EMPHASIS_RE, "")
      .replace(MD_ORDERED_LIST_CJK_RE, "$1、")
      .replace(ARROW_CJK_MIXED_RE, "到")
      .replace(ARROW_LATIN_RE, " to ")
      .replace(ARROW_ANY_RE, "，")
      .replace(ELLIPSIS_OR_DASH_RE, "，")
      .replace(REPEAT_TERMINAL_RE, "$1")
      .replace(CJK_PUNCT_SPACE_RE, "$1")
      .replace(/[ \t]{2,}/g, " ")
      .trim();
    if (line) keptLines.push(line);
  }
  return keptLines.join("\n").trim();
}

export function splitCompletedSentences(
  cleanedText: string,
  opts: { final?: boolean; fastFirstClauseMinChars?: number } = {},
): { sentences: string[]; pending: string } {
  const sentences: string[] = [];
  if (!cleanedText) return { sentences, pending: "" };
  const firstMin = Math.max(0, opts.fastFirstClauseMinChars ?? 0);
  let buf = "";

  const flush = () => {
    const trimmed = buf.trim();
    if (trimmed) sentences.push(trimmed);
    buf = "";
  };

  for (let i = 0; i < cleanedText.length; i += 1) {
    const ch = cleanedText[i];
    if (ch === "\n") {
      flush();
      continue;
    }
    buf += ch;
    if (ch === "。" || ch === "！" || ch === "？" || ch === "；") {
      flush();
      continue;
    }
    // Fast-flush opening clause on comma/colon strictly for segment 0 to cut TTFA
    if (
      firstMin > 0 &&
      sentences.length === 0 &&
      buf.trim().length >= firstMin &&
      (ch === "，" || ch === "," || ch === "：" || ch === ":")
    ) {
      const next = i + 1 < cleanedText.length ? cleanedText[i + 1] : "";
      if (ch === "," || ch === ":") {
        if ((opts.final && next === "") || /[\s\u4e00-\u9fff]/.test(next)) {
          flush();
          continue;
        }
      } else {
        flush();
        continue;
      }
    }
    if (ch === "." || ch === "!" || ch === "?") {
      const prev = i > 0 ? cleanedText[i - 1] : "";
      const next = i + 1 < cleanedText.length ? cleanedText[i + 1] : "";
      if (ch === "." && /\d/.test(prev) && /\d/.test(next)) {
        continue;
      }
      if (ch === "." && /^\d{1,2}\.$/.test(buf.trim())) {
        continue;
      }
      if (
        ch === "." &&
        /[A-Za-z0-9]/.test(prev) &&
        next !== "" &&
        !/[\s\u4e00-\u9fff]/.test(next)
      ) {
        continue;
      }
      if (next === "" || /[\s\u4e00-\u9fff]/.test(next)) {
        flush();
      }
    }
  }

  const pending = buf.trim();
  if (opts.final && pending) {
    sentences.push(pending);
    return { sentences, pending: "" };
  }
  return { sentences, pending };
}

interface QueueItem {
  text: string;
  status: "queued" | "fetching" | "ready" | "fallback" | "done";
  blob?: Blob;
  pcmQueue?: PcmChunkQueue;
  synthesizedSpeed?: number;
  retries?: number;
  controller?: AbortController;
  timer?: ReturnType<typeof setTimeout>;
  retryTimer?: ReturnType<typeof setTimeout>;
}

const FATAL_TTS_DEGRADE_CODES = new Set([
  "TTS_UNAVAILABLE",
  "TTS_UNCONFIGURED",
  "TTS_AUTH_FAILED",
  "SPEND_FUSE_TRIPPED",
  "DEMO_READ_ONLY",
]);

const SILENT_UNLOCK_WAV =
  "data:audio/wav;base64,UklGRsQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0Ya" + "A".repeat(218);

const EMPTY_STATE: SentenceTtsState = {
  active: false,
  speaking: false,
  paused: false,
  failure: null,
  activeIndex: -1,
  totalCount: 0,
  currentText: "",
  degradedToBrowser: false,
  degradeReason: null,
  ttfaMs: null,
};

export class SentenceTtsController {
  private speed: number;
  private voice?: string;
  private readonly timeoutMs: number;
  private readonly prefetchAhead: number;
  private readonly maxRetriesPerItem: number;
  private readonly consecutiveFailuresBeforeDegrade: number;
  private readonly mergeClauses: boolean;
  private readonly mergeFirstSegment: boolean;
  private readonly clauseMinChars: number;
  private readonly clauseMaxChars: number;
  private readonly fastFirstClauseMinChars: number;
  private readonly maxInternalPauseMs?: number;
  private readonly reuseAudioElement: boolean;
  private readonly usesDefaultServerTts: boolean;
  private readonly synthesize: SynthesizeFn;
  private readonly onStateChange?: (state: SentenceTtsState) => void;

  private epoch = 0;
  private playbackToken = 0;
  private queue: QueueItem[] = [];
  private fedSentenceCount = 0;
  private pendingClause = "";
  private playIndex = 0;
  private lastSpokenText = "";
  private lastSpokenIndex = -1;
  private isPlaying = false;
  private isPaused = false;
  private consecutiveFailures = 0;
  private requestStartedAt: number | null = null;
  private readonly localSpeech = new LocalSpeech();
  private readonly pcmPlayer = new WebAudioStreamPlayer();
  private serverAvailable?: Promise<boolean>;
  private serverConfirmedTrueAt = 0;
  private english = false;
  private reusableAudio: HTMLAudioElement | null = null;
  private activeAudio: HTMLAudioElement | null = null;
  private activeObjectUrl: string | null = null;
  private activePlayAbort: AbortController | null = null;
  private activePcmPlaying = false;
  private audioCtx: AudioContext | null = null;
  private state: SentenceTtsState = { ...EMPTY_STATE };

  constructor(options: SentenceTtsControllerOptions = {}) {
    this.speed = options.speed ?? 1.0;
    this.voice = options.voice;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TTS_TIMEOUT_MS;
    this.prefetchAhead = Math.max(1, options.prefetchAhead ?? DEFAULT_TTS_PREFETCH_AHEAD);
    this.maxRetriesPerItem = Math.max(0, options.maxRetriesPerItem ?? 0);
    this.consecutiveFailuresBeforeDegrade = Math.max(1, options.consecutiveFailuresBeforeDegrade ?? 1);
    this.mergeClauses = Boolean(options.mergeClauses);
    this.mergeFirstSegment = Boolean(options.mergeFirstSegment);
    this.clauseMinChars = Math.max(20, options.clauseMinChars ?? 70);
    this.clauseMaxChars = Math.max(this.clauseMinChars + 20, options.clauseMaxChars ?? 150);
    this.fastFirstClauseMinChars = Math.max(0, options.fastFirstClauseMinChars ?? 0);
    this.maxInternalPauseMs = options.maxInternalPauseMs;
    this.reuseAudioElement = options.reuseAudioElement !== false;
    this.usesDefaultServerTts = !options.synthesize;
    this.synthesize =
      options.synthesize ??
      ((text, { speed, signal }) =>
        synthesizeSpeechAudio({ text, speed, voice: this.voice, stream: true }, signal));
    this.onStateChange = options.onStateChange;
  }

  getTimeoutMs(): number {
    return this.timeoutMs;
  }

  getState(): SentenceTtsState {
    return { ...this.state };
  }

  setSpeed(next: number): void {
    this.speed = Math.max(0.5, Math.min(2.0, Number.isFinite(next) ? next : 1.0));
  }

  resetDegraded(): void {
    this.updateState({ degradedToBrowser: false, degradeReason: null });
  }

  unlockAudio(): void {
    if (typeof window === "undefined") return;
    try {
      if (this.audioCtx) {
        this.pcmPlayer.setContext(this.audioCtx);
      }
      if (this.pcmPlayer.unlock()) {
        this.audioCtx = this.pcmPlayer.getContext();
      }
      if (this.reuseAudioElement && typeof Audio !== "undefined" && !this.isPlaying && !this.reusableAudio) {
        const el = new Audio();
        el.onended = null;
        el.onerror = null;
        el.src = SILENT_UNLOCK_WAV;
        this.reusableAudio = el;
        const p = el.play();
        if (p && typeof p.catch === "function") {
          void p.catch(() => {});
        }
      }
    } catch {
      /* AudioContext / HTMLAudioElement unlock is best-effort inside click gesture */
    }
  }

  private pushMergedSentence(sentence: string, final = false): void {
    if (!this.mergeClauses) {
      this.queue.push({ text: sentence, status: "queued" });
      return;
    }
    // Live-streaming mode (mergeFirstSegment=false) flushes segment 0 immediately for fast TTFA;
    // Completed-message read-aloud (mergeFirstSegment=true) merges from sentence 0 onward so
    // an entire paragraph plays in one true-streaming PCM request with uninterrupted prosody.
    if (!this.mergeFirstSegment) {
      const starved = this.queue.length <= this.playIndex;
      if (this.queue.length === 0 && !this.pendingClause) {
        this.queue.push({ text: sentence, status: "queued" });
        return;
      }
      const candidate = this.pendingClause ? joinSpeechSegments(this.pendingClause, sentence) : sentence;
      if (this.pendingClause && candidate.length > this.clauseMaxChars) {
        this.queue.push({ text: this.pendingClause, status: "queued" });
        this.pendingClause = "";
        if (sentence.length >= this.clauseMinChars || this.queue.length <= this.playIndex) {
          this.queue.push({ text: sentence, status: "queued" });
        } else {
          this.pendingClause = sentence;
        }
        return;
      }
      if (candidate.length >= this.clauseMinChars || starved) {
        this.queue.push({ text: candidate, status: "queued" });
        this.pendingClause = "";
      } else {
        this.pendingClause = candidate;
      }
      return;
    }

    const candidate = this.pendingClause ? joinSpeechSegments(this.pendingClause, sentence) : sentence;
    if (this.pendingClause && candidate.length > this.clauseMaxChars) {
      this.queue.push({ text: this.pendingClause, status: "queued" });
      this.pendingClause = "";
      if (sentence.length >= this.clauseMaxChars) {
        this.queue.push({ text: sentence, status: "queued" });
      } else {
        this.pendingClause = sentence;
      }
      return;
    }
    if (candidate.length >= this.clauseMaxChars || (!final && candidate.length >= this.clauseMinChars)) {
      this.queue.push({ text: candidate, status: "queued" });
      this.pendingClause = "";
    } else {
      this.pendingClause = candidate;
    }
  }

  feedSnapshot(rawText: string, opts: { final?: boolean } = {}): void {
    const cleaned = cleanTextForSpeech(rawText);
    const { sentences } = splitCompletedSentences(cleaned, {
      final: opts.final,
      fastFirstClauseMinChars: this.fastFirstClauseMinChars,
    });
    const hadNew = sentences.length > this.fedSentenceCount;
    if (!hadNew && !(opts.final && this.pendingClause)) return;

    if (this.requestStartedAt === null) {
      this.requestStartedAt = performance.now();
      prepareLocalSpeech();
    }
    for (let i = this.fedSentenceCount; i < sentences.length; i += 1) {
      this.pushMergedSentence(sentences[i], Boolean(opts.final));
    }
    this.fedSentenceCount = sentences.length;
    if (opts.final && this.pendingClause) {
      this.queue.push({ text: this.pendingClause, status: "queued" });
      this.pendingClause = "";
    }
    if (!this.queue.length) return;
    this.updateState({ active: true, totalCount: this.queue.length });
    this.schedule();
  }

  getPlaybackProgress(): PlaybackProgressSnapshot {
    const activeIdx = this.lastSpokenIndex;
    const spokenUpTo = this.lastSpokenText || "";
    const remainingParts = this.queue
      .slice(Math.max(0, activeIdx + 1))
      .map((q) => q.text);
    if (this.pendingClause) remainingParts.push(this.pendingClause);
    return {
      spokenUpTo,
      remainingText: remainingParts.join(" ").trim(),
      activeIndex: activeIdx,
      totalCount: this.queue.length + (this.pendingClause ? 1 : 0),
    };
  }

  pause(): void {
    if (!this.state.active || this.isPaused) return;
    this.isPaused = true;
    if (this.activePcmPlaying) {
      this.pcmPlayer.pause();
    } else if (this.activeAudio) {
      try {
        this.activeAudio.pause();
      } catch {
        /* ignore */
      }
    } else {
      this.localSpeech.stop();
      this.isPlaying = false;
    }
    this.updateState({ speaking: false, paused: true });
  }

  resume(): void {
    if (!this.state.active || !this.isPaused) return;
    this.isPaused = false;
    this.updateState({ paused: false });
    if (this.activePcmPlaying) {
      const myEpoch = this.epoch;
      const myToken = this.playbackToken;
      void this.pcmPlayer.resume().then(() => {
        if (myEpoch === this.epoch && myToken === this.playbackToken && !this.isPaused && this.activePcmPlaying) {
          this.updateState({ speaking: true });
        }
      });
      return;
    }
    // Clear any suspended state left on pcmPlayer if pause raced across a segment boundary.
    void this.pcmPlayer.resume();
    const audio = this.activeAudio;
    const hasAudioSrc = Boolean(
      audio &&
        (typeof audio.getAttribute === "function" ? audio.getAttribute("src") : audio.src),
    );
    if (audio && hasAudioSrc) {
      const myEpoch = this.epoch;
      const myToken = this.playbackToken;
      const p = audio.play();
      if (p && typeof p.then === "function") {
        void p
          .then(() => {
            if (
              myEpoch === this.epoch &&
              myToken === this.playbackToken &&
              !this.isPaused &&
              this.activeAudio === audio
            ) {
              this.updateState({ speaking: true });
            }
          })
          .catch(() => {
            if (
              myEpoch === this.epoch &&
              myToken === this.playbackToken &&
              !this.isPaused &&
              this.activeAudio === audio
            ) {
              this.isPlaying = false;
              this.schedule();
            }
          });
      }
      return;
    }
    this.schedule();
  }

  replayPrevious(): boolean {
    if (!this.queue.length) return false;
    const targetIdx = Math.max(0, this.playIndex - 1);
    const item = this.queue[targetIdx];
    if (!item) return false;
    this.stopCurrentPlayback();
    this.isPlaying = false;
    this.isPaused = false;
    this.playIndex = targetIdx;
    if (item.status === "done") {
      item.status = item.pcmQueue || item.blob ? "ready" : "queued";
    }
    this.updateState({ active: true, paused: false, speaking: false, activeIndex: targetIdx, currentText: item.text });
    this.schedule();
    return true;
  }

  async speakOnce(rawText: string, english = false): Promise<void> {
    this.bargeInStop();
    this.english = english;
    this.feedSnapshot(rawText, { final: true });
    if (!this.fedSentenceCount) this.updateState({ failure: "empty" });
  }

  bargeInStop(): PlaybackProgressSnapshot {
    const progress = this.getPlaybackProgress();
    this.epoch += 1;
    for (const item of this.queue) {
      if (item.timer) {
        clearTimeout(item.timer);
        item.timer = undefined;
      }
      if (item.retryTimer) {
        clearTimeout(item.retryTimer);
        item.retryTimer = undefined;
      }
      if (item.controller) {
        try {
          item.controller.abort();
        } catch {
          /* ignore */
        }
        item.controller = undefined;
      }
    }
    this.queue = [];
    this.fedSentenceCount = 0;
    this.pendingClause = "";
    this.playIndex = 0;
    this.lastSpokenText = "";
    this.lastSpokenIndex = -1;
    this.isPlaying = false;
    this.isPaused = false;
    this.consecutiveFailures = 0;
    this.requestStartedAt = null;
    this.serverAvailable = undefined;
    this.stopCurrentPlayback();
    this.updateState(EMPTY_STATE);
    return progress;
  }

  destroy(): void {
    this.bargeInStop();
    if (this.reusableAudio) {
      try {
        this.reusableAudio.pause();
        if (typeof this.reusableAudio.removeAttribute === "function") {
          this.reusableAudio.removeAttribute("src");
          this.reusableAudio.load?.();
        } else {
          this.reusableAudio.src = "";
        }
      } catch {
        /* ignore */
      }
      this.reusableAudio = null;
    }
    this.pcmPlayer.destroy();
    this.audioCtx = null;
  }

  private stopCurrentPlayback(preservePcmTimeline = false): void {
    this.playbackToken += 1;
    if (this.activePlayAbort) {
      try {
        this.activePlayAbort.abort();
      } catch {
        /* ignore */
      }
      this.activePlayAbort = null;
    }
    this.activePcmPlaying = false;
    if (!preservePcmTimeline) {
      this.pcmPlayer.stop();
    }
    if (this.activeAudio) {
      try {
        this.activeAudio.onended = null;
        this.activeAudio.onerror = null;
        this.activeAudio.pause();
        if (typeof this.activeAudio.removeAttribute === "function") {
          this.activeAudio.removeAttribute("src");
          this.activeAudio.load?.();
        } else {
          this.activeAudio.src = "";
        }
      } catch {
        /* ignore */
      }
      this.activeAudio = null;
    }
    if (this.activeObjectUrl && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
      try {
        URL.revokeObjectURL(this.activeObjectUrl);
      } catch {
        /* ignore */
      }
      this.activeObjectUrl = null;
    }
    this.localSpeech.stop();
  }

  private updateState(patch: Partial<SentenceTtsState>): void {
    this.state = { ...this.state, ...patch };
    this.onStateChange?.({ ...this.state });
  }

  private schedule(): void {
    const myEpoch = this.epoch;
    if (this.playIndex >= this.queue.length) {
      if (this.pendingClause) {
        this.queue.push({ text: this.pendingClause, status: "queued" });
        this.pendingClause = "";
        this.updateState({ totalCount: this.queue.length });
      } else {
        if (this.state.active) {
          this.isPlaying = false;
          this.isPaused = false;
          this.updateState({ active: false, speaking: false, paused: false, activeIndex: -1, currentText: "" });
        }
        return;
      }
    }

    const windowEnd = Math.min(this.queue.length - 1, this.playIndex + this.prefetchAhead);
    for (let idx = this.playIndex; idx <= windowEnd; idx += 1) {
      const item = this.queue[idx];
      if (item.status === "queued" && !item.retryTimer) {
        this.startSynthesis(idx, item, myEpoch);
      }
    }

    if (!this.isPlaying && !this.isPaused) {
      const current = this.queue[this.playIndex];
      if (current && (current.status === "ready" || current.status === "fallback")) {
        void this.playCurrentItem(myEpoch);
      }
    }
  }

  private degradeAllPendingToBrowser(reason: string, myEpoch: number): void {
    for (let i = 0; i < this.queue.length; i += 1) {
      const q = this.queue[i];
      if (q.status === "queued" || q.status === "fetching") {
        if (q.timer) {
          clearTimeout(q.timer);
          q.timer = undefined;
        }
        if (q.retryTimer) {
          clearTimeout(q.retryTimer);
          q.retryTimer = undefined;
        }
        if (q.controller) {
          try {
            q.controller.abort();
          } catch {
            /* ignore */
          }
          q.controller = undefined;
        }
        q.status = "fallback";
      }
    }
    this.updateState({ degradedToBrowser: true, degradeReason: reason });
    if (myEpoch === this.epoch && !this.isPlaying && !this.isPaused) {
      void this.playCurrentItem(myEpoch);
    }
  }

  private probeServerTtsAvailable(signal: AbortSignal): Promise<boolean> {
    if (this.serverConfirmedTrueAt > 0 && Date.now() - this.serverConfirmedTrueAt < CAPABILITY_TRUE_CACHE_MS) {
      return Promise.resolve(true);
    }
    // Share a probe only with other sentences in the current playback; treat probe failures as unavailable
    // so demo/offline workspaces fall back cleanly without retry storms.
    if (!this.serverAvailable) {
      const probe = fetchAudioCapabilities(signal)
        .then((cap) => {
          const ok = cap?.tts_configured === true;
          if (ok) this.serverConfirmedTrueAt = Date.now();
          return ok;
        })
        .catch(() => {
          if (this.serverAvailable === probe) {
            this.serverAvailable = undefined;
          }
          return false;
        });
      this.serverAvailable = probe;
    }
    return this.serverAvailable;
  }

  private handleItemSynthesisFailure(index: number, item: QueueItem, code: string, myEpoch: number, status?: number): void {
    if (myEpoch !== this.epoch || item.status !== "fetching") return;
    if (item.timer) {
      clearTimeout(item.timer);
      item.timer = undefined;
    }
    if (item.controller) {
      try {
        item.controller.abort();
      } catch {
        /* ignore */
      }
      item.controller = undefined;
    }
    const isFatal =
      FATAL_TTS_DEGRADE_CODES.has(code) || status === 401 || status === 402 || status === 403;
    if (isFatal) {
      this.serverConfirmedTrueAt = 0;
    }
    const retriesUsed = item.retries ?? 0;
    if (!isFatal && retriesUsed < this.maxRetriesPerItem) {
      item.retries = retriesUsed + 1;
      item.status = "queued";
      item.retryTimer = setTimeout(() => {
        item.retryTimer = undefined;
        if (myEpoch === this.epoch && item.status === "queued") {
          this.startSynthesis(index, item, myEpoch);
        }
      }, 200);
      return;
    }
    if (isFatal) {
      this.degradeAllPendingToBrowser(code, myEpoch);
      return;
    }
    this.consecutiveFailures += 1;
    if (this.consecutiveFailures >= this.consecutiveFailuresBeforeDegrade) {
      this.degradeAllPendingToBrowser(code, myEpoch);
      return;
    }
    // Single transient sentence failure: fall back ONLY this sentence and keep cloud TTS for subsequent sentences.
    item.status = "fallback";
    if (index === this.playIndex && !this.isPlaying && !this.isPaused) {
      void this.playCurrentItem(myEpoch);
    }
  }

  private startSynthesis(index: number, item: QueueItem, myEpoch: number): void {
    if (this.state.degradedToBrowser) {
      item.status = "fallback";
      return;
    }
    item.status = "fetching";
    item.synthesizedSpeed = this.speed;
    const ctrl = new AbortController();
    item.controller = ctrl;
    item.timer = setTimeout(() => {
      if (myEpoch === this.epoch && item.status === "fetching") {
        this.handleItemSynthesisFailure(index, item, "TTS_TIMEOUT", myEpoch);
      }
    }, this.timeoutMs);

    const runSynthesis = async (): Promise<{ blob?: Blob; pcmQueue?: PcmChunkQueue } | undefined> => {
      if (this.usesDefaultServerTts) {
        const available = await this.probeServerTtsAvailable(ctrl.signal);
        if (ctrl.signal.aborted) return undefined;
        if (!available) {
          this.degradeAllPendingToBrowser("TTS_UNAVAILABLE", myEpoch);
          return undefined;
        }
        if (this.pcmPlayer.isSupported()) {
          const handle = await openSpeechAudioStream(
            {
              text: item.text,
              speed: this.speed,
              voice: this.voice,
              stream: true,
              response_format: "pcm",
            },
            ctrl.signal,
          );
          if (ctrl.signal.aborted) return undefined;
          if (handle.format === "pcm" && handle.stream) {
            const pcmQueue = new PcmChunkQueue(
              handle.stream,
              handle.sampleRate,
              ctrl.signal,
              undefined,
              () => ctrl.abort(),
            );
            const hasFirst = await pcmQueue.firstChunkReady;
            if (ctrl.signal.aborted) return undefined;
            if (!hasFirst) {
              throw new ApiError(502, "empty audio", {
                code: "TTS_EMPTY_AUDIO",
                category: "server",
                title: "empty audio",
                message: "empty audio",
                hint: "",
                action: null,
                retryable: true,
                retry_after: null,
                status: 502,
                details: {},
                request_id: null,
              });
            }
            return { pcmQueue };
          }
          const blob = await handle.response.blob();
          return { blob };
        }
      }
      const blob = await this.synthesize(item.text, { speed: this.speed, signal: ctrl.signal });
      return blob ? { blob } : undefined;
    };

    void runSynthesis()
      .then((result) => {
        if (item.timer) {
          clearTimeout(item.timer);
          item.timer = undefined;
        }
        // Keep item.controller alive while PCM stream is still pumping so bargeInStop aborts it.
        if (!result?.pcmQueue) {
          item.controller = undefined;
        }
        if (myEpoch !== this.epoch || item.status !== "fetching" || !result) return;
        this.consecutiveFailures = 0;
        item.blob = result.blob;
        item.pcmQueue = result.pcmQueue;
        item.status = "ready";
        if (index === this.playIndex && !this.isPlaying && !this.isPaused) {
          void this.playCurrentItem(myEpoch);
        }
      })
      .catch((err) => {
        const code = err instanceof ApiError ? err.code : "TTS_SYNTHESIS_FAILED";
        const status = err instanceof ApiError ? err.status : undefined;
        this.handleItemSynthesisFailure(index, item, code, myEpoch, status);
      });
  }

  private async playCurrentItem(myEpoch: number): Promise<void> {
    if (myEpoch !== this.epoch || this.isPlaying || this.isPaused) return;
    const item = this.queue[this.playIndex];
    if (!item || (item.status !== "ready" && item.status !== "fallback")) return;

    this.isPlaying = true;
    const myToken = ++this.playbackToken;
    this.lastSpokenText = item.text;
    this.lastSpokenIndex = this.playIndex;
    this.updateState({ speaking: false, activeIndex: this.playIndex, currentText: item.text });
    const isCurrent = () =>
      myEpoch === this.epoch && myToken === this.playbackToken && this.queue[this.playIndex] === item;
    const markPlaying = () => {
      if (!isCurrent() || this.requestStartedAt === null || this.isPaused) return;
      this.updateState({
        speaking: true,
        ttfaMs: this.state.ttfaMs ?? Math.max(0, performance.now() - this.requestStartedAt),
      });
    };
    const advance = (preservePcmTimeline = false) => {
      if (!isCurrent()) return;
      item.status = "done";
      this.isPlaying = false;
      this.stopCurrentPlayback(preservePcmTimeline);
      this.playIndex += 1;
      // Release old PCM buffers beyond replayPrevious() window to bound memory on long sessions.
      for (let pruneIdx = 0; pruneIdx < this.playIndex - 1; pruneIdx += 1) {
        if (this.queue[pruneIdx]?.pcmQueue) {
          this.queue[pruneIdx].pcmQueue = undefined;
        }
      }
      this.updateState({ speaking: false });
      if (!this.isPaused) {
        this.schedule();
      }
    };

    const speakLocally = () => {
      if (!isCurrent() || this.isPaused) {
        if (isCurrent()) this.isPlaying = false;
        return;
      }
      this.localSpeech.play(item.text, this.english, this.speed, (status) => {
        if (!isCurrent()) return;
        if (status === "speaking") markPlaying();
        else if (status === "idle") advance();
        else if (status === "unavailable" || status === "busy") {
          const { ttfaMs, degradeReason } = this.state;
          this.bargeInStop();
          this.updateState({ failure: status, ttfaMs, degradeReason });
        }
      });
    };

    if (item.status === "ready" && item.pcmQueue) {
      const playAbort = new AbortController();
      this.activePlayAbort = playAbort;
      this.activePcmPlaying = true;
      let started = false;
      try {
        const completed = await this.pcmPlayer.playStream(item.pcmQueue.iterate(playAbort.signal), {
          sampleRate: item.pcmQueue.sampleRate,
          signal: playAbort.signal,
          maxInternalPauseMs: this.maxInternalPauseMs,
          onFirstAudio: () => {
            started = true;
            markPlaying();
          },
        });
        if (!isCurrent()) return;
        if (completed) {
          advance(true);
        }
      } catch {
        if (!isCurrent() || this.isPaused) return;
        this.activePcmPlaying = false;
        this.activePlayAbort = null;
        if (item.controller) {
          try {
            item.controller.abort();
          } catch {
            /* ignore */
          }
          item.controller = undefined;
        }
        item.pcmQueue = undefined;
        if (started) {
          // Audio already played partially; advance cleanly instead of re-reading from scratch.
          advance(false);
          return;
        }
        item.status = "fallback";
        this.stopCurrentPlayback();
        this.updateState({ speaking: false, degradedToBrowser: true, degradeReason: "AUDIO_PLAY_ERROR" });
        if (myEpoch === this.epoch && !this.isPaused) {
          this.isPlaying = false;
          void this.playCurrentItem(myEpoch);
        }
      }
      return;
    }

    if (item.status === "ready" && item.blob && typeof Audio !== "undefined") {
      const fallback = (reason: string) => {
        if (!isCurrent() || item.status !== "ready" || this.isPaused) return;
        item.status = "fallback";
        this.stopCurrentPlayback();
        this.updateState({ speaking: false, degradedToBrowser: true, degradeReason: reason });
        if (myEpoch === this.epoch && !this.isPaused) {
          this.isPlaying = false;
          void this.playCurrentItem(myEpoch);
        }
      };
      try {
        const hasUrlApi =
          typeof URL !== "undefined" && typeof URL.createObjectURL === "function";
        const srcUrl = hasUrlApi ? URL.createObjectURL(item.blob) : "";
        if (hasUrlApi) this.activeObjectUrl = srcUrl;
        const audio = this.reuseAudioElement ? (this.reusableAudio ??= new Audio()) : new Audio();
        audio.onended = null;
        audio.onerror = null;
        audio.src = srcUrl;
        // Cloud TTS already synthesized audio at `item.synthesizedSpeed`; apply only delta ratio
        // so playback is never double-accelerated (e.g. 1.12x -> 1.2544x).
        const speedRatio =
          item.synthesizedSpeed && item.synthesizedSpeed > 0 ? this.speed / item.synthesizedSpeed : 1.0;
        audio.playbackRate = Math.max(0.5, Math.min(2.0, speedRatio));
        this.activeAudio = audio;
        audio.onended = () => advance(false);
        audio.onerror = () => fallback("AUDIO_PLAY_ERROR");
        await audio.play();
        if (!isCurrent() || this.activeAudio !== audio) return;
        if (this.isPaused) {
          try {
            audio.pause();
          } catch {
            /* ignore */
          }
          return;
        }
        markPlaying();
      } catch {
        if (isCurrent() && !this.isPaused) fallback("AUDIO_AUTOPLAY_BLOCKED");
      }
      return;
    }

    if (typeof Audio === "undefined" && !this.state.degradedToBrowser) {
      this.updateState({ degradedToBrowser: true, degradeReason: "AUDIO_UNAVAILABLE" });
    }
    speakLocally();
  }
}

export function useSentenceTts(options: Omit<SentenceTtsControllerOptions, "onStateChange"> = {}) {
  const [state, setState] = useState<SentenceTtsState>({ ...EMPTY_STATE });
  const ctrlRef = useRef<SentenceTtsController | null>(null);
  if (!ctrlRef.current) {
    ctrlRef.current = new SentenceTtsController({
      ...options,
      speed: options.speed ?? 1.0,
      onStateChange: (next) => setState(next),
    });
  }

  useEffect(() => {
    ctrlRef.current?.setSpeed(options.speed ?? 1.0);
  }, [options.speed]);

  useEffect(() => {
    return () => {
      ctrlRef.current?.destroy();
    };
  }, []);

  const getState = useCallback(() => {
    return ctrlRef.current?.getState() ?? { ...EMPTY_STATE };
  }, []);

  const unlockAudio = useCallback(() => {
    ctrlRef.current?.unlockAudio();
  }, []);

  const feedSnapshot = useCallback((text: string, opts?: { final?: boolean }) => {
    ctrlRef.current?.feedSnapshot(text, opts);
  }, []);

  const speakOnce = useCallback(async (text: string, english = false) => {
    await ctrlRef.current?.speakOnce(text, english);
  }, []);

  const bargeInStop = useCallback(() => {
    return ctrlRef.current?.bargeInStop() ?? { spokenUpTo: "", remainingText: "", activeIndex: -1, totalCount: 0 };
  }, []);

  const pause = useCallback(() => {
    ctrlRef.current?.pause();
  }, []);

  const resume = useCallback(() => {
    ctrlRef.current?.resume();
  }, []);

  const replayPrevious = useCallback(() => {
    return ctrlRef.current?.replayPrevious() ?? false;
  }, []);

  const getPlaybackProgress = useCallback(() => {
    return ctrlRef.current?.getPlaybackProgress() ?? { spokenUpTo: "", remainingText: "", activeIndex: -1, totalCount: 0 };
  }, []);

  const resetDegraded = useCallback(() => {
    ctrlRef.current?.resetDegraded();
  }, []);

  return {
    state,
    getState,
    unlockAudio,
    feedSnapshot,
    speakOnce,
    bargeInStop,
    pause,
    resume,
    replayPrevious,
    getPlaybackProgress,
    resetDegraded,
  };
}

let activeCloudSpeechStop: (() => void) | null = null;

/**
 * Cloud-first spoken sample hook (drop-in upgrade over `useLocalSpeech` for authenticated pages):
 * Uses true-streaming Cloud TTS when configured and seamlessly falls back to browser speech otherwise.
 * Coordinates a single active speaker so clicking Play on another card stops the previous card cleanly.
 */
export function useCloudFirstSpeech(text: string, english: boolean) {
  const tts = useSentenceTts(CHAT_READ_ALOUD_TTS_OPTIONS);
  const stopRef = useRef(tts.bargeInStop);
  stopRef.current = tts.bargeInStop;
  const didMountRef = useRef(false);

  const stopSelf = useCallback(() => {
    if (activeCloudSpeechStop === stopSelf) {
      activeCloudSpeechStop = null;
    }
    stopRef.current();
  }, []);

  useEffect(() => {
    if (!didMountRef.current) {
      didMountRef.current = true;
      return;
    }
    stopSelf();
  }, [text, english, stopSelf]);

  useEffect(() => () => {
    if (activeCloudSpeechStop === stopSelf) {
      activeCloudSpeechStop = null;
    }
  }, [stopSelf]);

  const active = tts.state.active;
  const status: "idle" | "starting" | "speaking" | "busy" | "unavailable" =
    tts.state.failure === "busy"
      ? "busy"
      : tts.state.failure === "unavailable"
        ? "unavailable"
        : tts.state.speaking
          ? "speaking"
          : tts.state.active
            ? "starting"
            : "idle";

  const toggle = useCallback(() => {
    if (tts.getState().active) {
      stopSelf();
      return;
    }
    if (!text.trim()) return;
    if (activeCloudSpeechStop && activeCloudSpeechStop !== stopSelf) {
      activeCloudSpeechStop();
    }
    activeCloudSpeechStop = stopSelf;
    tts.unlockAudio();
    void tts.speakOnce(text, english);
  }, [english, stopSelf, text, tts]);

  const notice =
    status === "busy"
      ? english
        ? "Another voice is playing. Try again when it stops."
        : "其他内容正在朗读，请稍后再试。"
      : status === "unavailable"
        ? english
          ? "This device cannot read the sample aloud. See the text below."
          : "当前设备无法朗读，请看示范文字。"
        : null;

  return { status, active, toggle, notice };
}
