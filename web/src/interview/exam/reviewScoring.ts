import { answered, canonicalFormat, type Report, type useCopy } from "./examState";

export type ReportQuestion = Report["questions"][number];

export type ReviewOptionState =
  | "hit"
  | "missed"
  | "wrong"
  | "correct-key"
  | "selected"
  | "neutral";

export interface ReviewOptionRow {
  index: number;
  letter: string;
  text: string;
  state: ReviewOptionState;
  picked: boolean;
  correct: boolean;
}

export type ReviewBlankState = "hit" | "wrong" | "missed" | "submitted" | "empty";

export interface ReviewBlankSlot {
  index: number;
  label: string;
  userValue: string;
  acceptedKeywords: string[];
  state: ReviewBlankState;
}

const BOILERPLATE_RE =
  /^(按冻结的选择题(?:正确选项)?确定性比较[。.]?|deterministic comparison against the frozen[^.\n]*[。.]?|the scoring rule checks the selected option against the saved answer key[。.]?)$/i;

const UNASSIGNED_SKILL_LABELS = new Set([
  "未归属能力域",
  "no skill assigned",
  "unassigned skill",
]);

export function formatPoints(
  value: number | null | undefined,
  max?: number | null,
): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  let rounded = Math.round(value * 10) / 10;
  if (value > 0 && rounded === 0) {
    rounded = 0.1;
  } else if (typeof max === "number" && Number.isFinite(max) && value < max && rounded >= max) {
    rounded = Math.floor(value * 10) / 10;
    if (rounded >= max) rounded = Math.max(0, Math.round((max - 0.1) * 10) / 10);
  }
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
}

function optionLetter(index: number): string {
  return index >= 0 && index < 26 ? String.fromCharCode(65 + index) : String(index + 1);
}

export function isDeterministicBoilerplate(text?: string | null): boolean {
  if (!text) return false;
  return BOILERPLATE_RE.test(text.trim());
}

export function formatPriorityAdvice(priority: {
  skill_name?: string | null;
  status?: string | null;
  advice?: string | null;
}): string {
  let text = (priority.advice ?? "").trim();
  if (priority.status) {
    text = text.replace(`（${priority.status}）`, "");
  }
  const name = (priority.skill_name ?? "").trim();
  if (name) {
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    text = text.replace(new RegExp(`^优先补(?:强域)?\\s*[「“"]?${escaped}[」”"]?\\s*[：:·]\\s*`), "");
    text = text.replace(new RegExp(`^Prioriti[sz]e\\s+["'“]?${escaped}["'”]?\\s*[:·-]\\s*`, "i"), "");
  }
  return text.trim();
}

export function pendingScoreMessage(report: Report, copy: ReturnType<typeof useCopy>) {
  const task = report.scoring_task;
  const steps = task?.questions ?? [];
  // The worker can mark a run active before it claims its first question.
  if (steps.some((step) => step.status === "RUNNING")) {
    return copy("正在逐题评分，完成后会自动刷新。", "Grading each question. Results will refresh automatically.");
  }
  if (task?.status === "QUEUED" || steps.some((step) => step.status === "QUEUED")) {
    return copy("评分任务正在排队，无需再次交卷。", "Grading is queued. You don’t need to submit again.");
  }
  if (report.status === "SCORING_RETRY_WAIT" || task?.status === "RETRY_WAIT"
      || steps.some((step) => step.status === "RETRY_WAIT")) {
    return copy("评分暂时受阻，系统将自动重试。", "Grading is delayed. A retry is scheduled.");
  }
  return copy("正在更新报告，完成后会自动刷新。", "Updating your report. It will refresh automatically.");
}

function submittedValue(question: ReportQuestion) {
  const ans = question.answer;
  if (!ans) return undefined;
  const fmt = canonicalFormat(question.answer_format ?? question.qtype);
  if (fmt === "single_choice") return ans.choice_index;
  if (
    fmt === "multi_choice" ||
    fmt === "fill_blank" ||
    fmt === "spot_bug" ||
    fmt === "case_proposal"
  ) {
    return ans.structured_answer ?? ans.text_answer ?? ans.choice_index;
  }
  return ans.text_answer;
}

