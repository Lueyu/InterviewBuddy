import { useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, api, normalizeError } from "../../api/client";
import { invalidateExamState } from "../../query/client";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { ConfirmDialog } from "../kit/MotionFeedback";
import { TactileButton } from "../kit/TactileControls";
import {
  CANONICAL_FORMATS,
  canonicalFormat,
  chatHref,
  errorMessage,
  examHref,
  formatLabel,
  positiveId,
  studyNoteHref,
  useCopy,
  type Attempt,
  type CanonicalQuestionFormat,
} from "./examState";

export function ExamReadyGate({
  attempt,
  onStarted,
  onRefresh,
  routeSession,
}: {
  attempt: Attempt;
  onStarted: (started: Attempt) => void;
  onRefresh?: () => Promise<Attempt | undefined>;
  routeSession?: number;
}) {
  const copy = useCopy();
  const navigate = useNavigate();
  const [starting, setStarting] = useState(false);
  const [aborting, setAborting] = useState(false);
  const [confirmAbort, setConfirmAbort] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const busyRef = useRef(false);

  const originSessionId = positiveId(attempt.origin_session_id) ?? routeSession;
  const backHref = attempt.source_note_id
    ? studyNoteHref(attempt.source_note_id, { originSessionId, tab: "read" })
    : originSessionId
      ? chatHref(originSessionId)
      : examHref(undefined, false);
  const backLabel = attempt.source_note_id
    ? copy("返回讲义", "Back to lesson")
    : originSessionId
      ? copy("返回对话", "Return to chat")
      : copy("返回组卷", "Back to exam setup");

  const formatCounts = useMemo(() => {
    const counts = new Map<CanonicalQuestionFormat, number>();
    for (const q of attempt.questions) {
      const fmt = canonicalFormat(q.answer_format ?? q.qtype);
      counts.set(fmt, (counts.get(fmt) ?? 0) + 1);
    }
    return CANONICAL_FORMATS.filter((fmt) => (counts.get(fmt) ?? 0) > 0).map((fmt) => ({
      format: fmt,
      count: counts.get(fmt) ?? 0,
    }));
  }, [attempt.questions]);

  const durationMinutes = Math.max(1, attempt.duration_minutes || 30);
  const isAiLive = attempt.source === "ai_live" || attempt.questions.some((q) => q.ai_live);

  const handleStart = async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setStarting(true);
    setError(null);
    try {
      const started = await api.post<Attempt>(`/exams/${attempt.id}/start`, {});
      invalidateExamState();
      onStarted(started);
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 409 && onRefresh) {
        const latest = await onRefresh();
        if (latest && latest.status !== "CREATED") return;
      }
      setError(normalizeError(failure, errorMessage(failure)));
    } finally {
      busyRef.current = false;
      setStarting(false);
    }
  };

  const handleAbort = async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setAborting(true);
    setError(null);
    try {
      await api.post(`/exams/${attempt.id}/abort`, {});
      invalidateExamState();
      setConfirmAbort(false);
      navigate(examHref(undefined, false, originSessionId), { replace: true });
    } catch (failure) {
      setConfirmAbort(false);
      if (failure instanceof ApiError && failure.status === 409 && onRefresh) {
        const latest = await onRefresh();
        if (latest && latest.status !== "CREATED") return;
      }
      setError(normalizeError(failure, errorMessage(failure)));
    } finally {
      busyRef.current = false;
      setAborting(false);
    }
  };

  return (
    <main className="ia-exam-page cp-exam-ready-page">
      <div className="cp-exam-ready-nav">
        <Link className="cp-exam-ready-back" to={backHref}>
          <Icon name="arrow-left" size={14} />
          <span>{backLabel}</span>
        </Link>
      </div>

      <section
        className="ia-exam-card cp-exam-ready-card"
        data-testid="exam-ready-gate"
        aria-label={copy("考前准备", "Exam ready to start")}
      >
        <div className="cp-exam-ready-badges">
          <span className="cp-exam-ready-status" data-testid="exam-ready-timer-status">
            <Icon name="clock" size={13} />
            <span>{copy("试卷已就绪 · 尚未开始计时", "Paper ready · Timer paused")}</span>
          </span>
          <span className="cp-exam-meta-pill">
            {attempt.kind === "practice"
              ? copy("自由练习卷", "Practice")
              : copy("正式测评", "Formal assessment")}
          </span>
          {isAiLive ? (
            <span className="cp-exam-meta-pill is-live">
              <Icon name="sparkles" size={12} />
              <span>{copy("AI 实时出卷", "AI Live")}</span>
            </span>
          ) : null}
          {attempt.exam_phase === "pre" ? (
            <span className="cp-exam-meta-pill">{copy("学前测", "Pre-test")}</span>
          ) : attempt.exam_phase === "post" ? (
            <span className="cp-exam-meta-pill">{copy("迁移后测", "Transfer post-test")}</span>
          ) : null}
        </div>

        <h1 className="cp-exam-ready-title">{attempt.title}</h1>

        <dl className="cp-exam-ready-metrics cp-tabular">
          <div className="cp-exam-ready-metric">
            <dt>{copy("题目数量", "Questions")}</dt>
            <dd>{copy(`${attempt.questions.length} 题`, `${attempt.questions.length}`)}</dd>
          </div>
          <div className="cp-exam-ready-metric">
            <dt>{copy("作答限时", "Time limit")}</dt>
            <dd>{copy(`${durationMinutes} 分钟`, `${durationMinutes} min`)}</dd>
          </div>
          <div className="cp-exam-ready-metric">
            <dt>{copy("计时状态", "Timer")}</dt>
            <dd>{copy("开考后启动", "Starts on click")}</dd>
          </div>
        </dl>

        {formatCounts.length > 0 ? (
          <div className="cp-exam-ready-formats" aria-label={copy("题型分布", "Question formats")}>
            {formatCounts.map(({ format, count }) => (
              <span key={format} className="cp-exam-ready-format-chip cp-tabular">
                {formatLabel(format, copy)} ×{count}
              </span>
            ))}
          </div>
        ) : null}

        {attempt.selection_reason ? (
          <p className="cp-exam-ready-reason">{attempt.selection_reason}</p>
        ) : null}

        <div className="cp-exam-ready-notice" role="note">
          <p>
            {copy(
              "试卷已生成并安全暂存，当前不会自动计时或过期。点击下方「开始考试」进入考场后才会正式启动倒计时；开考后中途离开考场计时不会暂停。",
              "Your paper is saved and not being timed yet. Countdown starts only after you click Start Exam; once started, leaving the page will not pause the clock.",
            )}
          </p>
        </div>

        {error ? <ErrorNotice error={error} compact /> : null}

        <div className="ia-exam-actions cp-exam-ready-actions">
          <TactileButton
            type="button"
            variant="primary"
            size="md"
            data-testid="start-exam-btn"
            disabled={starting || aborting}
            onClick={() => void handleStart()}
          >
            {starting
              ? copy("正在进入考场…", "Starting exam…")
              : copy(
                  `开始考试（限时 ${durationMinutes} 分钟） →`,
                  `Start Exam (${durationMinutes} min) →`,
                )}
          </TactileButton>

          <Link className="ia-exam-button" to={backHref}>
            {copy("稍后再考", "Later")}
          </Link>

          <button
            type="button"
            className="ia-exam-text-button cp-exam-ready-abort"
            data-testid="abort-created-exam-btn"
            disabled={starting || aborting}
            onClick={() => setConfirmAbort(true)}
          >
            {copy("放弃试卷", "Discard paper")}
          </button>
        </div>
      </section>

      <ConfirmDialog
        open={confirmAbort}
        title={copy("确认放弃这份未开始试卷？", "Discard this unstarted paper?")}
        description={copy(
          "放弃后本套试卷将关闭且无法恢复，不会计入任何成绩或能力画像。",
          "Discarding closes this paper permanently and leaves your profile untouched.",
        )}
        confirmLabel={aborting ? copy("正在放弃…", "Discarding…") : copy("确认放弃", "Discard")}
        cancelLabel={copy("保留试卷", "Keep paper")}
        onConfirm={() => void handleAbort()}
        onCancel={() => {
          if (!aborting) setConfirmAbort(false);
        }}
      />
    </main>
  );
}
