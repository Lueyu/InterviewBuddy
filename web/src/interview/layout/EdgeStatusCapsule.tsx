import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import { ApiError, normalizeError } from "../../api/client";
import { useAppQuery, useOptionalQueryClient } from "../../query/client";
import { devicesListQuery } from "../../query/keys";
import {
  buildVerifiedPairingCommands,
  DEVICES_CHANGED_EVENT,
  devicesApi,
  deviceLatency,
  isLiveDevice,
  EDGE_PAIRING_DRAWER_OPEN_EVENT,
  notifyDevicesChanged,
  type AskApprovalDecision,
  type DevicesListResponse,
  type PairedDeviceItem,
  type PendingAskApprovalItem,
  type StartPairingResponse,
} from "../../api/devices";
import { useLocale, setLocale } from "../../i18n";
import { OsCommandTerminal } from "../../public/PublicChrome";
import { resolveServerOrigin } from "../../public/editorialTheme";
import "../../public/public.css";
import { useOptionalInterviewAppearance } from "../appearance";
import { humanizeInternalEnum } from "../kit/EditorialProvenance";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { TactileButton } from "../kit/TactileControls";
import { useDialogFocusTrap } from "../kit/useDialogFocusTrap";
import { MobileBottomSheet } from "../mobile/MobileBottomSheet";
import { useIsMobile } from "../mobile/useMobileViewport";
import { OfflineReconnectStrip } from "../settings/OfflineReconnectStrip";

function formatPolicyShort(mode: string | null | undefined, english: boolean): string {
  const norm = (mode || "workspace").trim().toLowerCase();
  if (norm === "ask") return english ? "Ask" : "每次询问";
  if (norm === "global") return english ? "Global" : "授权目录";
  return english ? "Workspace" : "项目内";
}

function formatLastActivity(rawIso: string | null | undefined, english: boolean): string {
  if (!rawIso) {
    return english ? "No activity recorded yet" : "暂无活动记录";
  }
  const dt = new Date(rawIso);
  if (Number.isNaN(dt.getTime())) {
    return english ? "No activity recorded yet" : "暂无活动记录";
  }
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}

