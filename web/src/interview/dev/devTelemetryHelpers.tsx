export type DevTab = "harness" | "cognitive" | "traces" | "stability" | "rsi";

export const WINDOW_OPTIONS = [1, 7, 14, 30] as const;

export const DEV_TAB_META: ReadonlyArray<{
  id: DevTab;
  label: string;
  mobileLabel: string;
}> = [
  { id: "harness", label: "Harness 排障", mobileLabel: "Harness" },
  { id: "cognitive", label: "记忆与检索", mobileLabel: "记忆检索" },
  { id: "traces", label: "Trace 现场", mobileLabel: "Trace" },
  { id: "stability", label: "系统与并发", mobileLabel: "稳定并发" },
  { id: "rsi", label: "RSI 进化", mobileLabel: "RSI" },
];

export function fmtMs(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  if (val >= 1000) return `${(Math.round(val / 10) / 100).toFixed(2)}s`;
  return `${Math.round(val)}ms`;
}

export function fmtPct(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  return `${val.toFixed(1)}%`;
}

export function fmtRatioPct(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  return `${(val * 100).toFixed(1)}%`;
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

export function fmtCny(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  if (val === 0) return "¥0.00";
  if (val < 0.01) return `¥${val.toFixed(4)}`;
  return `¥${val.toFixed(2)}`;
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

export function formatSnapshotBlocks(
  blocks: ReadonlyArray<string | Record<string, unknown>> | null | undefined,
  fallback: string,
): string {
  if (!blocks || blocks.length === 0) return fallback;
  const parts = blocks
    .map((item) => {
      if (typeof item === "string") return item.trim();
      if (!item || typeof item !== "object") return "";
      const label = typeof item.label === "string" && item.label.trim() ? item.label.trim() : "";
      const tool = typeof item.tool === "string" && item.tool.trim() ? item.tool.trim() : "";
      const tokens = typeof item.tokens === "number" && Number.isFinite(item.tokens) ? item.tokens : null;
      const saved = typeof item.saved_tokens === "number" && Number.isFinite(item.saved_tokens) ? item.saved_tokens : null;
      const elapsed = typeof item.elapsed_ms === "number" && Number.isFinite(item.elapsed_ms) ? item.elapsed_ms : null;
      const status = typeof item.status === "string" ? item.status.toLowerCase() : "";
      if (tool) {
        const stText = status === "error" || status === "failed" ? "失败" : status === "ok" || status === "success" ? "成功" : "";
        const meta = [stText, elapsed != null ? fmtMs(elapsed) : ""].filter(Boolean).join(" · ");
        return meta ? `${tool} (${meta})` : tool;
      }
      if (label) {
        if (saved != null && saved > 0) return `${label} (省 ${fmtTokens(saved)})`;
        if (tokens != null && tokens > 0) return `${label} (${fmtTokens(tokens)})`;
        return label;
      }
      return "";
    })
    .filter(Boolean);
  return parts.length > 0 ? parts.join(" · ") : fallback;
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
