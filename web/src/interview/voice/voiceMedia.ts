import {
  api,
  openSpeechAudioStream,
  synthesizeSpeechAudio,
  type AsrTranscribeResult,
  type SpeechAudioStreamHandle,
} from "../../api/client";

const messages = {
  unsupported: [
    "当前浏览器不支持录音，请改用文字。",
    "Recording is unavailable. Type your answer instead.",
  ],
  denied: [
    "麦克风权限被拒绝，可改用文字或在浏览器中允许访问。",
    "Microphone access denied. Type or allow access in your browser.",
  ],
  capture: [
    "录音中断，请重新录音或改用文字。",
    "Recording failed. Record again or type your answer.",
  ],
  empty: [
    "没有识别到语音，请重新录音或改用文字。",
    "No speech detected. Record again or type your answer.",
  ],
  too_short: [
    "有效语音过短，已忽略，请继续开口说话。",
    "Speech was too brief and ignored. Try speaking again.",
  ],
  oversize: ["录音超过 5 MB，请缩短后重录。", "Recording exceeds 5 MB. Try a shorter answer."],
  blocked: ["浏览器阻止了播放，请点按重播。", "Playback blocked. Tap to replay."],
  playback: ["播放中断，可重播或阅读字幕。", "Playback interrupted. Replay or read the subtitles."],
  timeout: ["语音请求超时，请重试。", "Audio request timed out. Try again."],
};

export class VoiceMediaError extends Error {
  constructor(readonly code: keyof typeof messages) {
    super(messages[code][0]);
    this.name = "VoiceMediaError";
  }
}

export function voiceErrorMessage(error: unknown, english = false): string {
  if (error instanceof VoiceMediaError) return messages[error.code][english ? 1 : 0];
  const { code, status } = (error ?? {}) as { code?: string; status?: number };
  if (code === "ASR_UNCONFIGURED")
    return english ? "Transcription is not configured." : "尚未配置语音转写，可改用文字。";
  if (code === "TTS_UNCONFIGURED")
    return english ? "Read-aloud is not configured." : "尚未配置语音播报，可阅读字幕。";
  if (code === "ASR_AUTH_FAILED" || code === "TTS_AUTH_FAILED")
    return english ? "Audio provider rejected the credentials." : "语音服务授权失败，请检查凭据。";
  if (code === "ASR_AUDIO_TOO_SHORT") return messages.too_short[english ? 1 : 0];
  if (code === "ASR_TIMEOUT" || code === "TTS_TIMEOUT" || status === 504)
    return messages.timeout[english ? 1 : 0];
  if (code === "ASR_INSUFFICIENT_BALANCE")
    return english
      ? "ASR balance is exhausted. Top up or switch to the free SenseVoiceSmall model in Settings."
      : "语音识别余额不足，请充值或在设置页切换免费模型 FunAudioLLM/SenseVoiceSmall。";
  if (code === "SPEND_FUSE_TRIPPED" || status === 402)
    return english ? "Audio budget exhausted." : "语音服务额度已用完，可继续用文字。";
  if (status === 429)
    return english ? "Too many requests. Try again later." : "语音请求过于频繁，请稍后重试。";
  if (status === 413) return messages.oversize[english ? 1 : 0];
  return english
    ? "Audio service unavailable. Try again or use text."
    : "语音服务暂不可用，请重试或改用文字。";
}

// A caller may abandon a request before the browser or provider settles it.
async function withDeadline<T>(
  signal: AbortSignal | undefined,
  ms: number,
  run: (signal: AbortSignal) => Promise<T>,
): Promise<T> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) throw new DOMException("Cancelled", "AbortError");
  signal?.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(() => controller.abort(new VoiceMediaError("timeout")), ms);
  try {
    const cancelled = new Promise<never>((_, reject) => {
      controller.signal.addEventListener("abort", () => reject(controller.signal.reason), {
        once: true,
      });
    });
    return await Promise.race([cancelled, run(controller.signal)]);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
  }
}

