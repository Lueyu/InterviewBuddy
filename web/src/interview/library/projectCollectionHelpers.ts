import { localizeScanSummary, type ProjectAutopilotStatus } from "./ProjectDeepReportDrawer";

type ProjectProfile = Partial<
  Record<
    "background" | "role" | "responsibilities" | "stack" | "decisions" | "challenges" | "outcomes" | "boundaries",
    string
  >
>;
interface ProjectRecord {
  id: number;
  name: string;
  kind?: string;
  profile?: ProjectProfile;
  meta?: { kind?: string; profile?: ProjectProfile };
  repo_url?: string;
}


type ProjectDossierMeta = {
  kind?: string;
  description?: string;
  profile?: ProjectProfile;
  stack?: string[];
  key_highlights?: string[];
  interview_probes?: string[];
  source_url?: string | null;
  source_kind?: string | null;
  source_filename?: string | null;
  latest_card_phase?: "fast" | "deep";
  platform_label?: string | null;
  fetch_status?: string | null;
  fetch_warning?: string | null;
  platform_guidance?: string | null;
  needs_manual_supplement?: boolean;
  raw_file_persisted?: boolean;
  deep_synthesized?: boolean;
  generation_mode?: string | null;
  profile_updated_at?: string | null;
};

export type EnrichedProject = Omit<ProjectRecord, "meta"> & {
  description?: string | null;
  last_scanned_at?: string | null;
  meta?: ProjectDossierMeta | null;
  autopilot?: ProjectAutopilotStatus | null;
};

export type ProjectScanResponse = {
  imported?: boolean;
  project?: EnrichedProject | null;
  projects?: EnrichedProject[];
  dossier?: {
    name?: string;
    summary?: string;
    stack?: string[];
    key_highlights?: string[];
    interview_probes?: string[];
    provider?: string;
    platform_label?: string;
  };
  memories_updated?: Array<{ id: number; content: string; mtype: string }>;
  raw_file_persisted?: boolean;
  autopilot?: ProjectAutopilotStatus | null;
  fetch_status?: string;
  fetch_warning?: string;
  platform_guidance?: string;
  fallback_actions?: string[];
};

export const PASTE_SOURCE_PLATFORMS: Array<{ value: string; label: string }> = [
  { value: "pasted_text", label: "简历 / 自由文本" },
  { value: "linkedin", label: "LinkedIn" },
  { value: "zhipin", label: "Boss直聘" },
  { value: "liepin", label: "猎聘" },
  { value: "maimai", label: "脉脉" },
  { value: "lagou", label: "拉勾" },
  { value: "zhaopin", label: "智联招聘" },
  { value: "51job", label: "前程无忧" },
  { value: "nowcoder", label: "牛客" },
  { value: "portfolio", label: "个人作品集 / 博客" },
];

const KIND_BADGE_LABELS: Record<string, string> = {
  github: "GitHub 链接",
  gitcode: "GitCode 链接",
  gitee: "Gitee 码云",
  gitlab: "GitLab 链接",
  bitbucket: "Bitbucket 链接",
  linkedin: "LinkedIn 经历",
  zhipin: "Boss直聘简历",
  liepin: "猎聘简历",
  maimai: "脉脉档案",
  lagou: "拉勾简历",
  zhaopin: "智联招聘",
  "51job": "前程无忧",
  nowcoder: "牛客",
  juejin: "掘金",
  csdn: "CSDN",
  zhihu: "知乎",
  yuque: "语雀",
  notion: "Notion",
  feishu: "飞书文档",
  pasted_text: "文本导入",
  resume: "简历解析",
  ephemeral_upload: "文件导入",
  local_card: "本机项目卡",
};

export function extractStackPills(project: EnrichedProject): string[] {
  const fromMeta = Array.isArray(project.meta?.stack) ? project.meta!.stack : [];
  const profile = project.profile ?? project.meta?.profile;
  const fromProfile = (profile?.stack ?? "")
    .split(/[,，、;\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  return [...new Set([...fromMeta, ...fromProfile])].slice(0, 12);
}

export function projectSummary(project: EnrichedProject): string {
  const profile = project.profile ?? project.meta?.profile;
  const summary =
    profile?.background?.trim() ||
    project.description?.trim() ||
    project.meta?.description?.trim() ||
    profile?.outcomes?.trim() ||
    profile?.responsibilities?.trim() ||
    "";
  return localizeScanSummary(summary);
}

export function projectSourceUrl(project: EnrichedProject): string {
  return (project.repo_url || project.meta?.source_url || "").trim();
}

export function projectSourceBadge(project: EnrichedProject): string {
  const kind = (project.meta?.kind || project.kind || "").toLowerCase();
  if (project.meta?.platform_label) return project.meta.platform_label;
  if (kind && KIND_BADGE_LABELS[kind]) return KIND_BADGE_LABELS[kind];
  const url = projectSourceUrl(project);
  if (url) {
    if (/github\.com/i.test(url)) return "GitHub 链接";
    if (/gitee\.com/i.test(url)) return "Gitee 码云";
    if (/gitlab\.com/i.test(url)) return "GitLab 链接";
    if (/gitcode\.com/i.test(url)) return "GitCode 链接";
    if (/linkedin\.com/i.test(url)) return "LinkedIn 经历";
    if (/zhipin\.com/i.test(url)) return "Boss直聘简历";
    if (/liepin\.com/i.test(url)) return "猎聘简历";
    if (/maimai\.cn/i.test(url)) return "脉脉档案";
    if (/lagou\.com/i.test(url)) return "拉勾简历";
    if (/zhaopin\.com/i.test(url)) return "智联招聘";
    if (/51job\.com/i.test(url)) return "前程无忧";
    if (/nowcoder\.com/i.test(url)) return "牛客";
    return "在线链接";
  }
  if (project.meta?.raw_file_persisted === false || kind === "ephemeral_upload") {
    return "文件导入";
  }
  return "项目档案";
}
