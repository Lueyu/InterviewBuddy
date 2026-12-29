import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import type { BackgroundTaskItem } from "../../api/client";
import { useLocale } from "../../i18n";
import { ErrorNotice } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { useTaskCenter } from "./TaskCenterContext";

export function formatClock(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export function formatTimeoutBudget(seconds: number): string {
  if (!seconds || seconds <= 0) return "--:--";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function useLiveElapsedMs(task: BackgroundTaskItem): number {
  const active = task.status === "queued" || task.status === "running";
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);

  if (!active) return task.elapsed_ms;
  const anchor = task.started_at || task.created_at;
  if (!anchor) return task.elapsed_ms;
  const parsed = Date.parse(anchor);
  if (!Number.isFinite(parsed)) return task.elapsed_ms;
  return Math.max(task.elapsed_ms, now - parsed);
}

export function InlineExamTaskCard({
  task,
  compact = false,
  onToggleCompact,
  onRetried,
}: {
  task: BackgroundTaskItem;
  compact?: boolean;
  onToggleCompact?: (nextCompact: boolean) => void;
  onRetried?: (spawned: BackgroundTaskItem) => void;
}) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const { openDrawer, cancelTaskById, retryTaskById, dismissTaskById, fallbackToAuditedBank } = useTaskCenter();

  const [thinkingExpanded, setThinkingExpanded] = useState(true);
  const [busyAction, setBusyAction] = useState<"cancel" | "retry" | "bank" | "dismiss" | null>(null);
  const logRef = useRef<HTMLDivElement | null>(null);

  const elapsedMs = useLiveElapsedMs(task);
  const isActive = task.status === "queued" || task.status === "running";
  const isCompleted = task.status === "completed";
  const isFailed = task.status === "failed";
  const isCancelled = task.status === "cancelled";

  useEffect(() => {
    const el = logRef.current;
    if (!el || !thinkingExpanded) return;
    el.scrollTop = el.scrollHeight;
  }, [task.thinking_log.length, thinkingExpanded]);

  async function handleCancel() {
    setBusyAction("cancel");
    try {
      await cancelTaskById(task.id);
    } finally {
      setBusyAction(null);
    }
  }

  async function handleRetry() {
    setBusyAction("retry");
    try {
      const spawned = await retryTaskById(task.id);
      if (spawned) onRetried?.(spawned);
    } finally {
      setBusyAction(null);
    }
  }

  async function handleFallbackBank() {
    setBusyAction("bank");
    try {
      await fallbackToAuditedBank(task);
    } finally {
      setBusyAction(null);
    }
  }

  async function handleDismiss() {
    setBusyAction("dismiss");
    try {
      await dismissTaskById(task.id);
    } finally {
      setBusyAction(null);
    }
  }

  // Auto-collapsed 1-line background bar (e.g. after user sent another chat message while generating)
  if (compact && isActive) {
    return (
      <div
        className="cp-exam-task-compact"
        data-testid="inline-exam-task-compact"
        data-task-id={task.id}
        role="status"
      >
        <div className="cp-exam-task-compact-left">
          <span className="cp-pulse-dot is-running" aria-hidden="true" />
          <strong className="cp-exam-task-compact-title">{task.title}</strong>
          <span className="cp-task-pill is-running cp-tabular">
            {task.completed_count}/{task.target_count}
            {task.retry_round > 0
              ? label(` · 补题 ${task.retry_round}/${task.max_retry_rounds}`, ` · Repair ${task.retry_round}/${task.max_retry_rounds}`)
              : ""}
          </span>
          <span className="cp-task-clock cp-tabular">
            {formatClock(elapsedMs)} / {formatTimeoutBudget(task.timeout_seconds)}
          </span>
        </div>
        <div className="cp-exam-task-compact-actions">
          {onToggleCompact && (
            <button
              type="button"
              className="cp-task-link-btn"
              onClick={() => onToggleCompact(false)}
            >
              {label("展开进度", "Expand")}
            </button>
          )}
          <button
            type="button"
            className="cp-task-link-btn"
            onClick={() => openDrawer("active", task.id)}
          >
            {label("消息中心", "Task center")} ↗
          </button>
        </div>
      </div>
    );
  }

  // Completed ready card — emerald highlight, never forcibly hijacks chat navigation
  if (isCompleted) {
    const origin = task.stages.find((stage) => stage.key === "generating" && stage.status === "done")?.detail;
    const repair = task.stages.find((stage) => stage.key === "repairing" && stage.status === "done")?.detail;
    const examLink = task.result_url || (task.result_exam_id ? `/exam/${task.result_exam_id}` : "/exam");
    return (
      <section
        className="cp-exam-task-card is-completed"
        data-testid="inline-exam-task-ready"
        data-task-id={task.id}
        aria-label={label("试卷已就绪", "Paper ready")}
      >
        <div className="cp-exam-task-ready-row">
          <div className="cp-exam-task-ready-copy">
            <span className="cp-task-status-icon is-completed" aria-hidden="true">
              <Icon name="check" size={16} />
            </span>
            <div>
              <strong>{task.title}</strong>
              <p>
                {[origin, repair].filter(Boolean).join(" · ")}
              </p>
              <p>
                {label(
                  `组卷用时 ${formatClock(elapsedMs)}，试卷已就绪，点击开始考试后再计时。`,
                  `Prepared in ${formatClock(elapsedMs)}. The timer starts only when you begin the exam.`,
                )}
              </p>
            </div>
          </div>
          <div className="cp-exam-task-ready-actions">
            <Link to={examLink} className="cp-btn cp-btn--primary cp-btn--sm">
              {label("打开试卷", "Open paper")} →
            </Link>
            <button
              type="button"
              className="cp-task-ghost-btn"
              onClick={() => openDrawer("all", task.id)}
            >
              {label("查看生成记录", "Inspect log")}
            </button>
          </div>
        </div>
      </section>
    );
  }

  // Failed or cancelled state with structured error + instant retry / audited-bank fallback
  if (isFailed || isCancelled) {
    return (
      <section
        className="cp-exam-task-card is-failed"
        data-testid="inline-exam-task-failed"
        data-task-id={task.id}
      >
        <header className="cp-exam-task-head">
          <div className="cp-exam-task-head-left">
            <span className={`cp-pulse-dot ${isFailed ? "is-failed" : "is-cancelled"}`} aria-hidden="true" />
            <strong>{task.title}</strong>
            <span className={`cp-task-pill ${isFailed ? "is-failed" : "is-cancelled"}`}>
              {isCancelled ? label("已取消", "Cancelled") : label("生成未完成", "Failed")}
            </span>
          </div>
          <div className="cp-exam-task-head-right">
            <button
              type="button"
              className="cp-task-link-btn"
              onClick={() => openDrawer(isFailed ? "errors" : "all", task.id)}
            >
              {label("查看进度详情", "Inspect details")} ↗
            </button>
            <button
              type="button"
              className="cp-task-link-btn"
              data-testid="inline-exam-task-dismiss"
              disabled={busyAction !== null}
              aria-label={label("移除此卡片", "Dismiss card")}
              title={label("移除此卡片", "Dismiss card")}
              onClick={() => void handleDismiss()}
            >
              <Icon name="close" size={14} />
            </button>
          </div>
        </header>

        {task.error_detail ? (
          <ErrorNotice
            error={task.error_detail}
            compact
            onRetry={task.can_retry ? () => void handleRetry() : undefined}
          />
        ) : (
          <p className="cp-exam-task-muted">
            {isCancelled
              ? label("该组卷任务已手动取消，未生成残缺试卷。", "This exam generation task was cancelled.")
              : label("组卷未能在预算时间内通过全部校验。", "Exam generation could not complete validation.")}
          </p>
        )}

        <div className="cp-exam-task-footer-actions">
          {task.can_retry && (
            <button
              type="button"
              className="cp-btn cp-btn--primary cp-btn--sm"
              disabled={busyAction !== null}
              onClick={() => void handleRetry()}
            >
              {busyAction === "retry" ? label("正在重新发起…", "Retrying…") : label("重新生成", "Retry generation")}
            </button>
          )}
          {task.can_fallback_bank && (
            <button
              type="button"
              className="cp-task-secondary-btn"
              disabled={busyAction !== null}
              onClick={() => void handleFallbackBank()}
            >
              {busyAction === "bank"
                ? label("正在切换题库…", "Switching…")
                : label("改用已审核题库立即开考", "Start with audited bank")}
            </button>
          )}
        </div>
      </section>
    );
  }

  // Active live streaming card (Figma 5:175)
  const repairActive = task.retry_round > 0 || task.stage === "repairing";
  const pct = Math.max(4, Math.min(99, task.progress_pct || 8));

  return (
    <section
      className="cp-exam-task-card is-running"
      data-testid="inline-exam-task-running"
      data-task-id={task.id}
      aria-label={label("AI 实时出卷进度", "AI Live Exam progress")}
    >
      <header className="cp-exam-task-head">
        <div className="cp-exam-task-head-left">
          <span className="cp-pulse-dot is-running" aria-hidden="true" />
          <strong>{task.title}</strong>
          <span className={`cp-task-pill ${repairActive ? "is-repairing" : "is-running"} cp-tabular`}>
            {repairActive
              ? label(
                  `${task.completed_count}/${task.target_count} · 自动补题第 ${task.retry_round}/${task.max_retry_rounds} 轮`,
                  `${task.completed_count}/${task.target_count} · Auto-repair ${task.retry_round}/${task.max_retry_rounds}`,
                )
              : label(
                  `已校验 ${task.completed_count}/${task.target_count} 题`,
                  `Validated ${task.completed_count}/${task.target_count}`,
                )}
          </span>
        </div>
        <div className="cp-exam-task-head-right">
          <span className="cp-task-clock cp-tabular" title={label("已用时间 / 动态超时上限（1题1分钟）", "Elapsed / Adaptive timeout (1m/question)")}>
            <Icon name="clock" size={13} />
            {formatClock(elapsedMs)} / {formatTimeoutBudget(task.timeout_seconds)}
          </span>
          {onToggleCompact && (
            <button
              type="button"
              className="cp-task-ghost-btn"
              onClick={() => onToggleCompact(true)}
            >
              {label("收起", "Collapse")}
            </button>
          )}
          <button
            type="button"
            className="cp-task-ghost-btn"
            onClick={() => openDrawer("active", task.id)}
          >
            {label("详情", "Details")} ↗
          </button>
          {task.can_cancel && (
            <button
              type="button"
              className="cp-task-danger-btn"
              disabled={busyAction !== null}
              onClick={() => void handleCancel()}
            >
              {busyAction === "cancel" ? label("取消中…", "Cancelling…") : label("取消", "Cancel")}
            </button>
          )}
        </div>
      </header>

      {task.stages.length > 0 && (
        <ol className="cp-exam-stepper" aria-label={label("出卷阶段", "Generation stages")}>
          {task.stages.map((st) => (
            <li key={st.key} className={`cp-exam-step is-${st.status}`}>
              <span className="cp-exam-step-dot" aria-hidden="true">
                {st.status === "done" ? <Icon name="check" size={10} /> : null}
              </span>
              <span className="cp-exam-step-label">{st.label}</span>
            </li>
          ))}
        </ol>
      )}

      <div className="cp-exam-progress-row">
        <div
          className="cp-exam-progress-track"
          role="progressbar"
          aria-valuenow={pct}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div className="cp-exam-progress-fill" style={{ width: `${pct}%` }} />
        </div>
        <span className="cp-exam-progress-pct cp-tabular">{pct}%</span>
      </div>

      <div className="cp-exam-thinking-box">
        <div className="cp-exam-thinking-head">
          <button
            type="button"
            className="cp-exam-thinking-toggle"
            aria-expanded={thinkingExpanded}
            onClick={() => setThinkingExpanded((v) => !v)}
          >
            <span className="cp-live-dot" aria-hidden="true" />
            <span>{label("组卷与校验进度", "Paper generation and checks")}</span>
            {task.model_name && <code className="cp-task-model-tag">{task.model_name}</code>}
            <Icon
              name="chevron"
              size={13}
              className={thinkingExpanded ? "is-rotated" : undefined}
            />
          </button>
          <span className="cp-exam-thinking-hint">
            {label(
              "组卷在后台继续，生成后不会自动计时，等你开考再计时。",
              "Generating in the background. Timing begins only when you start the exam.",
            )}
          </span>
        </div>

        {thinkingExpanded && (
          <div className="cp-exam-thinking-log" ref={logRef}>
            {task.thinking_log.length === 0 ? (
              <p className="cp-exam-thinking-empty">
                {label("正在建立流式模型连接并规划题型配比…", "Connecting to streaming model and planning question mix…")}
              </p>
            ) : (
              task.thinking_log.map((entry, idx) => (
                <div key={`${entry.ts_ms}:${idx}`} className={`cp-thinking-line is-${entry.kind}`}>
                  <span className="cp-thinking-ts cp-tabular">[{formatClock(entry.ts_ms)}]</span>
                  <span className="cp-thinking-text">{entry.text}</span>
                </div>
              ))
            )}
          </div>
        )}
      </div>
    </section>
  );
}