export function reviewQuestion(report: Report, item: ReportQuestion) {
  const answer = item.answer;
  const step = report.scoring_task?.questions?.find((q) => q.order_no === item.order_no);
  const failed = report.scoring_failed?.includes(item.order_no);
  // A retry can leave the last answer populated while the new step is pending.
  // Only completed legacy reports may omit the task altogether.
  const ready = report.scoring_task
    ? step?.status === "SUCCEEDED" && !!answer?.feedback
    : report.status === "COMPLETED";
  const graded = Boolean(
    ready &&
    !failed &&
    !answer?.feedback?.error &&
    answer &&
    answer.points != null &&
    Number.isFinite(answer.points) &&
    Number.isFinite(answer.max_points) &&
    answer.max_points > 0 &&
    answer.points >= 0 &&
    answer.points <= answer.max_points &&
    ["CORRECT", "PARTIAL", "WRONG"].includes(answer.verdict ?? ""),
  );
  const verdict = !graded
    ? "UNKNOWN"
    : answered(submittedValue(item))
      ? (answer?.verdict ?? "UNKNOWN")
      : "UNANSWERED";
  const rubric: ReportQuestion["frozen_rubric_summary"] =
    item.frozen_rubric_summary ?? item.frozen?.rubric;
  const maximum = graded ? answer?.max_points : (rubric?.max_points ?? answer?.max_points);
  const score =
    maximum != null && Number.isFinite(maximum) && maximum > 0
      ? `${graded ? formatPoints(answer?.points, maximum) : "—"}/${formatPoints(maximum)}`
      : null;
  const status = step?.status ?? (failed ? "FAILED" : report.status);
  const objective = ["single_choice", "multi_choice", "spot_bug", "fill_blank"].includes(
    canonicalFormat(item.answer_format ?? item.qtype),
  );
  const feedback = !graded
    ? undefined
    : objective && report.status !== "COMPLETED"
      ? { judge_reasoning: answer?.feedback?.judge_reasoning, advice: answer?.feedback?.advice }
      : answer?.feedback;
  return { item, graded, verdict, score, status, feedback, rubric };
}

export type ReviewQuestion = ReturnType<typeof reviewQuestion>;

export function statusLabel(row: ReviewQuestion, copy: ReturnType<typeof useCopy>) {
  if (!row.graded) {
    switch (row.status) {
      case "QUEUED":
        return copy("等待评分", "Queued");
      case "RUNNING":
        return copy("正在评分", "Scoring");
      case "RETRY_WAIT":
      case "SCORING_RETRY_WAIT":
        return copy("等待重试", "Waiting to retry");
      case "FAILED":
      case "SCORING_FAILED":
        return copy("评分失败", "Scoring failed");
      case "NEEDS_REVIEW":
        return copy("需要人工复核", "Needs review");
      case "CANCELLED":
        return copy("评分已取消", "Scoring cancelled");
      default:
        return copy("未评分", "Unscored");
    }
  }
  switch (row.verdict) {
    case "CORRECT":
      return copy("达标", "Pass");
    case "PARTIAL":
      return copy("部分覆盖", "Partial");
    case "UNANSWERED":
      return copy("未作答", "Unanswered");
    default:
      return copy("失分", "Gap");
  }
}

export function verdictTier(verdict: string): "PASS" | "PARTIAL" | "WRONG" | "UNKNOWN" {
  if (verdict === "CORRECT") return "PASS";
  if (verdict === "PARTIAL") return "PARTIAL";
  if (verdict === "WRONG" || verdict === "UNANSWERED") return "WRONG";
  return "UNKNOWN";
}

function pickedOptionIndices(item: ReportQuestion): number[] {
  const fmt = canonicalFormat(item.answer_format ?? item.qtype);
  const ans = item.answer;
  if (!ans) return [];
  if (fmt === "single_choice") {
    return typeof ans.choice_index === "number" && ans.choice_index >= 0 ? [ans.choice_index] : [];
  }
  if (fmt === "multi_choice") {
    const picks = ans.structured_answer?.choice_indices ?? [];
    return Array.from(new Set(picks.filter((i) => typeof i === "number" && i >= 0))).sort(
      (a, b) => a - b,
    );
  }
  if (fmt === "spot_bug") {
    const idx = ans.structured_answer?.choice_index ?? ans.choice_index;
    return typeof idx === "number" && idx >= 0 ? [idx] : [];
  }
  return [];
}

function correctOptionIndices(item: ReportQuestion): number[] {
  const fmt = canonicalFormat(item.answer_format ?? item.qtype);
  if (fmt === "multi_choice") {
    const list = item.correct_choice_indices ?? [];
    return Array.from(new Set(list.filter((i) => typeof i === "number" && i >= 0))).sort(
      (a, b) => a - b,
    );
  }
  if (
    (fmt === "single_choice" || fmt === "spot_bug") &&
    typeof item.correct_choice_index === "number" &&
    item.correct_choice_index >= 0
  ) {
    return [item.correct_choice_index];
  }
  return [];
}

export function hasChoiceOptions(item: ReportQuestion): boolean {
  const fmt = canonicalFormat(item.answer_format ?? item.qtype);
  return (
    (fmt === "single_choice" || fmt === "multi_choice" || fmt === "spot_bug") &&
    Array.isArray(item.options) &&
    item.options.length > 0
  );
}

