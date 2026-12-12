import { Fragment, useCallback, useEffect, useRef, useState, type PointerEvent, type ReactNode } from "react";
import { Lock, Mic, Pause, Play, Send, Square, Volume2, VolumeX, X } from "lucide-react";
import { api, workspaceStorageKey, type AsrHotwordCorrection } from "../../api/client";
import {
  CarvedCinnabarSeal,
  MoonIcon,
  RedPenUnderline,
  SunIcon,
} from "../../public/EditorialArtwork";
import { useEditorialTheme } from "../../public/editorialTheme";
import { PolicyDecisionCard } from "../chat/PolicyDecisionCard";
import type { InterviewerPressure, ToolProposalBlock } from "../chat/model";
import { humanizeInternalEnum } from "../kit/EditorialProvenance";
import { useIsMobile } from "../mobile/useMobileViewport";
import { useSentenceTts } from "./useSentenceTts";
import {
  MAX_VOICE_RECORDING_SECONDS,
  shouldTriggerHandsFreeLock,
  useVoiceRecorder,
} from "./useVoiceRecorder";
import "./voice.css";

function renderFormattedSubtitle(raw: string): ReactNode {
  if (!raw) return null;
  const normalized = raw
    .replace(/```[\s\S]*?```/g, (block) => {
      const inner = block.replace(/^```[a-zA-Z0-9_-]*\s*/, "").replace(/```$/, "").trim();
      return inner ? `\`${inner.slice(0, 120)}\`` : "";
    })
    .replace(/\[([^\]]+)\]\((?:https?:\/\/|\/)[^)]+\)/g, "$1");

  const lines = normalized
    .split(/\r?\n/)
    .map((line) =>
      line
        .replace(/^\s*#{1,6}\s+/, "")
        .replace(/^\s*>\s+/, "")
        .replace(/^\s*[-*]\s+/, "• ")
        .trim(),
    )
    .filter(Boolean);

  const tokenRe = /(\*\*[^*\n]+\*\*|`[^`\n]+`)/g;

  return lines.map((line, lineIdx) => {
    const parts = line.split(tokenRe).filter(Boolean);
    return (
      <Fragment key={`sub-line-${lineIdx}`}>
        {lineIdx > 0 ? <br /> : null}
        {parts.map((part, partIdx) => {
          if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
            return <strong key={`b-${partIdx}`}>{part.slice(2, -2).replace(/\*\*/g, "")}</strong>;
          }
          if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
            return <code key={`c-${partIdx}`}>{part.slice(1, -1)}</code>;
          }
          return <Fragment key={`t-${partIdx}`}>{part.replace(/\*\*/g, "").replace(/`/g, "")}</Fragment>;
        })}
      </Fragment>
    );
  });
}

export interface VoiceCallPodExhibit {
  type: "table" | "chart" | "code_block" | string;
  title: string;
  summary?: string;
  columns?: string[];
  rows?: string[][];
  verdict?: string;
  unit?: string;
  points?: Array<{ label: string; value: number; delta?: string } | [string, number, ...unknown[]]>;
  language?: string;
  lines?: Array<{ no?: number | null; code: string; annotation?: string }>;
}

export interface VoiceMockCheckpoint {
  sessionId?: number;
  elapsedSeconds: number;
  pausedAt: number;
  lastConfirmedTurnId?: number | null;
  packId?: string;
  pressure: InterviewerPressure;
  status: "active" | "paused" | "expired_24h";
}

export interface VoiceMockCalibrationItem {
  order_no: number;
  title: string;
  raw_transcript: string;
  transcript: string;
  corrections?: AsrHotwordCorrection[];
  assisted?: boolean;
  is_major_edit?: boolean;
  edit_reason?: string;
}

export interface VoiceMockBattleReport {
  exam_id: number;
  session_id: number;
  assessment_mode?: "PRACTICE";
  score?: number | null;
  independent_coverage?: number;
  valid_answer_count?: number;
  jd_match?: { score_pct?: number | null; summary?: string };
  block_breakdown?: Array<{ block_id: string; title: string; turns: number }>;
  calibration_results?: Array<{
    order_no: number;
    title: string;
    assisted?: boolean;
    score: number | null;
    max_points: number | null;
    verdict?: string;
  }>;
  habit_hits?: Array<{ habit_id: string; title_zh?: string; quote: string }>;
  scripts_90s?: Array<{ title: string; script: string }>;
  cost_summary?: {
    total_cost_cny: number | null;
    llm_cost_cny: number | null;
    asr_cost_cny: number | null;
    tts_cost_cny: number | null;
  };
  retest_batch_proposal?: ToolProposalBlock | null;
}

export interface VoiceCallPodProps {
  sessionId?: number;
  voiceMockEnabled?: boolean;
  defaultDurationMinutes?: number;
  pressure?: InterviewerPressure;
  packId?: string;
  packCapabilities?: { case_exhibit?: boolean; repo_scan?: boolean };
  exhibit?: VoiceCallPodExhibit | null;
  interviewerText?: string;
  interviewerTurnId?: number | null;
  interviewerStreaming?: boolean;
  busy?: boolean;
  english?: boolean;
  edgeOnline?: boolean;
  edgeRttMs?: number | null;
  onSendTranscript?: (
    text: string,
    meta?: { rawTranscript?: string; corrections?: AsrHotwordCorrection[] },
  ) => Promise<unknown> | void;
  onStuck?: () => void;
  onFinish?: () => void;
  onClose?: () => void;
  onSaveCheckpoint?: (checkpoint: VoiceMockCheckpoint) => void;
  onReportReady?: (report: VoiceMockBattleReport) => void;
}

type CallPhase = "ready" | "active" | "paused" | "expired_24h";

const EXPIRE_24H_MS = 24 * 60 * 60 * 1000;
const HOLD_THRESHOLD_MS = 240;

