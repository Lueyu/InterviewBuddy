import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { normalizeError } from "../../api/client";
import {
  DEVICES_CHANGED_EVENT,
  devicesApi,
  isLiveDevice,
  openEdgePairingDrawer,
  type PairedDeviceItem,
  type TierCLocalPluginItem,
} from "../../api/devices";
import { useAppQuery, useOptionalQueryClient } from "../../query/client";
import { devicePluginsQuery, devicesListQuery } from "../../query/keys";
import { useLocale } from "../../i18n";
import { OsCommandTerminal } from "../../public/PublicChrome";
import { resolveServerOrigin } from "../../public/editorialTheme";
import "../../public/terminal.css";
import { DreamReportCard } from "../chat/DreamReportCard";
import { PluginsKeySocketDoodle } from "../kit/ConsoleArtwork";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { HardwareToggle, TactileButton } from "../kit/TactileControls";
import { useIsMobile } from "../mobile/useMobileViewport";
import { usePackCapabilities } from "../packCapabilities";
import { DevicesPanel } from "./DevicesPanel";
import { BYOK_NOTICE } from "./localByokVault";

function defaultSkillPrompt(english: boolean): string {
  return english ? "vLLM performance" : "vLLM 推理优化追问";
}

function slugifySkillPrompt(prompt: string): string {
  const lower = prompt.toLowerCase();
  if (lower.includes("vllm")) return "custom.vllm-inference-tuning";
  if (lower.includes("rag") || lower.includes("检索")) return "custom.hybrid-rag-eval";
  if (lower.includes("mcp") || lower.includes("插件")) return "custom.mcp-gateway-cache";
  return "custom.agent-arch-drill";
}

function buildNlSkillDiffPreview(prompt: string, english: boolean): {
  skillId: string;
  diffLines: string[];
  exportedJson: string;
} {
  const trimmed = prompt.trim() || defaultSkillPrompt(english);
  const skillId = slugifySkillPrompt(trimmed);
  const hotwords =
    skillId === "custom.vllm-inference-tuning"
      ? ["PagedAttention", "Continuous Batching", "Chunked Prefill", "KV Cache Quant"]
      : ["Prefix KV Cache", "Idempotency Key", "Hybrid RRF", "Outbound WSS"];
  const checkpoints =
    skillId === "custom.vllm-inference-tuning"
      ? english
        ? ["VRAM fragmentation ratio", "TTFT vs TPOT latency tradeoff curve"]
        : ["显存碎片率对比", "TTFT 与 TPOT 吞吐延迟折中曲线"]
      : english
        ? ["Quantified P99 latency budget", "Failure recovery & idempotency boundary"]
        : ["量化 P99 尾延迟预算", "断网重连与幂等恢复边界"];

  const diffLines = [
    `+ "skill_id": "${skillId}",`,
    `+ "prompt_intent": ${JSON.stringify(trimmed)},`,
    `+ "asr_hotwords": ${JSON.stringify(hotwords)},`,
    `+ "rubric_checkpoints": ${JSON.stringify(checkpoints)}`,
  ];

  const exportedJson = JSON.stringify(
    {
      pack_base: "ai-engineering",
      skill_id: skillId,
      intent: trimmed,
      asr_hotwords: hotwords,
      rubric_checkpoints: checkpoints,
      declarative_only: true,
    },
    null,
    2,
  );

  return { skillId, diffLines, exportedJson };
}

export interface PluginsAndEdgeCenterProps {
  embeddedInSettings?: boolean;
  initialDevices?: PairedDeviceItem[];
  initialPlugins?: TierCLocalPluginItem[];
}

