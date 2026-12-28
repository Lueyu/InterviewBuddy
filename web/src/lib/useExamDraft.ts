import { useT } from "../i18n";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, ExamDetail, ExamQuestionView } from "../api/client";
import { answerPayload, draftKey, type ExamDraftValue } from "./coreLoop";

export interface DraftAnswer {
  value: ExamDraftValue;
  revision: number;
  dirty: boolean;
  conflict?: boolean;
  serverValue?: ExamDraftValue;
  serverRevision?: number;
}

function defaultStructured(q: ExamQuestionView): ExamDraftValue {
  if (q.qtype === "mcq" || q.qtype === "single_choice") {
    return q.answer?.choice_index ?? -1;
  }
  if (q.qtype === "multi_choice") {
    const picks = q.answer?.structured_answer?.choice_indices;
    return { choice_indices: Array.isArray(picks) ? [...picks] : [] };
  }
  if (q.qtype === "fill_blank") {
    const saved = q.answer?.structured_answer?.blanks;
    const count = Math.max(1, q.blanks_count ?? 0, Array.isArray(saved) ? saved.length : 0);
    return {
      blanks: Array.from({ length: count }, (_, idx) =>
        Array.isArray(saved) ? String(saved[idx] ?? "") : "",
      ),
    };
  }
  if (q.qtype === "spot_bug") {
    const sa = q.answer?.structured_answer;
    return {
      choice_index: sa?.choice_index ?? q.answer?.choice_index ?? null,
      reason: sa?.reason ?? q.answer?.text_answer ?? "",
    };
  }
  if (q.qtype === "case_proposal" || q.answer_format === "case_proposal") {
    const sa = q.answer?.structured_answer;
    if (Array.isArray(sa?.sections) && sa.sections.length > 0) {
      return {
        framework: sa.framework ?? "mece_case",
        sections: sa.sections.map((s) => ({
          key: String(s.key ?? "sec"),
          title: String(s.title ?? ""),
          body: String(s.body ?? ""),
        })),
      };
    }
    return {
      framework: "mece_case",
      sections: [
        { key: "diagnosis", title: "核心问题与约束界定", body: q.answer?.text_answer ?? "" },
        { key: "analysis", title: "多维拆解与逻辑推演", body: "" },
        { key: "proposal", title: "落地方案与衡量指标", body: "" },
      ],
    };
  }
  const format = q.answer_format || q.qtype;
  if ((format === "code" || format === "coding") && !q.answer?.text_answer) {
    return q.starter_code ?? "";
  }
  return q.answer?.text_answer ?? "";
}

function sameDraftValue(
  q: ExamQuestionView,
  a: ExamDraftValue | undefined,
  b: ExamDraftValue | undefined,
): boolean {
  if (a === b) return true;
  if (a === undefined || b === undefined) return false;
  return JSON.stringify(answerPayload(q, a)) === JSON.stringify(answerPayload(q, b));
}

function isValidDraftValueForQuestion(
  q: ExamQuestionView,
  value: unknown,
): value is ExamDraftValue {
  if (q.qtype === "mcq" || q.qtype === "single_choice") {
    return typeof value === "number" && Number.isInteger(value);
  }
  if (q.qtype === "multi_choice") {
    return (
      typeof value === "object" &&
      value !== null &&
      !Array.isArray(value) &&
      Array.isArray((value as { choice_indices?: unknown }).choice_indices)
    );
  }
  if (q.qtype === "fill_blank") {
    return (
      typeof value === "object" &&
      value !== null &&
      !Array.isArray(value) &&
      Array.isArray((value as { blanks?: unknown }).blanks)
    );
  }
  if (q.qtype === "spot_bug") {
    return typeof value === "object" && value !== null && !Array.isArray(value);
  }
  if (q.qtype === "case_proposal" || q.answer_format === "case_proposal") {
    return (
      typeof value === "string" ||
      (typeof value === "object" &&
        value !== null &&
        !Array.isArray(value) &&
        Array.isArray((value as { sections?: unknown }).sections))
    );
  }
  return typeof value === "string";
}

