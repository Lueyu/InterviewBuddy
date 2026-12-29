import type { Intent, InterviewerPressure, Role } from "./model";
import sharedSkillSpec from "./builtin_skills_v1.json";

export const SHARED_SKILL_SPEC = sharedSkillSpec;

export type BuiltinSkillId =
  | "exam"
  | "grill"
  | "mianjing"
  | "review"
  | "plan"
  | "learn"
  | "writing-skills"
  | (string & {});

export type BuiltinSkillIconKey =
  | "mic"
  | "flame"
  | "clipboard-check"
  | "network"
  | "sparkles"
  | "graduation-cap"
  | "stethoscope"
  | "target"
  | "calendar"
  | "folder-git"
  | "briefcase"
  | "book-open";

interface SkillParamOption {
  value: string;
  labelZh: string;
  labelEn: string;
}

interface SkillParamSpec {
  key: string;
  labelZh: string;
  labelEn: string;
  defaultValue: string;
  options: readonly SkillParamOption[];
}

export interface BuiltinSkillSpec {
  id: BuiltinSkillId;
  command: `/${string}`;
  icon: BuiltinSkillIconKey;
  titleZh: string;
  titleEn: string;
  descriptionZh: string;
  descriptionEn: string;
  defaultRole: Role;
  defaultAction:
    | "explain"
    | "simplify"
    | "example"
    | "project"
    | "mechanism"
    | "why"
    | "diagram"
    | "demo"
    | "interview"
    | "critique"
    | "jd"
    | "improve";
  panelIntent: Intent | null;
  featuredEmptyState: boolean;
  defaultPromptZh: string;
  defaultPromptEn: string;
  params: readonly SkillParamSpec[];
  packId?: string | null;
  category?: "core" | "authoring" | "workspace";
}

export interface PressureIntentMatch {
  open_widget: boolean;
  requested_mode?: InterviewerPressure;
}

interface LegacySkillAliasEntry {
  target: string;
  fallback?: string;
  params?: Readonly<Record<string, string>>;
}

