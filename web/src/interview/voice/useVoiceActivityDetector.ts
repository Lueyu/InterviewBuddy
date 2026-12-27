/**
 * Shared browser-local Voice Activity Detector (VAD) + anti-echo Barge-in engine
 * for Wave 2 Slice 2D pseudo-full-duplex voice (SiliconFlow Scheme A).
 *
 * Design principles:
 * - Zero heavy local ML models (pure Web Audio AnalyserNode time-domain RMS + adaptive EMA noise floor).
 * - Warm MediaStream (echoCancellation + noiseSuppression + autoGainControl) avoids repeated mic prompts
 *   and starts MediaRecorder in <15ms on speech onset with valid Opus/MP4 container headers.
 * - Elevated barge-in threshold + sustained onset (>=240ms) during AI playback prevents speaker echo self-interruption.
 * - Brief coughs/clicks (<220ms) are discarded locally without hitting /api/v1/audio/transcribe.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { VoiceMediaError } from "./voiceMedia";

type VadVisualState =
  | "off"
  | "monitoring"
  | "speech"
  | "hangover"
  | "barge_in"
  | "muted"
  | "error";

export interface VadEngineConfig {
  minSpeechRms?: number;
  speechMultiplier?: number;
  bargeInMinRms?: number;
  bargeInMultiplier?: number;
  confirmSpeechMs?: number;
  bargeInConfirmMs?: number;
  silenceHangoverMs?: number;
  discardNoiseTimeoutMs?: number;
  postPlaybackGuardMs?: number;
  maxUtteranceMs?: number;
}

type VadAction =
  | { type: "none" }
  | { type: "start_capture" }
  | { type: "barge_in" }
  | { type: "commit_utterance"; speechMs: number }
  | { type: "discard_noise" };

export interface VadFrameResult {
  action: VadAction;
  state: "monitoring" | "onset" | "speech" | "hangover" | "barge_in";
  normalizedLevel: number;
  hangoverProgress: number;
  noiseFloor: number;
  speechMs: number;
}

const DEFAULT_ENGINE_CFG: Required<VadEngineConfig> = {
  minSpeechRms: 0.018,
  speechMultiplier: 2.5,
  bargeInMinRms: 0.038,
  bargeInMultiplier: 3.3,
  confirmSpeechMs: 220,
  bargeInConfirmMs: 240,
  silenceHangoverMs: 1100,
  discardNoiseTimeoutMs: 420,
  postPlaybackGuardMs: 240,
  maxUtteranceMs: 180_000,
};

/**
 * Pure, deterministic frame-by-frame VAD + barge-in decision engine.
 * Separated from browser Web Audio APIs for exact unit testability.
 */
export class VadDecisionEngine {
  private cfg: Required<VadEngineConfig>;
  private noiseFloor = 0.008;
  private capturing = false;
  private confirmedSpeech = false;
  private captureStartMs = 0;
  private speechAccumMs = 0;
  private lastVoiceMs = 0;
  private lastFrameMs: number | null = null;
  private bargeInAccumMs = 0;
  private bargeInDipFrames = 0;
  private lastPlaybackMs = -Infinity;

  constructor(config: VadEngineConfig = {}) {
    this.cfg = { ...DEFAULT_ENGINE_CFG, ...config };
  }

  setMaxUtteranceMs(ms: number): void {
    this.cfg.maxUtteranceMs = Math.min(300_000, Math.max(15_000, ms));
  }

  resetCapture(): void {
    this.capturing = false;
    this.confirmedSpeech = false;
    this.captureStartMs = 0;
    this.speechAccumMs = 0;
    this.lastVoiceMs = 0;
    this.bargeInAccumMs = 0;
    this.bargeInDipFrames = 0;
  }

  getNoiseFloor(): number {
    return this.noiseFloor;
  }

  isCapturing(): boolean {
    return this.capturing;
  }

  isConfirmedSpeech(): boolean {
    return this.confirmedSpeech;
  }

  getSpeechMs(): number {
    return Math.round(this.speechAccumMs);
  }

