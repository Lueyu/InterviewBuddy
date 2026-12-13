import { useCallback, useEffect, useRef, useState } from "react";
import {
  getWorkspace,
  type AsrHotwordCorrection,
  type AsrTranscribeResult,
} from "../../api/client";
import { useSpeechRecognition } from "../../lib/speech";
import { transcribeClip, VoiceMediaError, VoiceRecorder, voiceErrorMessage } from "./voiceMedia";

type Phase = "idle" | "requesting" | "recording" | "cancelling" | "transcribing" | "error";

interface VoiceTranscriptMeta {
  provider: string;
  model?: string;
  rawTranscript?: string;
  corrections?: AsrHotwordCorrection[];
}

interface VoiceRecorderOptions {
  maxSeconds?: number;
  onTranscript: (text: string, meta?: VoiceTranscriptMeta) => void;
  english?: boolean;
}

export function useVoiceRecorder({
  maxSeconds = 60,
  onTranscript,
  english = false,
}: VoiceRecorderOptions) {
  const limit = Math.max(5, Math.min(180, Math.floor(maxSeconds)));
  const [recorder] = useState(() => new VoiceRecorder());
  const [phase, setPhase] = useState<Phase>("idle");
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [needsAsrConfig, setNeedsAsrConfig] = useState(false);
  const [retryClip, setRetryClip] = useState<File | null>(null);
  const request = useRef<AbortController | null>(null);
  const cancelling = useRef(false);
  const acceptingSpeech = useRef(false);
  const onTranscriptRef = useRef(onTranscript);
  onTranscriptRef.current = onTranscript;

  // Browser dictation has a different privacy boundary. Only start it on explicit selection.
  const speech = useSpeechRecognition((delta) => {
    if (acceptingSpeech.current && delta.trim()) {
      onTranscriptRef.current(delta.trim(), { provider: "browser_web_speech" });
    }
  });
  const stopSpeech = speech.stop;
  useEffect(() => {
    if (acceptingSpeech.current && speech.error) setError(speech.error);
  }, [speech.error]);
  const clearFeedback = useCallback(() => {
    setError(null);
    setNeedsAsrConfig(false);
    setRetryClip(null);
    setPhase((current) => (current === "error" ? "idle" : current));
  }, []);

  const cancelRecording = useCallback(() => {
    recorder.cancel();
    request.current?.abort();
    request.current = null;
    if (acceptingSpeech.current) {
      acceptingSpeech.current = false;
      stopSpeech();
    }
    clearFeedback();
    setPhase("idle");
  }, [recorder, stopSpeech, clearFeedback]);

  useEffect(() => {
    return () => {
      acceptingSpeech.current = false;
      recorder.cancel();
      request.current?.abort();
    };
  }, [recorder]);

  const recording = phase === "recording" || phase === "cancelling";
  useEffect(() => {
    if (!recording) return;
    const started = Date.now();
    const timer = setInterval(
      () => setElapsedSeconds(Math.floor((Date.now() - started) / 1000)),
      500,
    );
    return () => clearInterval(timer);
  }, [recording]);

  useEffect(() => {
    if (
      (!recording && phase !== "requesting" && !speech.listening) ||
      !globalThis.document?.addEventListener
    )
      return;
    const onHidden = () => {
      if (document.visibilityState === "hidden") cancelRecording();
    };
    document.addEventListener("visibilitychange", onHidden);
    return () => document.removeEventListener("visibilitychange", onHidden);
  }, [recording, phase, speech.listening, cancelRecording]);

  const upload = useCallback(
    async (clip: File) => {
      if (cancelling.current || getWorkspace() === "demo") return cancelRecording();
      if (request.current) return;
      const controller = new AbortController();
      request.current = controller;
      clearFeedback();
      setPhase("transcribing");
      let result: AsrTranscribeResult;
      try {
        result = await transcribeClip(clip, controller.signal, english);
      } catch (err) {
        if (controller.signal.aborted) return;
        const code = (err as { code?: string })?.code;
        if (code === "ASR_UNCONFIGURED") setNeedsAsrConfig(true);
        else if (
          code !== "empty" &&
          code !== "ASR_AUDIO_TOO_LARGE" &&
          code !== "ASR_UNSUPPORTED_FORMAT"
        ) {
          setRetryClip(clip);
        }
        setError(voiceErrorMessage(err, english));
        setPhase("error");
        return;
      } finally {
        if (request.current === controller) request.current = null;
      }
      if (controller.signal.aborted) return;
      setPhase("idle");
      onTranscriptRef.current(result.text, {
        provider: result.provider,
        model: result.model,
        rawTranscript: result.raw_transcript ?? result.text,
        corrections: result.corrections ?? [],
      });
    },
    [english, clearFeedback, cancelRecording],
  );

  const startRecording = useCallback(async () => {
    if (
      getWorkspace() === "demo" ||
      request.current ||
      speech.listening ||
      (phase !== "idle" && phase !== "error")
    )
      return;
    clearFeedback();
    cancelling.current = false;
    acceptingSpeech.current = false;
    setElapsedSeconds(0);
    setPhase("requesting");
    const started = await recorder.start(
      (file) => void upload(file),
      (err: VoiceMediaError) => {
        setError(voiceErrorMessage(err, english));
        setPhase("error");
      },
      limit,
    );
    if (started) setPhase((current) => (current === "requesting" ? "recording" : current));
  }, [recorder, phase, english, limit, upload, clearFeedback, speech.listening]);

  const stopAndTranscribe = useCallback(() => {
    if (phase === "requesting") {
      cancelRecording();
    } else if (phase === "recording") {
      setPhase("transcribing");
      recorder.stop();
    } else if (phase === "cancelling") {
      cancelRecording();
    }
  }, [recorder, phase, cancelRecording]);

  return {
    phase: speech.listening ? ("fallback_listening" as const) : phase,
    elapsedSeconds,
    maxSeconds: limit,
    error,
    needsAsrConfig,
    canUseBrowserFallback: speech.supported,
    browserInterim: speech.interim,
    startRecording,
    stopAndTranscribe,
    cancelRecording,
    clearFeedback,
    retryTranscription: retryClip ? () => void upload(retryClip) : null,
    setCancelling(next: boolean) {
      if (recording) {
        cancelling.current = next;
        setPhase(next ? "cancelling" : "recording");
      }
    },
    startBrowserFallback() {
      if (getWorkspace() === "demo") return;
      clearFeedback();
      acceptingSpeech.current = true;
      speech.start();
    },
    stopBrowserFallback: speech.stop,
  };
}