function formatMmSs(sec: number): string {
  const whole = Math.max(0, Math.floor(sec));
  const mm = String(Math.floor(whole / 60)).padStart(2, "0");
  const ss = String(whole % 60).padStart(2, "0");
  return `${mm}:${ss}`;
}

function readCheckpoint(storageKey: string): VoiceMockCheckpoint | null {
  try {
    const raw = localStorage.getItem(storageKey);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as VoiceMockCheckpoint;
    if (typeof parsed?.pausedAt !== "number") return null;
    return parsed;
  } catch {
    return null;
  }
}

function writeCheckpoint(storageKey: string, cp: VoiceMockCheckpoint | null): void {
  try {
    if (!cp) localStorage.removeItem(storageKey);
    else localStorage.setItem(storageKey, JSON.stringify(cp));
  } catch {
    /* ignore storage quota or private mode failures */
  }
}

function BreathingVoiceRing({
  active,
  speaking,
  recording,
}: {
  active: boolean;
  speaking: boolean;
  recording: boolean;
}) {
  return (
    <div
      className={`cp-voice-pod__ring-wrap${speaking ? " is-speaking" : ""}${recording ? " is-recording" : ""}${active ? " is-active" : ""}`}
      data-testid="voice-pod-breathing-ring"
    >
      <svg viewBox="0 0 132 132" className="cp-voice-pod__ring-svg" aria-hidden="true">
        <circle
          cx="66"
          cy="66"
          r="58"
          fill="none"
          stroke="var(--border-hairline, #DDD7C8)"
          strokeWidth="1.25"
        />
        <circle
          cx="66"
          cy="66"
          r="46"
          fill="none"
          stroke={recording ? "var(--text-seal, #A8382B)" : "var(--text-online, #216E4E)"}
          strokeWidth="1.6"
          strokeDasharray="6 4"
        />
        <circle
          cx="66"
          cy="66"
          r="34"
          fill="var(--bg-surface, #FFFEFA)"
          stroke="var(--text-accent, #2A5568)"
          strokeWidth="1.6"
        />
        <g stroke={recording ? "var(--text-seal, #A8382B)" : "var(--text-primary, #1C1A17)"} strokeWidth="2.4" strokeLinecap="round">
          <line x1="50" y1="60" x2="50" y2="72" />
          <line x1="58" y1="53" x2="58" y2="79" />
          <line x1="66" y1="47" x2="66" y2="85" />
          <line x1="74" y1="55" x2="74" y2="77" />
          <line x1="82" y1="61" x2="82" y2="71" />
        </g>
      </svg>
    </div>
  );
}

