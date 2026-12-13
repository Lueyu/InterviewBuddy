import { useCallback, useEffect, useMemo, useState } from "react";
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
  type RsiOverviewData,
} from "../../api/devTelemetry";
import { BrandEmblem } from "../kit/BrandEmblem";
import { EvalConsoleTab } from "./EvalConsoleTab";
import { RsiLabTab } from "./RsiLabTab";
import { TrajectoryReplayTab } from "./TrajectoryReplayTab";
import "./devTelemetry.css";

type DevTab = "overview" | "repro" | "trajectory" | "rsi" | "health" | "eval";
type ReproLayerTab = "all" | "input" | "raw_output" | "validation" | "context";

const WINDOW_OPTIONS = [7, 14, 30, 90] as const;

const BATCH_SLICE_OPTIONS = [
  { key: "kpi", label: "性能 KPI (TTFT/P95/KV-Cache)" },
  { key: "trajectory", label: "Agent 轨迹 (ReAct/RAG/HITL)" },
  { key: "feedback", label: "用户显式与隐式反馈" },
  { key: "funnel", label: "出卷质量漏斗" },
  { key: "errors", label: "高频报错与失败字段" },
  { key: "repairs", label: "规范化自动修复" },
  { key: "models", label: "分模型 / Prompt 矩阵" },
  { key: "billing", label: "计费超额明细" },
  { key: "samples", label: "代表性脱敏样本" },
] as const;

const PROMPT_TEMPLATES: { id: ExportTemplateId; label: string }[] = [
  { id: "optimize_prompt", label: "优化 Prompt" },
  { id: "fix_bug", label: "定位 Bug" },
  { id: "perf_review", label: "性能调优" },
  { id: "billing_audit", label: "计费审计" },
];

const REPRO_LAYER_OPTIONS = [
  { key: "input", label: "L1 脱敏入参" },
  { key: "raw_output", label: "L2 原始输出 (64KB)" },
  { key: "validation", label: "L3 校验与修复 Diff" },
  { key: "context", label: "L4 阶段/日志上下文" },
] as const;