export function EdgePairingDrawer({
  open,
  onClose,
  isDemo = false,
  devices = [],
  onRefreshDevices,
}: {
  open: boolean;
  onClose: () => void;
  isDemo?: boolean;
  devices?: PairedDeviceItem[];
  onRefreshDevices?: () => void;
}) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const isMobile = useIsMobile();
  const appearance = useOptionalInterviewAppearance();
  const dark = appearance?.dark ?? false;
  const setPreference = appearance?.setPreference;
  const [pairing, setPairing] = useState<StartPairingResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  const drawerRef = useRef<HTMLElement | null>(null);
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);

  useDialogFocusTrap({
    open: open && !isMobile,
    containerRef: drawerRef,
    initialFocusRef: closeBtnRef,
    onClose,
  });

  if (!open) return null;

  async function handleGeneratePairingCode() {
    if (isDemo || busy) return;
    setBusy(true);
    setError(null);
    try {
      const res = await devicesApi.startPairing();
      setPairing(res);
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setBusy(false);
    }
  }

  const origin = resolveServerOrigin();
  const cmdPair = pairing ? buildVerifiedPairingCommands(pairing, origin) : null;
  const activeDevices = devices.filter((d) => !d.revoked_at);
  const onlineDevice = activeDevices.find(isLiveDevice) ?? null;
  const offlineDevices = activeDevices.filter((d) => !isLiveDevice(d));
  const primaryOfflineDevice = offlineDevices[0] ?? null;
  const latest = activeDevices.map((d) => d.last_seen_at).filter((at): at is string => Boolean(at && Number.isFinite(Date.parse(at))))
    .sort((a, b) => Date.parse(b) - Date.parse(a))[0];
  const lastActivity = formatLastActivity(onlineDevice?.last_seen_at ?? latest, english);

  async function handleCopyDesktopLink() {
    const writeText = globalThis.navigator?.clipboard?.writeText;
    if (typeof writeText !== "function") {
      setCopyState("failed");
      return;
    }
    try {
      await writeText.call(globalThis.navigator.clipboard, `${origin}/plugins`);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
  }

  if (isMobile) {
    return (
      <MobileBottomSheet
        open={open}
        onClose={onClose}
        title={label("电脑端代码协同（可选）", "Desktop Code Sync (Optional)")}
        testId="mobile-edge-status-sheet"
        closeLabel={label("收起面板", "Close panel")}
      >
        <div className="ib-v33-mob-sheet-stack">
          <section className="ib-v33-mob-edge-card" data-testid="mobile-edge-readonly-card">
            <div className="ib-v33-mob-edge-top">
              <strong className={onlineDevice ? "is-online" : "is-cloud"}>
                {onlineDevice
                  ? label(
                      `● ${onlineDevice.name} · 在线${deviceLatency(onlineDevice)}`,
                      `● ${onlineDevice.name} · Online${deviceLatency(onlineDevice)}`,
                    )
                  : label("○ 本地电脑未连接", "○ Local computer offline")}
              </strong>
              <span className="ib-v5-prov-badge is-oral">
                {label("按授权范围处理", "Permission controls")}
              </span>
            </div>
            <p className="ib-v33-mob-edge-desc">
              {onlineDevice
                ? label(
                    "本机已连接。请在电脑终端单独授权仓库。云端仅使用获准的项目摘要，源码分析需在本机自托管环境中进行。",
                    "Computer connected. Grant access to each repository locally. Cloud uses authorized summaries. Source analysis requires a self-hosted session.",
                  )
                : label(
                    "仍可用题库、播客和已有项目摘要练习。如需更新本机仓库，请在电脑终端启动连接。",
                    "You can use questions, podcasts and existing project summaries. To refresh a local repository, reconnect from your computer.",
                  )}
            </p>
            <p className="ib-v33-mob-edge-desc" data-testid="mobile-edge-last-sync">
              {label(`设备最近活动：${lastActivity}`, `Last device activity: ${lastActivity}`)}
            </p>
            {!onlineDevice && primaryOfflineDevice && !isDemo ? (
              <OfflineReconnectStrip
                testIdPrefix="mobile-edge-reconnect"
                compact
                showWakeButton={false}
                caption={label(
                  `已配对（${primaryOfflineDevice.name}）· 电脑终端一行重连`,
                  `Paired (${primaryOfflineDevice.name}) · One-line terminal reconnect`,
                )}
              />
            ) : null}
            <div className="ib-v33-mob-edge-desc" data-testid="mobile-edge-local-guidance">
              <strong>{label("本机发起项目更新指引", "Run on your local computer")}</strong>
              <p>
                {english ? (
                  <>
                    Run <code>interviewbuddy up</code> on your paired computer to reconnect silently, or <code>interviewbuddy research &lt;repo-path&gt; --deep --push</code> to update project summaries.
                  </>
                ) : (
                  <>
                    在已配对的电脑终端运行 <code>interviewbuddy up</code> 即可静默重连；或运行 <code>interviewbuddy research &lt;项目目录&gt; --deep --push</code> 更新项目摘要。
                  </>
                )}
              </p>
            </div>
            <div className="ib-v33-mob-edge-actions">
              {onRefreshDevices && !isDemo ? (
                <button
                  type="button"
                  className="ib-v33-mob-btn"
                  data-testid="mobile-refresh-status-btn"
                  onClick={onRefreshDevices}
                >
                  {label("刷新连接状态", "Refresh Status")}
                </button>
              ) : null}
              <button
                type="button"
                className="ib-v33-mob-btn is-primary"
                data-testid="mobile-copy-desktop-url-btn"
                onClick={() => void handleCopyDesktopLink()}
              >
                {copyState === "copied"
                  ? label("已复制电脑端工作台链接 ✓", "Copied Desktop Link ✓")
                  : copyState === "failed"
                    ? label("剪贴板不可用，请手动打开电脑端 /plugins", "Clipboard blocked — open /plugins on desktop")
                    : label("复制电脑端配对链接", "Copy Desktop Pairing Link")}
              </button>
            </div>
          </section>

          <div className="ib-v33-mob-pref-list">
            <div className="ib-v33-mob-pref-row">
              <span>{label("外观主题", "Theme")}</span>
              <div className="ib-v33-mob-seg" role="group" aria-label={label("外观主题", "Theme")}>
                <button
                  type="button"
                  data-testid="mobile-sheet-theme-day"
                  className={!dark ? "is-active" : ""}
                  aria-pressed={!dark}
                  onClick={() => setPreference?.("light")}
                >
                  {label("宣纸", "Paper")}
                </button>
                <button
                  type="button"
                  data-testid="mobile-sheet-theme-night"
                  className={dark ? "is-active" : ""}
                  aria-pressed={dark}
                  onClick={() => setPreference?.("dark")}
                >
                  {label("松烟", "Soot")}
                </button>
              </div>
            </div>
            <div className="ib-v33-mob-pref-row">
              <span>{label("界面语言", "Language")}</span>
              <div className="ib-v33-mob-seg" role="group" aria-label={label("界面语言", "Language")}>
                <button
                  type="button"
                  className={!english ? "is-active" : ""}
                  aria-pressed={!english}
                  onClick={() => setLocale("zh-CN")}
                >
                  简体中文
                </button>
                <button
                  type="button"
                  className={english ? "is-active" : ""}
                  aria-pressed={english}
                  onClick={() => setLocale("en")}
                >
                  EN
                </button>
              </div>
            </div>
          </div>
        </div>
      </MobileBottomSheet>
    );
  }

  return (
    <div
      className="ib-v5-drawer-backdrop"
      data-testid="edge-pairing-drawer-backdrop"
      onClick={(ev) => {
        if (ev.target === ev.currentTarget) onClose();
      }}
    >
      <aside
        ref={drawerRef}
        tabIndex={-1}
        className="ib-v5-edge-drawer ib-v5-opaque-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={label("本地电脑配对与连接状态", "Local Computer Pairing & Connection")}
        data-testid="edge-pairing-drawer"
        onClick={(ev) => ev.stopPropagation()}
      >
        <header className="ib-v5-edge-drawer-head">
          <div>
            <h2>{label("本地电脑连接", "Local Computer Connection")}</h2>
            <p>
              {label(
                "源码留在本地。已配对设备默认后台静默常驻，离线时可直接一键唤醒，无需重复配对。",
                "Source stays local. Paired computers auto-reconnect silently in the background.",
              )}
            </p>
          </div>
          <button
            ref={closeBtnRef}
            type="button"
            className="ia-drawer-close"
            data-testid="edge-pairing-drawer-close"
            aria-label={label("关闭边缘配对抽屉", "Close edge pairing drawer")}
            onClick={onClose}
          >
            <Icon name="close" size={17} />
          </button>
        </header>

        <div className="ib-v5-edge-drawer-body">
          <ErrorNotice error={error} inlineDetails />

          {primaryOfflineDevice ? (
            <section className="ib-v5-card is-sand" data-testid="edge-drawer-reconnect-card">
              <div className="ib-v5-plugin-top">
                <strong className="ib-v32-drawer-sec-title">
                  {label("重连已配对电脑", "Reconnect Paired Computer")}
                </strong>
                <span className="ib-v5-prov-badge is-oral">
                  {label(`${primaryOfflineDevice.name} · 未连接`, `${primaryOfflineDevice.name} · Offline`)}
                </span>
              </div>
              <p className="ia-diag-muted" style={{ margin: 0 }}>
                {label(
                  "本机守护进程支持后台静默唤醒（无黑窗），连接建立后自动恢复在线。",
                  "Your local daemon wakes silently in the background (no popup windows) and restores live sync.",
                )}
              </p>
              <OfflineReconnectStrip
                testIdPrefix="edge-drawer-reconnect"
                disabled={isDemo}
                isOnline={Boolean(onlineDevice) && offlineDevices.length === 0}
                onRefresh={onRefreshDevices}
              />
            </section>
          ) : null}

          {activeDevices.length > 0 ? (
            <section className="ib-v5-card">
              <div className="ib-v5-plugin-top">
                <strong className="ib-v32-drawer-sec-title">
                  {label(`已配对电脑 (${activeDevices.length})`, `Paired Computers (${activeDevices.length})`)}
                </strong>
                {onRefreshDevices ? (
                  <TactileButton
                    variant="ghost"
                    size="sm"
                    data-testid="edge-drawer-refresh-btn"
                    onClick={onRefreshDevices}
                  >
                    {label("刷新状态", "Refresh")}
                  </TactileButton>
                ) : null}
              </div>

              <ul className="ib-v5-plugin-list">
                {activeDevices.map((dev) => (
                  <li key={dev.id} className="ib-v5-plugin-row" data-testid={`edge-drawer-device-${dev.id}`}>
                    <div className="ib-v5-plugin-top">
                      <strong>{dev.name}</strong>
                      <span className={`ib-v5-prov-badge ${isLiveDevice(dev) ? "is-llm" : "is-oral"}`}>
                        {isLiveDevice(dev)
                          ? label(
                              `● 在线${deviceLatency(dev)}`,
                              `● Online${deviceLatency(dev)}`,
                            )
                          : label("○ 已配对，未连接", "○ Paired, offline")}
                      </span>
                    </div>
                    <div className="ib-v5-pill-strip">
                      <span className="ib-v5-prov-badge is-rubric">
                        {humanizeInternalEnum(dev.policy_mode || "workspace", english)}
                      </span>
                      <span className="ib-v5-prov-badge is-oral">
                        {label(
                          `本地插件 ${dev.plugins_count ?? 0} 个`,
                          `${dev.plugins_count ?? 0} local plugins`,
                        )}
                      </span>
                    </div>
                  </li>
                ))}
              </ul>

              <div className="ib-v5-plugin-top">
                <Link
                  to="/plugins"
                  className="ib-v5-degraded-link"
                  data-testid="edge-drawer-open-plugins-link"
                  onClick={onClose}
                >
                  {label("管理能力包与本地插件 →", "Manage Packs & Local Plugins →")}
                </Link>
              </div>
            </section>
          ) : null}

          <section className={`ib-v5-card${activeDevices.length === 0 ? " is-sand" : ""}`}>
            <div className="ib-v5-plugin-top">
              <strong className="ib-v32-drawer-sec-title">
                {activeDevices.length > 0
                  ? label("配对一台新电脑", "Pair a New Computer")
                  : label("一键配对命令（10 分钟有效）", "One-Command Pairing (10-min code)")}
              </strong>
              <span className="ib-v5-prov-badge is-oral">
                {label("源码留在本地", "Source Stays Local")}
              </span>
            </div>

            {activeDevices.length === 0 ? (
              <div className="cp-tactile-pref-row">
                <div className="cp-tactile-pref-copy">
                  <strong>
                    {label("首次配对自动开启无窗开机常驻", "Silent background autostart enabled on first pairing")}
                  </strong>
                  <p>
                    {english ? (
                      <>
                        After pairing, run <code>interviewbuddy model setup</code> locally to save model keys in your OS keychain.
                      </>
                    ) : (
                      <>
                        配对完成后自动注册无窗开机常驻与一键唤醒协议；如需直连个人模型，可再执行 <code>interviewbuddy model setup</code>。
                      </>
                    )}
                  </p>
                </div>
              </div>
            ) : (
              <p className="ia-diag-muted" style={{ margin: 0 }}>
                {label(
                  "仅在首次接入新电脑时需要生成 6 位配对码；配对后自动开启无窗开机常驻与一键唤醒。",
                  "Only needed when adding a new computer. Silent autostart and one-click wake are registered automatically.",
                )}
              </p>
            )}

            <div className="ib-v5-plugin-top">
              <TactileButton
                variant={activeDevices.length === 0 ? "primary" : "secondary"}
                data-testid="edge-drawer-generate-code-btn"
                disabled={busy || isDemo}
                onClick={() => void handleGeneratePairingCode()}
              >
                {pairing
                  ? label(`重新生成配对码 (当前 ${pairing.pairing_code})`, `Regenerate (${pairing.pairing_code})`)
                  : label("生成 6 位配对码", "Generate 6-digit code")}
              </TactileButton>
              {pairing ? (
                <strong className="cp-tabular" data-testid="edge-drawer-pairing-code">
                  {pairing.pairing_code}
                </strong>
              ) : null}
            </div>

            {cmdPair && <OsCommandTerminal testIdPrefix="edge-drawer-os-cmd" {...cmdPair} />}
          </section>

          {activeDevices.length === 0 ? (
            <section className="ib-v5-card">
              <div className="ib-v5-plugin-top">
                <strong className="ib-v32-drawer-sec-title">
                  {label("已配对电脑 (0)", "Paired Computers (0)")}
                </strong>
                {onRefreshDevices ? (
                  <TactileButton
                    variant="ghost"
                    size="sm"
                    data-testid="edge-drawer-refresh-btn"
                    onClick={onRefreshDevices}
                  >
                    {label("刷新状态", "Refresh")}
                  </TactileButton>
                ) : null}
              </div>
              <p className="ia-diag-muted">
                {label(
                  "尚未配对电脑。请在本机终端运行上方配对命令，配对后自动常驻并保持连接。",
                  "Run the pairing command on your computer to pair and enable silent background reconnect.",
                )}
              </p>
              <div className="ib-v5-plugin-top">
                <Link
                  to="/plugins"
                  className="ib-v5-degraded-link"
                  data-testid="edge-drawer-open-plugins-link"
                  onClick={onClose}
                >
                  {label("管理能力包与本地插件 →", "Manage Packs & Local Plugins →")}
                </Link>
              </div>
            </section>
          ) : null}
        </div>
      </aside>
    </div>
  );
}

