import { useCallback, useEffect, useState } from "react";
import { normalizeError } from "../../api/client";
import {
  buildVerifiedPairingCommands,
  devicesApi,
  notifyDevicesChanged,
  type PairedDeviceItem,
  type StartPairingResponse,
} from "../../api/devices";
import { useLocale } from "../../i18n";
import { OsCommandTerminal } from "../../public/PublicChrome";
import { resolveServerOrigin } from "../../public/editorialTheme";
import "../../public/public.css";
import { humanizeInternalEnum } from "../kit/EditorialProvenance";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { HardwareToggle, TactileButton } from "../kit/TactileControls";

export function DevicesPanel() {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);

  const [devices, setDevices] = useState<PairedDeviceItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [byokConsent, setByokConsent] = useState(true);
  const [pairing, setPairing] = useState<StartPairingResponse | null>(null);
  const [pendingRevokeId, setPendingRevokeId] = useState<number | null>(null);
  const [error, setError] = useState<ErrorLike>(null);

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const devRes = await devicesApi.list(signal);
      if (signal?.aborted) return;
      setDevices(devRes.items ?? []);
    } catch (err) {
      if (!signal?.aborted) {
        setError(normalizeError(err));
      }
    } finally {
      if (!signal?.aborted) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    const ac = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    void loadAll(ac?.signal);
    return () => ac?.abort();
  }, [loadAll]);

  async function handleStartPairing() {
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

  async function handleRevoke(deviceId: number) {
    setBusy(true);
    setError(null);
    try {
      await devicesApi.revoke(deviceId);
      setPendingRevokeId(null);
      await loadAll();
      notifyDevicesChanged();
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleToggleByok(device: PairedDeviceItem, nextVal: boolean) {
    setBusy(true);
    setError(null);
    try {
      await devicesApi.setByokConsent(device.id, nextVal);
      await loadAll();
      notifyDevicesChanged();
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setBusy(false);
    }
  }

  const origin = resolveServerOrigin();
  const cmdPair = pairing ? buildVerifiedPairingCommands(pairing, origin) : null;

  return (
    <div className="ia-settings-panel-stack cp-device-panel" data-testid="devices-panel">
      <section className="ia-settings-card" data-section="devices">
        <header className="ia-settings-card-head">
          <span className="ia-settings-icon" aria-hidden="true">
            <Icon name="terminal" size={18} />
          </span>
          <div className="ia-settings-card-title">
            <div className="ia-settings-card-title-row">
              <h2>{label("连接本地电脑 (出站 WebSocket 守护进程)", "Connect Local Computer (Outbound WSS)")}</h2>
            </div>
            <p>
              {label(
                "免 Docker · 源码与 .env 私钥 0 字节上云；本机通过出站 WebSocket (/api/v1/devices/ws) 提供 <=300ms 源码实证与本地代码插件网关。",
                "Zero Docker · 0 bytes source/secrets uploaded; connects via outbound WebSocket (/api/v1/devices/ws) for <=300ms code proof and local code plugins.",
              )}
            </p>
          </div>
          <div className="ia-settings-card-actions">
            <TactileButton
              variant="primary"
              data-testid="devices-generate-pair-btn"
              disabled={busy}
              onClick={() => void handleStartPairing()}
            >
              {label("生成 6 位配对码", "Generate 6-digit code")}
            </TactileButton>
          </div>
        </header>

        <ErrorNotice error={error} />

        <div className="cp-tactile-pref-row">
          <div className="cp-tactile-pref-copy">
            <label htmlFor="cp-device-byok-toggle">
              {label("配对时同步我的云端 BYOK 模型密钥（方案 C）", "Sync workspace BYOK keys to device keychain (Plan C)")}
            </label>
            <p>
              {label(
                "开启后设备获得 byok:read 权限并直连 OpenAI 兼容模型网关，分析源码不经云端中转；吊销设备后立即失效。",
                "Grants byok:read scope so your device calls your OpenAI-compatible gateway directly without routing code through the cloud.",
              )}
            </p>
          </div>
          <HardwareToggle
            id="cp-device-byok-toggle"
            checked={byokConsent}
            onChange={setByokConsent}
            tactile={false}
            label={label("同步云端 BYOK 密钥", "Sync workspace BYOK keys")}
          />
        </div>

        {pairing && cmdPair && (
          <div className="cp-device-code-box" data-testid="devices-pairing-box">
            <div className="cp-device-code-header">
              <span className="cp-device-code-label">
                {label("6 位配对码（10 分钟内有效 · 自动匹配 OS 终端语法）", "6-digit pairing code (valid 10m · OS-verified syntax)")}
              </span>
              <strong className="cp-device-code-value cp-tabular" data-testid="devices-pairing-code">
                {pairing.pairing_code}
              </strong>
            </div>
            <OsCommandTerminal
              testIdPrefix="devices-os-cmd"
              powershell={cmdPair.powershell}
              posix={cmdPair.posix}
            />
          </div>
        )}
      </section>

      <section className="ia-settings-card" data-section="paired-devices-list">
        <header className="ia-settings-card-head">
          <span className="ia-settings-icon" aria-hidden="true">
            <Icon name="layers" size={18} />
          </span>
          <div className="ia-settings-card-title">
            <div className="ia-settings-card-title-row">
              <h2>{label("已配对设备", "Paired Devices")}</h2>
            </div>
            <p>
              {label(
                "在线状态反映出站 WebSocket 心跳与实时 RTT；离线时自动降级读取最近同步的项目厚证据包。",
                "Online status reflects live WebSocket RTT; offline sessions fall back seamlessly to thick ProjectCard evidence.",
              )}
            </p>
          </div>
          <div className="ia-settings-card-actions">
            <TactileButton variant="secondary" disabled={loading || busy} onClick={() => void loadAll()}>
              {label("刷新列表", "Refresh")}
            </TactileButton>
          </div>
        </header>

        {loading && devices.length === 0 ? (
          <p role="status" className="ia-diag-muted">
            {label("正在加载设备列表…", "Loading devices…")}
          </p>
        ) : devices.length === 0 ? (
          <p className="ia-diag-muted">
            {label("暂未配对本地设备。纯云端练习与手机刷题不受影响。", "No paired devices yet. Cloud practice works without a CLI device.")}
          </p>
        ) : (
          <ul className="cp-device-list">
            {devices.map((dev) => {
              const revoked = Boolean(dev.revoked_at);
              return (
                <li
                  key={dev.id}
                  className={`cp-device-item${revoked ? " is-revoked" : ""}`}
                  data-testid={`device-item-${dev.id}`}
                >
                  <div className="cp-device-item-main">
                    <div className="cp-device-item-title">
                      <strong>{dev.name}</strong>
                      <span
                        className={`cp-device-badge ${revoked ? "is-revoked" : dev.online ? "is-online" : "is-offline"}`}
                      >
                        {revoked
                          ? label("已吊销", "Revoked")
                          : dev.online
                            ? label(
                                `在线${dev.rtt_ms != null ? ` · ${dev.rtt_ms}ms` : ""}`,
                                `Online${dev.rtt_ms != null ? ` · ${dev.rtt_ms}ms` : ""}`,
                              )
                            : label("离线 · 厚证据包", "Offline · Thick Card")}
                      </span>
                      {dev.policy_mode && !revoked && (
                        <span
                          className="cp-device-cap-pill"
                          title={label("权限档位仅限在本机通过 interviewbuddy policy mode 切换", "Switch policy mode locally via interviewbuddy policy mode")}
                        >
                          {humanizeInternalEnum(dev.policy_mode, english)}
                        </span>
                      )}
                    </div>
                    <div className="cp-device-caps">
                      {(dev.capabilities ?? []).map((cap) => (
                        <span key={cap} className="cp-device-cap-pill">
                          {humanizeInternalEnum(cap, english)}
                        </span>
                      ))}
                      {typeof dev.plugins_count === "number" && dev.plugins_count > 0 && (
                        <span className="cp-device-cap-pill">
                          {label(`${dev.plugins_count} 个本地插件`, `${dev.plugins_count} local plugins`)}
                        </span>
                      )}
                      {dev.repos?.length > 0 && (
                        <span className="cp-device-cap-pill">
                          {label(`${dev.repos.length} 个仓库`, `${dev.repos.length} repos`)}
                        </span>
                      )}
                      {!revoked && (
                        <span className="cp-device-cap-pill">
                          {label("权限仅限本机 CLI 切档", "Local CLI Policy Only")}
                        </span>
                      )}
                    </div>
                  </div>
                  {!revoked && (
                    <div className="cp-device-item-actions">
                      <HardwareToggle
                        id={`cp-dev-byok-${dev.id}`}
                        checked={dev.byok_sync_consented}
                        onChange={(next) => void handleToggleByok(dev, next)}
                        tactile={false}
                        label={label("BYOK 同步", "BYOK sync")}
                      />
                      {pendingRevokeId === dev.id ? (
                        <div className="cp-device-confirm-row">
                          <TactileButton
                            variant="danger"
                            data-testid={`device-revoke-confirm-${dev.id}`}
                            disabled={busy}
                            onClick={() => void handleRevoke(dev.id)}
                          >
                            {label("确认吊销", "Confirm revoke")}
                          </TactileButton>
                          <TactileButton
                            variant="ghost"
                            disabled={busy}
                            onClick={() => setPendingRevokeId(null)}
                          >
                            {label("取消", "Cancel")}
                          </TactileButton>
                        </div>
                      ) : (
                        <TactileButton
                          variant="ghost"
                          data-testid={`device-revoke-btn-${dev.id}`}
                          disabled={busy}
                          onClick={() => setPendingRevokeId(dev.id)}
                        >
                          {label("吊销", "Revoke")}
                        </TactileButton>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}
