import type { RsiExperimentItem, RsiExperimentStatus } from "../../api/devTelemetry";

export type RsiTargetDomain =
  | "prompt"
  | "react"
  | "rag"
  | "routing"
  | "workflow"
  | "scoring"
  | "voice"
  | "edge"
  | "bugfix"
  | "feedback";

export interface RsiCreatePayload {
  slug: string;
  tier: "tier1_config" | "tier2_release";
  target_domain: RsiTargetDomain;
  hypothesis: string;
  override_payload?: Record<string, unknown>;
  release_sha?: string;
  baseline_release_sha?: string;
  prev_backup_dir?: string;
}

export const ACTIVE_STATUSES = new Set<RsiExperimentStatus>([
  "DEV_ONLY",
  "CANARY_10",
  "CANARY_30",
  "FULL_100",
  "SOAK",
]);

export const DOMAIN_OPTIONS: { value: RsiTargetDomain; label: string }[] = [
  { value: "prompt", label: "提示词" },
  { value: "rag", label: "检索重排" },
  { value: "react", label: "工具编排" },
  { value: "routing", label: "意图路由" },
  { value: "scoring", label: "考核判分" },
  { value: "voice", label: "语音模拟面" },
  { value: "edge", label: "本地边缘通道" },
  { value: "workflow", label: "业务流" },
  { value: "feedback", label: "用户反馈" },
  { value: "bugfix", label: "缺陷修复" },
];

export function domainLabel(domain: string) {
  return DOMAIN_OPTIONS.find((option) => option.value === domain)?.label ?? "其他";
}

export function nextPromoteStage(exp: RsiExperimentItem): {
  status: RsiExperimentStatus;
  label: string;
} | null {
  if (exp.tier === "tier2_release") {
    if (exp.status === "DRAFT") return { status: "SOAK", label: "开始 24h 观察期" };
    if (exp.status === "SOAK") return { status: "COMPLETED", label: "确认通过并结束" };
    return null;
  }
  switch (exp.status) {
    case "DRAFT":
      return { status: "DEV_ONLY", label: "开启开发者内测" };
    case "DEV_ONLY":
      return { status: "CANARY_10", label: "放量至 10% 灰度" };
    case "CANARY_10":
      return { status: "CANARY_30", label: "放量至 30% 灰度" };
    case "CANARY_30":
      return { status: "FULL_100", label: "全量 100% 发布" };
    case "FULL_100":
      return { status: "COMPLETED", label: "标记实验完成" };
    default:
      return null;
  }
}

export function statusPillClass(status: string): string {
  const s = status.toUpperCase();
  if (s === "COMPLETED" || s === "FULL_100" || s === "KEEP") return "is-ok";
  if (s === "ROLLED_BACK" || s === "FAILED") return "is-err";
  if (s === "DRAFT" || s === "DISCARDED") return "";
  return "is-warn";
}

export function fmtScore(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  return val.toFixed(2);
}

export function fmtPct(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  return `${val.toFixed(1)}%`;
}

export function fmtMs(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  if (val >= 1000) return `${(val / 1000).toFixed(2)}s`;
  return `${Math.round(val)}ms`;
}

export function fmtTokens(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  if (val >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 1000) return `${(val / 1000).toFixed(1)}k`;
  return String(Math.round(val));
}

export function fmtShortTime(iso: string | null | undefined): string {
  if (!iso) return "--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${mm}-${dd} ${hh}:${mi}`;
}