export function buildOptionStates(
  item: ReportQuestion,
  showReference: boolean,
): ReviewOptionRow[] {
  if (!hasChoiceOptions(item)) return [];
  const options = item.options ?? [];
  const fmt = canonicalFormat(item.answer_format ?? item.qtype);
  const pickedSet = new Set(pickedOptionIndices(item));
  const correctSet = new Set(showReference ? correctOptionIndices(item) : []);
  const hasAnyPick = pickedSet.size > 0;

  return options.map((text, index) => {
    const picked = pickedSet.has(index);
    const correct = showReference && correctSet.has(index);
    let state: ReviewOptionState = "neutral";
    if (!showReference) {
      state = picked ? "selected" : "neutral";
    } else if (picked && correct) {
      state = "hit";
    } else if (picked && !correct) {
      state = "wrong";
    } else if (!picked && correct) {
      state = fmt === "multi_choice" && hasAnyPick ? "missed" : "correct-key";
    }
    return {
      index,
      letter: optionLetter(index),
      text,
      state,
      picked,
      correct,
    };
  });
}

export function buildChoiceSummaryLine(
  item: ReportQuestion,
  showReference: boolean,
  copy: ReturnType<typeof useCopy>,
): string | null {
  if (!hasChoiceOptions(item)) return null;
  const sep = copy("、", ", ");
  const picked = pickedOptionIndices(item);
  const pickedLetters = picked.map(optionLetter).join(sep);

  if (!showReference) {
    return picked.length
      ? copy(`已选 ${pickedLetters}`, `Selected ${pickedLetters}`)
      : copy("未作答", "Unanswered");
  }

  const correct = correctOptionIndices(item);
  if (!correct.length) {
    return picked.length
      ? copy(`已选 ${pickedLetters}`, `Selected ${pickedLetters}`)
      : copy("未作答", "Unanswered");
  }

  const pickedSet = new Set(picked);
  const correctSet = new Set(correct);
  const correctLetters = correct.map(optionLetter).join(sep);

  if (!picked.length) {
    return copy(`未作答 · 正确 ${correctLetters}`, `Unanswered · Key ${correctLetters}`);
  }

  const missed = correct.filter((i) => !pickedSet.has(i));
  const wrong = picked.filter((i) => !correctSet.has(i));

  if (!missed.length && !wrong.length) {
    return copy(`已选 ${pickedLetters} · 全部正确`, `Picked ${pickedLetters} · Correct`);
  }

  const fmt = canonicalFormat(item.answer_format ?? item.qtype);
  if (fmt !== "multi_choice") {
    return copy(`已选 ${pickedLetters} · 正确 ${correctLetters}`, `Picked ${pickedLetters} · Key ${correctLetters}`);
  }

  const parts = [copy(`已选 ${pickedLetters}`, `Picked ${pickedLetters}`)];
  if (missed.length) {
    parts.push(copy(`漏选 ${missed.map(optionLetter).join(sep)}`, `Missed ${missed.map(optionLetter).join(sep)}`));
  }
  if (wrong.length) {
    parts.push(copy(`错选 ${wrong.map(optionLetter).join(sep)}`, `Wrong ${wrong.map(optionLetter).join(sep)}`));
  }
  return parts.join(" · ");
}

