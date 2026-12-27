/**
 * Bedside Voice Companion media utilities:
 * - Screen Wake Lock lifecycle (OLED dark bedside mode without forcing OS lock-screen)
 * - Gentle tactile/WebAudio blind-tap cues
 * - Bedside TTS/recorder presets (5-minute Opus @ 16kbps << 5MB backend cap)
 * - Typed API helpers for `/voice-companion/*`
 */
import { api } from "../../api/client";
import type { SentenceTtsControllerOptions } from "./useSentenceTts";

export const BEDSIDE_RECORD_MAX_SECONDS = 300;
export const BEDSIDE_AUDIO_BITS_PER_SECOND = 16_000;

export const BEDSIDE_TTS_OPTIONS: Omit<SentenceTtsControllerOptions, "onStateChange"> = {
  timeoutMs: 12_000,
  prefetchAhead: 3,
  maxRetriesPerItem: 1,
  consecutiveFailuresBeforeDegrade: 2,
  mergeClauses: true,
  clauseMinChars: 70,
  clauseMaxChars: 150,
  fastFirstClauseMinChars: 14,
  reuseAudioElement: true,
};

export interface VoiceCompanionSessionResponse {
  ok: boolean;
  session_id: number;
  resumed: boolean;
  title: string;
  status: string;
  channel: "voice_companion";
  grounding: {
    project_names: string[];
    project_cards_count: number;
    active_jd_title: string | null;
  };
  audio: {
    asr_configured: boolean;
    tts_configured: boolean;
    asr_provider: string;
    asr_model: string;
    tts_provider: string;
    tts_model: string;
  };
}

export interface VoiceCompanionFinishNoteResponse {
  ok: boolean;
  session_id: number;
  session_status: string;
  note_id: number;
  version_id: number;
  title: string;
  body: string;
  sources: Array<{
    session_id: number;
    message_id: number;
    role: string;
    quote: string;
    materials: unknown[];
  }>;
  model: string | null;
  conflict: boolean;
  message_count: number;
  generation_mode: "llm";
  side_effects: {
    srs_cards_created: number;
    memories_created: number;
  };
  replayed: boolean;
}

export const voiceCompanionApi = {
  startOrResume(body: {
    session_id?: number;
    project_id?: number;
    mode?: "auto" | "flash" | "strong";
    title?: string;
    resume_latest?: boolean;
  } = {}) {
    return api.post<VoiceCompanionSessionResponse>("/voice-companion/sessions", body);
  },
  finishAndGenerateNote(
    sessionId: number,
    body: { request_id: string; note_id?: number; end_session?: boolean },
  ) {
    return api.post<VoiceCompanionFinishNoteResponse>(
      `/voice-companion/sessions/${sessionId}/finish-note`,
      body,
    );
  },
};

interface WakeLockSentinelLike {
  released?: boolean;
  release: () => Promise<void>;
  addEventListener?: (type: string, listener: () => void) => void;
}

export class ScreenWakeLockController {
  private sentinel: WakeLockSentinelLike | null = null;
  private wanted = false;
  private visibilityBound = false;

  readonly onVisibilityChange = () => {
    if (this.wanted && typeof document !== "undefined" && document.visibilityState === "visible") {
      void this.acquireNow();
    }
  };

  isSupported(): boolean {
    const nav = typeof navigator !== "undefined" ? (navigator as unknown as { wakeLock?: { request?: unknown } }) : null;
    return Boolean(nav?.wakeLock && typeof nav.wakeLock.request === "function");
  }

  isActive(): boolean {
    return Boolean(this.sentinel && !this.sentinel.released);
  }

  private async acquireNow(): Promise<boolean> {
    if (this.isActive()) return true;
    if (!this.isSupported()) return false;
    try {
      const nav = navigator as unknown as {
        wakeLock: { request: (type: "screen") => Promise<WakeLockSentinelLike> };
      };
      const sentinel = await nav.wakeLock.request("screen");
      if (!this.wanted) {
        await sentinel.release().catch(() => {});
        return false;
      }
      this.sentinel = sentinel;
      sentinel.addEventListener?.("release", () => {
        if (this.sentinel === sentinel) this.sentinel = null;
      });
      return true;
    } catch {
      return false;
    }
  }

  async enable(): Promise<boolean> {
    this.wanted = true;
    if (!this.visibilityBound && typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", this.onVisibilityChange);
      this.visibilityBound = true;
    }
    return this.acquireNow();
  }

  async disable(): Promise<void> {
    this.wanted = false;
    if (this.visibilityBound && typeof document !== "undefined" && typeof document.removeEventListener === "function") {
      document.removeEventListener("visibilitychange", this.onVisibilityChange);
      this.visibilityBound = false;
    }
    const cur = this.sentinel;
    this.sentinel = null;
    if (cur) {
      await cur.release().catch(() => {});
    }
  }
}

export type BedsideCueKind = "start" | "stop" | "interrupt" | "thinking";

export function playBedsideCue(kind: BedsideCueKind): void {
  try {
    if (typeof navigator !== "undefined" && typeof navigator.vibrate === "function") {
      if (kind === "start") navigator.vibrate(18);
      else if (kind === "stop") navigator.vibrate([14, 36, 14]);
      else if (kind === "interrupt") navigator.vibrate(25);
    }
  } catch {
    /* Haptics are best-effort */
  }
  try {
    if (typeof window === "undefined") return;
    const Ctor =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return;
    const ctx = new Ctor();
    if (typeof ctx.createOscillator !== "function" || typeof ctx.createGain !== "function") return;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    const freq = kind === "start" ? 420 : kind === "stop" ? 560 : kind === "interrupt" ? 320 : 380;
    osc.type = "sine";
    osc.frequency.value = freq;
    gain.gain.value = 0.04;
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    const dur = kind === "thinking" ? 0.06 : 0.09;
    osc.stop(ctx.currentTime + dur);
    setTimeout(() => {
      void ctx.close?.().catch(() => {});
    }, 220);
  } catch {
    /* Subtle cue is best-effort */
  }
}
