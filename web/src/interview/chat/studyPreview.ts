import {
  memoryTypeLabel,
  type PolicyDecisionCardPayload,
  type ToolProposalBlock,
  type ToolProposalFileDiff,
  type ToolProposalPreviewField,
} from "./model";

const AUTHORED_RESOURCE_KINDS = new Set(["skill", "pack", "pack_overlay", "profile_doc"]);

export function resolveFileDiff(
  card?: PolicyDecisionCardPayload | null,
  hitlState?: ToolProposalBlock | null,
): ToolProposalFileDiff | null {
  const resultObj = hitlState?.result ?? null;
  const direct =
    hitlState?.file_diff ??
    card?.file_diff ??
    (resultObj && typeof resultObj.file_diff === "object" ? (resultObj.file_diff as ToolProposalFileDiff) : null);
  if (direct && typeof direct.file_path === "string" && typeof direct.after === "string") {
    return direct;
  }
  const args = hitlState?.arguments;
  if (!args || typeof args !== "object") return null;
  const kind = typeof args.kind === "string" ? args.kind.trim() : "";
  if (!AUTHORED_RESOURCE_KINDS.has(kind)) return null;
  const op = typeof args.op === "string" ? args.op.trim() : "update";
  const params = args.params && typeof args.params === "object" ? (args.params as Record<string, unknown>) : {};
  const rawPath =
    hitlState?.file_path ||
    card?.file_path ||
    (typeof params.file_path === "string" ? params.file_path : null) ||
    (typeof params.path === "string" ? params.path : null) ||
    (kind === "skill" && typeof params.name === "string" ? `skills/${params.name.replace(/^\/+/, "")}.md` : null) ||
    (kind === "pack" && typeof params.pack_id === "string" ? `packs/${params.pack_id}/pack.json` : null) ||
    (kind === "pack_overlay"
      ? `packs/${typeof params.pack_id === "string" && params.pack_id.trim() ? params.pack_id.trim() : "active"}/overlay.json`
      : null);
  if (!rawPath) return null;
  const afterText =
    typeof params.content === "string"
      ? params.content
      : params.manifest && typeof params.manifest === "object"
        ? JSON.stringify(params.manifest, null, 2)
        : kind === "pack_overlay"
          ? op === "reset"
            ? "{}\n"
            : params.patch && typeof params.patch === "object"
              ? JSON.stringify(params.patch, null, 2)
              : ""
          : "";
  if (!afterText) return null;
  const matchingDiff = (hitlState?.diff_fields || card?.diff_fields || []).find((d) => d.label === rawPath);
  const beforeRaw = matchingDiff?.before;
  const beforeText =
    op === "create" || !beforeRaw || beforeRaw === "—" || beforeRaw === "（新建文件）" ? null : beforeRaw;
  return { file_path: rawPath, resource_kind: kind, op, before: beforeText, after: afterText };
}

function curriculumRunnerLabel(raw: unknown, english: boolean): string | null {
  const key = typeof raw === "string" ? raw.trim().toLowerCase() : "";
  if (!key) return null;
  switch (key) {
    case "cloud_concept":
      return english ? "Cloud Concept Engine" : "云端概念精讲引擎";
    case "builtin":
      return english ? "Local Safe-Read Engine" : "本机安全读码精讲引擎";
    case "cli_adapter":
      return english ? "Local CLI Agent" : "本机 CLI 协作引擎";
    case "mcp_pull":
      return english ? "External IDE (MCP)" : "外部 IDE 协作";
    case "task_pack":
      return english ? "Offline Task Pack" : "导出离线任务包";
    default:
      return english ? "Auto-selected Engine" : "系统自动匹配引擎";
  }
}

function curriculumFormatLabel(raw: unknown, english: boolean): string | null {
  const key = typeof raw === "string" ? raw.trim().toLowerCase() : "";
  if (!key) return null;
  if (key === "html_explorable") {
    return english ? "Explorable Interactive HTML" : "可交互实验讲义（HTML）";
  }
  if (key === "markdown") {
    return english ? "Structured Lesson (Markdown)" : "结构化精讲（Markdown）";
  }
  return null;
}

