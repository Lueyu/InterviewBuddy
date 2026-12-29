import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  curriculumApi,
  isTerminalAuthorStatus,
  subscribeAuthorTaskEvents,
  type CurriculumAuthorTaskSummary,
} from "../../api/curriculum";
import { safeCopyText } from "../kit/clipboard";

export interface CurriculumAuthorTaskStatusBarProps {
  taskId: number;
  initialTask?: Partial<CurriculumAuthorTaskSummary> | null;
  initialTaskPackMarkdown?: string | null;
  sessionId?: number | null;
  english: boolean;
}

function stageProgressPct(task: Partial<CurriculumAuthorTaskSummary> | null): number {
  const raw = task?.progress_pct;
  if (typeof raw === "number" && Number.isFinite(raw)) {
    return Math.max(0, Math.min(100, Math.round(raw)));
  }
  const st = (task?.status || "").toUpperCase();
  if (st === "COMPLETED") return 100;
  if (st === "FAILED" || st === "CANCELLED") return 100;
  return 10;
}

function resolveTaskNoteId(task: Partial<CurriculumAuthorTaskSummary> | null): number | null {
  const direct = task?.note_id;
  if (typeof direct === "number" && direct > 0) return direct;
  const imported = task?.result?.import_result?.note_id;
  if (typeof imported === "number" && imported > 0) return imported;
  return null;
}

export function CurriculumAuthorTaskStatusBar({
  taskId,
  initialTask,
  initialTaskPackMarkdown,
  sessionId,
  english,
}: CurriculumAuthorTaskStatusBarProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const [task, setTask] = useState<Partial<CurriculumAuthorTaskSummary>>(() => ({
    task_id: taskId,
    ...(initialTask || {}),
  }));
  const [packMd, setPackMd] = useState<string>(initialTaskPackMarkdown || "");
  const [copiedPack, setCopiedPack] = useState(false);
  const [packError, setPackError] = useState<string | null>(null);
  const completedEmittedRef = useRef(false);

  const status = (task.status || "QUEUED").toUpperCase();
  const runnerType = (task.runner_type || "").toLowerCase();
  const isPackWait =
    runnerType === "task_pack" ||
    (runnerType === "mcp_pull" && (status === "QUEUED" || status === "PENDING"));
  const terminal = isTerminalAuthorStatus(status);

  useEffect(() => {
    if (terminal || isPackWait) return;
    let active = true;
    const unsub = subscribeAuthorTaskEvents(taskId, {
      onUpdate: (updated) => {
        if (active) setTask(updated);
      },
      onError: () => {
        /* fallback poll inside subscribeAuthorTaskEvents handles transient errors */
      },
    });
    return () => {
      active = false;
      unsub();
    };
  }, [isPackWait, taskId, terminal]);

  const noteId = resolveTaskNoteId(task);

  useEffect(() => {
    if (status !== "COMPLETED" || completedEmittedRef.current) return;
    completedEmittedRef.current = true;
    if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
      window.dispatchEvent(
        new CustomEvent("cp-curriculum-updated", {
          detail: { taskId, noteId },
        }),
      );
      window.dispatchEvent(new Event("interview-context-changed"));
    }
  }, [noteId, status, taskId]);

  async function handleCopyPack() {
    setPackError(null);
    let md = packMd;
    if (!md) {
      try {
        const res = await curriculumApi.getAuthorTaskPack(taskId);
        md = res.task_pack_markdown || "";
        setPackMd(md);
      } catch {
        setPackError(copy("获取任务包失败，请前往资料库重试。", "Could not load task pack."));
        return;
      }
    }
    if (!md) return;
    const ok = await safeCopyText(md);
    if (ok) {
      setCopiedPack(true);
      window.setTimeout(() => setCopiedPack(false), 2000);
    }
  }

  const pct = stageProgressPct(task);
  const openHref = noteId
    ? sessionId && sessionId > 0
      ? `/chat/${sessionId}?study_note=${noteId}&tab=read`
      : `/chat?study_note=${noteId}&tab=read`
    : "/library/materials";

  if (status === "COMPLETED") {
    return (
      <div className="cp-pdc-author-bar cp-pdc-author-bar--done" data-testid="pdc-curriculum-author-done">
        <div className="cp-pdc-author-bar__row">
          <span className="cp-pdc-author-bar__msg">
            {task.content_format === "html_explorable"
              ? copy("可交互 HTML 讲义已生成并入库，精读目录已自动刷新。", "Interactive HTML lesson saved and synced.")
              : copy("课程精讲已更新并入库，精读目录已自动刷新。", "Curriculum lesson updated and synced.")}
          </span>
          <Link className="cp-pdc-author-bar__cta" data-testid="pdc-open-curriculum-note-link" to={openHref}>
            {noteId ? copy("在精读画布中打开", "Open in study canvas") : copy("前往课程资料库", "Open library")}
          </Link>
        </div>
      </div>
    );
  }

  if (status === "FAILED" || status === "CANCELLED") {
    const errText =
      (task.error_message || "").trim() ||
      (status === "CANCELLED"
        ? copy("该讲义生成任务已取消。", "Lesson authoring task was cancelled.")
        : copy("讲义生成未完成，请检查模型配置或设备连接后重试。", "Lesson authoring failed. Check model or device settings."));
    return (
      <div className="cp-pdc-author-bar cp-pdc-author-bar--failed" role="alert" data-testid="pdc-curriculum-author-failed">
        <span className="cp-pdc-author-bar__msg">{errText}</span>
      </div>
    );
  }

  if (isPackWait) {
    return (
      <div className="cp-pdc-author-bar cp-pdc-author-bar--pack" data-testid="pdc-curriculum-author-pack">
        <div className="cp-pdc-author-bar__row">
          <span className="cp-pdc-author-bar__msg">
            {runnerType === "mcp_pull"
              ? copy("任务已入队，等待你的外部 IDE Agent 认领并回传讲义。", "Task queued for your external IDE agent to claim & submit.")
              : copy("离线任务包已就绪，复制后交给任意外部模型生成再回贴入库。", "Offline task pack ready. Copy, generate externally, and paste back.")}
          </span>
          <button
            type="button"
            className="cp-pdc-author-bar__btn"
            data-testid="pdc-copy-task-pack-btn"
            onClick={() => void handleCopyPack()}
          >
            {copiedPack ? copy("已复制任务包", "Copied") : copy("复制任务包", "Copy task pack")}
          </button>
        </div>
        {packError ? <span className="cp-pdc-author-bar__err">{packError}</span> : null}
      </div>
    );
  }

  const stageMsg =
    (task.message || "").trim() ||
    copy("正在后台生成并校验讲义（完成后自动刷新精读画布）…", "Authoring and validating lesson in background…");

  return (
    <div className="cp-pdc-author-bar cp-pdc-author-bar--running" data-testid="pdc-curriculum-author-running">
      <div className="cp-pdc-author-bar__row">
        <span className="cp-pdc-author-bar__msg">{stageMsg}</span>
        <span className="cp-pdc-author-bar__pct cp-tabular">{pct}%</span>
      </div>
      <div className="cp-pdc-author-bar__track" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className="cp-pdc-author-bar__fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}
