import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  Lock,
  Sparkles,
  X,
} from "lucide-react";
import { normalizeError } from "../../api/client";
import {
  cleanCurriculumLessonTitle,
  curriculumApi,
  isTerminalAuthorStatus,
  subscribeAuthorTaskEvents,
  type CurriculumAuthorMode,
  type CurriculumAuthorRunnerInfo,
  type CurriculumAuthorRunnersResponse,
  type CurriculumAuthorRunnerType,
  type CurriculumAuthorTaskSummary,
  type CurriculumLessonSummary,
} from "../../api/curriculum";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale } from "../../i18n";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import "./curriculumAuthor.css";

interface CurriculumAuthorTargetLesson {
  id: number;
  title: string;
  external_key?: string | null;
  source_repo?: string | null;
  domain_id?: string | null;
  topic_id?: string | null;
  order_no?: number | null;
  content_format?: "markdown" | "html_explorable";
}

interface CurriculumAuthorModalProps {
  open: boolean;
  initialMode?: "create" | "update";
  initialLesson?: CurriculumAuthorTargetLesson | null;
  initialInstructions?: string;
  patchSummaryHint?: string | null;
  lessons?: CurriculumLessonSummary[];
  onClose: () => void;
  onCompleted?: (task: CurriculumAuthorTaskSummary) => void;
  onOpenLesson?: (noteId: number) => void;
}

type ModalView = "configure" | "streaming" | "task_pack" | "completed" | "failed";

const PIPELINE_STAGES: Array<{ key: string; zh: string; en: string }> = [
  { key: "recon", zh: "1. 源码漂移探测与上下文采样", en: "1. Source recon & context sampling" },
  { key: "outline", zh: "2. 融合个人画像与大纲预热", en: "2. Personalized outline warmup" },
  { key: "draft", zh: "3. 并行撰写章节与逐字代码走查", en: "3. Parallel drafting & code walkthroughs" },
  { key: "validate", zh: "4. 教学块语法校验与磁盘行号锚定", en: "4. Teaching-block validation & line anchoring" },
  { key: "persist", zh: "5. 隐私脱敏落库与过时记忆比对", en: "5. Privacy sanitize & stale-memory check" },
];

function stageIndexFor(stageName: string | undefined, pct: number): number {
  const s = (stageName || "").toLowerCase();
  if (s.includes("persist") || s.includes("done") || s.includes("complete") || pct >= 95) return 4;
  if (s.includes("valid") || s.includes("repair") || s.includes("reanchor") || pct >= 78) return 3;
  if (s.includes("draft") || s.includes("write") || pct >= 35) return 2;
  if (s.includes("outline") || s.includes("plan") || pct >= 18) return 1;
  return 0;
}

function humanRunnerCopy(
  runner: CurriculumAuthorRunnerInfo,
  english: boolean,
): { title: string; desc: string; badge: string; badgeTone: "online" | "warn" | "neutral" } {
  switch (runner.runner_type) {
    case "builtin":
      return {
        title: english ? "Built-in Local Author Engine" : "内置本机精讲引擎",
        desc: english
          ? "Reads local repo directly, anchors exact line numbers, keeps source local"
          : "直连本机代码仓 · 逐字锚定源码行号，源码不出本机",
        badge: runner.available
          ? english
            ? "Online"
            : "电脑在线"
          : english
            ? "Offline"
            : "电脑离线",
        badgeTone: runner.available ? "online" : "warn",
      };
    case "cloud_concept":
      return {
        title: english ? "Cloud Knowledge Concept Mode" : "云端知识库模式",
        desc: english
          ? "No private repo needed · drafts from your notes, memories & knowledge base"
          : "不读私有代码 · 基于已有资料与你的学习画像撰写纯概念讲义",
        badge: english ? "Always Ready" : "随时可用",
        badgeTone: "neutral",
      };
    case "mcp_pull":
      return {
        title: english ? "External IDE Collaboration" : "外部 IDE 协作（Antigravity / Cursor）",
        desc: english
          ? "Queues the task for your local IDE agent to claim, draft, and auto-submit"
          : "推送至协作队列，由外部智能体领单撰写并自动回传入库",
        badge: english ? "Auto Submit" : "自动回传",
        badgeTone: "neutral",
      };
    case "task_pack":
      return {
        title: english ? "Export Task Pack & Paste-Back" : "导出任务包与回贴",
        desc: english
          ? "Copy the full context pack to any AI chat, then paste JSON to validate & import"
          : "一键复制完整上下文，任意对话工具生成后粘贴即校验入库",
        badge: english ? "Zero Setup" : "零依赖",
        badgeTone: "neutral",
      };
    default:
      return {
        title: runner.name || runner.runner_id,
        desc: english
          ? "Runs your locally enabled CLI coding agent over secure local bridge"
          : "通过本机已授权命令行工具执行撰写并自动回传校验",
        badge: runner.available
          ? english
            ? "Ready"
            : "本机就绪"
          : english
            ? "Disabled"
            : "需本机启用",
        badgeTone: runner.available ? "online" : "warn",
      };
  }
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fallback below */
  }
  try {
    const el = document.createElement("textarea");
    el.value = text;
    el.style.position = "fixed";
    el.style.opacity = "0";
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}