const draftStorage = () => globalThis.localStorage || globalThis.sessionStorage;
const readDraft = (id: number) => {
  try {
    return JSON.parse(
      draftStorage()?.getItem(draftKey(id)) ||
        globalThis.sessionStorage?.getItem(draftKey(id)) ||
        "null",
    );
  } catch {
    return null;
  }
};
export function clearSavedDraft(id: number) {
  draftStorage()?.removeItem(draftKey(id));
  globalThis.sessionStorage?.removeItem(draftKey(id));
}

export function useExamDraft(exam: ExamDetail | null, enabled: boolean, debounceMs = 800) {
  const t = useT();
  const [entries, setEntries] = useState<DraftAnswer[]>([]);
  const [saveFailure, setSaveError] = useState<{ key: string; reason?: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const [serverExam, setServerExam] = useState<ExamDetail | null>(null);
  const current = useRef<{ exam: ExamDetail; entries: DraftAnswer[] } | null>(null);
  const inFlight = useRef<{ examId: number; promise: Promise<void> } | null>(null);
  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const publish = useCallback((next: DraftAnswer[]) => {
    if (!current.current) return;
    current.current.entries = next;
    try {
      draftStorage()?.setItem(
        draftKey(current.current.exam.id),
        JSON.stringify({
          version: 2,
          answers: next.map((entry, i) => ({
            ...entry,
            order_no: current.current!.exam.questions[i].order_no,
          })),
        }),
      );
    } catch {
      if (mounted.current) setSaveError({ key: "study.browserDraftSaveFailed" });
    }
    if (mounted.current) setEntries([...next]);
  }, []);

  const examRef = useRef(exam);
  examRef.current = exam;
  const examId = exam?.id ?? null;

  useEffect(() => {
    const activeExam = examRef.current;
    if (examId == null || !activeExam || activeExam.id !== examId) {
      current.current = null;
      setEntries([]);
      return;
    }
    const local = readDraft(activeExam.id);
    const next = activeExam.questions.map((q, i) => {
      const serverValue = defaultStructured(q);
      const revision = q.answer?.revision ?? 0;
      const saved =
        local?.version === 2
          ? local.answers?.find((a: { order_no?: number }) => a.order_no === q.order_no)
          : Array.isArray(local)
            ? { value: local[i], revision: 0, dirty: true }
            : null;
      if (
        !saved ||
        !isValidDraftValueForQuestion(q, saved.value) ||
        (!saved.dirty && !saved.conflict) ||
        sameDraftValue(q, saved.value, serverValue)
      ) {
        return { value: serverValue, revision, dirty: false };
      }
      return {
        value: saved.value,
        revision: saved.revision ?? 0,
        dirty: true,
        conflict: (saved.revision ?? 0) !== revision,
        serverValue,
        serverRevision: revision,
      };
    });
    current.current = { exam: activeExam, entries: next };
    setServerExam(null);
    setSaveError(null);
    publish(next);
  }, [examId, publish]);

  const edit = (index: number, value: ExamDraftValue) => {
    const c = current.current;
    if (!c || !enabledRef.current) return;
    const next = c.entries.map((entry, i) =>
      i === index ? { ...entry, value, dirty: true } : entry,
    );
    setSaveError(null);
    publish(next);
  };

  const reconcile = useCallback((fresh: ExamDetail) => {
    const c = current.current;
    if (!c || c.exam.id !== fresh.id) return;
    setServerExam(fresh);
    c.exam = fresh;
    publish(
      c.entries.map((entry, i) => {
        const q = fresh.questions[i];
        if (!q) return entry;
        const serverValue = defaultStructured(q);
        const serverRevision = q.answer?.revision ?? 0;
        if (sameDraftValue(q, entry.value, serverValue)) {
          return { value: serverValue, revision: serverRevision, dirty: false };
        }
        if (!entry.dirty) {
          return { value: serverValue, revision: serverRevision, dirty: false };
        }
        if (serverRevision === entry.revision) {
          return { ...entry, conflict: false, serverValue, serverRevision };
        }
        return { ...entry, conflict: true, serverValue, serverRevision };
      }),
    );
  }, [publish]);

  const flush = useCallback((): Promise<void> => {
    const initial = current.current;
    if (!initial) return Promise.resolve();
    if (inFlight.current?.examId === initial.exam.id) return inFlight.current.promise;
    const run = async () => {
      setSaving(true);
      setSaveError(null);
      try {
        while (current.current === initial) {
          const index = initial.entries.findIndex((e) => e.dirty && !e.conflict);
          if (index < 0) return;
          const sent = { ...initial.entries[index] };
          const result = await api.post<{ ok: boolean; revision: number; saved_at: string }>(
            `/exams/${initial.exam.id}/answers`,
            {
              ...answerPayload(initial.exam.questions[index], sent.value),
              expected_revision: sent.revision,
            },
          );
          if (!Number.isInteger(result.revision))
            throw new Error(t("study.missingSavedAnswerVersion"));
          if (current.current !== initial || !mounted.current) return;
          publish(
            initial.entries.map((entry, i) =>
              i === index
                ? {
                    ...entry,
                    revision: result.revision,
                    dirty: !sameDraftValue(initial.exam.questions[index], entry.value, sent.value),
                    conflict: false,
                  }
                : entry,
            ),
          );
          if (!enabledRef.current) return;
        }
      } catch (e) {
        if (current.current === initial && mounted.current) {
          if (e instanceof ApiError && e.status === 409) {
            try {
              reconcile(await api.get<ExamDetail>(`/exams/${initial.exam.id}`));
            } catch {
              /* Keep the local draft and original failure. */
            }
          }
          setSaveError({
            key: "study.draftSaveIncomplete",
            reason: e instanceof Error ? e.message : String(e),
          });
        }
        throw e;
      } finally {
        if (mounted.current && current.current === initial) setSaving(false);
      }
    };
    const promise = run().finally(() => {
      if (inFlight.current?.promise === promise) inFlight.current = null;
    });
    inFlight.current = { examId: initial.exam.id, promise };
    return promise;
  }, [publish, reconcile, t]);

  useEffect(() => {
    if (!enabled || saveFailure || !entries.some((e) => e.dirty && !e.conflict)) return;
    const timer = setTimeout(() => {
      void flush().catch(() => {});
    }, debounceMs);
    return () => clearTimeout(timer);
  }, [entries, enabled, saveFailure, flush, debounceMs]);

  const resolveConflict = (index: number, keepLocal: boolean) => {
    const c = current.current;
    if (!c) return;
    publish(
      c.entries.map((entry, i) =>
        i === index
          ? {
              value: keepLocal
                ? entry.value
                : (entry.serverValue ?? defaultStructured(c.exam.questions[i])),
              revision: entry.serverRevision ?? entry.revision,
              dirty: keepLocal,
              conflict: false,
            }
          : entry,
      ),
    );
    setSaveError(null);
  };

  return {
    entries,
    edit,
    reconcile,
    flush,
    resolveConflict,
    saving,
    saveError: saveFailure ? t(saveFailure.key, { reason: saveFailure.reason ?? "" }) : "",
    serverExam,
    waitForSave: () =>
      inFlight.current?.examId === current.current?.exam.id
        ? (inFlight.current?.promise ?? Promise.resolve())
        : Promise.resolve(),
    getEntries: () => current.current?.entries ?? [],
    payload: () =>
      current.current?.exam.questions.map((q, i) => ({
        ...answerPayload(q, current.current!.entries[i].value),
        expected_revision: current.current!.entries[i].revision,
      })) ?? [],
  };
}
