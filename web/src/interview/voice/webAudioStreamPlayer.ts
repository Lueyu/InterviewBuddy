/**
 * True-streaming raw PCM16LE Web Audio API playback engine.
 *
 * Eliminates the two classic causes of choppy browser TTS:
 * 1. Fake streaming (`res.blob()`) + `HTMLAudioElement` `src` swapping between sentences.
 * 2. Model-emitted awkward dead-air pauses at periods and trailing EOS silence padding.
 *
 * Runs 100% client-side on the hardware `AudioContext` clock (zero server CPU/FFmpeg load).
 */

export const DEFAULT_PCM_SAMPLE_RATE = 24_000;
const SILENCE_ABS_THRESHOLD = 0.004; // ~ -48 dBFS
const DEFAULT_MAX_INTERNAL_PAUSE_MS = 420;
const DEFAULT_MAX_LEADING_SILENCE_MS = 14;
const DEFAULT_MAX_TRAILING_SILENCE_MS = 210;
const RESUME_RAMP_MS = 8;
const EDGE_FADE_MS = 5;
const PRE_ROLL_SECONDS = 0.055;
const CONTINUE_MARGIN_SECONDS = 0.015;
const FIRST_CHUNK_SECONDS = 0.05;
const STEADY_CHUNK_SECONDS = 0.12;
const STREAM_IDLE_TIMEOUT_MS = 20_000;
const RESUME_UNLOCK_TIMEOUT_MS = 1_500;

/**
 * Verify that the current runtime provides real Web Audio PCM buffer scheduling
 * (real browsers return true; lightweight Node mocks without Float32 channel data return false).
 */
export function supportsWebAudioPcm(ctx: AudioContext | null | undefined): boolean {
  if (!ctx) return false;
  if (typeof ctx.currentTime !== "number" || !Number.isFinite(ctx.currentTime)) return false;
  if (typeof ctx.createBuffer !== "function" || typeof ctx.createBufferSource !== "function") {
    return false;
  }
  try {
    const probe = ctx.createBuffer(1, 1, DEFAULT_PCM_SAMPLE_RATE);
    if (!probe || typeof probe.getChannelData !== "function") return false;
    const ch = probe.getChannelData(0);
    if (!(ch instanceof Float32Array) || ch.length < 1) return false;
    const src = ctx.createBufferSource();
    return Boolean(src && typeof src.start === "function" && typeof src.connect === "function");
  } catch {
    return false;
  }
}

/**
 * Byte-aligned incremental 16-bit signed little-endian PCM -> Float32 decoder.
 * Handles arbitrary TCP/HTTP chunk splits (including odd byte boundaries).
 */
export class Pcm16StreamDecoder {
  private carry: number | null = null;

  push(bytes: Uint8Array): Float32Array {
    if (!bytes.byteLength) return new Float32Array(0);
    let combined = bytes;
    if (this.carry !== null) {
      combined = new Uint8Array(bytes.byteLength + 1);
      combined[0] = this.carry;
      combined.set(bytes, 1);
      this.carry = null;
    }
    const evenLength = combined.byteLength & ~1;
    if (evenLength < combined.byteLength) {
      this.carry = combined[combined.byteLength - 1];
    }
    const sampleCount = evenLength >> 1;
    if (sampleCount === 0) return new Float32Array(0);
    const out = new Float32Array(sampleCount);
    const view = new DataView(combined.buffer, combined.byteOffset, evenLength);
    for (let i = 0; i < sampleCount; i += 1) {
      out[i] = view.getInt16(i * 2, true) / 32768;
    }
    return out;
  }

  reset(): void {
    this.carry = null;
  }
}

export interface PcmSilenceDamperOptions {
  sampleRate?: number;
  maxInternalPauseMs?: number;
  maxLeadingSilenceMs?: number;
  maxTrailingSilenceMs?: number;
  silenceThreshold?: number;
}

