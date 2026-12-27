import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { RefreshCw } from "lucide-react";
import { useNavigate } from "react-router-dom";
import type { BackgroundTaskItem, StructuredError } from "../../api/client";
import { useLocale } from "../../i18n";
import { ErrorNotice } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { SkeletonRows } from "../kit/MotionFeedback";
import { useDialogFocusTrap } from "../kit/useDialogFocusTrap";
import { formatClock, formatTimeoutBudget } from "./InlineExamTaskCard";
import { useTaskCenter, type TaskCenterTab } from "./TaskCenterContext";
import "./tasks.css";

function isActive(status: string): boolean {
  return status === "queued" || status === "running";
}

function completedActionLabel(task: BackgroundTaskItem, english: boolean): string {
  if (task.source === "background_task") {
    if (task.kind === "import_interview_notes") return english ? "View notes →" : "查看面经 →";
    if (task.kind === "edge_deep_scan") return english ? "View scan →" : "查看扫描结果 →";
    if (task.kind === "ai_live_exam") return english ? "Open paper →" : "打开试卷 →";
    return english ? "Open →" : "打开结果 →";
  }
  if (task.source === "exam_scoring") return english ? "View report →" : "查看评分报告 →";
  return english ? "Open →" : "打开结果 →";
}

function sourceLabel({ source, kind }: BackgroundTaskItem, english: boolean): string {
  switch (source) {
    case "background_task":
      if (kind === "import_interview_notes") return english ? "Interview notes" : "面经导入";
      if (kind === "ai_live_exam") return english ? "AI Live Exam" : "AI 实时出卷";
      if (kind === "edge_deep_scan") return english ? "Local Deep Scan" : "本机深度扫描";
      return english ? "Background task" : "后台任务";
    case "exam_scoring":
      return english ? "Exam Scoring" : "答卷评分";
    case "project_analysis":
      return english ? "Project Analysis" : "项目分析";
    case "podcast":
      return english ? "Commute Podcast" : "通勤播客";
  }
}

function statusLabel(status: BackgroundTaskItem["status"], english: boolean): string {
  switch (status) {
    case "queued":
      return english ? "Queued" : "排队中";
    case "running":
      return english ? "Running" : "进行中";
    case "completed":
      return english ? "Completed" : "已完成";
    case "cancelled":
      return english ? "Cancelled" : "已取消";
    case "failed":
      return english ? "Failed" : "失败";
  }
}

function formatRelativeTime(iso: string | null, english: boolean): string {
  if (!iso) return "";
  const ms = Date.now() - Date.parse(iso);
  if (!Number.isFinite(ms) || ms < 0) return english ? "Just now" : "刚刚";
  const sec = Math.floor(ms / 1000);
  if (sec < 60) return english ? "Just now" : "刚刚";
  const min = Math.floor(sec / 60);
  if (min < 60) return english ? `${min}m ago` : `${min} 分钟前`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return english ? `${hr}h ago` : `${hr} 小时前`;
  return english ? `${Math.floor(hr / 24)}d ago` : `${Math.floor(hr / 24)} 天前`;
}

function useDetailElapsedMs(task: BackgroundTaskItem | null): number {
  const active = Boolean(task && isActive(task.status));
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);

  if (!task) return 0;
  if (!active) return task.elapsed_ms;
  const anchor = task.started_at || task.created_at;
  if (!anchor) return task.elapsed_ms;
  const parsed = Date.parse(anchor);
  if (!Number.isFinite(parsed)) return task.elapsed_ms;
  return Math.max(task.elapsed_ms, now - parsed);
}

async function copyLogText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* Fallback ignored in headless tests */
  }
  return false;
}

function formatErrorDiagnostics(err: StructuredError): string {
  return JSON.stringify(
    {
      code: err.code,
      category: err.category,
      status: err.status || undefined,
      title: err.title,
      message: err.message,
      hint: err.hint || undefined,
      retry_after: err.retry_after ?? undefined,
      request_id: err.request_id ?? undefined,
      details: Object.keys(err.details || {}).length > 0 ? err.details : undefined,
    },
    null,
    2,
  );
}