export const BUILTIN_SKILLS: readonly BuiltinSkillSpec[] = [
  {
    id: "exam",
    command: "/exam",
    icon: "clipboard-check",
    titleZh: "AI 实时出卷",
    titleEn: "AI Live Exam",
    descriptionZh: "按薄弱项或目标 JD 限时组卷与考后复盘",
    descriptionEn:
      "Generate a timed exam targeting gaps or JD, with post-exam review.",
    defaultRole: "exam",
    defaultAction: "explain",
    panelIntent: "exam",
    featuredEmptyState: true,
    defaultPromptZh: "请基于我当前的薄弱能力项和目标岗位，直接为我生成一份可作答的实时测验卷。",
    defaultPromptEn:
      "Generate a live practice exam tailored to my weakest competency gaps and target role.",
    params: [
      {
        key: "count",
        labelZh: "题量",
        labelEn: "Questions",
        defaultValue: "5",
        options: [
          { value: "3", labelZh: "3 题快测", labelEn: "3 Qs" },
          { value: "5", labelZh: "5 题标准", labelEn: "5 Qs" },
          { value: "8", labelZh: "8 题深度", labelEn: "8 Qs" },
        ],
      },
      {
        key: "duration_min",
        labelZh: "限时",
        labelEn: "Duration",
        defaultValue: "30",
        options: [
          { value: "15", labelZh: "15 分钟", labelEn: "15 min" },
          { value: "30", labelZh: "30 分钟", labelEn: "30 min" },
          { value: "45", labelZh: "45 分钟", labelEn: "45 min" },
        ],
      },
      {
        key: "focus",
        labelZh: "聚焦",
        labelEn: "Focus",
        defaultValue: "weak_spots",
        options: [
          { value: "weak_spots", labelZh: "当前薄弱项", labelEn: "Weak Spots" },
          { value: "balanced", labelZh: "全维度摸底", labelEn: "Balanced" },
          { value: "jd", labelZh: "对齐目标 JD", labelEn: "Target JD" },
          { value: "review_missed", labelZh: "考后失分复盘", labelEn: "Missed Review" },
        ],
      },
    ],
  },
  {
    id: "grill",
    command: "/grill",
    icon: "flame",
    titleZh: "项目深度追问",
    titleEn: "Grill Me & Mock Interview",
    descriptionZh: "逐层深挖项目细节或开启模拟面试追问",
    descriptionEn:
      "Deep-probe projects or run a realistic mock interview turn by turn.",
    defaultRole: "interviewer",
    defaultAction: "interview",
    panelIntent: null,
    featuredEmptyState: true,
    defaultPromptZh: "请开启压力深挖或模拟面试追问：每次 1–2 记尖锐问题，别放过任何模糊表述。",
    defaultPromptEn:
      "Start a deep grill or mock interview probe: ask 1-2 sharp questions per turn and refuse hand-waving.",
    params: [
      {
        key: "mode",
        labelZh: "模式",
        labelEn: "Mode",
        defaultValue: "grill",
        options: [
          { value: "grill", labelZh: "极限拷打", labelEn: "Grill Probe" },
          { value: "mock", labelZh: "模拟面试", labelEn: "Mock Interview" },
        ],
      },
      {
        key: "target",
        labelZh: "对象",
        labelEn: "Target",
        defaultValue: "project",
        options: [
          { value: "project", labelZh: "核心项目深挖", labelEn: "Core Project" },
          { value: "interview_exp", labelZh: "面经逐题拷打", labelEn: "Interview Exp" },
          { value: "design", labelZh: "方案 / 案例推演", labelEn: "Design / Case" },
          { value: "answer", labelZh: "面试作答草稿", labelEn: "Draft Answer" },
        ],
      },
      {
        key: "intensity",
        labelZh: "烈度",
        labelEn: "Intensity",
        defaultValue: "deep",
        options: [
          { value: "deep", labelZh: "逐层深挖", labelEn: "Deep Probe" },
          { value: "devil", labelZh: "魔鬼拷打", labelEn: "Devil's Advocate" },
        ],
      },
    ],
  },
  {
    id: "mianjing",
    command: "/mianjing",
    icon: "stethoscope",
    titleZh: "面经刷题闭环",
    titleEn: "Interview-Exp Loop",
    descriptionZh: "试答、可视化拆解与精选真题入库",
    descriptionEn:
      "Attempt first, visual breakdown, retest, and selective bank commit.",
    defaultRole: "interviewer",
    defaultAction: "interview",
    panelIntent: null,
    featuredEmptyState: true,
    defaultPromptZh: "请带我逐题推进导入的面经题：每题先由我试答、卡壳时可视化拆解复测，再推进下一题。",
    defaultPromptEn:
      "Walk through imported interview questions one by one: probe my attempt, break down blockers visually, retest, then advance.",
    params: [
      {
        key: "stage",
        labelZh: "环节",
        labelEn: "Stage",
        defaultValue: "loop",
        options: [
          { value: "loop", labelZh: "逐题拷打闭环", labelEn: "Grill Loop" },
          { value: "curate", labelZh: "精选入库", labelEn: "Curate Bank" },
        ],
      },
    ],
  },
  {
    id: "review",
    command: "/review",
    icon: "sparkles",
    titleZh: "话术精修与复盘",
    titleEn: "STAR, Feynman & Debrief",
    descriptionZh: "STAR 改写、费曼反讲、真面复盘与弱项突破",
    descriptionEn:
      "STAR surgery, Feynman audit, postmortem, and weakness drill.",
    defaultRole: "coach",
    defaultAction: "critique",
    panelIntent: null,
    featuredEmptyState: false,
    defaultPromptZh: "请按选定训练模式对我这段项目/面试作答进行深度精修与复盘。",
    defaultPromptEn:
      "Coach my project narrative or interview answer using the selected review mode without inventing numbers.",
    params: [
      {
        key: "mode",
        labelZh: "训练模式",
        labelEn: "Mode",
        defaultValue: "star",
        options: [
          { value: "star", labelZh: "STAR 精修 (/star)", labelEn: "STAR Surgery" },
          { value: "feynman", labelZh: "费曼反讲 (/feynman)", labelEn: "Feynman Audit" },
          { value: "postmortem", labelZh: "真面复盘 (/postmortem)", labelEn: "Postmortem" },
          { value: "drill", labelZh: "弱项突破 (/drill)", labelEn: "Weakness Drill" },
        ],
      },
    ],
  },
  {
    id: "plan",
    command: "/plan",
    icon: "calendar",
    titleZh: "备战排期与 JD 校准",
    titleEn: "Sprint Plan & JD Calibration",
    descriptionZh: "制定每日冲刺计划与目标岗位能力对齐",
    descriptionEn:
      "Set daily sprint plans and calibrate Target JD competency weights.",
    defaultRole: "coach",
    defaultAction: "explain",
    panelIntent: "plan",
    featuredEmptyState: true,
    defaultPromptZh: "请结合我的当前能力短板与每日可用时间，制定或校准我的面试冲刺计划与岗位基准。",
    defaultPromptEn:
      "Create or calibrate my interview prep sprint plan and target JD competency weights based on current gaps.",
    params: [
      {
        key: "mode",
        labelZh: "模式",
        labelEn: "Mode",
        defaultValue: "sprint",
        options: [
          { value: "sprint", labelZh: "每日备战排期", labelEn: "Sprint Plan" },
          { value: "jd", labelZh: "目标岗位 JD 校准", labelEn: "JD Calibration" },
        ],
      },
      {
        key: "horizon_days",
        labelZh: "周期",
        labelEn: "Horizon",
        defaultValue: "14",
        options: [
          { value: "7", labelZh: "7 天冲刺", labelEn: "7 days" },
          { value: "14", labelZh: "14 天备战", labelEn: "14 days" },
          { value: "30", labelZh: "30 天系统", labelEn: "30 days" },
        ],
      },
      {
        key: "daily_minutes",
        labelZh: "每日时长",
        labelEn: "Daily Budget",
        defaultValue: "90",
        options: [
          { value: "45", labelZh: "45 分钟", labelEn: "45 min" },
          { value: "90", labelZh: "90 分钟", labelEn: "90 min" },
          { value: "120", labelZh: "120 分钟", labelEn: "120 min" },
        ],
      },
    ],
  },
  {
    id: "learn",
    command: "/learn",
    icon: "sparkles",
    titleZh: "沉淀经验与规则",
    titleEn: "Distill Lessons & Rules",
    descriptionZh: "复盘本轮纠偏，提炼进 agent.md、自定义技能或记忆",
    descriptionEn:
      "Distill session corrections into agent.md, skills/*.md, or memory via Diff approval.",
    defaultRole: "coach",
    defaultAction: "explain",
    panelIntent: null,
    featuredEmptyState: false,
    category: "authoring",
    defaultPromptZh:
      "请回顾本会话中的纠偏、讲解偏好或可复用流程，先盘点现有 agent.md、技能与记忆去重，再按三层落点发起 Diff 审批提案。",
    defaultPromptEn:
      "Review corrections and reusable patterns from this session, check existing agent.md/skills/memory to deduplicate, and propose Diff changes for my approval.",
    params: [],
  },
  {
    id: "writing-skills",
    command: "/writing-skills",
    icon: "book-open",
    titleZh: "编写高质量技能",
    titleEn: "Author & Refactor Skills",
    descriptionZh: "按 TDD 基线与触发描述规范设计或优化 skills/*.md",
    descriptionEn:
      "Design or refactor declarative skills/*.md with TDD baseline checks and trigger-only descriptions.",
    defaultRole: "coach",
    defaultAction: "explain",
    panelIntent: null,
    featuredEmptyState: false,
    category: "authoring",
    defaultPromptZh:
      "请启用 /writing-skills 协议，先确认基线失败场景与触发条件，再为我起草一份符合规范的 skills/*.md 并提交 Diff 审批。",
    defaultPromptEn:
      "Use /writing-skills to define baseline failure cases and trigger-only description, then draft a compliant skills/*.md Diff proposal.",
    params: [],
  },
];