/**
 * Causal real-time silence damper for streamed PCM audio:
 * - Trims dead leading silence before first syllable down to <= 14ms via O(1) ring buffer.
 * - Preserves natural comma/period breath (<= 420ms) untouched.
 * - Clamps abnormal dead-air stalls (> 420ms) with a smooth 8ms resume ramp (zero clicks).
 * - Applies a 5ms micro fade-out on finalization to avoid segment-boundary pops.
 */
export class PcmSilenceDamper {
  private readonly sampleRate: number;
  private readonly threshold: number;
  private readonly maxInternalPauseSamples: number;
  private readonly maxLeadingSilenceSamples: number;
  private readonly maxTrailingSilenceSamples: number;
  private readonly resumeRampSamples: number;
  readonly edgeFadeSamples: number;

  private hasSpeechStarted = false;
  private readonly leadingRing: Float32Array;
  private leadingHead = 0;
  private leadingCount = 0;
  private consecutiveSilent = 0;
  private suppressedSilence = false;
  private rampRemaining = 0;
  private rampTotal = 1;

  constructor(options: PcmSilenceDamperOptions = {}) {
    this.sampleRate = Math.max(8_000, options.sampleRate ?? DEFAULT_PCM_SAMPLE_RATE);
    this.threshold = options.silenceThreshold ?? SILENCE_ABS_THRESHOLD;
    this.maxInternalPauseSamples = Math.round(
      ((options.maxInternalPauseMs ?? DEFAULT_MAX_INTERNAL_PAUSE_MS) * this.sampleRate) / 1000,
    );
    this.maxLeadingSilenceSamples = Math.round(
      ((options.maxLeadingSilenceMs ?? DEFAULT_MAX_LEADING_SILENCE_MS) * this.sampleRate) / 1000,
    );
    this.maxTrailingSilenceSamples = Math.round(
      ((options.maxTrailingSilenceMs ?? DEFAULT_MAX_TRAILING_SILENCE_MS) * this.sampleRate) / 1000,
    );
    this.resumeRampSamples = Math.max(1, Math.round((RESUME_RAMP_MS * this.sampleRate) / 1000));
    this.edgeFadeSamples = Math.max(1, Math.round((EDGE_FADE_MS * this.sampleRate) / 1000));
    this.leadingRing = new Float32Array(Math.max(1, this.maxLeadingSilenceSamples));
  }

  process(samples: Float32Array): Float32Array {
    if (!samples.length) return samples;
    const out = new Float32Array(samples.length + this.maxLeadingSilenceSamples);
    let outLen = 0;

    for (let i = 0; i < samples.length; i += 1) {
      const s = samples[i];
      const isSilent = Math.abs(s) < this.threshold;

      if (!this.hasSpeechStarted) {
        if (isSilent) {
          if (this.maxLeadingSilenceSamples > 0) {
            this.leadingRing[this.leadingHead] = s;
            this.leadingHead = (this.leadingHead + 1) % this.maxLeadingSilenceSamples;
            if (this.leadingCount < this.maxLeadingSilenceSamples) {
              this.leadingCount += 1;
            }
          }
          continue;
        }
        this.hasSpeechStarted = true;
        if (this.leadingCount > 0 && this.maxLeadingSilenceSamples > 0) {
          const start =
            (this.leadingHead - this.leadingCount + this.maxLeadingSilenceSamples) %
            this.maxLeadingSilenceSamples;
          for (let k = 0; k < this.leadingCount; k += 1) {
            out[outLen++] = this.leadingRing[(start + k) % this.maxLeadingSilenceSamples];
          }
          this.leadingCount = 0;
          this.leadingHead = 0;
        }
        this.rampTotal = this.edgeFadeSamples;
        this.rampRemaining = this.edgeFadeSamples;
      }

      if (isSilent) {
        this.consecutiveSilent += 1;
        if (this.consecutiveSilent <= this.maxInternalPauseSamples) {
          out[outLen++] = s;
        } else {
          this.suppressedSilence = true;
        }
      } else {
        if (this.suppressedSilence) {
          this.suppressedSilence = false;
          this.rampTotal = this.resumeRampSamples;
          this.rampRemaining = this.resumeRampSamples;
        }
        this.consecutiveSilent = 0;
        if (this.rampRemaining > 0) {
          const step = this.rampTotal - this.rampRemaining + 1;
          const gain = Math.min(1, step / this.rampTotal);
          this.rampRemaining -= 1;
          out[outLen++] = s * gain;
        } else {
          out[outLen++] = s;
        }
      }
    }

    return outLen > 0 ? out.subarray(0, outLen).slice() : new Float32Array(0);
  }