export async function transcribeClip(
  file: File,
  signal?: AbortSignal,
  english = false,
  opts?: { speechMs?: number },
): Promise<AsrTranscribeResult> {
  const form = new FormData();
  form.append("file", file);
  form.append("language", english ? "en" : "zh");
  if (typeof opts?.speechMs === "number" && Number.isFinite(opts.speechMs) && opts.speechMs >= 0) {
    form.append("speech_ms", String(Math.round(opts.speechMs)));
  }
  const result = await withDeadline(signal, 45_000, (s) =>
    api.upload<AsrTranscribeResult>("/audio/transcribe", form, s),
  );
  const text = result.transcript?.trim() || result.text?.trim();
  if (!text) throw new VoiceMediaError("empty");
  return { ...result, text };
}

export function speakText(text: string, signal?: AbortSignal): Promise<Blob> {
  return withDeadline(signal, 65_000, (s) => synthesizeSpeechAudio({ text, stream: true }, s));
}

export function speakTextStream(text: string, signal?: AbortSignal): Promise<SpeechAudioStreamHandle> {
  return withDeadline(signal, 65_000, (s) =>
    openSpeechAudioStream({ text, stream: true, response_format: "pcm" }, s),
  );
}

const mimeTypes = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];

function supportedMime(): string {
  if (!globalThis.navigator?.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
    throw new VoiceMediaError("unsupported");
  }
  if (typeof MediaRecorder.isTypeSupported !== "function") return "";
  for (const type of mimeTypes) {
    try {
      if (MediaRecorder.isTypeSupported(type)) return type;
    } catch {
      // Older WebKit versions can throw on an unknown codec.
    }
  }
  throw new VoiceMediaError("unsupported");
}

function stopTracks(stream?: MediaStream) {
  stream?.getTracks().forEach((track) => track.stop());
}

export class VoiceRecorder {
  private active?: { cancel: () => void; stop: () => void };

  cancel() {
    this.active?.cancel();
  }

  stop() {
    this.active?.stop();
  }

  async start(
    onClip: (clip: File) => void,
    onError: (error: VoiceMediaError) => void,
    maxSeconds = 180,
    audioOptions?: { audioBitsPerSecond?: number; hardMaxSeconds?: number },
  ): Promise<boolean> {
    if (this.active) return false;
    const controller = new AbortController();
    let stream: MediaStream | undefined;
    let media: MediaRecorder | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const releaseMic = () => {
      stopTracks(stream);
      stream = undefined;
    };
    const cancel = () => {
      if (controller.signal.aborted) return;
      this.active = undefined;
      controller.abort();
      clearTimeout(timer);
      if (media) {
        media.ondataavailable = media.onstop = media.onerror = null;
        if (media.state !== "inactive") {
          try {
            media.stop();
          } catch {
            /* Release tracks even if the encoder has already stopped. */
          }
        }
      }
      releaseMic();
    };
    const fail = (error: VoiceMediaError) => {
      if (controller.signal.aborted) return;
      cancel();
      onError(error);
    };
    this.active = { cancel, stop: cancel };
    try {
      const mime = supportedMime();
      await withDeadline(controller.signal, 30_000, async (signal) => {
        const input = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            channelCount: 1,
          },
        });
        if (signal.aborted || controller.signal.aborted) stopTracks(input);
        else stream = input;
      });
      if (!stream || controller.signal.aborted) return false;
      const options = mime ? { mimeType: mime } : {};
      const bps = audioOptions?.audioBitsPerSecond ?? 24_000;
      try {
        media = new MediaRecorder(stream, { ...options, audioBitsPerSecond: bps });
      } catch {
        media = new MediaRecorder(stream, options);
      }
      const recorder = media;
      const chunks: Blob[] = [];
      let bytes = 0;
      let finishing = false;
      recorder.ondataavailable = ({ data }) => {
        bytes += data.size;
        if (bytes > 5 * 1024 * 1024) return fail(new VoiceMediaError("oversize"));
        if (data.size) chunks.push(data);
      };
      recorder.onerror = () => fail(new VoiceMediaError("capture"));
      recorder.onstop = () => {
        if (controller.signal.aborted) return;
        if (!finishing) return fail(new VoiceMediaError("capture"));
        if (!bytes) return fail(new VoiceMediaError("empty"));
        const type = recorder.mimeType || chunks[0].type || mime;
        const base = type.split(";")[0].trim().toLowerCase();
        const ext =
          base === "audio/mp4"
            ? "m4a"
            : base === "audio/webm"
              ? "webm"
              : base === "audio/ogg"
                ? "ogg"
                : "";
        if (!ext) return fail(new VoiceMediaError("unsupported"));
        cancel();
        onClip(new File(chunks, "answer." + ext, { type }));
      };
      const stop = () => {
        if (finishing || controller.signal.aborted) return;
        finishing = true;
        clearTimeout(timer);
        timer = setTimeout(() => fail(new VoiceMediaError("capture")), 5_000);
        try {
          recorder.stop();
          releaseMic();
        } catch {
          fail(new VoiceMediaError("capture"));
        }
      };
      this.active = { stop, cancel };
      const hardCap = Math.min(300, Math.max(180, audioOptions?.hardMaxSeconds ?? 180));
      recorder.start(250);
      timer = setTimeout(stop, 1000 * Math.min(hardCap, Math.max(1, maxSeconds)));
      return true;
    } catch (error) {
      const name = error instanceof Error ? error.name : "";
      const denied = name === "NotAllowedError" || name === "PermissionDeniedError";
      fail(
        error instanceof VoiceMediaError
          ? error
          : new VoiceMediaError(denied ? "denied" : "capture"),
      );
      return false;
    }
  }
}

