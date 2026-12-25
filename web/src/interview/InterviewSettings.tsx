import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  api,
  ApiError,
  downloadWorkspaceExport,
  normalizeError,
} from "../api/client";
import LanguageSelector from "../components/LanguageSelector";
import { canOpenWorkspaceDiagnostics, useWorkspaceSession } from "../components/WorkspaceLogin";
import { useLocale } from "../i18n";
import { useAppQuery } from "../query/client";
import { settingsOverviewQuery } from "../query/keys";
import { useInterviewAppearance, type ThemePreference } from "./appearance";
import { ErrorNotice, type ErrorLike } from "./kit/ErrorNotice";
import { Icon, type IconName } from "./kit/Icon";
import { HardwareToggle, LiquidSegmented, TactileButton } from "./kit/TactileControls";
import { useTactileSoundPreference } from "./kit/tactileFeedback";
import { useIsMobile } from "./mobile/useMobileViewport";
import AccountSecuritySection, {
  DeveloperTokensCard,
  OnboardingReplayCard,
} from "./settings/AccountSecuritySection";
import { DevicesPanel } from "./settings/DevicesPanel";
import ModelsRegistryPanel from "./settings/ModelsRegistryPanel";
import { StorageQuotaCard } from "./settings/StorageQuotaCard";
import { oppositeTrackRegisterPath, usePackCapabilities } from "./packCapabilities";
import { ALLOWED_SETTINGS_FOCUS, ALLOWED_SETTINGS_TABS, type SettingsFocusId, type SettingsTabId } from "./routes";

export type { SettingsTabId } from "./routes";

type Label = (zh: string, en: string) => string;

const VALID_SETTINGS_TABS: readonly SettingsTabId[] = ALLOWED_SETTINGS_TABS;