function normalizeBlankToken(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/[\s`"'.,;:()[\]{}，。；：（）【】]+/g, "");
}

function isSlotCreditedInFeedback(
  label: string,
  acceptedKeywords: string[],
  feedback?: { hit_points?: (string | { title?: string; keywords?: string[] })[] } | null,
): boolean {
  const hits = feedback?.hit_points;
  if (!Array.isArray(hits) || hits.length === 0) return false;
  const expectedTitle = `${label} (${acceptedKeywords.slice(0, 2).join(" / ")})`;
  const normExpected = normalizeBlankToken(expectedTitle);
  const normLabel = normalizeBlankToken(label);
  return hits.some((h) => {
    const title = typeof h === "string" ? h : (h?.title ?? "");
    const normTitle = normalizeBlankToken(title);
    if (normTitle && normExpected && normTitle === normExpected) return true;
    if (normLabel && title.trim().startsWith(`${label} (`)) return true;
    const hKeywords = typeof h === "string" ? [] : (h?.keywords ?? []);
    return (
      acceptedKeywords.length > 0 &&
      hKeywords.length > 0 &&
      hKeywords.some((kw) => acceptedKeywords.includes(kw))
    );
  });
}

export function buildFillBlankSlots(
  item: ReportQuestion,
  showReference: boolean,
  verdict: string,
  copy: ReturnType<typeof useCopy>,
): ReviewBlankSlot[] {
  const ans = item.answer;
  const submitted =
    ans?.structured_answer?.blanks ??
    (ans?.text_answer ? ans.text_answer.split("|") : []);
  const keys = showReference ? (item.correct_blanks ?? []) : [];
  const count = Math.max(submitted.length, keys.length, item.blanks_count ?? 0);
  if (count <= 0) return [];

  return Array.from({ length: count }, (_, index) => {
    const rawUser = String(submitted[index] ?? "").trim();
    const keySpec = keys[index];
    const label = keySpec?.label?.trim() || copy(`空位 ${index + 1}`, `Slot ${index + 1}`);
    const acceptedKeywords = showReference ? (keySpec?.accepted_keywords ?? []) : [];

    if (!showReference) {
      return {
        index,
        label,
        userValue: rawUser,
        acceptedKeywords: [],
        state: rawUser ? "submitted" : "empty",
      };
    }

    if (!rawUser) {
      return { index, label, userValue: "", acceptedKeywords, state: "missed" };
    }

    const normUser = normalizeBlankToken(rawUser);
    const exactOrSubHit =
      acceptedKeywords.length > 0 &&
      acceptedKeywords.some((kw) => {
        const normKw = normalizeBlankToken(kw);
        return Boolean(normKw) && (normKw === normUser || (normKw.length >= 3 && normUser.includes(normKw)));
      });
    const semanticHit = isSlotCreditedInFeedback(label, acceptedKeywords, ans?.feedback);
    const isHit = verdict === "CORRECT" || exactOrSubHit || semanticHit;

    return {
      index,
      label,
      userValue: rawUser,
      acceptedKeywords,
      state: isHit ? "hit" : "wrong",
    };
  });
}

export function hasRealSkillBreakdown(breakdown?: Report["skill_breakdown"] | null): boolean {
  if (!Array.isArray(breakdown) || breakdown.length === 0) return false;
  return breakdown.some((sk) => Boolean(sk.skill_key?.trim()));
}

export function displaySkillLabel(
  item: ReportQuestion,
  copy: ReturnType<typeof useCopy>,
): string | null {
  const raw = (item.skill ?? "").trim();
  const isUnassigned = !item.skill_key?.trim() && (!raw || UNASSIGNED_SKILL_LABELS.has(raw.toLowerCase()));
  if (isUnassigned) {
    return item.provenance?.ai_live ? null : copy("综合考察", "General");
  }
  return raw || item.skill_key || copy("综合考察", "General");
}

export function spotBugReasonText(item: ReportQuestion): string {
  const ans = item.answer;
  if (!ans) return "";
  return (ans.structured_answer?.reason ?? ans.text_answer ?? "").trim();
}

export function formatSubmittedDisplay(
  question: ReportQuestion,
  copy: ReturnType<typeof useCopy>,
): string {
  const fmt = canonicalFormat(question.answer_format ?? question.qtype);
  const ans = question.answer;
  if (!ans) return "";
  if (fmt === "single_choice") {
    const idx = ans.choice_index;
    if (typeof idx === "number" && question.options?.[idx] !== undefined) {
      return `${optionLetter(idx)}. ${question.options[idx]}`;
    }
    return "";
  }
  if (fmt === "multi_choice") {
    const picks = ans.structured_answer?.choice_indices ?? [];
    if (!picks.length) return "";
    return picks
      .map((i) => `${optionLetter(i)}. ${question.options?.[i] ?? ""}`)
      .join("\n");
  }
  if (fmt === "fill_blank") {
    const blanks = ans.structured_answer?.blanks ?? ans.text_answer?.split("|") ?? [];
    if (!blanks.some((b) => b.trim())) return "";
    return blanks
      .map((b, idx) => `${copy(`空位 ${idx + 1}`, `Slot ${idx + 1}`)}: ${b || "—"}`)
      .join("\n");
  }
  if (fmt === "spot_bug") {
    const sa = ans.structured_answer;
    const parts: string[] = [];
    const idx = sa?.choice_index ?? ans.choice_index;
    if (typeof idx === "number" && question.options?.[idx]) {
      parts.push(`${optionLetter(idx)}. ${question.options[idx]}`);
    }
    const reason = (sa?.reason ?? ans.text_answer ?? "").trim();
    if (reason) parts.push(reason);
    return parts.join("\n");
  }
  if (fmt === "case_proposal" && ans.structured_answer?.sections?.length) {
    return ans.structured_answer.sections.map((sec) => `${sec.title}\n${sec.body}`).join("\n\n");
  }
  return ans.text_answer ?? "";
}
