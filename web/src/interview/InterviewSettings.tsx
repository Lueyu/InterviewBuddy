import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  api,
  ApiError,
  downloadWorkspaceExport,
  normalizeError,
  type SettingsOverview,
} from "../api/client";
import { useAppState } from "../components/AppState";
import LanguageSelector from "../components/LanguageSelector";
import { canInspectPromptDiagnostics, useWorkspaceSession } from "../components/WorkspaceLogin";
import { useLocale } from "../i18n";
import { useInterviewAppearance, type ThemePreference } from "./appearance";
import { ErrorNotice, type ErrorLike } from "./kit/ErrorNotice";
import { Icon, type IconName } from "./kit/Icon";
import { ConfirmDialog } from "./kit/MotionFeedback";
import { HardwareToggle, LiquidSegmented, TactileButton } from "./kit/TactileControls";
import { useTactileSoundPreference } from "./kit/tactileFeedback";
import { useIsMobile } from "./mobile/useMobileViewport";
import AccountSecuritySection, {
  DeveloperTokensCard,
  OnboardingReplayCard,
} from "./settings/AccountSecuritySection";
import ModelsRegistryPanel from "./settings/ModelsRegistryPanel";
import { DevicesPanel } from "./settings/DevicesPanel";
import { StorageQuotaCard } from "./settings/StorageQuotaCard";

type Label = (zh: string, en: string) => string;

export type SettingsTabId = "models" | "appearance" | "account" | "diagnostics";

const VALID_SETTINGS_TABS: readonly SettingsTabId[] = [
  "models",
  "appearance",
  "account",
  "diagnostics",
] as const;

function resolveActiveTab(searchParams: URLSearchParams): SettingsTabId {
  const raw = (searchParams.get("tab") ?? "").trim().toLowerCase();
  if (raw === "devices") {
    return "account";
  }
  if ((VALID_SETTINGS_TABS as readonly string[]).includes(raw)) {
    return raw as SettingsTabId;
  }
  return "models";
}

type OpsHealth = {
  ok: boolean;
  database: boolean;
  llm?: { configured: boolean; model?: string | null };
  worker?: { alive: boolean; age_seconds?: number | null; last_seen?: string | null };
};

type TraceItem = {
  id: number;
  short_code: string;
  kind: string;
  title: string;
  status: string;
  duration_ms?: number | null;
  span_count?: number;
  fail_reason?: string | null;
  started_at?: string | null;
};

type HealthState =
  | { kind: "loading" }
  | { kind: "ok"; data: OpsHealth }
  | { kind: "restricted" }
  | { kind: "unavailable" };

type TracesState =
  | { kind: "loading" }
  | { kind: "ok"; items: TraceItem[] }
  | { kind: "restricted" }
  | { kind: "unavailable" };

function SettingsCard({
  title,
  detail,
  icon,
  badge,
  actions,
  highlight,
  sectionId,
  children,
}: {
  title: string;
  detail: string;
  icon: IconName;
  badge?: ReactNode;
  actions?: ReactNode;
  highlight?: boolean;
  sectionId?: string;
  children: ReactNode;
}) {
  return (
    <section
      className="ia-settings-card"
      data-section={sectionId}
      data-highlight={highlight ? "true" : undefined}
    >
      <header className="ia-settings-card-head">
        <span className="ia-settings-icon" aria-hidden="true">
          <Icon name={icon} size={18} />
        </span>
        <div className="ia-settings-card-title">
          <div className="ia-settings-card-title-row">
            <h2>{title}</h2>
            {badge}
          </div>
          <p>{detail}</p>
        </div>
        {actions ? <div className="ia-settings-card-actions">{actions}</div> : null}
      </header>
      {children}
    </section>
  );
}