const BUILTIN_SKILLS_BY_ID: Readonly<Record<string, BuiltinSkillSpec>> = Object.fromEntries(
  BUILTIN_SKILLS.map((skill) => [skill.id, skill]),
);

const FEATURED_IDS: readonly BuiltinSkillId[] = ["grill", "exam", "mianjing", "plan"];

export const FEATURED_EMPTY_SKILLS: readonly BuiltinSkillSpec[] = FEATURED_IDS.map(
  (id) => BUILTIN_SKILLS_BY_ID[id],
).filter(Boolean);

const LEADING_SLASH_SKILL_RE = new RegExp(sharedSkillSpec.leading_slash_token_pattern, "i");
const ROLE_PRIORITY: Readonly<Record<string, number>> = sharedSkillSpec.role_priority;
const INCOMPATIBLE_SKILLS: Readonly<Record<string, readonly string[]>> =
  sharedSkillSpec.incompatible_skills;

const LEGACY_SKILL_ALIASES: Readonly<Record<string, LegacySkillAliasEntry>> =
  (sharedSkillSpec.legacy_skill_aliases as Record<string, LegacySkillAliasEntry> | undefined) ?? {};

function inferPackSkillIcon(name: string): BuiltinSkillIconKey {
  if (name === "repo") return "folder-git";
  if (name === "sysdesign") return "network";
  if (name === "tech-tutor") return "graduation-cap";
  if (name === "case" || name === "pei") return "briefcase";
  return "sparkles";
}

