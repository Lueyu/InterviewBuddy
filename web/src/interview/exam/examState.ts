import { useLocale } from "../../i18n";
import { normalizeError, type ExamDetail, type ExamReportData, type StructuredError, type StructuredExamAnswer } from "../../api/client";
import type { VoiceBattleReport } from "../voice/usePracticeSession";
import { isStarterCode, type CodeTemplate, type ExamDraftValue } from "../../lib/coreLoop";

export type ExamMode = "test" | "practice";
export type ExamSource = "ai_live" | "bank" | "catalog" | "library" | "interview_set";
type QuestionType =
  | "single_choice"
  | "mcq"
  | "multi_choice"
  | "fill_blank"
  | "spot_bug"
  | "open"
  | "code"
  | "case_proposal";
export type CanonicalQuestionFormat =
  | "single_choice"
  | "multi_choice"
  | "fill_blank"
  | "spot_bug"
  | "open"
  | "code"
  | "case_proposal";

export const CANONICAL_FORMATS: readonly CanonicalQuestionFormat[] = [
  "single_choice",
  "multi_choice",
  "fill_blank",
  "spot_bug",
  "open",
  "code",
  "case_proposal",
];

export function canonicalFormat(raw?: string | null): CanonicalQuestionFormat {
  if (raw === "mcq" || raw === "single_choice") return "single_choice";
  if (raw === "multi_choice") return "multi_choice";
  if (raw === "fill_blank") return "fill_blank";
  if (raw === "spot_bug") return "spot_bug";
  if (raw === "code") return "code";
  if (raw === "case_proposal") return "case_proposal";
  return "open";
}

export function formatLabel(
  fmt: CanonicalQuestionFormat,
  copy: ReturnType<typeof useCopy>,
): string {
  switch (fmt) {
    case "single_choice":
      return copy("单选题", "Single choice");
    case "multi_choice":
      return copy("多选题", "Multi choice");
    case "fill_blank":
      return copy("行内填空", "Fill blank");
    case "spot_bug":
      return copy("情境排错 / 辨析", "Trap & Diagnosis");
    case "code":
      return copy("代码设计", "Code");
    case "case_proposal":
      return copy("商业案例推演", "Case Proposal");
    default:
      return copy("自由问答", "Open response");
  }
}

export type Attempt = Omit<ExamDetail, "questions"> & {
  questions: (ExamDetail["questions"][number] & { answer_format?: QuestionType | null })[];
  interview_agent?: boolean;
  source?: ExamSource | null;
  origin_session_id?: number | null;
  source_note_id?: number | null;
  exam_phase?: "pre" | "post" | null;
  deadline_at?: string | null;
  server_now?: string;
};

export type Report = Omit<ExamReportData, "questions" | "observations" | "summary"> & {
  summary?: (NonNullable<ExamReportData["summary"]> & { voice_battle_report?: VoiceBattleReport }) | null;
  started_at?: string | null;
  submitted_at?: string | null;
  origin_session_id?: number | null;
  source_note_id?: number | null;
  exam_phase?: "pre" | "post" | null;
  questions: (ExamReportData["questions"][number] & {
    correct_choice_index?: number | null;
    correct_choice_indices?: number[] | null;
    correct_blanks?: { label?: string; accepted_keywords: string[] }[] | null;
    answer_format?: QuestionType | null;
    provenance?: {
      source?: ExamSource | null;
      ai_live?: boolean;
      question_version?: string | null;
      answer_revision?: number | null;
      rubric_version?: string | null;
      interview_reference?: {
        set_id: string;
        project_name?: string | null;
        source_item_id?: number | null;
      } | null;
    };
  })[];
  observations?: { order_no: number; independent?: boolean; evidence_interpretation?: string }[];
};

const translations = {
  "zh-CN": (zh: string, _en: string) => zh,
  en: (_zh: string, en: string) => en,
};
export const useCopy = () => translations[useLocale()];

export function positiveId(value: string | number | null | undefined) {
  if (value == null || !/^\d+$/.test(String(value))) return undefined;
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : undefined;
}

export function chatHref(origin?: number | null, reportId?: number, prompt?: string) {
  const id = positiveId(origin);
  const query = new URLSearchParams();
  if (reportId) query.set("report", String(reportId));
  if (prompt) query.set("prompt", prompt);
  return "/chat" + (id ? "/" + id : "") + (query.size ? "?" + query.toString() : "");
}

export function examHref(id?: number, report = false, session?: number, topic?: string) {
  const query = new URLSearchParams();
  if (session) query.set("session", String(session));
  if (topic) query.set("topic", topic);
  return (
    "/exam" +
    (id ? "/" + id + (report ? "/report" : "") : "") +
    (query.size ? "?" + query.toString() : "")
  );
}