function curriculumAuthorPreview(proposal: ToolProposalBlock, english: boolean) {
  const args = proposal.arguments;
  if (proposal.tool_name !== "run_workflow" || !args || args.workflow !== "curriculum_author") {
    return null;
  }
  const action = typeof args.action === "string" ? args.action.trim() : "";
  if (action !== "create" && action !== "update" && action !== "patch_from_exam") {
    return null;
  }
  const params = args.params && typeof args.params === "object" ? (args.params as Record<string, unknown>) : {};
  const label = (zh: string, en: string) => (english ? en : zh);
  const rows: ToolProposalPreviewField[] = [];
  const add = (zh: string, en: string, value: unknown) => {
    if (typeof value === "string" && value.trim()) {
      rows.push({ label: label(zh, en), value: value.trim() });
    }
  };

  const rawNoteId = params.note_id;
  const noteId =
    typeof rawNoteId === "number" && Number.isFinite(rawNoteId) && rawNoteId > 0
      ? Math.trunc(rawNoteId)
      : null;
  const rawTopic = typeof params.topic === "string" ? params.topic.trim() : "";
  const rawExternalKey = typeof params.external_key === "string" ? params.external_key.trim() : "";
  if (action === "update" || action === "patch_from_exam") {
    const targetParts: string[] = [];
    if (noteId !== null) targetParts.push(`#${noteId}`);
    if (rawTopic) targetParts.push(rawTopic);
    else if (rawExternalKey) targetParts.push(rawExternalKey);
    if (targetParts.length > 0) {
      rows.push({
        label: label("目标讲义", "Target Lesson"),
        value: targetParts.join(" · "),
      });
    }
  } else {
    add("讲义主题", "Lesson Topic", params.topic);
  }
  const formatTxt = curriculumFormatLabel(params.content_format, english);
  if (formatTxt) {
    add("呈现形式", "Format", formatTxt);
  }
  const isCloudConcept =
    params.runner_type === "cloud_concept" || params.mode === "concept_cloud";
  const runnerTxt =
    curriculumRunnerLabel(isCloudConcept ? "cloud_concept" : params.runner_type, english) ||
    (action === "patch_from_exam" ? label("按讲义与设备在线态自动匹配", "Auto-selected by lesson & device") : null);
  if (runnerTxt) {
    add("执行引擎", "Engine", runnerTxt);
  }
  if (typeof params.source_repo === "string" && params.source_repo.trim() && !isCloudConcept) {
    add("关联代码仓", "Source Repo", params.source_repo);
  }
  const instructions =
    typeof params.user_instructions === "string" && params.user_instructions.trim()
      ? params.user_instructions.trim()
      : typeof params.extra_instructions === "string" && params.extra_instructions.trim()
        ? params.extra_instructions.trim()
        : "";
  if (instructions) {
    add(action === "patch_from_exam" ? "补洞要点" : "精修要点", "Instructions", instructions);
  }

  const isHtml = params.content_format === "html_explorable";
  const title =
    action === "create"
      ? isHtml
        ? label("生成可交互 HTML 讲义", "Generate Explorable HTML Lesson")
        : label("生成课程精讲讲义", "Generate Curriculum Lesson")
      : action === "patch_from_exam"
        ? label("按考试失分给讲义打补丁", "Patch Lesson from Exam Gaps")
        : isHtml
          ? label("更新可交互 HTML 讲义", "Update Explorable HTML Lesson")
          : label("增量更新课程讲义", "Update Curriculum Lesson");

  return {
    title,
    rows,
    summary: label(
      "点击「批准执行」后将启动后台生成任务并按需消耗模型额度；未批准前不会写入或扣费。",
      "Approving starts the background authoring job; nothing is written or billed until you approve.",
    ),
  };
}