function inferPackSkillDefaults(name: string): Pick<BuiltinSkillSpec, "defaultRole" | "defaultAction"> {
  if (name === "repo") return { defaultRole: "resume", defaultAction: "project" };
  if (name === "sysdesign") return { defaultRole: "coach", defaultAction: "diagram" };
  if (name === "tech-tutor") return { defaultRole: "coach", defaultAction: "explain" };
  if (name === "case" || name === "pei") return { defaultRole: "interviewer", defaultAction: "interview" };
  return { defaultRole: "coach", defaultAction: "explain" };
}

const PACK_SKILL_PRESETS: Readonly<
  Record<
    string,
    {
      defaultPromptZh: string;
      defaultPromptEn: string;
      params: readonly SkillParamSpec[];
    }
  >
> = {
  "tech-tutor": {
    defaultPromptZh:
      "请启用 /tech-tutor v3 带我按原子切片做架构精读：先核对当前讲义或测验缺口，再用物理直觉与单选型钩子逐个击穿；如判断需要新建、更新或按考试失分补洞可交互 HTML 讲义，直接发起审批提案由我确认。",
    defaultPromptEn:
      "Start a /tech-tutor v3 architecture mastery session: ground in my current lesson/exam gaps, drill first-principles trade-offs one hook at a time, and propose an interactive HTML lesson create/update/patch card for my approval whenever helpful.",
    params: [
      {
        key: "stage",
        labelZh: "精读模式",
        labelEn: "Stage",
        defaultValue: "full",
        options: [
          { value: "full", labelZh: "五阶段闭环", labelEn: "Full Loop" },
          { value: "gap", labelZh: "缺口靶向推演", labelEn: "Gap Drill" },
          { value: "html", labelZh: "生成/更新 HTML 讲义", labelEn: "Author HTML" },
          { value: "patch", labelZh: "按考试失分补洞", labelEn: "Exam Patch" },
        ],
      },
      {
        key: "depth",
        labelZh: "深度",
        labelEn: "Depth",
        defaultValue: "standard",
        options: [
          { value: "standard", labelZh: "社招架构级", labelEn: "Senior Arch" },
          { value: "deep", labelZh: "压测深挖级", labelEn: "Deep Stress" },
        ],
      },
    ],
  },
};

export function packSkillToBuiltinSpec(packSkill: {
  name: string;
  title?: string;
  description: string;
  command?: string;
  pack_id?: string | null;
}): BuiltinSkillSpec {
  const cleanName = packSkill.name.trim().toLowerCase().replace(/^\/+/, "");
  const coreMatch = BUILTIN_SKILLS_BY_ID[cleanName];
  const preset = PACK_SKILL_PRESETS[cleanName];
  const cmdRaw = (packSkill.command || `/${cleanName}`).trim();
  const command = (cmdRaw.startsWith("/") ? cmdRaw : `/${cmdRaw}`) as `/${string}`;
  const inferred = inferPackSkillDefaults(cleanName);
  return {
    id: cleanName,
    command,
    icon: coreMatch?.icon ?? inferPackSkillIcon(cleanName),
    titleZh: packSkill.title?.trim() || coreMatch?.titleZh || cleanName,
    titleEn: packSkill.title?.trim() || coreMatch?.titleEn || cleanName,
    descriptionZh: packSkill.description || coreMatch?.descriptionZh || cleanName,
    descriptionEn: packSkill.description || coreMatch?.descriptionEn || cleanName,
    defaultRole: coreMatch?.defaultRole ?? inferred.defaultRole,
    defaultAction: coreMatch?.defaultAction ?? inferred.defaultAction,
    panelIntent: coreMatch?.panelIntent ?? null,
    featuredEmptyState: coreMatch?.featuredEmptyState ?? false,
    defaultPromptZh:
      coreMatch?.defaultPromptZh ?? preset?.defaultPromptZh ?? `请启用 ${command} 技能开展专项练习。`,
    defaultPromptEn:
      coreMatch?.defaultPromptEn ?? preset?.defaultPromptEn ?? `Start focused coaching using ${command}.`,
    params: coreMatch?.params ?? preset?.params ?? [],
    packId: packSkill.pack_id ?? null,
  };
}