  /**
   * Trim excess trailing silence from the final tail chunk and apply a 5ms fade-out.
   */
  polishFinalChunk(samples: Float32Array): Float32Array {
    if (!samples.length) return samples;
    let lastLoud = samples.length - 1;
    while (lastLoud >= 0 && Math.abs(samples[lastLoud]) < this.threshold) {
      lastLoud -= 1;
    }
    if (lastLoud < 0) {
      return new Float32Array(0);
    }
    const keepEnd = Math.min(samples.length, lastLoud + 1 + this.maxTrailingSilenceSamples);
    const trimmed = keepEnd < samples.length ? samples.subarray(0, keepEnd).slice() : samples.slice();
    const fadeLen = Math.min(this.edgeFadeSamples, trimmed.length);
    for (let i = 0; i < fadeLen; i += 1) {
      const idx = trimmed.length - fadeLen + i;
      trimmed[idx] *= (fadeLen - i) / fadeLen;
    }
    return trimmed;
  }
}

/**
 * Buffers an active HTTP `ReadableStream<Uint8Array>` while simultaneously allowing
 * a consumer to read chunks incrementally (true streaming for segment 0, background
 * prefetch + instant replay for subsequent segments).
 */
export class PcmChunkQueue {
  readonly sampleRate: number;
  private readonly chunks: Uint8Array[] = [];
  private done = false;
  private error: unknown = null;
  private waiters: Array<() => void> = [];
  private firstChunkResolve?: (hasData: boolean) => void;
  private firstChunkReject?: (err: unknown) => void;
  readonly firstChunkReady: Promise<boolean>;

  constructor(
    stream: ReadableStream<Uint8Array>,
    sampleRate: number,
    signal: AbortSignal,
    idleTimeoutMs = STREAM_IDLE_TIMEOUT_MS,
    onIdleTimeout?: () => void,
  ) {
    this.sampleRate = sampleRate;
    this.firstChunkReady = new Promise<boolean>((resolve, reject) => {
      this.firstChunkResolve = resolve;
      this.firstChunkReject = reject;
    });
    // Prevent unhandled rejection when caller aborts before awaiting firstChunkReady.
    this.firstChunkReady.catch(() => {});
    void this.pump(stream, signal, idleTimeoutMs, onIdleTimeout);
  }

  private wakeWaiters(): void {
    const list = this.waiters;
    this.waiters = [];
    for (const fn of list) fn();
  }

  private settleFirst(ok: boolean, err?: unknown): void {
    if (!this.firstChunkResolve) return;
    const res = this.firstChunkResolve;
    const rej = this.firstChunkReject;
    this.firstChunkResolve = undefined;
    this.firstChunkReject = undefined;
    if (err !== undefined) rej?.(err);
    else res(ok);
  }

