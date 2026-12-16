import { memoryTypeLabel, type ToolProposalBlock, type ToolProposalPreviewField } from "./model";

// Creation cards have no previous values. Read only reviewed fields from the
// persisted request, including older proposals with an incomplete summary.
export function studyPreview(proposal: ToolProposalBlock | null, english: boolean) {
  const args = proposal?.arguments;
  if (proposal?.tool_name !== "propose_resource_change" || !args) return null;
  const isNote = args.kind === "note" && args.op === "propose";
  const isPlan = args.kind === "plan_task" && args.op === "create";
  const isMemory = args.kind === "memory" && args.op === "create";
  if ((!isNote && !isPlan && !isMemory) || !args.params || typeof args.params !== "object") return null;
  const fields = args.params as Record<string, unknown>;
  const label = (zh: string, en: string) => english ? en : zh;
  const rows: ToolProposalPreviewField[] = [];
  const add = (zh: string, en: string, value: unknown) => {
    if (typeof value === "string" && value.trim()) rows.push({ label: label(zh, en), value });
  };
  if (isMemory) {
    if (typeof fields.content !== "string" || !fields.content.trim()) return null;
    const tier = fields.tier ?? "auto";
    const type = typeof fields.mtype === "string" ? fields.mtype : "EpisodicNote";
    add("正文", "Text", fields.content);
    add("类别", "Category", memoryTypeLabel(type, english) || type);
    add("保存方式", "Storage", tier === "core" ? label("核心置顶", "Pinned")
      : tier === "long_term" ? label("长期", "Long-term")
      : tier === "short_term" ? label("短期", "Short-term")
      : tier === "auto" ? label("按类别自动选择", "Automatic by category") : tier);
    if (typeof fields.ttl_days === "number") {
      const days = fields.ttl_days;
      add("短期时限", "Short-term only", label(`${days} 天`, days === 1 ? "1 day" : `${days} days`));
    }
    add("分组标记", "Group", fields.slot_key);
    add("原因", "Reason", fields.reason);
    return {
      title: label("保存记忆", "Save memory"),
      rows,
      summary: label("同一主题的旧记忆可能会被更新。", "This may update an earlier memory on the same topic."),
    };
  }
  if (typeof fields.title !== "string") return null;
  add("标题", "Title", fields.title);
  if (isNote) {
    if (typeof fields.body_markdown !== "string") return null;
    add("正文", "Note", fields.body_markdown);
    if (Array.isArray(fields.tags)) add("标签", "Tags", fields.tags.join(english ? ", " : "、"));
    return { title: label("保存学习笔记", "Save study note"), rows, summary: "" };
  }
  const kind = fields.kind;
  add("任务类型", "Type", kind === "PRACTICE" ? label("练习", "Practice")
    : kind === "UNDERSTAND" ? label("理解", "Study")
    : kind === "RETEST" ? label("复测", "Retest") : kind);
  if (typeof fields.est_minutes === "number") {
    add("预计用时", "Duration", fields.est_minutes + label(" 分钟", " min"));
  }
  const days = fields.due_in_days;
  if (typeof days === "number") {
    add("最早安排", "Earliest start", days === 0 ? label("批准当天", "On approval")
      : label(`批准后 ${days} 天`, `${days} day(s) after approval`));
  }
  if (typeof fields.skill_key === "string") add("相关能力", "Skill", fields.skill_key.replace(/_/g, " "));
  add("学习原因", "Reason", fields.why);
  add("验收标准", "Success criteria", fields.acceptance || label("完成训练并记录复盘结论。", "Finish the exercise and record your findings."));
  return {
    title: label("新增学习任务", "Add learning task"),
    rows,
    summary: label("根据每天的可用时间排期，可能顺延。", "The scheduled date depends on your daily study time."),
  };
}
