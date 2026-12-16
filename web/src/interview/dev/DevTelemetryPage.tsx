import { sourceLabel, statusLabel } from "./consoleLabels";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  devTelemetryApi,
  type DiagnosticDetailData,
  type DiagnosticListItem,
  type DiagnosticsAnalyticsData,
  type ExportTemplateId,
  type OpsAlertsData,
  type OpsHealthData,
  type OpsHttpErrorsData,
  type OpsRecentCall,
  type OpsSummaryData,
  type RsiExperimentStatus,
  type RsiLedgerData,
  type RsiOverviewData,
} from "../../api/devTelemetry";
import { evalTelemetryApi, type EvalFeedbackSnapshot } from "../../api/evalTelemetry";
import GenAISpanTree, { type OTelSpanNode } from "../../components/observability/GenAISpanTree";
import { useOptionalInterviewAppearance } from "../appearance";
import { BrandEmblem } from "../kit/BrandEmblem";
import { EvalConsoleTab } from "./EvalConsoleTab";
import { RsiLabTab, type RsiCreatePayload } from "./RsiLabTab";
import { TrajectoryReplayTab } from "./TrajectoryReplayTab";
import "./devTelemetry.css";

type DevTab = "overview" | "rsi" | "repro" | "trajectory" | "eval";
type ReproLayerTab = "all" | "input" | "raw_output" | "validation" | "context";

const WINDOW_OPTIONS = [1, 7, 14, 30] as const;

const BATCH_SLICE_OPTIONS = [
  { key: "kpi", label: "性能 KPI (TTFT/P95/KV-Cache)" },
  { key: "trajectory", label: "Agent 轨迹 (ReAct/RAG/HITL)" },
  { key: "feedback", label: "用户显式与隐式反馈" },
  { key: "funnel", label: "出卷质量漏斗" },
  { key: "errors", label: "高频报错与失败字段" },
  { key: "repairs", label: "规范化自动修复" },
  { key: "models", label: "分模型 / Transport 矩阵" },
  { key: "samples", label: "代表性脱敏样本" },
] as const;

const PROMPT_TEMPLATES: { id: ExportTemplateId; label: string }[] = [
  { id: "optimize_prompt", label: "优化 Prompt" },
  { id: "fix_bug", label: "定位 Bug" },
  { id: "perf_review", label: "性能调优" },
];

const REPRO_LAYER_OPTIONS = [
  { key: "input", label: "L1 脱敏入参" },
  { key: "raw_output", label: "L2 原始输出 (64KB)" },
  { key: "validation", label: "L3 校验与修复 Diff" },
  { key: "context", label: "L4 阶段/日志上下文" },
] as const;

const TRANSPORT_LABELS: Record<string, string> = {
  browser_local: "浏览器本地 BYOK",
  edge_daemon: "Edge Daemon WSS",
  self_hosted_db: "自部署库内密钥",
  server_env: "服务端环境兜底",
};

const FEEDBACK_SOURCE_LABELS: Record<string, string> = {
  global_feedback: "全局反馈",
  exam_ambiguity: "题目歧义",
  chat_dislike: "伴学点踩",
  chat_like: "伴学点赞",
};

function fmtMs(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  if (val >= 1000) return `${(Math.round(val / 10) / 100).toFixed(2)}s`;
  return `${Math.round(val)}ms`;
}

function fmtPct(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  return `${val.toFixed(1)}%`;
}

function fmtNum(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "0";
  return val.toLocaleString("en-US");
}

function fmtTokens(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "0";
  if (val >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 1000) return `${(val / 1000).toFixed(1)}k`;
  return String(Math.round(val));
}

function fmtShortTime(iso: string | null | undefined): string {
  if (!iso) return "--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 19);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${mm}-${dd} ${hh}:${mi}`;
}