export function VoiceCallPod({
  sessionId,
  voiceMockEnabled = false,
  defaultDurationMinutes = 30,
  pressure = "realistic",
  packId,
  packCapabilities,
  exhibit = null,
  interviewerText = "",
  interviewerTurnId = null,
  interviewerStreaming = false,
  busy = false,
  english = false,
  edgeOnline = false,
  edgeRttMs = 19,
  onSendTranscript,
  onStuck,
  onFinish,
  onClose,
  onSaveCheckpoint,
  onReportReady,
}: VoiceCallPodProps) {
  const label = (zh: string, en: string) => (english ? en : zh);
  const isMobile = useIsMobile();
  const [editorialTheme, setEditorialTheme] = useEditorialTheme();
  const checkpointKey = workspaceStorageKey(`cp-voice-mock-checkpoint:${sessionId ?? "new"}`);
  const speed = pressure === "stress" ? 1.12 : 1.0;

  const initialCp = readCheckpoint(checkpointKey);
  const initialExpired =
    initialCp != null && Date.now() - initialCp.pausedAt > EXPIRE_24H_MS;

  const [callPhase, setCallPhase] = useState<CallPhase>(
    initialExpired ? "expired_24h" : initialCp?.status === "paused" ? "paused" : "ready",
  );
  const [elapsedSeconds, setElapsedSeconds] = useState<number>(initialCp?.elapsedSeconds ?? 0);
  const [subtitlesRevealed, setSubtitlesRevealed] = useState<boolean>(false);
  const [exhibitCollapsed, setExhibitCollapsed] = useState<boolean>(false);
  const [reviewBeforeSend, setReviewBeforeSend] = useState<boolean>(false);
  const [mutedVoiceOut, setMutedVoiceOut] = useState<boolean>(false);
  const [draftReview, setDraftReview] = useState<{
    text: string;
    rawTranscript?: string;
    corrections: AsrHotwordCorrection[];
  } | null>(null);
  const [managedSessionId, setManagedSessionId] = useState<number | undefined>(sessionId);
  const [managedDurationMin, setManagedDurationMin] = useState<number>(defaultDurationMinutes);
  const [managedInterviewerText, setManagedInterviewerText] = useState<string>(interviewerText);
  const [managedExhibit, setManagedExhibit] = useState<VoiceCallPodExhibit | null>(exhibit);
  const [managedBusy, setManagedBusy] = useState<boolean>(false);
  const [quotaBlock, setQuotaBlock] = useState<{ message: string; ui_navigate?: string } | null>(null);
  const [stuckHint, setStuckHint] = useState<string>("");
  const [confirmItems, setConfirmItems] = useState<VoiceMockCalibrationItem[] | null>(null);
  const [battleReport, setBattleReport] = useState<VoiceMockBattleReport | null>(null);

  const effectiveInterviewerText = voiceMockEnabled ? managedInterviewerText || interviewerText : interviewerText;
  const effectiveExhibit = voiceMockEnabled ? managedExhibit ?? exhibit : exhibit;
  const effectiveBusy = busy || managedBusy;
  const activeSid = managedSessionId ?? sessionId;
  const activeSidRef = useRef<number | undefined>(activeSid);
  activeSidRef.current = activeSid;

  const tts = useSentenceTts({ speed });
  const callPhaseRef = useRef<CallPhase>(callPhase);
  callPhaseRef.current = callPhase;
  const elapsedRef = useRef<number>(elapsedSeconds);
  elapsedRef.current = elapsedSeconds;
  const reviewBeforeSendRef = useRef<boolean>(reviewBeforeSend);
  reviewBeforeSendRef.current = reviewBeforeSend;
  const onSendRef = useRef(onSendTranscript);
  onSendRef.current = onSendTranscript;
  const onSaveCheckpointRef = useRef(onSaveCheckpoint);
  onSaveCheckpointRef.current = onSaveCheckpoint;
  const lastTurnKeyRef = useRef<string>("");
  const startYRef = useRef<number>(0);
  const pointerDownAtRef = useRef<number>(0);
  const holdModeRef = useRef<boolean>(false);

  const recorder = useVoiceRecorder({
    maxSeconds: MAX_VOICE_RECORDING_SECONDS,
    english,
    onTranscript: async (text, meta) => {
      if (reviewBeforeSendRef.current) {
        setDraftReview({
          text,
          rawTranscript: meta?.rawTranscript,
          corrections: meta?.corrections ?? [],
        });
        return;
      }
      const sidNow = activeSidRef.current;
      if (voiceMockEnabled && sidNow) {
        setManagedBusy(true);
        try {
          const turnRes = (await api.post(`/voice-mock/${sidNow}/turn`, {
            transcript: text,
            raw_transcript: meta?.rawTranscript ?? text,
            corrections: meta?.corrections ?? [],
            elapsed_seconds: elapsedRef.current,
          })) as { interviewer_text?: string; exhibit?: VoiceCallPodExhibit | null };
          if (turnRes.interviewer_text) setManagedInterviewerText(turnRes.interviewer_text);
          if (turnRes.exhibit !== undefined) setManagedExhibit(turnRes.exhibit ?? null);
        } finally {
          setManagedBusy(false);
        }
      }
      void onSendRef.current?.(text, {
        rawTranscript: meta?.rawTranscript,
        corrections: meta?.corrections,
      });
    },
  });

  // Auto-expand subtitles when TTS degrades to browser speechSynthesis (Spec §7.2)
  useEffect(() => {
    if (tts.state.degradedToBrowser) {
      setSubtitlesRevealed(true);
    }
  }, [tts.state.degradedToBrowser]);

  // Interview clock runs only while callPhase === "active"
  useEffect(() => {
    if (callPhase !== "active") return;
    const timer = setInterval(() => {
      setElapsedSeconds((prev) => prev + 1);
    }, 1000);
    return () => clearInterval(timer);
  }, [callPhase]);

  // Stream interviewer snapshots sentence-by-sentence to TTS when active and unmuted
  useEffect(() => {
    if (callPhase !== "active" || mutedVoiceOut || !effectiveInterviewerText.trim()) return;
    const turnKey = `${interviewerTurnId ?? "live"}`;
    if (lastTurnKeyRef.current !== turnKey) {
      lastTurnKeyRef.current = turnKey;
      tts.bargeInStop();
    }
    tts.feedSnapshot(effectiveInterviewerText, { final: !interviewerStreaming });
  }, [
    callPhase,
    mutedVoiceOut,
    effectiveInterviewerText,
    interviewerTurnId,
    interviewerStreaming,
    tts,
  ]);

  const pauseAndSaveCheckpoint = useCallback(() => {
    if (callPhaseRef.current !== "active") return;
    tts.bargeInStop();
    if (recorder.phase === "recording" || recorder.phase === "cancelling") {
      recorder.cancelRecording();
    }
    const cp: VoiceMockCheckpoint = {
      sessionId,
      elapsedSeconds: elapsedRef.current,
      pausedAt: Date.now(),
      lastConfirmedTurnId: interviewerTurnId,
      packId,
      pressure,
      status: "paused",
    };
    writeCheckpoint(checkpointKey, cp);
    onSaveCheckpointRef.current?.(cp);
    if (voiceMockEnabled && activeSid) {
      void api.post(`/voice-mock/${activeSid}/pause`, { elapsed_seconds: elapsedRef.current }).catch(() => {});
    }
    setCallPhase("paused");
  }, [activeSid, checkpointKey, interviewerTurnId, packId, pressure, recorder, sessionId, tts, voiceMockEnabled]);

  useEffect(() => {
    if (typeof document === "undefined" || typeof window === "undefined") return;
    const onVis = () => {
      if (document.visibilityState === "hidden") {
        pauseAndSaveCheckpoint();
      }
    };
    const onOffline = () => {
      pauseAndSaveCheckpoint();
    };
    document.addEventListener("visibilitychange", onVis);
    window.addEventListener("offline", onOffline);
    return () => {
      document.removeEventListener("visibilitychange", onVis);
      window.removeEventListener("offline", onOffline);
    };
  }, [pauseAndSaveCheckpoint]);

  async function handleStartOrResume() {
    tts.unlockAudio();
    if (voiceMockEnabled) {
      setManagedBusy(true);
      setQuotaBlock(null);
      try {
        if (callPhase === "paused" && activeSid) {
          const res = (await api.post(`/voice-mock/${activeSid}/resume`, {})) as {
            auto_finished?: boolean;
            confirmation_required?: boolean;
            battle_report?: VoiceMockBattleReport;
          };
          if (res.confirmation_required) {
            const finished = (await api.post(`/voice-mock/${activeSid}/finish`, {})) as {
              calibration_questions?: VoiceMockCalibrationItem[];
            };
            setConfirmItems(finished.calibration_questions ?? []);
            return;
          }
          if (res.auto_finished && res.battle_report) {
            setBattleReport(res.battle_report);
            onReportReady?.(res.battle_report);
            setCallPhase("ready");
            return;
          }
        } else {
          const res = (await api.post("/voice-mock/start", {
            session_id: activeSid ?? null,
            duration_minutes: managedDurationMin,
            pressure: pressure === "stress" ? "realistic" : "normal",
          })) as {
            ok?: boolean;
            error_code?: string;
            message?: string;
            ui_navigate?: string;
            session_id?: number;
            duration_minutes?: number;
            interviewer_text?: string;
            exhibit?: VoiceCallPodExhibit | null;
          };
          if (res.ok === false && res.error_code === "DAILY_MOCK_LIMIT_REACHED") {
            setQuotaBlock({
              message:
                res.message ||
                label("今日模拟次数已达上限，请配置 BYOK 密钥。", "Daily mock limit reached."),
              ui_navigate: res.ui_navigate,
            });
            return;
          }
          if (res.session_id) setManagedSessionId(res.session_id);
          if (res.duration_minutes) setManagedDurationMin(res.duration_minutes);
          if (res.interviewer_text) setManagedInterviewerText(res.interviewer_text);
          if (res.exhibit !== undefined) setManagedExhibit(res.exhibit ?? null);
        }
      } finally {
        setManagedBusy(false);
      }
    }
    const activeCp: VoiceMockCheckpoint = {
      sessionId: activeSid,
      elapsedSeconds,
      pausedAt: Date.now(),
      lastConfirmedTurnId: interviewerTurnId,
      packId,
      pressure,
      status: "active",
    };
    writeCheckpoint(checkpointKey, activeCp);
    onSaveCheckpoint?.(activeCp);
    setCallPhase("active");
  }

  function handleMicPointerDown(event: PointerEvent<HTMLButtonElement>) {
    if (busy || callPhase !== "active" || recorder.phase === "transcribing") return;
    tts.bargeInStop();
    if (recorder.phase === "recording" || recorder.phase === "cancelling") {
      recorder.stopAndTranscribe();
      return;
    }
    event.preventDefault();
    try {
      event.currentTarget.setPointerCapture?.(event.pointerId);
    } catch {
      /* ignore in headless tests */
    }
    startYRef.current = event.clientY;
    pointerDownAtRef.current = Date.now();
    holdModeRef.current = true;
    void recorder.startRecording();
  }

  function handleMicPointerMove(event: PointerEvent<HTMLButtonElement>) {
    if (!holdModeRef.current || recorder.phase !== "recording") return;
    const deltaY = startYRef.current - event.clientY;
    if (shouldTriggerHandsFreeLock(deltaY) && !recorder.locked) {
      recorder.lockHandsFree();
    }
  }

  function handleMicPointerUp() {
    if (!holdModeRef.current) return;
    holdModeRef.current = false;
    if (recorder.locked) return;
    const heldMs = Date.now() - pointerDownAtRef.current;
    if (heldMs >= HOLD_THRESHOLD_MS) {
      recorder.stopAndTranscribe();
    }
  }

  async function handleFinishCall() {
    tts.bargeInStop();
    if (recorder.phase === "recording" || recorder.phase === "cancelling") {
      recorder.cancelRecording();
    }
    writeCheckpoint(checkpointKey, null);
    if (voiceMockEnabled && activeSid) {
      setManagedBusy(true);
      try {
        const res = (await api.post(`/voice-mock/${activeSid}/finish`, {})) as {
          calibration_questions?: VoiceMockCalibrationItem[];
        };
        setConfirmItems(res.calibration_questions ?? []);
      } finally {
        setManagedBusy(false);
      }
      return;
    }
    onFinish?.();
  }

  async function handleSubmitConfirmTranscript() {
    if (!activeSid || !confirmItems) return;
    setManagedBusy(true);
    try {
      const res = (await api.post(`/voice-mock/${activeSid}/confirm-transcript`, {
        confirmations: confirmItems.map((it) => ({
          order_no: it.order_no,
          transcript: it.transcript,
          is_major_edit: Boolean(it.is_major_edit),
          edit_reason: it.edit_reason || "",
        })),
      })) as { battle_report?: VoiceMockBattleReport };
      setConfirmItems(null);
      if (res.battle_report) {
        setBattleReport(res.battle_report);
        onReportReady?.(res.battle_report);
        setCallPhase("ready");
        return;
      }
      onFinish?.();
    } finally {
      setManagedBusy(false);
    }
  }

  function handleClosePod() {
    if (callPhase === "active") {
      pauseAndSaveCheckpoint();
    } else {
      tts.bargeInStop();
    }
    onClose?.();
  }

  // Hide management-consulting chart/table exhibit chrome by default in ai-engineering workspace
  const isConsultingWorkspace =
    packId === "management-consulting" || packCapabilities?.case_exhibit === true;
  const canProjectExhibit =
    effectiveExhibit != null &&
    (isConsultingWorkspace || effectiveExhibit.type === "code_block");

  const subtitlesBlurred = !subtitlesRevealed;
  const isRecording = recorder.phase === "recording" || recorder.phase === "cancelling";

  async function handleStuckClick() {
    tts.bargeInStop();
    if (voiceMockEnabled && activeSid) {
      setManagedBusy(true);
      try {
        const res = (await api.post(`/voice-mock/${activeSid}/stuck`, {})) as { hint?: string };
        if (res.hint) setStuckHint(res.hint);
      } finally {
        setManagedBusy(false);
      }
      return;
    }
    onStuck?.();
  }

  async function handleExtendCall() {
    if (!voiceMockEnabled || !activeSid) return;
    setManagedBusy(true);
    try {
      const res = (await api.post(`/voice-mock/${activeSid}/extend`, {})) as {
        duration_minutes?: number;
      };
      if (res.duration_minutes) setManagedDurationMin(res.duration_minutes);
    } finally {
      setManagedBusy(false);
    }
  }

  return (
    <div
      className="cp-voice-pod"
      data-ib-theme={editorialTheme}
      role="dialog"
      aria-modal="true"
      aria-label={label("全屏严肃语音模拟面试场", "Full-Screen Editorial Voice Mock Room")}
      data-testid="voice-call-pod"
    >
      <header className="cp-voice-pod__header">
        <div className="cp-voice-pod__status-group">
          <span className="cp-voice-pod__live-dot" data-phase={callPhase} aria-hidden="true" />
          <strong className="cp-voice-pod__room-title">
            {label("架构语音模拟面", "Spoken Architecture Mock")}
          </strong>
          <span className="cp-voice-pod__clock cp-tabular" data-testid="voice-pod-clock">
            {formatMmSs(elapsedSeconds)}
          </span>
          <span className="cp-voice-pod__pill is-emerald">
            {label("语音练习 · 不更新能力画像", "Voice Practice · No Competency Update")}
          </span>
          <span className="cp-voice-pod__pill" data-testid="voice-pod-speed-badge">
            {`${pressure === "stress" ? label("高压追问", "Stress") : label("实战常速", "Realistic")} · ${speed.toFixed(2).replace(/\.00$/, ".0")}x`}
          </span>
          <span className="cp-voice-pod__pill" data-testid="voice-pod-wss-pill">
            {edgeOnline
              ? label(`● 本地电脑在线 · ${edgeRttMs ?? 19}ms`, `● Local Computer · ${edgeRttMs ?? 19}ms`)
              : label("● 项目讨论练习", "● Project Discussion Practice")}
          </span>
        </div>

        <div className="cp-voice-pod__header-actions">
          <div
            className="cp-voice-pod__theme-pill"
            role="group"
            data-testid="voice-pod-theme-switch"
            aria-label={label("宣纸与松烟主题切换", "Theme switch")}
          >
            <button
              type="button"
              className={editorialTheme === "day" ? "is-active" : ""}
              aria-pressed={editorialTheme === "day"}
              onClick={() => setEditorialTheme("day")}
            >
              <SunIcon size={12} />
              <span>{label("宣纸", "Paper")}</span>
            </button>
            <button
              type="button"
              className={editorialTheme === "night" ? "is-active" : ""}
              aria-pressed={editorialTheme === "night"}
              onClick={() => setEditorialTheme("night")}
            >
              <MoonIcon size={12} />
              <span>{label("松烟", "Soot")}</span>
            </button>
          </div>

          <button
            type="button"
            className={`cp-voice-pod__toggle${reviewBeforeSend ? " is-active" : ""}`}
            aria-pressed={reviewBeforeSend}
            data-testid="voice-pod-review-toggle"
            onClick={() => setReviewBeforeSend((v) => !v)}
          >
            {label("先看转写再发送", "Review before send")}
          </button>
          <button
            type="button"
            className="cp-voice-pod__icon-btn"
            aria-label={
              mutedVoiceOut
                ? label("开启考官语音", "Unmute interviewer")
                : label("静音考官", "Mute interviewer")
            }
            onClick={() => {
              if (!mutedVoiceOut) tts.bargeInStop();
              setMutedVoiceOut((v) => !v);
            }}
          >
            {mutedVoiceOut ? <VolumeX size={16} /> : <Volume2 size={16} />}
          </button>
          {onClose && (
            <button
              type="button"
              className="cp-voice-pod__icon-btn"
              aria-label={label("退出全屏面试室", "Exit mock room")}
              data-testid="voice-pod-close-btn"
              onClick={handleClosePod}
            >
              <X size={16} />
            </button>
          )}
        </div>
      </header>

      <main className="cp-voice-pod__stage">
        <div className="cp-voice-pod__spoken-guidance" data-testid="voice-pod-spoken-only-pill">
          {label(
            "口述算法/架构思路、复杂度与边界追问模式（严禁手机手敲代码 · 100% 聚焦架构表达与源码核验）",
            "Spoken Architecture, Complexity & Edge-Case Reasoning Mode (Zero Code Editor)",
          )}
        </div>

        {canProjectExhibit && effectiveExhibit && (
          <section
            className="cp-voice-pod__exhibit"
            data-testid="voice-pod-exhibit-card"
            aria-label={effectiveExhibit.title}
          >
            <div className="cp-voice-pod__exhibit-head">
              <strong>{effectiveExhibit.title}</strong>
              <button
                type="button"
                className="cp-voice-pod__mini-link"
                onClick={() => setExhibitCollapsed((v) => !v)}
              >
                {exhibitCollapsed ? label("展开资料", "Expand") : label("收起", "Collapse")}
              </button>
            </div>
            {!exhibitCollapsed && (
              <div className="cp-voice-pod__exhibit-body">
                {effectiveExhibit.summary && (
                  <p className="cp-voice-pod__exhibit-summary">{effectiveExhibit.summary}</p>
                )}
                {effectiveExhibit.type === "table" &&
                  effectiveExhibit.columns &&
                  effectiveExhibit.rows && (
                    <div className="cp-voice-pod__table-scroll">
                      <table className="cp-voice-pod__table">
                        <thead>
                          <tr>
                            {effectiveExhibit.columns.map((col, idx) => (
                              <th key={idx}>{col}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {effectiveExhibit.rows.map((row, rIdx) => (
                            <tr key={rIdx}>
                              {row.map((cell, cIdx) => (
                                <td key={cIdx}>{cell}</td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                {effectiveExhibit.type === "chart" && effectiveExhibit.points && (
                  <ul className="cp-voice-pod__chart-list">
                    {effectiveExhibit.points.map((pt, idx) => {
                      const ptLabel = Array.isArray(pt) ? String(pt[0]) : pt.label;
                      const ptVal = Array.isArray(pt) ? String(pt[1]) : String(pt.value);
                      const ptDelta = !Array.isArray(pt) ? pt.delta : "";
                      return (
                        <li key={idx}>
                          <span>{ptLabel}</span>
                          <strong className="cp-tabular">
                            {ptVal}
                            {effectiveExhibit.unit ? ` ${effectiveExhibit.unit}` : ""}
                          </strong>
                          {ptDelta ? <small>{ptDelta}</small> : null}
                        </li>
                      );
                    })}
                  </ul>
                )}
                {effectiveExhibit.type === "code_block" && effectiveExhibit.lines && (
                  <pre className="cp-voice-pod__code">
                    <code>{effectiveExhibit.lines.map((l) => l.code).join("\n")}</code>
                  </pre>
                )}
              </div>
            )}
          </section>
        )}

        <section className="cp-voice-pod__centerpiece">
          <BreathingVoiceRing
            active={callPhase === "active"}
            speaking={tts.state.speaking}
            recording={isRecording}
          />
          <div className="cp-voice-pod__speaker-meta">
            <p className="cp-voice-pod__role-label">
              {tts.state.speaking
                ? label("面试官发问中（开口或点击即可 ≤150ms 急停打断）…", "Interviewer speaking (<=150ms barge-in ready)…")
                : interviewerStreaming
                  ? label("面试官正在结合你的数字分身生成追问…", "Interviewer formulating follow-up…")
                  : callPhase === "paused"
                    ? label("面试已暂停 · 检查点已本地保存", "Interview paused · checkpoint saved")
                    : callPhase === "expired_24h"
                      ? label("暂停已超过 24 小时，请核对转写后保存练习", "Paused >24h; confirm transcripts to save practice")
                      : callPhase === "ready"
                        ? label("戴上耳机，准备进入全屏盲听架构模拟面", "Headphones on — ready for blind-listening voice mock")
                        : label("正在倾听你的口述（最长 180 秒 · 支持免提锁定）", "Listening to your spoken response (up to 180s)")}
            </p>

            {tts.state.degradedToBrowser && (
              <span className="cp-voice-pod__degrade-pill" data-testid="voice-pod-degrade-badge">
                {label("已降级为浏览器语音并自动展开字幕", "Degraded to browser voice · subtitles shown")}
              </span>
            )}

            {tts.state.speaking && (
              <button
                type="button"
                className="cp-voice-pod__bargein-btn"
                data-testid="voice-pod-bargein-btn"
                onClick={() => tts.bargeInStop()}
              >
                {label("打断面试官发言", "Interrupt")}
              </button>
            )}
          </div>
        </section>

        {/* Frosted Xuan-Paper Blind-Listening Subtitle Veil */}
        <section
          className={`cp-voice-pod__subtitle${subtitlesBlurred ? " is-blurred" : ""}`}
          data-testid="voice-pod-subtitle-box"
          data-blurred={subtitlesBlurred ? "true" : "false"}
          role="button"
          tabIndex={0}
          aria-label={
            subtitlesBlurred
              ? label("盲听字幕已雾化隐藏，点击揭开字幕", "Blind mode blurred, tap to reveal")
              : label("点击恢复盲听遮罩", "Tap to restore blind-listening veil")
          }
          onClick={() => setSubtitlesRevealed((v) => !v)}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              setSubtitlesRevealed((v) => !v);
            }
          }}
        >
          <div className="cp-voice-pod__subtitle-bar">
            <span>
              {subtitlesBlurred
                ? label("盲听训练态：实时字幕已宣纸雾化隐藏", "Blind-Listening Drill: Frosted Veil Active")
                : label("字幕已揭开 · 点击可随时恢复盲听遮罩", "Subtitles Revealed")}
            </span>
            <span className="cp-voice-pod__veil-cta" data-testid="voice-pod-veil-toggle">
              {subtitlesBlurred
                ? label("[点击揭开字幕]", "[Reveal Subtitles]")
                : label("[恢复盲听遮罩]", "[Restore Veil]")}
            </span>
          </div>
          <p className="cp-voice-pod__subtitle-text">
            {effectiveInterviewerText.trim()
              ? renderFormattedSubtitle(effectiveInterviewerText.trim())
              : label(
                  "开始后，面试官针对你真实代码与项目证据的压力追问将在此雾化呈现。",
                  "Interviewer follow-up prompts grounded in your code evidence appear here.",
                )}
          </p>
        </section>

        {quotaBlock && (
          <section className="cp-voice-pod__feedback" data-testid="voice-pod-quota-banner" role="alert">
            <span>{quotaBlock.message}</span>
            {quotaBlock.ui_navigate && (
              <a href={quotaBlock.ui_navigate}>{label("前往配置 BYOK 模型密钥", "Configure BYOK")}</a>
            )}
          </section>
        )}

        {stuckHint && (
          <section className="cp-voice-pod__feedback" data-testid="voice-pod-stuck-hint" role="status">
            <span>{stuckHint}</span>
          </section>
        )}

        {confirmItems && (
          <section className="cp-voice-pod__review-tray" data-testid="voice-pod-confirm-panel">
            <h4>{label("练习转写核对（仅保存记录，不发布正式评分）", "Confirm practice transcripts; no formal assessment")}</h4>
            {confirmItems.map((it, idx) => (
              <div key={it.order_no} className="cp-voice-pod__confirm-item">
                <p>
                  <strong>
                    Q{it.order_no}: {it.title}
                  </strong>
                  {it.assisted ? (
                    <span> · {label("本题使用过提示，仅记录本次练习方式", "Hint used during this practice")}</span>
                  ) : null}
                </p>
                {it.corrections && it.corrections.length > 0 && (
                  <div className="cp-voice-pod__corrections">
                    {it.corrections.map((c, ci) => (
                      <span key={ci} className="cp-voice-pod__corr-chip">
                        {c.raw} → {c.replaced}
                      </span>
                    ))}
                  </div>
                )}
                {isMobile ? (
                  <input
                    type="text"
                    className="cp-voice-pod__confirm-line"
                    data-testid={`voice-pod-confirm-input-${it.order_no}`}
                    value={it.transcript}
                    onChange={(e) => {
                      const nextVal = e.target.value;
                      setConfirmItems((prev) =>
                        prev
                          ? prev.map((row, rIdx) => (rIdx === idx ? { ...row, transcript: nextVal } : row))
                          : prev,
                      );
                    }}
                  />
                ) : (
                  <textarea
                    rows={2}
                    data-testid={`voice-pod-confirm-input-${it.order_no}`}
                    value={it.transcript}
                    onChange={(e) => {
                      const nextVal = e.target.value;
                      setConfirmItems((prev) =>
                        prev
                          ? prev.map((row, rIdx) => (rIdx === idx ? { ...row, transcript: nextVal } : row))
                          : prev,
                      );
                    }}
                  />
                )}
              </div>
            ))}
            <div className="cp-voice-pod__review-actions">
              <button
                type="button"
                className="cp-voice-pod__primary-btn"
                data-testid="voice-pod-confirm-submit-btn"
                disabled={effectiveBusy}
                onClick={handleSubmitConfirmTranscript}
              >
                <span>{label("确认转写并保存练习记录", "Confirm transcript & save practice")}</span>
              </button>
            </div>
          </section>
        )}

        {battleReport && (
          <section className="cp-voice-pod__battle-report" data-testid="voice-pod-battle-report">
            <div className="cp-voice-pod__battle-head">
              <div>
                <span className="cp-voice-pod__battle-kicker">
                  {label("语音练习记录 · 未做独立测评", "VOICE PRACTICE · NOT INDEPENDENTLY ASSESSED")}
                </span>
                <h3 className="cp-voice-pod__battle-title">
                  {label("本次语音练习", "Voice Practice Summary")}
                  {battleReport.jd_match?.score_pct != null
                    ? ` · ${label("岗位匹配度", "JD Match")} ${battleReport.jd_match.score_pct}%`
                    : ""}
                </h3>
                <div className="cp-voice-pod__redpen-wrap">
                  <RedPenUnderline />
                </div>
              </div>
              <CarvedCinnabarSeal
                english={english}
                size={52}
                topText={english ? "VOICE" : "语音"}
                bottomText={english ? "PRACTICE" : "练习"}
              />
            </div>

            {battleReport.jd_match?.summary && (
              <p className="cp-voice-pod__battle-summary">{battleReport.jd_match.summary}</p>
            )}

            {battleReport.calibration_results && battleReport.calibration_results.length > 0 && (
              <ul className="cp-voice-pod__battle-list">
                {battleReport.calibration_results.map((cr) => (
                  <li key={cr.order_no}>
                    <strong>
                      Q{cr.order_no} · {cr.title}
                    </strong>
                    <span className="cp-tabular">
                      {" "}
                      {cr.score != null && cr.max_points != null
                        ? `— ${cr.score} / ${cr.max_points}`
                        : label("— 仅练习，未评分", "— Practice only, unscored")}
                    </span>
                  </li>
                ))}
              </ul>
            )}

            {battleReport.habit_hits && battleReport.habit_hits.length > 0 && (
              <div className="cp-voice-pod__redpen-box">
                <strong>{label("红笔表达纠偏（原话摘录）", "Red-Pen Expression Critique")}</strong>
                <ul>
                  {battleReport.habit_hits.map((h, i) => (
                    <li key={i}>
                      <span>{h.title_zh || humanizeInternalEnum(h.habit_id, english)}：</span>
                      <em>「{h.quote}」</em>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {battleReport.scripts_90s && battleReport.scripts_90s.length > 0 && (
              <div className="cp-voice-pod__scripts-box">
                {battleReport.scripts_90s.map((sc, i) => (
                  <p key={i}>
                    <strong>{sc.title}：</strong>
                    {sc.script}
                  </p>
                ))}
              </div>
            )}

            {battleReport.cost_summary && (
              <div className="cp-voice-pod__cost-line" data-testid="voice-pod-cost-summary">
                <span>
                  {battleReport.cost_summary.total_cost_cny == null
                    ? label("本场费用未知：缺少完整关联账本。", "Session cost unknown: linked billing records are incomplete.")
                    : <>{label("本场已记录费用", "Recorded session cost")}: ¥{battleReport.cost_summary.total_cost_cny}{" "}
                  （LLM ¥{battleReport.cost_summary.llm_cost_cny} / ASR ¥
                  {battleReport.cost_summary.asr_cost_cny} / TTS ¥
                  {battleReport.cost_summary.tts_cost_cny}）</>}
                </span>
              </div>
            )}

            {battleReport.retest_batch_proposal && (
              <div data-testid="voice-pod-retest-card">
                <PolicyDecisionCard proposal={battleReport.retest_batch_proposal} />
              </div>
            )}
          </section>
        )}

        {draftReview && (
          <section className="cp-voice-pod__review-tray" data-testid="voice-pod-review-tray">
            {draftReview.corrections.length > 0 && (
              <div className="cp-voice-pod__corrections">
                {draftReview.corrections.map((c, idx) => (
                  <span key={idx} className="cp-voice-pod__corr-chip">
                    {c.raw} → {c.replaced}
                  </span>
                ))}
              </div>
            )}
            {isMobile ? (
              <input
                type="text"
                className="cp-voice-pod__confirm-line"
                data-testid="voice-pod-review-textarea"
                value={draftReview.text}
                onChange={(e) => setDraftReview({ ...draftReview, text: e.target.value })}
              />
            ) : (
              <textarea
                data-testid="voice-pod-review-textarea"
                rows={3}
                value={draftReview.text}
                onChange={(e) => setDraftReview({ ...draftReview, text: e.target.value })}
              />
            )}
            <div className="cp-voice-pod__review-actions">
              <button
                type="button"
                className="cp-voice-pod__action-btn"
                onClick={() => setDraftReview(null)}
              >
                {label("重录", "Re-record")}
              </button>
              <button
                type="button"
                className="cp-voice-pod__primary-btn"
                data-testid="voice-pod-confirm-send-btn"
                disabled={!draftReview.text.trim() || effectiveBusy}
                onClick={() => {
                  const payload = draftReview;
                  setDraftReview(null);
                  void onSendTranscript?.(payload.text.trim(), {
                    rawTranscript: payload.rawTranscript,
                    corrections: payload.corrections,
                  });
                }}
              >
                <Send size={14} aria-hidden="true" />
                <span>{label("确认发送", "Send transcript")}</span>
              </button>
            </div>
          </section>
        )}

        {(recorder.error || recorder.notice) && (
          <div className="cp-voice-pod__feedback" role="status">
            <span>{recorder.error || recorder.notice}</span>
          </div>
        )}
      </main>

      <footer className="cp-voice-pod__footer">
        {callPhase === "ready" ? (
          <div className="cp-voice-pod__footer-row">
            {voiceMockEnabled && (
              <div
                className="cp-voice-pod__duration-group"
                role="group"
                aria-label={label("面试时长", "Duration")}
              >
                {[15, 30, 45].map((mins) => (
                  <button
                    key={mins}
                    type="button"
                    className={`cp-voice-pod__toggle${managedDurationMin === mins ? " is-active" : ""}`}
                    data-testid={`voice-pod-duration-${mins}`}
                    onClick={() => setManagedDurationMin(mins)}
                  >
                    {mins}m
                  </button>
                ))}
              </div>
            )}
            <button
              type="button"
              className="cp-voice-pod__primary-btn is-large"
              data-testid="voice-pod-start-btn"
              onClick={handleStartOrResume}
            >
              <Play size={16} aria-hidden="true" />
              <span>{label("开始全屏语音模拟面", "Start Full-Screen Voice Mock")}</span>
            </button>
          </div>
        ) : callPhase === "paused" ? (
          <div className="cp-voice-pod__footer-row">
            <button
              type="button"
              className="cp-voice-pod__primary-btn is-large"
              data-testid="voice-pod-resume-btn"
              onClick={handleStartOrResume}
            >
              <Play size={16} aria-hidden="true" />
              <span>{label("继续面试", "Resume interview")}</span>
            </button>
            <button
              type="button"
              className="cp-voice-pod__danger-btn"
              data-testid="voice-pod-finish-btn"
              onClick={handleFinishCall}
            >
              {label("结束并核对练习记录", "Finish & report")}
            </button>
          </div>
        ) : callPhase === "expired_24h" ? (
          <button
            type="button"
            className="cp-voice-pod__danger-btn is-large"
            data-testid="voice-pod-finish-btn"
            onClick={handleFinishCall}
          >
            {label("结束并核对练习记录", "Finish & report")}
          </button>
        ) : (
          <>
            {isRecording && (
              <div className="cp-voice-pod__rec-strip" role="status">
                <span className="cp-voice-rec-dot" aria-hidden="true" />
                <span className="cp-tabular">
                  {formatMmSs(recorder.elapsedSeconds)} / 03:00
                </span>
                <span>
                  {recorder.locked
                    ? label("已锁定免提 · 点击「说完」发送", "Hands-free locked")
                    : label("按住口述 · 上滑锁定免提", "Hold · slide up to lock")}
                </span>
                {!recorder.locked && (
                  <button
                    type="button"
                    className="cp-voice-mini-btn"
                    data-testid="voice-pod-lock-btn"
                    onClick={() => recorder.lockHandsFree()}
                  >
                    <Lock size={11} aria-hidden="true" />
                    <span>{label("锁定免提", "Lock")}</span>
                  </button>
                )}
                <button
                  type="button"
                  className="cp-voice-mini-btn is-stop"
                  data-testid="voice-pod-send-btn"
                  onClick={() => recorder.stopAndTranscribe()}
                >
                  <Square size={11} aria-hidden="true" />
                  <span>{label("说完", "Done")}</span>
                </button>
                <button
                  type="button"
                  className="cp-voice-mini-btn is-cancel"
                  data-testid="voice-pod-cancel-btn"
                  onClick={() => recorder.cancelRecording()}
                >
                  <X size={12} aria-hidden="true" />
                </button>
              </div>
            )}

            <div className="cp-voice-pod__footer-row">
              <button
                type="button"
                className="cp-voice-pod__action-btn"
                data-testid="voice-pod-stuck-btn"
                disabled={effectiveBusy}
                onClick={handleStuckClick}
              >
                {label("我卡住了 · 记录盲区换角度提示", "I'm stuck · Log gap & hint")}
              </button>

              {voiceMockEnabled && (
                <button
                  type="button"
                  className="cp-voice-pod__action-btn"
                  data-testid="voice-pod-extend-btn"
                  disabled={effectiveBusy}
                  onClick={handleExtendCall}
                >
                  {label(`加面 10 分钟 (${managedDurationMin}m)`, `Extend +10m (${managedDurationMin}m)`)}
                </button>
              )}

              <button
                type="button"
                className={`cp-voice-pod__mic-btn${isRecording ? " is-recording" : ""}`}
                data-testid="voice-pod-mic-btn"
                disabled={effectiveBusy || recorder.phase === "transcribing"}
                onPointerDown={handleMicPointerDown}
                onPointerMove={handleMicPointerMove}
                onPointerUp={handleMicPointerUp}
                onPointerCancel={() => recorder.cancelRecording()}
              >
                <Mic size={20} aria-hidden="true" />
                <span>
                  {recorder.phase === "transcribing"
                    ? label("ASR 转写中…", "Transcribing…")
                    : isRecording
                      ? label("点击结束本轮口述", "Tap to finish answer")
                      : label("按住开口口述（上滑免提）", "Hold to speak")}
                </span>
              </button>

              <button
                type="button"
                className="cp-voice-pod__action-btn"
                aria-label={label("暂停面试", "Pause interview")}
                data-testid="voice-pod-pause-btn"
                onClick={pauseAndSaveCheckpoint}
              >
                <Pause size={14} aria-hidden="true" />
              </button>

              <button
                type="button"
                className="cp-voice-pod__danger-btn"
                data-testid="voice-pod-finish-btn"
                onClick={handleFinishCall}
              >
                {label("结束并核对练习记录", "Finish & report")}
              </button>
            </div>
          </>
        )}
      </footer>
    </div>
  );
}