  private async pump(
    stream: ReadableStream<Uint8Array>,
    signal: AbortSignal,
    idleTimeoutMs: number,
    onIdleTimeout?: () => void,
  ): Promise<void> {
    const reader = stream.getReader();
    const onAbort = () => {
      void reader.cancel().catch(() => {});
    };
    signal.addEventListener("abort", onAbort, { once: true });

    try {
      while (!signal.aborted) {
        let idleTimer: ReturnType<typeof setTimeout> | undefined;
        let timedOut = false;
        const readPromise = reader.read();
        // Attach a no-op rejection handler so abandoning readPromise on timeout never causes unhandledRejection.
        readPromise.catch(() => {});
        let result: ReadableStreamReadResult<Uint8Array>;
        try {
          result = await (idleTimeoutMs > 0
            ? Promise.race([
                readPromise,
                new Promise<never>((_, reject) => {
                  idleTimer = setTimeout(() => {
                    timedOut = true;
                    reject(new Error("TTS_STREAM_IDLE_TIMEOUT"));
                  }, idleTimeoutMs);
                }),
              ])
            : readPromise);
        } finally {
          if (idleTimer !== undefined) clearTimeout(idleTimer);
        }
        if (timedOut) break;
        if (result.done) break;
        if (result.value && result.value.byteLength > 0) {
          this.chunks.push(result.value);
          this.settleFirst(true);
          this.wakeWaiters();
        }
      }
      if (signal.aborted) {
        const abortErr = new DOMException("Aborted", "AbortError");
        this.error = abortErr;
        this.settleFirst(false, abortErr);
      } else {
        this.done = true;
        this.settleFirst(this.chunks.length > 0);
      }
    } catch (err) {
      this.error = err;
      this.settleFirst(false, err);
      void reader.cancel().catch(() => {});
      if (err instanceof Error && err.message === "TTS_STREAM_IDLE_TIMEOUT") {
        try {
          onIdleTimeout?.();
        } catch {
          /* ignore */
        }
      }
    } finally {
      signal.removeEventListener("abort", onAbort);
      try {
        reader.releaseLock();
      } catch {
        /* ignore */
      }
      this.done = true;
      this.wakeWaiters();
    }
  }

  async *iterate(signal?: AbortSignal): AsyncGenerator<Uint8Array, void, void> {
    let cursor = 0;
    while (true) {
      if (signal?.aborted) return;
      if (cursor < this.chunks.length) {
        yield this.chunks[cursor];
        cursor += 1;
        continue;
      }
      if (this.error) throw this.error;
      if (this.done) return;
      await new Promise<void>((resolve) => {
        const onAbort = () => resolve();
        if (signal) {
          if (signal.aborted) {
            resolve();
            return;
          }
          signal.addEventListener("abort", onAbort, { once: true });
        }
        this.waiters.push(() => {
          signal?.removeEventListener("abort", onAbort);
          resolve();
        });
      });
    }
  }
}

export interface PlayPcmStreamOptions {
  sampleRate?: number;
  signal?: AbortSignal;
  onFirstAudio?: () => void;
  maxInternalPauseMs?: number;
  resumeTimeoutMs?: number;
}

/**
 * Hardware-clock Web Audio PCM stream player with pre-roll jitter buffering,
 * silence clamping, seamless multi-segment scheduling, pause/resume, and <1ms barge-in.
 */
export class WebAudioStreamPlayer {
  private ctx: AudioContext | null = null;
  private nextStartTime = 0;
  private playEpoch = 0;
  private paused = false;
  private readonly activeSources = new Set<AudioBufferSourceNode>();
  private readonly endWaiters = new Set<() => void>();

  setContext(ctx: AudioContext | null): void {
    this.ctx = ctx;
  }

  getContext(): AudioContext | null {
    return this.ctx;
  }

  ensureContext(): AudioContext | null {
    if (this.ctx) return this.ctx;
    if (typeof window === "undefined") return null;
    const Ctor =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return null;
    try {
      this.ctx = new Ctor();
      return this.ctx;
    } catch {
      return null;
    }
  }

  /**
   * Synchronously create, resume, and tick the AudioContext inside a user tap/click gesture
   * so iOS Safari and Chromium allow subsequent async PCM streaming without autoplay hang.
   */
  unlock(): boolean {
    const ctx = this.ensureContext();
    if (!ctx) return false;
    try {
      if (ctx.state === "suspended" && typeof ctx.resume === "function") {
        void ctx.resume().catch(() => {});
      }
      if (typeof ctx.createBuffer === "function" && typeof ctx.createBufferSource === "function") {
        const buf = ctx.createBuffer(1, 1, 22050);
        const src = ctx.createBufferSource();
        src.buffer = buf;
        src.connect(ctx.destination);
        src.start(0);
      }
      return true;
    } catch {
      return false;
    }
  }

