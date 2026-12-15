const labels = {
  exam_report: ["考试报告", "Exam report"],
  exam_question_stem: ["原题", "Question"],
  exam_user_answer: ["我的原答", "My answer"],
  exam_question_assessment: ["评分依据", "Grading evidence"],
  voice_rag_materials: ["语音练习参考资料", "Voice practice references"],
  skill_state: ["能力域状态", "Skill status"],
};

const levels: Record<string, string[]> = {
  BELOW_TARGET: ["低于目标", "Below target"],
  MEETS_TARGET: ["达到目标", "Meets target"],
  ABOVE_TARGET: ["超过目标", "Above target"],
  NEEDS_VALIDATION: ["待验证", "Needs validation"],
  UNKNOWN: ["暂无证据", "Unknown"],
};

type Row = Record<string, unknown>;

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function lines(...values: unknown[]): string {
  return values.flat().map(text).filter(Boolean).join("\n");
}

function isRow(value: unknown): value is Row {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

// Context excerpts may end in the middle of a JSON string at 4,000 characters.
// Take only complete, named fields. Preserve the learner's own answer verbatim.
function partialTitle(raw: string): string {
  const found = /"(?:title|question)"\s*:\s*("(?:[^"\\]|\\.)*")/.exec(raw);
  if (!found) return "";
  try {
    return text(JSON.parse(found[1]));
  } catch {
    return "";
  }
}

export function reviewCitation(kind: string, label: string, raw: string, english: boolean) {
  if (!Object.prototype.hasOwnProperty.call(labels, kind)) return null;
  const lang = english ? 1 : 0;
  const categoryLabel = labels[kind as keyof typeof labels][lang];
  const metaTags: { label: string; value: string }[] = [];
  const add = (zh: string, en: string, value: unknown) => {
    if (typeof value === "number" && Number.isFinite(value) || text(value)) {
      metaTags.push({ label: english ? en : zh, value: String(value) });
    }
  };
  const heading = label
    .replace(/(语音模拟面试|语音面|考试)\s*#\d+\s*/g, "$1")
    .replace("失分 Rubric", "失分点");
  const order = heading.match(/第\s*(\d+)\s*题/);
  const title = order ? (english ? `Question ${order[1]}` : `第 ${order[1]} 题`) : heading;
  const card = (body: string, name = title) => ({ categoryLabel, title: name || categoryLabel, body, metaTags });
  if (kind === "exam_user_answer") return card(raw);
  if (!raw) return card("");

  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    if (!/^\s*[[{]/.test(raw)) return card(raw);
    return card(lines(partialTitle(raw), english ? "Incomplete excerpt. See the report." : "摘录不完整，请查看原报告。"));
  }
  if (Array.isArray(data)) {
    const items = data.filter(isRow).map((item) => kind === "voice_rag_materials"
      ? lines(item.title, item.snippet, item.excerpt)
      : lines(item.question, item.interviewer_insight, item.missing_points));
    return card(items.filter(Boolean).join("\n\n"));
  }
  if (!isRow(data)) return card(text(data));
  if (kind === "skill_state") {
    const key = text(data["证据状态"]).toUpperCase();
    if (Object.prototype.hasOwnProperty.call(levels, key)) add("证据状态", "Status", levels[key][lang]);
    add("证据数", "Evidence count", data["证据数"]);
    add("最近得分", "Latest score", data["最近得分"]);
    return card(lines(data.summary, data.content));
  }
  if (kind === "exam_question_stem") {
    return card(lines(data.title, data.stem, data.code_snippet, data.reference_answer));
  }
  if (kind === "exam_report") {
    add("总分", "Score", data.overall_score ?? data.score);
    if (Array.isArray(data.questions)) add("题数", "Questions", data.questions.length);
    return card(lines(data.executive_summary, data.summary, data.weak_domains), text(data.title) || title);
  }
  if (typeof data.points === "number" && typeof data.max_points === "number") {
    add("得分", "Points", `${data.points} / ${data.max_points}`);
  }
  return card(lines(data.judge_reasoning, data.missed_points, data.advice, data.content));
}
