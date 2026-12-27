import { Fragment, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import type { InterviewerPressure } from "../chat/model";
import { VoiceMediaError, VoicePlayer, VoiceRecorder, speakText, transcribeClip, voiceErrorMessage } from "./voiceMedia";
import { emptyAnswer, usePracticeSession, type Answer, type Check, type Practice } from "./usePracticeSession";
import { VoiceBattleReportView } from "./VoiceBattleReportView";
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

interface Props {
  sessionId?: number;
  defaultDurationMinutes?: number;
  pressure?: InterviewerPressure;
  busy?: boolean;
  english?: boolean;
  onClose?: (sessionId?: number) => void;
}

const time = (n: number) => [Math.floor(n / 60), n % 60].map((v) => String(v).padStart(2, "0")).join(":");
const primary = "cp-voice-pod__primary-btn";

function Exhibit({ item }: { item: NonNullable<Practice["exhibit"]> }) {
  return (
    <details className="vp-exhibit" data-testid="voice-pod-exhibit-card" open>
      <summary>{item.title}</summary>
      {item.summary && <p>{item.summary}</p>}
      {item.rows && (
        <div className="vp-table">
          <table>
            <thead>
              <tr>
                {item.columns?.map((col, i) => (
                  <th key={i}>{col}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {item.rows.map((row, i) => (
                <tr key={i}>
                  {row.map((cell, j) => (
                    <td key={j}>{cell}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {item.lines && <pre>{item.lines.map((l) => l.code).join("\n")}</pre>}
      {item.points?.map((point, i) => (
        <p key={i}>
          {Array.isArray(point)
            ? point.join(" · ")
            : [point.label, point.value, item.unit, point.delta].filter((v) => v != null).join(" ")}
        </p>
      ))}
    </details>
  );
}

export function VoiceCallPod({ sessionId, defaultDurationMinutes = 30, pressure, busy, english = false, onClose }: Props) {
  const inRouter = useInRouterContext();
  const label = (zh: string, en: string) => (english ? en : zh);
  const session = usePracticeSession(english);
  const { room, caps, demo, draft, edit, send, control, error, setError, pending, stale } = session;
  const [minutes, setMinutes] = useState(defaultDurationMinutes);
  const [review, setReview] = useState(true);
  const [typing, setTyping] = useState(false);
  const [hidden, setHidden] = useState(false);
  const [autoPlay, setAutoPlay] = useState(false);
  const [startedAt, setStartedAt] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [clip, setClip] = useState<File>();
  const [capture, setCapture] = useState<"idle" | "asking" | "recording" | "transcribing">("idle");
  const [pendingConfirm, setPendingConfirm] = useState<"exit" | "finish" | null>(null);
  const [checks, setChecks] = useState<Check[]>([]);
  const [player] = useState(() => new VoicePlayer());
  const [recorder] = useState(() => new VoiceRecorder());
  const dialog = useRef<HTMLDialogElement>(null);
  const question = useRef<HTMLElement>(null);
  const upload = useRef<AbortController | null>(null);
  const playId = useRef(0);
  const captureId = useRef(0);
  const interrupted = useRef(false);
  const textArea = useRef<HTMLTextAreaElement>(null);

  const active = room?.status === "active";
  const state = room?.state;
  const remaining = Math.max(0, (state?.duration_minutes ?? minutes) * 60 - session.seconds);
  const canExtend = state && state.duration_minutes === state.base_duration_minutes;
  const locked = session.busy || !!pending;
  const recording = capture === "recording";
  const capturing = capture !== "idle";
  const editing = typing || !!draft.transcript || !!pending || stale;
  const subtitle = room?.interviewer_text || "";
  const degraded = room?.generation_mode === "degraded_no_llm";
  const orbState = recording
    ? "recording"
    : capture === "transcribing" || capture === "asking" || session.busy
      ? "thinking"
      : playing
        ? "speaking"
        : active
          ? "ready"
          : "setup";

  const reasons: Record<string, string> = {
    unconfirmed: label("上次调用结果未知，已保留作答且未再次请求模型", "Previous call unconfirmed. Answer saved without another model request"),
    missing_key: label("未配置面试模型", "No interview model configured"),
    quota: label("面试模型额度已用完", "Model budget exhausted"),
    upstream: label("面试模型暂时不可用", "Interview model unavailable"),
    invalid_output: label("面试模型未返回有效问题", "Invalid model response"),
    denied: label("暂无可用的面试模型权限", "Model access unavailable"),
  };

  const cancelPlayback = useCallback(() => {
    playId.current++;
    player.stop();
  }, [player]);

  const stop = useCallback(() => {
    cancelPlayback();
    setPlaying(false);
  }, [cancelPlayback]);

  const play = useCallback(
    async (targetRoom: Practice, gesture = false) => {
      if (!targetRoom.interviewer_text || document.visibilityState === "hidden") return;
      const id = ++playId.current;
      setPlaying(true);
      setError("");
      try {
        if (gesture && !(await player.unlock())) throw new VoiceMediaError("blocked");
        if (playId.current !== id) return;
        await player.play(
          (signal) => speakText(targetRoom.interviewer_text, signal),
          [targetRoom.session_id, targetRoom.state.version, targetRoom.interviewer_text].join("/"),
        );
      } catch (e) {
        if (playId.current === id) {
          setError(voiceErrorMessage(e, english));
          setAutoPlay(false);
          setHidden(false);
        }
      } finally {
        if (playId.current === id) setPlaying(false);
      }
    },
    [english, player, setError],
  );

  useEffect(() => {
    const node = dialog.current;
    node?.showModal?.();
    function interrupt() {
      if (document.visibilityState !== "hidden") return;
      stop();
      setHidden(false);
      interrupted.current = true;
      recorder.stop();
      setCapture((current) => (current === "asking" ? "idle" : current));
    }
    document.addEventListener("visibilitychange", interrupt);
    return () => {
      document.removeEventListener("visibilitychange", interrupt);
      upload.current?.abort();
      recorder.cancel();
      cancelPlayback();
      node?.close?.();
    };
  }, [cancelPlayback, recorder, stop]);

  useEffect(() => {
    setChecks(room?.calibration_questions ?? []);
    setHidden(false);
    if (dialog.current) dialog.current.scrollTop = 0;
    if (question.current) question.current.scrollTop = 0;
  }, [room]);

  useEffect(() => {
    const pane = question.current;
    if (room?.status !== "SUBMITTED" || !pane || typeof ResizeObserver === "undefined") return;
    // A touch keyboard can shrink the dialog after the browser has already focused the field.
    const observer = new ResizeObserver(() => {
      const field = document.activeElement;
      if (field instanceof HTMLTextAreaElement && pane.contains(field)) {
        field.scrollIntoView({ block: "nearest", behavior: "instant" });
      }
    });
    observer.observe(pane);
    return () => observer.disconnect();
  }, [room?.status]);

  async function submit(answer: Answer) {
    stop();
    const accepted = await send(answer);
    if (accepted) {
      setTyping(false);
      setClip(undefined);
      if (autoPlay && caps?.tts_configured) void play(accepted);
    }
  }

  async function transcribe(file: File) {
    setClip(file);
    setCapture("transcribing");
    setError("");
    const task = new AbortController();
    upload.current = task;
    try {
      const result = await transcribeClip(file, task.signal, english);
      if (task.signal.aborted) return;
      const answer = {
        transcript: result.text,
        raw_transcript: result.raw_transcript || result.text,
        corrections: result.corrections,
      };
      setClip(undefined);
      if (review || interrupted.current || document.visibilityState === "hidden") {
        edit(answer);
        setTyping(true);
      } else {
        await submit(answer);
      }
    } catch (e) {
      if (!task.signal.aborted) setError(voiceErrorMessage(e, english));
    } finally {
      if (!task.signal.aborted) setCapture("idle");
    }
  }

  async function mic() {
    if (recording) return recorder.stop();
    if (capturing || locked || stale) return;
    // Barge-in: tapping mic while interviewer is speaking immediately interrupts playback
    stop();
    const id = ++captureId.current;
    interrupted.current = false;
    setCapture("asking");
    setError("");
    const ok = await recorder.start(
      (file) => void transcribe(file),
      (e) => {
        setCapture("idle");
        setError(voiceErrorMessage(e, english));
      },
      Math.min(180, remaining),
    );
    if (ok) setStartedAt(Date.now());
    if (id === captureId.current) setCapture((c) => (c === "asking" ? (ok ? "recording" : "idle") : c));
  }

  function cancel() {
    captureId.current++;
    recorder.cancel();
    upload.current?.abort();
    setCapture("idle");
    setError("");
  }

  async function transition(op: string) {
    setPendingConfirm(null);
    stop();
    let shouldSpeak = autoPlay;
    if ((op === "start" || op === "resume") && caps?.tts_configured && !autoPlay) {
      const unlocked = await player.unlock().catch(() => false);
      if (unlocked) {
        setAutoPlay(true);
        shouldSpeak = true;
      }
    }
    const result = await control(
      op,
      op === "start"
        ? {
            session_id: sessionId,
            duration_minutes: minutes,
            pressure: pressure === "stress" ? "realistic" : pressure === "gentle" ? "gentle" : "normal",
          }
        : {},
    );
    if (result && (op === "start" || op === "resume") && shouldSpeak && caps?.tts_configured) {
      void play(result);
    }
  }

  function exit() {
    if (capturing || session.busy) return;
    if (clip) {
      setPendingConfirm("exit");
      return;
    }
    setPendingConfirm(null);
    stop();
    onClose?.(room?.session_id);
  }

  const durations = [10, 15, 25].includes(defaultDurationMinutes) ? [10, 15, 25] : [15, 30, 45];
  const prompt = label("口述练习", "Voice Studio");
  const statusLine =
    orbState === "recording"
      ? label("正在收音 · 说完再点一次", "Listening · tap again when done")
      : orbState === "speaking"
        ? label("面试官正在提问 · 点麦克风可随时打断", "Interviewer speaking · tap mic to interrupt")
        : orbState === "thinking"
          ? capture === "transcribing"
            ? label("正在转写口述…", "Transcribing…")
            : label("面试官思考追问中…", "Thinking…")
          : active
            ? label("轮到你作答", "Your turn")
            : "";

  const audioNotReady = !demo && caps && (!caps.tts_configured || !caps.asr_configured);

  return (
    <dialog
      ref={dialog}
      className="cp-voice-pod"
      data-testid="voice-call-pod"
      data-orb-state={orbState}
      aria-label={prompt}
      onCancel={(event) => {
        event.preventDefault();
        if (pendingConfirm) {
          setPendingConfirm(null);
          return;
        }
        exit();
      }}
    >
      <div className="vp-content">
        <header className="vp-head">
          <span className="vp-head-title">
            <i className={`vp-status-dot is-${orbState}`} aria-hidden="true" />
            <span>{prompt}</span>
          </span>
            <span className="vp-head-clock" data-testid="voice-pod-clock">
              {room ? (room.status === "COMPLETED" ? label("练习结束", "Finished") : time(remaining)) : label("模拟面试", "Practice")}
            </span>
          <button
            type="button"
            disabled={capturing || session.busy}
            onClick={exit}
            data-testid="voice-pod-close-btn"
          >
            {label("退出", "Exit")}
          </button>
        </header>

        {!room && (
          <section className="vp-question vp-setup-stage">
            <div
              className="vp-orb-stage is-setup"
              data-testid="voice-pod-acoustic-orb"
              data-state="setup"
              role="img"
              aria-label={prompt}
            >
              <span className="vp-orb-ring vp-orb-ring--outer" />
              <span className="vp-orb-ring vp-orb-ring--inner" />
              <span className="vp-orb-core">
                <span className="vp-orb-bars" aria-hidden="true">
                  <i /><i /><i /><i /><i />
                </span>
              </span>
            </div>
            <small>{label("口述或打字作答", "Speak or type")}</small>
            <h2>{label("把想法说清楚。", "Talk it through.")}</h2>
            <p className="vp-setup-sub">
              {demo
                ? label("演示空间仅供浏览，切回个人工作台即可开始语音面。", "Switch to your personal workspace to practice.")
                : label("先按题单作答，可直接打字。结束后核对记录，确认后生成练习报告。", "Start with the question list. You can type your answers. Review and confirm them to generate a practice report.")}
            </p>
            {audioNotReady &&
              (inRouter ? (
                <Link
                  className="vp-setup-link"
                  to="/settings?tab=models&focus=tts"
                  data-testid="voice-pod-setup-audio-link"
                >
                  {label("配置真人音色与语音转写 →", "Configure natural voice & ASR →")}
                </Link>
              ) : (
                <a
                  className="vp-setup-link"
                  href="/settings?tab=models&focus=tts"
                  data-testid="voice-pod-setup-audio-link"
                >
                  {label("配置真人音色与语音转写 →", "Configure natural voice & ASR →")}
                </a>
              ))}
          </section>
        )}

        {room && state && (
          <section
            ref={question}
            className={`vp-question${room.status === "COMPLETED" ? " vp-question--report" : ""}`}
            aria-live="polite"
          >
            {room.status === "SUBMITTED" ? (
              <section className="vp-confirm-stage" data-testid="voice-pod-confirm-panel">
                <h2>{label("核对作答记录", "Review your answers")}</h2>
                <p>
                  {checks.length > 0 && label("可直接修改以下重点题的作答。", "Edit the selected answers below. ")}
                  {label(
                    "确认后，模型将根据作答和可用资料生成练习报告。成功后会同步到伴学记忆和训练计划。",
                    "Confirm to use your answers and available materials for a practice report. A successful report updates your coaching memory and training plan.",
                  )}
                </p>
                {checks.map((check, i) => (
                  <label key={check.order_no}>
                    {check.title}
                    <textarea
                      data-testid={"voice-pod-confirm-input-" + check.order_no}
                      value={check.transcript}
                      disabled={locked}
                      onChange={(event) =>
                        setChecks(checks.map((c, j) => (i === j ? { ...c, transcript: event.target.value } : c)))
                      }
                    />
                  </label>
                ))}
              </section>
            ) : room.status === "COMPLETED" ? (
              <VoiceBattleReportView
                report={
                  room.battle_report ?? {
                    exam_id: room.exam_id,
                    session_id: room.session_id,
                    valid_answer_count: state.turns_count ?? 0,
                  }
                }
                english={english}
                layout="modal"
                regenerating={session.busy}
                onRegenerate={() => void control("regenerate-report")}
                onStartCoach={() => {
                  stop();
                  onClose?.(room.session_id);
                }}
              />
            ) : (
              <>
                <div className="vp-call-hero">
                  <div
                    className={`vp-orb-stage is-${orbState}`}
                    data-testid="voice-pod-acoustic-orb"
                    data-state={orbState}
                    role="img"
                    aria-label={statusLine || prompt}
                  >
                    <span className="vp-orb-ring vp-orb-ring--outer" />
                    <span className="vp-orb-ring vp-orb-ring--inner" />
                    <span className="vp-orb-core">
                      <span className="vp-orb-bars" aria-hidden="true">
                        <i /><i /><i /><i /><i />
                      </span>
                    </span>
                  </div>
                  <div className="vp-call-meta">
                    {room.status !== "finishing" && (
                      <small className="vp-q-counter">
                        {label("第 " + (state.current_question_index + 1) + " 题", "Q" + (state.current_question_index + 1))} / {state.question_count}
                      </small>
                    )}
                    {statusLine && <span className="vp-call-status-pill">{statusLine}</span>}
                  </div>
                </div>

                <div className="vp-subtitle-card">
                  <h2 data-testid="voice-pod-subtitle-box" data-blurred={String(hidden)}>
                    {hidden
                      ? label("字幕已收起", "Subtitles hidden")
                      : renderFormattedSubtitle(subtitle || label("题单已答完", "All questions answered"))}
                  </h2>

                  {active && (
                    <div className="vp-row vp-sub-tools">
                      {caps?.tts_configured && (
                        <button
                          type="button"
                          data-testid="voice-pod-play-btn"
                          disabled={capturing || locked}
                          onClick={() => {
                            if (playing) stop();
                            else void play(room, true);
                          }}
                        >
                          {playing ? label("停止播报", "Stop") : label("重听题目", "Replay")}
                        </button>
                      )}
                      <button
                        type="button"
                        data-testid="voice-pod-veil-toggle"
                        onClick={() => setHidden(!hidden)}
                      >
                        {hidden ? label("显示字幕", "Show") : label("隐藏字幕", "Hide")}
                      </button>
                      <button
                        type="button"
                        disabled={locked || capturing || stale || state.hint_requested || remaining === 0}
                        data-testid="voice-pod-stuck-btn"
                        onClick={() => {
                          stop();
                          void send(emptyAnswer, true);
                        }}
                      >
                        {label("给我提示", "Hint")}
                      </button>
                    </div>
                  )}
                </div>

                {room.status !== "finishing" && room.exhibit && <Exhibit item={room.exhibit} />}
                {state.hint && (
                  <p className="vp-hint-box" data-testid="voice-pod-stuck-hint">
                    {state.hint}
                  </p>
                )}
                {degraded && (
                  <p data-testid="voice-pod-degrade-badge">
                    {reasons[room.degraded_reason ?? ""] || reasons.upstream}
                    {label("，可按题单继续练习。", ". Continue with the question list.")}
                  </p>
                )}
                {room.status === "paused" && <p>{label("已暂停，计时已停止。", "Paused. Clock stopped.")}</p>}
                {active && !remaining && <p>{label("时间已到。", "Time is up.")}</p>}
              </>
            )}
          </section>
        )}

        <div className="vp-actions">
          {pendingConfirm && (
            <div
              className="vp-confirm-bar"
              role="alertdialog"
              aria-label={
                pendingConfirm === "exit"
                  ? label("确认放弃未转写录音并退出", "Confirm discarding recording")
                  : label("确认丢弃草稿并结束练习", "Confirm discarding draft")
              }
              data-testid={`voice-pod-confirm-${pendingConfirm}`}
            >
              <p className="vp-confirm-bar__copy">
                {pendingConfirm === "exit"
                  ? label("退出后未转写的录音会被丢弃。", "Your unsent recording will be discarded if you exit.")
                  : label("还有未发送的回答草稿，确认丢弃并结束？", "You have an unsent draft. Discard it and end?")}
              </p>
              <div className="vp-confirm-bar__actions">
                <button
                  type="button"
                  className="vp-confirm-bar__cancel"
                  data-testid="voice-pod-confirm-cancel-btn"
                  onClick={() => setPendingConfirm(null)}
                >
                  {pendingConfirm === "exit"
                    ? label("留在练习", "Stay")
                    : label("返回编辑", "Keep editing")}
                </button>
                <button
                  type="button"
                  className="vp-confirm-bar__danger"
                  data-testid="voice-pod-confirm-proceed-btn"
                  onClick={() => {
                    const action = pendingConfirm;
                    setPendingConfirm(null);
                    if (action === "exit") {
                      stop();
                      onClose?.(room?.session_id);
                    } else {
                      void transition("finish");
                    }
                  }}
                >
                  {pendingConfirm === "exit"
                    ? label("放弃录音并退出", "Discard & exit")
                    : label("丢弃草稿并结束", "Discard & end")}
                </button>
              </div>
            </div>
          )}
          {room?.status === "SUBMITTED" && (
            <button
              type="button"
              className={primary}
              data-testid="voice-pod-confirm-submit-btn"
              disabled={locked}
              onClick={() =>
                void control("confirm-transcript", {
                  confirmations: checks.map(({ order_no, transcript }) => ({ order_no, transcript })),
                })
              }
            >
              {session.busy
                ? label("正在生成报告…", "Generating report…")
                : label("确认并生成报告", "Confirm and generate report")}
            </button>
          )}
          {error && <p role="alert">{error}</p>}
          {!demo && !session.ready && !session.busy && (
            <button type="button" className={primary} onClick={session.reload}>
              {label("重新同步", "Reconnect")}
            </button>
          )}
          {pending && !session.busy && (
            <button
              type="button"
              className={primary}
              data-testid="voice-pod-retry-turn"
              onClick={() =>
                void session.retry()?.then((result) => {
                  if (result) setTyping(false);
                })
              }
            >
              {label("重试本轮", "Retry this turn")}
            </button>
          )}

          {!room && !demo && session.ready && (
            <>
              <div className="vp-row vp-duration-strip">
                {durations.map((m) => (
                  <button
                    key={m}
                    type="button"
                    aria-pressed={minutes === m}
                    disabled={locked}
                    data-testid={"voice-pod-duration-" + m}
                    onClick={() => setMinutes(m)}
                  >
                    {m}
                    {label(" 分钟", " min")}
                  </button>
                ))}
              </div>
              <button
                className={primary}
                type="button"
                data-testid="voice-pod-start-btn"
                disabled={locked || busy}
                onClick={() => void transition("start")}
              >
                {label("开始语音面试", "Start voice interview")}
              </button>
            </>
          )}

          {room && state && (active || room.status === "paused" || room.status === "finishing") && (
            <>
              {stale && (
                <p role="alert">
                  {label("题目已更新，请先复制旧草稿再清除。", "Question changed. Copy previous draft before clearing.")}
                </p>
              )}
              {active && editing && (
                <textarea
                  aria-label={label("我的回答", "My answer")}
                  ref={textArea}
                  data-testid="voice-pod-review-textarea"
                  value={draft.transcript}
                  readOnly={locked || capturing || stale}
                  placeholder={label("输入回答，确认后发送", "Type your answer")}
                  maxLength={12000}
                  onChange={(e) => edit({ ...draft, transcript: e.target.value })}
                />
              )}
              {active && !locked && !stale && (remaining > 0 || capturing) && (
                <>
                  {clip && !capturing && !editing && (
                    <button type="button" data-testid="voice-pod-retry-asr" onClick={() => void transcribe(clip)}>
                      {label("重试转写", "Retry transcription")}
                    </button>
                  )}
                  {!editing && !capturing && (
                    <div className="vp-row vp-pref-pills">
                      {caps?.asr_configured && (
                        <button
                          type="button"
                          data-testid="voice-pod-review-toggle"
                          aria-pressed={review}
                          onClick={() => setReview(!review)}
                        >
                          {review ? label("发送前确认", "Review first") : label("说完直接发", "Auto-send")}
                        </button>
                      )}
                      {caps?.tts_configured && (
                        <button
                          type="button"
                          aria-pressed={autoPlay}
                          onClick={() => {
                            if (autoPlay) {
                              stop();
                              setAutoPlay(false);
                            } else {
                              void player.unlock().then((ok) => {
                                if (ok) setAutoPlay(true);
                                else setError(voiceErrorMessage(new VoiceMediaError("blocked"), english));
                              });
                            }
                          }}
                        >
                          {autoPlay ? label("自动播报：开", "Auto-play: On") : label("自动播报：关", "Auto-play: Off")}
                        </button>
                      )}
                    </div>
                  )}

                  {capturing || (!editing && caps?.asr_configured) ? (
                    <button
                      type="button"
                      className={`${primary} vp-mic-cta${recording ? " is-recording" : ""}${playing ? " is-bargein" : ""}`}
                      data-testid="voice-pod-mic-btn"
                      disabled={capturing && !recording}
                      onClick={() => void mic()}
                    >
                      {recording
                        ? label("说完发送", "Done") + " · " + time(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)))
                        : capture === "asking"
                          ? label("正在开启麦克风…", "Opening mic…")
                          : capture === "transcribing"
                            ? label("正在整理口述…", "Transcribing…")
                            : playing
                              ? label("点击打断并开口", "Tap to interrupt & speak")
                              : label("点击开始回答", "Tap to speak")}
                    </button>
                  ) : editing ? (
                    <button
                      type="button"
                      className={primary}
                      data-testid="voice-pod-confirm-send-btn"
                      disabled={!draft.transcript.trim()}
                      onClick={() => void submit(draft)}
                    >
                      {label("确认发送", "Send answer")}
                    </button>
                  ) : (
                    <div className="vp-no-asr-hint">
                      {inRouter ? (
                        <Link to="/settings?tab=models&focus=asr" className="vp-setup-link">
                          {label("未配置语音转写 · 去设置 →", "Speech recognition is off · Settings →")}
                        </Link>
                      ) : (
                        <a href="/settings?tab=models&focus=asr" className="vp-setup-link">
                          {label("未配置语音转写 · 去设置 →", "Speech recognition is off · Settings →")}
                        </a>
                      )}
                      <button
                        type="button"
                        data-testid="voice-pod-type-btn"
                        disabled={locked || !remaining}
                        className={primary}
                        onClick={() => {
                          stop();
                          setTyping(true);
                          window.requestAnimationFrame?.(() => textArea.current?.focus());
                        }}
                      >
                        {label("打字回答", "Type answer")}
                      </button>
                    </div>
                  )}
                </>
              )}

              {room.status === "paused" && (
                <button
                  type="button"
                  data-testid="voice-pod-resume-btn"
                  className={primary}
                  disabled={locked}
                  onClick={() => void transition("resume")}
                >
                  {label("继续练习", "Resume")}
                </button>
              )}

              <div className="vp-row vp-bottom-controls">
                {capturing ? (
                  <button type="button" onClick={cancel}>
                    {label("取消录音", "Cancel")}
                  </button>
                ) : (
                  <>
                    {active && !editing && caps?.asr_configured && (
                      <button
                        type="button"
                        data-testid="voice-pod-type-btn"
                        disabled={locked || !remaining}
                        onClick={() => {
                          stop();
                          setTyping(true);
                          window.requestAnimationFrame?.(() => textArea.current?.focus());
                        }}
                      >
                        {label("打字回答", "Type")}
                      </button>
                    )}
                    {active && editing && (
                      <button
                        type="button"
                        disabled={locked}
                        onClick={() => {
                          edit(emptyAnswer);
                          setTyping(false);
                        }}
                      >
                        {label("清除草稿", "Clear")}
                      </button>
                    )}
                    {active && (
                      <button
                        type="button"
                        data-testid="voice-pod-pause-btn"
                        disabled={locked}
                        onClick={() => void transition("pause")}
                      >
                        {label("暂停", "Pause")}
                      </button>
                    )}
                    {active && canExtend && (
                      <button
                        type="button"
                        data-testid="voice-pod-extend-btn"
                        disabled={locked}
                        onClick={() => void transition("extend")}
                      >
                        {label("+10 分钟", "+10m")}
                      </button>
                    )}
                    <button
                      type="button"
                      data-testid="voice-pod-finish-btn"
                      disabled={locked}
                      onClick={() => {
                        if (draft.transcript || clip) {
                          setPendingConfirm("finish");
                          return;
                        }
                        setPendingConfirm(null);
                        void transition("finish");
                      }}
                    >
                      {label("结束并复盘", "End & review")}
                    </button>
                  </>
                )}
              </div>
            </>
          )}
          {session.busy && room?.status !== "SUBMITTED" && <p role="status">{label("正在同步…", "Syncing…")}</p>}
        </div>
      </div>
    </dialog>
  );
}
