import { Fragment, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import type { InterviewerPressure } from "../chat/model";
import { VoiceMediaError, VoicePlayer, VoiceRecorder, speakText, transcribeClip, voiceErrorMessage } from "./voiceMedia";
import { emptyAnswer, usePracticeSession, type Answer, type Check, type Practice } from "./usePracticeSession";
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
  return <details data-testid="voice-pod-exhibit-card" open>
    <summary>{item.title}</summary>
    {item.summary && <p>{item.summary}</p>}
    {item.rows && <div className="vp-table"><table>
      <thead><tr>{item.columns?.map((col, i) => <th key={i}>{col}</th>)}</tr></thead>
      <tbody>{item.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody>
    </table></div>}
    {item.lines && <pre>{item.lines.map((l) => l.code).join("\n")}</pre>}
    {item.points?.map((point, i) => <p key={i}>
      {Array.isArray(point) ? point.join(" · ") : [point.label, point.value, item.unit, point.delta].filter(v => v != null).join(" ")}
    </p>)}
  </details>;
}

export function VoiceCallPod({ sessionId, defaultDurationMinutes = 30, pressure, busy, english = false, onClose }: Props) {
  const label = (zh: string, en: string) => english ? en : zh;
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
  const [checks, setChecks] = useState<Check[]>([]);
  const [player] = useState(() => new VoicePlayer());
  const [recorder] = useState(() => new VoiceRecorder());
  const dialog = useRef<HTMLDialogElement>(null);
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
  const play = useCallback(async (room: Practice, gesture = false) => {
    if (!room.interviewer_text || document.visibilityState === "hidden") return;
    const id = ++playId.current;
    setPlaying(true);
    setError("");
    try {
      if (gesture && !(await player.unlock())) throw new VoiceMediaError("blocked");
      if (playId.current !== id) return;
      await player.play(signal => speakText(room.interviewer_text, signal),
        [room.session_id, room.state.version, room.interviewer_text].join("/"));
    } catch (e) {
      if (playId.current === id) {
        setError(voiceErrorMessage(e, english));
        setAutoPlay(false);
        setHidden(false);
      }
    } finally {
      if (playId.current === id) setPlaying(false);
    }
  }, [english, player, setError]);

  useEffect(() => {
    const node = dialog.current;
    node?.showModal?.();
    function interrupt() {
      if (document.visibilityState !== "hidden") return;
      stop();
      setHidden(false);
      interrupted.current = true;
      recorder.stop();
      setCapture(current => current === "asking" ? "idle" : current);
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
  }, [room]);

  async function submit(answer: Answer) {
    stop();
    const accepted = await send(answer);
    if (accepted) {
      setTyping(false);
      setClip(undefined);
      if (autoPlay) void play(accepted);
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
      const answer = { transcript: result.text, raw_transcript: result.raw_transcript || result.text, corrections: result.corrections };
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
    stop();
    const id = ++captureId.current;
    interrupted.current = false;
    setCapture("asking");
    setError("");
    const ok = await recorder.start(file => void transcribe(file), e => {
      setCapture("idle");
      setError(voiceErrorMessage(e, english));
    }, Math.min(180, remaining));
    if (ok) setStartedAt(Date.now());
    if (id === captureId.current) setCapture(c => c === "asking" ? (ok ? "recording" : "idle") : c);
  }

  function cancel() {
    captureId.current++;
    recorder.cancel();
    upload.current?.abort();
    setCapture("idle");
    setError("");
  }

  async function transition(op: string) {
    stop();
    const result = await control(op, op === "start" ? {
      session_id: sessionId, duration_minutes: minutes,
      pressure: pressure === "stress" ? "realistic" : pressure === "gentle" ? "gentle" : "normal",
    } : {});
    if (result && (op === "start" || op === "resume") && autoPlay) void play(result);
  }

  function exit() {
    if (capturing || session.busy) return;
    if (clip && !window.confirm(label("退出后未转写的录音会被丢弃，仍要退出吗？", "Discard the unsent recording?"))) return;
    stop();
    onClose?.(room?.session_id);
  }

  const durations = [10, 25].includes(defaultDurationMinutes) ? [10, 15, 25] : [15, 30, 45];
  const prompt = label("口述练习", "Voice practice");
  return <dialog ref={dialog} className="cp-voice-pod" data-testid="voice-call-pod" aria-label={prompt}
    onCancel={event => { event.preventDefault(); exit(); }}>
    <div className="vp-content">
      <header className="vp-head">
        <span>{prompt}</span>
        <span data-testid="voice-pod-clock">{room ? time(remaining) : label("不计分", "Unscored")}</span>
        <button type="button" disabled={capturing || session.busy} onClick={exit} data-testid="voice-pod-close-btn">{label("退出", "Exit")}</button>
      </header>
      {!room && <section className="vp-question">
        <small>{label("模拟面试  /  练习", "Mock interview  /  Practice")}</small>
        <h2>{label("把想法说清楚。", "Talk it through.")}</h2>
        <p>{demo ? label("演示空间仅供浏览，登录后即可练习。", "Sign in to practice outside the read-only demo.")
          : label("可用语音或文字回答。练习不会计入正式成绩。", "Speak or type. Practice does not count towards your scores.")}</p>
      </section>}
      {room && state && <section className="vp-question" aria-live="polite">
        {room.status === "SUBMITTED" ? <section data-testid="voice-pod-confirm-panel">
          <h2>{label("核对练习记录", "Review practice")}</h2>
          <p>{label("确认后仅保存练习记录。空白题会标为未回答。", "This saves practice only. Empty answers remain unanswered.")}</p>
          {checks.map((check, i) => <label key={check.order_no}>{check.title}
            <textarea data-testid={"voice-pod-confirm-input-" + check.order_no} value={check.transcript} disabled={locked}
              onChange={event => setChecks(checks.map((c, j) => i === j ? { ...c, transcript: event.target.value } : c))} />
          </label>)}
          <button type="button" className={primary} data-testid="voice-pod-confirm-submit-btn" disabled={locked}
            onClick={() => void control("confirm-transcript", { confirmations: checks.map(({ order_no, transcript }) => ({ order_no, transcript })) })}>
            {label("确认练习记录", "Confirm practice")}
          </button>
        </section> : room.status === "COMPLETED" ? <section data-testid="voice-pod-battle-report">
          <h2>{label("练习已完成", "Practice complete")}</h2>
          <p>{label("本场为练习，未做独立测评，不更新能力画像。", "Practice only. No score or skills update.")}</p>
          <p>
            {label("有效作答轮次", "Answered turns")} · {room.battle_report?.valid_answer_count ?? 0}
            {(room.battle_report?.calibration_results?.length ?? 0) > 0 &&
              (room.battle_report?.calibration_results?.length ?? 0) !== (room.battle_report?.valid_answer_count ?? 0)
              ? label(
                  `（含开场与追问；已核对结构化题 ${room.battle_report?.calibration_results?.length ?? 0} 题）`,
                  ` (incl. opening/follow-ups; ${room.battle_report?.calibration_results?.length ?? 0} structured items confirmed)`,
                )
              : ""}
          </p>
          {room.battle_report?.calibration_results?.map(q => <details key={q.order_no}>
            <summary>{q.title}</summary><p>{q.transcript || label("未回答", "Unanswered")}</p>
          </details>)}
          <p data-testid="voice-pod-cost-summary">{label("本场费用未知", "Cost unknown")}</p>
        </section> : <>
          {room.status !== "finishing" && <small>{label("第 " + (state.current_question_index + 1) + " 题", "Question " + (state.current_question_index + 1))} / {state.question_count}</small>}
          <h2 data-testid="voice-pod-subtitle-box" data-blurred={String(hidden)}>
            {hidden ? label("字幕已隐藏", "Subtitles hidden") : renderFormattedSubtitle(subtitle || label("题单已答完", "All questions answered"))}
          </h2>
          {active && <div className="vp-row">
            {caps?.tts_configured && <button type="button" data-testid="voice-pod-play-btn" disabled={capturing || locked}
              onClick={() => { if (playing) stop(); else void play(room, true); }}>
              {playing ? label("停止播放", "Stop") : label("播放题目", "Play question")}
            </button>}
            <button type="button" data-testid="voice-pod-veil-toggle" onClick={() => setHidden(!hidden)}>{hidden ? label("显示字幕", "Show") : label("隐藏字幕", "Hide")}</button>
            <button type="button" disabled={locked || capturing || stale || state.hint_requested || remaining === 0}
              data-testid="voice-pod-stuck-btn" onClick={() => { stop(); void send(emptyAnswer, true); }}>
              {label("给我提示", "Hint")}
            </button>
          </div>}
          {room.status !== "finishing" && room.exhibit && <Exhibit item={room.exhibit} />}
          {state.hint && <p data-testid="voice-pod-stuck-hint">{state.hint}</p>}
          {degraded && <p data-testid="voice-pod-degrade-badge">
            {reasons[room.degraded_reason ?? ""] || reasons.upstream}{label("，可按题单继续练习。", ". Continue with the question list.")}
          </p>}
          {room.status === "paused" && <p>{label("已暂停，计时已停止。", "Paused. The clock is stopped.")}</p>}
          {active && !remaining && <p>{label("时间已到。", "Time is up.")}</p>}
        </>}
      </section>}
      <div className="vp-actions">
        {error && <p role="alert">{error}</p>}
        {!demo && !session.ready && !session.busy && <button type="button" className={primary} onClick={session.reload}>
          {label("重新同步", "Reconnect")}
        </button>}
        {pending && !session.busy && <button type="button" className={primary} data-testid="voice-pod-retry-turn"
          onClick={() => void session.retry()?.then(result => { if (result) setTyping(false); })}>{label("重试本轮", "Retry this turn")}</button>}
        {!room && !demo && session.ready && <>
          <div className="vp-row">{durations.map(m => <button key={m} type="button" aria-pressed={minutes === m} disabled={locked}
            data-testid={"voice-pod-duration-" + m} onClick={() => setMinutes(m)}>{m}{label(" 分钟", " min")}</button>)}</div>
          <button className={primary} type="button" data-testid="voice-pod-start-btn" disabled={locked || busy} onClick={() => void transition("start")}>
            {label("开始练习", "Start practice")}
          </button>
          <p>{label("录音由语音服务转写，文字用于生成追问。开启播报会将题目发给语音服务。", "Audio is sent for transcription and text for follow-ups. Playback sends the question to the speech provider.")}</p>
        </>}
        {room && state && (active || room.status === "paused" || room.status === "finishing") && <>
          {stale && <p role="alert">{label("题目已更新。请先复制旧草稿，再清除。", "Question changed. Copy the previous draft before clearing it.")}</p>}
          {active && editing && <textarea aria-label={label("我的回答", "My answer")} ref={textArea}
            data-testid="voice-pod-review-textarea" value={draft.transcript} readOnly={locked || capturing || stale}
            placeholder={label("输入回答，确认后发送", "Type your answer")} maxLength={12000}
            onChange={e => edit({ ...draft, transcript: e.target.value })} />}
          {active && !locked && !stale && (remaining > 0 || capturing) && <>
            {clip && !capturing && !editing && <button type="button" data-testid="voice-pod-retry-asr" onClick={() => void transcribe(clip)}>
              {label("重试转写", "Retry transcription")}
            </button>}
            {!editing && !capturing && <div className="vp-row">
              {caps?.asr_configured && <button type="button" data-testid="voice-pod-review-toggle" aria-pressed={review} onClick={() => setReview(!review)}>
                {review ? label("发送前确认", "Review first") : label("说完直接发", "Send directly")}
              </button>}
              {caps?.tts_configured && <button type="button" aria-pressed={autoPlay} onClick={() => {
                if (autoPlay) { stop(); setAutoPlay(false); }
                else void player.unlock().then(ok => {
                  if (ok) setAutoPlay(true);
                  else setError(voiceErrorMessage(new VoiceMediaError("blocked"), english));
                });
              }}>{autoPlay ? label("自动播报", "Auto-play") : label("仅看字幕", "Text only")}</button>}
            </div>}
            {capturing || (!editing && caps?.asr_configured) ? <button type="button" className={primary} data-testid="voice-pod-mic-btn"
              disabled={capturing && !recording} onClick={() => void mic()}>
              {recording ? label("说完", "Done") + " · " + time(Math.max(0, Math.floor((Date.now() - startedAt) / 1000))) : capture === "asking" ? label("等待麦克风…", "Waiting…") :
                capture === "transcribing" ? label("正在转写…", "Transcribing…") : label("点击说", "Tap to speak")}
            </button> : editing ? <button type="button" className={primary} data-testid="voice-pod-confirm-send-btn"
              disabled={!draft.transcript.trim()} onClick={() => void submit(draft)}>{label("确认发送", "Send answer")}</button>
              : <p>{label("转写暂不可用，请打字回答。", "Transcription unavailable. Type your answer.")}</p>}
          </>}
          {room.status === "paused" && <button type="button" data-testid="voice-pod-resume-btn" className={primary} disabled={locked}
            onClick={() => void transition("resume")}>{label("继续练习", "Resume")}</button>}
          <div className="vp-row">
            {capturing ? <button type="button" onClick={cancel}>{label("取消录音", "Cancel")}</button> : <>
              {active && !editing && <button type="button" data-testid="voice-pod-type-btn" disabled={locked || !remaining}
                className={!caps?.asr_configured ? primary : ""} onClick={() => {
                  stop(); setTyping(true); window.requestAnimationFrame?.(() => textArea.current?.focus());
                }}>{label("打字回答", "Type answer")}</button>}
              {active && editing && <button type="button" disabled={locked} onClick={() => { edit(emptyAnswer); setTyping(false); }}>
                {label("清除草稿", "Clear draft")}
              </button>}
              {active && <button type="button" data-testid="voice-pod-pause-btn" disabled={locked} onClick={() => void transition("pause")}>{label("暂停", "Pause")}</button>}
              {active && canExtend && <button type="button" data-testid="voice-pod-extend-btn" disabled={locked} onClick={() => void transition("extend")}>{label("延长 10 分钟", "+10 min")}</button>}
              <button type="button" data-testid="voice-pod-finish-btn" disabled={locked} onClick={() => {
                if ((draft.transcript || clip) && !window.confirm(label("还有未发送的内容，仍要结束吗？", "Finish without sending your draft?"))) return;
                void transition("finish");
              }}>{label("结束", "Finish")}</button>
            </>}
          </div>
        </>}
        {session.busy && <p role="status">{label("正在同步练习记录…", "Syncing practice…")}</p>}
      </div>
    </div>
  </dialog>;
}