function userActionLabel(action: string | null): string | null {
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

function outcomeBadgeClass(outcome: string): string {
  if (outcome === "ai_first_pass" || outcome === "ai_repaired_pass" || outcome === "ai_repair_pass") {
    return "is-ok";
  }
  if (outcome === "bank_fallback_pass" || outcome === "overrun") return "is-warn";
  return "is-err";
}

function feedbackStatusClass(status: string): string {
  const s = status.toUpperCase();
  if (s === "RESOLVED" || s === "PROMOTED") return "is-ok";
  if (s === "DISMISSED") return "";
  if (s === "IN_PROGRESS" || s === "TRIAGED") return "is-cyan";
  return "is-warn";
}

function triggerBlobDownload(blob: Blob, filename: string): void {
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

async function copyText(text: string): Promise<boolean> {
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

function CalibrationCompassDoodle() {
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

export default function DevTelemetryPage() {
  const appearance = useOptionalInterviewAppearance();
  const [localDark, setLocalDark] = useState<boolean>(() => {
    if (typeof document !== "undefined") {
      return document.documentElement?.dataset?.theme === "dark";
    }
    return false;
  });
  const isDark = appearance ? appearance.dark : localDark;

  const toggleDevTheme = useCallback(() => {
    const nextDark = !isDark;
    setLocalDark(nextDark);
    if (appearance?.setPreference) {
      appearance.setPreference(nextDark ? "dark" : "light");
    }
  }, [appearance, isDark]);

  const [tab, setTab] = useState<DevTab>("overview");
  const [days, setDays] = useState<number>(14);
  const [modelFilter, setModelFilter] = useState<string>("all");

  // Overview & Health data
  const [summary, setSummary] = useState<OpsSummaryData | null>(null);
  const [analytics, setAnalytics] = useState<DiagnosticsAnalyticsData | null>(null);
  const [health, setHealth] = useState<OpsHealthData | null>(null);
  const [httpErrors, setHttpErrors] = useState<OpsHttpErrorsData | null>(null);
  const [alerts, setAlerts] = useState<OpsAlertsData | null>(null);
  const [recentCalls, setRecentCalls] = useState<OpsRecentCall[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  // Inline OTel Span Drawer for clicked recent call
  const [activeTraceId, setActiveTraceId] = useState<string | null>(null);
  const [traceLoading, setTraceLoading] = useState<boolean>(false);
  const [traceDetail, setTraceDetail] = useState<{
    shortCode?: string;
    otelTraceId?: string | null;
    durationMs?: number | null;
    spans: OTelSpanNode[];
  } | null>(null);
  const [subTabRefreshNonce, setSubTabRefreshNonce] = useState<number>(0);

  // Lazy RSI tab state
  const [rsiOverview, setRsiOverview] = useState<RsiOverviewData | null>(null);
  const [rsiLedger, setRsiLedger] = useState<RsiLedgerData | null>(null);
  const [rsiLoading, setRsiLoading] = useState<boolean>(false);

  // Eval badge count (updated when Eval tab mounts)
  const [evalBadgeCount, setEvalBadgeCount] = useState<number>(0);

  // Batch Agent Export Workbench state
  const [selectedSlices, setSelectedSlices] = useState<string[]>(() =>
    BATCH_SLICE_OPTIONS.map((o) => o.key),
  );
  const [exportTemplate, setExportTemplate] = useState<ExportTemplateId>("optimize_prompt");
  const [batchPreview, setBatchPreview] = useState<string | null>(null);
  const [exportBusy, setExportBusy] = useState<boolean>(false);

  // Diagnostics & User Feedback Triage tab state
  const [diagCategory, setDiagCategory] = useState<string>("all");
  const [diagOutcome, setDiagOutcome] = useState<string>("all");
  const [diagSearch, setDiagSearch] = useState<string>("");
  const [diagList, setDiagList] = useState<DiagnosticListItem[]>([]);
  const [diagTotal, setDiagTotal] = useState<number>(0);
  const [selectedDiagId, setSelectedDiagId] = useState<number | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<DiagnosticDetailData | null>(null);
  const [detailLoading, setDetailLoading] = useState<boolean>(false);
  const [activeLayerTab, setActiveLayerTab] = useState<ReproLayerTab>("validation");

  const [feedbackStatusFilter, setFeedbackStatusFilter] = useState<string>("all");
  const [feedbackRows, setFeedbackRows] = useState<EvalFeedbackSnapshot[]>([]);
  const [feedbackRevision, refreshFeedback] = useReducer((n: number) => n + 1, 0);
  const [feedbackState, setFeedbackState] = useState<"loading" | "ready" | "failed">("loading");
  const [busyFeedbackIds, setBusyFeedbackIds] = useState<Set<number>>(new Set());
  const feedbackItems = useMemo(
    () => feedbackRows.filter((item) => feedbackStatusFilter === "all" || item.status === feedbackStatusFilter),
    [feedbackRows, feedbackStatusFilter],
  );

  // Single-incident Agent Repro Bundle Builder state
  const [exportLayers, setExportLayers] = useState<string[]>(() =>
    REPRO_LAYER_OPTIONS.map((o) => o.key),
  );
  const [includeSimilar, setIncludeSimilar] = useState<boolean>(true);
  const [includePrompt, setIncludePrompt] = useState<boolean>(true);
  const [singlePreview, setSinglePreview] = useState<string | null>(null);

  const [toast, setToast] = useState<string | null>(null);

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    setTimeout(() => {
      setToast((cur) => (cur === msg ? null : cur));
    }, 2600);
  }, []);

  const [modelOptions, setModelOptions] = useState<string[]>([]);
  const overviewRequest = useRef<AbortController | null>(null);
  // 1. Overview & Health loader (runs on Overview tab or window/model change)
  const loadOverview = useCallback(async () => {
    overviewRequest.current?.abort();
    const controller = new AbortController();
    overviewRequest.current = controller;
    const { signal } = controller;
    const scope = { days, model: modelFilter === "all" ? undefined : modelFilter };
    setLoading(true);
    setLoadError(null);
    try {
      const [sumRes, anaRes, healthRes, errRes, alertRes, recentRes] = await Promise.all([
        devTelemetryApi.summary(days, signal, scope.model),
        devTelemetryApi.analytics(scope, signal),
        devTelemetryApi.health(signal),
        devTelemetryApi.httpErrors(signal),
        devTelemetryApi.alerts(signal),
        devTelemetryApi.recentCalls(40, signal, scope),
      ]);
      if (signal.aborted) return;
      if (sumRes.agent?.unavailable) throw new Error("暂时无法读取模型调用统计，请刷新重试。");
      if (!scope.model) {
        setModelOptions([
          ...(anaRes?.available_models ?? []),
          ...(sumRes.agent?.by_model ?? []).map((row) => row.model),
        ]);
      }
      setSummary(sumRes);
      setAnalytics(anaRes);
      setHealth(healthRes);
      setHttpErrors(errRes);
      setAlerts(alertRes);
      setRecentCalls(recentRes.items ?? []);
    } catch (err) {
      if (signal.aborted) return;
      setLoadError(err instanceof Error ? err.message : "加载开发者遥测失败，请确认管理员会话状态。");
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, [days, modelFilter]);

  useEffect(() => {
    if (tab === "overview") {
      void loadOverview();
      return () => overviewRequest.current?.abort();
    }
    setLoading(false);
    setLoadError(null);
  }, [tab, loadOverview]);

  // 2. Lazy RSI Flywheel loader
  const loadRsi = useCallback(async () => {
    setRsiLoading(true);
    try {
      const [ov, lg] = await Promise.all([
        devTelemetryApi.rsiOverview(days),
        devTelemetryApi.rsiLedger(30).catch(() => null),
      ]);
      setRsiOverview(ov);
      if (lg) setRsiLedger(lg);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载 RSI 闭环数据失败");
    } finally {
      setRsiLoading(false);
    }
  }, [days, showToast]);

  useEffect(() => {
    if (tab === "rsi") {
      void loadRsi();
    }
  }, [tab, loadRsi]);

  // 3. Lazy Diagnostics + User Feedback Triage loader
  const loadDiagnostics = useCallback(async () => {
    try {
      const res = await devTelemetryApi.listDiagnostics({
        days,
        category: diagCategory === "all" ? undefined : diagCategory,
        outcome: diagOutcome === "all" ? undefined : diagOutcome,
        model: modelFilter === "all" ? undefined : modelFilter,
        search: diagSearch.trim() || undefined,
        limit: 80,
      });
      setDiagList(res.items ?? []);
      setDiagTotal(res.total ?? 0);
      setSelectedDiagId((cur) => {
        if (cur && res.items?.some((it) => it.id === cur)) return cur;
        return res.items?.[0]?.id ?? null;
      });
    } catch {
      /* non-fatal */
    }
  }, [days, diagCategory, diagOutcome, modelFilter, diagSearch]);

  useEffect(() => {
    if (tab === "repro") void loadDiagnostics();
  }, [tab, loadDiagnostics]);

  useEffect(() => {
    if (tab !== "repro") return;
    const controller = new AbortController();
    const { signal } = controller;
    setFeedbackState("loading");
    void evalTelemetryApi
      .listFeedbackSnapshots({ status: feedbackStatusFilter, limit: 40 }, signal)
      .then((res) => {
        if (signal.aborted) return;
        setFeedbackRows(res.items ?? []);
        setFeedbackState("ready");
      })
      .catch(() => {
        if (signal.aborted) return;
        setFeedbackRows([]);
        setFeedbackState("failed");
      });
    return () => controller.abort();
  }, [tab, feedbackStatusFilter, feedbackRevision]);

  // Load selected diagnostic detail
  useEffect(() => {
    if (tab !== "repro" || !selectedDiagId) {
      setSelectedDetail(null);
      return;
    }
    let active = true;
    setDetailLoading(true);
    setSinglePreview(null);
    void devTelemetryApi
      .getDiagnosticDetail(selectedDiagId)
      .then((res) => {
        if (active) setSelectedDetail(res);
      })
      .catch(() => {
        if (active) setSelectedDetail(null);
      })
      .finally(() => {
        if (active) setDetailLoading(false);
      });
    return () => {
      active = false;
    };
  }, [tab, selectedDiagId]);

  // Open inline OTel Span Tree for a recent call
  const handleInspectCallTrace = useCallback(
    async (traceRef: string) => {
      if (activeTraceId === traceRef) {
        setActiveTraceId(null);
        setTraceDetail(null);
        return;
      }
      setActiveTraceId(traceRef);
      setTraceLoading(true);
      try {
        const res = await devTelemetryApi.getTraceDetail(traceRef);
        setTraceDetail({
          shortCode: res.short_code,
          otelTraceId: res.otel_trace_id,
          durationMs: res.duration_ms,
          spans: (res.spans ?? []) as OTelSpanNode[],
        });
      } catch (err) {
        setTraceDetail(null);
        showToast(err instanceof Error ? err.message : "加载 OTel 追踪树失败");
      } finally {
        setTraceLoading(false);
      }
    },
    [activeTraceId, showToast],
  );

  // RSI Experiment mutations
  const handleRsiTransition = useCallback(
    async (expId: number, targetStatus: RsiExperimentStatus, reason?: string) => {
      try {
        await devTelemetryApi.transitionRsiExperiment(expId, {
          target_status: targetStatus,
          reason,
        });
        showToast(`实验状态已更新为${statusLabel(targetStatus)}`);
        await loadRsi();
      } catch (err) {
        showToast(err instanceof Error ? err.message : "实验状态流转失败");
      }
    },
    [loadRsi, showToast],
  );

  const handleRsiCreate = useCallback(
    async (payload: RsiCreatePayload) => {
      await devTelemetryApi.createRsiExperiment(payload);
      showToast(`已创建实验草稿：${payload.slug}`);
      await loadRsi();
    },
    [loadRsi, showToast],
  );

  const handleCopyRsiPullCommand = useCallback(async () => {
    const cmd = `python scripts/rsi/rsi_cli.py pull --days ${days}`;
    const ok = await copyText(cmd);
    showToast(ok ? "已复制 rsi_cli pull 命令" : cmd);
  }, [days, showToast]);

  // Feedback triage mutations
  const handleResolveFeedback = useCallback(
    async (snapshotId: number, nextStatus: "RESOLVED" | "DISMISSED") => {
      setBusyFeedbackIds((ids) => new Set(ids).add(snapshotId));
      try {
        const updated = await evalTelemetryApi.patchFeedbackSnapshot(snapshotId, {
          status: nextStatus,
          resolved_note:
            nextStatus === "RESOLVED"
              ? "Marked resolved from Developer Console"
              : "Dismissed from Developer Console",
        });
        setFeedbackRows((prev) =>
          prev.map((item) => (item.id === snapshotId ? { ...item, ...updated } : item)),
        );
        refreshFeedback();
        showToast(nextStatus === "RESOLVED" ? "已标记处理" : "已忽略");
      } catch (err) {
        showToast(err instanceof Error ? err.message : "更新反馈状态失败");
      } finally {
        setBusyFeedbackIds((ids) => {
          const remaining = new Set(ids);
          remaining.delete(snapshotId);
          return remaining;
        });
      }
    },
    [showToast],
  );

  // Batch & Single Agent Export handlers
  const toggleSlice = (key: string) => {
    setSelectedSlices((prev) =>
      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key],
    );
  };

  const toggleLayer = (key: string) => {
    setExportLayers((prev) =>
      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key],
    );
  };

  const handleCopyBatchMd = async () => {
    setExportBusy(true);
    try {
      const text = await devTelemetryApi.exportBundleText({
        format: "markdown",
        days,
        include: selectedSlices.join(","),
        template: exportTemplate,
        model: modelFilter === "all" ? undefined : modelFilter,
      });
      setBatchPreview(text);
      const ok = await copyText(text);
      showToast(ok ? "已复制批量 Agent 诊断 Prompt (Markdown)" : "已生成 Markdown 预览");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "导出失败");
    } finally {
      setExportBusy(false);
    }
  };

  const handleDownloadBatchJson = async () => {
    setExportBusy(true);
    try {
      const blob = await devTelemetryApi.exportBundleBlob({
        format: "json",
        days,
        include: selectedSlices.join(","),
        template: exportTemplate,
        model: modelFilter === "all" ? undefined : modelFilter,
      });
      triggerBlobDownload(blob, `interviewbuddy-telemetry-${days}d.json`);
      showToast("已下载结构化遥测 JSON");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "下载 JSON 失败");
    } finally {
      setExportBusy(false);
    }
  };

  const handleCopySingleExport = async (format: "markdown" | "pytest") => {
    if (!selectedDiagId) return;
    setExportBusy(true);
    try {
      const text = await devTelemetryApi.exportSingleText(selectedDiagId, {
        format,
        layers: exportLayers.join(","),
        include_similar: includeSimilar,
        include_prompt: includePrompt,
      });
      setSinglePreview(text);
      const ok = await copyText(text);
      showToast(
        ok
          ? format === "pytest"
            ? "已复制 Pytest 复现骨架"
            : "已复制诊断复现包"
          : "已生成复现预览",
      );
    } catch (err) {
      showToast(err instanceof Error ? err.message : "单条导出失败");
    } finally {
      setExportBusy(false);
    }
  };

  const handleDownloadSingleJson = async () => {
    if (!selectedDiagId) return;
    setExportBusy(true);
    try {
      const blob = await devTelemetryApi.exportSingleBlob(selectedDiagId, {
        format: "json",
        layers: exportLayers.join(","),
        include_similar: includeSimilar,
        include_prompt: includePrompt,
      });
      triggerBlobDownload(blob, `diagnostic-${selectedDiagId}-repro.json`);
      showToast("已下载诊断 JSON");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "下载失败");
    } finally {
      setExportBusy(false);
    }
  };

  // Normalized Business Active Users (FIX BUG-1: support both `users.{active_1d,...}` and legacy `active_users.{dau,...}`)
  const activeUsers = useMemo(() => {
    const u = summary?.business?.users;
    const legacy = summary?.business?.active_users;
    return {
      dau: u?.active_1d ?? legacy?.dau ?? 0,
      wau: u?.active_7d ?? legacy?.wau ?? 0,
      mau: u?.active_30d ?? legacy?.mau ?? 0,
      total: u?.total ?? 0,
    };
  }, [summary]);

  // Normalized HTTP Error Total (FIX BUG-2)
  const httpErrorTotal = useMemo(() => {
    if (!httpErrors) return 0;
    if (typeof httpErrors.total === "number") return httpErrors.total;
    if (httpErrors.by_status && typeof httpErrors.by_status === "object") {
      return Object.values(httpErrors.by_status).reduce(
        (acc, v) => acc + (typeof v === "number" ? v : 0),
        0,
      );
    }
    return 0;
  }, [httpErrors]);

  const availableModels = useMemo(() => {
    const set = new Set<string>(modelOptions);
    if (modelFilter !== "all") set.add(modelFilter);
    for (const m of analytics?.available_models ?? []) set.add(m);
    for (const row of summary?.agent?.by_model ?? []) set.add(row.model);
    return Array.from(set).sort();
  }, [analytics, summary, modelOptions, modelFilter]);

  const newFeedbackCount = useMemo(
    () => feedbackItems.filter((f) => f.status === "NEW").length,
    [feedbackItems],
  );

  const funnel = analytics?.exam_funnel;
  const funnelTotal = Math.max(1, funnel?.total ?? 0);
  const edgeFleet = health?.edge_fleet;
  const rsiJudgeHealth = health?.rsi_judge;

  return (
    <div
      className="cp-dev-shell"
      data-testid="dev-telemetry-page"
      data-dev-theme={isDark ? "dark" : "light"}
    >
      {/* 52px Editorial Topbar */}
      <header className="cp-dev-topbar">
        <div className="cp-dev-topbar-left">
          <Link to="/chat" className="cp-dev-back-link" data-testid="dev-back-to-workbench">
            ← 工作台
          </Link>
          <div className="cp-dev-brand">
            <BrandEmblem size={22} />
            <h1 className="cp-dev-brand-title">开发者控制台</h1>
          </div>
          <span className="cp-dev-owner-badge">管理员</span>
        </div>

        <div className="cp-dev-topbar-right">
          {tab !== "trajectory" && (
            <div className="cp-dev-window-group" role="group" aria-label="统计窗口">
              {WINDOW_OPTIONS.map((w) => (
                <button
                  key={w}
                  type="button"
                  className={`cp-dev-window-btn cp-dev-tabular${days === w ? " is-active" : ""}`}
                  onClick={() => setDays(w)}
                >
                  {w === 1 ? "24h" : `${w}d`}
                </button>
              ))}
            </div>
          )}

          {(tab === "overview" || tab === "repro") && availableModels.length > 0 && (
            <select
              className="cp-dev-select"
              aria-label="按模型筛选"
              title={modelFilter === "all" ? "全部模型" : modelFilter}
              value={modelFilter}
              onChange={(e) => setModelFilter(e.target.value)}
            >
              <option value="all">全部模型</option>
              {availableModels.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          )}

          <button
            type="button"
            className="cp-dev-btn"
            disabled={loading || rsiLoading}
            onClick={() => {
              if (tab === "overview") void loadOverview();
              else if (tab === "rsi") void loadRsi();
              else if (tab === "repro") {
                void loadDiagnostics();
                refreshFeedback();
              } else {
                setSubTabRefreshNonce((n) => n + 1);
              }
            }}
          >
            {loading || rsiLoading ? "刷新中…" : "刷新"}
          </button>

          <button
            type="button"
            className="cp-dev-btn"
            data-testid="dev-theme-toggle"
            aria-label={isDark ? "切换日间宣纸主题" : "切换夜间松烟主题"}
            onClick={toggleDevTheme}
          >
            {isDark ? "日间" : "夜间"}
          </button>
        </div>
      </header>

      <main className="cp-dev-body">
        {/* Editorial Masthead */}
        <section className="cp-dev-masthead">
          <div className="cp-dev-masthead-copy">
            <h2>运行指标与质量分析</h2>
            <p>
              <span className="cp-dev-wide-label">自带密钥的调用量与延迟在此统计，</span>费用以模型服务商账单为准。
            </p>
          </div>
          <CalibrationCompassDoodle />
        </section>

        {/* Primary 5-Tab Navigation */}
        <nav className="cp-dev-tabs cp-dev-nav-tabs" role="tablist" aria-label="开发者控制台视图">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "overview"}
            className={`cp-dev-tab${tab === "overview" ? " is-active" : ""}`}
            data-testid="dev-tab-overview"
            onClick={() => setTab("overview")}
          >
            <span className="cp-dev-wide-label">总览与健康</span>
            <span className="cp-dev-compact-label">总览</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "rsi"}
            className={`cp-dev-tab${tab === "rsi" ? " is-active" : ""}`}
            data-testid="dev-tab-rsi"
            onClick={() => setTab("rsi")}
          >
            <span className="cp-dev-wide-label">RSI 自进化闭环</span>
            <span className="cp-dev-compact-label">实验</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "repro"}
            className={`cp-dev-tab${tab === "repro" ? " is-active" : ""}`}
            data-testid="dev-tab-repro"
            onClick={() => setTab("repro")}
          >
            <span className="cp-dev-wide-label">诊断与反馈</span>
            <span className="cp-dev-compact-label">诊断</span>
            {newFeedbackCount > 0 && (
              <span className="cp-dev-tab-badge cp-dev-tabular">{newFeedbackCount}</span>
            )}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "trajectory"}
            className={`cp-dev-tab${tab === "trajectory" ? " is-active" : ""}`}
            data-testid="dev-tab-trajectory"
            onClick={() => setTab("trajectory")}
          >
            <span className="cp-dev-wide-label">轨迹回放</span>
            <span className="cp-dev-compact-label">回放</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "eval"}
            className={`cp-dev-tab${tab === "eval" ? " is-active" : ""}`}
            data-testid="dev-tab-eval"
            onClick={() => setTab("eval")}
          >
            <span className="cp-dev-wide-label">自动化评测</span>
            <span className="cp-dev-compact-label">评测</span>
            {evalBadgeCount > 0 && (
              <span className="cp-dev-tab-badge cp-dev-tabular">{evalBadgeCount}</span>
            )}
          </button>
        </nav>

        {loadError && (
          <div className="cp-dev-error-banner" role="alert">
            {loadError}
          </div>
        )}

        {/* ==================== TAB 1: OVERVIEW & HEALTH ==================== */}
        {tab === "overview" && loading && <p role="status">正在读取运行指标…</p>}
        {tab === "overview" && !loading && !loadError && summary && (
          <div className="cp-dev-split-overview" data-testid="dev-view-overview">
            <div className="cp-dev-main-col">
              {/* Real-Time System Health, Edge WSS Fleet & RSI Judge Strip */}
              <section className="cp-dev-health-strip" data-testid="dev-health-fleet-strip">
                <div className="cp-dev-health-pills">
                  <span className={`cp-dev-status-pill ${health?.database ? "is-ok" : "is-err"}`}>
                    <span className="cp-dev-dot" />
                    DB {health?.database == null ? "未知" : health.database ? "正常" : "异常"}
                  </span>
                  <span
                    className={`cp-dev-status-pill ${
                      health?.llm?.configured ? "is-ok" : "is-cyan"
                    }`}
                  >
                    <span className="cp-dev-dot" />
                    {health?.llm?.byok_mode === "local_only"
                      ? health?.llm?.configured
                        ? `本地 BYOK (${health.llm.model || "服务端兜底就绪"})`
                        : "浏览器提供模型配置"
                      : health?.llm?.configured
                        ? `LLM ${health.llm.model || "已配置"}`
                        : "LLM 未配置"}
                  </span>
                  <span className={`cp-dev-status-pill ${health?.worker?.alive ? "is-ok" : "is-warn"}`}>
                    <span className="cp-dev-dot" />
                    Worker{" "}
                    {health?.worker?.alive
                      ? `在线 (${health.worker.age_seconds ?? 0}s)`
                      : "未检出心跳"}
                  </span>
                  <span
                    className={`cp-dev-status-pill ${
                      (edgeFleet?.online_devices ?? 0) > 0 ? "is-ok" : ""
                    }`}
                    data-testid="dev-edge-fleet-pill"
                  >
                    <span className="cp-dev-dot" />
                    Edge WSS {edgeFleet?.online_devices ?? 0} 台在线
                    {(edgeFleet?.total_local_models ?? 0) > 0
                      ? ` · ${edgeFleet!.total_local_models} 本地模型`
                      : ""}
                    {edgeFleet?.avg_rtt_ms != null ? ` · ${edgeFleet.avg_rtt_ms}ms` : ""}
                  </span>
                  <span
                    className={`cp-dev-status-pill ${
                      rsiJudgeHealth?.tripped
                        ? "is-err"
                        : rsiJudgeHealth?.configured
                          ? "is-ok"
                          : "is-warn"
                    }`}
                  >
                    <span className="cp-dev-dot" />
                    RSI Judge{" "}
                    {rsiJudgeHealth?.tripped
                      ? "已熔断"
                      : rsiJudgeHealth?.configured
                        ? `就绪 (${rsiJudgeHealth.source})`
                        : "待配置 Key"}
                  </span>
                </div>
                <span
                  className={`cp-dev-status-pill ${
                    alerts?.health === "HEALTHY" || alerts?.health === "OK"
                      ? "is-ok"
                      : alerts?.health === "CRITICAL"
                        ? "is-err"
                        : "is-warn"
                  }`}
                >
                  告警 {({ OK: "正常", WARNING: "有警告", WARN: "有警告", CRITICAL: "严重" } as Record<string, string>)[alerts?.health || ""] ?? "暂无数据"}
                </span>
              </section>

              {/* Core 6 KPIs (Zero CNY, Fixed DAU/WAU/MAU & HTTP Error Total) */}
              <div className="cp-dev-kpi-grid cp-dev-overview-metrics">
                <article className="cp-dev-kpi-card" data-testid="kpi-ttft">
                  <span className="cp-dev-kpi-label">流式首个输出 P95</span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtMs(summary?.agent?.ttft_ms?.p95)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    <span>P50 {fmtMs(summary.agent.ttft_ms?.p50)}</span>{" "}
                    <span>流式 {fmtPct(summary.agent.stream_share)}</span>
                    {summary.agent.ttft_ms?.count != null && <span>有效样本 {summary.agent.ttft_ms.count} 次</span>}
                  </span>
                </article>

                <article className="cp-dev-kpi-card" data-testid="kpi-latency">
                  <span className="cp-dev-kpi-label">总耗时 P95</span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtMs(summary?.agent?.latency_ms?.p95)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    <span>均值 {fmtMs(summary?.agent?.latency_ms?.avg)}</span>{" "}
                    <span>P99 {fmtMs(summary?.agent?.latency_ms?.p99)}</span>
                  </span>
                </article>

                <article className="cp-dev-kpi-card" data-testid="kpi-ok-rate">
                  <span className="cp-dev-kpi-label">调用成功率</span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtPct(summary?.agent?.ok_rate)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    <span>{summary.agent.truncated ? "最近" : "总调用"} {fmtNum(summary.agent.calls)}</span>{" "}
                    <span>进程 HTTP 错 {fmtNum(httpErrorTotal)}</span>
                  </span>
                </article>

                <article className="cp-dev-kpi-card" data-testid="kpi-first-pass">
                  <span className="cp-dev-kpi-label">出卷首轮通过率</span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtPct(funnel?.first_pass_rate)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    <span>有效成功率 {fmtPct(funnel?.effective_success_rate)}</span>{" "}
                    <span>总计 {fmtNum(funnel?.total)} 次</span>
                  </span>
                </article>

                <article className="cp-dev-kpi-card" data-testid="kpi-bank-backfill">
                  <span className="cp-dev-kpi-label">题库兜底占比</span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtPct(funnel?.bank_fallback_rate)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    <span>AI 题 {fmtNum(funnel?.total_ai_questions)}</span>{" "}
                    <span>兜底题 {fmtNum(funnel?.total_bank_questions)}</span>
                  </span>
                </article>

                <article className="cp-dev-kpi-card" data-testid="kpi-tokens-cost">
                  <span className="cp-dev-kpi-label">调用总词元</span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtTokens(summary?.agent?.tokens?.total)} tok
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    <span>DAU {activeUsers.dau}</span> <span>WAU {activeUsers.wau}</span> <span>MAU {activeUsers.mau}</span>
                    <span>输入缓存命中{" "}
                    {summary?.agent?.cache_hit_rate != null
                      ? `${(summary.agent.cache_hit_rate * 100).toFixed(1)}%`
                      : "--"}</span>
                  </span>
                </article>
              </div>

              {/* Local Transport & Model Matrix (Zero CNY) */}
              <section className="cp-dev-card" data-testid="dev-transport-model-card">
                <div className="cp-dev-card-head">
                  <div>
                    <h3>各通道和模型表现</h3>
                    <span className="cp-dev-card-sub">
                      耗时覆盖全部调用。TTFT 只统计流式首段正文或工具调用。缓存命中率按输入词元加权。
                    </span>
                  </div>
                </div>

                {(summary?.agent?.by_transport?.length ?? 0) > 0 && (
                  <div className="cp-dev-pill-row" data-testid="dev-transport-pills">
                    {summary!.agent.by_transport!.map((tr) => (
                      <span key={tr.transport} className="cp-dev-tag-chip cp-dev-tabular">
                        <strong>{TRANSPORT_LABELS[tr.transport] || tr.transport}</strong> ·{" "}
                        {tr.calls} 次 · 成功 {fmtPct(tr.ok_rate)} · TTFT P95 {fmtMs(tr.p95_ttft_ms)} ·{" "}
                        {fmtTokens(tr.tokens)} tok
                      </span>
                    ))}
                  </div>
                )}

                {(summary?.agent?.by_model?.length ?? 0) === 0 ? (
                  <p className="cp-dev-empty">当前窗口内暂无模型调用统计。</p>
                ) : (
                  <div className="cp-dev-table-wrap">
                    <table className="cp-dev-table">
                      <thead>
                        <tr>
                          <th>模型</th>
                          <th>主通道</th>
                          <th>调用 / 失败</th>
                          <th>均值耗时</th>
                          <th>P95 TTFT</th>
                          <th>单次 Token</th>
                          <th>缓存命中</th>
                        </tr>
                      </thead>
                      <tbody>
                        {summary!.agent.by_model.map((row) => (
                          <tr key={row.model}>
                            <td className="cp-dev-mono">{row.model}</td>
                            <td>
                              <span className="cp-dev-tag-chip">
                                {TRANSPORT_LABELS[row.primary_transport || ""] ||
                                  row.primary_transport ||
                                  "server_env"}
                              </span>
                            </td>
                            <td className="cp-dev-tabular">
                              {row.calls} /{" "}
                              <span style={{ color: row.errors > 0 ? "var(--dev-err)" : undefined }}>
                                {row.errors}
                              </span>
                            </td>
                            <td className="cp-dev-tabular">{fmtMs(row.avg_ms)}</td>
                            <td className="cp-dev-tabular">{fmtMs(row.p95_ttft_ms)}</td>
                            <td className="cp-dev-tabular">
                              {fmtTokens(row.avg_tokens ?? (row.calls ? row.tokens / row.calls : 0))}
                            </td>
                            <td className="cp-dev-tabular">
                              {row.cache_hit_rate != null
                                ? `${(row.cache_hit_rate * 100).toFixed(1)}%`
                                : "--"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              {/* Exam Funnel + Agent Trajectory & Feedback Summary */}
              <div className="cp-dev-two-col">
                <section className="cp-dev-card">
                  <div className="cp-dev-card-head">
                    <div>
                      <h3>出卷质量漏斗</h3>
                      <span className="cp-dev-card-sub">
                        首轮通过 / 规范化自愈 / 题库兜底 / 失败分布
                      </span>
                    </div>
                  </div>
                  <div className="cp-dev-funnel-bar" aria-label="出卷漏斗比例">
                    <div
                      className="cp-dev-funnel-seg is-first"
                      style={{ width: `${((funnel?.ai_first_pass ?? 0) / funnelTotal) * 100}%` }}
                    />
                    <div
                      className="cp-dev-funnel-seg is-repair"
                      style={{ width: `${((funnel?.ai_repair_pass ?? 0) / funnelTotal) * 100}%` }}
                    />
                    <div
                      className="cp-dev-funnel-seg is-bank"
                      style={{
                        width: `${((funnel?.bank_fallback_pass ?? 0) / funnelTotal) * 100}%`,
                      }}
                    />
                    <div
                      className="cp-dev-funnel-seg is-fail"
                      style={{ width: `${((funnel?.failed ?? 0) / funnelTotal) * 100}%` }}
                    />
                  </div>
                  <div className="cp-dev-legend-row cp-dev-tabular">
                    <span>首轮通过 {funnel?.ai_first_pass ?? 0}</span>
                    <span>自愈通过 {funnel?.ai_repair_pass ?? 0}</span>
                    <span>题库兜底 {funnel?.bank_fallback_pass ?? 0}</span>
                    <span>失败 {funnel?.failed ?? 0}</span>
                  </div>
                  {(analytics?.top_error_codes?.length ?? 0) > 0 && (
                    <div className="cp-dev-pill-row">
                      {analytics!.top_error_codes.slice(0, 5).map((ec) => (
                        <span key={ec.code} className="cp-dev-tag-chip cp-dev-mono">
                          {ec.code} × {ec.count}
                        </span>
                      ))}
                    </div>
                  )}
                </section>

                <section className="cp-dev-card" data-testid="agent-trajectory-feedback-card">
                  <div className="cp-dev-card-head">
                    <div>
                      <h3>Agent 轨迹与反馈健康</h3>
                      <span className="cp-dev-card-sub">
                        RAG 召回 · ReAct 轮次 · HITL 审批 · 用户显式反馈
                      </span>
                    </div>
                  </div>
                  <div className="cp-dev-pill-row cp-dev-tabular">
                    <span className="cp-dev-tag-chip">
                      RAG 调用 {summary?.trajectory?.rag?.calls ?? 0} · 空召回{" "}
                      {fmtPct(summary?.trajectory?.rag?.empty_rate)}
                    </span>
                    <span className="cp-dev-tag-chip">
                      ReAct 轮次均 {summary?.trajectory?.react?.avg_rounds?.toFixed(1) ?? "--"} ·
                      超限 {fmtPct(summary?.trajectory?.react?.budget_hit_rate)}
                    </span>
                    <span className="cp-dev-tag-chip">
                      自愈 {summary?.trajectory?.self_heal_count ?? 0} 次 · 压缩{" "}
                      {summary?.trajectory?.compactions ?? 0} 次
                    </span>
                    <span className="cp-dev-tag-chip">
                      显式好评率 {fmtPct(summary?.feedback?.positive_rate)} (赞{" "}
                      {summary?.feedback?.up ?? 0} / 踩 {summary?.feedback?.down ?? 0})
                    </span>
                  </div>
                  {(alerts?.monitors?.length ?? 0) > 0 && (
                    <div className="cp-dev-pill-row">
                      {alerts!.monitors.map((mon, idx) => {
                        const obs = String(mon.observation || mon.status || "OK").toUpperCase();
                        return (
                          <span
                            key={`${mon.key || mon.name || idx}`}
                            className={`cp-dev-status-pill ${
                              obs === "OK" ? "is-ok" : obs === "UNKNOWN" ? "" : "is-warn"
                            }`}
                          >
                            {mon.name || mon.key}: {obs}
                          </span>
                        );
                      })}
                    </div>
                  )}
                </section>
              </div>

              {/* Recent LLM Calls with Inline GenAISpanTree OTel Drawer */}
              <section className="cp-dev-card" data-testid="dev-recent-calls-card">
                <div className="cp-dev-card-head">
                  <div>
                    <h3>最近调用流（点击带 Trace 行展开 OTel 瀑布树）</h3>
                    <span className="cp-dev-card-sub">
                      覆盖 Chat / Exam / Voice Battle Report / Edge Daemon 调用
                    </span>
                  </div>
                </div>

                {recentCalls.length === 0 ? (
                  <p className="cp-dev-empty">暂无最近调用记录。</p>
                ) : (
                  <div className="cp-dev-table-wrap">
                    <table className="cp-dev-table">
                      <thead>
                        <tr>
                          <th>时间</th>
                          <th>场景</th>
                          <th>模型</th>
                          <th>通道</th>
                          <th>TTFT / 耗时</th>
                          <th>Tokens</th>
                          <th>状态</th>
                        </tr>
                      </thead>
                      <tbody>
                        {recentCalls.slice(0, 20).map((call) => {
                          const traceRef =
                            call.trace_id !== null && call.trace_id !== undefined
                              ? String(call.trace_id).trim()
                              : "";
                          const hasTrace = traceRef.length > 0;
                          const isSelected = hasTrace && activeTraceId === traceRef;
                          return (
                            <tr
                              key={call.id}
                              className={`${hasTrace ? "is-clickable" : ""}${isSelected ? " is-selected" : ""}`}
                              onClick={() => {
                                if (hasTrace) void handleInspectCallTrace(traceRef);
                              }}
                            >
                              <td className="cp-dev-tabular">{fmtShortTime(call.created_at)}</td>
                              <td>{sourceLabel(call.kind)}</td>
                              <td className="cp-dev-mono">{call.model || "--"}</td>
                              <td>
                                <span className="cp-dev-tag-chip">
                                  {TRANSPORT_LABELS[call.transport || ""] ||
                                    call.transport ||
                                    "server_env"}
                                </span>
                              </td>
                              <td className="cp-dev-tabular">
                                {fmtMs(call.ttft_ms)} / {fmtMs(call.duration_ms)}
                              </td>
                              <td className="cp-dev-tabular">{fmtTokens(call.total_tokens)}</td>
                              <td>
                                <span
                                  className={`cp-dev-status-pill ${call.ok ? "is-ok" : "is-err"}`}
                                >
                                  {call.ok ? "OK" : call.error_kind || "ERR"}
                                </span>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}

                {activeTraceId !== null && (
                  <div className="cp-dev-trace-drawer" data-testid="dev-inline-otel-drawer">
                    <div className="cp-dev-card-head">
                      <div>
                        <h3>调用追踪 {traceDetail?.shortCode} · OTel 时间线</h3>
                      </div>
                      <button
                        type="button"
                        className="cp-dev-btn is-sm"
                        onClick={() => {
                          setActiveTraceId(null);
                          setTraceDetail(null);
                        }}
                      >
                        收起追踪树
                      </button>
                    </div>
                    {traceLoading ? (
                      <p className="cp-dev-card-sub">正在加载 OTel Span 明细…</p>
                    ) : traceDetail ? (
                      <GenAISpanTree
                        shortCode={traceDetail.shortCode}
                        otelTraceId={traceDetail.otelTraceId}
                        totalDurationMs={traceDetail.durationMs}
                        spans={traceDetail.spans}
                      />
                    ) : (
                      <p className="cp-dev-empty">未找到该 Trace 的 Span 记录。</p>
                    )}
                  </div>
                )}
              </section>
            </div>

            {/* Right Rail: Zero-LLM Auto-Insights & External Agent Export Workbench */}
            <aside className="cp-dev-export-rail" data-testid="dev-agent-export-workbench">
              <section className="cp-dev-card">
                <div className="cp-dev-card-head">
                  <div>
                    <h3>零模型自动归因 (Auto-Insights)</h3>
                    <span className="cp-dev-card-sub">确定性规则引擎扫描</span>
                  </div>
                </div>
                <div className="cp-dev-insight-list" data-testid="dev-auto-insights">
                  {(analytics?.auto_insights?.length ?? 0) === 0 ? (
                    <p className="cp-dev-empty">当前窗口未检出异常模式。</p>
                  ) : (
                    analytics!.auto_insights.map((ins) => (
                      <article
                        key={ins.id}
                        className={`cp-dev-insight-card is-${ins.severity}`}
                      >
                        <div className="cp-dev-insight-head">
                          <span
                            className={`cp-dev-status-pill ${
                              ins.severity === "critical"
                                ? "is-err"
                                : ins.severity === "warning"
                                  ? "is-warn"
                                  : "is-ok"
                            }`}
                          >
                            {ins.badge}
                          </span>
                          <span className="cp-dev-card-sub cp-dev-tabular">{ins.impact}</span>
                        </div>
                        <h4>{ins.headline}</h4>
                        <p>{ins.detail}</p>
                        <div className="cp-dev-pill-row">
                          <span className="cp-dev-tag-chip cp-dev-mono">{ins.evidence_tag}</span>
                          {ins.filter_hint?.category && (
                            <button
                              type="button"
                              className="cp-dev-btn is-sm"
                              onClick={() => {
                                setDiagCategory(ins.filter_hint.category || "all");
                                setTab("repro");
                              }}
                            >
                              查看样本 →
                            </button>
                          )}
                        </div>
                      </article>
                    ))
                  )}
                </div>
              </section>

              <section className="cp-dev-card">
                <div className="cp-dev-card-head">
                  <div>
                    <h3>外部 Agent 诊断包导出</h3>
                    <span className="cp-dev-card-sub">脱敏切片，直接喂给编码代理</span>
                  </div>
                </div>
                <label className="cp-dev-traj-field">
                  <span>导出模板</span>
                  <select
                    className="cp-dev-select"
                    value={exportTemplate}
                    onChange={(e) => setExportTemplate(e.target.value as ExportTemplateId)}
                  >
                    {PROMPT_TEMPLATES.map((tpl) => (
                      <option key={tpl.id} value={tpl.id}>
                        {tpl.label}
                      </option>
                    ))}
                  </select>
                </label>

                <div className="cp-dev-check-list">
                  {BATCH_SLICE_OPTIONS.map((opt) => (
                    <label key={opt.key} className="cp-dev-check-item">
                      <input
                        type="checkbox"
                        checked={selectedSlices.includes(opt.key)}
                        onChange={() => toggleSlice(opt.key)}
                      />
                      <span>{opt.label}</span>
                    </label>
                  ))}
                </div>

                <div className="cp-dev-action-row">
                  <button
                    type="button"
                    className="cp-dev-btn is-primary"
                    disabled={exportBusy}
                    data-testid="dev-copy-batch-md"
                    onClick={() => void handleCopyBatchMd()}
                  >
                    复制 Markdown Prompt
                  </button>
                  <button
                    type="button"
                    className="cp-dev-btn"
                    disabled={exportBusy}
                    data-testid="dev-download-batch-json"
                    onClick={() => void handleDownloadBatchJson()}
                  >
                    下载 JSON
                  </button>
                </div>

                {batchPreview && (
                  <pre className="cp-dev-pre">{batchPreview.slice(0, 1400)}</pre>
                )}
              </section>
            </aside>
          </div>
        )}

        {/* ==================== TAB 2: RSI FLYWHEEL ==================== */}
        {tab === "rsi" && (
          <RsiLabTab
            overview={rsiOverview}
            ledger={rsiLedger}
            loading={rsiLoading}
            onTransition={handleRsiTransition}
            onCreateExperiment={handleRsiCreate}
            onRefresh={() => void loadRsi()}
            onCopyPullCommand={() => void handleCopyRsiPullCommand()}
          />
        )}

        {/* ==================== TAB 3: DIAGNOSTICS & FEEDBACK TRIAGE ==================== */}
        {tab === "repro" && (
          <div className="cp-dev-main-col" data-testid="dev-view-repro">
            {/* Integrated User Feedback Triage Table */}
            <section className="cp-dev-card" data-testid="dev-feedback-triage">
              <div className="cp-dev-card-head">
                <div>
                  <h3>反馈处理</h3>
                  <span className="cp-dev-card-sub">
                    核对全局反馈、题目歧义和伴学点踩记录。
                  </span>
                </div>
                <div className="cp-dev-filter-bar">
                  <select
                    className="cp-dev-select"
                    aria-label="筛选反馈状态"
                    value={feedbackStatusFilter}
                    onChange={(e) => setFeedbackStatusFilter(e.target.value)}
                  >
                    <option value="all">全部状态</option>
                    <option value="NEW">待处理</option>
                    <option value="RESOLVED">已处理</option>
                    <option value="DISMISSED">已忽略</option>
                  </select>
                  <button
                    type="button"
                    className="cp-dev-btn is-sm"
                    disabled={feedbackState === "loading"}
                    onClick={refreshFeedback}
                  >
                    刷新反馈
                  </button>
                </div>
              </div>

              {feedbackState === "failed" ? (
                <div className="cp-dev-error-banner" role="alert">加载反馈失败，请刷新反馈后重试。</div>
              ) : feedbackItems.length === 0 ? (
                <p className="cp-dev-empty" role="status">
                  {feedbackState === "loading" ? "正在加载反馈…" : "当前筛选条件下暂无用户反馈快照。"}
                </p>
              ) : (
                <div className="cp-dev-table-wrap">
                  <table className="cp-dev-table">
                    <thead>
                      <tr>
                        <th>时间</th>
                        <th>来源</th>
                        <th>路由 / 视口</th>
                        <th>原因 / 备注</th>
                        <th>状态</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {feedbackItems.map((fb) => {
                        const isBusy = busyFeedbackIds.has(fb.id);
                        const isOpen = fb.status !== "RESOLVED" && fb.status !== "DISMISSED";
                        return (
                          <tr key={fb.id} data-testid={`dev-feedback-row-${fb.id}`}>
                            <td className="cp-dev-tabular">{fmtShortTime(fb.created_at)}</td>
                            <td>
                              <span className="cp-dev-tag-chip">
                                {FEEDBACK_SOURCE_LABELS[fb.source_kind] || "其他反馈"}
                              </span>
                            </td>
                            <td className="cp-dev-mono">
                              {fb.route || "--"}
                              {fb.viewport ? ` · ${fb.viewport}` : ""}
                            </td>
                            <td>
                              {fb.reason_tag && (
                                <span className="cp-dev-tag-chip" style={{ marginRight: 6 }}>
                                  {fb.reason_tag}
                                </span>
                              )}
                              <span>{fb.note || "--"}</span>
                            </td>
                            <td>
                              <span className={`cp-dev-status-pill ${feedbackStatusClass(fb.status)}`}>
                                {statusLabel(fb.status)}
                              </span>
                            </td>
                            <td>
                              {isOpen ? (
                                <div className="cp-dev-action-row">
                                  <button
                                    type="button"
                                    className="cp-dev-btn is-sm is-primary"
                                    disabled={isBusy}
                                    data-testid={`dev-feedback-resolve-${fb.id}`}
                                    onClick={() => void handleResolveFeedback(fb.id, "RESOLVED")}
                                  >
                                    标记已处理
                                  </button>
                                  <button
                                    type="button"
                                    className="cp-dev-btn is-sm"
                                    disabled={isBusy}
                                    data-testid={`dev-feedback-dismiss-${fb.id}`}
                                    onClick={() => void handleResolveFeedback(fb.id, "DISMISSED")}
                                  >
                                    忽略
                                  </button>
                                </div>
                              ) : (
                                <span className="cp-dev-card-sub">{fb.resolved_note || "已归档"}</span>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            {/* 4-Layer Repro Filters */}
            <div className="cp-dev-filter-bar">
              <select
                className="cp-dev-select"
                aria-label="按诊断类别筛选"
                value={diagCategory}
                onChange={(e) => setDiagCategory(e.target.value)}
              >
                <option value="all">全部类别 ({diagTotal})</option>
                <option value="exam_generation">{sourceLabel("exam_generation")}</option>
                <option value="exam_scoring">{sourceLabel("exam_scoring")}</option>
                <option value="voice_mock">{sourceLabel("voice_mock")}</option>
                <option value="edge_daemon">{sourceLabel("edge_daemon")}</option>
                <option value="study_chat">{sourceLabel("study_chat")}</option>
                <option value="online_eval">{sourceLabel("online_eval")}</option>
                <option value="api_error">{sourceLabel("api_error")}</option>
                <option value="client_error">{sourceLabel("client_error")}</option>
              </select>
              <select
                className="cp-dev-select"
                aria-label="按结果状态筛选"
                value={diagOutcome}
                onChange={(e) => setDiagOutcome(e.target.value)}
              >
                <option value="all">全部结果</option>
                <option value="failed">{statusLabel("failed")}</option>
                <option value="bank_fallback_pass">{statusLabel("bank_fallback_pass")}</option>
                <option value="ai_repaired_pass">{statusLabel("ai_repaired_pass")}</option>
                <option value="ai_first_pass">{statusLabel("ai_first_pass")}</option>
              </select>
              <input
                type="search"
                className="cp-dev-input"
                placeholder="搜索错误码、关联编号或模型…"
                value={diagSearch}
                onChange={(e) => setDiagSearch(e.target.value)}
              />
            </div>

            {/* 3-Column 4-Layer Repro Workbench */}
            <div className="cp-dev-repro-grid">
              <div className="cp-dev-stream-list" data-testid="dev-diag-stream">
                {diagList.length === 0 ? (
                  <p className="cp-dev-empty">当前筛选条件下无诊断事件。</p>
                ) : (
                  diagList.map((item) => {
                    const disposal = userActionLabel(item.user_action);
                    return (
                      <button
                        key={item.id}
                        type="button"
                        className={`cp-dev-stream-item${selectedDiagId === item.id ? " is-selected" : ""}`}
                        data-testid={`dev-diag-row-${item.id}`}
                        onClick={() => setSelectedDiagId(item.id)}
                      >
                        <div className="cp-dev-stream-head">
                          <span className="cp-dev-stream-code">
                            {sourceLabel(item.category)}
                          </span>
                          <span className={`cp-dev-status-pill ${outcomeBadgeClass(item.outcome)}`}>
                            {statusLabel(item.outcome)}
                          </span>
                        </div>
                        <div className="cp-dev-stream-meta cp-dev-tabular">
                          <span>{item.model || "--"}</span>
                          <span>{fmtMs(item.duration_ms)}</span>
                          <span>{fmtShortTime(item.created_at)}</span>
                        </div>
                        {disposal && (
                          <span className="cp-dev-status-pill is-warn">{disposal}</span>
                        )}
                      </button>
                    );
                  })
                )}
              </div>

              <section className="cp-dev-card" data-testid="dev-repro-inspector">
                {detailLoading ? (
                  <p className="cp-dev-card-sub">正在加载 4 层复现明细…</p>
                ) : !selectedDetail ? (
                  <p className="cp-dev-empty">选择诊断事件查看复现上下文。</p>
                ) : (
                  <>
                    <div className="cp-dev-card-head">
                      <div>
                        <h3>
                          诊断详情 · {sourceLabel(selectedDetail.category)}
                        </h3>
                        <span className="cp-dev-card-sub cp-dev-tabular">
                          {fmtShortTime(selectedDetail.created_at)} · {selectedDetail.model || "--"} · TTFT {fmtMs(selectedDetail.ttft_ms)} ·
                          总耗时 {fmtMs(selectedDetail.duration_ms)} · 近 14 天相似{" "}
                          {selectedDetail.similar_count_14d} 次
                        </span>
                      </div>
                      <span
                        className={`cp-dev-status-pill ${outcomeBadgeClass(selectedDetail.outcome)}`}
                      >
                        {statusLabel(selectedDetail.outcome)}
                      </span>
                    </div>

                    {selectedDetail.error_code && (
                      <p className="cp-dev-card-sub">诊断代码 <code>{selectedDetail.error_code}</code></p>
                    )}
                    {selectedDetail.attribution && (
                      <div className="cp-dev-validation-card">
                        <strong>{selectedDetail.attribution.headline}</strong>
                        <p style={{ margin: 0, color: "var(--dev-ink-secondary)" }}>
                          根因：{selectedDetail.attribution.cause}
                        </p>
                        <p style={{ margin: 0, color: "var(--dev-accent)" }}>
                          建议：{selectedDetail.attribution.suggestion}
                        </p>
                      </div>
                    )}

                    <div className="cp-dev-layer-tabs" role="tablist">
                      {(
                        [
                          ["validation", "L3 校验 Diff"],
                          ["input", "L1 入参"],
                          ["raw_output", "L2 原始输出"],
                          ["context", "L4 上下文"],
                          ["all", "全部 JSON"],
                        ] as const
                      ).map(([k, lbl]) => (
                        <button
                          key={k}
                          type="button"
                          className={`cp-dev-layer-tab${activeLayerTab === k ? " is-active" : ""}`}
                          onClick={() => setActiveLayerTab(k)}
                        >
                          {lbl}
                        </button>
                      ))}
                    </div>

                    <pre className="cp-dev-pre">
                      {JSON.stringify(
                        activeLayerTab === "all"
                          ? selectedDetail.repro_payload
                          : activeLayerTab === "validation"
                            ? selectedDetail.repro_payload?.validation ?? selectedDetail.summary
                            : activeLayerTab === "input"
                              ? selectedDetail.repro_payload?.input ?? {}
                              : activeLayerTab === "raw_output"
                                ? selectedDetail.repro_payload?.llm_rounds ?? {}
                                : {
                                    correlation_id: selectedDetail.correlation_id,
                                    prompt_bundle_version: selectedDetail.prompt_bundle_version,
                                    summary: selectedDetail.summary,
                                    bank_backfill: selectedDetail.repro_payload?.bank_backfill,
                                  },
                        null,
                        2,
                      )}
                    </pre>
                  </>
                )}
              </section>

              <aside className="cp-dev-export-rail" data-testid="dev-repro-bundle-builder">
                <section className="cp-dev-card">
                  <div className="cp-dev-card-head">
                    <div>
                      <h3>单条复现包构建器</h3>
                      <span className="cp-dev-card-sub">支持 Markdown / Pytest / JSON</span>
                    </div>
                  </div>
                  <div className="cp-dev-check-list">
                    {REPRO_LAYER_OPTIONS.map((opt) => (
                      <label key={opt.key} className="cp-dev-check-item">
                        <input
                          type="checkbox"
                          checked={exportLayers.includes(opt.key)}
                          onChange={() => toggleLayer(opt.key)}
                        />
                        <span>{opt.label}</span>
                      </label>
                    ))}
                    <label className="cp-dev-check-item">
                      <input
                        type="checkbox"
                        checked={includeSimilar}
                        onChange={(e) => setIncludeSimilar(e.target.checked)}
                      />
                      <span>附带相似历史案例统计</span>
                    </label>
                    <label className="cp-dev-check-item">
                      <input
                        type="checkbox"
                        checked={includePrompt}
                        onChange={(e) => setIncludePrompt(e.target.checked)}
                      />
                      <span>附带 Prompt 版本指纹</span>
                    </label>
                  </div>

                  <div className="cp-dev-action-row">
                    <button
                      type="button"
                      className="cp-dev-btn is-primary"
                      disabled={!selectedDiagId || exportBusy}
                      data-testid="dev-copy-single-md"
                      onClick={() => void handleCopySingleExport("markdown")}
                    >
                      复制复现 Markdown
                    </button>
                    <button
                      type="button"
                      className="cp-dev-btn"
                      disabled={!selectedDiagId || exportBusy}
                      onClick={() => void handleCopySingleExport("pytest")}
                    >
                      复制 Pytest
                    </button>
                    <button
                      type="button"
                      className="cp-dev-btn"
                      disabled={!selectedDiagId || exportBusy}
                      onClick={() => void handleDownloadSingleJson()}
                    >
                      下载 JSON
                    </button>
                  </div>

                  {singlePreview && (
                    <pre className="cp-dev-pre">{singlePreview.slice(0, 1200)}</pre>
                  )}
                </section>
              </aside>
            </div>
          </div>
        )}

        {/* ==================== TAB 4: TRAJECTORY REPLAY ==================== */}
        {tab === "trajectory" && (
          <TrajectoryReplayTab
            key={`traj-${subTabRefreshNonce}`}
            availableModels={availableModels}
            onToast={showToast}
          />
        )}

        {/* ==================== TAB 5: AUTOMATED EVAL CONSOLE ==================== */}
        {tab === "eval" && (
          <EvalConsoleTab
            key={`eval-${subTabRefreshNonce}`}
            days={days}
            onToast={showToast}
            onBadgeCountChange={setEvalBadgeCount}
          />
        )}
      </main>

      {toast && (
        <div className="cp-dev-toast" role="status">
          {toast}
        </div>
      )}
    </div>
  );
}