  isSupported(): boolean {
    return supportsWebAudioPcm(this.ctx ?? this.ensureContext());
  }

  pause(): void {
    this.paused = true;
    if (this.ctx && typeof this.ctx.suspend === "function" && this.ctx.state === "running") {
      void this.ctx.suspend().catch(() => {});
    }
  }

  async resume(): Promise<void> {
    this.paused = false;
    if (this.ctx && typeof this.ctx.resume === "function" && this.ctx.state === "suspended") {
      await this.ctx.resume().catch(() => {});
    }
  }

  stop(): void {
    this.playEpoch += 1;
    this.paused = false;
    for (const src of this.activeSources) {
      try {
        src.onended = null;
        src.stop();
      } catch {
        /* already stopped */
      }
      try {
        src.disconnect();
      } catch {
        /* ignore */
      }
    }
    this.activeSources.clear();
    this.nextStartTime = 0;
    const waiters = [...this.endWaiters];
    this.endWaiters.clear();
    for (const wake of waiters) wake();
  }

  destroy(): void {
    this.stop();
    const ctx = this.ctx;
    this.ctx = null;
    if (ctx && typeof ctx.close === "function") {
      try {
        void ctx.close().catch(() => {});
      } catch {
        /* ignore */
      }
    }
  }

  private async resumeWithGuard(
    ctx: AudioContext,
    myEpoch: number,
    signal: AbortSignal | undefined,
    timeoutMs: number,
  ): Promise<boolean> {
    if (signal?.aborted) return false;
    if (this.paused || ctx.state !== "suspended" || typeof ctx.resume !== "function") {
      return true;
    }
    let timer: ReturnType<typeof setTimeout> | undefined;
    let settled = false;
    const resumePromise = ctx.resume();
    resumePromise.catch(() => {});

    try {
      await new Promise<void>((resolve, reject) => {
        const finishOk = () => {
          if (settled) return;
          settled = true;
          cleanup();
          resolve();
        };
        const finishErr = (err: unknown) => {
          if (settled) return;
          settled = true;
          cleanup();
          reject(err);
        };
        const onStopOrAbort = () => finishOk();
        const cleanup = () => {
          if (timer !== undefined) clearTimeout(timer);
          this.endWaiters.delete(onStopOrAbort);
          signal?.removeEventListener("abort", onStopOrAbort);
        };
        this.endWaiters.add(onStopOrAbort);
        signal?.addEventListener("abort", onStopOrAbort, { once: true });
        timer = setTimeout(() => finishErr(new Error("AUDIO_AUTOPLAY_BLOCKED")), timeoutMs);
        void resumePromise.then(finishOk, finishErr);
      });
    } catch (err) {
      if (myEpoch !== this.playEpoch || signal?.aborted) return false;
      throw err;
    }

    if (myEpoch !== this.playEpoch || signal?.aborted) return false;
    if (this.paused && (ctx.state as AudioContextState) === "running" && typeof ctx.suspend === "function") {
      void ctx.suspend().catch(() => {});
    }
    return true;
  }

  private scheduleBuffer(
    ctx: AudioContext,
    samples: Float32Array,
    sampleRate: number,
  ): AudioBufferSourceNode | null {
    if (!samples.length) return null;
    const buffer = ctx.createBuffer(1, samples.length, sampleRate);
    buffer.getChannelData(0).set(samples);
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);