const APPROVAL_POLL_ONLINE_MS = 5_000;
const APPROVAL_POLL_ONLINE_IDLE_MS = 30_000;
const APPROVAL_POLL_OFFLINE_MS = 30_000;
const APPROVAL_POLL_MAX_BACKOFF_MS = 60_000;

export function CrossDeviceAskCard({
  isDemo = false,
  enabled = true,
  hasOnlineDevice = true,
  initialApprovals,
}: {
  isDemo?: boolean;
  enabled?: boolean;
  hasOnlineDevice?: boolean;
  initialApprovals?: PendingAskApprovalItem[];
}) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const [approvals, setApprovals] = useState<PendingAskApprovalItem[]>(initialApprovals ?? []);
  const [decidingId, setDecidingId] = useState<string | null>(null);
  const [decisionError, setDecisionError] = useState<string | null>(null);
  const triggerPollRef = useRef<() => Promise<void>>(async () => {});
  const pollPending = useCallback(() => triggerPollRef.current(), []);

  useEffect(() => {
    if (initialApprovals !== undefined) {
      setApprovals(initialApprovals);
    }
  }, [initialApprovals]);

  useEffect(() => {
    if (isDemo || !enabled || initialApprovals !== undefined) return;
    let disposed = false;
    let inFlight = false;
    let authPaused = false;
    let pollEpoch = 0;
    let rateLimitHits = 0;
    let errorStreak = 0;
    let lastBackoffDelayMs = 0;
    let timerId: ReturnType<typeof setTimeout> | null = null;
    let activeController: AbortController | null = null;

    const clearTimer = () => {
      if (timerId !== null && typeof window !== "undefined") {
        window.clearTimeout(timerId);
        timerId = null;
      }
    };

    const isTabHidden = () =>
      typeof document !== "undefined" && document.visibilityState === "hidden";

    const scheduleNext = (delayMs: number) => {
      if (disposed || authPaused || isTabHidden()) return;
      if (typeof window === "undefined" || typeof window.setTimeout !== "function") return;
      clearTimer();
      timerId = window.setTimeout(() => {
        timerId = null;
        void runPoll();
      }, delayMs);
      (timerId as unknown as { unref?: () => void } | null)?.unref?.();
    };

    const runPoll = async () => {
      if (disposed || authPaused || inFlight || isTabHidden()) return;
      clearTimer();
      inFlight = true;
      const myEpoch = pollEpoch;
      const reqAc = typeof AbortController !== "undefined" ? new AbortController() : null;
      activeController = reqAc;
      let nextDelay: number;
      try {
        const res = await devicesApi.listPendingApprovals(reqAc?.signal);
        if (disposed || myEpoch !== pollEpoch || reqAc?.signal.aborted) return;
        const pendingOnly = (res?.items ?? []).filter((it) => !it.status || it.status === "pending");
        setApprovals(pendingOnly);
        rateLimitHits = 0;
        errorStreak = 0;
        lastBackoffDelayMs = 0;
        nextDelay =
          pendingOnly.length > 0
            ? APPROVAL_POLL_ONLINE_MS
            : hasOnlineDevice
              ? APPROVAL_POLL_ONLINE_IDLE_MS
              : APPROVAL_POLL_OFFLINE_MS;
      } catch (err) {
        if (disposed || myEpoch !== pollEpoch || reqAc?.signal.aborted) return;
        const isAuthFailure =
          (err instanceof ApiError && (err.status === 401 || err.status === 403)) ||
          (err instanceof Error && /重新登录|账号已变更/.test(err.message));
        if (isAuthFailure) {
          authPaused = true;
          clearTimer();
          return;
        }
        const isRateLimited =
          err instanceof ApiError &&
          (err.status === 429 || err.code === "AUTH_RATE_LIMITED" || err.code === "API_RATE_LIMITED");
        if (isRateLimited) {
          rateLimitHits += 1;
          const retrySec =
            typeof err.retryAfter === "number" && Number.isFinite(err.retryAfter) && err.retryAfter > 0
              ? err.retryAfter
              : 6;
          nextDelay = Math.min(
            APPROVAL_POLL_MAX_BACKOFF_MS,
            Math.max((retrySec + 2) * 1000, 15_000 * 2 ** Math.min(rateLimitHits - 1, 2)),
          );
          lastBackoffDelayMs = Math.max(lastBackoffDelayMs, nextDelay);
        } else {
          errorStreak += 1;
          nextDelay = Math.min(
            APPROVAL_POLL_MAX_BACKOFF_MS,
            Math.max(
              rateLimitHits > 0 ? lastBackoffDelayMs : 0,
              APPROVAL_POLL_ONLINE_MS * 2 ** Math.min(errorStreak, 4),
            ),
          );
          lastBackoffDelayMs = Math.max(lastBackoffDelayMs, nextDelay);
        }
      } finally {
        if (myEpoch === pollEpoch) {
          inFlight = false;
          if (activeController === reqAc) {
            activeController = null;
          }
        }
      }
      if (disposed || myEpoch !== pollEpoch) return;
      scheduleNext(nextDelay);
    };

    const resumeAndPoll = () => {
      if (disposed) return;
      pollEpoch += 1;
      authPaused = false;
      rateLimitHits = 0;
      errorStreak = 0;
      lastBackoffDelayMs = 0;
      clearTimer();
      activeController?.abort();
      activeController = null;
      inFlight = false;
      void runPoll();
    };

    const onVisibilityChange = () => {
      if (disposed) return;
      if (isTabHidden()) {
        clearTimer();
      } else if (!authPaused) {
        clearTimer();
        if ((rateLimitHits > 0 || errorStreak > 0) && lastBackoffDelayMs > 0) {
          scheduleNext(lastBackoffDelayMs);
        } else {
          void runPoll();
        }
      }
    };

    triggerPollRef.current = runPoll;
    void runPoll();

    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener(DEVICES_CHANGED_EVENT, resumeAndPoll);
      window.addEventListener("cp-session-changed", resumeAndPoll);
    }
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", onVisibilityChange);
    }
    return () => {
      disposed = true;
      pollEpoch += 1;
      triggerPollRef.current = async () => {};
      activeController?.abort();
      activeController = null;
      clearTimer();
      if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
        window.removeEventListener(DEVICES_CHANGED_EVENT, resumeAndPoll);
        window.removeEventListener("cp-session-changed", resumeAndPoll);
      }
      if (typeof document !== "undefined" && typeof document.removeEventListener === "function") {
        document.removeEventListener("visibilitychange", onVisibilityChange);
      }
    };
  }, [enabled, hasOnlineDevice, initialApprovals, isDemo]);

  async function handleDecision(approvalId: string, decision: AskApprovalDecision) {
    if (decidingId) return;
    setDecidingId(approvalId);
    setDecisionError(null);
    try {
      const res = await devicesApi.decideApproval(approvalId, decision);
      if (
        !res?.ok ||
        res.status === "delivery_failed" ||
        res.status === "outcome_unknown" ||
        res.status === "expired_on_disconnect"
      ) {
        setDecisionError(
          label(
            "审批结果未确认送达本机（设备可能已断线或换线），一次性同意不会自动重放，请确认连接后重新发起。",
            "Approval delivery was not confirmed (device may have disconnected). One-time approvals are never replayed; please retry after reconnecting.",
          ),
        );
        void pollPending();
        return;
      }
      setApprovals((prev) => prev.filter((item) => item.approval_id !== approvalId));
      notifyDevicesChanged();
    } catch (err) {
      const norm = normalizeError(err);
      setDecisionError(
        norm.message ||
          label(
            "审批投递失败或已失效，未执行任何操作，也不会自动重放。",
            "Approval delivery failed or expired; nothing was executed and it will not auto-replay.",
          ),
      );
      void pollPending();
    } finally {
      setDecidingId(null);
    }
  }

  if (isDemo || (approvals.length === 0 && !decisionError)) return null;

  return (
    <div className="ib-v5-ask-stack" role="region" aria-label={label("跨端 Ask 权限确认", "Cross-Device Ask Approvals")}>
      {decisionError ? (
        <div role="alert" className="ib-v5-ask-card ib-v5-opaque-modal" data-testid="ask-decision-error">
          {decisionError}
        </div>
      ) : null}
      {approvals.slice(0, 2).map((req) => {
        const actionLabel = humanizeInternalEnum(req.action_kind, english);
        const isBusy = decidingId === req.approval_id;
        return (
          <section
            key={req.approval_id}
            className="ib-v5-ask-card ib-v5-opaque-modal"
            role="alertdialog"
            aria-label={label("跨端边缘读取审批请求", "Cross-device edge read approval request")}
            data-testid="cross-device-ask-card"
            data-approval-id={req.approval_id}
          >
            <div className="ib-v5-ask-head">
              <span className="ib-v5-ask-kicker">
                {label("跨端读取权限确认", "Cross-Device Read Request")}
              </span>
              <span className="ib-v5-ask-device">{req.device_name}</span>
            </div>
            <h3 className="ib-v5-ask-title">
              {label(
                `请求${actionLabel}（本机已自动剥离敏感凭据）`,
                `Requesting ${actionLabel} (local secrets scrubbed)`,
              )}
            </h3>
            <div className="ib-v5-ask-target">{req.target_summary || req.scope_key}</div>
            <div className="ib-v5-ask-actions">
              <TactileButton
                variant="primary"
                data-testid={`ask-approve-btn-${req.approval_id}`}
                disabled={isBusy}
                onClick={() => void handleDecision(req.approval_id, "allow_once")}
              >
                {label("允许本次读取", "Allow Once")}
              </TactileButton>
              <TactileButton
                variant="danger"
                data-testid={`ask-deny-btn-${req.approval_id}`}
                disabled={isBusy}
                onClick={() => void handleDecision(req.approval_id, "deny")}
              >
                {label("拒绝", "Deny")}
              </TactileButton>
            </div>
          </section>
        );
      })}
    </div>
  );
}