  feedFrame(rms: number, nowMs: number, playbackActive: boolean): VadFrameResult {
    const safeRms = Number.isFinite(rms) && rms > 0 ? rms : 0;
    const dt =
      this.lastFrameMs === null ? 40 : Math.min(200, Math.max(10, nowMs - this.lastFrameMs));
    this.lastFrameMs = nowMs;

    const speechThresh = Math.max(this.cfg.minSpeechRms, this.noiseFloor * this.cfg.speechMultiplier);
    const bargeInThresh = Math.max(
      this.cfg.bargeInMinRms,
      this.noiseFloor * this.cfg.bargeInMultiplier,
    );
    const normalizedLevel = Math.min(1, safeRms / Math.max(0.08, speechThresh * 3.2));

    // 1. Playback active: strictly monitor for anti-echo sustained barge-in
    if (playbackActive) {
      this.lastPlaybackMs = nowMs;
      if (this.capturing) {
        this.resetCapture();
      }
      if (safeRms >= bargeInThresh) {
        this.bargeInAccumMs += dt;
        this.bargeInDipFrames = 0;
        if (this.bargeInAccumMs >= this.cfg.bargeInConfirmMs) {
          this.bargeInAccumMs = 0;
          this.bargeInDipFrames = 0;
          this.capturing = true;
          this.confirmedSpeech = true;
          this.captureStartMs = nowMs;
          this.speechAccumMs = this.cfg.bargeInConfirmMs;
          this.lastVoiceMs = nowMs;
          return {
            action: { type: "barge_in" },
            state: "barge_in",
            normalizedLevel,
            hangoverProgress: 0,
            noiseFloor: this.noiseFloor,
            speechMs: Math.round(this.speechAccumMs),
          };
        }
      } else if (this.bargeInAccumMs > 0) {
        this.bargeInDipFrames += 1;
        if (this.bargeInDipFrames > 1) {
          this.bargeInAccumMs = 0;
          this.bargeInDipFrames = 0;
        }
      }
      return {
        action: { type: "none" },
        state: "monitoring",
        normalizedLevel,
        hangoverProgress: 0,
        noiseFloor: this.noiseFloor,
        speechMs: 0,
      };
    }

    // 2. Post-playback speaker reverb cooldown
    if (!this.capturing && nowMs - this.lastPlaybackMs < this.cfg.postPlaybackGuardMs) {
      this.bargeInAccumMs = 0;
      this.bargeInDipFrames = 0;
      return {
        action: { type: "none" },
        state: "monitoring",
        normalizedLevel: normalizedLevel * 0.3,
        hangoverProgress: 0,
        noiseFloor: this.noiseFloor,
        speechMs: 0,
      };
    }

    const isVoice = safeRms >= speechThresh;

    // 3. Idle monitoring: adapt noise floor slowly and trigger instant capture on onset
    if (!this.capturing) {
      this.bargeInAccumMs = 0;
      if (!isVoice) {
        this.noiseFloor = Math.min(0.055, Math.max(0.004, this.noiseFloor * 0.94 + safeRms * 0.06));
        return {
          action: { type: "none" },
          state: "monitoring",
          normalizedLevel,
          hangoverProgress: 0,
          noiseFloor: this.noiseFloor,
          speechMs: 0,
        };
      }
      this.capturing = true;
      this.confirmedSpeech = false;
      this.captureStartMs = nowMs;
      this.speechAccumMs = dt;
      this.lastVoiceMs = nowMs;
      return {
        action: { type: "start_capture" },
        state: "onset",
        normalizedLevel,
        hangoverProgress: 0,
        noiseFloor: this.noiseFloor,
        speechMs: Math.round(this.speechAccumMs),
      };
    }

    // 4. Currently capturing speech
    if (isVoice) {
      this.speechAccumMs += dt;
      this.lastVoiceMs = nowMs;
      if (!this.confirmedSpeech && this.speechAccumMs >= this.cfg.confirmSpeechMs) {
        this.confirmedSpeech = true;
      }
    }

    const elapsedMs = nowMs - this.captureStartMs;
    const silenceMs = nowMs - this.lastVoiceMs;

    if (elapsedMs >= this.cfg.maxUtteranceMs) {
      const finalSpeechMs = Math.round(this.speechAccumMs);
      const wasConfirmed = this.confirmedSpeech;
      this.resetCapture();
      return {
        action: wasConfirmed
          ? { type: "commit_utterance", speechMs: finalSpeechMs }
          : { type: "discard_noise" },
        state: "monitoring",
        normalizedLevel,
        hangoverProgress: 0,
        noiseFloor: this.noiseFloor,
        speechMs: finalSpeechMs,
      };
    }

    if (!this.confirmedSpeech) {
      if (silenceMs >= this.cfg.discardNoiseTimeoutMs) {
        this.resetCapture();
        return {
          action: { type: "discard_noise" },
          state: "monitoring",
          normalizedLevel,
          hangoverProgress: 0,
          noiseFloor: this.noiseFloor,
          speechMs: 0,
        };
      }
      return {
        action: { type: "none" },
        state: "onset",
        normalizedLevel,
        hangoverProgress: 0,
        noiseFloor: this.noiseFloor,
        speechMs: Math.round(this.speechAccumMs),
      };
    }

    if (silenceMs >= this.cfg.silenceHangoverMs) {
      const finalSpeechMs = Math.round(this.speechAccumMs);
      this.resetCapture();
      return {
        action: { type: "commit_utterance", speechMs: finalSpeechMs },
        state: "monitoring",
        normalizedLevel,
        hangoverProgress: 1,
        noiseFloor: this.noiseFloor,
        speechMs: finalSpeechMs,
      };
    }

    const hangoverProgress = isVoice ? 0 : Math.min(1, silenceMs / this.cfg.silenceHangoverMs);
    return {
      action: { type: "none" },
      state: isVoice ? "speech" : "hangover",
      normalizedLevel,
      hangoverProgress,
      noiseFloor: this.noiseFloor,
      speechMs: Math.round(this.speechAccumMs),
    };
  }
}