    const now = ctx.currentTime;
    let startAt = this.nextStartTime;
    if (startAt < now + CONTINUE_MARGIN_SECONDS) {
      startAt = now + (this.activeSources.size === 0 ? PRE_ROLL_SECONDS : CONTINUE_MARGIN_SECONDS);
    }
    this.activeSources.add(source);
    source.onended = () => {
      this.activeSources.delete(source);
    };
    source.start(startAt);
    this.nextStartTime = startAt + buffer.duration;
    return source;
  }

  async playStream(
    chunks: AsyncIterable<Uint8Array>,
    options: PlayPcmStreamOptions = {},
  ): Promise<boolean> {
    const ctx = this.ctx ?? this.ensureContext();
    if (!ctx || !supportsWebAudioPcm(ctx)) {
      throw new Error("WEBAUDIO_PCM_UNSUPPORTED");
    }
    const myEpoch = this.playEpoch;
    const resumeTimeoutMs = options.resumeTimeoutMs ?? RESUME_UNLOCK_TIMEOUT_MS;
    const resumed = await this.resumeWithGuard(ctx, myEpoch, options.signal, resumeTimeoutMs);
    if (!resumed || myEpoch !== this.playEpoch || options.signal?.aborted) return false;

    const sampleRate = Math.max(8_000, options.sampleRate ?? DEFAULT_PCM_SAMPLE_RATE);
    const decoder = new Pcm16StreamDecoder();
    const damper = new PcmSilenceDamper({
      sampleRate,
      maxInternalPauseMs: options.maxInternalPauseMs,
    });
    const firstThreshold = Math.round(sampleRate * FIRST_CHUNK_SECONDS);
    const steadyThreshold = Math.round(sampleRate * STEADY_CHUNK_SECONDS);
    const tailHoldback = damper.edgeFadeSamples;

    let pendingChunks: Float32Array[] = [];
    let pendingLength = 0;
    let hasScheduledAny = false;
    let lastSource: AudioBufferSourceNode | null = null;

    const drainPending = (isFinal: boolean): AudioBufferSourceNode | null => {
      if (!pendingLength) return null;
      const merged = new Float32Array(pendingLength);
      let offset = 0;
      for (const part of pendingChunks) {
        merged.set(part, offset);
        offset += part.length;
      }
      if (!isFinal && merged.length > tailHoldback) {
        const emitLen = merged.length - tailHoldback;
        const toEmit = merged.subarray(0, emitLen).slice();
        const heldTail = merged.subarray(emitLen).slice();
        pendingChunks = [heldTail];
        pendingLength = heldTail.length;
        const node = this.scheduleBuffer(ctx, toEmit, sampleRate);
        if (node && !hasScheduledAny) {
          hasScheduledAny = true;
          options.onFirstAudio?.();
        }
        return node;
      }
      pendingChunks = [];
      pendingLength = 0;
      const payload = isFinal ? damper.polishFinalChunk(merged) : merged;
      if (!payload.length) return null;
      const node = this.scheduleBuffer(ctx, payload, sampleRate);
      if (node && !hasScheduledAny) {
        hasScheduledAny = true;
        options.onFirstAudio?.();
      }
      return node;
    };

    for await (const rawBytes of chunks) {
      if (myEpoch !== this.playEpoch || options.signal?.aborted) return false;
      const decoded = decoder.push(rawBytes);
      if (!decoded.length) continue;
      const damped = damper.process(decoded);
      if (!damped.length) continue;
      pendingChunks.push(damped);
      pendingLength += damped.length;

      const target = (hasScheduledAny ? steadyThreshold : firstThreshold) + tailHoldback;
      if (pendingLength >= target) {
        const node = drainPending(false);
        if (node) lastSource = node;
      }
    }

    if (myEpoch !== this.playEpoch || options.signal?.aborted) return false;
    const finalScheduled = drainPending(true);
    if (finalScheduled) lastSource = finalScheduled;

    if (!lastSource) return true;
    const finalNode: AudioBufferSourceNode = lastSource;
    if (!this.activeSources.has(finalNode)) return true;

    await new Promise<void>((resolve) => {
      const done = () => {
        this.endWaiters.delete(done);
        options.signal?.removeEventListener("abort", done);
        resolve();
      };
      this.endWaiters.add(done);
      options.signal?.addEventListener("abort", done, { once: true });
      const prevOnEnded = finalNode.onended;
      finalNode.onended = (ev: Event) => {
        prevOnEnded?.call(finalNode, ev);
        done();
      };
    });

    return myEpoch === this.playEpoch && !options.signal?.aborted;
  }
}