export function noteExamHref(
  noteId: number,
  phase: "pre" | "post",
  opts?: { topic?: string | null; skillKey?: string | null; sessionId?: number | null },
) {
  const query = new URLSearchParams();
  query.set("note_id", String(noteId));
  query.set("phase", phase);
  if (opts?.topic?.trim()) query.set("topic", opts.topic.trim().slice(0, 120));
  if (opts?.skillKey?.trim()) query.set("skill", opts.skillKey.trim().slice(0, 64));
  if (opts?.sessionId && opts.sessionId > 0) query.set("session", String(opts.sessionId));
  return `/exam?${query.toString()}`;
}

export function studyNoteHref(
  noteId: number,
  opts?: { originSessionId?: number | null; tab?: "read" | "notes" | "srs"; patchExamId?: number | null },
) {
  const sid = positiveId(opts?.originSessionId);
  const query = new URLSearchParams();
  query.set("study_note", String(noteId));
  query.set("tab", opts?.tab ?? "read");
  if (opts?.patchExamId && opts.patchExamId > 0) query.set("patch_exam", String(opts.patchExamId));
  return `/chat${sid ? "/" + sid : ""}?${query.toString()}`;
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export function normalizeExamError(failure: unknown, english: boolean): StructuredError {
  const err = normalizeError(failure, errorMessage(failure));
  const msg = err.message.trim();
  const isRawNotFound = /^exam not found\.?$/i.test(msg);
  if (!(isRawNotFound || (err.status === 404 && !msg))) return err;
  return {
    ...err,
    title: english ? "Exam not found" : "未找到这场测评",
    message: english
      ? "Exam not found. It may have been deleted or belong to another workspace."
      : "未找到这场测评，可能已被删除或属于其他工作区。",
    retryable: false,
  };
}

export const attemptRouteStatuses = new Set(["CREATED", "ACTIVE"]);
export const pendingStatuses = new Set([
  "SUBMITTED",
  "TRANSCRIPT_CONFIRMED",
  "FROZEN",
  "SCORING",
  "SCORING_RETRY_WAIT",
]);
export const reportStatuses = new Set([
  ...pendingStatuses,
  "COMPLETED",
  "SCORING_FAILED",
  "NEEDS_REVIEW",
]);

export function answered(value: ExamDraftValue | undefined | null, question?: CodeTemplate): boolean {
  if (value == null) return false;
  if (typeof value === "number") return value >= 0;
  if (typeof value === "string") return Boolean(value.trim()) && !isStarterCode(question, value);
  const sa = value as StructuredExamAnswer;
  if (Array.isArray(sa.choice_indices)) return sa.choice_indices.length > 0;
  if (Array.isArray(sa.blanks)) return sa.blanks.some((slot) => Boolean(String(slot ?? "").trim()));
  if (Array.isArray(sa.sections)) return sa.sections.some((sec) => Boolean(String(sec?.body ?? "").trim()));
  if (typeof sa.choice_index === "number" && sa.choice_index >= 0) return true;
  if (typeof sa.reason === "string" && sa.reason.trim()) return true;
  return false;
}

export function durationLabel(seconds: number) {
  const whole = Math.max(0, Math.ceil(seconds));
  return (
    String(Math.floor(whole / 60)).padStart(2, "0") + ":" + String(whole % 60).padStart(2, "0")
  );
}

export type BlankSegment = { kind: "text"; text: string } | { kind: "blank"; index: number };

const BLANK_RE = /\{\{\s*blank_(\d+)\s*\}\}/g;

export function questionCaption(title: string): string {
  return title.replace(BLANK_RE, (_, index) => `＿＿（${Number(index) + 1}）`);
}

export function parseBlankSegments(title: string, blanksCount = 1): BlankSegment[] {
  const segments: BlankSegment[] = [];
  let lastIndex = 0;
  let foundAny = false;
  for (const match of title.matchAll(BLANK_RE)) {
    const start = match.index ?? 0;
    if (start > lastIndex) {
      segments.push({ kind: "text", text: title.slice(lastIndex, start) });
    }
    const slotIdx = Number(match[1]);
    segments.push({ kind: "blank", index: Number.isInteger(slotIdx) ? slotIdx : 0 });
    lastIndex = start + match[0].length;
    foundAny = true;
  }
  if (lastIndex < title.length) {
    segments.push({ kind: "text", text: title.slice(lastIndex) });
  }
  if (!foundAny) {
    segments.push({ kind: "text", text: title + " " });
    for (let idx = 0; idx < Math.max(1, blanksCount); idx += 1) {
      segments.push({ kind: "blank", index: idx });
    }
  }
  return segments;
}