const MIME_CANDIDATES = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/mp4",
  "audio/ogg;codecs=opus",
];

function detectSupportedMime(): string | null {
  if (!globalThis.navigator?.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
    return null;
  }
  if (typeof MediaRecorder.isTypeSupported !== "function") return "";
  for (const m of MIME_CANDIDATES) {
    try {
      if (MediaRecorder.isTypeSupported(m)) return m;
    } catch {
      /* ignore */
    }
  }
  return null;
}

export function isLocalVadSupported(): boolean {
  if (typeof window === "undefined") return false;
  const hasCtx = Boolean(
    window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext,
  );
  return hasCtx && detectSupportedMime() !== null;
}

function computeTimeDomainRms(samples: Float32Array): number {
  if (!samples.length) return 0;
  let sum = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const v = samples[i];
    sum += v * v;
  }
  return Math.sqrt(sum / samples.length);
}

function computeVisualBars(samples: Float32Array, rms: number): number[] {
  const weights = [0.46, 0.72, 0.9, 1.0, 0.88, 0.68, 0.44];
  const base = Math.min(1, rms * 10.5);
  const segLen = Math.max(1, Math.floor(samples.length / weights.length));
  return weights.map((w, idx) => {
    let peak = 0;
    const start = idx * segLen;
    const end = Math.min(samples.length, start + segLen);
    for (let i = start; i < end; i += 4) {
      const a = Math.abs(samples[i]);
      if (a > peak) peak = a;
    }
    return Math.min(1, Math.max(0.16, (base * 0.65 + peak * 2.2) * w));
  });
}

export interface UseVoiceActivityDetectorOptions {
  enabled: boolean;
  muted?: boolean;
  /** True while AI is speaking or thinking — raises threshold for anti-echo barge-in. */
  playbackActive: boolean;
  /** Pause VAD monitoring completely (e.g., while transcribing, finishing, or modal paused). */
  suspended?: boolean;
  audioBitsPerSecond?: number;
  maxUtteranceSeconds?: number;
  config?: VadEngineConfig;
  onSpeechStart?: () => void;
  onBargeIn?: () => void;
  onUtteranceReady: (clip: File, meta: { speechMs: number }) => void;
  onError?: (err: VoiceMediaError) => void;
}

