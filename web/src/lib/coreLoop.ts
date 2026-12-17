import { createRequestId } from "./requestId";
import { getLocale, t } from "../i18n";
import {
  api,
  ExamDetail,
  ExamQuestionView,
  getWorkspace,
  ScoringTaskAck,
  StructuredExamAnswer,
} from "../api/client";

export type ExamDraftValue = number | string | StructuredExamAnswer;

export function formatProgressDate(value?: string | null) {
  const day = value?.slice(0, 10) ?? "";
  if (!day || getLocale() === "zh-CN") return day;
  const date = new Date(day + "T12:00:00");
  return Number.isNaN(date.getTime())
    ? day
    : date.toLocaleDateString(getLocale(), { dateStyle: "medium" });
}

type Answers = ExamDraftValue[];
type StorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem">;
const creationKey = (workspace: string) => `cp-exam-create:${workspace}:diagnosis`;
export const draftKey = (id: number) => `cp-exam-draft:${getWorkspace()}:${id}`;

export function clearExamCreation(
  storage: StorageLike = sessionStorage,
  workspace = getWorkspace(),
) {
  storage.removeItem(creationKey(workspace));
}

export async function loadOrCreateExam(
  id: string | null,
  transport = api,
  storage: StorageLike = sessionStorage,
  workspace = getWorkspace(),
): Promise<ExamDetail> {
  if (id) {
    if (!/^\d+$/.test(id)) throw new Error(t("progress.coreLoopInvalidExamId"));
    return transport.get<ExamDetail>(`/exams/${id}`);
  }
  // Establish the request identity before the first await (including StrictMode replays).
  const key = storage.getItem(creationKey(workspace)) || createRequestId();
  storage.setItem(creationKey(workspace), key);
  const list = await transport.get<{ history: { id: number; kind: string; status: string }[] }>(
    "/exams",
  );
  const active = list.history.find((e) => e.kind === "diagnosis" && e.status === "ACTIVE");
  if (active) return transport.get<ExamDetail>(`/exams/${active.id}`);
  return transport.post<ExamDetail>("/exams", { kind: "diagnosis", idempotency_key: key });
}

export type CodeTemplate = Pick<ExamQuestionView, "qtype" | "answer_format" | "starter_code">;

export function isStarterCode(question: CodeTemplate | undefined, text: string): boolean {
  if (!question?.starter_code) return false;
  const format = question.answer_format || question.qtype;
  return (format === "code" || format === "coding") &&
    text.trim().replace(/\r\n/g, "\n") === question.starter_code.trim().replace(/\r\n/g, "\n");
}

export function answerPayload(question: ExamQuestionView, value: ExamDraftValue | undefined) {
  if (question.qtype === "mcq" || question.qtype === "single_choice") {
    return {
      order_no: question.order_no,
      choice_index: typeof value === "number" && value >= 0 ? value : null,
    };
  }
  if (question.qtype === "multi_choice") {
    const indices =
      value && typeof value === "object" && Array.isArray(value.choice_indices)
        ? [
            ...new Set(
              value.choice_indices.filter((n): n is number => Number.isInteger(n) && n >= 0),
            ),
          ].sort((a, b) => a - b)
        : [];
    return { order_no: question.order_no, structured_answer: { choice_indices: indices } };
  }
  if (question.qtype === "fill_blank") {
    const blanks =
      value && typeof value === "object" && Array.isArray(value.blanks)
        ? value.blanks.map((item) => String(item ?? ""))
        : [];
    return { order_no: question.order_no, structured_answer: { blanks } };
  }
  if (question.qtype === "spot_bug") {
    const obj =
      value && typeof value === "object"
        ? value
        : { reason: typeof value === "string" ? value : "" };
    const choiceIndex =
      typeof obj.choice_index === "number" && obj.choice_index >= 0 ? obj.choice_index : null;
    const reason = String(obj.reason ?? "");
    return {
      order_no: question.order_no,
      choice_index: choiceIndex,
      text_answer: reason,
      structured_answer: { choice_index: choiceIndex, reason },
    };
  }
  if (question.qtype === "case_proposal" || question.answer_format === "case_proposal") {
    if (value && typeof value === "object" && Array.isArray(value.sections)) {
      const framework = String(value.framework ?? "mece_case");
      const sections = value.sections.map((sec, idx) => ({
        key: String(sec.key ?? `s${idx + 1}`),
        title: String(sec.title ?? `第 ${idx + 1} 部分`),
        body: String(sec.body ?? ""),
      }));
      const composed = sections
        .filter((sec) => sec.body.trim())
        .map((sec) => `【${sec.title}】\n${sec.body.trim()}`)
        .join("\n\n");
      return {
        order_no: question.order_no,
        text_answer: composed,
        structured_answer: { framework, sections },
      };
    }
    return { order_no: question.order_no, text_answer: String(value ?? "") };
  }
  const text = String(value ?? "");
  return { order_no: question.order_no, text_answer: isStarterCode(question, text) ? "" : text };
}

export async function saveExamAnswer(
  exam: ExamDetail,
  answers: Answers,
  index: number,
  transport = api,
) {
  return transport.post(`/exams/${exam.id}/answers`, {
    ...answerPayload(exam.questions[index], answers[index]),
    expected_revision: exam.questions[index].answer?.revision ?? 0,
  });
}

export async function submitExam(
  exam: ExamDetail,
  answers: Answers,
  transport = api,
  revisions?: number[],
) {
  return transport.post<ScoringTaskAck>(`/exams/${exam.id}/submit`, {
    answers: exam.questions.map((q, i) => ({
      ...answerPayload(q, answers[i]),
      expected_revision: revisions?.[i] ?? q.answer?.revision ?? 0,
    })),
  });
}