export function EdgeStatusCapsule({
  isDemo = false,
  initialDevicesState,
  initialApprovals,
}: {
  isDemo?: boolean;
  initialDevicesState?: DevicesListResponse | null;
  initialApprovals?: PendingAskApprovalItem[];
}) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const isMobile = useIsMobile();
  const queryClient = useOptionalQueryClient();
  const devicesQuery = useAppQuery({
    ...devicesListQuery(),
    enabled: !isDemo && initialDevicesState === undefined,
  });
  const state: DevicesListResponse | null =
    initialDevicesState !== undefined
      ? initialDevicesState
      : devicesQuery.data && Array.isArray(devicesQuery.data.items)
        ? devicesQuery.data
        : null;
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [portalTarget, setPortalTarget] = useState<HTMLElement | null>(null);

  useLayoutEffect(() => {
    if (
      typeof document !== "undefined" &&
      typeof document.querySelector === "function" &&
      typeof document.body?.appendChild === "function"
    ) {
      setPortalTarget(
        (document.querySelector(".interview-app") as HTMLElement | null) ?? document.body,
      );
    }
  }, []);

  const { refetch: refetchDevices } = devicesQuery;
  const refresh = useCallback(async () => {
    if (isDemo || initialDevicesState !== undefined) return;
    await refetchDevices();
  }, [isDemo, initialDevicesState, refetchDevices]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    const onOpenDrawer = () => {
      if (!isDemo) setDrawerOpen(true);
    };
    window.addEventListener(EDGE_PAIRING_DRAWER_OPEN_EVENT, onOpenDrawer);
    return () => window.removeEventListener(EDGE_PAIRING_DRAWER_OPEN_EVENT, onOpenDrawer);
  }, [isDemo]);

  useEffect(() => {
    if (isDemo || initialDevicesState !== undefined || queryClient) return;
    const onChanged = () => {
      void refresh();
    };
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener(DEVICES_CHANGED_EVENT, onChanged);
    }
    return () => {
      if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
        window.removeEventListener(DEVICES_CHANGED_EVENT, onChanged);
      }
    };
  }, [initialDevicesState, isDemo, queryClient, refresh]);

  const activeDevices = (state?.items ?? []).filter((d) => !d.revoked_at);
  const onlineDevice = activeDevices.find(isLiveDevice);
  const isOnline = Boolean(onlineDevice);
  const latency = deviceLatency(onlineDevice);
  const policyText = formatPolicyShort(onlineDevice?.policy_mode, english);

  // On mobile, avoid alarming "Local Computer Offline" pills in the topbar.
  // Only render a compact green indicator when a paired desktop is actively online;
  // offline status & desktop sync link remain cleanly reachable inside Quick Tools.
  const showTopbarPill = !isMobile || isOnline;

  return (
    <>
      {showTopbarPill && (
        <button
          type="button"
          className={`ib-v5-edge-capsule ${isDemo ? "is-demo" : isOnline ? "is-online" : "is-offline"}`}
          data-testid="edge-status-capsule"
          aria-label={isMobile && isOnline ? label("本地电脑在线", "PC online") : undefined}
          data-status={isDemo ? "demo" : isOnline ? "online" : "offline"}
          onClick={() => setDrawerOpen(true)}
          title={
            isDemo
              ? label("只读 Demo 预览 · 点击切换主题与语言偏好", "Read-only Demo · Tap for theme & language")
              : isOnline
                ? label(
                    `${onlineDevice?.name || "本地电脑"} 在线${latency} · ${policyText} · 点击管理配对与本地插件`,
                    `${onlineDevice?.name || "Local Computer"} online${latency} · ${policyText} · Click to manage`,
                  )
                : label(
                    "本地电脑未连接· 点击查看状态与偏好",
                    "Local computer offline · Tap for status & preferences",
                  )
          }
        >
          <span className="ib-v5-edge-dot" aria-hidden="true" />
          {isMobile && isOnline && <Icon name="terminal" size={16} className="cp-m-edge-terminal" />}
          <span>
            {isDemo
              ? label("只读 Demo", "Read-Only Demo")
              : isOnline
                ? isMobile
                  ? label("电脑在线", "PC online")
                  : label("本地电脑在线", "Local Computer Online")
                : label("本地电脑未连接", "Local Computer Offline")}
          </span>
        </button>
      )}

      {(() => {
        const overlays = (
          <>
            <EdgePairingDrawer
              open={drawerOpen}
              onClose={() => setDrawerOpen(false)}
              isDemo={isDemo}
              devices={state?.items ?? []}
              onRefreshDevices={() => void refresh()}
            />

            <CrossDeviceAskCard
              isDemo={isDemo}
              enabled={activeDevices.length > 0 || initialApprovals !== undefined}
              hasOnlineDevice={isOnline}
              initialApprovals={initialApprovals}
            />
          </>
        );
        return portalTarget ? createPortal(overlays, portalTarget) : overlays;
      })()}
    </>
  );
}