function resolveActiveTab(searchParams: URLSearchParams): SettingsTabId {
  const raw = (searchParams.get("tab") ?? "").trim().toLowerCase();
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
  const { canSignOut, signOut } = useWorkspaceSession();
  const overviewQuery = useAppQuery(settingsOverviewQuery());
  const [displayName, setDisplayName] = useState(() => overviewQuery.data?.account?.display_name ?? "");
  const [email, setEmail] = useState(() => overviewQuery.data?.account?.email ?? "");
  const syncedAccountRef = useRef<boolean>(Boolean(overviewQuery.data));
  const loaded = Boolean(overviewQuery.data);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [saveError, setSaveError] = useState<ErrorLike>(null);
  const error: ErrorLike = saveError ?? (overviewQuery.error ? normalizeError(overviewQuery.error) : null);
  const setError = setSaveError;
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!overviewQuery.data || syncedAccountRef.current) return;
    syncedAccountRef.current = true;
    setDisplayName(overviewQuery.data.account?.display_name ?? "");
    setEmail(overviewQuery.data.account?.email ?? "");
  }, [overviewQuery.data]);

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
      anchor.download = "interviewbuddy-account-export.json";
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1_000);
    } catch (reason) {
      if (mountedRef.current) setError(normalizeError(reason));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <SettingsCard
      title={label("个人资料与数据", "Profile & data")}
      icon="user"
      sectionId="account"
      detail={label(
        "管理个人显示资料、导出完整 JSON 学习数据或退出登录。",
        "Manage profile details, export full JSON backups, or sign out.",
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
              {label("保存资料", "Save profile")}
            </TactileButton>
            <TactileButton variant="secondary" onClick={() => void exportData()} disabled={busy}>
              {label("导出个人数据 (JSON)", "Export personal data (JSON)")}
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
    </SettingsCard>
  );
}

function DiagnosticsCard({ label }: { label: Label }) {
  const { isOwner, isDeveloper, accountTier } = useWorkspaceSession();
  const canReadHealth = Boolean(isOwner);
  const canReadTraces = Boolean(isOwner || isDeveloper || accountTier === "developer");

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
      detail={canReadHealth ? label(
        "检查数据库、模型配置、后台 Worker 心跳与最近执行链路。",
        "Inspect database, LLM readiness, worker heartbeat, and recent execution traces.",
      ) : label("查看最近的执行记录与耗时。", "Review recent traces and their duration.")}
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
              "只有实例管理员可查看运行健康状态。",
              "Only the instance owner can view runtime health.",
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
              "当前暂时无法读取执行追踪记录。",
              "Recent execution traces are currently unavailable.",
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
                "暂无执行追踪记录。",
                "No recent traces recorded yet.",
              )}
            </p>
          ))}
      </div>

      {isOwner && (
        <div className="ia-diag-otel-slot" data-slot="otel-export">
          <span className="ia-diag-otel-tag cp-tabular">OpenTelemetry · RSI</span>
          <Link to="/dev/telemetry" className="ia-secondary">
            {label("打开开发者控制台 →", "Open Developer Console →")}
          </Link>
        </div>
      )}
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

  const canInspectDiagnostics = canOpenWorkspaceDiagnostics(useWorkspaceSession());
  const overviewQuery = useAppQuery(settingsOverviewQuery());
  const caps = usePackCapabilities({ overview: overviewQuery.data });
  const boundTrackName = english ? caps.packNameEn : caps.packNameZh;

  const rawTab = resolveActiveTab(searchParams);
  const devicesRequestedWhileDisabled = rawTab === "devices" && !caps.canRepoScan;
  const activeTab: SettingsTabId =
    (rawTab === "diagnostics" && !canInspectDiagnostics) || devicesRequestedWhileDisabled
      ? "models"
      : rawTab;
  const rawFocus = (searchParams.get("focus") ?? "").trim().toLowerCase();
  const focusSection: SettingsFocusId | null = (ALLOWED_SETTINGS_FOCUS as readonly string[]).includes(rawFocus)
    ? (rawFocus as SettingsFocusId)
    : typeof window !== "undefined" && window.location?.hash === "#rag"
      ? "rag"
      : null;
  const highlightLlmTest =
    searchParams.get("testLlm") === "1" || focusSection === "llm";
  const voiceFocusRequested =
    searchParams.get("voice") === "1" ||
    searchParams.get("voice") === "true" ||
    focusSection === "voice";
  const asrDefaultOpen =
    voiceFocusRequested ||
    focusSection === "asr" ||
    (typeof window !== "undefined" && window.location?.hash === "#asr");
  const ttsDefaultOpen =
    voiceFocusRequested ||
    focusSection === "tts" ||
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
    ...(caps.canRepoScan
      ? [{ id: "devices" as const, icon: "terminal" as const, zh: "本地设备与配对", en: "Local Devices & Pairing", zhMobile: "设备", enMobile: "Devices" }]
      : []),
    { id: "appearance", icon: "settings", zh: "界面与偏好", en: "Appearance & Preferences", zhMobile: "外观", enMobile: "Look" },
    { id: "account", icon: "user", zh: "账号与资料", en: "Account & Profile", zhMobile: "账号", enMobile: "Account" },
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
      next.delete("voice");
    }
    setSearchParams(next, { replace: true });
  }

  return (
    <div className="ia-settings">
      <header className="ia-settings-heading">
        <h1>{label("设置", "Settings")}</h1>
        <p>
          {caps.canRepoScan
            ? label("管理模型、设备、外观和账号安全。", "Models, devices, appearance and account security.")
            : label("管理模型、外观、求职方向和账号安全。", "Models, appearance, career track and account security.")}
        </p>
        <div className="ib-v5-pill-strip">
          <span className="ib-v5-prov-badge is-rubric" data-testid="settings-career-binding-pill">
            {isMobile
              ? label(
                  `方向：${boundTrackName.replace(/^互联网技术\s*\/\s*/, "")}`,
                  `Track: ${boundTrackName}`,
                )
              : label(`当前方向：${boundTrackName}`, `Track: ${boundTrackName}`)}
          </span>
          <Link
            to={oppositeTrackRegisterPath(caps.packId)}
            className="ib-v5-tab-pill"
            data-testid="settings-header-switch-account-link"
          >
            {label("换方向？新建账号", "Switch track? New account")}
          </Link>
          {!isMobile && caps.canRepoScan && (
            <Link to="/plugins" className="ib-v5-tab-pill" data-testid="settings-plugins-link">
              {label("能力包与设备 →", "Packs & devices →")}
            </Link>
          )}
          {!isMobile && (
            <Link to="/twin" className="ib-v5-tab-pill" data-testid="settings-twin-link">
              {label("备战档案与 JD →", "Profile & job fit →")}
            </Link>
          )}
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
          {devicesRequestedWhileDisabled && (
            <p
              role="status"
              className="ia-diag-notice ia-settings-devices-notice"
              data-testid="settings-devices-disabled-notice"
            >
              {label(
                `当前「${boundTrackName}」方向无需配对本地代码设备，已为你切回模型设置。`,
                `Local code device pairing is not required for ${boundTrackName}. Showing model settings instead.`,
              )}
            </p>
          )}

          {activeTab === "models" && (
            <ModelsRegistryPanel
              highlightTest={highlightLlmTest}
              asrDefaultOpen={asrDefaultOpen}
              ttsDefaultOpen={ttsDefaultOpen}
              focusSection={focusSection}
            />
          )}

          {activeTab === "devices" && caps.hydrated && caps.canRepoScan && (
            <div className="ia-settings-panel-stack" data-testid="settings-devices-panel-stack">
              <DevicesPanel />
              <SettingsCard
                title={label("能力包与本地插件中心", "Domain Packs & Local Plugins")}
                detail={label(
                  "预览追问模板、导出配置，或查看已配对电脑的插件。",
                  "Preview follow-up templates, export settings or view plugins on a paired computer.",
                )}
                icon="terminal"
                sectionId="devices-plugins-entry"
                actions={
                  <Link
                    to="/plugins"
                    className="ia-secondary ia-device-plugins-link"
                    data-testid="settings-devices-plugins-link"
                  >
                    {label("打开插件与边缘中心 →", "Open Plugins & Edge Center →")}
                  </Link>
                }
              >
                <p className="ia-diag-muted">
                  {label(
                    "电脑在线时可核验已授权的仓库。插件配置当前只读，源码留在本地。",
                    "Check authorized repositories while your computer is online. Plugin settings are read-only. Source stays local.",
                  )}
                </p>
              </SettingsCard>
            </div>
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
              <SettingsCard
                title={label("当前账号求职方向", "Account Career Track")}
                detail={label(caps.packBinding.message_zh, caps.packBinding.message_en)}
                icon="target"
                sectionId="career-binding"
                badge={
                  <span className="ib-v5-prov-badge is-rubric" data-testid="settings-career-binding-badge">
                    {caps.isPackLocked
                      ? label(`已绑定 · ${boundTrackName}`, `Bound · ${boundTrackName}`)
                      : boundTrackName}
                  </span>
                }
                actions={
                  <Link
                    to={oppositeTrackRegisterPath(caps.packId)}
                    className="ia-secondary"
                    data-testid="settings-switch-track-btn"
                  >
                    {label("换方向？新建账号 →", "Switch track? New account →")}
                  </Link>
                }
              >
                <div data-testid="settings-career-binding-card" className="ia-diag-muted">
                  {label(
                    "单账号专注单一方向，确保题库、能力评估与长期记忆互不干扰。",
                    "One account focuses on one career track so your question bank, skill evidence, and memory stay clean.",
                  )}
                </div>
              </SettingsCard>
              <StorageQuotaCard />
              <AccountSecuritySection showOnboarding={false} showSignOut={false} />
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
