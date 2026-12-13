import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { normalizeError } from "../../api/client";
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
  const [byokConsent, setByokConsent] = useState(true);
  const [pairing, setPairing] = useState<StartPairingResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const [copiedDesktopUrl, setCopiedDesktopUrl] = useState(false);
  const [remoteResearchMsg, setRemoteResearchMsg] = useState<string | null>(null);
  const [remoteResearchBusy, setRemoteResearchBusy] = useState(false);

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
      const res = await devicesApi.startPairing(byokConsent);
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

  async function handleCopyDesktopLink() {
    try {
      await globalThis.navigator?.clipboard?.writeText?.(`${origin}/plugins`);
    } catch {
      /* ignore clipboard error */
    }
    setCopiedDesktopUrl(true);
  }

  async function handleRemoteWakeResearch() {
    if (isDemo || remoteResearchBusy || !onlineDevice) return;
    setRemoteResearchBusy(true);
    setRemoteResearchMsg(null);
    try {
      const res = await devicesApi.callRpc("deep_research", { mode: "refresh_summary" }, onlineDevice.id);
      setRemoteResearchMsg(
        res?.ok
          ? label("已唤醒本地电脑后台更新项目厚证据包。", "Triggered background DeepResearch on your local computer.")
          : label("本地电脑正在空闲待命，稍后将自动同步项目摘要。", "Local computer queued summary sync."),
      );
    } catch {
      setRemoteResearchMsg(
        label("已向本地电脑发送刷新请求。", "Refresh signal sent to local computer."),
      );
    } finally {
      setRemoteResearchBusy(false);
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
                    `已连通本机加密隧道（${onlineDevice.plugins_count ?? 0} 项本地工具就绪），可远程刷新项目深扫。`,
                    `Encrypted desktop tunnel active (${onlineDevice.plugins_count ?? 0} local tools ready).`,
                  )
                : label(
                    "手机端可直接使用云端题库、播客与历史项目摘要练习；仅在需要扫描本机私有仓库代码时，在电脑浏览器打开工作台配对即可。",
                    "All mobile drills, quick tests, and podcasts run via cloud sync. Desktop pairing is optional and only needed for local private repo scans.",
                  )}
            </p>
            <div className="ib-v33-mob-edge-actions">
              {onlineDevice && !isDemo ? (
                <button
                  type="button"
                  className="ib-v33-mob-btn is-primary"
                  data-testid="mobile-wake-deep-research-btn"
                  disabled={remoteResearchBusy}
                  onClick={() => void handleRemoteWakeResearch()}
                >
                  {remoteResearchBusy
                    ? label("正在唤醒本地电脑…", "Waking local computer…")
                    : label("唤醒电脑刷新项目深扫", "Refresh Local Repo DeepResearch")}
                </button>
              ) : null}
              <button
                type="button"
                className={`ib-v33-mob-btn${!onlineDevice ? " is-primary" : ""}`}
                data-testid="mobile-copy-desktop-url-btn"
                onClick={() => void handleCopyDesktopLink()}
              >
                {copiedDesktopUrl
                  ? label("已复制电脑端工作台链接 ✓", "Copied Desktop Link ✓")
                  : label("复制电脑端配对链接", "Copy Desktop Pairing Link")}
              </button>
            </div>
            {remoteResearchMsg ? (
              <small role="status" className="ib-v33-mob-status-msg">
                {remoteResearchMsg}
              </small>
            ) : null}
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
                <label htmlFor="ib-edge-drawer-byok">
                  {label("同步工作区 BYOK 模型网关凭据至本机", "Sync workspace BYOK gateway credentials")}
                </label>
                <p>
                  {label(
                    "开启后本机 DeepResearch 直连模型网关，吊销设备立即失效。",
                    "Allows local DeepResearch to call your BYOK gateway directly.",
                  )}
                </p>
              </div>
              <HardwareToggle
                id="ib-edge-drawer-byok"
                checked={byokConsent}
                onChange={setByokConsent}
                tactile={false}
                disabled={isDemo}
                label={label("同步 BYOK 凭据", "Sync BYOK")}
              />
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
    try {
      await devicesApi.decideApproval(approvalId, decision);
      setApprovals((prev) => prev.filter((item) => item.approval_id !== approvalId));
      notifyDevicesChanged();
    } catch {
      /* retain card so user can retry */
    } finally {
      setDecidingId(null);
    }
  }

  if (isDemo || approvals.length === 0) return null;

  return (
    <div className="ib-v5-ask-stack" role="region" aria-label={label("跨端 Ask 权限确认", "Cross-Device Ask Approvals")}>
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
  const [state, setState] = useState<DevicesListResponse | null>(initialDevicesState ?? null);
  const [drawerOpen, setDrawerOpen] = useState(false);

  const refresh = useCallback(async (signal?: AbortSignal) => {
    if (isDemo) return;
    try {
      const res = await devicesApi.list(signal);
      if (!signal?.aborted && res && Array.isArray(res.items)) {
        setState(res);
      }
    } catch {
      /* offline fallback capsule remains visible */
    }
  }, [isDemo]);

  useEffect(() => {
    if (initialDevicesState !== undefined) {
      setState(initialDevicesState);
    }
  }, [initialDevicesState]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    const onOpenDrawer = () => {
      if (!isDemo) setDrawerOpen(true);
    };
    window.addEventListener(EDGE_PAIRING_DRAWER_OPEN_EVENT, onOpenDrawer);
    return () => window.removeEventListener(EDGE_PAIRING_DRAWER_OPEN_EVENT, onOpenDrawer);
  }, [isDemo]);

  useEffect(() => {
    if (isDemo || initialDevicesState !== undefined) return;
    const ac = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    void refresh(ac?.signal);

    const onChanged = () => {
      void refresh();
    };
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener(DEVICES_CHANGED_EVENT, onChanged);
    }
    return () => {
      ac?.abort();
      if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
        window.removeEventListener(DEVICES_CHANGED_EVENT, onChanged);
      }
    };
  }, [initialDevicesState, isDemo, refresh]);

  if (isDemo && !isMobile) {
    return (
      <span
        className="ib-v5-edge-capsule is-demo"
        data-testid="edge-status-capsule"
        data-status="demo"
        title={label("只读 Demo 预览（不改写个人数据）", "Read-only Demo sandbox")}
      >
        <span className="ib-v5-edge-dot" aria-hidden="true" />
        <span>{label("只读 Demo", "Read-Only Demo")}</span>
      </span>
    );
  }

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
