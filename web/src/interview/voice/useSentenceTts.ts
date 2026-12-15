import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, fetchAudioCapabilities, getWorkspace, synthesizeSpeechAudio } from "../../api/client";

let lastProbedFetch: unknown = null;
const serverTtsCapCache = new Map<string, Promise<boolean>>();

function probeServerTtsAvailable(): Promise<boolean> {
  const ws = getWorkspace();
  if (lastProbedFetch !== globalThis.fetch) {
    serverTtsCapCache.clear();
    lastProbedFetch = globalThis.fetch;
  }
  const existing = serverTtsCapCache.get(ws);
  if (existing) return existing;
  const probe = fetchAudioCapabilities()
    .then((cap) => {
      if (cap && typeof cap.tts_configured === "boolean") {
        return cap.tts_configured;
      }
      return true;
    })
    .catch(() => false);
  serverTtsCapCache.set(ws, probe);
  return probe;
}

export const DEFAULT_TTS_TIMEOUT_MS = 3000;
export const DEFAULT_TTS_PREFETCH_AHEAD = 2;

export interface SentenceTtsState {
  speaking: boolean;
  activeIndex: number;
  totalCount: number;
  currentText: string;
  degradedToBrowser: boolean;
  degradeReason: string | null;
  ttfaMs: number | null;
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
  synthesize?: SynthesizeFn;
  onStateChange?: (state: SentenceTtsState) => void;
}

const FENCED_CODE_RE = /```[\s\S]*?(?:```|$)/g;
const TAG_BLOCK_RE =
  /<(untrusted_[a-zA-Z0-9_-]*|system|context|tool_call|dsml[^>\s]*)[^>]*>[\s\S]*?<\/\1>/gi;