// Ten milliseconds of silent PCM, played synchronously inside the user's tap.
const silence =
  "data:audio/wav;base64,UklGRsQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0Ya" + "A".repeat(218);

export class VoicePlayer {
  private audio?: HTMLAudioElement;
  private pending?: { request: AbortController; key?: string; result: Promise<boolean> };
  private url?: string;
  private cached?: { key: string; blob: Blob };
  private watchdog?: ReturnType<typeof setInterval>;

  private element() {
    if (typeof Audio === "undefined") throw new VoiceMediaError("playback");
    return (this.audio ??= new Audio());
  }

  async unlock(): Promise<boolean> {
    if (this.pending) return false;
    try {
      const audio = this.element();
      audio.src = silence;
      await audio.play();
      return true;
    } catch {
      return false;
    }
  }

  stop() {
    this.pending?.request.abort();
    this.pending = undefined;
    clearInterval(this.watchdog);
    this.watchdog = undefined;
    if (this.audio) {
      this.audio.onended = this.audio.onerror = this.audio.onpause = null;
      this.audio.pause();
      this.audio.removeAttribute("src");
      this.audio.load();
    }
    if (this.url) URL.revokeObjectURL(this.url);
    this.url = undefined;
  }

  play(load: (signal: AbortSignal) => Promise<Blob>, key?: string): Promise<boolean> {
    if (key && this.pending?.key === key) return this.pending.result;
    this.stop();
    const request = new AbortController();
    const result = this.playRequest(request, load, key).finally(() => {
      if (this.pending?.request === request) this.stop();
    });
    this.pending = { request, key, result };
    return result;
  }

  private async playRequest(
    request: AbortController,
    load: (signal: AbortSignal) => Promise<Blob>,
    key?: string,
  ): Promise<boolean> {
    try {
      const audio = this.element();
      if (!key || key !== this.cached?.key) this.cached = undefined;
      const blob = this.cached?.blob ?? (await withDeadline(request.signal, 70_000, load));
      if (request.signal.aborted) return false;
      if (!blob.size) throw new VoiceMediaError("playback");
      if (key) this.cached = { key, blob };
      this.url = URL.createObjectURL(blob);
      audio.src = this.url;
      return await withDeadline(
        request.signal,
        300_000,
        () =>
          new Promise<boolean>((resolve, reject) => {
            // Some devices acknowledge play() but never advance or report an error.
            let lastTime = audio.currentTime;
            this.watchdog = setInterval(() => {
              if (audio.currentTime === lastTime) reject(new VoiceMediaError("playback"));
              lastTime = audio.currentTime;
            }, 15_000);
            audio.onended = () => resolve(true);
            audio.onerror = () => reject(new VoiceMediaError("playback"));
            audio.onpause = () => {
              if (audio.paused && !audio.ended) reject(new VoiceMediaError("playback"));
            };
            audio
              .play()
              .catch((error) =>
                reject(
                  new VoiceMediaError(error?.name === "NotAllowedError" ? "blocked" : "playback"),
                ),
              );
          }),
      );
    } catch (error) {
      if (request.signal.aborted) return false;
      throw error;
    }
  }
}