export function PluginsAndEdgeCenter({
  embeddedInSettings = false,
  initialDevices,
  initialPlugins,
}: PluginsAndEdgeCenterProps) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const isMobile = useIsMobile();
  const caps = usePackCapabilities();
  const [mobileCopyStatus, setMobileCopyStatus] = useState<"idle" | "copied" | "failed">("idle");
  const isDemo = false;

  // Tier B: NL Skill Creator state
  const [nlPrompt, setNlPrompt] = useState(defaultSkillPrompt(english));
  const [exportCopyState, setExportCopyState] = useState<{ ok: boolean; message: string } | null>(null);

  // Tier C: Paired Edge Devices & Local Zero-Cloud Plugins
  const queryClient = useOptionalQueryClient();
  const useRemoteDevices = caps.hydrated && caps.canRepoScan && !isDemo && initialDevices === undefined && initialPlugins === undefined;
  const devicesQuery = useAppQuery({
    ...devicesListQuery(),
    enabled: useRemoteDevices,
  });

  const devices: PairedDeviceItem[] = useMemo(() => {
    if (initialDevices !== undefined) return initialDevices;
    const rawActiveDevs = (devicesQuery.data?.items ?? []).filter((d) => !d.revoked_at);
    const seenNames = new Set<string>();
    return rawActiveDevs.filter((d) => {
      if (isLiveDevice(d)) {
        seenNames.add(d.name);
        return true;
      }
      if (seenNames.has(d.name)) return false;
      seenNames.add(d.name);
      return true;
    });
  }, [initialDevices, devicesQuery.data]);

  const preferredDeviceId = useMemo(() => {
    const preferred = devices.find(isLiveDevice) ?? devices[0] ?? null;
    return preferred?.id ?? null;
  }, [devices]);

  const [manualDeviceId, setManualDeviceId] = useState<number | null>(
    initialDevices?.[0]?.id ?? null,
  );
  const selectedDeviceId =
    manualDeviceId != null && devices.some((d) => d.id === manualDeviceId)
      ? manualDeviceId
      : preferredDeviceId;

  const pluginsQuery = useAppQuery({
    ...devicePluginsQuery(selectedDeviceId ?? 0),
    enabled: useRemoteDevices && selectedDeviceId != null,
  });

  const [pluginsOverride, setPluginsOverride] = useState<TierCLocalPluginItem[] | null>(
    initialPlugins ?? null,
  );
  const plugins: TierCLocalPluginItem[] = pluginsOverride ?? pluginsQuery.data ?? [];

  const loadingPlugins =
    useRemoteDevices &&
    ((devicesQuery.isPending && !devicesQuery.data) ||
      (selectedDeviceId != null && pluginsQuery.isPending && !pluginsQuery.data));
  const [selectionError, setSelectionError] = useState<ErrorLike>(null);
  const pluginError: ErrorLike =
    selectionError ??
    (devicesQuery.error ? normalizeError(devicesQuery.error) : null) ??
    (pluginsQuery.error ? normalizeError(pluginsQuery.error) : null);

  const { refetch: refetchDevices } = devicesQuery;
  const { refetch: refetchPlugins } = pluginsQuery;

  // Fallback event listener only when mounted standalone without AppQueryProvider
  useEffect(() => {
    if (!useRemoteDevices || queryClient) return;
    const onChanged = () => {
      void refetchDevices();
      if (selectedDeviceId != null) {
        void refetchPlugins();
      }
    };
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener(DEVICES_CHANGED_EVENT, onChanged);
    }
    return () => {
      if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
        window.removeEventListener(DEVICES_CHANGED_EVENT, onChanged);
      }
    };
  }, [useRemoteDevices, queryClient, refetchDevices, refetchPlugins, selectedDeviceId]);

  async function handleSelectDevice(deviceId: number) {
    setManualDeviceId(deviceId);
    setPluginsOverride(null);
    setSelectionError(null);
    if (isDemo || useRemoteDevices) return;
    try {
      const plugRes = await devicesApi.listPlugins(deviceId);
      const items = plugRes.items ?? [];
      setPluginsOverride(items);
    } catch (err) {
      setSelectionError(normalizeError(err));
    }
  }

  const nlPreview = buildNlSkillDiffPreview(nlPrompt, english);

  const [diffOpen, setDiffOpen] = useState(false);

  if (!caps.hydrated && initialDevices === undefined && initialPlugins === undefined) {
    return <div className="ib-v5-hub-page" role="status" aria-label={label("正在读取账号能力…", "Loading capabilities…")} />;
  }

  if (!caps.canRepoScan) {
    return (
      <div className="ib-v5-hub-page ib-v32-console-canvas" data-testid="plugins-consulting-unavailable">
        <section className="ib-v5-card">
          <h1 className="ib-v32-hub-title">
            {label("本地代码插件仅用于技术工程方向", "Local Code Plugins Are for Engineering Track")}
          </h1>
          <p className="ia-diag-muted">
            {label(
              "当前账号绑定「管理咨询」，所有 Case 案例拆解、Market Sizing、PEI 追问与资料库检索均可直接在网页使用，无需配置本地插件或 CLI 设备。",
              "Your account is bound to Management Consulting. Case drills, Market Sizing, PEI coaching, and document search all work directly in your browser without local plugins.",
            )}
          </p>
          <div className="ib-v5-pill-strip">
            <Link to="/chat" className="ib-v5-tab-pill is-active">
              {label("返回案例演练 →", "Back to Case Practice →")}
            </Link>
            <Link to="/settings?tab=models" className="ib-v5-tab-pill">
              {label("前往模型设置", "Model Settings")}
            </Link>
          </div>
        </section>
      </div>
    );
  }

  if (isMobile && !embeddedInSettings) {
    const onlineDevice = devices.find(isLiveDevice) ?? null;
    const origin = resolveServerOrigin();
    return (
      <div className="ib-v33-mob-exam-stage" data-testid="mobile-plugins-readonly-guard">
        <article className="ib-v33-mob-card">
          <div className="ib-v33-mob-card-top">
            <h3>
              {onlineDevice
                ? label(`● ${onlineDevice.name} · 在线`, `● ${onlineDevice.name} · Online`)
                : label("本地电脑与插件管理（电脑端专属）", "Local Computer & Plugins (Desktop Only)")}
            </h3>
            <span className="ib-v33-mob-seal-tag">{label("源码零上传", "Zero Upload")}</span>
          </div>
          <p className="ib-v33-mob-card-desc">
            {label(
              "本地电脑 CLI 配对命令、已有插件配置查看与目录权限仅支持在电脑端操作；手机端专注于随时开口伴学、语音模拟面与通勤播客。",
              "CLI pairing commands, installed plugin configs, and host policies are managed on your computer; mobile focuses on voice drills and audio review.",
            )}
          </p>
          <button
            type="button"
            className="ib-v33-mob-cta"
            data-testid="mobile-plugins-copy-url-btn"
            onClick={async () => {
              const targetUrl = `${origin}/plugins`;
              setMobileCopyStatus("idle");
              try {
                const clipboard = globalThis.navigator?.clipboard;
                if (!clipboard?.writeText) {
                  throw new Error("Clipboard unavailable");
                }
                await clipboard.writeText(targetUrl);
                setMobileCopyStatus("copied");
              } catch {
                setMobileCopyStatus("failed");
              }
            }}
          >
            {mobileCopyStatus === "copied"
              ? label("已复制电脑端管理链接 ✓", "Copied Desktop Link ✓")
              : mobileCopyStatus === "failed"
                ? label("复制失败，请手动复制", "Copy failed — copy manually")
                : label("复制电脑端工作台链接", "Copy Desktop Link")}
          </button>
          {mobileCopyStatus === "failed" && (
            <div data-testid="mobile-plugins-copy-error" role="alert" style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
              <small>
                {label(
                  "复制失败，请手动复制下方电脑端管理链接：",
                  "Copy failed. Please copy the desktop link manually below:",
                )}
              </small>
              <input
                type="text"
                readOnly
                data-testid="mobile-plugins-manual-url"
                aria-label={label("手动复制电脑端管理链接", "Desktop link for manual copy")}
                className="ib-v5-input"
                value={`${origin}/plugins`}
              />
            </div>
          )}
          <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
            <Link to="/chat" className="ib-v33-mob-cta is-primary" style={{ textAlign: "center", textDecoration: "none" }}>
              {label("返回口述伴学 →", "Back to Voice Companion →")}
            </Link>
            <Link
              to="/settings?tab=devices"
              className="ib-v33-mob-cta"
              data-testid="mobile-plugins-back-settings-link"
              style={{ textAlign: "center", textDecoration: "none" }}
            >
              {label("返回设置 · 本地设备", "Back to Settings · Devices")}
            </Link>
          </div>
        </article>
      </div>
    );
  }

  return (
    <div
      className={embeddedInSettings ? "ia-settings-panel-stack" : "ib-v5-hub-page ib-v32-console-canvas"}
      data-testid="plugins-and-edge-center"
    >
      {!embeddedInSettings && (
        <header className="ib-v32-hub-head">
          <div className="ib-v32-hub-head-left">
            <h1 className="ib-v32-hub-title">
              {label("能力包与本地插件", "Packs & Local Plugins")}
            </h1>
            <PluginsKeySocketDoodle />
          </div>
          <div className="ib-v5-pill-strip">
            {!isDemo && (
              <TactileButton
                variant="secondary"
                size="sm"
                data-testid="plugins-open-edge-drawer-btn"
                onClick={() => openEdgePairingDrawer()}
              >
                {label("连接新电脑", "Connect Computer")}
              </TactileButton>
            )}
            <Link to="/settings?tab=models" className="ib-v5-tab-pill" data-testid="plugins-to-settings-link">
              {label("模型与系统设置 →", "Models & Settings →")}
            </Link>
          </div>
        </header>
      )}

      <div className="ib-v5-split-grid">
        {/* Left Column: Active Domain Pack + 1-Line NL Skill Creator */}
        <section className="ib-v5-card ib-v32-pack-card" data-testid="tier-b-pack-panel">
          <div className="ib-v5-plugin-top">
            <h2 className="ib-v5-card-title">
              {label("AI 工程求职包", "AI Engineering Pack")}
            </h2>
            <span className="ib-v32-status-chip is-warn">
              {label("模板预览", "Template preview")}
            </span>
          </div>

          <p className="ia-diag-muted">
            {label(
              "用 AI 工程方向的示例预览追问规则、语音热词和评分要点。",
              "Preview follow-up questions, speech terms and scoring criteria for AI engineering.",
            )}
          </p>

          <div className="ib-v5-pill-strip">
            <span className="ib-v32-tag-chip">
              {label("Agent 状态机", "Agent State Machine")}
            </span>
            <span className="ib-v32-tag-chip">
              {label("RAG 评测", "RAG Eval")}
            </span>
            <span className="ib-v32-tag-chip">
              {label("推理与缓存", "Inference & Cache")}
            </span>
          </div>

          <div className="ib-v32-nl-creator" data-testid="nl-skill-creator-card">
            <p
              id="ib-nl-skill-frozen-reason"
              className="ia-diag-muted"
              data-testid="nl-skill-frozen-reason"
              role="note"
            >
              {label(
                "规则保存已冻结。可编辑下方示例，预览并导出 JSON。",
                "Saving rules is frozen. Edit the example to preview and export JSON.",
              )}
            </p>
            <div className="ib-v32-nl-input-bar">
              <input
                id="ib-nl-skill-input"
                type="text"
                className="ib-v32-nl-input"
                data-testid="nl-skill-prompt-input"
                aria-label={label("追问模板示例", "Follow-up template example")}
                value={nlPrompt}
                onChange={(ev) => {
                  setNlPrompt(ev.target.value);
                  setExportCopyState(null);
                }}
                placeholder={label("一句话新增专属追问方向…", "Describe a custom follow-up direction…")}
              />
              <TactileButton
                variant="primary"
                size="sm"
                data-testid="nl-skill-apply-btn"
                aria-describedby="ib-nl-skill-frozen-reason"
                title={label(
                  "自定义规则保存当前已冻结，仅支持预览或导出 JSON",
                  "Custom rule saving is frozen; preview or export JSON instead",
                )}
                disabled={true}
              >
                {label("添加（已冻结）", "Add (Frozen)")}
              </TactileButton>
            </div>

            <div className="ib-v32-nl-meta-row">
              <button
                type="button"
                className="ib-v32-quiet-toggle"
                aria-expanded={diffOpen}
                onClick={() => setDiffOpen((v) => !v)}
              >
                {diffOpen
                  ? label("收起配置预览 ▴", "Hide config preview ▴")
                  : label("预览配置 ▾", "Preview config ▾")}
              </button>
              <button
                type="button"
                className="ib-v32-quiet-toggle"
                data-testid="nl-skill-export-btn"
                onClick={async () => {
                  setExportCopyState(null);
                  try {
                    const clipboard = globalThis.navigator?.clipboard;
                    if (!clipboard?.writeText) {
                      throw new Error("Clipboard unavailable");
                    }
                    await clipboard.writeText(nlPreview.exportedJson);
                    setExportCopyState({
                      ok: true,
                      message: label(
                        `已复制配置 (${nlPreview.skillId})`,
                        `Copied JSON (${nlPreview.skillId})`,
                      ),
                    });
                  } catch {
                    setExportCopyState({
                      ok: false,
                      message: label(
                        "复制失败，请手动复制下方 JSON 配置。",
                        "Copy failed. Please copy the JSON configuration manually below.",
                      ),
                    });
                  }
                }}
              >
                {label("导出 JSON 到剪贴板", "Copy JSON")}
              </button>
              {exportCopyState ? (
                <small
                  role={exportCopyState.ok ? "status" : "alert"}
                  data-testid="nl-skill-export-status"
                >
                  {exportCopyState.message}
                </small>
              ) : null}
            </div>

            {exportCopyState && !exportCopyState.ok && (
              <textarea
                readOnly
                rows={6}
                className="ib-v5-input"
                data-testid="nl-skill-manual-copy-box"
                aria-label={label("手动复制配置 JSON", "Manual copy JSON configuration")}
                value={nlPreview.exportedJson}
                style={{ width: "100%", height: "auto", fontFamily: "var(--cp-font-mono)" }}
              />
            )}

            {diffOpen && (
              <div className="ib-v5-code-slab" data-testid="nl-skill-diff-preview">
                <pre>{nlPreview.diffLines.join("\n")}</pre>
              </div>
            )}
          </div>
        </section>

        {/* Right Column: Connected Local Plugins Console */}
        <section className="ib-v5-card ib-v32-pack-card" data-testid="tier-c-plugins-console">
          <div className="ib-v5-plugin-top">
            <h2 className="ib-v5-card-title">
              {label(
                `本地插件 (${plugins.length})`,
                `Local Plugins (${plugins.length})`,
              )}
            </h2>
            <span className="ib-v32-quiet-note" data-testid="tier-c-zero-cloud-seal">
              {label("源码留在本地 · 安装与目录权限仅限本机 CLI", "Source Stays Local · Install & Host Policy via Local CLI")}
            </span>
          </div>
          <p className="ia-diag-muted" id="ib-tier-c-frozen-reason" role="status" data-testid="tier-c-frozen-reason">
            {label(
              "本地动态插件执行已冻结。现有配置仅供查看。",
              "Local plugin execution is frozen. Existing settings are read-only.",
            )}
          </p>

          <ErrorNotice error={pluginError} />

          {devices.length > 1 && (
            <div
              className="ib-v5-pill-strip"
              role="tablist"
              aria-label={label("选择边缘设备", "Select edge device")}
              style={{ display: "flex", flexWrap: "wrap", gap: 8, maxWidth: "100%", minWidth: 0 }}
            >
              {devices.map((dev) => (
                <button
                  key={dev.id}
                  type="button"
                  role="tab"
                  aria-selected={selectedDeviceId === dev.id}
                  className={`ib-v5-tab-pill ${selectedDeviceId === dev.id ? "is-active" : ""}`}
                  style={{ maxWidth: "100%", minWidth: 0, overflow: "hidden", textOverflow: "ellipsis" }}
                  onClick={() => void handleSelectDevice(dev.id)}
                >
                  {dev.name} {isLiveDevice(dev) ? "●" : "○"}
                </button>
              ))}
            </div>
          )}

          {loadingPlugins ? (
            <p role="status" className="ia-diag-muted">
              {label("正在同步本地插件清单…", "Syncing local plugins…")}
            </p>
          ) : plugins.length === 0 ? (
            <div className="ib-v5-plugin-row" data-testid="tier-c-empty-state">
              <p className="ia-diag-muted">
                {devices.length === 0
                  ? label(
                      "还没有配对设备。通过「连接新电脑」配对后，可在本机核验源码。",
                      "No paired computers. Use Connect Computer to verify source code locally.",
                    )
                  : label(
                      "此电脑没有插件配置。下方提供了在本机查看配置的命令。",
                      "No plugin settings found for this computer. Use the command below to check locally.",
                    )}
              </p>
            </div>
          ) : (
            <ul className="ib-v5-plugin-list" data-testid="tier-c-plugin-list">
              {plugins.map((plugin) => {
                const toolNames = (plugin.tools ?? []).map((t) => t.name).join(" / ");
                return (
                  <li
                    key={plugin.plugin_id}
                    className="ib-v5-plugin-row"
                    data-testid={`tier-c-plugin-${plugin.plugin_id}`}
                  >
                    <div className="ib-v5-plugin-top">
                      <div>
                        <strong className="cp-tabular">{plugin.plugin_id}</strong>
                        {plugin.name && plugin.name !== plugin.plugin_id ? (
                          <span> · {plugin.name}</span>
                        ) : null}
                        {plugin.version ? <small className="cp-tabular"> v{plugin.version}</small> : null}
                      </div>
                      <HardwareToggle
                        id={`ib-plugin-enable-${plugin.plugin_id}`}
                        checked={plugin.enabled}
                        disabled={true}
                        tactile={false}
                        label={label(`启用插件 ${plugin.plugin_id}`, `Enable ${plugin.plugin_id}`)}
                      />
                    </div>

                    {plugin.description ? (
                      <small className="ia-diag-muted">{plugin.description}</small>
                    ) : null}

                    <div className="ib-v5-pill-strip">
                      <span className="ib-v5-prov-badge is-oral">
                        {label(
                          `${plugin.tools?.length ?? 0} 个工具${toolNames ? ` (${toolNames})` : ""}`,
                          `${plugin.tools?.length ?? 0} tools${toolNames ? ` (${toolNames})` : ""}`,
                        )}
                      </span>
                      <span
                        className={`ib-v5-prov-badge ${plugin.enabled ? "is-llm" : "is-oral"}`}
                        data-testid={`plugin-status-badge-${plugin.plugin_id}`}
                      >
                        {plugin.enabled ? label("已启用", "Enabled") : label("已禁用", "Disabled")}
                      </span>
                    </div>

                    <div className="ib-v5-plugin-controls">
                      <button
                        type="button"
                        className="ib-v5-tab-pill"
                        data-testid={`plugin-enable-toggle-${plugin.plugin_id}`}
                        disabled={true}
                      >
                        {label("只读", "Read only")}
                      </button>

                      <button
                        type="button"
                        className={`ib-v5-tab-pill ${plugin.approval_tier === "ask" ? "is-active" : ""}`}
                        data-testid={`plugin-tier-toggle-${plugin.plugin_id}`}
                        disabled={true}
                      >
                        {plugin.approval_tier === "ask"
                          ? label("Ask (每次跨端询问)", "Ask (Cross-Device Prompt)")
                          : label("项目内自动放行", "Workspace (Auto-Allow)")}
                      </button>

                      <input
                        type="text"
                        className="ib-v5-input"
                        data-testid={`plugin-scope-input-${plugin.plugin_id}`}
                        aria-label={label(`${plugin.plugin_id} 作用范围`, `${plugin.plugin_id} scope`)}
                        value={plugin.workspace_scope || "*"}
                        disabled={true}
                        placeholder={label("作用范围或 *", "scope or *")}
                      />
                      <TactileButton
                        variant="secondary"
                        size="sm"
                        data-testid={`plugin-scope-save-${plugin.plugin_id}`}
                        disabled={true}
                      >
                        {label("保存范围", "Save Scope")}
                      </TactileButton>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}

          <details className="ib-v32-cli-fold">
            <summary className="ib-v32-cli-summary">
              {label("查看已有配置 ▾", "View installed configuration ▾")}
            </summary>
            <div className="ib-v32-cli-body">
              <OsCommandTerminal
                testIdPrefix="tier-c-cli-cmd"
                powershell="interviewbuddy plugin list"
                posix="interviewbuddy plugin list"
              />
            </div>
          </details>
        </section>
      </div>

      <details className="ib-v32-dossier-fold" open={embeddedInSettings}>
        <summary className="ib-v32-dossier-summary">
          <span>{label("模型网关与记忆整理设置", "Model Gateway & Memory Consolidation")}</span>
          <span aria-hidden="true">▾</span>
        </summary>
        <div className="ib-v5-split-grid ib-v32-dossier-body">
          {/* Bottom-Left: Unified Local BYOK Model Setup Entry */}
          <section className="ib-v5-card" data-testid="openai-byok-quick-card">
            <div className="ib-v5-plugin-top">
              <h2 className="ib-v5-card-title">
                {label("模型连接与密钥", "Models and API keys")}
              </h2>
              <Link to="/settings?tab=models" className="ib-v5-rail-link">
                {label("前往配置模型 →", "Configure Models →")}
              </Link>
            </div>
            <p className="ia-diag-muted">
                {label(BYOK_NOTICE.zh, BYOK_NOTICE.en)}
            </p>
          </section>

        {/* Bottom-Right: Silent Nightly Dreaming Status Card */}
        <section className="ib-v5-card" data-testid="silent-dreaming-card">
          <div className="ib-v5-plugin-top">
            <h2 className="ib-v5-card-title">
              {label("夜间记忆自动整理", "Nightly Memory Consolidation")}
            </h2>
            <span className="ib-v5-prov-badge is-oral">
              {label("自动运行已冻结", "Automatic runs frozen")}
            </span>
          </div>
          <p className="ia-diag-muted">
            {label(
              "自动记忆整理已冻结。历史报告仍可读取；手动纠错保留。",
              "Automatic memory consolidation is frozen. Historical reports and manual corrections remain available.",
            )}
          </p>
          <DreamReportCard disabled={isDemo} />
        </section>
      </div>
      </details>

      {!embeddedInSettings && !isDemo && <DevicesPanel />}
    </div>
  );
}