const XML_TAG_RE = /<[^>]+>/g;
const MD_LINK_RE = /\[([^\]]+)\]\((?:https?:\/\/|\/)[^)]+\)/g;
const URL_RE = /https?:\/\/[^\s<>()]+/g;
const CITATION_RE = /\[\^?\d+(?:\s*,\s*\d+)*\]/g;
const INLINE_CODE_RE = /`([^`\n]{1,80})`/g;
const TABLE_LINE_RE = /^\s*\|.*\|\s*$/;
const TABLE_SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$/;
const MD_LINE_PREFIX_RE = /^\s*(?:#{1,6}\s+|>\s+|[-*•]\s+)/;
const MD_EMPHASIS_RE = /(?:\*\*|__|~~|\*)/g;

export function cleanTextForSpeech(raw: string): string {
  if (!raw) return "";
  let text = raw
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
      .replace(/[ \t]{2,}/g, " ")
      .trim();
    if (line) keptLines.push(line);
  }
  return keptLines.join("\n").trim();
}

export function splitCompletedSentences(
  cleanedText: string,
  opts: { final?: boolean } = {},
): { sentences: string[]; pending: string } {
  const sentences: string[] = [];
  if (!cleanedText) return { sentences, pending: "" };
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
    if (ch === "." || ch === "!" || ch === "?") {
      const prev = i > 0 ? cleanedText[i - 1] : "";
      const next = i + 1 < cleanedText.length ? cleanedText[i + 1] : "";
      if (ch === "." && /\d/.test(prev) && /\d/.test(next)) {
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
  controller?: AbortController;
  timer?: ReturnType<typeof setTimeout>;
}

const EMPTY_STATE: SentenceTtsState = {
  speaking: false,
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
  private readonly usesDefaultServerTts: boolean;
  private readonly synthesize: SynthesizeFn;
  private readonly onStateChange?: (state: SentenceTtsState) => void;

  private epoch = 0;
  private queue: QueueItem[] = [];
  private fedSentenceCount = 0;
  private playIndex = 0;
  private isPlaying = false;
  private firstAudioStartedAt: number | null = null;
  private activeAudio: HTMLAudioElement | null = null;
  private activeUtterance: SpeechSynthesisUtterance | null = null;
  private activeObjectUrl: string | null = null;
  private audioCtx: AudioContext | null = null;
  private state: SentenceTtsState = { ...EMPTY_STATE };

  constructor(options: SentenceTtsControllerOptions = {}) {
    this.speed = options.speed ?? 1.0;
    this.voice = options.voice;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TTS_TIMEOUT_MS;
    this.prefetchAhead = Math.max(1, options.prefetchAhead ?? DEFAULT_TTS_PREFETCH_AHEAD);
    this.usesDefaultServerTts = !options.synthesize;
    this.synthesize =
      options.synthesize ??
      ((text, { speed, signal }) =>
        synthesizeSpeechAudio({ text, speed, voice: this.voice }, signal));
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
      const Ctor =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!Ctor) return;
      if (!this.audioCtx) {
        this.audioCtx = new Ctor();
      }
      if (this.audioCtx.state === "suspended" && typeof this.audioCtx.resume === "function") {
        void this.audioCtx.resume().catch(() => {});
      }
      if (
        typeof this.audioCtx.createBuffer === "function" &&
        typeof this.audioCtx.createBufferSource === "function"
      ) {
        const buf = this.audioCtx.createBuffer(1, 1, 22050);
        const src = this.audioCtx.createBufferSource();
        src.buffer = buf;
        src.connect(this.audioCtx.destination);
        src.start(0);
      }
    } catch {
      /* AudioContext unlock is best-effort inside click gesture */
    }
  }

  feedSnapshot(rawText: string, opts: { final?: boolean } = {}): void {
    const cleaned = cleanTextForSpeech(rawText);
    const { sentences } = splitCompletedSentences(cleaned, { final: opts.final });
    if (sentences.length <= this.fedSentenceCount) return;

    if (this.firstAudioStartedAt === null) {
      this.firstAudioStartedAt = Date.now();
    }
    for (let i = this.fedSentenceCount; i < sentences.length; i += 1) {
      this.queue.push({ text: sentences[i], status: "queued" });
    }
    this.fedSentenceCount = sentences.length;
    this.updateState({ totalCount: this.queue.length });
    this.schedule();
  }

  async speakOnce(rawText: string): Promise<void> {
    this.bargeInStop();
    this.firstAudioStartedAt = Date.now();
    this.feedSnapshot(rawText, { final: true });
  }

  bargeInStop(): void {
    this.epoch += 1;
    for (const item of this.queue) {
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
    }
    this.queue = [];
    this.fedSentenceCount = 0;
    this.playIndex = 0;
    this.isPlaying = false;
    this.firstAudioStartedAt = null;
    this.stopCurrentPlayback();
    this.updateState({
      speaking: false,
      activeIndex: -1,
      totalCount: 0,
      currentText: "",
    });
  }

  private stopCurrentPlayback(): void {
    if (this.activeAudio) {
      try {
        this.activeAudio.onended = null;
        this.activeAudio.onerror = null;
        this.activeAudio.pause();
        this.activeAudio.src = "";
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
    // Some engines cancel the entire browser queue, including unrelated tabs.
    if (this.activeUtterance) {
      this.activeUtterance.onend = this.activeUtterance.onerror = null;
      this.activeUtterance = null;
      try {
        window.speechSynthesis.cancel();
      } catch {
        /* ignore */
      }
    }
  }

  private updateState(patch: Partial<SentenceTtsState>): void {
    this.state = { ...this.state, ...patch };
    this.onStateChange?.({ ...this.state });
  }

  private schedule(): void {
    const myEpoch = this.epoch;
    if (this.playIndex >= this.queue.length) {
      if (this.isPlaying || this.state.speaking) {
        this.isPlaying = false;
        this.updateState({ speaking: false, activeIndex: -1, currentText: "" });
      }
      return;
    }

    const windowEnd = Math.min(this.queue.length - 1, this.playIndex + this.prefetchAhead);
    for (let idx = this.playIndex; idx <= windowEnd; idx += 1) {
      const item = this.queue[idx];
      if (item.status === "queued") {
        this.startSynthesis(idx, item, myEpoch);
      }
    }

    if (!this.isPlaying) {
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
    if (myEpoch === this.epoch && !this.isPlaying) {
      void this.playCurrentItem(myEpoch);
    }
  }

  private startSynthesis(index: number, item: QueueItem, myEpoch: number): void {
    if (this.state.degradedToBrowser) {
      item.status = "fallback";
      return;
    }
    item.status = "fetching";
    const ctrl = new AbortController();
    item.controller = ctrl;
    let timedOut = false;
    item.timer = setTimeout(() => {
      timedOut = true;
      ctrl.abort();
    }, this.timeoutMs);

    const runSynthesis = async () => {
      if (this.usesDefaultServerTts) {
        const available = await probeServerTtsAvailable();
        if (!available) {
          throw new ApiError(503, "TTS_UNAVAILABLE", {
            code: "TTS_UNAVAILABLE",
            category: "service",
            title: "TTS_UNAVAILABLE",
            message: "Browser speech fallback active",
            hint: "",
            action: null,
            retryable: false,
            retry_after: null,
            status: 503,
            details: {},
            request_id: null,
          });
        }
      }
      return await this.synthesize(item.text, { speed: this.speed, signal: ctrl.signal });
    };

    void runSynthesis()
      .then((blob) => {
        if (item.timer) {
          clearTimeout(item.timer);
          item.timer = undefined;
        }
        item.controller = undefined;
        if (myEpoch !== this.epoch) return;
        item.blob = blob;
        item.status = "ready";
        if (index === this.playIndex && !this.isPlaying) {
          void this.playCurrentItem(myEpoch);
        }
      })
      .catch((err) => {
        if (item.timer) {
          clearTimeout(item.timer);
          item.timer = undefined;
        }
        item.controller = undefined;
        if (myEpoch !== this.epoch) return;
        const code = timedOut
          ? "TTS_TIMEOUT"
          : err instanceof ApiError
            ? err.code
            : "TTS_SYNTHESIS_FAILED";
        this.degradeAllPendingToBrowser(code, myEpoch);
      });
  }

  private async playCurrentItem(myEpoch: number): Promise<void> {
    if (myEpoch !== this.epoch || this.isPlaying) return;
    const item = this.queue[this.playIndex];
    if (!item || (item.status !== "ready" && item.status !== "fallback")) return;

    this.isPlaying = true;
    const ttfaMs =
      this.state.ttfaMs === null && this.firstAudioStartedAt !== null
        ? Math.max(0, Date.now() - this.firstAudioStartedAt)
        : this.state.ttfaMs;
    this.updateState({
      speaking: true,
      activeIndex: this.playIndex,
      currentText: item.text,
      ttfaMs,
    });

    const isCurrent = () => myEpoch === this.epoch && this.queue[this.playIndex] === item;
    const advance = () => {
      if (!isCurrent()) return;
      item.status = "done";
      this.isPlaying = false;
      this.stopCurrentPlayback();
      this.playIndex += 1;
      this.schedule();
    };

    if (item.status === "ready" && item.blob && typeof Audio !== "undefined") {
      const fallback = (reason: string) => {
        if (!isCurrent() || item.status !== "ready") return;
        item.status = "fallback";
        this.stopCurrentPlayback();
        this.updateState({ degradedToBrowser: true, degradeReason: reason });
        this.speakViaBrowser(item.text, advance);
      };
      try {
        const hasUrlApi =
          typeof URL !== "undefined" && typeof URL.createObjectURL === "function";
        const srcUrl = hasUrlApi ? URL.createObjectURL(item.blob) : "";
        if (hasUrlApi) this.activeObjectUrl = srcUrl;
        const audio = new Audio(srcUrl);
        audio.playbackRate = this.speed;
        this.activeAudio = audio;
        audio.onended = advance;
        audio.onerror = () => fallback("AUDIO_PLAY_ERROR");
        await audio.play();
      } catch {
        fallback("AUDIO_AUTOPLAY_BLOCKED");
      }
      return;
    }

    this.speakViaBrowser(item.text, advance);
  }

  private speakViaBrowser(text: string, onDone: () => void): void {
    if (
      typeof window === "undefined" ||
      !window.speechSynthesis ||
      typeof SpeechSynthesisUtterance === "undefined"
    ) {
      onDone();
      return;
    }
    try {
      const utt = new SpeechSynthesisUtterance(text);
      utt.rate = this.speed;
      utt.lang = "zh-CN";
      this.activeUtterance = utt;
      utt.onend = utt.onerror = () => {
        if (this.activeUtterance !== utt) return;
        this.activeUtterance = null;
        onDone();
      };
      window.speechSynthesis.speak(utt);
    } catch {
      this.activeUtterance = null;
      onDone();
    }
  }
}

export function useSentenceTts(options: { speed?: number; voice?: string } = {}) {
  const [state, setState] = useState<SentenceTtsState>({ ...EMPTY_STATE });
  const ctrlRef = useRef<SentenceTtsController | null>(null);
  if (!ctrlRef.current) {
    ctrlRef.current = new SentenceTtsController({
      speed: options.speed ?? 1.0,
      voice: options.voice,
      onStateChange: (next) => setState(next),
    });
  }

  useEffect(() => {
    ctrlRef.current?.setSpeed(options.speed ?? 1.0);
  }, [options.speed]);

  useEffect(() => {
    return () => {
      ctrlRef.current?.bargeInStop();
    };
  }, []);

  const unlockAudio = useCallback(() => {
    ctrlRef.current?.unlockAudio();
  }, []);

  const feedSnapshot = useCallback((text: string, opts?: { final?: boolean }) => {
    ctrlRef.current?.feedSnapshot(text, opts);
  }, []);

  const speakOnce = useCallback(async (text: string) => {
    await ctrlRef.current?.speakOnce(text);
  }, []);

  const bargeInStop = useCallback(() => {
    ctrlRef.current?.bargeInStop();
  }, []);

  const resetDegraded = useCallback(() => {
    ctrlRef.current?.resetDegraded();
  }, []);

  return {
    state,
    unlockAudio,
    feedSnapshot,
    speakOnce,
    bargeInStop,
    resetDegraded,
  };
}
