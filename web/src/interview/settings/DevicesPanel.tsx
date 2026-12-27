import { useEffect, useState } from "react";
import { normalizeError } from "../../api/client";
import { curriculumApi, type CloudSourcePolicyState } from "../../api/curriculum";
import {
  buildVerifiedPairingCommands,
  devicesApi,
  deviceLatency,
  isLiveDevice,
  notifyDevicesChanged,
  type PairedDeviceItem,
  type StartPairingResponse,
} from "../../api/devices";
import { invalidateDeviceState, useAppQuery, useOptionalQueryClient } from "../../query/client";
import { devicesListQuery } from "../../query/keys";
import { useLocale } from "../../i18n";
import { OsCommandTerminal } from "../../public/PublicChrome";
import { resolveServerOrigin } from "../../public/editorialTheme";
import "../../public/terminal.css";
import { humanizeInternalEnum } from "../kit/EditorialProvenance";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { SkeletonRows } from "../kit/MotionFeedback";
import { HardwareToggle, TactileButton } from "../kit/TactileControls";
import { useIsMobile } from "../mobile/useMobileViewport";
import { usePackCapabilities } from "../packCapabilities";
import { OfflineReconnectStrip } from "./OfflineReconnectStrip";

export function DevicesPanel() {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const isMobile = useIsMobile();
  const caps = usePackCapabilities();

  const queryClient = useOptionalQueryClient();
  const devicesQuery = useAppQuery({
    ...devicesListQuery(),
    enabled: caps.hydrated && caps.canRepoScan,
  });
  const devices: PairedDeviceItem[] = devicesQuery.data?.items ?? [];
  const loading = devicesQuery.isPending && !devicesQuery.data;
  const [busy, setBusy] = useState(false);
  const [pairing, setPairing] = useState<StartPairingResponse | null>(null);
  const [pendingRevokeId, setPendingRevokeId] = useState<number | null>(null);
  const [actionError, setActionError] = useState<ErrorLike>(null);
  const [sourcePolicy, setSourcePolicy] = useState<CloudSourcePolicyState | null>(null);
  const [policyBusy, setPolicyBusy] = useState(false);
  const error: ErrorLike = actionError ?? (devicesQuery.error ? normalizeError(devicesQuery.error) : null);
  const setError = setActionError;

  useEffect(() => {
    if (!caps.hydrated || !caps.canRepoScan) return;
    let cancelled = false;
    curriculumApi
      .getCloudSourcePolicy()
      .then((res) => {
        if (!cancelled) setSourcePolicy(res);
      })
      .catch(() => {
        /* ignore if unavailable */
      });
    return () => {
      cancelled = true;
    };
  }, [caps.hydrated, caps.canRepoScan]);

  async function handleToggleCloudSource(nextVal: boolean) {
    if (policyBusy || sourcePolicy?.is_demo) return;
    setPolicyBusy(true);
    setError(null);
    try {
      const updated = await curriculumApi.updateCloudSourcePolicy(nextVal);
      setSourcePolicy(updated);
      notifyDevicesChanged();
      window.dispatchEvent(new Event("interview-context-changed"));
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setPolicyBusy(false);
    }
  }

  const loadAll = async () => {
    setActionError(null);
    if (queryClient) {
      invalidateDeviceState(queryClient);
      return;
    }
    await devicesQuery.refetch();
  };

  async function handleStartPairing() {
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

  const origin = resolveServerOrigin();
  const cmdPair = pairing ? buildVerifiedPairingCommands(pairing, origin) : null;
  const activeDevices = devices.filter((dev) => !dev.revoked_at);
  const hasPairedDevices = activeDevices.length > 0;

  if (!caps.canRepoScan) {
    return (
      <section className="ia-settings-card" data-testid="devices-disabled-notice">
        <header className="ia-settings-card-head">
          <div className="ia-settings-card-title">
            <h2>{label("当前方向无需配对本地设备", "Local Device Pairing Not Needed")}</h2>
            <p>
              {label(
                "管理咨询与商业分析方向无需连接本地代码仓库，你可以直接在网页和手机端完成全部案例与语音练习。",
                "Management Consulting & Strategy BA practice runs fully in your browser without pairing a local code device.",
              )}
            </p>
          </div>
        </header>
      </section>
    );
  }

  const pairedDevicesSection = (
      <section className="ia-settings-card" data-section="paired-devices-list">
        <header className="ia-settings-card-head">
          <span className="ia-settings-icon" aria-hidden="true">
            <Icon name="laptop" size={18} />
          </span>
          <div className="ia-settings-card-title">
            <div className="ia-settings-card-title-row">
              <h2>{label("已配对的本地电脑", "Paired Computers")}</h2>
            </div>
            <p>
              {label(
                "配对一次即开启无窗开机常驻；离线时可直接一键唤醒，无需重新生成配对码。",
                "Silent background autostart is registered on pairing; wake an offline computer in one click without re-pairing.",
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
          <SkeletonRows
            rows={2}
            compact
            label={label("正在加载设备列表…", "Loading devices…")}
          />
        ) : devices.length === 0 ? (
          <p className="ia-diag-muted">
            {label("暂未配对本地设备。纯云端练习与手机刷题不受影响。", "No paired devices yet. Cloud practice works without a CLI device.")}
          </p>
        ) : (
          <ul className="cp-device-list">
            {devices.map((dev) => {
              const revoked = Boolean(dev.revoked_at);
              const connected = isLiveDevice(dev);
              return (
                <li
                  key={dev.id}
                  className={`cp-device-item${revoked ? " is-revoked" : ""}${!revoked && !connected ? " is-offline-paired" : ""}`}
                  data-testid={`device-item-${dev.id}`}
                >
                  <div className="cp-device-item-main">
                    <div className="cp-device-item-title">
                      <strong>{dev.name}</strong>
                      <span
                        className={`cp-device-badge ${revoked ? "is-revoked" : connected ? "is-online" : "is-offline"}`}
                      >
                        {revoked
                          ? label("已吊销", "Revoked")
                          : connected
                            ? label(
                                `在线${deviceLatency(dev)}`,
                                `Online${deviceLatency(dev)}`,
                              )
                            : label("已配对，未连接", "Paired, offline")}
                      </span>
                      {dev.policy_mode && connected && (
                        <span
                          className="cp-device-cap-pill"
                          title={label("权限档位仅限在本机通过 interviewbuddy policy mode 切换", "Switch policy mode locally via interviewbuddy policy mode")}
                        >
                          {humanizeInternalEnum(dev.policy_mode, english)}
                        </span>
                      )}
                    </div>
                    {!revoked && <div className="cp-device-caps">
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
                    </div>}
                    {!revoked && !connected && (
                      <OfflineReconnectStrip
                        testIdPrefix={`device-reconnect-${dev.id}`}
                        compact
                        showWakeButton={!isMobile}
                        disabled={busy}
                        isOnline={connected}
                        onRefresh={() => void loadAll()}
                      />
                    )}
                  </div>
                  {!revoked && (
                    <div className="cp-device-item-actions">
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
  );

  const pairNewComputerSection = (
      <section className="ia-settings-card" data-section="devices">
        <header className="ia-settings-card-head">
          <span className="ia-settings-icon" aria-hidden="true">
            <Icon name="terminal" size={18} />
          </span>
          <div className="ia-settings-card-title">
            <div className="ia-settings-card-title-row">
              <h2>{hasPairedDevices ? label("配对一台新电脑", "Pair a New Computer") : label("连接本地电脑", "Connect a computer")}</h2>
            </div>
            <p>
              {hasPairedDevices
                ? label(
                    "仅在首次接入新电脑时需要生成 6 位配对码；支持 npx / uv 官方源一步安装并自动启用无窗开机常驻。",
                    "Only needed when adding another computer. Supports official npx / uv one-step pairing with automatic silent autostart.",
                  )
                : label(
                    "在存放项目的电脑上运行 npx / uv 官方命令或站点脚本完成配对，自动注册无窗开机常驻与一键唤醒。",
                    "Run the official npx / uv command (or site script) on your computer to register silent autostart and one-click wake.",
                  )}
            </p>
          </div>
          <div className="ia-settings-card-actions">
            <TactileButton
              variant={hasPairedDevices ? "secondary" : "primary"}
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
            <strong>
              {label("本机直连模型", "Connect models on this computer")}
            </strong>
            <p>
              {label(
                "配对后，在终端运行 interviewbuddy model setup。密钥保存在系统钥匙串，电脑直接连接模型服务商或 Ollama。",
                "After pairing, run interviewbuddy model setup in a terminal. The desktop helper uses your OS keychain and connects to the provider or Ollama directly.",
              )}
            </p>
          </div>
        </div>

        {pairing && cmdPair && (
          <div className="cp-device-code-box" data-testid="devices-pairing-box">
            <div className="cp-device-code-header">
              <span className="cp-device-code-label">
                {label("6 位配对码（10 分钟内有效 · 推荐 npx / uv 官方源，兼容 OS 脚本）", "6-digit pairing code (valid 10m · official npx / uv & OS scripts)")}
              </span>
              <strong className="cp-device-code-value cp-tabular" data-testid="devices-pairing-code">
                {pairing.pairing_code}
              </strong>
            </div>
            <OsCommandTerminal
              testIdPrefix="devices-os-cmd"
              {...cmdPair}
            />
          </div>
        )}
      </section>
  );

  return (
    <div className="ia-settings-panel-stack cp-device-panel" data-testid="devices-panel">
      {hasPairedDevices ? pairedDevicesSection : pairNewComputerSection}
      {hasPairedDevices ? pairNewComputerSection : pairedDevicesSection}

      <section className="ia-settings-card" data-section="cloud-source-opt-in" data-testid="cloud-source-policy-card">
        <header className="ia-settings-card-head">
          <span className="ia-settings-icon" aria-hidden="true">
            <Icon name="shield-check" size={18} />
          </span>
          <div className="ia-settings-card-title">
            <div className="ia-settings-card-title-row">
              <h2>{label("本机源码与文件联动授权", "Local Source & File Opt-In")}</h2>
              {sourcePolicy ? (
                <span
                  className={`cp-device-badge ${sourcePolicy.effective_allowed ? "is-online" : "is-offline"}`}
                  data-testid="cloud-source-policy-status"
                >
                  {sourcePolicy.is_demo
                    ? label("演示只读 · 已锁定关闭", "Demo read-only")
                    : sourcePolicy.effective_allowed
                      ? label("已开启原样切片联动", "Enabled (bounded slices)")
                      : label("默认关闭（仅摘要上云）", "Disabled by default")}
                </span>
              ) : null}
            </div>
            <p>
              {label(
                "开启后，精读与对话中的 AI 教练可通过本机电脑助手按需读取你已授权目录中的源码切片（≤150 行），原样呈现变量与业务逻辑，无需语义脱敏。",
                "When enabled alongside local CLI scope grant, the AI tutor can read bounded (<=150-line) source slices verbatim via your desktop helper.",
              )}
            </p>
          </div>
          <div className="ia-settings-card-actions">
            <label
              htmlFor="cp-cloud-source-policy-toggle"
              className="cp-policy-switch"
              data-testid="cloud-source-policy-toggle-wrap"
            >
              <HardwareToggle
                id="cp-cloud-source-policy-toggle"
                testId="cloud-source-policy-toggle"
                checked={Boolean(sourcePolicy?.allow_cloud_source_transfer)}
                disabled={policyBusy || !sourcePolicy || sourcePolicy.is_demo}
                onChange={(next) => void handleToggleCloudSource(next)}
                label={label(
                  "允许云端模型读取已授权源码切片",
                  "Allow cloud LLM access to authorized source slices",
                )}
              />
              <span>
                {sourcePolicy?.allow_cloud_source_transfer
                  ? label("已同意联动", "Allowed")
                  : label("关闭", "Off")}
              </span>
            </label>
          </div>
        </header>

        <ul className="cp-policy-guardrails">
          <li>
            <strong>{label("1. 双端显式授权：", "1. Dual-side opt-in: ")}</strong>
            {label(
              "须同时开启此处工作区开关，并在本机 CLI 为目标仓库授予 --scope source 权限。",
              "Requires both this workspace toggle and local CLI --scope source grant.",
            )}
          </li>
          <li>
            <strong>{label("2. 仅限内存推理、云端零落盘：", "2. Zero server persistence: ")}</strong>
            {label(
              "切片仅在当前会话 LLM 推理上下文中使用，严禁写入云端数据库、RAG 索引或日志。",
              "Slices stay strictly in ephemeral LLM context and are never persisted on cloud storage.",
            )}
          </li>
          <li>
            <strong>{label("3. 本机强拦截高敏凭据：", "3. Local secret blocklist: ")}</strong>
            {label(
              ".env、私钥、证书与密钥文件永远在离开本机前被本地黑名单直接拦截。",
              ".env files, private keys, and credentials are always blocked locally before leaving your device.",
            )}
          </li>
          <li>
            <strong>{label("4. 按需微切片、支持行号漂移自愈：", "4. Bounded slices with symbol self-healing: ")}</strong>
            {label(
              "单次最多 150 行，按函数/类符号自动重定位，重构改行号后依然准确读取。",
              "Capped at 150 lines per call with automatic symbol re-location after refactors.",
            )}
          </li>
        </ul>

        <div className="cp-device-code-box">
          <div className="cp-device-code-header">
            <span className="cp-device-code-label">
              {label("本机仓库授权与启动连接命令", "Local repository grant & connect commands")}
            </span>
          </div>
          <OsCommandTerminal
            testIdPrefix="source-policy-os-cmd"
            powershell={`interviewbuddy policy grant-repository <repo_url> --scope source --yes\ninterviewbuddy up`}
            posix={`interviewbuddy policy grant-repository <repo_url> --scope source --yes\ninterviewbuddy up`}
          />
        </div>
      </section>
    </div>
  );
}