export function CurriculumAuthorModal({
  open,
  initialMode = "create",
  initialLesson = null,
  initialInstructions = "",
  patchSummaryHint = null,
  lessons = [],
  onClose,
  onCompleted,
  onOpenLesson,
}: CurriculumAuthorModalProps) {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const { demoReadonly } = useWorkspaceSession();

  const [mode, setMode] = useState<"create" | "update">(initialMode);
  const [contentFormat, setContentFormat] = useState<"markdown" | "html_explorable">(
    initialLesson?.content_format === "html_explorable" ? "html_explorable" : "markdown",
  );
  const [selectedNoteId, setSelectedNoteId] = useState<number | null>(initialLesson?.id ?? null);
  const [topic, setTopic] = useState("");
  const [sourceRepo, setSourceRepo] = useState("");
  const [instructions, setInstructions] = useState("");
  const [selectedRunnerId, setSelectedRunnerId] = useState<string>("builtin");
  const [persExpanded, setPersExpanded] = useState(false);

  const [runnersData, setRunnersData] = useState<CurriculumAuthorRunnersResponse | null>(null);
  const [runnersLoading, setRunnersLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);

  const [activeTask, setActiveTask] = useState<CurriculumAuthorTaskSummary | null>(null);
  const [taskPackMarkdown, setTaskPackMarkdown] = useState<string>("");
  const [pasteJson, setPasteJson] = useState<string>("");
  const [copiedKey, setCopiedKey] = useState<"daemon" | "pack" | null>(null);

  const unsubRef = useRef<(() => void) | null>(null);
  const completedNotifiedRef = useRef<number | null>(null);
  const wasOpenRef = useRef(false);
  const openPropsRef = useRef({ initialMode, initialLesson, initialInstructions, lessons });
  openPropsRef.current = { initialMode, initialLesson, initialInstructions, lessons };

  // Reset form cleanly ONLY on closed -> open transition (never wipe activeTask when parent reloads lessons)
  useEffect(() => {
    if (!open) {
      wasOpenRef.current = false;
      unsubRef.current?.();
      unsubRef.current = null;
      return;
    }
    if (wasOpenRef.current) return;
    wasOpenRef.current = true;

    const {
      initialMode: initMode,
      initialLesson: initLesson,
      initialInstructions: initInstr,
      lessons: initLessons,
    } = openPropsRef.current;
    setMode(initMode);
    setContentFormat(initLesson?.content_format === "html_explorable" ? "html_explorable" : "markdown");
    setSelectedNoteId(initLesson?.id ?? initLessons[0]?.id ?? null);
    setTopic(initLesson ? cleanCurriculumLessonTitle(initLesson.title) || initLesson.title : "");
    setSourceRepo(initLesson?.source_repo || "");
    setInstructions(initInstr || "");
    setError(null);
    setActiveTask(null);
    setTaskPackMarkdown("");
    setPasteJson("");
    setCopiedKey(null);
    setPersExpanded(false);
    completedNotifiedRef.current = null;

    if (demoReadonly) return;

    let cancelled = false;
    setRunnersLoading(true);
    curriculumApi
      .listAuthorRunners()
      .then((res) => {
        if (cancelled) return;
        setRunnersData(res);
        const repos = [...(res.managed_repos || []), ...(res.authorized_roots || [])];
        if (initMode === "create" && !initLesson?.source_repo && repos.length > 0) {
          setSourceRepo(repos[0]);
        }
        const builtin = res.runners.find((r) => r.runner_id === "builtin");
        if (initMode === "update" && !initLesson?.source_repo) {
          setSelectedRunnerId("cloud_concept");
        } else if (builtin?.available) {
          setSelectedRunnerId("builtin");
        } else if (initMode === "create") {
          setSelectedRunnerId("cloud_concept");
        } else {
          setSelectedRunnerId("task_pack");
        }
      })
      .catch((err) => {
        if (!cancelled) setError(normalizeError(err));
      })
      .finally(() => {
        if (!cancelled) setRunnersLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [demoReadonly, open]);

  // Escape key closes modal when not mid-submit
  useEffect(() => {
    if (!open) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape" && !submitting) onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose, open, submitting]);

  // Notify parent once when task transitions to completed
  useEffect(() => {
    if (!activeTask || (activeTask.status || "").toUpperCase() !== "COMPLETED") return;
    if (completedNotifiedRef.current === activeTask.task_id) return;
    completedNotifiedRef.current = activeTask.task_id;
    onCompleted?.(activeTask);
  }, [activeTask, onCompleted]);

  const targetLesson = useMemo(() => {
    if (initialLesson && (selectedNoteId == null || selectedNoteId === initialLesson.id)) {
      return initialLesson;
    }
    if (selectedNoteId != null) {
      return lessons.find((l) => l.id === selectedNoteId) ?? null;
    }
    return null;
  }, [initialLesson, lessons, selectedNoteId]);

  const runners = useMemo<CurriculumAuthorRunnerInfo[]>(() => {
    if (runnersData?.runners?.length) return runnersData.runners;
    return [
      {
        runner_id: "builtin",
        runner_type: "builtin",
        name: english ? "Built-in Local Author Engine" : "内置本机精讲引擎",
        available: false,
        requires_edge_wss: true,
        supports_modes: ["create", "update"],
      },
      {
        runner_id: "cloud_concept",
        runner_type: "cloud_concept",
        name: english ? "Cloud Knowledge Concept Mode" : "云端知识库模式",
        available: true,
        requires_edge_wss: false,
        supports_modes: ["concept_cloud", "update"],
      },
      {
        runner_id: "mcp_pull",
        runner_type: "mcp_pull",
        name: english ? "External IDE Collaboration" : "外部 IDE 协作",
        available: true,
        requires_edge_wss: false,
        supports_modes: ["create", "update", "concept_cloud"],
      },
      {
        runner_id: "task_pack",
        runner_type: "task_pack",
        name: english ? "Export Task Pack & Paste-Back" : "导出任务包与回贴",
        available: true,
        requires_edge_wss: false,
        supports_modes: ["create", "update", "concept_cloud"],
      },
    ];
  }, [runnersData, english]);

  const runnerCompatibleWithMode = (runner: CurriculumAuthorRunnerInfo, m: "create" | "update"): boolean => {
    const supported = runner.supports_modes || [];
    if (m === "create") {
      return supported.includes("create") || supported.includes("concept_cloud");
    }
    // Never let pure-concept cloud mode overwrite a repo-backed lesson on incremental update
    if (runner.runner_type === "cloud_concept") {
      return !Boolean(targetLesson?.source_repo);
    }
    return supported.includes("update");
  };

  const compatibleRunners = useMemo(
    () => runners.filter((r) => runnerCompatibleWithMode(r, mode)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [runners, mode, targetLesson?.source_repo],
  );

  // Auto-switch selected runner if current runner is incompatible with the toggled mode
  useEffect(() => {
    if (compatibleRunners.length === 0) return;
    if (!compatibleRunners.some((r) => r.runner_id === selectedRunnerId)) {
      const preferred =
        compatibleRunners.find((r) => r.runner_id === "builtin" && r.available) ??
        compatibleRunners.find((r) => r.available) ??
        compatibleRunners[0];
      if (preferred) setSelectedRunnerId(preferred.runner_id);
    }
  }, [compatibleRunners, selectedRunnerId]);

  const selectedRunner = useMemo(
    () => compatibleRunners.find((r) => r.runner_id === selectedRunnerId) ?? compatibleRunners[0] ?? runners[0],
    [compatibleRunners, runners, selectedRunnerId],
  );

  const repoChoices = useMemo(() => {
    const set = new Set<string>();
    if (initialLesson?.source_repo) set.add(initialLesson.source_repo);
    for (const r of runnersData?.managed_repos || []) if (r) set.add(r);
    for (const r of runnersData?.authorized_roots || []) if (r) set.add(r);
    return Array.from(set);
  }, [initialLesson?.source_repo, runnersData]);

  const view: ModalView = useMemo(() => {
    if (!activeTask) return "configure";
    const st = (activeTask.status || "").toUpperCase();
    if (st === "COMPLETED") return "completed";
    if (st === "FAILED" || st === "CANCELLED") return "failed";
    if (
      activeTask.runner_type === "task_pack" ||
      (activeTask.runner_type === "mcp_pull" && (st === "QUEUED" || st === "PENDING"))
    ) {
      return "task_pack";
    }
    return "streaming";
  }, [activeTask]);

  if (!open) return null;

  const isSelectedEdgeOffline = Boolean(
    selectedRunner && selectedRunner.requires_edge_wss && !selectedRunner.available,
  );

  function startStream(taskId: number) {
    unsubRef.current?.();
    unsubRef.current = subscribeAuthorTaskEvents(taskId, {
      onUpdate: (updated) => {
        setActiveTask(updated);
      },
      onError: () => {
        /* fallback polling handles transient hiccups */
      },
    });
  }

  async function handleStart() {
    if (demoReadonly || !selectedRunner) return;
    if (mode === "create" && !topic.trim()) {
      setError(text("请先输入想要生成的精讲主题。", "Please enter a topic for the new lesson."));
      return;
    }
    if (mode === "update" && !targetLesson) {
      setError(text("请选择要增量更新的既有讲义。", "Please select an existing lesson to update."));
      return;
    }
    if (isSelectedEdgeOffline) {
      setError(
        text(
          "当前所选引擎需要本机设备在线，请先在终端运行 interviewbuddy daemon start，或切换为云端模式 / 任务包模式。",
          "The selected engine requires your local device online. Run `interviewbuddy daemon start` or switch to Cloud / Task Pack mode.",
        ),
      );
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const effectiveMode: CurriculumAuthorMode =
        selectedRunner.runner_type === "cloud_concept" && mode === "create"
          ? "concept_cloud"
          : mode;

      const res = await curriculumApi.createAuthorTask({
        mode: effectiveMode,
        content_format: contentFormat,
        topic:
          mode === "update" && targetLesson
            ? cleanCurriculumLessonTitle(targetLesson.title) || targetLesson.title
            : topic.trim(),
        note_id: mode === "update" && targetLesson ? targetLesson.id : undefined,
        external_key: mode === "update" && targetLesson?.external_key ? targetLesson.external_key : undefined,
        domain_id: mode === "update" ? targetLesson?.domain_id ?? undefined : undefined,
        topic_id: mode === "update" ? targetLesson?.topic_id ?? undefined : undefined,
        order_no: mode === "update" ? targetLesson?.order_no ?? undefined : undefined,
        source_repo:
          selectedRunner.runner_type === "cloud_concept" ? undefined : sourceRepo.trim() || undefined,
        user_instructions: instructions.trim(),
        runner_type: selectedRunner.runner_type as CurriculumAuthorRunnerType,
        runner_id: selectedRunner.runner_id,
      });

      setActiveTask(res.task);
      if (res.task_pack_markdown) {
        setTaskPackMarkdown(res.task_pack_markdown);
      } else if (
        res.task.runner_type === "task_pack" ||
        res.task.runner_type === "mcp_pull"
      ) {
        try {
          const packRes = await curriculumApi.getAuthorTaskPack(res.task.task_id);
          setTaskPackMarkdown(packRes.task_pack_markdown);
        } catch {
          /* user can retry copy button */
        }
      }

      if (res.task.runner_type !== "task_pack" && !isTerminalAuthorStatus(res.task.status)) {
        startStream(res.task.task_id);
      }
      if (!res.ok && res.message) {
        setError(res.message);
      }
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setSubmitting(false);
    }
  }

  async function handleCopyCommand() {
    const ok = await copyTextToClipboard("interviewbuddy daemon start");
    if (ok) {
      setCopiedKey("daemon");
      setTimeout(() => setCopiedKey((cur) => (cur === "daemon" ? null : cur)), 2000);
    }
  }

  async function handleCopyTaskPack() {
    if (!activeTask) return;
    let md = taskPackMarkdown;
    if (!md) {
      try {
        const res = await curriculumApi.getAuthorTaskPack(activeTask.task_id);
        md = res.task_pack_markdown;
        setTaskPackMarkdown(md);
      } catch (err) {
        setError(normalizeError(err));
        return;
      }
    }
    const ok = await copyTextToClipboard(md);
    if (ok) {
      setCopiedKey("pack");
      setTimeout(() => setCopiedKey((cur) => (cur === "pack" ? null : cur)), 2000);
    }
  }

  async function handleSubmitPasteBack() {
    if (!activeTask || !pasteJson.trim()) return;
    setSubmitting(true);
    setError(null);
    try {
      const parsed = JSON.parse(pasteJson) as Record<string, unknown>;
      const lesson =
        parsed && typeof parsed === "object" && parsed.lesson && typeof parsed.lesson === "object"
          ? (parsed.lesson as Record<string, unknown>)
          : parsed;
      const staleProposals = Array.isArray(parsed.stale_memory_proposals)
        ? (parsed.stale_memory_proposals as Array<Record<string, unknown>>)
        : [];
      const res = await curriculumApi.submitAuthorTaskArtifact(activeTask.task_id, {
        lesson,
        stale_memory_proposals: staleProposals,
        submitted_by: "web_paste_back",
      });
      setActiveTask(res.task);
      if (isTerminalAuthorStatus(res.task.status)) {
        unsubRef.current?.();
        unsubRef.current = null;
      }
      if (!res.ok && res.validation?.errors?.length) {
        setError(res.validation.errors.slice(0, 4).join("；"));
      }
    } catch (err) {
      setError(
        err instanceof SyntaxError
          ? text("JSON 格式无效，请检查大括号与引号后重试。", "Invalid JSON syntax. Please check and retry.")
          : normalizeError(err),
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function handleCancelTask() {
    if (!activeTask || cancelling) return;
    setCancelling(true);
    try {
      const res = await curriculumApi.cancelAuthorTask(activeTask.task_id);
      unsubRef.current?.();
      unsubRef.current = null;
      setActiveTask(res.task);
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setCancelling(false);
    }
  }

  const packKb = taskPackMarkdown ? (new Blob([taskPackMarkdown]).size / 1024).toFixed(1) : null;
  const activeStageIdx = stageIndexFor(activeTask?.stage, activeTask?.progress_pct ?? 0);
  const valStats = (activeTask?.validation?.stats || {}) as Record<string, unknown>;
  const importRes = activeTask?.result?.import_result;
  const cardsCount =
    typeof valStats.cards === "number"
      ? valStats.cards
      : typeof valStats.cards_count === "number"
        ? valStats.cards_count
        : importRes && (typeof importRes.cards_created === "number" || typeof importRes.cards_updated === "number")
          ? (importRes.cards_created || 0) + (importRes.cards_updated || 0)
          : null;
  const sectionsCount =
    typeof importRes?.section_count === "number"
      ? importRes.section_count
      : typeof valStats.h2_sections === "number"
        ? valStats.h2_sections
        : typeof valStats.total_sections === "number"
          ? valStats.total_sections
          : typeof valStats.sections === "number"
            ? valStats.sections
            : typeof valStats.section_count === "number"
              ? valStats.section_count
              : null;
  const resultNoteId = importRes?.note_id ?? activeTask?.note_id ?? null;
  const staleProposalsCount = Array.isArray(activeTask?.stale_memory_proposals)
    ? activeTask.stale_memory_proposals.length
    : 0;
  const isCloudConceptResult = activeTask?.runner_type === "cloud_concept";
  const sourceRedactedResult = activeTask?.result?.source_redacted !== false;

  const dialogNode = (
    <div
      className="cp-author-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="cp-author-modal-title"
      data-testid="curriculum-author-modal"
      onMouseDown={(ev) => {
        if (ev.target === ev.currentTarget && !submitting) onClose();
      }}
    >
      <div className="cp-author-card">
        <div className="cp-author-drag-handle" aria-hidden="true" />

        <header className="cp-author-head">
          <div className="cp-author-head-main">
            {view === "completed" ? (
              <span className="cp-author-ok-circle" aria-hidden="true">
                <Check size={16} />
              </span>
            ) : null}
            <div>
              <h2 id="cp-author-modal-title">
                {view === "completed"
                  ? text(
                      `${activeTask?.mode === "update" ? "增量更新已完成" : "精讲讲义已生成"}`,
                      activeTask?.mode === "update" ? "Lesson Update Complete" : "Lesson Generated",
                    )
                  : view === "streaming"
                    ? text(
                        `正在${activeTask?.mode === "update" ? "增量更新" : "生成"}精讲讲义`,
                        activeTask?.mode === "update" ? "Updating Lesson…" : "Generating Lesson…",
                      )
                    : view === "task_pack"
                      ? text("离线协作 · 任务包与回贴", "Offline Collaboration · Task Pack")
                      : text("AI 生成或更新精讲讲义", "AI Author & Update Lesson")}
              </h2>
              <p>
                {view === "completed"
                  ? text(
                      "内容结构校验通过并完成行号锚定 · 原个人批注与抽查进度零丢失。",
                      "Lesson structure verified with line anchors. Personal notes & SRS intervals preserved.",
                    )
                  : view === "streaming"
                    ? text(
                        "仅重修漂移章节，实时校验源码锚点与个人学习画像融合。",
                        "Updating drifted sections with grounded source anchoring and your learner profile.",
                      )
                    : text(
                        "按你的真实源码与学习画像生成，增量更新绝不覆盖个人笔记与抽查进度。",
                        "Grounded in your codebase and learner memory. Updates never overwrite personal notes or SRS.",
                      )}
              </p>
            </div>
          </div>

          <button
            type="button"
            className="cp-author-close-btn"
            data-testid="curriculum-author-close-btn"
            aria-label={text("关闭弹窗", "Close dialog")}
            disabled={submitting}
            onClick={onClose}
          >
            <X size={16} />
          </button>
        </header>

        <div className="cp-author-body">
          {demoReadonly ? (
            <div className="cp-author-callout is-info" data-testid="curriculum-author-demo-notice">
              <div className="cp-author-callout-row">
                <span className="cp-author-callout-title">
                  <Lock size={14} aria-hidden="true" />
                  {text("当前为只读体验模式", "Read-Only Demo Mode")}
                </span>
              </div>
              <p className="cp-author-callout-desc">
                {text(
                  "体验账号可完整浏览系统精讲与抽查卡；登录后即可使用 AI 精讲生成、本机源码增量更新与记忆联动。",
                  "Demo accounts can browse lessons and SRS cards. Sign in to generate or incrementally update lessons.",
                )}
              </p>
            </div>
          ) : null}

          {view === "configure" ? (
            <>
              {patchSummaryHint ? (
                <div className="cp-author-callout is-info" data-testid="curriculum-author-patch-hint">
                  <p className="cp-author-callout-desc">{patchSummaryHint}</p>
                </div>
              ) : null}
              {/* Segmented Create / Update Switch */}
              <div
                className="cp-author-segmented"
                role="tablist"
                aria-label={text("生成模式", "Authoring mode")}
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={mode === "create"}
                  data-testid="author-mode-create"
                  className={`cp-author-seg-btn${mode === "create" ? " is-active" : ""}`}
                  onClick={() => setMode("create")}
                >
                  {text("生成新讲义", "Create New")}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={mode === "update"}
                  data-testid="author-mode-update"
                  className={`cp-author-seg-btn${mode === "update" ? " is-active" : ""}`}
                  onClick={() => setMode("update")}
                >
                  {text("增量更新已有讲义", "Incremental Update")}
                </button>
              </div>

              {/* Lesson Format Switch (Markdown vs Interactive HTML Explorable) */}
              <div className="cp-author-field">
                <span className="cp-author-label">{text("讲义形态", "Lesson Format")}</span>
                <div
                  className="cp-author-segmented"
                  role="tablist"
                  aria-label={text("讲义输出格式", "Lesson output format")}
                >
                  <button
                    type="button"
                    role="tab"
                    aria-selected={contentFormat === "markdown"}
                    data-testid="author-format-markdown"
                    className={`cp-author-seg-btn${contentFormat === "markdown" ? " is-active" : ""}`}
                    disabled={demoReadonly || submitting}
                    onClick={() => setContentFormat("markdown")}
                  >
                    {text("标准精讲（Markdown）", "Standard Markdown")}
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={contentFormat === "html_explorable"}
                    data-testid="author-format-html"
                    className={`cp-author-seg-btn${contentFormat === "html_explorable" ? " is-active" : ""}`}
                    disabled={demoReadonly || submitting}
                    onClick={() => setContentFormat("html_explorable")}
                  >
                    {text("可交互实验讲义（HTML）", "Explorable HTML")}
                  </button>
                </div>
              </div>

              {/* Topic / Target Lesson + Repo */}
              <div className="cp-author-grid-2">
                {mode === "create" ? (
                  <label className="cp-author-field">
                    <span className="cp-author-label">{text("讲义主题", "Lesson Topic")}</span>
                    <input
                      type="text"
                      className="cp-author-input"
                      data-testid="author-topic-input"
                      value={topic}
                      onChange={(e) => setTopic(e.target.value)}
                      placeholder={text(
                        "如：Hybrid RAG v2 混合检索与重排架构",
                        "e.g. Hybrid RAG v2 Retrieval & Reranking",
                      )}
                      disabled={demoReadonly || submitting}
                    />
                  </label>
                ) : (
                  <label className="cp-author-field">
                    <span className="cp-author-label">{text("选择要更新的讲义", "Target Lesson")}</span>
                    {initialLesson && lessons.length === 0 ? (
                      <input
                        type="text"
                        className="cp-author-input"
                        value={cleanCurriculumLessonTitle(initialLesson.title) || initialLesson.title}
                        readOnly
                      />
                    ) : (
                      <select
                        className="cp-author-select"
                        data-testid="author-target-lesson-select"
                        value={selectedNoteId ?? ""}
                        onChange={(e) => {
                          const nextId = Number(e.target.value);
                          setSelectedNoteId(Number.isFinite(nextId) ? nextId : null);
                          const found = lessons.find((l) => l.id === nextId);
                          setSourceRepo(found?.source_repo || "");
                          if (found) {
                            setContentFormat(found.content_format === "html_explorable" ? "html_explorable" : "markdown");
                          }
                        }}
                        disabled={demoReadonly || submitting}
                      >
                        {lessons.map((l) => (
                          <option key={l.id} value={l.id}>
                            {l.order_no != null ? `${l.order_no}. ` : ""}
                            {cleanCurriculumLessonTitle(l.title) || l.title}
                          </option>
                        ))}
                      </select>
                    )}
                  </label>
                )}

                <label className="cp-author-field">
                  <span className="cp-author-label">{text("关联本机代码仓（可选）", "Local Repo (Optional)")}</span>
                  {repoChoices.length > 0 ? (
                    <select
                      className="cp-author-select"
                      data-testid="author-repo-select"
                      value={sourceRepo}
                      onChange={(e) => setSourceRepo(e.target.value)}
                      disabled={demoReadonly || submitting}
                    >
                      <option value="">{text("不指定代码仓（按概念或自动推断）", "None (concept or auto)")}</option>
                      {repoChoices.map((repo) => (
                        <option key={repo} value={repo}>
                          {repo}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      type="text"
                      className="cp-author-input"
                      data-testid="author-repo-input"
                      value={sourceRepo}
                      onChange={(e) => setSourceRepo(e.target.value)}
                      placeholder={text("如：d:/agent-interview", "e.g. /path/to/repo")}
                      disabled={demoReadonly || submitting}
                    />
                  )}
                </label>
              </div>

              <label className="cp-author-field">
                <span className="cp-author-label">{text("重点要求（可选）", "Focus Instructions (Optional)")}</span>
                <textarea
                  className="cp-author-textarea"
                  data-testid="author-instructions-input"
                  rows={2}
                  value={instructions}
                  onChange={(e) => setInstructions(e.target.value)}
                  placeholder={text(
                    "例如：结合我之前的系统架构背景类比，并重点核对最近改动的核心文件与边界条件。",
                    "e.g. Compare with my prior backend experience and verify recently changed files.",
                  )}
                  disabled={demoReadonly || submitting}
                />
              </label>

              {/* 4-Layer Personalization Disclosure Pill */}
              <div className="cp-author-pers-box" data-testid="author-personalization-pill">
                <button
                  type="button"
                  className="cp-author-pers-toggle"
                  aria-expanded={persExpanded}
                  onClick={() => setPersExpanded((v) => !v)}
                >
                  <span className="cp-author-pers-left">
                    <Sparkles size={14} aria-hidden="true" />
                    <span>
                      {text(
                        "已自动融合个人画像、核心记忆、薄弱抽查项与个人批注",
                        "Auto-fusing your profile, memories, weak SRS skills & personal notes",
                      )}
                    </span>
                  </span>
                  {persExpanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                </button>
                {persExpanded ? (
                  <div className="cp-author-pers-detail">
                    {text("撰写与更新时会自动注入 4 层个性化上下文：", "Four personalization layers are injected automatically:")}
                    <ul>
                      <li>{text("职业背景与目标岗位画像（用你熟悉的架构做类比）", "Career profile & target role for tailored analogies")}</li>
                      <li>{text("与本主题相关的已确认长期记忆（并在发现源码过时时生成待审批建议）", "Topic-scoped memories (proposing updates for review if code drifted)")}</li>
                      <li>{text("近期失分薄弱知识点与高频遗忘卡片（强化针对性拆解与反例）", "Weak IRT skills & high-lapse SRS cards for targeted drills")}</li>
                      <li>{text("既有个人笔记只读参考（绝不覆盖你的手写批注）", "Read-only personal notes context (never overwritten)")}</li>
                    </ul>
                  </div>
                ) : null}
              </div>

              {/* Execution Engine Selector */}
              <div className="cp-author-field">
                <span className="cp-author-label">
                  {runnersLoading
                    ? text("选择生成方式（正在检测本机连接…）", "Execution Mode (checking local bridge…)")
                    : text("选择生成方式", "Execution Mode")}
                </span>
                <div className="cp-author-runners" role="radiogroup" aria-label={text("生成方式", "Execution mode")}>
                  {compatibleRunners.map((runner) => {
                    const info = humanRunnerCopy(runner, english);
                    const selected = runner.runner_id === selectedRunnerId;
                    return (
                      <button
                        key={runner.runner_id}
                        type="button"
                        role="radio"
                        aria-checked={selected}
                        data-testid={`author-runner-${runner.runner_id}`}
                        className={`cp-author-runner-item${selected ? " is-selected" : ""}`}
                        onClick={() => {
                          setSelectedRunnerId(runner.runner_id);
                          setError(null);
                        }}
                      >
                        <span className="cp-author-runner-left">
                          <span className="cp-author-radio" aria-hidden="true" />
                          <span className="cp-author-runner-copy">
                            <strong>{info.title}</strong>
                            <small>{info.desc}</small>
                          </span>
                        </span>
                        <span className={`cp-author-badge is-${info.badgeTone}`}>{info.badge}</span>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Offline Recovery Guidance when an Edge runner is chosen while offline */}
              {isSelectedEdgeOffline ? (
                <div className="cp-author-callout" data-testid="author-offline-recovery">
                  <span className="cp-author-callout-title">
                    <AlertTriangle size={15} aria-hidden="true" />
                    {text("本机设备当前离线，暂无法直读私有代码仓", "Local device is offline — cannot read private repo")}
                  </span>
                  <div className="cp-author-cmd-bar">
                    <code>interviewbuddy daemon start</code>
                    <button
                      type="button"
                      className="cp-author-btn is-sm"
                      data-testid="copy-daemon-cmd-btn"
                      onClick={() => void handleCopyCommand()}
                    >
                      <Copy size={12} aria-hidden="true" />
                      {copiedKey === "daemon" ? text("已复制", "Copied") : text("复制命令", "Copy")}
                    </button>
                  </div>
                  <div className="cp-author-links-row">
                    <Link
                      to="/settings?tab=devices"
                      className="cp-author-inline-link"
                      onClick={onClose}
                    >
                      {text("前往设备连接设置 →", "Open device settings →")}
                    </Link>
                    <button
                      type="button"
                      className="cp-author-inline-link"
                      data-testid="switch-to-task-pack-btn"
                      onClick={() => {
                        setSelectedRunnerId("task_pack");
                        setError(null);
                      }}
                    >
                      {text("改用离线任务包模式", "Switch to Task Pack mode")}
                    </button>
                  </div>
                </div>
              ) : null}
            </>
          ) : null}

          {view === "streaming" && activeTask ? (
            <>
              <div className="cp-author-progress-head">
                <strong>
                  {activeTask.topic || text("精讲撰写任务", "Lesson Authoring Task")}
                </strong>
                <span className="cp-author-pct-pill" data-testid="author-progress-pct">
                  {Math.max(0, Math.min(100, activeTask.progress_pct || 0))}%
                </span>
              </div>

              <div className="cp-author-progress-track" role="progressbar" aria-valuenow={activeTask.progress_pct || 0} aria-valuemin={0} aria-valuemax={100}>
                <div
                  className="cp-author-progress-fill"
                  style={{ width: `${Math.max(5, Math.min(100, activeTask.progress_pct || 5))}%` }}
                />
              </div>

              <div className="cp-author-stages" data-testid="author-stage-timeline">
                {PIPELINE_STAGES.map((st, idx) => {
                  const state = idx < activeStageIdx ? "done" : idx === activeStageIdx ? "active" : "pending";
                  return (
                    <div key={st.key} className={`cp-author-stage-row is-${state}`}>
                      <span className="cp-author-stage-left">
                        <span className={`cp-author-stage-dot is-${state}`} aria-hidden="true">
                          {state === "done" ? <Check size={10} /> : state === "active" ? "●" : "○"}
                        </span>
                        <span>{text(st.zh, st.en)}</span>
                      </span>
                      <span className="cp-author-stage-meta">
                        {state === "done"
                          ? text("已完成", "Done")
                          : state === "active"
                            ? text("执行中", "Running")
                            : text("等待中", "Queued")}
                      </span>
                    </div>
                  );
                })}
              </div>

              <div className="cp-author-log-box" data-testid="author-live-logs">
                <span className="cp-author-log-head">
                  {text("实时执行日志（已自动脱敏密钥与私有路径）", "Live execution log (secrets & private paths scrubbed)")}
                </span>
                {(activeTask.logs || []).length === 0 ? (
                  <span className="cp-author-log-line">
                    {activeTask.message ||
                      text("已建立实时进度连接，正在等待引擎汇报首个阶段…", "Connected to live progress stream, awaiting first stage…")}
                  </span>
                ) : (
                  (activeTask.logs || []).slice(-6).map((entry, idx) => (
                    <span key={idx} className="cp-author-log-line">
                      {typeof entry === "string"
                        ? entry
                        : `[${entry.stage || "run"}] ${entry.message || ""}`}
                    </span>
                  ))
                )}
              </div>
            </>
          ) : null}

          {view === "task_pack" && activeTask ? (
            <>
              {activeTask.runner_type === "mcp_pull" ? (
                <div className="cp-author-callout is-info" data-testid="author-mcp-waiting">
                  <span className="cp-author-callout-title">
                    <Sparkles size={14} aria-hidden="true" />
                    {text(
                      `已推送至外部 IDE 协作队列（任务 #${activeTask.task_id}）`,
                      `Queued for External IDE Agent (Task #${activeTask.task_id})`,
                    )}
                  </span>
                  <p className="cp-author-callout-desc">
                    {text(
                      "在 Antigravity / Cursor / WorkBuddy 中调用本地协作工具即可领单、读码撰写并自动回传；你也可以直接复制下方任务包手动回贴。",
                      "Claim this task from Antigravity / Cursor / WorkBuddy for automatic submission, or copy the task pack below.",
                    )}
                  </p>
                </div>
              ) : null}

              <div className="cp-author-step-card">
                <div className="cp-author-step-head">
                  <strong>{text("第一步 · 导出完整上下文任务包", "Step 1 · Export Full Context Task Pack")}</strong>
                  {packKb ? <span className="cp-author-badge is-neutral">{packKb} KB</span> : null}
                </div>
                <p className="cp-author-callout-desc">
                  {text(
                    "已自动打包你的个人画像、相关核心记忆、薄弱抽查项与严格 JSON 结构契约，复制到任意外部对话或 IDE 即可撰写。",
                    "Includes your learner profile, relevant memories, weak SRS skills, and the exact lesson JSON schema.",
                  )}
                </p>
                <div>
                  <button
                    type="button"
                    className="cp-author-btn"
                    data-testid="copy-task-pack-btn"
                    onClick={() => void handleCopyTaskPack()}
                  >
                    <Copy size={14} aria-hidden="true" />
                    {copiedKey === "pack"
                      ? text("已复制完整任务包 ✓", "Copied Task Pack ✓")
                      : text("一键复制完整任务包 Markdown", "Copy Task Pack Markdown")}
                  </button>
                </div>
              </div>

              <div className="cp-author-step-card">
                <div className="cp-author-step-head">
                  <strong>{text("第二步 · 粘贴生成的讲义 JSON 并校验入库", "Step 2 · Paste Lesson JSON to Validate & Save")}</strong>
                </div>
                <textarea
                  className="cp-author-textarea is-mono"
                  data-testid="task-pack-paste-textarea"
                  rows={6}
                  value={pasteJson}
                  onChange={(e) => setPasteJson(e.target.value)}
                  placeholder={
                    activeTask.content_format === "html_explorable"
                      ? '{\n  "external_key": "d2_prefix_kv_cache",\n  "title": "Prefix KV-Cache 可探索精讲",\n  "content_format": "html_explorable",\n  "body_html": "<!doctype html><html lang=\\"zh-CN\\">...</html>",\n  "cards": []\n}'
                      : '{\n  "external_key": "d2_bounded_react_loop",\n  "title": "第 05 讲 · ReAct 边界循环与上下文预算治理",\n  "body_markdown": "## 1. 核心痛点 {#pain}\\n...",\n  "cards": []\n}'
                  }
                />
              </div>
            </>
          ) : null}

          {view === "completed" && activeTask ? (
            <>
              <div className="cp-author-metrics" data-testid="author-completed-metrics">
                <div className="cp-author-metric-item">
                  <strong>
                    {sectionsCount != null
                      ? text(`${sectionsCount} 个章节`, `${sectionsCount} sections`)
                      : text("校验通过", "Verified")}
                  </strong>
                  <span>{text("内容结构校验通过", "Structure verified")}</span>
                </div>
                <div className="cp-author-metric-item">
                  <strong>
                    {cardsCount != null
                      ? text(`${cardsCount} 张抽查卡`, `${cardsCount} SRS cards`)
                      : text("卡片已同步", "Cards synced")}
                  </strong>
                  <span>{text("原复习间隔全量保留", "Prior SRS intervals kept")}</span>
                </div>
                <div className="cp-author-metric-item">
                  <strong>
                    {isCloudConceptResult
                      ? text("纯概念模式", "Concept Mode")
                      : sourceRedactedResult
                        ? text("已脱敏入库", "Privacy Checked")
                        : text("已按授权入库", "Saved (Opt-in)")}
                  </strong>
                  <span>
                    {isCloudConceptResult
                      ? text("未读取本地私有代码", "No local private source read")
                      : sourceRedactedResult
                        ? text("私有源码原文不出本机", "No raw source leaked")
                        : text("已按工作区授权保留代码片段", "Code snippets kept per grant")}
                  </span>
                </div>
              </div>

              {staleProposalsCount > 0 ? (
                <div className="cp-author-callout" data-testid="author-stale-memory-callout">
                  <div className="cp-author-callout-row">
                    <div>
                      <span className="cp-author-callout-title">
                        <AlertTriangle size={15} aria-hidden="true" />
                        {text(
                          `检测到 ${staleProposalsCount} 条历史记忆与最新源码不一致`,
                          `${staleProposalsCount} historical memory mismatch(es) detected`,
                        )}
                      </span>
                      <p className="cp-author-callout-desc">
                        {text(
                          "已生成待确认更新建议，绝不会静默覆盖你的原有记忆。",
                          "Created pending update proposals for your review — original memory remains untouched.",
                        )}
                      </p>
                    </div>
                    <Link
                      to="/library/memory"
                      className="cp-author-btn is-sm"
                      data-testid="author-review-stale-memory-link"
                      onClick={onClose}
                    >
                      {text("前往审批 →", "Review →")}
                    </Link>
                  </div>
                </div>
              ) : null}
            </>
          ) : null}

          {view === "failed" && activeTask ? (
            <div className="cp-author-callout" data-testid="author-failed-notice">
              <span className="cp-author-callout-title">
                <AlertTriangle size={15} aria-hidden="true" />
                {(activeTask.status || "").toUpperCase() === "CANCELLED"
                  ? text("任务已取消", "Task Cancelled")
                  : text("精讲生成未完成", "Authoring Did Not Complete")}
              </span>
              <p className="cp-author-callout-desc">
                {activeTask.error_message || text("请检查模型配置或本机设备连接后重试。", "Check model config or local device connection and retry.")}
              </p>
            </div>
          ) : null}

          <ErrorNotice error={error} inlineDetails />
        </div>

        <footer className="cp-author-foot">
          <span className="cp-author-foot-hint">
            {view === "configure"
              ? text("私有源码默认脱敏，绝不上传原文至云端", "Private source stays local by default")
              : view === "task_pack"
                ? text("入库前自动执行内容结构校验与脱敏扫描", "Auto-validates lesson structure & redaction before saving")
                : view === "completed" && resultNoteId
                  ? text(`讲义编号 #${resultNoteId}`, `Lesson #${resultNoteId}`)
                  : ""}
          </span>

          <div className="cp-author-foot-actions">
            {view === "configure" ? (
              <>
                <button type="button" className="cp-author-btn" onClick={onClose} disabled={submitting}>
                  {text("取消", "Cancel")}
                </button>
                <button
                  type="button"
                  className="cp-author-btn is-primary"
                  data-testid="author-start-btn"
                  disabled={demoReadonly || submitting || isSelectedEdgeOffline}
                  onClick={() => void handleStart()}
                >
                  <Sparkles size={14} aria-hidden="true" />
                  {submitting
                    ? text("正在启动…", "Starting…")
                    : mode === "update"
                      ? text("开始增量更新", "Start Update")
                      : text("开始生成精讲", "Generate Lesson")}
                </button>
              </>
            ) : null}

            {view === "streaming" ? (
              <>
                <button
                  type="button"
                  className="cp-author-btn"
                  data-testid="author-cancel-task-btn"
                  disabled={cancelling}
                  onClick={() => void handleCancelTask()}
                >
                  {cancelling ? text("取消中…", "Cancelling…") : text("取消任务", "Cancel Task")}
                </button>
                <button type="button" className="cp-author-btn is-primary" onClick={onClose}>
                  {text("转入后台继续", "Continue in Background")}
                </button>
              </>
            ) : null}

            {view === "task_pack" ? (
              <>
                <button type="button" className="cp-author-btn" onClick={onClose} disabled={submitting}>
                  {text("稍后再贴", "Close")}
                </button>
                <button
                  type="button"
                  className="cp-author-btn is-primary"
                  data-testid="task-pack-submit-btn"
                  disabled={submitting || !pasteJson.trim()}
                  onClick={() => void handleSubmitPasteBack()}
                >
                  {submitting ? text("校验入库中…", "Validating…") : text("校验并写入精讲库", "Validate & Save")}
                </button>
              </>
            ) : null}

            {view === "completed" ? (
              <>
                <button type="button" className="cp-author-btn" onClick={onClose}>
                  {text("留在当前页", "Stay Here")}
                </button>
                {resultNoteId ? (
                  onOpenLesson ? (
                    <button
                      type="button"
                      className="cp-author-btn is-primary"
                      data-testid="author-open-result-btn"
                      onClick={() => {
                        onOpenLesson(resultNoteId);
                        onClose();
                      }}
                    >
                      {text("立即刷新精读正文 →", "Refresh & Read →")}
                    </button>
                  ) : (
                    <Link
                      to={`/chat?study_note=${resultNoteId}&tab=read`}
                      className="cp-author-btn is-primary"
                      data-testid="author-open-result-link"
                      onClick={onClose}
                    >
                      {text("立即进入精读 →", "Open in Reader →")}
                    </Link>
                  )
                ) : null}
              </>
            ) : null}

            {view === "failed" ? (
              <>
                <button type="button" className="cp-author-btn" onClick={onClose}>
                  {text("关闭", "Close")}
                </button>
                <button
                  type="button"
                  className="cp-author-btn is-primary"
                  onClick={() => {
                    setActiveTask(null);
                    setError(null);
                  }}
                >
                  {text("返回重新配置", "Reconfigure")}
                </button>
              </>
            ) : null}
          </div>
        </footer>
      </div>
    </div>
  );

  // Portal into .interview-app (keeping theme CSS tokens intact) so StudySplitPane's
  // CSS `container` / `overflow: hidden` never traps position:fixed or z-index.
  const portalTarget =
    typeof document !== "undefined" && typeof document.querySelector === "function"
      ? (document.querySelector(".interview-app") ?? document.body ?? null)
      : null;
  if (portalTarget && typeof portalTarget.appendChild === "function") {
    return createPortal(dialogNode, portalTarget);
  }
  return dialogNode;
}