export function authoredSkillToBuiltinSpec(skill: {
  name: string;
  title?: string;
  description?: string;
  command?: string | null;
}): BuiltinSkillSpec {
  const cleanName = skill.name.trim().replace(/^\/+/, "").toLowerCase();
  const cmdRaw = (skill.command || `/${cleanName}`).trim();
  const command = (cmdRaw.startsWith("/") ? cmdRaw : `/${cmdRaw}`) as `/${string}`;
  const title = (skill.title || cleanName).trim();
  const desc = (skill.description || title).trim();
  return {
    id: cleanName,
    command,
    icon: "sparkles",
    titleZh: title,
    titleEn: title,
    descriptionZh: desc,
    descriptionEn: desc,
    defaultRole: "coach",
    defaultAction: "explain",
    panelIntent: null,
    featuredEmptyState: false,
    category: "workspace",
    defaultPromptZh: `请启用工作区自定义技能 ${command} 开展本次对话。`,
    defaultPromptEn: `Run my workspace custom skill ${command} for this turn.`,
    params: [],
    packId: null,
  };
}

export function mergeCoreAndPackSkills(
  coreSkills: readonly BuiltinSkillSpec[] = BUILTIN_SKILLS,
  packSkills?: readonly BuiltinSkillSpec[],
  workspaceSkills?: readonly BuiltinSkillSpec[],
): BuiltinSkillSpec[] {
  const ordered = new Map<string, BuiltinSkillSpec>();
  for (const sk of coreSkills) {
    if (sk.category !== "authoring" && sk.category !== "workspace") {
      ordered.set(sk.id, sk);
    }
  }
  if (packSkills) {
    for (const psk of packSkills) {
      ordered.delete(psk.id);
      ordered.set(psk.id, psk);
    }
  }
  for (const sk of coreSkills) {
    if (sk.category === "authoring") {
      ordered.delete(sk.id);
      ordered.set(sk.id, sk);
    }
  }
  if (workspaceSkills) {
    for (const wsk of workspaceSkills) {
      ordered.delete(wsk.id);
      ordered.set(wsk.id, wsk);
    }
  }
  return Array.from(ordered.values());
}

export function resolveSkillAlias(
  id?: string | null,
  availableSkills: readonly BuiltinSkillSpec[] = BUILTIN_SKILLS,
): {
  skill: BuiltinSkillSpec | undefined;
  defaultParams: Record<string, string>;
  aliasedFrom?: string;
} {
  if (!id) return { skill: undefined, defaultParams: {} };
  const key = id.trim().toLowerCase().replace(/^\/+/, "");
  if (!key) return { skill: undefined, defaultParams: {} };

  const findDirect = (candidate: string) =>
    availableSkills.find(
      (sk) => sk.id === candidate || sk.command.replace(/^\/+/, "").toLowerCase() === candidate,
    );

  const direct = findDirect(key);
  if (direct) return { skill: direct, defaultParams: {} };

  const alias = LEGACY_SKILL_ALIASES[key];
  if (alias) {
    const resolved = findDirect(alias.target) ?? (alias.fallback ? findDirect(alias.fallback) : undefined);
    if (resolved) {
      return {
        skill: resolved,
        defaultParams: { ...(alias.params ?? {}) },
        aliasedFrom: key,
      };
    }
  }
  return { skill: undefined, defaultParams: {} };
}

export function getBuiltinSkill(
  id?: string | null,
  availableSkills: readonly BuiltinSkillSpec[] = BUILTIN_SKILLS,
): BuiltinSkillSpec | undefined {
  return resolveSkillAlias(id, availableSkills).skill;
}

export function areSkillsIncompatible(skillA: string, skillB: string): boolean {
  if (skillA === skillB) return false;
  const listA = INCOMPATIBLE_SKILLS[skillA] ?? [];
  const listB = INCOMPATIBLE_SKILLS[skillB] ?? [];
  return listA.includes(skillB) || listB.includes(skillA);
}