function fmtMs(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  if (val >= 1000) return `${(val / 1000).toFixed(2)}s`;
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

function fmtCny(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "--";
  return `¥${val.toFixed(4)}`;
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
  if (outcome === "ai_first_pass" || outcome === "ai_repaired_pass" || outcome === "ai_repair_pass") return "is-ok";
  if (outcome === "bank_fallback_pass" || outcome === "overrun") return "is-warn";
  return "is-err";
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

export default function DevTelemetryPage() {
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
  const [rsiOverview, setRsiOverview] = useState<RsiOverviewData | null>(null);
  const [evalBadgeCount, setEvalBadgeCount] = useState<number>(0);
  const [loading, setLoading] = useState<boolean>(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  // Batch Agent Export Workbench state (View 1 Right Panel)
  const [selectedSlices, setSelectedSlices] = useState<string[]>(() =>
    BATCH_SLICE_OPTIONS.map((o) => o.key),
  );
  const [exportTemplate, setExportTemplate] = useState<ExportTemplateId>("optimize_prompt");
  const [batchPreview, setBatchPreview] = useState<string | null>(null);
  const [exportBusy, setExportBusy] = useState<boolean>(false);

  // View 2 Repro Workbench state
  const [diagCategory, setDiagCategory] = useState<string>("all");
  const [diagOutcome, setDiagOutcome] = useState<string>("all");
  const [diagSearch, setDiagSearch] = useState<string>("");
  const [diagList, setDiagList] = useState<DiagnosticListItem[]>([]);
  const [diagTotal, setDiagTotal] = useState<number>(0);
  const [selectedDiagId, setSelectedDiagId] = useState<number | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<DiagnosticDetailData | null>(null);
  const [detailLoading, setDetailLoading] = useState<boolean>(false);
  const [activeLayerTab, setActiveLayerTab] = useState<ReproLayerTab>("validation");

  // Single-incident Agent Repro Bundle Builder state (View 2 Right Panel)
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

  const loadOverviewData = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const [sumRes, anaRes, healthRes, httpErrRes, alertsRes, recentRes, rsiRes] = await Promise.all([
        devTelemetryApi.summary(days),
        devTelemetryApi.analytics({ days, model: modelFilter }),
        devTelemetryApi.health(),
        devTelemetryApi.httpErrors().catch(() => null),
        devTelemetryApi.alerts().catch(() => null),
        devTelemetryApi.recentCalls(60).catch(() => ({ items: [] })),
        devTelemetryApi.rsiOverview(days).catch(() => null),
      ]);
      setSummary(sumRes);
      setAnalytics(anaRes);
      setHealth(healthRes);
      setHttpErrors(httpErrRes);
      setAlerts(alertsRes);
      setRecentCalls(recentRes.items ?? []);
      setRsiOverview(rsiRes);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "加载遥测数据失败");
    } finally {
      setLoading(false);
    }
  }, [days, modelFilter]);

  const handleRsiTransition = useCallback(
    async (expId: number, targetStatus: RsiExperimentStatus, reason?: string) => {
      try {
        await devTelemetryApi.transitionRsiExperiment(expId, {
          target_status: targetStatus,
          reason,
        });
        showToast(
          targetStatus === "ROLLED_BACK"
            ? `实验 #${expId} 已回滚`
            : `实验 #${expId} 状态已更新为 ${targetStatus}`,
        );
        const refreshed = await devTelemetryApi.rsiOverview(days).catch(() => null);
        if (refreshed) setRsiOverview(refreshed);
      } catch (err) {
        showToast(err instanceof Error ? err.message : "实验状态切换失败");
      }
    },
    [days, showToast],
  );

  const loadDiagnosticsList = useCallback(async () => {
    try {
      const res = await devTelemetryApi.listDiagnostics({
        days,
        category: diagCategory,
        outcome: diagOutcome,
        model: modelFilter,
        search: diagSearch.trim() || undefined,
        limit: 80,
      });
      setDiagList(res.items ?? []);
      setDiagTotal(res.total ?? 0);
      setSelectedDiagId((cur) => {
        if (cur && res.items.some((it) => it.id === cur)) return cur;
        return res.items[0]?.id ?? null;
      });
    } catch {
      /* Handled by overview error banner */
    }
  }, [days, diagCategory, diagOutcome, modelFilter, diagSearch]);

  useEffect(() => {
    void loadOverviewData();
  }, [loadOverviewData]);

  useEffect(() => {
    void loadDiagnosticsList();
  }, [loadDiagnosticsList]);

  useEffect(() => {
    if (!selectedDiagId) {
      setSelectedDetail(null);
      setSinglePreview(null);
      return;
    }
    let active = true;
    setDetailLoading(true);
    void devTelemetryApi
      .getDiagnosticDetail(selectedDiagId)
      .then((detail) => {
        if (active) {
          setSelectedDetail(detail);
          setSinglePreview(null);
        }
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
  }, [selectedDiagId]);

  const availableModels = useMemo(() => {
    const set = new Set<string>();
    for (const m of analytics?.available_models ?? []) set.add(m);
    for (const m of summary?.agent.by_model ?? []) set.add(m.model);
    return Array.from(set).sort();
  }, [analytics, summary]);

  const includeParam = useMemo(() => selectedSlices.join(","), [selectedSlices]);
  const layersParam = useMemo(() => exportLayers.join(","), [exportLayers]);

  const originBase =
    typeof window !== "undefined" && window.location?.origin
      ? window.location.origin
      : "https://your-server";

  const batchCurlCmd = useMemo(() => {
    const path = devTelemetryApi.buildBatchExportUrl({
      format: "markdown",
      days,
      include: includeParam,
      template: exportTemplate,
      model: modelFilter,
    });
    return `curl -sS -H "X-Api-Token: $INTERVIEWBUDDY_OWNER_TOKEN" "${originBase}${path}" -o telemetry-brief.md`;
  }, [originBase, days, includeParam, exportTemplate, modelFilter]);

  const singleCurlCmd = useMemo(() => {
    if (!selectedDiagId) return "";
    const path = devTelemetryApi.buildSingleExportUrl(selectedDiagId, {
      format: "markdown",
      layers: layersParam,
      include_similar: includeSimilar,
      include_prompt: includePrompt,
    });
    return `curl -sS -H "X-Api-Token: $INTERVIEWBUDDY_OWNER_TOKEN" "${originBase}${path}" -o diag-${selectedDiagId}.md`;
  }, [originBase, selectedDiagId, layersParam, includeSimilar, includePrompt]);

  function toggleSlice(key: string) {
    setSelectedSlices((prev) =>
      prev.includes(key) ? (prev.length > 1 ? prev.filter((k) => k !== key) : prev) : [...prev, key],
    );
  }

  function toggleExportLayer(key: string) {
    setExportLayers((prev) =>
      prev.includes(key) ? (prev.length > 1 ? prev.filter((k) => k !== key) : prev) : [...prev, key],
    );
  }

  async function handleCopyBatchMarkdown() {
    setExportBusy(true);
    try {
      const md = await devTelemetryApi.exportBundleText({
        format: "markdown",
        days,
        include: includeParam,
        template: exportTemplate,
        model: modelFilter,
      });
      setBatchPreview(md);
      const copied = await copyText(md);
      showToast(copied ? "已复制脱敏 Agent Prompt (Markdown)" : "已生成预览，请手动复制");
    } finally {
      setExportBusy(false);
    }
  }

  async function handleDownloadBatchJson() {
    setExportBusy(true);
    try {
      const blob = await devTelemetryApi.exportBundleBlob({
        format: "json",
        days,
        include: includeParam,
        template: exportTemplate,
        model: modelFilter,
      });
      triggerBlobDownload(blob, `interviewbuddy-telemetry-${days}d.json`);
      showToast("已开始下载脱敏 JSON 诊断包");
    } finally {
      setExportBusy(false);
    }
  }

  async function handleSingleExport(fmt: "markdown" | "json" | "pytest", copyOnly: boolean) {
    if (!selectedDiagId) return;
    setExportBusy(true);
    try {
      if (copyOnly) {
        const text = await devTelemetryApi.exportSingleText(selectedDiagId, {
          format: fmt,
          layers: layersParam,
          include_similar: includeSimilar,
          include_prompt: includePrompt,
        });
        setSinglePreview(text);
        const copied = await copyText(text);
        showToast(
          copied
            ? fmt === "pytest"
              ? "已复制 pytest 回归测试脚本"
              : fmt === "json"
                ? "已复制脱敏复现 JSON"
                : "已复制单条复现 Agent Prompt"
            : "已生成复现预览",
        );
      } else {
        const blob = await devTelemetryApi.exportSingleBlob(selectedDiagId, {
          format: fmt,
          layers: layersParam,
          include_similar: includeSimilar,
          include_prompt: includePrompt,
        });
        const ext = fmt === "pytest" ? "py" : fmt === "json" ? "json" : "md";
        triggerBlobDownload(blob, `diag-${selectedDiagId}-repro.${ext}`);
        showToast(`已下载 diag-${selectedDiagId}-repro.${ext}`);
      }
    } finally {
      setExportBusy(false);
    }
  }

  function jumpToReproFilter(filter: { category?: string; outcome?: string; search?: string }) {
    if (filter.category) setDiagCategory(filter.category);
    if (filter.outcome) setDiagOutcome(filter.outcome);
    if (filter.search !== undefined) setDiagSearch(filter.search);
    setTab("repro");
  }

  const funnel = analytics?.exam_funnel;
  const agent = summary?.agent;
  const maxDailyTotal = Math.max(
    1,
    ...(funnel?.daily_trend ?? []).map((d) => d.total),
  );

  return (
    <div className="cp-dev-shell" data-testid="dev-telemetry-page">
      <header className="cp-dev-topbar">
        <div className="cp-dev-topbar-left">
          <div className="cp-dev-brand">
            <BrandEmblem size={24} />
            <span>InterviewBuddy Dev Telemetry</span>
          </div>
          <span className="cp-dev-owner-badge">OWNER ONLY</span>
          <span className="cp-dev-path-tag">/dev/telemetry</span>

          <nav className="cp-dev-nav-tabs" aria-label="开发者视图切换">
            <button
              type="button"
              className={`cp-dev-nav-tab${tab === "overview" ? " is-active" : ""}`}
              data-testid="dev-tab-overview"
              onClick={() => setTab("overview")}
            >
              总览与性能指标
            </button>
            <button
              type="button"
              className={`cp-dev-nav-tab${tab === "repro" ? " is-active" : ""}`}
              data-testid="dev-tab-repro"
              onClick={() => setTab("repro")}
            >
              报错复现与诊断 ({diagTotal})
            </button>
            <button
              type="button"
              className={`cp-dev-nav-tab${tab === "trajectory" ? " is-active" : ""}`}
              data-testid="dev-tab-trajectory"
              onClick={() => setTab("trajectory")}
            >
              轨迹回放与分叉
            </button>
            <button
              type="button"
              className={`cp-dev-nav-tab${tab === "rsi" ? " is-active" : ""}`}
              data-testid="dev-tab-rsi"
              onClick={() => setTab("rsi")}
            >
              RSI 实验台 ({rsiOverview?.experiments?.length ?? 0})
            </button>
            <button
              type="button"
              className={`cp-dev-nav-tab${tab === "health" ? " is-active" : ""}`}
              data-testid="dev-tab-health"
              onClick={() => setTab("health")}
            >
              系统健康与服务
            </button>
            <button
              type="button"
              className={`cp-dev-nav-tab${tab === "eval" ? " is-active" : ""}`}
              data-testid="dev-tab-eval"
              onClick={() => setTab("eval")}
            >
              全栈测评与缺陷单{evalBadgeCount > 0 ? ` (${evalBadgeCount})` : ""}
            </button>
          </nav>
        </div>

        <div className="cp-dev-topbar-right">
          <div className="cp-dev-window-group" role="group" aria-label="统计时间窗口">
            {WINDOW_OPTIONS.map((w) => (
              <button
                key={w}
                type="button"
                className={`cp-dev-window-btn cp-dev-tabular${days === w ? " is-active" : ""}`}
                onClick={() => setDays(w)}
              >
                {w}D
              </button>
            ))}
          </div>

          <select
            className="cp-dev-select"
            aria-label="按模型筛选"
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

          <button
            type="button"
            className="cp-dev-btn"
            disabled={loading}
            onClick={() => {
              void loadOverviewData();
              void loadDiagnosticsList();
            }}
          >
            {loading ? "刷新中…" : "刷新"}
          </button>

          <button
            type="button"
            className="cp-dev-btn is-primary"
            disabled={exportBusy}
            onClick={() => void handleCopyBatchMarkdown()}
          >
            导出优化报告
          </button>

          <Link to="/chat" className="cp-dev-btn">
            ← 返回工作台
          </Link>
        </div>
      </header>

      <main className="cp-dev-body">
        {loadError && (
          <div className="cp-dev-status-pill is-err" role="alert">
            <span className="cp-dev-dot" />
            <span>{loadError}</span>
          </div>
        )}

        {/* ==================== VIEW 1: OVERVIEW + EXTERNAL AGENT EXPORT ==================== */}
        {tab === "overview" && (
          <div className="cp-dev-split-overview" data-testid="dev-view-overview">
            <div className="cp-dev-main-col">
              {/* System health strip */}
              <div className="cp-dev-health-strip">
                <div className="cp-dev-health-pills">
                  <span className={`cp-dev-status-pill ${health?.database ? "is-ok" : "is-err"}`}>
                    <span className="cp-dev-dot" />
                    PostgreSQL {health?.database ? "正常" : "异常"}
                  </span>
                  <span className={`cp-dev-status-pill ${health?.llm?.configured ? "is-ok" : "is-warn"}`}>
                    <span className="cp-dev-dot" />
                    LLM {health?.llm?.model || (health?.llm?.configured ? "已配置" : "未配置")}
                  </span>
                  <span className={`cp-dev-status-pill ${health?.worker?.alive ? "is-ok" : "is-warn"}`}>
                    <span className="cp-dev-dot" />
                    Worker {health?.worker?.alive ? `心跳 ${health.worker.age_seconds ?? 0}s 前` : "离线/未启用"}
                  </span>
                  <span
                    className={`cp-dev-status-pill ${(analytics?.billing_overruns.count ?? 0) > 0 ? "is-warn" : "is-ok"}`}
                  >
                    <span className="cp-dev-dot" />
                    计费超额记录 {analytics?.billing_overruns.count ?? 0} 次
                  </span>
                </div>
                <span className="cp-dev-card-sub cp-dev-tabular">
                  诊断总数 {analytics?.total_diagnostics ?? 0} · DAU {summary?.business?.active_users?.dau ?? 0} / WAU{" "}
                  {summary?.business?.active_users?.wau ?? 0}
                </span>
              </div>

              {/* 6 Core KPI Cards */}
              <section className="cp-dev-kpi-grid" aria-label="核心性能与质量 KPI">
                <article className="cp-dev-kpi-card" data-testid="kpi-ttft">
                  <span className="cp-dev-kpi-label">
                    <span>TTFT P95</span>
                    <span className="cp-dev-tag-chip">首字延迟</span>
                  </span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtMs(agent?.ttft_ms?.p95)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    P50 {fmtMs(agent?.ttft_ms?.p50)} · Stream 占比 {fmtPct(agent?.stream_share)}
                  </span>
                </article>

                <article className="cp-dev-kpi-card" data-testid="kpi-latency">
                  <span className="cp-dev-kpi-label">
                    <span>Latency P95</span>
                    <span className="cp-dev-tag-chip">总耗时</span>
                  </span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtMs(agent?.latency_ms?.p95)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    P50 {fmtMs(agent?.latency_ms?.p50)} · P99 {fmtMs(agent?.latency_ms?.p99)} · Avg{" "}
                    {fmtMs(agent?.latency_ms?.avg)}
                  </span>
                </article>

                <article className="cp-dev-kpi-card" data-testid="kpi-ok-rate">
                  <span className="cp-dev-kpi-label">
                    <span>模型调用成功率</span>
                    <span className="cp-dev-tag-chip">{fmtNum(agent?.calls)} calls</span>
                  </span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtPct(agent?.ok_rate)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    回复失败率 {fmtPct(summary?.quality?.failure_rate)} · 引擎成功率{" "}
                    {fmtPct(summary?.engine?.success_rate)}
                  </span>
                </article>

                <article className="cp-dev-kpi-card" data-testid="kpi-first-pass">
                  <span className="cp-dev-kpi-label">
                    <span>AI 出卷首轮通过率</span>
                    <span className="cp-dev-tag-chip">{funnel?.total ?? 0} 场</span>
                  </span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtPct(funnel?.first_pass_rate)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    总成功率 {fmtPct(funnel?.effective_success_rate)} · 补题通过 {funnel?.ai_repair_pass ?? 0}
                  </span>
                </article>

                <article className="cp-dev-kpi-card" data-testid="kpi-bank-backfill">
                  <span className="cp-dev-kpi-label">
                    <span>无感题库补齐率</span>
                    <span className="cp-dev-tag-chip">用户无感</span>
                  </span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtPct(funnel?.bank_fallback_rate)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    L1:{funnel?.bank_levels.L1 ?? 0} / L2:{funnel?.bank_levels.L2 ?? 0} / L3:
                    {funnel?.bank_levels.L3 ?? 0}（补齐 {funnel?.total_bank_questions ?? 0} 题）
                  </span>
                </article>

                <article className="cp-dev-kpi-card" data-testid="kpi-tokens-cost">
                  <span className="cp-dev-kpi-label">
                    <span>Token · KV-Cache</span>
                    <span className="cp-dev-tag-chip">近 {days}D</span>
                  </span>
                  <strong className="cp-dev-kpi-value cp-dev-tabular">
                    {fmtNum(agent?.tokens?.total)}
                  </strong>
                  <span className="cp-dev-kpi-sub cp-dev-tabular">
                    Cache 命中{" "}
                    {agent?.cache_hit_rate != null ? `${(agent.cache_hit_rate * 100).toFixed(1)}%` : "--"} · 仅统计 Token 用量
                  </span>
                </article>
              </section>

              {/* Agent Trajectory & User Reward Signals (M1) */}
              {(summary?.trajectory || summary?.feedback) && (
                <section className="cp-dev-card" data-testid="agent-trajectory-feedback-card">
                  <div className="cp-dev-card-head">
                    <div>
                      <h3>主 Agent 轨迹效率与用户反馈信号</h3>
                      <span className="cp-dev-card-sub">
                        ReAct 轮数/撞墙率 · Hybrid RAG 拒答/改写 · HITL 采纳率 · 显式赞踩与隐式负反馈
                      </span>
                    </div>
                    <span className="cp-dev-tag-chip cp-dev-tabular">
                      自愈 {summary?.trajectory?.self_heal_count ?? 0} · 压缩 {summary?.trajectory?.compactions ?? 0}
                    </span>
                  </div>
                  <div className="cp-dev-kpi-grid">
                    <article className="cp-dev-kpi-card">
                      <span className="cp-dev-kpi-label">
                        <span>ReAct 预算撞墙率</span>
                        <span className="cp-dev-tag-chip">{summary?.trajectory?.react?.turns ?? 0} 轮次</span>
                      </span>
                      <strong className="cp-dev-kpi-value cp-dev-tabular">
                        {fmtPct(summary?.trajectory?.react?.budget_hit_rate)}
                      </strong>
                      <span className="cp-dev-kpi-sub cp-dev-tabular">
                        平均轮数 {summary?.trajectory?.react?.avg_rounds ?? "--"} · 工具调用{" "}
                        {summary?.trajectory?.react?.avg_tool_calls ?? "--"}
                      </span>
                    </article>

                    <article className="cp-dev-kpi-card">
                      <span className="cp-dev-kpi-label">
                        <span>Hybrid RAG 拒答 / 改写</span>
                        <span className="cp-dev-tag-chip">{summary?.trajectory?.rag?.calls ?? 0} 次</span>
                      </span>
                      <strong className="cp-dev-kpi-value cp-dev-tabular">
                        {fmtPct(summary?.trajectory?.rag?.abstention_rate)}
                      </strong>
                      <span className="cp-dev-kpi-sub cp-dev-tabular">
                        空召回 {fmtPct(summary?.trajectory?.rag?.empty_rate)} · 改写{" "}
                        {fmtPct(summary?.trajectory?.rag?.rewrite_rate)} · P95{" "}
                        {fmtMs(summary?.trajectory?.rag?.p95_ms)}
                      </span>
                    </article>

                    <article className="cp-dev-kpi-card">
                      <span className="cp-dev-kpi-label">
                        <span>用户显式好评率 & HITL</span>
                        <span className="cp-dev-tag-chip">
                          赞 {summary?.feedback?.up ?? 0} / 踩 {summary?.feedback?.down ?? 0}
                        </span>
                      </span>
                      <strong className="cp-dev-kpi-value cp-dev-tabular">
                        {fmtPct(summary?.feedback?.positive_rate)}
                      </strong>
                      <span className="cp-dev-kpi-sub cp-dev-tabular">
                        HITL 采纳 {fmtPct(summary?.trajectory?.hitl?.approval_rate)} · 重生成{" "}
                        {summary?.feedback?.implicit_negative?.["chat.regenerate"] ?? 0} · 中断{" "}
                        {summary?.feedback?.implicit_negative?.["chat.stop_stream"] ?? 0}
                      </span>
                    </article>
                  </div>
                </section>
              )}

              {/* AI Exam Quality Funnel & Daily Trend */}
              <section className="cp-dev-card">
                <div className="cp-dev-card-head">
                  <div>
                    <h3>AI 实时出卷质量漏斗与日趋势</h3>
                    <span className="cp-dev-card-sub">
                      真实 AI 首轮通过 vs 补题通过 vs 无感题库补齐（仅后台可见）vs 最终失败
                    </span>
                  </div>
                  <span className="cp-dev-tag-chip cp-dev-tabular">
                    AI 产出 {funnel?.total_ai_questions ?? 0} 题 · 题库补齐 {funnel?.total_bank_questions ?? 0} 题
                  </span>
                </div>

                {funnel && funnel.total > 0 ? (
                  <>
                    <div className="cp-dev-funnel-bar" role="img" aria-label="出卷质量漏斗比例条">
                      <div
                        className="cp-dev-funnel-seg is-first"
                        style={{ width: `${(100 * funnel.ai_first_pass) / funnel.total}%` }}
                      />
                      <div
                        className="cp-dev-funnel-seg is-repair"
                        style={{ width: `${(100 * funnel.ai_repair_pass) / funnel.total}%` }}
                      />
                      <div
                        className="cp-dev-funnel-seg is-bank"
                        style={{ width: `${(100 * funnel.bank_fallback_pass) / funnel.total}%` }}
                      />
                      <div
                        className="cp-dev-funnel-seg is-failed"
                        style={{ width: `${(100 * funnel.failed) / funnel.total}%` }}
                      />
                    </div>

                    <div className="cp-dev-funnel-legend">
                      <div className="cp-dev-legend-cell">
                        <span>
                          <i className="cp-dev-dot" style={{ color: "var(--dev-emerald)" }} /> AI 首轮通过
                        </span>
                        <strong className="cp-dev-tabular">{funnel.ai_first_pass}</strong>
                      </div>
                      <div className="cp-dev-legend-cell">
                        <span>
                          <i className="cp-dev-dot" style={{ color: "var(--dev-cyan)" }} /> 自动补题通过
                        </span>
                        <strong className="cp-dev-tabular">{funnel.ai_repair_pass}</strong>
                      </div>
                      <div className="cp-dev-legend-cell">
                        <span>
                          <i className="cp-dev-dot" style={{ color: "var(--dev-amber)" }} /> 无感题库补齐
                        </span>
                        <strong className="cp-dev-tabular">{funnel.bank_fallback_pass}</strong>
                      </div>
                      <div className="cp-dev-legend-cell">
                        <span>
                          <i className="cp-dev-dot" style={{ color: "var(--dev-coral)" }} /> 最终失败
                        </span>
                        <strong className="cp-dev-tabular">{funnel.failed}</strong>
                      </div>
                    </div>

                    {funnel.daily_trend.length > 0 && (
                      <div className="cp-dev-daily-bars" aria-label="每日出卷结果堆叠趋势">
                        {funnel.daily_trend.slice(-14).map((d) => {
                          const hPct = Math.max(8, Math.round((d.total / maxDailyTotal) * 68));
                          return (
                            <div
                              key={d.date}
                              className="cp-dev-daily-col"
                              title={`${d.date}: 首轮 ${d.ai_first_pass}, 补题 ${d.ai_repair_pass}, 题库 ${d.bank_fallback_pass}, 失败 ${d.failed}`}
                            >
                              <div className="cp-dev-daily-stack" style={{ height: `${hPct}px` }}>
                                <div
                                  className="cp-dev-funnel-seg is-first"
                                  style={{ height: `${(100 * d.ai_first_pass) / Math.max(1, d.total)}%` }}
                                />
                                <div
                                  className="cp-dev-funnel-seg is-repair"
                                  style={{ height: `${(100 * d.ai_repair_pass) / Math.max(1, d.total)}%` }}
                                />
                                <div
                                  className="cp-dev-funnel-seg is-bank"
                                  style={{ height: `${(100 * d.bank_fallback_pass) / Math.max(1, d.total)}%` }}
                                />
                                <div
                                  className="cp-dev-funnel-seg is-failed"
                                  style={{ height: `${(100 * d.failed) / Math.max(1, d.total)}%` }}
                                />
                              </div>
                              <span className="cp-dev-daily-date cp-dev-tabular">{d.date.slice(5)}</span>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </>
                ) : (
                  <p className="cp-dev-empty">当前窗口暂无 AI 实时出卷诊断样本。</p>
                )}
              </section>

              {/* Top Failing Fields & Top Auto-Repairs */}
              <div className="cp-dev-two-col">
                <section className="cp-dev-card">
                  <div className="cp-dev-card-head">
                    <h3>高频校验失败字段排行</h3>
                    <span className="cp-dev-card-sub">点击直达对应复现样本</span>
                  </div>
                  {(analytics?.top_failing_fields ?? []).length === 0 ? (
                    <p className="cp-dev-empty">暂无校验失败字段记录。</p>
                  ) : (
                    <div className="cp-dev-rank-list">
                      {analytics!.top_failing_fields.slice(0, 8).map((item) => (
                        <button
                          key={item.field}
                          type="button"
                          className="cp-dev-rank-row"
                          onClick={() =>
                            jumpToReproFilter({
                              category: "exam_generation",
                              search: item.field.split(":")[0],
                            })
                          }
                        >
                          <div className="cp-dev-rank-top">
                            <code>{item.field}</code>
                            <span className="cp-dev-tabular">
                              {item.count} ({fmtPct(item.pct)})
                            </span>
                          </div>
                          <div className="cp-dev-rank-track">
                            <div
                              className="cp-dev-rank-fill"
                              style={{ width: `${Math.min(100, item.pct ?? 0)}%` }}
                            />
                          </div>
                        </button>
                      ))}
                    </div>
                  )}
                </section>

                <section className="cp-dev-card">
                  <div className="cp-dev-card-head">
                    <h3>前置规范化自动修复 Top 统计</h3>
                    <span className="cp-dev-card-sub">无损拦截格式漂移</span>
                  </div>
                  {(analytics?.top_repairs_applied ?? []).length === 0 ? (
                    <p className="cp-dev-empty">暂无规范化修复记录。</p>
                  ) : (
                    <div className="cp-dev-rank-list">
                      {analytics!.top_repairs_applied.slice(0, 8).map((item) => (
                        <div key={item.repair} className="cp-dev-rank-row">
                          <div className="cp-dev-rank-top">
                            <code>{item.repair}</code>
                            <span className="cp-dev-tabular">
                              {item.count} ({fmtPct(item.pct)})
                            </span>
                          </div>
                          <div className="cp-dev-rank-track">
                            <div
                              className="cp-dev-rank-fill is-repair"
                              style={{ width: `${Math.min(100, item.pct ?? 0)}%` }}
                            />
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              </div>

              {/* Model & Prompt Version Matrix */}
              <section className="cp-dev-card">
                <div className="cp-dev-card-head">
                  <h3>分模型与 Prompt 版本质量矩阵</h3>
                  <span className="cp-dev-card-sub">聚合诊断质量 + 工程耗时</span>
                </div>
                <div className="cp-dev-table-wrap">
                  <table className="cp-dev-table">
                    <thead>
                      <tr>
                        <th>模型</th>
                        <th>诊断次数</th>
                        <th>AI 首轮通过率</th>
                        <th>无感题库补齐率</th>
                        <th>失败</th>
                        <th>平均 TTFT</th>
                        <th>平均耗时</th>
                        <th>Top 错误码</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(analytics?.by_model ?? []).length === 0 ? (
                        <tr>
                          <td colSpan={8} className="cp-dev-empty">
                            暂无分模型诊断样本
                          </td>
                        </tr>
                      ) : (
                        analytics!.by_model.map((row) => (
                          <tr key={row.model}>
                            <td>
                              <code>{row.model}</code>
                            </td>
                            <td className="cp-dev-tabular">{row.total}</td>
                            <td className="cp-dev-tabular">{fmtPct(row.first_pass_rate)}</td>
                            <td className="cp-dev-tabular">{fmtPct(row.bank_fallback_rate)}</td>
                            <td className="cp-dev-tabular">{row.failed}</td>
                            <td className="cp-dev-tabular">{fmtMs(row.avg_ttft_ms)}</td>
                            <td className="cp-dev-tabular">{fmtMs(row.avg_duration_ms)}</td>
                            <td>
                              <code>{row.top_error_code || "-"}</code>
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </section>
            </div>

            {/* Right 410px: Zero-LLM Insights & External Coding Agent Export Center */}
            <aside className="cp-dev-export-rail" data-testid="dev-agent-export-workbench">
              <div>
                <span className="cp-dev-rail-badge">ZERO-LLM 规则洞察 · 外部 AGENT 导出中心</span>
                <h3 style={{ margin: "8px 0 4px", fontSize: 15 }}>AI 洞察与开发机分析导出</h3>
                <p className="cp-dev-card-sub" style={{ margin: 0 }}>
                  不在云服务器部署 Agent；一键打包脱敏指标与复现样本，交给本地 Coding Agent 深度优化。
                </p>
              </div>

              <div className="cp-dev-insight-list" data-testid="dev-auto-insights">
                {(analytics?.auto_insights ?? []).map((ins) => (
                  <article key={ins.id} className={`cp-dev-insight-card is-${ins.severity}`}>
                    <div className="cp-dev-insight-top">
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
                      <span className="cp-dev-tabular" style={{ color: "var(--dev-text-muted)" }}>
                        {ins.impact}
                      </span>
                    </div>
                    <strong>{ins.headline}</strong>
                    <p>{ins.detail}</p>
                    <div className="cp-dev-insight-foot">
                      <span className="cp-dev-tag-chip">{ins.evidence_tag}</span>
                      <button
                        type="button"
                        className="cp-dev-btn is-sm"
                        onClick={() => jumpToReproFilter(ins.filter_hint || {})}
                      >
                        查看样本 →
                      </button>
                    </div>
                  </article>
                ))}
              </div>

              <div>
                <div className="cp-dev-card-head" style={{ marginBottom: 8 }}>
                  <h3>选择导出数据切片</h3>
                  <span className="cp-dev-card-sub">自动剥离 API Key / Token</span>
                </div>
                <div className="cp-dev-check-grid">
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
              </div>

              <div>
                <div className="cp-dev-card-head" style={{ marginBottom: 8 }}>
                  <h3>Agent 任务模板</h3>
                </div>
                <div className="cp-dev-pill-row">
                  {PROMPT_TEMPLATES.map((tpl) => (
                    <button
                      key={tpl.id}
                      type="button"
                      className={`cp-dev-tpl-pill${exportTemplate === tpl.id ? " is-active" : ""}`}
                      onClick={() => setExportTemplate(tpl.id)}
                    >
                      {tpl.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="cp-dev-action-stack">
                <button
                  type="button"
                  className="cp-dev-btn is-primary"
                  data-testid="dev-copy-batch-md"
                  disabled={exportBusy}
                  onClick={() => void handleCopyBatchMarkdown()}
                >
                  复制为 Agent Prompt (Markdown)
                </button>
                <div className="cp-dev-action-row">
                  <button
                    type="button"
                    className="cp-dev-btn"
                    data-testid="dev-download-batch-json"
                    disabled={exportBusy}
                    onClick={() => void handleDownloadBatchJson()}
                  >
                    下载脱敏 JSON 包
                  </button>
                  <button
                    type="button"
                    className="cp-dev-btn"
                    onClick={() =>
                      void copyText(batchCurlCmd).then((ok) =>
                        showToast(ok ? "已复制开发机 curl 命令" : "请手动复制下方 curl"),
                      )
                    }
                  >
                    复制开发机 curl
                  </button>
                </div>
              </div>

              <div>
                <span className="cp-dev-card-sub" style={{ display: "block", marginBottom: 4 }}>
                  开发机直拉命令（自动走 Owner Token 鉴权）：
                </span>
                <div className="cp-dev-curl-box">{batchCurlCmd}</div>
              </div>

              {batchPreview && (
                <div>
                  <div className="cp-dev-card-head" style={{ marginBottom: 6 }}>
                    <h3>导出预览</h3>
                    <button
                      type="button"
                      className="cp-dev-btn is-sm"
                      onClick={() => setBatchPreview(null)}
                    >
                      收起
                    </button>
                  </div>
                  <pre className="cp-dev-pre" style={{ maxHeight: 220 }}>
                    {batchPreview}
                  </pre>
                </div>
              )}
            </aside>
          </div>
        )}

        {/* ==================== VIEW 2: 4-LAYER REPRO INSPECTOR ==================== */}
        {tab === "repro" && (
          <div className="cp-dev-main-col" data-testid="dev-view-repro">
            <div className="cp-dev-filter-bar">
              <select
                className="cp-dev-select"
                aria-label="诊断分类"
                value={diagCategory}
                onChange={(e) => setDiagCategory(e.target.value)}
              >
                <option value="all">全部分类</option>
                <option value="exam_generation">AI 实时出卷 (exam_generation)</option>
                <option value="billing_overrun">计费超额 (billing_overrun)</option>
                <option value="api_error">API 报错 (api_error)</option>
                <option value="exam_scoring">答卷评分 (exam_scoring)</option>
              </select>

              <select
                className="cp-dev-select"
                aria-label="诊断结果"
                value={diagOutcome}
                onChange={(e) => setDiagOutcome(e.target.value)}
              >
                <option value="all">全部结果</option>
                <option value="failed">最终失败 (failed)</option>
                <option value="bank_fallback_pass">无感题库补齐 (bank_fallback_pass)</option>
                <option value="ai_repaired_pass">自动补题通过 (ai_repaired_pass)</option>
                <option value="ai_first_pass">AI 首轮通过 (ai_first_pass)</option>
                <option value="overrun">计费超额 (overrun)</option>
              </select>

              <input
                type="search"
                className="cp-dev-input"
                style={{ minWidth: 220, flex: "1 1 220px" }}
                placeholder="搜索错误码 / 模型 / task_id / correlation_id…"
                value={diagSearch}
                onChange={(e) => setDiagSearch(e.target.value)}
              />

              <span className="cp-dev-card-sub cp-dev-tabular">匹配 {diagTotal} 条（后台完整留存）</span>
            </div>

            <div className="cp-dev-repro-grid">
              {/* Left: Error / Diagnostic Stream */}
              <div className="cp-dev-stream-list" data-testid="dev-diag-stream">
                {diagList.length === 0 ? (
                  <div className="cp-dev-card">
                    <p className="cp-dev-empty">当前筛选条件下暂无诊断记录。</p>
                  </div>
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
                            #{item.id} · {item.error_code || item.outcome}
                          </span>
                          <span className={`cp-dev-status-pill ${outcomeBadgeClass(item.outcome)}`}>
                            {item.outcome}
                          </span>
                        </div>
                        <div className="cp-dev-stream-meta">
                          <span>{item.model || item.category}</span>
                          <span className="cp-dev-tabular">
                            {fmtMs(item.duration_ms)} · {fmtShortTime(item.created_at)}
                          </span>
                        </div>
                        {disposal && <span className="cp-dev-disposal-tag">{disposal}</span>}
                      </button>
                    );
                  })
                )}
              </div>

              {/* Center: 4-Layer Repro Inspector */}
              <section className="cp-dev-card" data-testid="dev-repro-inspector">
                {detailLoading ? (
                  <p className="cp-dev-empty">正在加载 4 层完整复现快照…</p>
                ) : !selectedDetail ? (
                  <p className="cp-dev-empty">请从左侧选择一条诊断记录查看 4 层复现详情。</p>
                ) : (
                  <>
                    <div className="cp-dev-card-head">
                      <div>
                        <h3>
                          Diagnostic #{selectedDetail.id} ·{" "}
                          <code>{selectedDetail.error_code || selectedDetail.outcome}</code>
                        </h3>
                        <span className="cp-dev-card-sub cp-dev-tabular">
                          {selectedDetail.provider || "-"} / {selectedDetail.model || "-"} · Prompt{" "}
                          {selectedDetail.prompt_bundle_version || "-"} · TTFT{" "}
                          {fmtMs(selectedDetail.ttft_ms)} · Total {fmtMs(selectedDetail.duration_ms)}
                        </span>
                      </div>
                      <div className="cp-dev-topbar-right">
                        <button
                          type="button"
                          className="cp-dev-btn is-sm"
                          onClick={() => void handleSingleExport("json", true)}
                        >
                          复制复现 JSON
                        </button>
                        <button
                          type="button"
                          className="cp-dev-btn is-sm"
                          onClick={() => void handleSingleExport("pytest", false)}
                        >
                          导出 pytest
                        </button>
                      </div>
                    </div>

                    {userActionLabel(selectedDetail.user_action) && (
                      <span className="cp-dev-disposal-tag">
                        {userActionLabel(selectedDetail.user_action)}
                      </span>
                    )}

                    <div className="cp-dev-layer-tabs" role="tablist">
                      {(
                        [
                          ["validation", "L3 校验与规范化 Diff"],
                          ["raw_output", "L2 模型原始输出"],
                          ["input", "L1 脱敏输入"],
                          ["context", "L4 阶段/日志上下文"],
                          ["all", "全部原始 JSON"],
                        ] as [ReproLayerTab, string][]
                      ).map(([k, text]) => (
                        <button
                          key={k}
                          type="button"
                          role="tab"
                          aria-selected={activeLayerTab === k}
                          className={`cp-dev-layer-tab${activeLayerTab === k ? " is-active" : ""}`}
                          onClick={() => setActiveLayerTab(k)}
                        >
                          {text}
                        </button>
                      ))}
                    </div>

                    {activeLayerTab === "validation" && (
                      <div className="cp-dev-main-col">
                        {Boolean(
                          (selectedDetail.repro_payload?.bank_backfill as Record<string, unknown> | undefined)?.used,
                        ) && (
                          <div className="cp-dev-status-pill is-warn" style={{ width: "fit-content" }}>
                            无感题库补齐已触发：
                            {JSON.stringify(selectedDetail.repro_payload.bank_backfill)}
                          </div>
                        )}
                        {Array.isArray(selectedDetail.repro_payload?.validation) &&
                        selectedDetail.repro_payload.validation.length > 0 ? (
                          (selectedDetail.repro_payload.validation as Record<string, unknown>[]).map(
                            (v, idx) => (
                              <div
                                key={idx}
                                className={`cp-dev-validation-card${v.passed ? "" : " is-failed"}`}
                              >
                                <div className="cp-dev-stream-head">
                                  <strong>
                                    Round {String(v.round ?? 0)} / Batch {String(v.batch ?? 1)} ·{" "}
                                    {v.passed ? "通过校验" : "校验拦截"}
                                  </strong>
                                  <span className="cp-dev-tag-chip">
                                    {String(v.format || (v.passed ? "passed" : "rejected"))}
                                  </span>
                                </div>
                                {Boolean(v.error_detail) && (
                                  <p style={{ margin: 0, fontSize: 12, color: "#fda4af" }}>
                                    {String(v.error_detail)}
                                  </p>
                                )}
                                {Array.isArray(v.repairs_applied) && v.repairs_applied.length > 0 && (
                                  <div className="cp-dev-pill-row">
                                    {v.repairs_applied.map((r, ri) => (
                                      <span key={ri} className="cp-dev-tag-chip">
                                        repair: {String(r)}
                                      </span>
                                    ))}
                                  </div>
                                )}
                                {Boolean(v.raw_item) && (
                                  <details>
                                    <summary style={{ cursor: "pointer", fontSize: 12, color: "var(--dev-text-sec)" }}>
                                      展开原始题项 JSON
                                    </summary>
                                    <pre className="cp-dev-pre" style={{ marginTop: 6 }}>
                                      {JSON.stringify(v.raw_item, null, 2)}
                                    </pre>
                                  </details>
                                )}
                              </div>
                            ),
                          )
                        ) : (
                          <pre className="cp-dev-pre">
                            {JSON.stringify(selectedDetail.summary, null, 2)}
                          </pre>
                        )}
                      </div>
                    )}

                    {activeLayerTab === "raw_output" && (
                      <div className="cp-dev-main-col">
                        {Array.isArray(selectedDetail.repro_payload?.llm_rounds) &&
                        selectedDetail.repro_payload.llm_rounds.length > 0 ? (
                          (selectedDetail.repro_payload.llm_rounds as Record<string, unknown>[]).map(
                            (rd, idx) => (
                              <div key={idx} className="cp-dev-validation-card">
                                <div className="cp-dev-stream-head">
                                  <strong>
                                    Round {String(rd.round ?? idx)} · Batch {String(rd.batch ?? 1)}
                                  </strong>
                                  <span className="cp-dev-tag-chip cp-dev-tabular">
                                    mode={String(rd.response_format_mode || "-")} · finish=
                                    {String(rd.finish_reason || "-")} · TTFT={fmtMs(rd.ttft_ms as number)}
                                  </span>
                                </div>
                                {Boolean(rd.raw_reasoning) && (
                                  <details>
                                    <summary style={{ cursor: "pointer", fontSize: 12, color: "var(--dev-text-sec)" }}>
                                      思考流原文 (reasoning_content)
                                    </summary>
                                    <pre className="cp-dev-pre" style={{ marginTop: 6 }}>
                                      {String(rd.raw_reasoning)}
                                    </pre>
                                  </details>
                                )}
                                <pre className="cp-dev-pre">
                                  {String(rd.raw_content || JSON.stringify(rd, null, 2))}
                                </pre>
                              </div>
                            ),
                          )
                        ) : (
                          <p className="cp-dev-empty">该诊断记录无多轮 LLM 原始输出载荷。</p>
                        )}
                      </div>
                    )}

                    {activeLayerTab === "input" && (
                      <pre className="cp-dev-pre">
                        {JSON.stringify(selectedDetail.repro_payload?.input ?? {}, null, 2)}
                      </pre>
                    )}

                    {activeLayerTab === "context" && (
                      <pre className="cp-dev-pre">
                        {JSON.stringify(
                          {
                            summary: selectedDetail.summary,
                            error: selectedDetail.repro_payload?.error,
                            stages: selectedDetail.repro_payload?.stages,
                            thinking_log: selectedDetail.repro_payload?.thinking_log,
                            client_error: selectedDetail.repro_payload?.client_error,
                          },
                          null,
                          2,
                        )}
                      </pre>
                    )}

                    {activeLayerTab === "all" && (
                      <pre className="cp-dev-pre">
                        {JSON.stringify(selectedDetail.repro_payload, null, 2)}
                      </pre>
                    )}
                  </>
                )}
              </section>

              {/* Right: Single-Incident Agent Repro Bundle Builder */}
              <aside className="cp-dev-export-rail" data-testid="dev-repro-bundle-builder">
                <div>
                  <span className="cp-dev-rail-badge">AGENT 复现包构建器 · ZERO-LLM</span>
                  <h3 style={{ margin: "8px 0 4px", fontSize: 15 }}>单条故障复现与代码归因</h3>
                </div>

                {selectedDetail ? (
                  <>
                    <article
                      className={`cp-dev-insight-card is-${selectedDetail.attribution.severity}`}
                    >
                      <div className="cp-dev-insight-top">
                        <span className="cp-dev-tag-chip">{selectedDetail.attribution.rule_id}</span>
                        <span className="cp-dev-tabular" style={{ color: "var(--dev-text-muted)" }}>
                          14D 同类 {selectedDetail.similar_count_14d} 次
                        </span>
                      </div>
                      <strong>{selectedDetail.attribution.headline}</strong>
                      <p>{selectedDetail.attribution.cause}</p>
                      <p style={{ color: "#a5b4fc" }}>建议：{selectedDetail.attribution.suggestion}</p>
                      <div className="cp-dev-pill-row" style={{ marginTop: 4 }}>
                        {selectedDetail.attribution.related_files.map((f) => (
                          <span key={f} className="cp-dev-tag-chip">
                            {f}
                          </span>
                        ))}
                      </div>
                    </article>

                    <div>
                      <div className="cp-dev-card-head" style={{ marginBottom: 8 }}>
                        <h3>打包复现层级</h3>
                        <span className="cp-dev-card-sub cp-dev-tabular">
                          约 ~{selectedDetail.estimated_tokens} tokens
                        </span>
                      </div>
                      <div className="cp-dev-check-grid">
                        {REPRO_LAYER_OPTIONS.map((opt) => (
                          <label key={opt.key} className="cp-dev-check-item">
                            <input
                              type="checkbox"
                              checked={exportLayers.includes(opt.key)}
                              onChange={() => toggleExportLayer(opt.key)}
                            />
                            <span>{opt.label}</span>
                          </label>
                        ))}
                      </div>
                      <div className="cp-dev-check-grid" style={{ marginTop: 6 }}>
                        <label className="cp-dev-check-item">
                          <input
                            type="checkbox"
                            checked={includeSimilar}
                            onChange={(e) => setIncludeSimilar(e.target.checked)}
                          />
                          <span>附带 14D 同类频次</span>
                        </label>
                        <label className="cp-dev-check-item">
                          <input
                            type="checkbox"
                            checked={includePrompt}
                            onChange={(e) => setIncludePrompt(e.target.checked)}
                          />
                          <span>附带 Agent 修复指令</span>
                        </label>
                      </div>
                    </div>

                    <div className="cp-dev-action-stack">
                      <button
                        type="button"
                        className="cp-dev-btn is-primary"
                        data-testid="dev-copy-single-md"
                        disabled={exportBusy}
                        onClick={() => void handleSingleExport("markdown", true)}
                      >
                        复制单条复现 Prompt (Markdown)
                      </button>
                      <div className="cp-dev-action-row">
                        <button
                          type="button"
                          className="cp-dev-btn"
                          disabled={exportBusy}
                          onClick={() => void handleSingleExport("json", false)}
                        >
                          下载 JSON
                        </button>
                        <button
                          type="button"
                          className="cp-dev-btn"
                          disabled={exportBusy}
                          onClick={() => void handleSingleExport("pytest", true)}
                        >
                          复制 pytest 用例
                        </button>
                      </div>
                    </div>

                    {singleCurlCmd && (
                      <div>
                        <span className="cp-dev-card-sub" style={{ display: "block", marginBottom: 4 }}>
                          开发机 curl 拉取该单条复现包：
                        </span>
                        <div className="cp-dev-curl-box">{singleCurlCmd}</div>
                      </div>
                    )}

                    {singlePreview && (
                      <pre className="cp-dev-pre" style={{ maxHeight: 200 }}>
                        {singlePreview}
                      </pre>
                    )}
                  </>
                ) : (
                  <p className="cp-dev-empty">选择一条诊断记录后即可构建复现导出包。</p>
                )}
              </aside>
            </div>
          </div>
        )}

        {/* ==================== VIEW 3: TRAJECTORY REPLAY & STEP-K FORK ==================== */}
        {tab === "trajectory" && (
          <TrajectoryReplayTab
            availableModels={availableModels}
            onToast={showToast}
          />
        )}

        {/* ==================== VIEW 4: RSI EXPERIMENT LAB & ONLINE JUDGE ==================== */}
        {tab === "rsi" && (
          <RsiLabTab
            overview={rsiOverview}
            loading={loading}
            onTransition={handleRsiTransition}
            onRefresh={() => void loadOverviewData()}
            onCopyPullCommand={() => {
              void copyText("python scripts/rsi/rsi_cli.py pull").then(() =>
                showToast("已复制 RSI 拉取命令"),
              );
            }}
          />
        )}

        {/* ==================== VIEW 5: FULL-STACK EVAL CONSOLE ==================== */}
        {tab === "eval" && (
          <EvalConsoleTab
            days={days}
            onToast={showToast}
            onBadgeCountChange={setEvalBadgeCount}
          />
        )}

        {/* ==================== VIEW 4: SYSTEM HEALTH & RECENT CALLS ==================== */}
        {tab === "health" && (
          <div className="cp-dev-main-col" data-testid="dev-view-health">
            <div className="cp-dev-kpi-grid">
              <article className="cp-dev-kpi-card">
                <span className="cp-dev-kpi-label">数据库与服务状态</span>
                <strong className="cp-dev-kpi-value">{health?.ok ? "HEALTHY" : "DEGRADED"}</strong>
                <span className="cp-dev-kpi-sub">
                  DB: {health?.database ? "UP" : "DOWN"} · Worker:{" "}
                  {health?.worker?.alive ? "ALIVE" : "INACTIVE"}
                </span>
              </article>

              <article className="cp-dev-kpi-card">
                <span className="cp-dev-kpi-label">业务活跃（匿名去重）</span>
                <strong className="cp-dev-kpi-value cp-dev-tabular">
                  {summary?.business?.active_users?.dau ?? 0} / {summary?.business?.active_users?.wau ?? 0} /{" "}
                  {summary?.business?.active_users?.mau ?? 0}
                </strong>
                <span className="cp-dev-kpi-sub">
                  DAU / WAU / MAU · 会话 {summary?.quality?.sessions ?? 0} · 消息{" "}
                  {summary?.quality?.messages ?? 0}
                </span>
              </article>

              <article className="cp-dev-kpi-card">
                <span className="cp-dev-kpi-label">告警与进程 HTTP 错误</span>
                <strong className="cp-dev-kpi-value">{alerts?.health || "UNKNOWN"}</strong>
                <span className="cp-dev-kpi-sub">
                  HTTP 异常计数 {fmtNum((httpErrors?.total as number) ?? 0)} · 监控器{" "}
                  {alerts?.monitors?.length ?? 0} 项
                </span>
              </article>
            </div>

            <section className="cp-dev-card">
              <div className="cp-dev-card-head">
                <h3>最近模型调用明细（/ops/metrics/recent）</h3>
                <span className="cp-dev-card-sub">包含 TTFT、总耗时、Token、计费口径与 finish_reason</span>
              </div>
              <div className="cp-dev-table-wrap">
                <table className="cp-dev-table">
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>时间</th>
                      <th>类型</th>
                      <th>模型</th>
                      <th>状态</th>
                      <th>TTFT</th>
                      <th>总耗时</th>
                      <th>Tokens</th>
                      <th>计费口径</th>
                      <th>Finish</th>
                    </tr>
                  </thead>
                  <tbody>
                    {recentCalls.length === 0 ? (
                      <tr>
                        <td colSpan={10} className="cp-dev-empty">
                          暂无模型调用明细
                        </td>
                      </tr>
                    ) : (
                      recentCalls.map((c) => (
                        <tr key={c.id}>
                          <td className="cp-dev-tabular">#{c.id}</td>
                          <td className="cp-dev-tabular">{fmtShortTime(c.created_at)}</td>
                          <td>{c.kind}</td>
                          <td>
                            <code>{c.model || "-"}</code>
                          </td>
                          <td>
                            <span className={`cp-dev-status-pill ${c.ok ? "is-ok" : "is-err"}`}>
                              {c.ok ? "OK" : c.error_kind || "ERR"}
                            </span>
                          </td>
                          <td className="cp-dev-tabular">{fmtMs(c.ttft_ms)}</td>
                          <td className="cp-dev-tabular">{fmtMs(c.duration_ms)}</td>
                          <td className="cp-dev-tabular">{fmtNum(c.total_tokens)}</td>
                          <td>
                            <code>{c.cost_basis || "-"}</code>
                          </td>
                          <td>
                            <code>{c.finish_reason || "-"}</code>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        )}
      </main>

      {toast && (
        <div className="cp-dev-toast" role="status" aria-live="polite">
          {toast}
        </div>
      )}
    </div>
  );
}
