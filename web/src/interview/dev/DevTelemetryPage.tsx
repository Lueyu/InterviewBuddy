import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  devTelemetryApi,
  type CognitiveHealthData,
  type HarnessTriageData,
  type OpsTraceDetailData,
  type RsiExperimentStatus,
  type RsiImplicitFeedbackData,
  type RsiLedgerData,
  type RsiOverviewData,
  type SystemStabilityData,
} from "../../api/devTelemetry";
import { evalTelemetryApi, type EvalFeedbackSnapshot } from "../../api/evalTelemetry";
import { useOptionalInterviewAppearance } from "../appearance";
import { CognitiveMemoryRagTab } from "./CognitiveMemoryRagTab";
import {
  copyText,
  DEV_TAB_META,
  triggerBlobDownload,
  WINDOW_OPTIONS,
  type DevTab,
} from "./devTelemetryHelpers";
import { HarnessTriageTab } from "./HarnessTriageTab";
import { RsiLabTab, type RsiCreatePayload } from "./RsiLabTab";
import { SystemStabilityTab } from "./SystemStabilityTab";
import { TraceInspectorTab, type TraceSubView } from "./TraceInspectorTab";
import { TraceSlideOverDrawer } from "./TraceSlideOverDrawer";
import "./devTelemetry.css";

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

  const [searchParams, setSearchParams] = useSearchParams();
  const validTab = (v: string | null): DevTab => (v === "harness" || v === "cognitive" || v === "traces" || v === "stability" || v === "rsi" ? v : "harness");
  const validSub = (v: string | null): TraceSubView => (v === "waterfall" || v === "context" || v === "fork" ? v : "waterfall");
  const validDays = (v: string | null): number => (WINDOW_OPTIONS.includes(Number(v) as (typeof WINDOW_OPTIONS)[number]) ? Number(v) : 14);
  const [tab, setTabState] = useState<DevTab>(() => validTab(searchParams.get("tab")));
  const [days, setDaysState] = useState<number>(() => validDays(searchParams.get("days")));
  const [modelFilter, setModelFilterState] = useState<string>(() => searchParams.get("model") || "all");
  const [includeExpectedGuard, setIncludeExpectedGuard] = useState<boolean>(false);
  const [modelOptions, setModelOptions] = useState<string[]>([]);
  const syncUrl = useCallback(
    (patch: Record<string, string | null>, replace = true) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          for (const [k, v] of Object.entries(patch)) {
            if (v === null || v === "" || v === "all") next.delete(k);
            else next.set(k, v);
          }
          return next;
        },
        { replace },
      );
    },
    [setSearchParams],
  );

  // Tab 1: Harness Triage
  const [harnessData, setHarnessData] = useState<HarnessTriageData | null>(null);
  const [harnessLoading, setHarnessLoading] = useState<boolean>(false);
  const [harnessError, setHarnessError] = useState<string | null>(null);

  // Tab 2: Cognitive Health (Memory & RAG)
  const [cognitiveData, setCognitiveData] = useState<CognitiveHealthData | null>(null);
  const [cognitiveLoading, setCognitiveLoading] = useState<boolean>(false);
  const [cognitiveError, setCognitiveError] = useState<string | null>(null);

  // Tab 3: Trace Inspector handoff state
  const [traceInitialRef, setTraceInitialRef] = useState<string | null>(() => searchParams.get("trace"));
  const [traceInitialSubView, setTraceInitialSubView] = useState<TraceSubView>(() => validSub(searchParams.get("sub")));
  const [traceInitialTrajectoryId, setTraceInitialTrajectoryId] = useState<number | null>(null);

  const selectTab = useCallback(
    (nextTab: DevTab) => {
      if (nextTab === "traces") {
        setTraceInitialRef(null);
        setTraceInitialSubView("waterfall");
        setTraceInitialTrajectoryId(null);
      }
      setTabState(nextTab);
      syncUrl({ tab: nextTab === "harness" ? null : nextTab, trace: null, sub: null }, false);
    },
    [syncUrl],
  );

  const selectDays = useCallback(
    (nextDays: number) => {
      setDaysState(nextDays);
      setModelOptions([]);
      syncUrl({ days: nextDays === 14 ? null : String(nextDays) }, true);
    },
    [syncUrl],
  );

  const selectModelFilter = useCallback(
    (nextModel: string) => {
      setModelFilterState(nextModel);
      syncUrl({ model: nextModel === "all" ? null : nextModel }, true);
    },
    [syncUrl],
  );

  // Tab 4: System Stability & Concurrency
  const [stabilityData, setStabilityData] = useState<SystemStabilityData | null>(null);
  const [stabilityLoading, setStabilityLoading] = useState<boolean>(false);
  const [stabilityError, setStabilityError] = useState<string | null>(null);

  // Tab 5: RSI Evolution & Absorbed Feedback Queue
  const [rsiOverview, setRsiOverview] = useState<RsiOverviewData | null>(null);
  const [rsiLedger, setRsiLedger] = useState<RsiLedgerData | null>(null);
  const [implicitFeedback, setImplicitFeedback] = useState<RsiImplicitFeedbackData | null>(null);
  const [rsiLoading, setRsiLoading] = useState<boolean>(false);
  const [rsiError, setRsiError] = useState<string | null>(null);
  const [feedbackRows, setFeedbackRows] = useState<EvalFeedbackSnapshot[]>([]);
  const [feedbackStatusFilter, setFeedbackStatusFilter] = useState<string>("NEW");
  const [feedbackLoading, setFeedbackLoading] = useState<boolean>(false);
  const [feedbackError, setFeedbackError] = useState<string | null>(null);
  const [busyFeedbackIds, setBusyFeedbackIds] = useState<Set<number>>(new Set());
  const feedbackReqSeqRef = useRef<number>(0);

  // Per-tab AbortControllers to eliminate stale-response race overwrites
  const harnessCtrl = useRef<AbortController | null>(null);
  const cognitiveCtrl = useRef<AbortController | null>(null);
  const stabilityCtrl = useRef<AbortController | null>(null);
  const rsiCtrl = useRef<AbortController | null>(null);

  // Global Slide-Over Trace Drawer
  const [drawerTraceRef, setDrawerTraceRef] = useState<string | null>(null);
  const [drawerDetail, setDrawerDetail] = useState<OpsTraceDetailData | null>(null);
  const [drawerLoading, setDrawerLoading] = useState<boolean>(false);
  const [drawerError, setDrawerError] = useState<string | null>(null);
  const drawerCtrl = useRef<AbortController | null>(null);

  const [exportBusy, setExportBusy] = useState<boolean>(false);
  const [toast, setToast] = useState<string | null>(null);

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    setTimeout(() => {
      setToast((cur) => (cur === msg ? null : cur));
    }, 2600);
  }, []);

  // Load Tab 1 Harness Triage (abort-guarded)
  const loadHarness = useCallback(async () => {
    harnessCtrl.current?.abort();
    const ctrl = new AbortController();
    harnessCtrl.current = ctrl;
    setHarnessLoading(true);
    setHarnessError(null);
    try {
      const res = await devTelemetryApi.harnessTriage(
        {
          days,
          model: modelFilter !== "all" ? modelFilter : undefined,
          include_expected_guard: includeExpectedGuard,
        },
        ctrl.signal,
      );
      if (ctrl.signal.aborted) return;
      setHarnessData(res);
      const discovered = new Set<string>(res.available_models ?? []);
      for (const cl of res.tool_triage?.clusters ?? []) {
        for (const m of cl.models ?? []) {
          if (m.model) discovered.add(m.model);
        }
      }
      for (const b of res.context_and_routing?.break_samples ?? []) {
        if (b.model) discovered.add(b.model);
      }
      if (discovered.size > 0) {
        setModelOptions((prev) => Array.from(new Set([...prev, ...discovered])).sort());
      }
    } catch (err) {
      if (ctrl.signal.aborted || (err as Error)?.name === "AbortError") return;
      setHarnessError(err instanceof Error ? err.message : "加载 Harness 排障数据失败");
    } finally {
      if (!ctrl.signal.aborted) setHarnessLoading(false);
    }
  }, [days, modelFilter, includeExpectedGuard]);

  // Load Tab 2 Cognitive Health (abort-guarded)
  const loadCognitive = useCallback(async () => {
    cognitiveCtrl.current?.abort();
    const ctrl = new AbortController();
    cognitiveCtrl.current = ctrl;
    setCognitiveLoading(true);
    setCognitiveError(null);
    try {
      const res = await devTelemetryApi.cognitiveHealth(days, ctrl.signal);
      if (ctrl.signal.aborted) return;
      setCognitiveData(res);
    } catch (err) {
      if (ctrl.signal.aborted || (err as Error)?.name === "AbortError") return;
      setCognitiveError(err instanceof Error ? err.message : "加载记忆与检索数据失败");
    } finally {
      if (!ctrl.signal.aborted) setCognitiveLoading(false);
    }
  }, [days]);

  // Load Tab 4 System Stability (abort-guarded)
  const loadStability = useCallback(async () => {
    stabilityCtrl.current?.abort();
    const ctrl = new AbortController();
    stabilityCtrl.current = ctrl;
    setStabilityLoading(true);
    setStabilityError(null);
    try {
      const res = await devTelemetryApi.systemStability(days, ctrl.signal);
      if (ctrl.signal.aborted) return;
      setStabilityData(res);
      const models = (res.providers ?? []).flatMap((p) => p.top_models ?? []).filter(Boolean);
      if (models.length > 0) {
        setModelOptions((prev) => Array.from(new Set([...prev, ...models])).sort());
      }
    } catch (err) {
      if (ctrl.signal.aborted || (err as Error)?.name === "AbortError") return;
      setStabilityError(err instanceof Error ? err.message : "加载系统稳定性与并发数据失败");
    } finally {
      if (!ctrl.signal.aborted) setStabilityLoading(false);
    }
  }, [days]);

  // Load Feedback Snapshots independently (race-safe sequence guard)
  const loadFeedbackOnly = useCallback(async (statusVal: string) => {
    const seq = ++feedbackReqSeqRef.current;
    setFeedbackLoading(true);
    setFeedbackError(null);
    try {
      const res = await evalTelemetryApi.listFeedbackSnapshots({
        status: statusVal,
        limit: 50,
      });
      if (seq !== feedbackReqSeqRef.current) return;
      setFeedbackRows(res.items ?? []);
    } catch (err) {
      if (seq !== feedbackReqSeqRef.current) return;
      setFeedbackRows([]);
      setFeedbackError(err instanceof Error ? `反馈加载失败：${err.message}` : "反馈加载失败");
    } finally {
      if (seq === feedbackReqSeqRef.current) {
        setFeedbackLoading(false);
      }
    }
  }, []);

  // Load Tab 5 RSI Evolution (overview already carries implicit_feedback; no heavyweight /ops/metrics/summary call)
  const loadRsi = useCallback(async () => {
    rsiCtrl.current?.abort();
    const ctrl = new AbortController();
    rsiCtrl.current = ctrl;
    setRsiLoading(true);
    setRsiError(null);
    try {
      const [ovRes, ledRes] = await Promise.allSettled([
        devTelemetryApi.rsiOverview(days, ctrl.signal),
        devTelemetryApi.rsiLedger(30, ctrl.signal),
      ]);
      if (ctrl.signal.aborted) return;
      if (ovRes.status === "fulfilled") {
        setRsiOverview(ovRes.value);
        if (ovRes.value.implicit_feedback) {
          setImplicitFeedback(ovRes.value.implicit_feedback);
        }
      } else {
        const reason = ovRes.reason;
        if ((reason as Error)?.name !== "AbortError") {
          setRsiError(reason instanceof Error ? reason.message : "加载 RSI 概览数据失败");
        }
      }
      if (ledRes.status === "fulfilled") {
        setRsiLedger(ledRes.value);
      }
    } finally {
      if (!ctrl.signal.aborted) setRsiLoading(false);
    }
  }, [days]);

  useEffect(() => {
    return () => {
      harnessCtrl.current?.abort();
      cognitiveCtrl.current?.abort();
      stabilityCtrl.current?.abort();
      rsiCtrl.current?.abort();
      drawerCtrl.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (tab === "harness") void loadHarness();
  }, [tab, loadHarness]);

  useEffect(() => {
    if (tab === "cognitive") void loadCognitive();
  }, [tab, loadCognitive]);

  useEffect(() => {
    if (tab === "stability") void loadStability();
  }, [tab, loadStability]);

  useEffect(() => {
    if (tab === "rsi") void loadRsi();
  }, [tab, loadRsi]);

  useEffect(() => {
    if (tab === "rsi") void loadFeedbackOnly(feedbackStatusFilter);
  }, [tab, feedbackStatusFilter, loadFeedbackOnly]);

  // Global Slide-Over Trace Drawer loader
  const openTraceDrawer = useCallback((traceRef: string) => {
    drawerCtrl.current?.abort();
    const ctrl = new AbortController();
    drawerCtrl.current = ctrl;
    setDrawerTraceRef(traceRef);
    setDrawerDetail(null);
    setDrawerError(null);
    setDrawerLoading(true);
    void devTelemetryApi
      .getTraceDetail(traceRef, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) setDrawerDetail(res);
      })
      .catch((err) => {
        if ((err as Error)?.name === "AbortError") return;
        setDrawerError(err instanceof Error ? err.message : "加载 Trace 详情失败");
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setDrawerLoading(false);
      });
  }, []);

  const closeTraceDrawer = useCallback(() => {
    drawerCtrl.current?.abort();
    setDrawerTraceRef(null);
    setDrawerDetail(null);
    setDrawerError(null);
  }, []);

  const handleOpenFullTrace = useCallback(
    (traceRef: string, subView: TraceSubView = "waterfall", trajectoryId: number | null = null) => {
      closeTraceDrawer();
      setTraceInitialRef(traceRef);
      setTraceInitialSubView(subView);
      setTraceInitialTrajectoryId(trajectoryId);
      setTabState("traces");
      syncUrl({ tab: "traces", trace: traceRef, sub: subView === "waterfall" ? null : subView }, false);
    },
    [closeTraceDrawer, syncUrl],
  );

  // Single-click Redacted Diagnostics Bundle Export
  const handleQuickExport = useCallback(async () => {
    setExportBusy(true);
    try {
      const blob = await devTelemetryApi.exportBundleBlob({
        format: "json",
        days,
        model: modelFilter !== "all" ? modelFilter : undefined,
      });
      triggerBlobDownload(blob, `interviewbuddy-triage-${days}d.json`);
      showToast("已导出脱敏排障包");
    } catch {
      showToast("导出脱敏排障包失败");
    } finally {
      setExportBusy(false);
    }
  }, [days, modelFilter, showToast]);

  const handleTransitionExperiment = useCallback(
    async (expId: number, targetStatus: RsiExperimentStatus, reason?: string) => {
      try {
        await devTelemetryApi.transitionRsiExperiment(expId, { target_status: targetStatus, reason });
        showToast(`实验 #${expId} 状态已更新`);
        await loadRsi();
      } catch (err) {
        const msg = err instanceof Error ? err.message : "实验状态流转失败";
        showToast(`实验 #${expId} 操作失败：${msg}`);
        throw err;
      }
    },
    [loadRsi, showToast],
  );

  const handleCreateExperiment = useCallback(
    async (payload: RsiCreatePayload) => {
      await devTelemetryApi.createRsiExperiment({
        slug: payload.slug,
        tier: payload.tier,
        target_domain: payload.target_domain,
        hypothesis: payload.hypothesis,
        override_payload: payload.override_payload,
        release_sha: payload.release_sha,
        baseline_release_sha: payload.baseline_release_sha,
        prev_backup_dir: payload.prev_backup_dir,
      });
      showToast(`已创建灰度实验 ${payload.slug}`);
      await loadRsi();
    },
    [loadRsi, showToast],
  );

  const handleCopyPullCommand = useCallback(() => {
    const cmd = `python scripts/rsi/rsi_cli.py pull --days ${days}`;
    void copyText(cmd).then((ok) => showToast(ok ? "已复制 rsi_cli pull 命令" : cmd));
  }, [days, showToast]);

  const handleUpdateFeedbackStatus = useCallback(
    async (id: number, status: "RESOLVED" | "DISMISSED") => {
      setBusyFeedbackIds((prev) => new Set(prev).add(id));
      try {
        await evalTelemetryApi.patchFeedbackSnapshot(id, { status });
        setFeedbackRows((prev) =>
          feedbackStatusFilter === "NEW"
            ? prev.filter((r) => r.id !== id)
            : prev.map((r) => (r.id === id ? { ...r, status } : r)),
        );
        setRsiOverview((prev) =>
          prev?.flywheel_stages?.stage1_signals
            ? {
                ...prev,
                flywheel_stages: {
                  ...prev.flywheel_stages,
                  stage1_signals: {
                    ...prev.flywheel_stages.stage1_signals,
                    open_user_feedback_total: Math.max(0, (prev.flywheel_stages.stage1_signals.open_user_feedback_total ?? 0) - 1),
                  },
                },
              }
            : prev,
        );
        showToast(status === "RESOLVED" ? "反馈已标记为已处理" : "反馈已忽略");
      } catch {
        showToast("更新反馈状态失败");
      } finally {
        setBusyFeedbackIds((prev) => {
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
      }
    },
    [feedbackStatusFilter, showToast],
  );

  return (
    <div
      className="cp-dev-shell"
      data-dev-theme={isDark ? "dark" : "light"}
      data-testid="dev-telemetry-page"
    >
      {/* Unified 52px Editorial Topbar */}
      <header className="cp-dev-topbar">
        <div className="cp-dev-topbar-left">
          <Link to="/chat" className="cp-dev-back-btn" data-testid="dev-back-to-workspace">
            ← <span className="cp-dev-desktop-only">工作台</span>
          </Link>
          <h1 className="cp-dev-brand-title">
            观测<span className="cp-dev-desktop-only">与排障</span>台
          </h1>

          <nav className="cp-dev-nav-tabs cp-dev-desktop-nav" role="tablist" aria-label="观测排障主视图">
            {DEV_TAB_META.map((t) => (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={tab === t.id}
                className={`cp-dev-nav-tab ${tab === t.id ? "is-active" : ""}`}
                data-testid={`dev-tab-${t.id}`}
                onClick={() => selectTab(t.id)}
              >
                {t.label}
              </button>
            ))}
          </nav>
        </div>

        <div className="cp-dev-topbar-right">
          <div className="cp-dev-win-group" role="group" aria-label="时间窗口">
            {WINDOW_OPTIONS.map((w) => (
              <button
                key={w}
                type="button"
                className={`cp-dev-win-btn cp-dev-tabular ${days === w ? "is-active" : ""}`}
                data-testid={`dev-window-${w}d`}
                onClick={() => selectDays(w)}
              >
                {w === 1 ? "24h" : `${w}d`}
              </button>
            ))}
          </div>

          <select
            className="cp-dev-model-select cp-dev-desktop-only"
            aria-label="按模型筛选"
            value={modelFilter}
            disabled={tab !== "harness" && tab !== "traces"}
            title={tab !== "harness" && tab !== "traces" ? "模型筛选仅作用于「Harness 排障」与「Trace 现场」" : "按模型筛选"}
            data-testid="dev-model-filter"
            onChange={(e) => selectModelFilter(e.target.value)}
          >
            <option value="all">全部模型</option>
            {modelOptions.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>

          <button
            type="button"
            className="cp-dev-btn cp-dev-theme-btn"
            data-testid="dev-theme-toggle"
            onClick={toggleDevTheme}
          >
            {isDark ? "日间" : "夜间"}
          </button>
        </div>
      </header>

      {/* Mobile 5-Tab Bar (<= 768px) */}
      <nav className="cp-dev-mobile-tabs" role="tablist" aria-label="移动端观测导航">
        {DEV_TAB_META.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            className={`cp-dev-mobile-tab ${tab === t.id ? "is-active" : ""}`}
            data-testid={`dev-mobile-tab-${t.id}`}
            onClick={() => selectTab(t.id)}
          >
            {t.mobileLabel}
          </button>
        ))}
      </nav>

      {/* Main Content Container */}
      <main className="cp-dev-content">
        {tab === "harness" && (
          <HarnessTriageTab
            data={harnessData}
            loading={harnessLoading}
            error={harnessError}
            includeExpectedGuard={includeExpectedGuard}
            onToggleExpectedGuard={() => setIncludeExpectedGuard((v) => !v)}
            onRetry={() => void loadHarness()}
            onExportBundle={() => void handleQuickExport()}
            exportBusy={exportBusy}
            onOpenTrace={openTraceDrawer}
            onOpenStability={() => selectTab("stability")}
          />
        )}

        {tab === "cognitive" && (
          <CognitiveMemoryRagTab
            data={cognitiveData}
            loading={cognitiveLoading}
            error={cognitiveError}
            onRetry={() => void loadCognitive()}
            onOpenTrace={openTraceDrawer}
          />
        )}

        {tab === "traces" && (
          <TraceInspectorTab
            days={days}
            modelFilter={modelFilter}
            availableModels={modelOptions}
            initialTraceRef={traceInitialRef}
            initialSubView={traceInitialSubView}
            initialTrajectoryId={traceInitialTrajectoryId}
            onToast={showToast}
          />
        )}

        {tab === "stability" && (
          <SystemStabilityTab
            data={stabilityData}
            loading={stabilityLoading}
            error={stabilityError}
            onRetry={() => void loadStability()}
            onOpenTrace={openTraceDrawer}
          />
        )}

        {tab === "rsi" && (
          <RsiLabTab
            overview={rsiOverview}
            ledger={rsiLedger}
            implicitFeedback={implicitFeedback}
            loading={rsiLoading}
            error={rsiError}
            days={days}
            feedbackItems={feedbackRows}
            feedbackStatusFilter={feedbackStatusFilter}
            onFeedbackStatusFilterChange={setFeedbackStatusFilter}
            onRefreshFeedback={() => void loadFeedbackOnly(feedbackStatusFilter)}
            feedbackLoading={feedbackLoading}
            feedbackError={feedbackError}
            busyFeedbackIds={busyFeedbackIds}
            onUpdateFeedbackStatus={handleUpdateFeedbackStatus}
            onOpenTrace={openTraceDrawer}
            onToast={showToast}
            onTransition={handleTransitionExperiment}
            onCreateExperiment={handleCreateExperiment}
            onRefresh={() => void loadRsi()}
            onCopyPullCommand={handleCopyPullCommand}
          />
        )}
      </main>

      {/* Global Opaque Slide-Over Trace Drawer */}
      <TraceSlideOverDrawer
        traceRef={drawerTraceRef}
        detail={drawerDetail}
        loading={drawerLoading}
        error={drawerError}
        onClose={closeTraceDrawer}
        onRetry={() => drawerTraceRef && openTraceDrawer(drawerTraceRef)}
        onOpenFullTrace={handleOpenFullTrace}
      />

      {toast && (
        <div className="cp-dev-toast" role="status" aria-live="polite">
          {toast}
        </div>
      )}
    </div>
  );
}