export function normalizeCompatibleSkills(skills: readonly BuiltinSkillSpec[]): {
  kept: BuiltinSkillSpec[];
  dropped: BuiltinSkillSpec[];
} {
  const kept: BuiltinSkillSpec[] = [];
  const dropped: BuiltinSkillSpec[] = [];
  const seen = new Set<string>();
  for (const sk of skills) {
    if (seen.has(sk.id)) continue;
    seen.add(sk.id);
    if (kept.some((existing) => areSkillsIncompatible(sk.id, existing.id))) {
      dropped.push(sk);
    } else {
      kept.push(sk);
    }
  }
  return { kept, dropped };
}

export function toggleCompatibleSkills(
  current: readonly BuiltinSkillSpec[],
  target: BuiltinSkillSpec,
): BuiltinSkillSpec[] {
  if (current.some((s) => s.id === target.id)) {
    return current.filter((s) => s.id !== target.id);
  }
  return [...current.filter((s) => !areSkillsIncompatible(s.id, target.id)), target];
}

export function resolveCoordinatedSkillRole(
  skills: readonly BuiltinSkillSpec[],
  fallback: Role = "coach",
): Role {
  if (!skills.length) return fallback;
  return skills.reduce<Role>(
    (best, cur) =>
      (ROLE_PRIORITY[cur.defaultRole] ?? 0) > (ROLE_PRIORITY[best] ?? 0) ? cur.defaultRole : best,
    skills[0].defaultRole,
  );
}

export function extractSlashSkillsFromText(
  raw: string,
  availableSkills: readonly BuiltinSkillSpec[] = BUILTIN_SKILLS,
): {
  skillIds: BuiltinSkillId[];
  skills: BuiltinSkillSpec[];
  cleanedText: string;
  skillParamsById: Record<string, Record<string, string>>;
} {
  let rest = (raw || "").trim();
  if (!rest || !rest.startsWith("/")) {
    return { skillIds: [], skills: [], cleanedText: rest, skillParamsById: {} };
  }
  const seen = new Set<string>();
  const skills: BuiltinSkillSpec[] = [];
  const skillParamsById: Record<string, Record<string, string>> = {};
  while (rest.startsWith("/")) {
    const match = LEADING_SLASH_SKILL_RE.exec(rest);
    if (!match) break;
    const { skill: spec, defaultParams } = resolveSkillAlias(match[1], availableSkills);
    if (!spec) break;
    if (!seen.has(spec.id)) {
      seen.add(spec.id);
      skills.push(spec);
    }
    if (Object.keys(defaultParams).length > 0) {
      skillParamsById[spec.id] = { ...(skillParamsById[spec.id] ?? {}), ...defaultParams };
    }
    rest = rest.slice(match[0].length).trimStart();
  }
  return {
    skillIds: skills.map((s) => s.id),
    skills,
    cleanedText: rest,
    skillParamsById,
  };
}

export function getDefaultSkillParams(skill: BuiltinSkillSpec): Record<string, string> {
  const out: Record<string, string> = {};
  for (const param of skill.params) {
    out[param.key] = param.defaultValue;
  }
  return out;
}

const PRESSURE_INTENT_RE =
  /(?:调整|调节|修改|切换|设置|把).{0,14}(?:面试官)?压力(?:挡位|档位|模式|强度)?|(?:调成|切成|设为).{0,6}(?:高压|温和|真实)(?:面试|模式)?|(?:adjust|change|set).{0,12}(?:interviewer\s+)?pressure/i;

export function matchPressureIntent(raw: string): PressureIntentMatch | null {
  const text = (raw || "").trim();
  if (!text || !PRESSURE_INTENT_RE.test(text)) return null;
  const low = text.toLowerCase();
  let requestedMode: InterviewerPressure | undefined;
  if (/(?:高压|压力大|严厉|魔鬼|stress|hard)/i.test(low)) {
    requestedMode = "stress";
  } else if (/(?:温和|轻松|柔和|gentle|easy)/i.test(low)) {
    requestedMode = "gentle";
  } else if (/(?:真实|标准|正常|realistic)/i.test(low)) {
    requestedMode = "realistic";
  }
  return requestedMode ? { open_widget: true, requested_mode: requestedMode } : { open_widget: true };
}
