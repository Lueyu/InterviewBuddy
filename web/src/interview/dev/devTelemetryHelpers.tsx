import type { ExportTemplateId } from "../../api/devTelemetry";

export type DevTab = "overview" | "rsi" | "repro" | "trajectory" | "eval";
export type ReproLayerTab = "all" | "input" | "raw_output" | "validation" | "context";

export const WINDOW_OPTIONS = [1, 7, 14, 30] as const;

export const BATCH_SLICE_OPTIONS = [
  { key: "kpi", label: "性能 KPI (TTFT/P95/KV-Cache)" },
  { key: "trajectory", label: "Agent 轨迹 (ReAct/RAG/HITL)" },
  { key: "feedback", label: "用户显式与隐式反馈" },
  { key: "funnel", label: "出卷质量漏斗" },
  { key: "errors", label: "高频报错与失败字段" },
  { key: "repairs", label: "规范化自动修复" },
  { key: "models", label: "分模型 / Transport 矩阵" },
  { key: "samples", label: "代表性脱敏样本" },
] as const;

export const PROMPT_TEMPLATES: { id: ExportTemplateId; label: string }[] = [
  { id: "optimize_prompt", label: "优化 Prompt" },
  { id: "fix_bug", label: "定位 Bug" },
  { id: "perf_review", label: "性能调优" },
];

export const REPRO_LAYER_OPTIONS = [
  { key: "input", label: "L1 脱敏入参" },
  { key: "raw_output", label: "L2 原始输出 (64KB)" },
  { key: "validation", label: "L3 校验与修复 Diff" },
  { key: "context", label: "L4 阶段/日志上下文" },
] as const;

export const TRANSPORT_LABELS: Record<string, string> = {
  browser_local: "浏览器本地 BYOK",
  edge_daemon: "Edge Daemon WSS",
  self_hosted_db: "自部署库内密钥",
  server_env: "服务端环境兜底",
};

export const FEEDBACK_SOURCE_LABELS: Record<string, string> = {
  global_feedback: "全局反馈",
  exam_ambiguity: "题目歧义",
  chat_dislike: "伴学点踩",
  chat_like: "伴学点赞",
};

export function fmtMs(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  if (val >= 1000) return `${(Math.round(val / 10) / 100).toFixed(2)}s`;
  return `${Math.round(val)}ms`;
}

export function fmtPct(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  return `${val.toFixed(1)}%`;
}

export function fmtNum(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "0";
  return val.toLocaleString("en-US");
}

export function fmtTokens(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "0";
  if (val >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 1000) return `${(val / 1000).toFixed(1)}k`;
  return String(Math.round(val));
}

export function fmtShortTime(iso: string | null | undefined): string {
  if (!iso) return "--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 19);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${mm}-${dd} ${hh}:${mi}`;
}

export function userActionLabel(action: string | null): string | null {
  switch (action) {
    case "cleared":
      return "用户已清空 · 仅后台留存";
    case "retried":
      return "用户已重试替换 · 仅后台留存";
    case "deleted":
      return "用户已删除 · 仅后台留存";
    default:
      return null;
  }
}

export function outcomeBadgeClass(outcome: string): string {
  if (outcome === "ai_first_pass" || outcome === "ai_repaired_pass" || outcome === "ai_repair_pass") {
    return "is-ok";
  }
  if (outcome === "bank_fallback_pass" || outcome === "overrun") return "is-warn";
  return "is-err";
}

export function feedbackStatusClass(status: string): string {
  const s = status.toUpperCase();
  if (s === "RESOLVED" || s === "PROMOTED") return "is-ok";
  if (s === "DISMISSED") return "";
  if (s === "IN_PROGRESS" || s === "TRIAGED") return "is-cyan";
  return "is-warn";
}

export function triggerBlobDownload(blob: Blob, filename: string): void {
  if (typeof URL === "undefined" || typeof document === "undefined") return;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild?.(a);
  a.click?.();
  a.remove?.();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* Clipboard unavailable in headless test environments */
  }
  return false;
}

export function CalibrationCompassDoodle() {
  return (
    <svg
      className="cp-dev-masthead-doodle"
      width="84"
      height="54"
      viewBox="0 0 84 54"
      fill="none"
      aria-hidden="true"
    >
      <path
        d="M12 42 C 26 18, 58 18, 72 42"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinecap="round"
        strokeDasharray="3 3"
      />
      <circle cx="42" cy="36" r="11" stroke="currentColor" strokeWidth="1.35" />
      <path
        d="M42 14 L42 25 M42 36 L55 24 M34 45 L50 45"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinecap="round"
      />
      <circle cx="42" cy="36" r="2.2" fill="currentColor" />
    </svg>
  );
}