function buildErrorDetailRows(
  err: StructuredError,
  english: boolean,
): { key: string; label: string; value: string; mono?: boolean }[] {
  const rows: { key: string; label: string; value: string; mono?: boolean }[] = [];
  const d = err.details || {};
  const push = (key: string, zh: string, en: string, value: unknown, mono = true) => {
    if (value === undefined || value === null || value === "") return;
    rows.push({ key, label: english ? en : zh, value: String(value), mono });
  };
  push("code", "错误码", "Error code", err.code);
  if (err.status > 0) push("status", "HTTP 状态", "HTTP status", err.status);
  push("category", "错误分类", "Category", err.category, false);
  push("request_id", "请求 ID", "Request ID", err.request_id);
  push("provider", "服务商", "Provider", d.provider);
  push("model", "模型名称", "Model", d.model);
  push("upstream_status", "上游状态码", "Upstream HTTP status", d.upstream_status);
  push("upstream_code", "上游错误码", "Upstream code", d.upstream_code);
  push("upstream_message", "上游错误摘要", "Upstream summary", d.upstream_message, false);
  push("upstream_request_id", "上游请求 ID", "Upstream request ID", d.upstream_request_id);
  return rows;
}

export function TaskCenterDrawer() {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const navigate = useNavigate();

  const {
    tasks,
    concurrency,
    errors,
    activeCount,
    loading,
    drawerOpen,
    drawerTab,
    selectedTask,
    errorModalError,
    closeDrawer,
    setDrawerTab,
    selectTask,
    refresh,
    cancelTaskById,
    retryTaskById,
    dismissTaskById,
    dismissErrorRecord,
    fallbackToAuditedBank,
    clearErrors,
    openErrorDetail,
    closeErrorDetail,
  } = useTaskCenter();

  const [busyTaskId, setBusyTaskId] = useState<string | null>(null);
  const [copiedLog, setCopiedLog] = useState(false);
  const [copiedError, setCopiedError] = useState(false);
  const backdropDownRef = useRef(false);
  const logContainerRef = useRef<HTMLDivElement | null>(null);
  const panelRef = useRef<HTMLElement | null>(null);
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const backBtnRef = useRef<HTMLButtonElement | null>(null);
  const skipFocusRestoreRef = useRef(false);

  const detailElapsedMs = useDetailElapsedMs(selectedTask);
  const selectedError = errorModalError;

  const closeAll = useCallback(() => {
    closeErrorDetail();
    closeDrawer();
  }, [closeErrorDetail, closeDrawer]);

  const handleTrapClose = useCallback(() => {
    if (selectedError) {
      closeErrorDetail();
    } else if (selectedTask) {
      selectTask(null);
    } else {
      closeDrawer();
    }
  }, [selectedError, closeErrorDetail, selectedTask, selectTask, closeDrawer]);

  useDialogFocusTrap({
    open: drawerOpen || Boolean(selectedError),
    containerRef: panelRef,
    initialFocusRef: selectedTask || selectedError ? backBtnRef : closeBtnRef,
    onClose: handleTrapClose,
    skipRestoreRef: skipFocusRestoreRef,
  });

  const selectedTaskId = selectedTask?.id ?? null;
  const selectedThinkingLogCount = selectedTask?.thinking_log?.length ?? 0;

  useEffect(() => {
    if (!drawerOpen && !selectedError) {
      setCopiedLog(false);
      setCopiedError(false);
      return;
    }
    if (selectedTaskId != null || selectedError) {
      backBtnRef.current?.focus?.();
    }
  }, [drawerOpen, selectedTaskId, selectedError]);

  useEffect(() => {
    setCopiedError(false);
  }, [selectedError]);

  useEffect(() => {
    const el = logContainerRef.current;
    if (!el || selectedTaskId == null || selectedThinkingLogCount < 0) return;
    el.scrollTop = el.scrollHeight;
  }, [selectedThinkingLogCount, selectedTaskId]);

  if (!drawerOpen && !selectedError) return null;

  const activeTasks = tasks.filter((t) => isActive(t.status));
  const inactiveTasks = tasks.filter((t) => !isActive(t.status));
  const failedTasks = tasks.filter((t) => t.status === "failed");
  const unlinkedFailedTasks = failedTasks.filter(
    (ft) => !errors.some((e) => e.taskId === ft.id),
  );

  const tabs: { id: TaskCenterTab; text: string; count: number }[] = [
    { id: "all", text: label("全部", "All"), count: tasks.length + errors.length },
    { id: "active", text: label("进行中", "Active"), count: activeCount },
    { id: "errors", text: label("报错", "Errors"), count: errors.length + unlinkedFailedTasks.length },
  ];

  async function runAction(taskId: string, fn: () => Promise<unknown>) {
    setBusyTaskId(taskId);
    try {
      await fn();
    } finally {
      setBusyTaskId(null);
    }
  }

  function openDestination(url: string | null) {
    if (!url) return;
    skipFocusRestoreRef.current = true;
    closeAll();
    navigate(url);
  }

  function renderErrorDetail(err: StructuredError) {
    const rows = buildErrorDetailRows(err, english);
    return (
      <div className="cp-tc-detail" data-testid="task-center-error-detail">
        <header className="cp-tc-head">
          <button
            ref={backBtnRef}
            type="button"
            className="cp-tc-back-btn"
            onClick={closeErrorDetail}
          >
            <Icon name="chevron-left" size={16} />
            <span>{label("返回列表", "Back")}</span>
          </button>
          <div className="cp-tc-head-actions">
            <button
              type="button"
              className="cp-tc-close-btn"
              onClick={closeAll}
              aria-label={label("关闭任务中心", "Close task center")}
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        </header>

        <div className="cp-tc-body">
          <div className="cp-tc-detail-title">
            <div className="cp-tc-detail-badges">
              <code className="cp-tc-error-code" data-testid="error-detail-code">
                {err.code}
              </code>
              {err.status > 0 && (
                <span className="cp-tc-source-tag cp-tabular">{`HTTP ${err.status}`}</span>
              )}
            </div>
            <h3>{err.title}</h3>
          </div>

          <p className="cp-tc-err-detail-message">{err.message}</p>

          {err.hint && (
            <section className="cp-tc-section">
              <h4>{label("排查与修复建议", "Suggested fix")}</h4>
              <p className="cp-tc-err-detail-hint">{err.hint}</p>
            </section>
          )}

          {rows.length > 0 && (
            <section className="cp-tc-section">
              <h4>{label("技术诊断信息", "Diagnostic details")}</h4>
              <dl className="cp-tc-err-kv-list">
                {rows.map((row) => (
                  <div key={row.key} className="cp-tc-err-kv-row">
                    <dt>{row.label}</dt>
                    <dd className={row.mono ? "cp-tc-err-mono" : undefined}>{row.value}</dd>
                  </div>
                ))}
              </dl>
            </section>
          )}
        </div>

        <footer className="cp-tc-footer">
          <button
            type="button"
            className="cp-btn cp-btn--secondary cp-btn--sm"
            data-testid="error-copy-btn"
            onClick={() => {
              void copyLogText(formatErrorDiagnostics(err)).then((ok) => {
                if (ok) {
                  setCopiedError(true);
                  setTimeout(() => setCopiedError(false), 2000);
                }
              });
            }}
          >
            {copiedError
              ? label("已复制诊断信息", "Copied diagnostics")
              : label("复制诊断信息", "Copy diagnostics")}
          </button>
          <button type="button" className="cp-task-ghost-btn" onClick={closeErrorDetail}>
            {label("返回列表", "Back to list")}
          </button>
        </footer>
      </div>
    );
  }

  function renderTaskDetail(task: BackgroundTaskItem) {
    const running = isActive(task.status);
    const pct = Math.max(running ? 4 : 0, Math.min(100, task.progress_pct || (task.status === "completed" ? 100 : 0)));
    const importing = task.kind === "import_interview_notes";
    const resultLink = importing
      ? null
      : task.result_url || (task.result_exam_id ? `/exam/${task.result_exam_id}` : null);

    return (
      <div className="cp-tc-detail" data-testid="task-center-detail">
        <header className="cp-tc-head">
          <button
            ref={backBtnRef}
            type="button"
            className="cp-tc-back-btn"
            onClick={() => selectTask(null)}
          >
            <Icon name="chevron-left" size={16} />
            <span>{label("返回列表", "Back")}</span>
          </button>
          <div className="cp-tc-head-actions">
            {task.can_cancel && (
              <button
                type="button"
                className="cp-task-danger-btn"
                disabled={busyTaskId === task.id}
                onClick={() => void runAction(task.id, () => cancelTaskById(task.id))}
              >
                {label("取消任务", "Cancel task")}
              </button>
            )}
            <button
              type="button"
              className="cp-tc-close-btn"
              onClick={closeDrawer}
              aria-label={label("关闭任务中心", "Close task center")}
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        </header>

        <div className="cp-tc-body">
          <div className="cp-tc-detail-title">
            <div className="cp-tc-detail-badges">
              <span className={`cp-task-pill is-${task.status}`}>
                {statusLabel(task.status, english)}
              </span>
              <span className="cp-tc-source-tag">{sourceLabel(task, english)}</span>
            </div>
            <h3>{task.title}</h3>
          </div>

          <div className="cp-tc-meta-grid">
            <div className="cp-tc-meta-cell">
              <span>{importing && task.target_count > 0 ? label("已收录 / 提取", "Saved / extracted") : label("进度", "Progress")}</span>
              <strong className="cp-tabular">
                {task.target_count > 0
                  ? `${task.completed_count} / ${task.target_count} ${label("题", "items")}`
                  : `${pct}%`}
              </strong>
            </div>
            <div className="cp-tc-meta-cell">
              <span>{label("已耗时 / 超时上限", "Elapsed / Budget")}</span>
              <strong className="cp-tabular">
                {formatClock(detailElapsedMs)} / {formatTimeoutBudget(task.timeout_seconds)}
              </strong>
            </div>
            <div className="cp-tc-meta-cell">
              <span>{label("当前模型", "Model")}</span>
              <strong className="cp-tabular">{task.model_name || label("默认模型", "Default")}</strong>
            </div>
            {task.kind === "ai_live_exam" && (
              <div className="cp-tc-meta-cell">
                <span>{label("自动补题轮次", "Auto-repair rounds")}</span>
                <strong className="cp-tabular">
                  {task.retry_round} / {task.max_retry_rounds || 3}
                </strong>
              </div>
            )}
          </div>

          {task.stages.length > 0 && (
            <section className="cp-tc-section" aria-label={label("阶段时间线", "Stage timeline")}>
              <h4>{label("执行阶段", "Stages")}</h4>
              <ol className="cp-tc-timeline">
                {task.stages.map((st) => (
                  <li key={st.key} className={`cp-tc-timeline-item is-${st.status}`}>
                    <span className="cp-tc-timeline-dot" aria-hidden="true">
                      {st.status === "done" ? <Icon name="check" size={10} /> : null}
                    </span>
                    <div className="cp-tc-timeline-copy">
                      <div className="cp-tc-timeline-row">
                        <strong>{st.label}</strong>
                        {typeof st.duration_ms === "number" && st.duration_ms > 0 && (
                          <small className="cp-tabular">{(st.duration_ms / 1000).toFixed(1)}s</small>
                        )}
                      </div>
                      {st.detail && <p>{st.detail}</p>}
                    </div>
                  </li>
                ))}
              </ol>
            </section>
          )}

          {task.error_detail && (
            <section className="cp-tc-section">
              {importing ? <p role="alert">{task.error_detail.message}</p> : <ErrorNotice
                error={task.error_detail}
                compact
                inlineDetails
                onRetry={
                  task.can_retry
                    ? () => void runAction(task.id, () => retryTaskById(task.id))
                    : undefined
                }
              />}
            </section>
          )}

          {!importing && <section className="cp-tc-section">
            <div className="cp-tc-log-head">
              <h4>
                {running && <span className="cp-live-dot" aria-hidden="true" />}
                {label("任务进度记录", "Task progress")}
              </h4>
              {task.thinking_log.length > 0 && (
                <button
                  type="button"
                  className="cp-task-link-btn"
                  onClick={() => {
                    const joined = task.thinking_log
                      .map((entry) => `[${formatClock(entry.ts_ms)}] ${entry.text}`)
                      .join("\n");
                    void copyLogText(joined).then((ok) => {
                      if (ok) {
                        setCopiedLog(true);
                        setTimeout(() => setCopiedLog(false), 1800);
                      }
                    });
                  }}
                >
                  {copiedLog ? label("已复制", "Copied") : label("复制", "Copy")}
                </button>
              )}
            </div>
            <div className="cp-tc-thinking-log" ref={logContainerRef}>
              {task.thinking_log.length === 0 ? (
                <p className="cp-exam-thinking-empty">
                  {label("暂无进度记录。", "No progress recorded yet.")}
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
          </section>}
        </div>

        <footer className="cp-tc-footer">
          {importing && !running && (
            <button
              type="button"
              className="cp-btn cp-btn--primary cp-btn--sm"
              onClick={() => openDestination(task.status === "completed" ? "/library/notes" : "/library/notes?import=1")}
            >
              {task.status === "completed" ? label("查看面经", "View questions") : label("重新提交材料", "Resubmit materials")}
            </button>
          )}
          {task.status === "completed" && resultLink ? (
            <button
              type="button"
              className="cp-btn cp-btn--primary cp-btn--sm"
              onClick={() => openDestination(resultLink)}
            >
              {completedActionLabel(task, english)}
            </button>
          ) : null}

          {task.can_retry ? (
            <button
              type="button"
              className="cp-btn cp-btn--primary cp-btn--sm"
              disabled={busyTaskId === task.id}
              onClick={() => void runAction(task.id, () => retryTaskById(task.id))}
            >
              {label("重新生成", "Retry generation")}
            </button>
          ) : null}

          {task.can_fallback_bank ? (
            <button
              type="button"
              className="cp-task-secondary-btn"
              disabled={busyTaskId === task.id}
              onClick={() => void runAction(task.id, () => fallbackToAuditedBank(task))}
            >
              {label("改用已审核题库立即开考", "Use audited bank")}
            </button>
          ) : null}

          {(task.status === "failed" || task.status === "cancelled") && (
            <button
              type="button"
              className="cp-task-ghost-btn"
              disabled={busyTaskId === task.id}
              onClick={() => void runAction(task.id, () => dismissTaskById(task.id))}
            >
              {label("删除记录", "Remove")}
            </button>
          )}

          {task.origin_session_id ? (
            <button
              type="button"
              className="cp-task-ghost-btn"
              onClick={() => openDestination(`/chat/${task.origin_session_id}`)}
            >
              {label("定位到原对话", "Jump to chat")}
            </button>
          ) : null}

          {running && (
            <button type="button" className="cp-task-ghost-btn" onClick={closeDrawer}>
              {label("保持后台运行", "Keep in background")}
            </button>
          )}
        </footer>
      </div>
    );
  }

  function renderTaskRow(task: BackgroundTaskItem) {
    const running = isActive(task.status);
    const pct = Math.max(running ? 4 : 0, Math.min(100, task.progress_pct || 0));
    const canDrill = task.source === "background_task";
    const rowResultUrl =
      task.status === "completed"
        ? task.result_url ||
          (task.kind === "import_interview_notes"
            ? "/library/notes"
            : task.result_exam_id
              ? `/exam/${task.result_exam_id}`
              : null)
        : null;
    const isCompletedClickable =
      task.status === "completed" && Boolean(rowResultUrl || canDrill);
    const handleCompletedRowActivate = () => {
      if (rowResultUrl) {
        openDestination(rowResultUrl);
      } else if (canDrill) {
        selectTask(task.id);
      }
    };
    const handleCompletedRowKeyDown = (event: KeyboardEvent<HTMLElement>) => {
      if (event.target !== event.currentTarget) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        handleCompletedRowActivate();
      }
    };
    return (
      <article
        key={task.id}
        className={`cp-tc-card is-${task.status}${isCompletedClickable ? " is-clickable" : ""}`}
        data-testid={`task-center-card-${task.id}`}
        role={isCompletedClickable ? "button" : undefined}
        tabIndex={isCompletedClickable ? 0 : undefined}
        onClick={isCompletedClickable ? handleCompletedRowActivate : undefined}
        onKeyDown={isCompletedClickable ? handleCompletedRowKeyDown : undefined}
      >
        <div className="cp-tc-card-head">
          <div className="cp-tc-card-title-wrap">
            <span className={`cp-pulse-dot is-${task.status}`} aria-hidden="true" />
            <strong>{task.title}</strong>
          </div>
          <span className={`cp-task-pill is-${task.status}`}>
            {running && task.target_count > 0
              ? `${task.completed_count}/${task.target_count}`
              : statusLabel(task.status, english)}
          </span>
        </div>

        <div className="cp-tc-card-meta">
          <span>{sourceLabel(task, english)}</span>
          {task.kind === "ai_live_exam" && task.retry_round > 0 && (
            <span className="cp-tc-repair-tag">
              {label(`自动补题 ${task.retry_round}/${task.max_retry_rounds}`, `Repair ${task.retry_round}/${task.max_retry_rounds}`)}
            </span>
          )}
          {task.updated_at && <span>{formatRelativeTime(task.updated_at, english)}</span>}
        </div>

        {running && (
          <div className="cp-exam-progress-row">
            <div className="cp-exam-progress-track">
              <div className="cp-exam-progress-fill" style={{ width: `${pct}%` }} />
            </div>
            <span className="cp-exam-progress-pct cp-tabular">{pct}%</span>
          </div>
        )}

        {task.status === "failed" && task.error_detail && (
          <p className="cp-tc-card-err-msg">
            {task.error_detail.message}
          </p>
        )}

        <div className="cp-tc-card-actions">
          {canDrill && (
            <button
              type="button"
              className="cp-task-link-btn"
              onClick={(event) => {
                event?.stopPropagation?.();
                selectTask(task.id);
              }}
            >
              {running
                ? label("查看进度 →", "View progress →")
                : label("查看详情 →", "Inspect →")}
            </button>
          )}

          {rowResultUrl && (
            <button
              type="button"
              className="cp-task-link-btn is-accent"
              onClick={(event) => {
                event?.stopPropagation?.();
                openDestination(rowResultUrl);
              }}
            >
              {completedActionLabel(task, english)}
            </button>
          )}

          {task.can_cancel && (
            <button
              type="button"
              className="cp-task-danger-btn"
              disabled={busyTaskId === task.id}
              onClick={(event) => {
                event?.stopPropagation?.();
                void runAction(task.id, () => cancelTaskById(task.id));
              }}
            >
              {label("取消", "Cancel")}
            </button>
          )}

          {task.can_retry && (
            <button
              type="button"
              className="cp-task-link-btn is-accent"
              disabled={busyTaskId === task.id}
              onClick={(event) => {
                event?.stopPropagation?.();
                void runAction(task.id, () => retryTaskById(task.id));
              }}
            >
              {label("重新生成", "Retry")}
            </button>
          )}

          {task.can_fallback_bank && (
            <button
              type="button"
              className="cp-task-link-btn"
              disabled={busyTaskId === task.id}
              onClick={(event) => {
                event?.stopPropagation?.();
                void runAction(task.id, () => fallbackToAuditedBank(task));
              }}
            >
              {label("改用题库", "Use bank")}
            </button>
          )}

          {(task.status === "failed" || task.status === "cancelled") && (
            <button
              type="button"
              className="cp-task-link-btn"
              data-testid={`task-center-dismiss-${task.id}`}
              disabled={busyTaskId === task.id}
              onClick={(event) => {
                event?.stopPropagation?.();
                void runAction(task.id, () => dismissTaskById(task.id));
              }}
            >
              {label("移除", "Remove")}
            </button>
          )}
        </div>
      </article>
    );
  }

  return (
    <div
      className="cp-tc-backdrop"
      onMouseDown={(event) => {
        backdropDownRef.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        const shouldClose = backdropDownRef.current && event.target === event.currentTarget;
        backdropDownRef.current = false;
        if (shouldClose) closeAll();
      }}
    >
      <aside
        ref={panelRef}
        tabIndex={-1}
        className="cp-tc-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={label("任务与消息中心", "Task & Message Center")}
        data-testid="task-center-drawer"
        onClick={(event) => event.stopPropagation()}
      >
        {selectedTask ? (
          renderTaskDetail(selectedTask)
        ) : selectedError ? (
          renderErrorDetail(selectedError)
        ) : (
          <div className="cp-tc-list-view">
            <header className="cp-tc-head">
              <div className="cp-tc-title-block">
                <h2>{label("任务与消息中心", "Task & Message Center")}</h2>
                <small>
                  {label(
                    "查看后台任务进度和失败原因",
                    "Track background tasks and errors",
                  )}
                </small>
              </div>
              <div className="cp-tc-head-actions">
                <button
                  type="button"
                  className="cp-tc-close-btn"
                  onClick={() => void refresh()}
                  disabled={loading}
                  aria-label={label("刷新任务列表", "Refresh tasks")}
                  title={label("刷新", "Refresh")}
                >
                  <RefreshCw size={15} aria-hidden="true" />
                </button>
                <button
                  ref={closeBtnRef}
                  type="button"
                  className="cp-tc-close-btn"
                  onClick={closeAll}
                  aria-label={label("关闭任务中心", "Close task center")}
                >
                  <Icon name="close" size={16} />
                </button>
              </div>
            </header>

            <div className="cp-tc-tabs" role="tablist" aria-label={label("消息分类", "Categories")}>
              {tabs.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={drawerTab === item.id}
                  className={`cp-tc-tab${drawerTab === item.id ? " is-active" : ""}`}
                  onClick={() => setDrawerTab(item.id)}
                >
                  <span>{item.text}</span>
                  <span className="cp-tc-tab-count cp-tabular">{item.count}</span>
                </button>
              ))}
            </div>

            <div className="cp-tc-concurrency" data-testid="task-center-concurrency">
              <span>
                {label(
                  `AI 实时出卷并发槽位 · ${concurrency.active} / ${concurrency.limit} 运行中`,
                  `AI Live Exam slots · ${concurrency.active} / ${concurrency.limit} running`,
                )}
              </span>
              <span className="cp-tc-slots" aria-hidden="true">
                {Array.from({ length: concurrency.limit }, (_, idx) => (
                  <span
                    key={idx}
                    className={`cp-tc-slot${idx < concurrency.active ? " is-used" : ""}`}
                  />
                ))}
              </span>
            </div>

            <div className="cp-tc-body">
              {loading && tasks.length === 0 && errors.length === 0 ? (
                <SkeletonRows
                  rows={3}
                  compact
                  label={label("正在加载后台任务…", "Loading background tasks…")}
                />
              ) : (
                <>
                  {(drawerTab === "all" || drawerTab === "active") && (
                    <section className="cp-tc-section">
                      <div className="cp-tc-section-head">
                        <h4>{label("进行中的任务", "Active tasks")}</h4>
                        <span className="cp-tabular">{activeTasks.length}</span>
                      </div>
                      {loading && tasks.length === 0 ? (
                        <SkeletonRows
                          rows={3}
                          compact
                          label={label("正在加载后台任务…", "Loading background tasks…")}
                        />
                      ) : activeTasks.length === 0 ? (
                        <p className="cp-tc-empty">
                          {label("当前没有运行中的后台任务。", "No background tasks running right now.")}
                        </p>
                      ) : (
                        <div className="cp-tc-cards">{activeTasks.map(renderTaskRow)}</div>
                      )}
                    </section>
                  )}

                  {(drawerTab === "all" || drawerTab === "errors") && (
                    <section className="cp-tc-section">
                      <div className="cp-tc-section-head">
                        <h4>{label("近期报错与排查记录", "Recent errors & diagnostics")}</h4>
                        {(errors.length > 0 || failedTasks.length > 0) && (
                          <button
                            type="button"
                            className="cp-task-link-btn"
                            data-testid="task-center-clear-errors"
                            onClick={() => void clearErrors()}
                          >
                            {label("清空报错", "Clear errors")}
                          </button>
                        )}
                      </div>
                      {errors.length === 0 && (drawerTab === "all" || unlinkedFailedTasks.length === 0) ? (
                        <p className="cp-tc-empty">
                          {failedTasks.length > 0 && drawerTab === "all"
                            ? label(
                                `另有 ${failedTasks.length} 条历史失败任务。`,
                                `${failedTasks.length} failed task(s) in history.`,
                              )
                            : label("暂无错误记录，系统运行正常。", "No errors recorded.")}
                        </p>
                      ) : (
                        <div className="cp-tc-cards">
                          {errors.map((rec) => (
                            <article
                              key={rec.id}
                              className="cp-tc-error-card is-clickable"
                              data-testid="task-center-error-card"
                              role="button"
                              tabIndex={0}
                              onClick={() => openErrorDetail(rec.error)}
                              onKeyDown={(event) => {
                                if (event.target !== event.currentTarget) return;
                                if (event.key === "Enter" || event.key === " ") {
                                  event.preventDefault();
                                  openErrorDetail(rec.error);
                                }
                              }}
                            >
                              <div className="cp-tc-error-head">
                                <code className="cp-tc-error-code">{rec.error.code}</code>
                                <small>{formatRelativeTime(rec.timestamp, english)}</small>
                              </div>
                              <strong>{rec.error.title}</strong>
                              <p>{rec.error.message}</p>
                              <div className="cp-tc-card-actions">
                                <button
                                  type="button"
                                  className="cp-task-link-btn is-accent"
                                  onClick={(event) => {
                                    event?.stopPropagation?.();
                                    openErrorDetail(rec.error);
                                  }}
                                >
                                  {label("查看排查详情", "Inspect diagnostics")}
                                </button>
                                {rec.taskId && (
                                  <button
                                    type="button"
                                    className="cp-task-link-btn"
                                    onClick={(event) => {
                                      event?.stopPropagation?.();
                                      selectTask(rec.taskId!);
                                    }}
                                  >
                                    {label("关联任务 →", "Open task →")}
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="cp-task-link-btn"
                                  data-testid={`task-center-dismiss-error-${rec.id}`}
                                  onClick={(event) => {
                                    event?.stopPropagation?.();
                                    dismissErrorRecord(rec.id);
                                  }}
                                >
                                  {label("移除", "Remove")}
                                </button>
                              </div>
                            </article>
                          ))}
                          {drawerTab === "errors" && unlinkedFailedTasks.map(renderTaskRow)}
                        </div>
                      )}
                    </section>
                  )}

                  {drawerTab === "all" && inactiveTasks.length > 0 && (
                    <section className="cp-tc-section">
                      <div className="cp-tc-section-head">
                        <h4>{label("历史任务", "Recent history")}</h4>
                        <span className="cp-tabular">{inactiveTasks.length}</span>
                      </div>
                      <div className="cp-tc-cards">{inactiveTasks.map(renderTaskRow)}</div>
                    </section>
                  )}
                </>
              )}
            </div>
          </div>
        )}
      </aside>
    </div>
  );
}
