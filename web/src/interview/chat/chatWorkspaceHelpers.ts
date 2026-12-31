import type { ReactNode } from "react";
import type { BackgroundTaskItem } from "../../api/client";
import type { CurriculumNoteDetail, StudyContextPayload } from "../../api/curriculum";
import type { PackSummary } from "../../api/packs";
import type { ChatHeroData } from "../../query/keys";
import type { StudyPaneAskRequest } from "../study-pane/StudyCurriculumReader";
import type {
  AuthorizedFolderMeta,
  AuthorizedFolderPayload,
  ContextAttachment,
  ExamReviewMode,
  Intent,
  InterviewerPressure,
  Message,
  MockPurpose,
  Role,
  WorkflowRun,
} from "./model";

type ExamConfig = (options: {
  sessionId?: number;
  topic?: string;
  onDismiss?: () => void;
  onLiveExamStarted?: (task: BackgroundTaskItem) => void;
}) => ReactNode;

export type ChatWorkspaceProps = { renderExamConfig?: ExamConfig };
export type ChatPanel = { intent: Intent | "project"; topic?: string; focus?: number };
export type ChatQuestion = { id: number; title: string };

export interface HeroStageSummary {
  loaded: boolean;
  targetRole: string;
  targetLevel: string;
  hasProjects: boolean;
  hasJd: boolean;
  hasHistory: boolean;
  evidenceTotal: number;
  todayTask: { id: number; title: string; est_minutes?: number } | null;
  topGap: { name: string; level: number | null; target_level: number | null } | null;
}

export interface SendMessageDetails {
  projectId?: number;
  questionId?: number;
  actionOverride?: string;
  modelId?: string;
  activeSkill?: string;
  activeSkills?: string[];
  skillParams?: Record<string, string>;
  skillParamsMap?: Record<string, Record<string, string>>;
  authorizedFolder?: AuthorizedFolderPayload;
  disableNlProjectBind?: boolean;
  contextAttachments?: Array<{
    id?: string;
    kind: string;
    ref_id?: string | number;
    label: string;
    subtitle?: string;
    url?: string;
    content_preview?: string;
    meta?: Record<string, unknown>;
    pinned?: boolean;
    unpin?: boolean;
  }>;
  mock?: { run: WorkflowRun; purpose: MockPurpose };
  viewportExamId?: number;
  reviewMode?: ExamReviewMode;
  examReview?: {
    examId: number;
    examOrderNo?: number | null;
    reviewMode?: ExamReviewMode;
    rubricCriterion?: string | null;
  };
  studyContext?: StudyContextPayload;
  questionPeekContext?: { short_code: string; title?: string | null };
}

export interface SendMessageOptions extends SendMessageDetails {
  fromComposer?: boolean;
}

export const roleActions: Record<Role, ChatPanel["intent"]> = {
  interviewer: "practice",
  exam: "exam",
  coach: "plan",
  analyst: "benchmark",
  resume: "project",
  collect: "import",
};

export const enMockStageNames = [
  "Preparation",
  "Introduction",
  "Technical",
  "System design",
  "Behavioral",
  "Review",
];

export const POST_PROSE_BLOCK_TYPES = new Set([
  "micro_check",
  "interview_playbook",
  "interactive_lab",
  "demo",
]);

