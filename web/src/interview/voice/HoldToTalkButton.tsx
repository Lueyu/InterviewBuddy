import { useEffect, useLayoutEffect, useRef, type PointerEvent } from "react";
import { Link } from "react-router-dom";
import { Mic, Square, X } from "lucide-react";
import { useVoiceRecorder } from "./useVoiceRecorder";
import "./voice.css";
import "./voiceInput.css";

interface HoldToTalkButtonProps {
  onTranscript: (text: string) => void;
  onRecordingChange?: (active: boolean) => void;
  disabled?: boolean;
  english?: boolean;
  variant?: "bar" | "compact";
  enableHotkey?: boolean;
  testId?: string;
}

function formatMmSs(sec: number): string {
  return [Math.floor(sec / 60), sec % 60].map((n) => String(n).padStart(2, "0")).join(":");
}

export function HoldToTalkButton({
  onTranscript,
  onRecordingChange,
  disabled = false,
  english = false,
  variant = "bar",
  enableHotkey = false,
  testId = "voice-hold-to-talk",
}: HoldToTalkButtonProps) {
  const label = (zh: string, en: string) => (english ? en : zh);
  const unavailable = disabled;
  const recorder = useVoiceRecorder({ maxSeconds: 60, onTranscript, english });
  const {
    phase,
    retryTranscription,
    cancelRecording,
    clearFeedback,
    startRecording,
    stopAndTranscribe,
  } = recorder;
  const recording = phase === "recording" || phase === "cancelling";
  const browser = phase === "fallback_listening";
  const active = recording || browser || phase === "requesting";
  const busy = phase === "transcribing";
  const hotkey = useRef(false);
  const hold = useRef<{ time: number; y: number; cancel: boolean } | null>(null);
  const suppressClick = useRef(false);
  const toast = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const node = toast.current;
    const anchor = node?.parentElement;
    if (!node || !anchor) return;
    const place = () => {
      if (
        typeof window !== "undefined" &&
        typeof window.getComputedStyle === "function" &&
        window.getComputedStyle(node).position === "fixed"
      ) {
        node.style.bottom = "";
        node.style.top = "";
        node.style.left = "";
        return;
      }
      const rect = anchor.getBoundingClientRect();
      const below = rect.top < node.offsetHeight + 16;
      node.style.bottom = below ? "auto" : "calc(100% + 8px)";
      node.style.top = below ? "calc(100% + 8px)" : "auto";
      node.style.left = Math.max(8 - rect.left, rect.width - node.offsetWidth) + "px";
    };
    place();
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [recorder.error, recorder.needsAsrConfig]);

  useEffect(() => {
    if (unavailable) {
      hotkey.current = false;
      hold.current = null;
      cancelRecording();
    }
  }, [unavailable, cancelRecording]);

  useEffect(() => {
    if (!recorder.error || !globalThis.document?.addEventListener) return;
    const dismiss = (event: Event) => {
      if (!toast.current?.contains(event.target as Node)) clearFeedback();
    };
    // Retain a failed upload in memory until the user retries or explicitly discards it.
    if (retryTranscription) return;
    document.addEventListener("pointerdown", dismiss);
    const timer = recorder.needsAsrConfig ? undefined : setTimeout(clearFeedback, 5000);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("pointerdown", dismiss);
    };
  }, [recorder.error, recorder.needsAsrConfig, retryTranscription, clearFeedback]);

  useEffect(() => {
    if (!enableHotkey || unavailable || typeof window === "undefined") return;
    const down = (event: KeyboardEvent) => {
      if (!event.altKey || event.code !== "Space" || event.repeat) return;
      event.preventDefault();
      if (hotkey.current || phase !== "idle") return;
      hotkey.current = true;
      void startRecording();
    };
    const up = (event: KeyboardEvent) => {
      if (!hotkey.current || (event.code !== "Space" && event.key !== "Alt")) return;
      hotkey.current = false;
      stopAndTranscribe();
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
    };
  }, [unavailable, enableHotkey, phase, startRecording, stopAndTranscribe]);

  useEffect(() => {
    onRecordingChange?.(active);
    if (!active || !globalThis.document?.documentElement) return;
    document.documentElement.dataset.cpMobileRecording = "true";
    return () => {
      delete document.documentElement.dataset.cpMobileRecording;
    };
  }, [active, onRecordingChange]);

  // Keep the original button mounted through permission prompts so pointer capture survives.
  function pointerDown(event: PointerEvent<HTMLButtonElement>) {
    suppressClick.current = false;
    const isAllowedPointer =
      event.pointerType === "mouse"
        ? event.button === 0
        : event.pointerType === "touch" || event.pointerType === "pen";
    if (!isAllowedPointer || unavailable || active || busy)
      return;
    event.preventDefault?.();
    event.currentTarget?.setPointerCapture?.(event.pointerId);
    hold.current = { time: Date.now(), y: event.clientY ?? 0, cancel: false };
    suppressClick.current = true;
    void startRecording();
  }

  function move(event: PointerEvent<HTMLButtonElement>) {
    const gesture = hold.current;
    if (!gesture || !recording) return;
    const cancel = gesture.y - event.clientY >= 48;
    if (cancel === gesture.cancel) return;
    gesture.cancel = cancel;
    recorder.setCancelling(cancel);
  }

  function release() {
    const gesture = hold.current;
    hold.current = null;
    if (!gesture) return;
    if (gesture.cancel) cancelRecording();
    else if (Date.now() - gesture.time >= 240) stopAndTranscribe();
  }

  const name = busy
    ? label("语音转写中", "Transcribing voice")
    : phase === "requesting"
      ? label("取消麦克风请求", "Cancel microphone request")
      : browser
        ? label("停止浏览器听写", "Stop dictation")
        : recording
          ? label("说完，上传录音转写", "Done, upload for transcription")
          : label(
              "点击说，录音将上传至语音服务转写",
              "Tap to speak. Audio uploads to the transcription service.",
            );

  return (
    <div
      className={`cp-voice-wrap cp-voice-wrap--${variant} cp-voice-input${active ? " cp-voice-live-bar is-recording" : ""}${phase === "cancelling" ? " is-cancelling" : ""}`}
      data-testid={testId}
    >
      <button
        type="button"
        className={
          active
            ? "cp-voice-mini-btn is-stop"
            : `cp-voice-trigger cp-voice-trigger--${variant}${busy ? " is-transcribing" : ""}`
        }
        disabled={unavailable || busy}
        aria-label={name}
        title={
          name +
          (enableHotkey && !active ? label("（也可按住 Alt+空格）", " (or hold Alt+Space)") : "")
        }
        onPointerDown={pointerDown}
        onPointerMove={move}
        onPointerUp={release}
        onPointerCancel={() => {
          const gesture = hold.current;
          hold.current = null;
          if (gesture && (recording || gesture.cancel)) cancelRecording();
        }}
        onClick={(event) => {
          if (suppressClick.current && event?.detail > 0) return;
          if (browser) recorder.stopBrowserFallback();
          else if (active) stopAndTranscribe();
          else void startRecording();
        }}
      >
        {active ? <Square size={12} aria-hidden="true" /> : <Mic size={15} aria-hidden="true" />}
        {active || variant === "bar" || busy ? (
          <span>
            {phase === "requesting"
              ? label("取消", "Cancel")
              : active
                ? label("说完", "Done")
                : busy
                  ? label("转写中…", "Transcribing…")
                  : label("点击说", "Tap to speak")}
          </span>
        ) : null}
      </button>
      {active && (
        <span className="cp-voice-progress" role="status">
          {phase === "requesting" ? (
            label("等待麦克风权限", "Waiting for microphone")
          ) : browser ? (
            recorder.browserInterim || label("浏览器听写中", "Dictating")
          ) : (
            <>
              <span className="cp-voice-timer cp-tabular">
                {formatMmSs(recorder.elapsedSeconds)} / {formatMmSs(recorder.maxSeconds)}
              </span>
              <span>
                {phase === "cancelling"
                  ? label("松手取消", "Release to cancel")
                  : label("结束后上传到语音服务转写", "Audio uploads for transcription when done")}
              </span>
            </>
          )}
        </span>
      )}
      {recording && (
        <button
          type="button"
          className="cp-voice-mini-btn is-cancel"
          onClick={cancelRecording}
          aria-label={label("取消录音", "Cancel recording")}
        >
          <X size={16} aria-hidden="true" />
        </button>
      )}
      {recorder.error && (
        <div
          ref={toast}
          className="cp-voice-toast is-error"
          role="status"
          data-testid={testId + "-status"}
        >
          <span>{recorder.error}</span>
          {retryTranscription && (
            <button type="button" className="cp-voice-toast-btn" onClick={retryTranscription}>
              {label("重试转写", "Retry transcription")}
            </button>
          )}
          {recorder.needsAsrConfig && (
            <>
              <Link to="/settings?tab=models&focus=asr" className="cp-voice-toast-link">
                {label("配置语音转写", "Set up transcription")}
              </Link>
              {recorder.canUseBrowserFallback && (
                <button
                  type="button"
                  className="cp-voice-toast-btn"
                  onClick={recorder.startBrowserFallback}
                >
                  {label("改用浏览器语音服务", "Use browser dictation")}
                </button>
              )}
            </>
          )}
          <button
            type="button"
            className="cp-voice-toast-close"
            onClick={clearFeedback}
            aria-label={
              retryTranscription
                ? label("丢弃录音", "Discard recording")
                : label("关闭提示", "Dismiss")
            }
          >
            <X size={14} aria-hidden="true" />
          </button>
        </div>
      )}
    </div>
  );
}