export interface VoiceActivityDetectorHandle {
  supported: boolean;
  vadState: VadVisualState;
  micReady: boolean;
  level: number;
  bars: number[];
  hangoverProgress: number;
  /** Manually finish the active utterance immediately without waiting for silence hangover. */
  flushNow: () => boolean;
  /** Discard any currently buffered utterance without emitting it. */
  discardCurrent: () => void;
}

const IDLE_BARS = [0.22, 0.26, 0.3, 0.26, 0.3, 0.26, 0.22];

export function useVoiceActivityDetector({
  enabled,
  muted = false,
  playbackActive,
  suspended = false,
  audioBitsPerSecond = 24_000,
  maxUtteranceSeconds = 180,
  config,
  onSpeechStart,
  onBargeIn,
  onUtteranceReady,
  onError,
}: UseVoiceActivityDetectorOptions): VoiceActivityDetectorHandle {
  const supported = isLocalVadSupported();
  const [vadState, setVadState] = useState<VadVisualState>("off");
  const [micReady, setMicReady] = useState(false);
  const [level, setLevel] = useState(0);
  const [bars, setBars] = useState<number[]>(IDLE_BARS);
  const [hangoverProgress, setHangoverProgress] = useState(0);

  const playbackRef = useRef(playbackActive);
  playbackRef.current = playbackActive;
  const suspendedRef = useRef(suspended);
  suspendedRef.current = suspended;
  const mutedRef = useRef(muted);
  mutedRef.current = muted;
  const maxUtteranceSecRef = useRef(maxUtteranceSeconds);
  maxUtteranceSecRef.current = maxUtteranceSeconds;
  const configRef = useRef(config);
  configRef.current = config;

  const callbacksRef = useRef({ onSpeechStart, onBargeIn, onUtteranceReady, onError });
  callbacksRef.current = { onSpeechStart, onBargeIn, onUtteranceReady, onError };

  const engineRef = useRef<VadDecisionEngine | null>(null);
  const activeRecorderRef = useRef<{
    recorder: MediaRecorder;
    stop: (mode: "commit" | "discard", speechMs?: number) => boolean;
  } | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const mimeRef = useRef<string>("");

  useEffect(() => {
    engineRef.current?.setMaxUtteranceMs(maxUtteranceSeconds * 1000);
  }, [maxUtteranceSeconds]);

  const stopRecorder = useCallback((mode: "commit" | "discard", speechMs = 0) => {
    const active = activeRecorderRef.current;
    if (!active) return false;
    activeRecorderRef.current = null;
    return active.stop(mode, speechMs);
  }, []);

  const startRecorderOnWarmStream = useCallback(() => {
    const stream = streamRef.current;
    if (!stream || activeRecorderRef.current) return;
    const mime = mimeRef.current;
    const opts = mime ? { mimeType: mime } : {};
    let rec: MediaRecorder;
    try {
      rec = new MediaRecorder(stream, { ...opts, audioBitsPerSecond });
    } catch {
      try {
        rec = new MediaRecorder(stream, opts);
      } catch {
        callbacksRef.current.onError?.(new VoiceMediaError("capture"));
        return;
      }
    }

    const chunks: Blob[] = [];
    let totalBytes = 0;
    let commitMode: "idle" | "commit" | "discard" = "idle";
    let pendingSpeechMs = 0;

    const detach = () => {
      rec.ondataavailable = null;
      rec.onerror = null;
      rec.onstop = null;
    };

    const handle = {
      recorder: rec,
      stop: (mode: "commit" | "discard", speechMs = 0): boolean => {
        commitMode = mode;
        pendingSpeechMs = speechMs;
        if (mode === "discard") {
          detach();
          chunks.length = 0;
          totalBytes = 0;
          if (rec.state !== "inactive") {
            try {
              rec.stop();
            } catch {
              // ignore teardown errors on discarded recorder
            }
          }
          return true;
        }
        if (rec.state !== "inactive") {
          try {
            rec.stop();
            return true;
          } catch {
            detach();
            return false;
          }
        }
        detach();
        return false;
      },
    };
    activeRecorderRef.current = handle;

    rec.ondataavailable = (ev) => {
      if (!ev.data || !ev.data.size || commitMode === "discard") return;
      totalBytes += ev.data.size;
      if (totalBytes > 5 * 1024 * 1024) {
        if (activeRecorderRef.current === handle) activeRecorderRef.current = null;
        handle.stop("discard");
        callbacksRef.current.onError?.(new VoiceMediaError("oversize"));
        return;
      }
      chunks.push(ev.data);
    };

    rec.onerror = () => {
      if (activeRecorderRef.current === handle) activeRecorderRef.current = null;
      detach();
      chunks.length = 0;
      totalBytes = 0;
    };

    rec.onstop = () => {
      if (activeRecorderRef.current === handle) activeRecorderRef.current = null;
      const mode = commitMode;
      const speechMs = pendingSpeechMs;
      const resolvedMime = rec.mimeType || chunks[0]?.type || mime || "audio/webm";
      const captured = chunks.slice();
      const bytes = totalBytes;
      detach();
      chunks.length = 0;
      totalBytes = 0;

      if (mode !== "commit" || !captured.length || bytes < 256) return;
      const base = resolvedMime.split(";")[0].trim().toLowerCase();
      const ext =
        base === "audio/mp4"
          ? "m4a"
          : base === "audio/ogg"
            ? "ogg"
            : base === "audio/webm"
              ? "webm"
              : "webm";
      const file = new File(captured, `vad-turn.${ext}`, { type: resolvedMime });
      callbacksRef.current.onUtteranceReady(file, { speechMs });
    };

    try {
      rec.start(250);
    } catch {
      if (activeRecorderRef.current === handle) activeRecorderRef.current = null;
      detach();
    }
  }, [audioBitsPerSecond]);

  const discardCurrent = useCallback(() => {
    engineRef.current?.resetCapture();
    stopRecorder("discard");
    setLevel(0);
    setBars(IDLE_BARS);
    setHangoverProgress(0);
    setVadState((prev) => (prev === "off" || prev === "muted" || prev === "error" ? prev : "monitoring"));
  }, [stopRecorder]);

  const flushNow = useCallback(() => {
    const eng = engineRef.current;
    if (!eng || !activeRecorderRef.current) return false;
    const speechMs = Math.max(eng.getSpeechMs(), 250);
    eng.resetCapture();
    setLevel(0);
    setBars(IDLE_BARS);
    setHangoverProgress(0);
    setVadState((prev) => (prev === "off" || prev === "muted" || prev === "error" ? prev : "monitoring"));
    return stopRecorder("commit", speechMs);
  }, [stopRecorder]);

  // Main warm-stream & AnalyserNode lifecycle
  useEffect(() => {
    if (!enabled) {
      stopRecorder("discard");
      setMicReady(false);
      setVadState("off");
      setLevel(0);
      setBars(IDLE_BARS);
      setHangoverProgress(0);
      return;
    }
    if (muted) {
      stopRecorder("discard");
      setMicReady(false);
      setVadState("muted");
      setLevel(0);
      setBars(IDLE_BARS);
      setHangoverProgress(0);
      return;
    }
    if (!supported) {
      setVadState("error");
      callbacksRef.current.onError?.(new VoiceMediaError("unsupported"));
      return;
    }

    let cancelled = false;
    let audioCtx: AudioContext | null = null;
    let pollTimer: ReturnType<typeof setInterval> | null = null;
    const engine = new VadDecisionEngine({
      ...configRef.current,
      maxUtteranceMs: Math.min(300_000, Math.max(15_000, maxUtteranceSecRef.current * 1000)),
    });
    engineRef.current = engine;

    const cleanup = () => {
      cancelled = true;
      if (pollTimer) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
      stopRecorder("discard");
      const s = streamRef.current;
      streamRef.current = null;
      s?.getTracks().forEach((t) => t.stop());
      if (audioCtx && typeof audioCtx.close === "function") {
        void audioCtx.close().catch(() => {});
      }
      audioCtx = null;
      engineRef.current = null;
    };

    const onVisChange = () => {
      if (document.visibilityState === "hidden") {
        engine.resetCapture();
        stopRecorder("discard");
      }
    };
    document.addEventListener("visibilitychange", onVisChange);

    void (async () => {
      try {
        const mime = detectSupportedMime();
        if (mime === null) throw new VoiceMediaError("unsupported");
        mimeRef.current = mime;
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            channelCount: 1,
          },
        });
        if (cancelled) {
          stream.getTracks().forEach((t) => t.stop());
          return;
        }
        streamRef.current = stream;

        const Ctor =
          window.AudioContext ||
          (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
        if (!Ctor) throw new VoiceMediaError("unsupported");
        audioCtx = new Ctor();
        if (audioCtx.state === "suspended" && typeof audioCtx.resume === "function") {
          await audioCtx.resume().catch(() => {});
        }
        if (cancelled) {
          void audioCtx.close().catch(() => {});
          return;
        }
        const source = audioCtx.createMediaStreamSource(stream);
        const analyser = audioCtx.createAnalyser();
        analyser.fftSize = 512;
        analyser.smoothingTimeConstant = 0.55;
        source.connect(analyser);

        const sampleBuf = new Float32Array(analyser.fftSize);
        setMicReady(true);
        setVadState("monitoring");

        let tickCount = 0;
        let wasSuspended = false;
        pollTimer = setInterval(() => {
          if (cancelled || mutedRef.current || document.visibilityState === "hidden") return;
          if (suspendedRef.current) {
            if (engine.isCapturing() || activeRecorderRef.current) {
              engine.resetCapture();
              stopRecorder("discard");
            }
            if (!wasSuspended) {
              wasSuspended = true;
              setLevel(0);
              setBars(IDLE_BARS);
              setHangoverProgress(0);
              setVadState("monitoring");
            }
            return;
          }
          wasSuspended = false;
          analyser.getFloatTimeDomainData(sampleBuf);
          const rms = computeTimeDomainRms(sampleBuf);
          const playbackNow = playbackRef.current;
          const res = engine.feedFrame(rms, performance.now(), playbackNow);

          if (playbackNow && !engine.isCapturing() && activeRecorderRef.current) {
            stopRecorder("discard");
          }

          if (res.action.type === "start_capture") {
            startRecorderOnWarmStream();
            callbacksRef.current.onSpeechStart?.();
          } else if (res.action.type === "barge_in") {
            // Synchronously clear playbackRef before next 40ms tick outpaces React commit
            playbackRef.current = false;
            callbacksRef.current.onBargeIn?.();
            startRecorderOnWarmStream();
          } else if (res.action.type === "commit_utterance") {
            stopRecorder("commit", res.action.speechMs);
          } else if (res.action.type === "discard_noise") {
            stopRecorder("discard");
          }

          tickCount += 1;
          if (tickCount % 2 === 0 || res.action.type !== "none") {
            setLevel(res.normalizedLevel);
            setHangoverProgress(res.hangoverProgress);
            setBars(
              res.state === "speech" || res.state === "onset" || res.state === "barge_in"
                ? computeVisualBars(sampleBuf, rms)
                : IDLE_BARS,
            );
            setVadState(
              res.state === "barge_in"
                ? "barge_in"
                : res.state === "speech" || res.state === "onset"
                  ? "speech"
                  : res.state === "hangover"
                    ? "hangover"
                    : "monitoring",
            );
          }
        }, 40);
      } catch (err) {
        if (cancelled) return;
        const name = err instanceof Error ? err.name : "";
        const denied = name === "NotAllowedError" || name === "PermissionDeniedError";
        setMicReady(false);
        setVadState("error");
        callbacksRef.current.onError?.(
          err instanceof VoiceMediaError
            ? err
            : new VoiceMediaError(denied ? "denied" : "capture"),
        );
      }
    })();

    return () => {
      document.removeEventListener("visibilitychange", onVisChange);
      cleanup();
    };
  }, [enabled, muted, startRecorderOnWarmStream, stopRecorder, supported]);

  return {
    supported,
    vadState,
    micReady,
    level,
    bars,
    hangoverProgress,
    flushNow,
    discardCurrent,
  };
}
