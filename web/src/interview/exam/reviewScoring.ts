import { answered, canonicalFormat, type Report, type useCopy } from "./examState";

export type ReportQuestion = Report["questions"][number];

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

export function submittedValue(question: ReportQuestion) {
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
      ? `${graded ? answer?.points : "—"}/${maximum}`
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
      return `${String.fromCharCode(65 + idx)}. ${question.options[idx]}`;
    }
    return "";
  }
  if (fmt === "multi_choice") {
    const picks = ans.structured_answer?.choice_indices ?? [];
    if (!picks.length) return "";
    return picks
      .map((i) => `${String.fromCharCode(65 + i)}. ${question.options?.[i] ?? ""}`)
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
      parts.push(`${String.fromCharCode(65 + idx)}. ${question.options[idx]}`);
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