export function restore(key: string) {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

export function remember(key: string, value: string) {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch {
    /* Private windows may prevent storage. */
  }
}

export function readPressure(key: string): InterviewerPressure {
  const saved = restore(key);
  if (saved === "gentle" || saved === "realistic" || saved === "stress") return saved;
  return "realistic";
}

export function attachmentLabel(file: { kind?: string; mode?: string }, english: boolean) {
  if (file.mode === "vision_direct") return english ? "Vision" : "视觉直传";
  if (file.mode === "vision") return english ? "Vision" : "视觉识别";
  if (file.mode === "doc_direct" || file.mode === "text_direct") return english ? "Document" : "文档直传";
  if (file.mode === "ocr" || file.mode === "ocr_fallback") return "OCR";
  if (file.mode === "vision_partial") return english ? "Partial" : "部分识别";
  if (["failed", "vision_failed", "vision_skipped"].includes(file.mode ?? "")) {
    return english ? "Read failed" : "识别失败";
  }
  if (file.kind === "image") return english ? "Image" : "图片";
  return english ? "Document" : "文档";
}

export function formatTrustDuration(ms?: number): string | null {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return null;
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

export function studyAction(role: Role, content: string, questionId?: number) {
  if (questionId) return "critique";
  if (role === "interviewer") return "interview";
  if (role === "resume" && /\bJD\b|岗位|职位/i.test(content)) return "jd";
  if (role === "resume") return "project";
  return "explain";
}

export function isActionReply(message?: Message) {
  return Boolean(message?.config_cards?.length || message?.tool_proposals?.length);
}

export function buildPressureDirective(
  prompt: string,
  english: boolean,
  pressure: InterviewerPressure,
  interruptEnabled: boolean,
) {
  const styleLine = english
    ? pressure === "gentle"
      ? "[Interviewer style: Gentle guidance]"
      : pressure === "stress"
        ? "[Interviewer style: High-pressure stress follow-ups]"
        : "[Interviewer style: Realistic interview]"
    : pressure === "gentle"
      ? "[面试官风格：温和引导]"
      : pressure === "stress"
        ? "[面试官风格：压力追问]"
        : "[面试官风格：真实面试]";
  const interruptLine = interruptEnabled
    ? english
      ? " [Follow-up interruptions enabled]"
      : " [允许打断追问]"
    : "";
  return `${prompt}\n${styleLine}${interruptLine}`;
}

export function resolveActivePack(
  packCatalog: PackSummary[],
  activePackHint: string | undefined,
  activeIndustryHint: string | undefined,
  defaultPackId: string,
): PackSummary | null {
  return (
    packCatalog.find((p) => (activePackHint ? p.id === activePackHint : false)) ??
    packCatalog.find(
      (p) =>
        Boolean(activeIndustryHint) &&
        (p.industry_key === activeIndustryHint ||
          p.legacy_industry_aliases.includes(activeIndustryHint ?? "")),
    ) ??
    packCatalog.find((p) => p.id === defaultPackId) ??
    packCatalog.find((p) => p.is_default) ??
    packCatalog[0] ??
    null
  );
}

export function deriveHeroStageSummary(raw: ChatHeroData | undefined): HeroStageSummary {
  if (!raw) {
    return {
      loaded: false,
      targetRole: "",
      targetLevel: "",
      hasProjects: false,
      hasJd: false,
      hasHistory: false,
      evidenceTotal: 0,
      todayTask: null,
      topGap: null,
    };
  }
  const dash = raw.dash;
  const domains = Array.isArray(dash?.domains) ? dash.domains : [];
  const belowTarget = domains
    .filter(
      (d) =>
        d.status === "BELOW_TARGET" ||
        (typeof d.level === "number" &&
          typeof d.target_level === "number" &&
          d.level < d.target_level),
    )
    .sort(
      (a, b) =>
        (b.target_level ?? 0) - (b.level ?? 0) - ((a.target_level ?? 0) - (a.level ?? 0)),
    );
  const firstTask =
    Array.isArray(dash?.today_tasks) && dash.today_tasks.length > 0 ? dash.today_tasks[0] : null;
  const topGapRaw = belowTarget[0] ?? null;
  const targetRole = (dash?.workspace?.target_role || "").trim();
  const targetLevel = (dash?.workspace?.target_level || "").trim();
  return {
    loaded: true,
    targetRole,
    targetLevel,
    hasProjects: raw.projectsCount > 0,
    hasJd: Boolean(targetRole || domains.length > 0),
    hasHistory: raw.sessionsCount > 0,
    evidenceTotal: dash?.stats?.evidence_total ?? 0,
    todayTask: firstTask,
    topGap: topGapRaw?.name
      ? {
          name: topGapRaw.name,
          level: topGapRaw.level ?? null,
          target_level: topGapRaw.target_level ?? null,
        }
      : null,
  };
}

export function buildOutgoingStudyContext(
  pendingStudyQuote: StudyPaneAskRequest | null,
  wantsStudySplit: boolean,
  loadedStudyNote: CurriculumNoteDetail | null,
  studySectionParam: string | null,
): StudyContextPayload | undefined {
  if (pendingStudyQuote) {
    return {
      note_id: pendingStudyQuote.noteId,
      active_section_id: pendingStudyQuote.sectionId ?? studySectionParam ?? null,
      toc_outline: pendingStudyQuote.tocOutline,
      selected_excerpt: pendingStudyQuote.quotedText,
      code_ref: pendingStudyQuote.codeRef ?? null,
      action: pendingStudyQuote.action,
    };
  }
  if (wantsStudySplit && loadedStudyNote) {
    return {
      note_id: loadedStudyNote.id,
      active_section_id: studySectionParam ?? loadedStudyNote.sections?.[0]?.section_id ?? null,
      toc_outline: (loadedStudyNote.sections ?? []).slice(0, 24).map((s) => ({
        id: s.section_id,
        title: s.title,
      })),
    };
  }
  return undefined;
}

export function resolveEmptyComposerFallbackPrompt(
  raw: string,
  english: boolean,
  pendingStudyQuote: StudyPaneAskRequest | null,
  authorizedFolder: AuthorizedFolderMeta | null,
  contextAttachments: ContextAttachment[],
): string {
  if (raw) return raw;
  if (pendingStudyQuote) {
    if (pendingStudyQuote.action === "explain_with_live_source") {
      return english
        ? "Please read my live local source code for this snippet and explain the exact mechanism."
        : "请读取我本机对应最新源码，结合上下文逐行讲透这段机制与权衡。";
    }
    if (pendingStudyQuote.action === "ask_diagram_node") {
      return english
        ? "Please explain this architecture diagram node, its invariants, and common interview follow-ups."
        : "请结合架构图把这个节点的核心机制、上下游边界与面试高频追问讲透。";
    }
    return english
      ? "Please explain this selected excerpt in depth with concrete engineering tradeoffs."
      : "请把这段划选内容讲透，补齐工程权衡与面试官可能的追问。";
  }
  if (authorizedFolder) {
    return english
      ? `Please inspect the authorized local folder "${authorizedFolder.folder_name}" (${authorizedFolder.file_count} files) and summarize its architecture.`
      : `请先浏览我授权的本地文件夹「${authorizedFolder.folder_name}」（共 ${authorizedFolder.file_count} 个文件）并梳理核心结构。`;
  }
  if (contextAttachments.length > 0) {
    return english
      ? `Please review the attached context: ${contextAttachments.map((c) => c.label).join(", ")}`
      : `请结合已挂载的上下文进行分析：${contextAttachments.map((c) => c.label).join("、")}`;
  }
  return "";
}

export const COMPOSER_MAX_LENGTH = 8000;

export function insertComposerNewline(
  current: string,
  target: Pick<HTMLTextAreaElement, "selectionStart" | "selectionEnd"> | null | undefined,
  maxLength = COMPOSER_MAX_LENGTH,
): { value: string; cursor: number } | null {
  const hasSelection =
    Boolean(target) &&
    typeof target?.selectionStart === "number" &&
    typeof target?.selectionEnd === "number";
  const start = hasSelection
    ? Math.max(0, Math.min(target!.selectionStart, current.length))
    : current.length;
  const end = hasSelection
    ? Math.max(start, Math.min(target!.selectionEnd, current.length))
    : start;
  if (current.length - (end - start) + 1 > maxLength) return null;
  return {
    value: `${current.slice(0, start)}\n${current.slice(end)}`,
    cursor: start + 1,
  };
}

export function syncComposerTextareaHeight(
  el: HTMLTextAreaElement | null,
  inputLength: number,
  maxComposerHeight = 200,
): void {
  if (!el || !el.style) return;
  const prevScrollTop = typeof el.scrollTop === "number" ? el.scrollTop : 0;
  el.style.height = "auto";
  const scrollHeight = el.scrollHeight;
  if (typeof scrollHeight === "number" && scrollHeight > 0) {
    const computedStyle =
      typeof window !== "undefined" && typeof window.getComputedStyle === "function"
        ? window.getComputedStyle(el)
        : null;
    const parsedLine = computedStyle ? parseFloat(computedStyle.lineHeight) : NaN;
    const parsedPadTop = computedStyle ? parseFloat(computedStyle.paddingTop) : NaN;
    const parsedPadBottom = computedStyle ? parseFloat(computedStyle.paddingBottom) : NaN;
    const lineHeight = Number.isFinite(parsedLine) && parsedLine > 0 ? parsedLine : 22;
    const padY =
      (Number.isFinite(parsedPadTop) ? parsedPadTop : 4) +
      (Number.isFinite(parsedPadBottom) ? parsedPadBottom : 4);
    const cssLimit = parseFloat(computedStyle?.maxHeight || "");
    const maxHeight = Math.min(
      maxComposerHeight,
      Math.round(lineHeight * 8 + padY),
      Number.isFinite(cssLimit) && cssLimit > 0 ? cssLimit : Infinity,
    );
    const clamped = Math.min(scrollHeight, maxHeight);
    el.style.height = `${clamped}px`;
    el.style.overflowY = scrollHeight > maxHeight ? "auto" : "hidden";
    if (scrollHeight > maxHeight) {
      if (el === document.activeElement && el.selectionStart === inputLength) {
        el.scrollTop = el.scrollHeight;
      } else {
        el.scrollTop = prevScrollTop;
      }
    }
  } else {
    el.style.height = "";
    el.style.overflowY = "hidden";
  }
}