function AccountForm({ label }: { label: Label }) {
  const { setWsOpen } = useAppState();
  const { canSignOut, signOut } = useWorkspaceSession();
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [workspaceSlug, setWorkspaceSlug] = useState("");
  const [isDemoWorkspace, setIsDemoWorkspace] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState<ErrorLike>(null);
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [confirmSlug, setConfirmSlug] = useState("");
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    const controller = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    void api
      .get<SettingsOverview>("/settings/overview", controller?.signal)
      .then((value) => {
        if (!mountedRef.current) return;
        setDisplayName(value.account?.display_name ?? "");
        setEmail(value.account?.email ?? "");
        setWorkspaceSlug(value.workspace?.slug ?? "");
        setIsDemoWorkspace(Boolean(value.workspace?.is_demo));
        setLoaded(true);
      })
      .catch((reason) => {
        if (mountedRef.current && !controller?.signal.aborted) setError(normalizeError(reason));
      });
    return () => {
      mountedRef.current = false;
      controller?.abort();
    };
  }, []);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setMessage("");
    try {
      await api.patch("/settings/account", {
        display_name: displayName.trim(),
        email: email.trim(),
      });
      if (!mountedRef.current) return;
      setMessage(label("账户已保存", "Account saved"));
      window.dispatchEvent(new Event("interview-context-changed"));
    } catch (reason) {
      if (mountedRef.current) setError(normalizeError(reason));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  async function exportData() {
    setBusy(true);
    setError(null);
    setMessage("");
    try {
      const archive = await downloadWorkspaceExport();
      if (!mountedRef.current) return;
      const url = URL.createObjectURL(archive);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "interviewbuddy-workspace.json";
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1_000);
    } catch (reason) {
      if (mountedRef.current) setError(normalizeError(reason));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  async function confirmWorkspaceReset() {
    if (!workspaceSlug || confirmSlug.trim() !== workspaceSlug) {
      setError(
        label(
          `请先输入当前工作区标识「${workspaceSlug}」以确认清空。`,
          `Enter workspace slug "${workspaceSlug}" to confirm deletion.`,
        ),
      );
      setDeleteDialogOpen(false);
      return;
    }
    setBusy(true);
    setError(null);
    setMessage("");
    try {
      await api.del("/settings/workspace", { confirm_slug: workspaceSlug });
      if (!mountedRef.current) return;
      setDeleteDialogOpen(false);
      setConfirmSlug("");
      setMessage(label("工作区已重置并清理。", "Workspace deleted."));
      window.dispatchEvent(new Event("interview-context-changed"));
    } catch (reason) {
      if (mountedRef.current) {
        setDeleteDialogOpen(false);
        setError(normalizeError(reason));
      }
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <SettingsCard
      title={label("个人资料与工作区管理", "Profile & workspace management")}
      icon="user"
      sectionId="account"
      detail={label(
        "管理个人显示资料、切换工作区、导出完整 JSON 数据或重置工作区。",
        "Manage profile details, switch workspaces, export full JSON backups, or reset a workspace.",
      )}
    >
      <ErrorNotice error={error} />
      {loaded ? (
        <form className="ia-settings-form" onSubmit={save}>
          <label>
            {label("显示名称", "Display name")}
            <input
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
              required
            />
          </label>
          <label>
            {label("邮箱", "Email")}
            <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} />
          </label>
          <div className="ia-settings-actions">
            <TactileButton type="submit" variant="primary" disabled={busy}>
              {label("保存账号", "Save account")}
            </TactileButton>
            <TactileButton variant="secondary" onClick={() => setWsOpen(true)}>
              {label("管理工作区", "Manage workspaces")}
            </TactileButton>
            <TactileButton variant="secondary" onClick={() => void exportData()} disabled={busy}>
              {label("导出工作区数据", "Export workspace data")}
            </TactileButton>
            {canSignOut && (
              <TactileButton variant="ghost" onClick={signOut}>
                {label("退出登录", "Sign out")}
              </TactileButton>
            )}
          </div>
          {message && (
            <p role="status" className="ia-settings-inline-status">
              {message}
            </p>
          )}
        </form>
      ) : (
        canSignOut && (
          <div className="ia-settings-actions">
            <TactileButton variant="ghost" onClick={signOut}>
              {label("退出登录", "Sign out")}
            </TactileButton>
          </div>
        )
      )}

      {loaded && workspaceSlug && !isDemoWorkspace && workspaceSlug !== "personal" && (
        <div className="ia-settings-danger-zone" data-testid="workspace-reset-danger-zone">
          <div className="ia-settings-danger-copy">
            <strong>{label("危险操作：删除/重置工作区", "Danger zone: delete workspace")}</strong>
            <p>
              {label(
                `输入当前工作区标识 ${workspaceSlug} 后可级联清空该空间全部本地数据（建议先导出 JSON 备份）。`,
                `Type "${workspaceSlug}" to permanently delete this workspace (export JSON backup first).`,
              )}
            </p>
          </div>
          <div className="ia-settings-danger-controls">
            <input
              type="text"
              value={confirmSlug}
              onChange={(event) => setConfirmSlug(event.target.value)}
              placeholder={workspaceSlug}
              aria-label={label("确认工作区标识", "Confirm workspace slug")}
            />
            <TactileButton
              variant="secondary"
              size="sm"
              disabled={busy || confirmSlug.trim() !== workspaceSlug}
              onClick={() => setDeleteDialogOpen(true)}
            >
              {label("删除此工作区", "Delete workspace")}
            </TactileButton>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={deleteDialogOpen}
        title={label(`确认删除工作区「${workspaceSlug}」？`, `Delete workspace "${workspaceSlug}"?`)}
        description={label(
          "该操作将不可逆地清空此工作区下的对话、题库、记忆与报告。",
          "This permanently deletes all sessions, questions, memories, and reports in this workspace.",
        )}
        confirmLabel={label("确认删除", "Delete")}
        cancelLabel={label("取消", "Cancel")}
        closeLabel={label("关闭对话框", "Close dialog")}
        danger={true}
        onCancel={() => setDeleteDialogOpen(false)}
        onConfirm={() => void confirmWorkspaceReset()}
      />
    </SettingsCard>
  );
}

function DiagnosticsCard({ label }: { label: Label }) {
  const { account, isOwner, isDeveloper, accountTier, activeWorkspace } = useWorkspaceSession();
  const canReadHealth = Boolean(isOwner) && activeWorkspace !== "demo";
  const canReadTraces =
    activeWorkspace !== "demo" &&
    (isDeveloper || accountTier === "developer" || (account === null && isOwner));

  const [health, setHealth] = useState<HealthState>(() =>
    canReadHealth ? { kind: "loading" } : { kind: "restricted" },
  );
  const [traces, setTraces] = useState<TracesState>(() =>
    canReadTraces ? { kind: "loading" } : { kind: "restricted" },
  );
  const [refreshing, setRefreshing] = useState(false);

  const reqSeqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  const loadDiagnostics = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    controllerRef.current = controller;
    const seq = ++reqSeqRef.current;

    if (!canReadHealth && !canReadTraces) {
      setHealth({ kind: "restricted" });
      setTraces({ kind: "restricted" });
      setRefreshing(false);
      return;
    }

    setRefreshing(true);

    const [healthOutcome, tracesOutcome] = await Promise.allSettled([
      canReadHealth
        ? api.get<OpsHealth>("/ops/health", controller?.signal)
        : Promise.resolve(null),
      canReadTraces
        ? api.get<{ items?: TraceItem[] }>("/observatory/traces?limit=5", controller?.signal)
        : Promise.resolve(null),
    ]);

    if (!mountedRef.current || seq !== reqSeqRef.current || controller?.signal.aborted) return;

    if (!canReadHealth) {
      setHealth({ kind: "restricted" });
    } else if (healthOutcome.status === "fulfilled" && healthOutcome.value) {
      setHealth({ kind: "ok", data: healthOutcome.value });
    } else if (
      healthOutcome.status === "rejected" &&
      healthOutcome.reason instanceof ApiError &&
      (healthOutcome.reason.status === 401 || healthOutcome.reason.status === 403)
    ) {
      setHealth({ kind: "restricted" });
    } else {
      setHealth({ kind: "unavailable" });
    }

    if (!canReadTraces) {
      setTraces({ kind: "restricted" });
    } else if (tracesOutcome.status === "fulfilled" && Array.isArray(tracesOutcome.value?.items)) {
      setTraces({ kind: "ok", items: tracesOutcome.value.items });
    } else if (
      tracesOutcome.status === "rejected" &&
      tracesOutcome.reason instanceof ApiError &&
      (tracesOutcome.reason.status === 401 || tracesOutcome.reason.status === 403)
    ) {
      setTraces({ kind: "restricted" });
    } else {
      setTraces({ kind: "unavailable" });
    }

    setRefreshing(false);
  }, [canReadHealth, canReadTraces]);

  useEffect(() => {
    mountedRef.current = true;
    void loadDiagnostics();
    return () => {
      mountedRef.current = false;
      controllerRef.current?.abort();
    };
  }, [loadDiagnostics]);

  function traceStatusKind(status: string): "pass" | "gap" | "partial" {
    if (status === "SUCCESS") return "pass";
    if (status === "FAILED") return "gap";
    return "partial";
  }

  function traceStatusLabel(status: string): string {
    if (status === "SUCCESS") return label("成功", "Success");
    if (status === "FAILED") return label("失败", "Failed");
    return status;
  }

  return (
    <SettingsCard
      title={label("运行诊断与追踪", "Runtime diagnostics & traces")}
      detail={label(
        "检查数据库、模型配置、后台 Worker 心跳与最近执行链路。",
        "Inspect database, LLM readiness, worker heartbeat, and recent execution traces.",
      )}
      icon="chart"
      sectionId="diagnostics"
      actions={
        <TactileButton
          variant="secondary"
          size="sm"
          disabled={refreshing}
          onClick={() => void loadDiagnostics()}
        >
          {refreshing ? label("刷新中…", "Refreshing…") : label("刷新诊断", "Refresh diagnostics")}
        </TactileButton>
      }
    >
      <div className="ia-diag-block">
        {health.kind === "loading" && (
          <p role="status" className="ia-diag-muted">
            {label("正在读取运行健康状态…", "Checking runtime health…")}
          </p>
        )}
        {health.kind === "restricted" && (
          <p className="ia-diag-notice">
            {label(
              "运行健康探测仅对本地所有者开放，当前演示或受限工作区已安全降级。",
              "Runtime health probes are restricted to local owners and are hidden in demo or non-owner workspaces.",
            )}
          </p>
        )}
        {health.kind === "unavailable" && (
          <p className="ia-diag-notice">
            {label(
              "当前无法读取运行健康状态，可稍后点击刷新重试。",
              "Runtime health status is currently unavailable. Try refreshing later.",
            )}
          </p>
        )}
        {health.kind === "ok" && (
          <div className="ia-diag-pills">
            <div className="ia-diag-pill" data-status={health.data.database ? "pass" : "gap"}>
              <span className="ia-diag-pill-label">{label("数据库", "Database")}</span>
              <strong>
                {health.data.database ? label("正常", "Healthy") : label("异常", "Unhealthy")}
              </strong>
            </div>
            <div
              className="ia-diag-pill"
              data-status={health.data.llm?.configured ? "pass" : "partial"}
            >
              <span className="ia-diag-pill-label">{label("模型", "LLM")}</span>
              <strong className={health.data.llm?.model ? "cp-tabular" : undefined}>
                {health.data.llm?.configured
                  ? health.data.llm.model || label("已配置", "Configured")
                  : label("未配置", "Not configured")}
              </strong>
            </div>
            <div
              className="ia-diag-pill"
              data-status={health.data.worker?.alive ? "pass" : "unknown"}
            >
              <span className="ia-diag-pill-label">{label("Worker", "Worker")}</span>
              <strong>
                {health.data.worker?.alive ? label("在线", "Alive") : label("离线", "Offline")}
              </strong>
              {typeof health.data.worker?.age_seconds === "number" && (
                <span className="ia-diag-pill-meta cp-tabular">
                  {label(
                    `${health.data.worker.age_seconds}s 前`,
                    `${health.data.worker.age_seconds}s ago`,
                  )}
                </span>
              )}
            </div>
          </div>
        )}
      </div>

      <div className="ia-diag-block">
        <h3 className="ia-diag-subhead">{label("最近执行追踪", "Recent traces")}</h3>
        {traces.kind === "loading" && (
          <p role="status" className="ia-diag-muted">
            {label("正在读取追踪记录…", "Loading recent traces…")}
          </p>
        )}
        {traces.kind === "restricted" && (
          <p className="ia-diag-notice">
            {label(
              "执行追踪仅对本地所有者或已通过开发者令牌认证的账号开放。",
              "Execution traces are restricted to local owners or accounts signed in with a Developer Token.",
            )}
          </p>
        )}
        {traces.kind === "unavailable" && (
          <p className="ia-diag-notice">
            {label(
              "当前工作区暂时无法读取执行追踪记录。",
              "Recent execution traces are currently unavailable for this workspace.",
            )}
          </p>
        )}
        {traces.kind === "ok" &&
          (traces.items.length > 0 ? (
            <ul className="ia-diag-traces">
              {traces.items.map((item) => (
                <li key={item.id} className="ia-diag-trace-row">
                  <div className="ia-diag-trace-main">
                    <span className="ia-diag-trace-code cp-tabular">{item.short_code}</span>
                    <span className="ia-diag-trace-title">{item.title || item.kind}</span>
                    <span className="ia-diag-trace-kind">{item.kind}</span>
                  </div>
                  <div className="ia-diag-trace-meta">
                    <span
                      className="ia-diag-trace-status"
                      data-status={traceStatusKind(item.status)}
                    >
                      {traceStatusLabel(item.status)}
                    </span>
                    {typeof item.duration_ms === "number" && (
                      <span className="ia-diag-trace-metric cp-tabular">
                        {`${item.duration_ms} ms`}
                      </span>
                    )}
                    {typeof item.span_count === "number" && (
                      <span className="ia-diag-trace-metric cp-tabular">
                        {label(
                          `${item.span_count} 个跨度`,
                          `${item.span_count} ${item.span_count === 1 ? "span" : "spans"}`,
                        )}
                      </span>
                    )}
                  </div>
                  {item.fail_reason && <p className="ia-diag-trace-fail">{item.fail_reason}</p>}
                </li>
              ))}
            </ul>
          ) : (
            <p className="ia-diag-muted">
              {label(
                "当前工作区暂无执行追踪记录。",
                "No recent traces recorded in this workspace.",
              )}
            </p>
          ))}
      </div>

      <div className="ia-diag-otel-slot" data-slot="otel-export">
        <span className="ia-diag-otel-tag cp-tabular">OpenTelemetry</span>
        <p>
          {label(
            "OpenTelemetry 追踪接入位已预留，接入 OTel Exporter 后将在此展示跨度瀑布图与链路指标。",
            "OpenTelemetry trace slot reserved — span waterfalls and exporter metrics will land here once an OTel Exporter is enabled.",
          )}
        </p>
      </div>
    </SettingsCard>
  );
}

export default function InterviewSettings() {
  const english = useLocale() === "en";
  const isMobile = useIsMobile();
  const label: Label = (zh, en) => (english ? en : zh);
  const { preference, setPreference } = useInterviewAppearance();
  const { soundEnabled, setSoundEnabled } = useTactileSoundPreference();
  const [searchParams, setSearchParams] = useSearchParams();

  const { isOwner, isDeveloper, accountTier, activeWorkspace } = useWorkspaceSession();
  const canInspectDiagnostics = canInspectPromptDiagnostics({
    isOwner,
    isDeveloper,
    accountTier,
    activeWorkspace,
  });

  const rawTab = resolveActiveTab(searchParams);
  const activeTab: SettingsTabId =
    rawTab === "diagnostics" && !canInspectDiagnostics ? "models" : rawTab;
  const highlightLlmTest =
    searchParams.get("testLlm") === "1" || searchParams.get("focus") === "llm";
  const asrDefaultOpen =
    searchParams.get("focus") === "asr" ||
    (typeof window !== "undefined" && window.location?.hash === "#asr");
  const ttsDefaultOpen =
    searchParams.get("focus") === "tts" ||
    (typeof window !== "undefined" && window.location?.hash === "#tts");

  const navItems: ReadonlyArray<{
    id: SettingsTabId;
    icon: IconName;
    zh: string;
    en: string;
    zhMobile: string;
    enMobile: string;
  }> = [
    { id: "models", icon: "model", zh: "模型与多模态", en: "Models & Multimodal", zhMobile: "模型", enMobile: "Models" },
    { id: "appearance", icon: "settings", zh: "界面与偏好", en: "Appearance & Preferences", zhMobile: "外观", enMobile: "Look" },
    { id: "account", icon: "user", zh: "账号与工作区", en: "Account & Workspaces", zhMobile: "账号", enMobile: "Account" },
    ...(canInspectDiagnostics
      ? [{ id: "diagnostics" as const, icon: "chart" as const, zh: "系统诊断与开发者", en: "Diagnostics & Developer", zhMobile: "诊断", enMobile: "Diag" }]
      : []),
  ];

  const themeOptions = [
    { value: "light" as ThemePreference, label: label("浅色", "Light") },
    { value: "dark" as ThemePreference, label: label("深色", "Dark") },
    { value: "system" as ThemePreference, label: label("跟随系统", "System") },
  ] as const;

  function selectTab(nextTab: SettingsTabId) {
    const next = new URLSearchParams(searchParams);
    next.set("tab", nextTab);
    if (nextTab !== "models") {
      next.delete("testLlm");
      next.delete("focus");
    }
    setSearchParams(next, { replace: true });
  }

  return (
    <div className="ia-settings">
      <header className="ia-settings-heading">
        <h1>{label("设置", "Settings")}</h1>
        <p>
          {label(
            "集中配置多模型连接池、界面偏好、本地账号工作区与运行诊断。",
            "Configure your multi-model provider pool, appearance preferences, local account workspaces, and runtime diagnostics.",
          )}
        </p>
        <div className="ib-v5-pill-strip">
          <Link to="/plugins" className="ia-secondary" data-testid="settings-plugins-link">
            {label("能力包与本地设备管控台 →", "Packs & Local Devices Console →")}
          </Link>
          <Link to="/twin" className="ia-secondary" data-testid="settings-twin-link">
            {label("分身眼中的你 · 数字分身 & JD 战场 →", "Digital Twin & JD Battleground →")}
          </Link>
        </div>
      </header>

      <div className="ia-settings-layout" data-testid="settings-two-level-layout">
        <nav
          className="ia-settings-nav"
          aria-label={label("设置分类导航", "Settings categories")}
          data-testid="settings-secondary-nav"
        >
          <div className="ia-settings-tablist" role="tablist">
            {navItems.map((item) => {
              const selected = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  data-tab={item.id}
                  data-testid={`settings-tab-${item.id}`}
                  className={`ia-settings-nav-btn${selected ? " is-active" : ""}`}
                  onClick={() => selectTab(item.id)}
                >
                  <span className="ia-settings-nav-icon" aria-hidden="true">
                    <Icon name={item.icon} size={16} />
                  </span>
                  <span className="ia-settings-nav-label">
                    {isMobile ? label(item.zhMobile, item.enMobile) : label(item.zh, item.en)}
                  </span>
                </button>
              );
            })}
          </div>
        </nav>

        <div
          className="ia-settings-content"
          role="tabpanel"
          data-active-tab={activeTab}
          data-testid={`settings-panel-${activeTab}`}
        >
          {activeTab === "models" && (
            <ModelsRegistryPanel
              highlightTest={highlightLlmTest}
              asrDefaultOpen={asrDefaultOpen}
              ttsDefaultOpen={ttsDefaultOpen}
            />
          )}

          {activeTab === "appearance" && (
            <div className="ia-settings-panel-stack">
              <SettingsCard
                title={label("界面偏好", "Appearance")}
                detail={label("应用于工作台和正式考试。", "Applies to the workspace and exams.")}
                icon="settings"
                sectionId="appearance"
              >
                <div className="ia-settings-appearance">
                  <LiquidSegmented<ThemePreference>
                    value={preference}
                    onChange={setPreference}
                    ariaLabel={label("显示模式", "Appearance mode")}
                    options={themeOptions}
                  />
                  <LanguageSelector />
                </div>
                <div className="cp-tactile-pref-row">
                  <div className="cp-tactile-pref-copy">
                    <label htmlFor="cp-tactile-sound-toggle">
                      {label("精密硬件微声与触感反馈", "Precision tactile & micro-sound feedback")}
                    </label>
                    <p>
                      {label(
                        "旋转刻度盘、拨动开关与滑动游标时播放轻微机械咔嗒声（移动端同步触发震动）。",
                        "Play subtle mechanical ticks on dials, switches, and vernier sliders (with haptics on mobile).",
                      )}
                    </p>
                  </div>
                  <HardwareToggle
                    id="cp-tactile-sound-toggle"
                    checked={soundEnabled}
                    onChange={setSoundEnabled}
                    tactile={false}
                    label={label(
                      "精密硬件微声与触感反馈",
                      "Precision tactile & micro-sound feedback",
                    )}
                  />
                </div>
              </SettingsCard>
              <OnboardingReplayCard />
            </div>
          )}

          {activeTab === "account" && (
            <div className="ia-settings-panel-stack">
              <DevicesPanel />
              <StorageQuotaCard />
              <AccountSecuritySection showOnboarding={false} />
              <AccountForm label={label} />
            </div>
          )}

          {activeTab === "diagnostics" && (
            <div className="ia-settings-panel-stack">
              <DiagnosticsCard label={label} />
              <DeveloperTokensCard />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
