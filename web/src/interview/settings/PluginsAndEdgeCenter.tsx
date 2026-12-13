import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import {
  DEVICES_CHANGED_EVENT,
  devicesApi,
  openEdgePairingDrawer,
  type PairedDeviceItem,
  type PluginApprovalTier,
  type TierCLocalPluginItem,
} from "../../api/devices";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale } from "../../i18n";
import { OsCommandTerminal } from "../../public/PublicChrome";
import { resolveServerOrigin } from "../../public/editorialTheme";
import "../../public/terminal.css";
import { DreamReportCard } from "../chat/DreamReportCard";
import { PluginsKeySocketDoodle } from "../kit/ConsoleArtwork";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { HardwareToggle, TactileButton } from "../kit/TactileControls";
import { useIsMobile } from "../mobile/useMobileViewport";
import { DevicesPanel } from "./DevicesPanel";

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
  const trimmed = prompt.trim() || (english ? "Add vLLM inference optimization skill" : "新增大模型推理优化 vLLM 追问技能");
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
  const [copiedDesktopUrl, setCopiedDesktopUrl] = useState(false);
  const { activeWorkspace } = useWorkspaceSession();
  const isDemo = activeWorkspace === "demo";

  // Tier B: NL Skill Creator state
  const [nlPrompt, setNlPrompt] = useState(
    english
      ? "Add vLLM inference optimization follow-up skill"
      : "新增大模型推理优化 vLLM 追问技能",
  );
  const [appliedSkillId, setAppliedSkillId] = useState<string | null>(null);
  const [exportedNotice, setExportedNotice] = useState<string>("");

  // Tier C: Paired Edge Devices & Local Zero-Cloud Plugins
  const [devices, setDevices] = useState<PairedDeviceItem[]>(initialDevices ?? []);
  const [selectedDeviceId, setSelectedDeviceId] = useState<number | null>(
    initialDevices?.[0]?.id ?? null,
  );
  const [plugins, setPlugins] = useState<TierCLocalPluginItem[]>(initialPlugins ?? []);
  const [scopeDrafts, setScopeDrafts] = useState<Record<string, string>>(() => {
    const init: Record<string, string> = {};
    for (const p of initialPlugins ?? []) {
      init[p.plugin_id] = p.workspace_scope || "*";
    }
    return init;
  });
  const [loadingPlugins, setLoadingPlugins] = useState(
    !isDemo && initialDevices === undefined && initialPlugins === undefined,
  );
  const [mutatingPluginId, setMutatingPluginId] = useState<string | null>(null);
  const [pluginNotice, setPluginNotice] = useState<string>("");
  const [pluginError, setPluginError] = useState<ErrorLike>(null);

  // OpenAI-Compatible Quick BYOK Gateway Form
  const [byokBaseUrl, setByokBaseUrl] = useState("https://api.openai.com/v1");
  const [byokModelId, setByokModelId] = useState("deepseek-v4-flash");
  const [byokApiKey, setByokApiKey] = useState("");
  const [byokBusy, setByokBusy] = useState(false);
  const [byokMessage, setByokMessage] = useState("");
  const [byokError, setByokError] = useState<ErrorLike>(null);

  const loadDevicesAndPlugins = useCallback(async (signal?: AbortSignal) => {
    if (isDemo) {
      setLoadingPlugins(false);
      return;
    }
    setLoadingPlugins(true);
    setPluginError(null);
    try {
      const devRes = await devicesApi.list(signal);
      if (signal?.aborted) return;
      const rawActiveDevs = (devRes.items ?? []).filter((d) => !d.revoked_at);
      // Deduplicate repeated offline registrations of the same machine name while keeping every online device
      const seenNames = new Set<string>();
      const activeDevs = rawActiveDevs.filter((d) => {
        if (d.online) {
          seenNames.add(d.name);
          return true;
        }
        if (seenNames.has(d.name)) return false;
        seenNames.add(d.name);
        return true;
      });
      setDevices(activeDevs);
      const preferred = activeDevs.find((d) => d.online) ?? activeDevs[0] ?? null;
      const targetId = preferred?.id ?? null;
      setSelectedDeviceId(targetId);

      if (targetId != null) {
        const plugRes = await devicesApi.listPlugins(targetId, signal);
        if (signal?.aborted) return;
        const items = plugRes.items ?? [];
        setPlugins(items);
        setScopeDrafts((prev) => {
          const next = { ...prev };
          for (const item of items) {
            next[item.plugin_id] = item.workspace_scope || "*";
          }
          return next;
        });
      } else {
        setPlugins([]);
      }
    } catch (err) {
      if (!signal?.aborted) {
        setPluginError(normalizeError(err));
      }
    } finally {
      if (!signal?.aborted) {
        setLoadingPlugins(false);
      }
    }
  }, [isDemo]);

  useEffect(() => {
    if (initialDevices !== undefined || initialPlugins !== undefined || isDemo) return;
    const ac = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    void loadDevicesAndPlugins(ac?.signal);

    const onChanged = () => {
      void loadDevicesAndPlugins();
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
  }, [initialDevices, initialPlugins, isDemo, loadDevicesAndPlugins]);

  async function handleSelectDevice(deviceId: number) {
    setSelectedDeviceId(deviceId);
    if (isDemo) return;
    setLoadingPlugins(true);
    setPluginError(null);
    try {
      const plugRes = await devicesApi.listPlugins(deviceId);
      const items = plugRes.items ?? [];
      setPlugins(items);
      setScopeDrafts((prev) => {
        const next = { ...prev };
        for (const item of items) {
          next[item.plugin_id] = item.workspace_scope || "*";
        }
        return next;
      });
    } catch (err) {
      setPluginError(normalizeError(err));
    } finally {
      setLoadingPlugins(false);
    }
  }

  async function handleTogglePluginEnabled(plugin: TierCLocalPluginItem, nextEnabled: boolean) {
    if (selectedDeviceId == null || isDemo) return;
    setMutatingPluginId(plugin.plugin_id);
    setPluginError(null);
    setPluginNotice("");
    try {
      const updated = await devicesApi.updatePluginPolicy(selectedDeviceId, plugin.plugin_id, {
        enabled: nextEnabled,
      });
      setPlugins((prev) =>
        prev.map((item) =>
          item.plugin_id === plugin.plugin_id ? { ...item, ...updated, enabled: nextEnabled } : item,
        ),
      );
      setPluginNotice(
        nextEnabled
          ? label(`已启用本地插件 ${plugin.plugin_id}`, `Enabled ${plugin.plugin_id}`)
          : label(`已停用本地插件 ${plugin.plugin_id}`, `Disabled ${plugin.plugin_id}`),
      );
    } catch (err) {
      setPluginError(normalizeError(err));
    } finally {
      setMutatingPluginId(null);
    }
  }

  async function handleToggleApprovalTier(
    plugin: TierCLocalPluginItem,
    nextTier: PluginApprovalTier,
  ) {
    if (selectedDeviceId == null || isDemo) return;
    setMutatingPluginId(plugin.plugin_id);
    setPluginError(null);
    setPluginNotice("");
    try {
      const updated = await devicesApi.updatePluginPolicy(selectedDeviceId, plugin.plugin_id, {
        approval_tier: nextTier,
      });
      setPlugins((prev) =>
        prev.map((item) =>
          item.plugin_id === plugin.plugin_id
            ? { ...item, ...updated, approval_tier: nextTier }
            : item,
        ),
      );
      setPluginNotice(
        label(
          `已将 ${plugin.plugin_id} 切换为 ${nextTier === "ask" ? "Ask 每次跨端询问" : "Workspace 项目内自动放行"}`,
          `Updated ${plugin.plugin_id} approval tier to ${nextTier}`,
        ),
      );
    } catch (err) {
      setPluginError(normalizeError(err));
    } finally {
      setMutatingPluginId(null);
    }
  }

  async function handleSaveWorkspaceScope(plugin: TierCLocalPluginItem) {
    if (selectedDeviceId == null || isDemo) return;
    const scopeVal = (scopeDrafts[plugin.plugin_id] ?? "*").trim() || "*";
    setMutatingPluginId(plugin.plugin_id);
    setPluginError(null);
    setPluginNotice("");
    try {
      const updated = await devicesApi.updatePluginPolicy(selectedDeviceId, plugin.plugin_id, {
        workspace_scope: scopeVal,
      });
      setPlugins((prev) =>
        prev.map((item) =>
          item.plugin_id === plugin.plugin_id
            ? { ...item, ...updated, workspace_scope: scopeVal }
            : item,
        ),
      );
      setPluginNotice(
        label(
          `已绑定 ${plugin.plugin_id} 工作区作用域为 ${scopeVal}`,
          `Updated ${plugin.plugin_id} workspace scope to ${scopeVal}`,
        ),
      );
    } catch (err) {
      setPluginError(normalizeError(err));
    } finally {
      setMutatingPluginId(null);
    }
  }

  async function handleSaveQuickOpenAiByok(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isDemo || byokBusy) return;
    const cleanUrl = byokBaseUrl.trim();
    const cleanModel = byokModelId.trim();
    if (!cleanUrl || !cleanModel) return;

    setByokBusy(true);
    setByokError(null);
    setByokMessage("");
    try {
      const compositeId = `custom::${cleanModel}`;
      await api.put("/settings/models/providers/custom", {
        provider: "custom",
        label: english ? "Custom OpenAI-Compatible Gateway" : "自定义 OpenAI 兼容网关",
        base_url: cleanUrl,
        ...(byokApiKey.trim() ? { api_key: byokApiKey.trim() } : {}),
        models: [
          {
            id: compositeId,
            model: cleanModel,
            label: cleanModel,
            enabled: true,
            capabilities: { vision: false, native_pdf: false, reasoning: true },
          },
        ],
      });
      await api.put("/settings/models/routing", {
        default_model_id: compositeId,
        fast_model_id: compositeId,
      });
      setByokApiKey("");
      setByokMessage(
        label(
          `已激活 OpenAI 兼容端点 (${cleanModel})，全站 6 大 AI 模块已解锁真模型推理。`,
          `Activated OpenAI-compatible endpoint (${cleanModel}) across all AI flows.`,
        ),
      );
      if (typeof window !== "undefined") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }
    } catch (err) {
      setByokError(normalizeError(err));
    } finally {
      setByokBusy(false);
    }
  }

  const nlPreview = buildNlSkillDiffPreview(nlPrompt, english);

  const [diffOpen, setDiffOpen] = useState(false);

  if (isMobile && !embeddedInSettings) {
    const onlineDevice = devices.find((d) => d.online && !d.revoked_at) ?? null;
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
            onClick={() => {
              try {
                void globalThis.navigator?.clipboard?.writeText?.(`${origin}/plugins`);
              } catch {
                /* ignore clipboard restriction */
              }
              setCopiedDesktopUrl(true);
            }}
          >
            {copiedDesktopUrl
              ? label("已复制电脑端管理链接 ✓", "Copied Desktop Link ✓")
              : label("复制电脑端工作台链接", "Copy Desktop Link")}
          </button>
          <Link to="/chat" className="ib-v33-mob-cta is-primary" style={{ textAlign: "center", textDecoration: "none" }}>
            {label("返回口述伴学 →", "Back to Voice Companion →")}
          </Link>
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
            <span className="ib-v32-status-chip is-ready">
              {label("当前使用", "Active")}
            </span>
          </div>

          <p className="ia-diag-muted">
            {label(
              "AI 工程与 Agent 架构求职旗舰包：覆盖 Agent 编排、RAG 评测与推理网关高频追问与语音热词。",
              "AI Engineering & Agent Architecture Flagship Pack: covers Agent orchestration, RAG eval, and inference gateway hotwords.",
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
            <div className="ib-v32-nl-input-bar">
              <input
                id="ib-nl-skill-input"
                type="text"
                className="ib-v32-nl-input"
                data-testid="nl-skill-prompt-input"
                aria-label={label("一句话新增专属追问方向", "Add custom follow-up skill")}
                value={nlPrompt}
                onChange={(ev) => {
                  setNlPrompt(ev.target.value);
                  setAppliedSkillId(null);
                }}
                placeholder={label("一句话新增专属追问方向…", "Describe a custom follow-up direction…")}
              />
              <TactileButton
                variant="primary"
                size="sm"
                data-testid="nl-skill-apply-btn"
                disabled={true}
                onClick={() => setAppliedSkillId(nlPreview.skillId)}
              >
                {appliedSkillId === nlPreview.skillId
                  ? label("已生效", "Added")
                  : label("添加", "Add")}
              </TactileButton>
            </div>

            <div className="ib-v32-nl-meta-row">
              <button
                type="button"
                className="ib-v32-quiet-toggle"
                onClick={() => setDiffOpen((v) => !v)}
              >
                {diffOpen
                  ? label("收起配置预览 ▴", "Hide config preview ▴")
                  : label("预览生成配置 ▾", "Preview generated config ▾")}
              </button>
              <button
                type="button"
                className="ib-v32-quiet-toggle"
                data-testid="nl-skill-export-btn"
                onClick={() => {
                  try {
                    void globalThis.navigator?.clipboard?.writeText?.(nlPreview.exportedJson);
                  } catch {
                    /* ignore clipboard restriction */
                  }
                  setExportedNotice(
                    label(
                      `已复制配置 (${nlPreview.skillId})`,
                      `Copied JSON (${nlPreview.skillId})`,
                    ),
                  );
                }}
              >
                {label("导出 JSON", "Export JSON")}
              </button>
              {exportedNotice ? <small role="status">{exportedNotice}</small> : null}
            </div>

            {diffOpen && (
              <div className="ib-v5-code-slab" data-testid="nl-skill-diff-preview">
                <pre>{nlPreview.diffLines.join("\n")}</pre>
              </div>
            )}
          </div>
        </section>

        {/* Right Column: Connected Local Plugins Console */}
        <section className="ib-v5-card ib-v32-pack-card" data-testid="tier-c-plugins-console">
          <p role="status">{label("本地动态插件调用已冻结；已有配置可读取。", "Dynamic plugin execution is frozen; installed configuration remains readable.")}</p>
          <div className="ib-v5-plugin-top">
            <h2 className="ib-v5-card-title">
              {label(
                `已连接本地插件 (${plugins.length})`,
                `Connected Local Plugins (${plugins.length})`,
              )}
            </h2>
            <span className="ib-v32-quiet-note" data-testid="tier-c-zero-cloud-seal">
              {label("源码留在本地 · 安装与目录权限仅限本机 CLI", "Source Stays Local · Install & Host Policy via Local CLI")}
            </span>
          </div>

          <ErrorNotice error={pluginError} />
          {pluginNotice ? (
            <p role="status" className="ia-settings-inline-status">
              {pluginNotice}
            </p>
          ) : null}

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
                  {dev.name} {dev.online ? "●" : "○"}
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
                {isDemo
                  ? label(
                      "演示工作区仅供浏览，不连接本地电脑。登录个人账号后可配对本机进行源码核验。",
                      "Demo mode is read-only and does not connect to a local computer. Sign in to pair your computer for source verification.",
                    )
                  : devices.length === 0
                    ? label(
                        "尚未连接本地电脑。点击右上角「连接新电脑」可配对本机进行源码核验；本地动态插件调用已冻结，仅支持读取已有配置。",
                        "No local computer connected yet. Use Connect Computer above to pair for source verification; dynamic plugin calls are frozen (read-only).",
                      )
                    : label(
                        "已连接的本地电脑暂未发现已有插件配置，可在下方查看只读查询命令。",
                        "No installed plugin configuration found on the connected computer. View the read-only CLI command below.",
                      )}
              </p>
            </div>
          ) : (
            <ul className="ib-v5-plugin-list" data-testid="tier-c-plugin-list">
              {plugins.map((plugin) => {
                const isMutating = mutatingPluginId === plugin.plugin_id;
                const scopeVal = scopeDrafts[plugin.plugin_id] ?? plugin.workspace_scope ?? "*";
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
                        onChange={(next) => void handleTogglePluginEnabled(plugin, next)}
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
                        onClick={() => void handleTogglePluginEnabled(plugin, !plugin.enabled)}
                      >
                        {plugin.enabled
                          ? label("点击停用", "Disable")
                          : label("点击启用", "Enable")}
                      </button>

                      <button
                        type="button"
                        className={`ib-v5-tab-pill ${plugin.approval_tier === "ask" ? "is-active" : ""}`}
                        data-testid={`plugin-tier-toggle-${plugin.plugin_id}`}
                        disabled={true}
                        onClick={() =>
                          void handleToggleApprovalTier(
                            plugin,
                            plugin.approval_tier === "workspace" ? "ask" : "workspace",
                          )
                        }
                      >
                        {plugin.approval_tier === "ask"
                          ? label("Ask (每次跨端询问)", "Ask (Cross-Device Prompt)")
                          : label("Workspace (自动放行)", "Workspace (Auto-Allow)")}
                      </button>

                      <input
                        type="text"
                        className="ib-v5-input"
                        data-testid={`plugin-scope-input-${plugin.plugin_id}`}
                        aria-label={label(`${plugin.plugin_id} 工作区绑定范围`, `${plugin.plugin_id} workspace scope`)}
                        value={scopeVal}
                        disabled={true}
                        onChange={(ev) =>
                          setScopeDrafts((prev) => ({
                            ...prev,
                            [plugin.plugin_id]: ev.target.value,
                          }))
                        }
                        placeholder={label("工作区标识或 *", "workspace slug or *")}
                      />
                      <TactileButton
                        variant="secondary"
                        size="sm"
                        data-testid={`plugin-scope-save-${plugin.plugin_id}`}
                        disabled={true}
                        onClick={() => void handleSaveWorkspaceScope(plugin)}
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
          {/* Bottom-Left: Effortless OpenAI-Compatible BYOK Gateway Quick Setup */}
          <section className="ib-v5-card" data-testid="openai-byok-quick-card">
            <div className="ib-v5-plugin-top">
              <h2 className="ib-v5-card-title">
                {label("接入 OpenAI 兼容模型网关", "OpenAI-Compatible Model Endpoint")}
              </h2>
              <Link to="/settings?tab=models" className="ib-v5-rail-link">
                {label("高级多模型池 →", "All Models →")}
              </Link>
            </div>
            <p className="ia-diag-muted">
              {label(
                "支持 DeepSeek / 火山方舟 / 硅基流动 / OpenRouter / vLLM 自建网关，密钥加密存储。",
                "Connect any OpenAI-compatible /v1 endpoint with encrypted key storage.",
              )}
            </p>

          <ErrorNotice error={byokError} />
          <form className="ia-settings-form" onSubmit={(ev) => void handleSaveQuickOpenAiByok(ev)}>
            <label>
              {label("Custom OpenAI-Compatible Base URL", "Custom OpenAI-Compatible Base URL")}
              <input
                type="url"
                data-testid="quick-byok-baseurl-input"
                value={byokBaseUrl}
                onChange={(ev) => setByokBaseUrl(ev.target.value)}
                placeholder="https://api.deepseek.com/v1"
                required
              />
            </label>
            <label>
              {label("Model ID（例如 deepseek-v4-flash / glm-5.3-flash）", "Model ID (e.g. deepseek-v4-flash)")}
              <input
                type="text"
                data-testid="quick-byok-model-input"
                value={byokModelId}
                onChange={(ev) => setByokModelId(ev.target.value)}
                placeholder="deepseek-v4-flash"
                required
              />
            </label>
            <label>
              {label("API Key（留空则保留已存加密密钥）", "API Key (leave blank to keep saved key)")}
              <input
                type="password"
                data-testid="quick-byok-apikey-input"
                value={byokApiKey}
                onChange={(ev) => setByokApiKey(ev.target.value)}
                placeholder="sk-..."
                autoComplete="off"
              />
            </label>
            <div className="ia-settings-actions">
              <TactileButton
                type="submit"
                variant="primary"
                data-testid="quick-byok-save-btn"
                disabled={byokBusy || isDemo}
              >
                {byokBusy
                  ? label("正在加密保存…", "Saving…")
                  : label("保存并设为默认主对话与轻量模型", "Save & Activate OpenAI-Compatible Model")}
              </TactileButton>
            </div>
            {byokMessage ? (
              <p role="status" className="ia-settings-inline-status" data-testid="quick-byok-status">
                {byokMessage}
              </p>
            ) : null}
          </form>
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

export default PluginsAndEdgeCenter;
