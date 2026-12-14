import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { normalizeError } from "../../api/client";
import { useAppQuery, useOptionalQueryClient } from "../../query/client";
import { devicesListQuery } from "../../query/keys";
import {
  buildVerifiedPairingCommands,
  DEVICES_CHANGED_EVENT,
  devicesApi,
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
import { HardwareToggle, TactileButton } from "../kit/TactileControls";
import { MobileBottomSheet } from "../mobile/MobileBottomSheet";
import { useIsMobile } from "../mobile/useMobileViewport";

function formatPolicyShort(mode: string | null | undefined, english: boolean): string {
  const norm = (mode || "workspace").trim().toLowerCase();
  if (norm === "ask") return "Ask";
  if (norm === "global") return "Global";
  return english ? "Workspace" : "Workspace";
}

function formatLastSyncTime(rawIso: string | null | undefined, english: boolean): string {
  if (!rawIso) {
    return english ? "No sync recorded yet" : "暂无同步记录";
  }
  const dt = new Date(rawIso);
  if (Number.isNaN(dt.getTime())) {
    return english ? "No sync recorded yet" : "暂无同步记录";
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

  useEffect(() => {
    if (!open || typeof window === "undefined" || typeof window.addEventListener !== "function") {
      return;
    }
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  async function handleGeneratePairingCode() {
    if (isDemo || busy) return;
    setBusy(true);
    setError(null);
    try {
      const res = await devicesApi.startPairing(false);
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
  const onlineDevice = activeDevices.find((d) => d.online) ?? null;
  const latestSyncedDevice = onlineDevice ?? activeDevices.find((d) => Boolean(d.last_seen_at)) ?? null;
  const lastSyncText = formatLastSyncTime(latestSyncedDevice?.last_seen_at, english);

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
                      `● ${onlineDevice.name} · 在线 (${onlineDevice.rtt_ms ?? 18}ms)`,
                      `● ${onlineDevice.name} · Online (${onlineDevice.rtt_ms ?? 18}ms)`,
                    )
                  : label("● 云端资料已同步 · 随身可用", "● Cloud Synced · Ready on Mobile")}
              </strong>
              <span className="ib-v33-mob-seal-note">
                {label("源码零上传", "Zero Code Upload")}
              </span>
            </div>
            <p className="ib-v33-mob-edge-desc">
              {onlineDevice
                ? label(
                    "已连通本机加密隧道；项目深扫与代码摘要更新须由本人在本地电脑终端发起，手机端不会远程触发宿主机任务。",
                    "Encrypted desktop tunnel active. Project deep scans and summary updates must be started locally in your computer terminal; mobile never triggers remote host actions.",
                  )
                : label(
                    "手机端可直接使用云端题库、播客与历史项目摘要练习；如需扫描本机私有仓库或更新项目摘要，请在本地电脑终端执行命令。",
                    "All mobile drills, quick tests, and podcasts run via cloud sync. To scan a private repo or refresh project summaries, run the CLI locally on your computer.",
                  )}
            </p>
            <p className="ib-v33-mob-edge-desc" data-testid="mobile-edge-last-sync">
              {label(`最近同步时间：${lastSyncText}`, `Last sync: ${lastSyncText}`)}
            </p>
            <div className="ib-v33-mob-edge-desc" data-testid="mobile-edge-local-guidance">
              <strong>{label("本机发起项目更新指引", "Run on your local computer")}</strong>
              <p>
                {label(
                  "在已配对的电脑终端运行 `interviewbuddy research <项目目录> --deep --push` 更新项目摘要；如需保持在线隧道，运行 `interviewbuddy daemon start`。",
                  "Run `interviewbuddy research <repo-path> --deep --push` in your local terminal to update project summaries, or `interviewbuddy daemon start` to keep the tunnel online.",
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
        className="ib-v5-edge-drawer ib-v5-opaque-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={label("本地电脑配对与连接状态", "Local Computer Pairing & WSS Tunnel")}
        data-testid="edge-pairing-drawer"
        onClick={(ev) => ev.stopPropagation()}
      >
        <header className="ib-v5-edge-drawer-head">
          <div>
            <h2>{label("连接本地电脑", "Connect Local Computer")}</h2>
            <p>
              {label(
                "源码与私钥留在本地，离线时自动使用项目摘要继续练习。",
                "Source and secrets stay on your machine; falls back to project summary offline.",
              )}
            </p>
          </div>
          <button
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
          <ErrorNotice error={error} />

          <section className="ib-v5-card is-sand">
            <div className="ib-v5-plugin-top">
              <strong className="ib-v32-drawer-sec-title">
                {label("一键配对命令（10 分钟有效）", "One-Command Pairing (10-min code)")}
              </strong>
              <span className="ib-v5-prov-badge is-code">
                {label("源码留在本地", "Source Stays Local")}
              </span>
            </div>

            <div className="cp-tactile-pref-row">
              <div className="cp-tactile-pref-copy">
                <strong>
                  {label("模型密钥仅存本机 · 零上传云端", "Local-Only Model Keys · Zero Cloud Storage")}
                </strong>
                <p>
                  {label(
                    "配对后可在本机终端执行 `interviewbuddy model setup` 把模型 Key 存在系统 Keychain。",
                    "After pairing, run `interviewbuddy model setup` locally to save model keys in your OS Keychain.",
                  )}
                </p>
              </div>
            </div>

            <div className="ib-v5-plugin-top">
              <TactileButton
                variant="primary"
                data-testid="edge-drawer-generate-code-btn"
                disabled={busy || isDemo}
                onClick={() => void handleGeneratePairingCode()}
              >
                {pairing
                  ? label(`重新生成配对码 (当前 ${pairing.pairing_code})`, `Regenerate (${pairing.pairing_code})`)
                  : label("生成 6 位配对码并填入命令", "Generate 6-digit pairing code")}
              </TactileButton>
              {pairing ? (
                <strong className="cp-tabular" data-testid="edge-drawer-pairing-code">
                  {pairing.pairing_code}
                </strong>
              ) : null}
            </div>

            {cmdPair && <OsCommandTerminal testIdPrefix="edge-drawer-os-cmd" {...cmdPair} />}
          </section>

          <section className="ib-v5-card">
            <div className="ib-v5-plugin-top">
              <strong className="ib-v32-drawer-sec-title">
                {label(`已连接本地电脑 (${activeDevices.length})`, `Connected Local Computers (${activeDevices.length})`)}
              </strong>
              {onRefreshDevices ? (
                <TactileButton
                  variant="ghost"
                  size="sm"
                  data-testid="edge-drawer-refresh-btn"
                  onClick={onRefreshDevices}
                >
                  {label("刷新心跳", "Refresh")}
                </TactileButton>
              ) : null}
            </div>

            {activeDevices.length === 0 ? (
              <p className="ia-diag-muted">
                {label(
                  "当前尚未连接本地电脑，系统正使用项目摘要模式练习；复制上方命令即可一键连通。",
                  "No local computer connected yet. Running on project summary until paired.",
                )}
              </p>
            ) : (
              <ul className="ib-v5-plugin-list">
                {activeDevices.map((dev) => (
                  <li key={dev.id} className="ib-v5-plugin-row" data-testid={`edge-drawer-device-${dev.id}`}>
                    <div className="ib-v5-plugin-top">
                      <strong>{dev.name}</strong>
                      <span className={`ib-v5-prov-badge ${dev.online ? "is-llm" : "is-oral"}`}>
                        {dev.online
                          ? label(
                              `● 在线 · ${dev.rtt_ms ?? 18}ms · ${formatPolicyShort(dev.policy_mode, english)} 档`,
                              `● Online · ${dev.rtt_ms ?? 18}ms · ${formatPolicyShort(dev.policy_mode, english)}`,
                            )
                          : label("○ 离线 · 厚证据包模式", "○ Offline · Thick Card Fallback")}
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
            )}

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
        </div>
      </aside>
    </div>
  );
}

export function CrossDeviceAskCard({
  isDemo = false,
  enabled = true,
  initialApprovals,
}: {
  isDemo?: boolean;
  enabled?: boolean;
  initialApprovals?: PendingAskApprovalItem[];
}) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const [approvals, setApprovals] = useState<PendingAskApprovalItem[]>(initialApprovals ?? []);
  const [decidingId, setDecidingId] = useState<string | null>(null);
  const [decisionError, setDecisionError] = useState<string | null>(null);

  const pollPending = useCallback(async (signal?: AbortSignal) => {
    if (isDemo || !enabled) return;
    try {
      const res = await devicesApi.listPendingApprovals(signal);
      if (signal?.aborted) return;
      const pendingOnly = (res?.items ?? []).filter((it) => !it.status || it.status === "pending");
      setApprovals(pendingOnly);
    } catch {
      /* fail silently when offline or unauthenticated */
    }
  }, [enabled, isDemo]);

  useEffect(() => {
    if (initialApprovals !== undefined) {
      setApprovals(initialApprovals);
    }
  }, [initialApprovals]);

  useEffect(() => {
    if (isDemo || !enabled || initialApprovals !== undefined) return;
    const ac = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    void pollPending(ac?.signal);

    const onDevicesChanged = () => {
      void pollPending();
    };
    const timer =
      typeof window !== "undefined" && typeof window.setInterval === "function"
        ? window.setInterval(() => {
            void pollPending();
          }, 5000)
        : null;
    (timer as unknown as { unref?: () => void } | null)?.unref?.();
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener(DEVICES_CHANGED_EVENT, onDevicesChanged);
    }
    return () => {
      ac?.abort();
      if (timer !== null && typeof window !== "undefined") window.clearInterval(timer);
      if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
        window.removeEventListener(DEVICES_CHANGED_EVENT, onDevicesChanged);
      }
    };
  }, [enabled, initialApprovals, isDemo, pollPending]);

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
                {label("ASK 跨端权限确认", "ASK PERMISSION")}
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
  const onlineDevice = activeDevices.find((d) => d.online);
  const isOnline = Boolean(onlineDevice);
  const rtt = onlineDevice?.rtt_ms ?? 18;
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
          data-status={isDemo ? "demo" : isOnline ? "online" : "offline"}
          onClick={() => setDrawerOpen(true)}
          title={
            isDemo
              ? label("只读 Demo 预览 · 点击切换主题与语言偏好", "Read-only Demo · Tap for theme & language")
              : isOnline
                ? label(
                    `${onlineDevice?.name || "本地电脑"} 在线 (${rtt}ms · ${policyText} 档) · 点击管理配对与本地插件`,
                    `${onlineDevice?.name || "Local Computer"} online (${rtt}ms · ${policyText}) · Click to manage`,
                  )
                : label(
                    "本地电脑未连接（当前使用项目摘要模式）· 点击查看状态与偏好",
                    "Local computer offline (project summary active) · Tap for status & preferences",
                  )
          }
        >
          <span className="ib-v5-edge-dot" aria-hidden="true" />
          <span>
            {isDemo
              ? label("只读 Demo", "Read-Only Demo")
              : isOnline
                ? isMobile
                  ? label("电脑在线", "Desktop On")
                  : label("本地电脑在线", "Local Computer Online")
                : label("本地电脑未连接", "Local Computer Offline")}
          </span>
        </button>
      )}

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
        initialApprovals={initialApprovals}
      />
    </>
  );
}