function packOverlayPreview(proposal: ToolProposalBlock, english: boolean) {
  const args = proposal.arguments;
  if (proposal.tool_name !== "propose_resource_change" || !args || args.kind !== "pack_overlay") {
    return null;
  }
  const op = typeof args.op === "string" ? args.op.trim() : "patch";
  const params = args.params && typeof args.params === "object" ? (args.params as Record<string, unknown>) : {};
  const label = (zh: string, en: string) => (english ? en : zh);
  const sectionLabels: Record<string, [string, string]> = {
    system_prompt_append_zh: ["中文面试官流派指令", "Interviewer Style (ZH)"],
    system_prompt_append_en: ["英文面试官流派指令", "Interviewer Style (EN)"],
    tracks_patch: ["子轨与目标职级", "Tracks & Levels"],
    competencies_patch: ["能力域权重与目标分", "Competency Weights"],
    rubrics_patch: ["评分标尺 Rubric", "Scoring Rubrics"],
    mastery_rubric_patch: ["精讲过关门槛", "Mastery Gate Rubric"],
    grill_trees_patch: ["追问树扩展", "Grill Decision Trees"],
    voice_mock_blueprint_patch: ["语音模拟面蓝图", "Voice Mock Blueprint"],
    delivery_habits_patch: ["表达盯防习惯", "Delivery Habits"],
    asr_hotwords_patch: ["ASR 专业热词", "ASR Hotwords"],
    project_dimensions_override: ["项目档案维度", "Project Dimensions"],
    starter_bank_additions: ["种子题补充", "Starter Bank Additions"],
    starter_bank_disable: ["种子题停用", "Starter Bank Exclusions"],
    curriculum_templates: ["商业/技术精讲模板", "Curriculum Templates"],
    tools_disable: ["工具权限裁剪", "Tool Subsetting"],
    workflows_disable: ["工作流开关", "Workflow Toggles"],
    ui_capabilities_patch: ["界面能力开关", "UI Capability Toggles"],
  };
  const labelSection = (raw: unknown) => {
    const key = typeof raw === "string" ? raw.trim() : "";
    if (key && Object.prototype.hasOwnProperty.call(sectionLabels, key)) {
      return label(sectionLabels[key][0], sectionLabels[key][1]);
    }
    return label("自定义模块", "Custom Module");
  };
  const rows: ToolProposalPreviewField[] = [];
  if (typeof params.summary === "string" && params.summary.trim()) {
    rows.push({ label: label("变更摘要", "Summary"), value: params.summary.trim() });
  }
  if (op === "reset") {
    const sections = Array.isArray(params.sections) && params.sections.length > 0
      ? params.sections.map(labelSection).join(english ? ", " : "、")
      : label("全部自定义项（恢复官方默认）", "All customizations (restore defaults)");
    rows.push({ label: label("重置范围", "Reset Scope"), value: sections });
    return {
      title: label("恢复职业包默认配置", "Reset Domain Pack Overlay"),
      rows,
      summary: label(
        "批准后将清除选定模块的自定义补丁并恢复官方默认；支持随时一键撤销。",
        "Approving restores official defaults for the selected modules; undo remains available.",
      ),
    };
  }
  const patch = params.patch && typeof params.patch === "object" ? (params.patch as Record<string, unknown>) : {};
  const changed = Object.keys(patch)
    .filter((k) => Object.prototype.hasOwnProperty.call(sectionLabels, k))
    .map((k) => label(sectionLabels[k][0], sectionLabels[k][1]));
  if (changed.length > 0) {
    rows.push({
      label: label("涉及定制模块", "Customized Modules"),
      value: changed.join(english ? ", " : "、"),
    });
  }
  return {
    title: label("更新职业能力包自定义补丁 (/pack)", "Update Domain Pack Overlay (/pack)"),
    rows,
    summary: label(
      "官方底座保持只读，仅保存你的稀疏增量补丁；批准后支持一键撤销与 JSON 导出。",
      "Official base pack remains untouched; only your sparse overlay delta is saved, with one-click Undo and JSON export.",
    ),
  };
}

// Creation cards have no previous values. Read only reviewed fields from the
// persisted request, including older proposals with an incomplete summary.
export function studyPreview(proposal: ToolProposalBlock | null, english: boolean) {
  if (!proposal) return null;
  const authorPrev = curriculumAuthorPreview(proposal, english);
  if (authorPrev) return authorPrev;
  const overlayPrev = packOverlayPreview(proposal, english);
  if (overlayPrev) return overlayPrev;
  const args = proposal.arguments;
  if (proposal.tool_name !== "propose_resource_change" || !args) return null;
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
