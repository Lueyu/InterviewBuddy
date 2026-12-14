import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { normalizeError } from "../../api/client";
import {
  DEVICES_CHANGED_EVENT,
  devicesApi,
  openEdgePairingDrawer,
  type PairedDeviceItem,
  type PluginApprovalTier,
  type TierCLocalPluginItem,
} from "../../api/devices";
import { useAppQuery, useOptionalQueryClient } from "../../query/client";
import { devicePluginsQuery, devicesListQuery, queryKeys } from "../../query/keys";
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
  const [mobileCopyStatus, setMobileCopyStatus] = useState<"idle" | "copied" | "failed">("idle");
  const isDemo = false;

  // Tier B: NL Skill Creator state
  const [nlPrompt, setNlPrompt] = useState(
    english
      ? "Add vLLM inference optimization follow-up skill"
      : "新增大模型推理优化 vLLM 追问技能",
  );
  const [appliedSkillId, setAppliedSkillId] = useState<string | null>(null);
  const [exportCopyState, setExportCopyState] = useState<{ ok: boolean; message: string } | null>(null);

  // Tier C: Paired Edge Devices & Local Zero-Cloud Plugins
  const queryClient = useOptionalQueryClient();
  const useRemoteDevices = !isDemo && initialDevices === undefined && initialPlugins === undefined;
  const devicesQuery = useAppQuery({
    ...devicesListQuery(),
    enabled: useRemoteDevices,
  });

  const devices: PairedDeviceItem[] = useMemo(() => {
    if (initialDevices !== undefined) return initialDevices;
    const rawActiveDevs = (devicesQuery.data?.items ?? []).filter((d) => !d.revoked_at);
    const seenNames = new Set<string>();
    return rawActiveDevs.filter((d) => {
      if (d.online) {
        seenNames.add(d.name);
        return true;
      }
      if (seenNames.has(d.name)) return false;
      seenNames.add(d.name);
      return true;
    });
  }, [initialDevices, devicesQuery.data]);

  const preferredDeviceId = useMemo(() => {
    const preferred = devices.find((d) => d.online) ?? devices[0] ?? null;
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

  const [scopeDrafts, setScopeDrafts] = useState<Record<string, string>>(() => {
    const init: Record<string, string> = {};
    for (const p of initialPlugins ?? []) {
      init[p.plugin_id] = p.workspace_scope || "*";
    }
    return init;
  });
  const loadingPlugins =
    useRemoteDevices &&
    ((devicesQuery.isPending && !devicesQuery.data) ||
      (selectedDeviceId != null && pluginsQuery.isPending && !pluginsQuery.data));
  const [mutatingPluginId, setMutatingPluginId] = useState<string | null>(null);
  const [pluginNotice, setPluginNotice] = useState<string>("");
  const [mutationError, setMutationError] = useState<ErrorLike>(null);
  const pluginError: ErrorLike =
    mutationError ??
    (devicesQuery.error ? normalizeError(devicesQuery.error) : null) ??
    (pluginsQuery.error ? normalizeError(pluginsQuery.error) : null);

  useEffect(() => {
    setScopeDrafts({});
  }, [selectedDeviceId]);

  useEffect(() => {
    if (!pluginsQuery.data) return;
    setPluginsOverride(null);
    const next: Record<string, string> = {};
    for (const item of pluginsQuery.data) {
      next[item.plugin_id] = item.workspace_scope || "*";
    }
    setScopeDrafts(next);
  }, [pluginsQuery.data, selectedDeviceId]);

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

  const applyPluginUpdate = (updater: (prev: TierCLocalPluginItem[]) => TierCLocalPluginItem[]) => {
    const next = updater(plugins);
    if (queryClient && selectedDeviceId != null && useRemoteDevices) {
      queryClient.setQueryData(queryKeys.devicePlugins(selectedDeviceId), next);
    } else {
      setPluginsOverride(next);
    }
  };

  async function handleSelectDevice(deviceId: number) {
    setManualDeviceId(deviceId);
    setPluginsOverride(null);
    setMutationError(null);
    if (isDemo || useRemoteDevices) return;
    try {
      const plugRes = await devicesApi.listPlugins(deviceId);
      const items = plugRes.items ?? [];
      setPluginsOverride(items);
      setScopeDrafts((prev) => {
        const next = { ...prev };
        for (const item of items) {
          next[item.plugin_id] = item.workspace_scope || "*";
        }
        return next;
      });
    } catch (err) {
      setMutationError(normalizeError(err));
    }
  }

  async function handleTogglePluginEnabled(plugin: TierCLocalPluginItem, nextEnabled: boolean) {
    if (selectedDeviceId == null || isDemo) return;
    setMutatingPluginId(plugin.plugin_id);
    setMutationError(null);
    setPluginNotice("");
    try {
      const updated = await devicesApi.updatePluginPolicy(selectedDeviceId, plugin.plugin_id, {
        enabled: nextEnabled,
      });
      applyPluginUpdate((prev) =>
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
      setMutationError(normalizeError(err));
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
    setMutationError(null);
    setPluginNotice("");
    try {
      const updated = await devicesApi.updatePluginPolicy(selectedDeviceId, plugin.plugin_id, {
        approval_tier: nextTier,
      });
      applyPluginUpdate((prev) =>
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
      setMutationError(normalizeError(err));
    } finally {
      setMutatingPluginId(null);
    }
  }

  async function handleSaveWorkspaceScope(plugin: TierCLocalPluginItem) {
    if (selectedDeviceId == null || isDemo) return;
    const scopeVal = (scopeDrafts[plugin.plugin_id] ?? "*").trim() || "*";
    setMutatingPluginId(plugin.plugin_id);
    setMutationError(null);
    setPluginNotice("");
    try {
      const updated = await devicesApi.updatePluginPolicy(selectedDeviceId, plugin.plugin_id, {
        workspace_scope: scopeVal,
      });
      applyPluginUpdate((prev) =>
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
      setMutationError(normalizeError(err));
    } finally {
      setMutatingPluginId(null);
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
            <p
              id="ib-nl-skill-frozen-reason"
              className="ia-diag-muted"
              data-testid="nl-skill-frozen-reason"
              role="note"
              style={{ margin: "0 0 8px" }}
            >
              {label(
                "自定义规则保存与本地动态插件执行当前已冻结，仅支持模板预览、读取历史配置或导出 JSON。「添加」按钮已锁定。",
                "Saving custom rules and executing local dynamic plugins are currently frozen; only template preview, reading installed configs, and exporting JSON are available. The Add button is disabled.",
              )}
            </p>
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
                aria-describedby="ib-nl-skill-frozen-reason"
                title={label(
                  "自定义规则保存当前已冻结，仅支持预览或导出 JSON",
                  "Custom rule saving is frozen; preview or export JSON instead",
                )}
                disabled={true}
                onClick={() => setAppliedSkillId(nlPreview.skillId)}
              >
                {appliedSkillId === nlPreview.skillId
                  ? label("已生效", "Added")
                  : label("添加（已冻结）", "Add (Frozen)")}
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
                {label("导出 JSON", "Export JSON")}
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
                style={{ width: "100%", marginTop: "8px", fontFamily: "var(--cp-font-mono)" }}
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
          <p id="ib-tier-c-frozen-reason" role="status" data-testid="tier-c-frozen-reason">
            {label(
              "自定义规则保存与本地动态插件执行当前已冻结，仅支持模板预览、读取历史配置或导出 JSON。下方开关与策略控件已锁定为只读。",
              "Custom rule saving and local dynamic plugin execution are currently frozen; only template preview, reading installed configs, and exporting JSON are available. Controls below are read-only.",
            )}
          </p>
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
                {devices.length === 0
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
                        aria-label={label(`${plugin.plugin_id} 作用范围`, `${plugin.plugin_id} scope`)}
                        value={scopeVal}
                        disabled={true}
                        onChange={(ev) =>
                          setScopeDrafts((prev) => ({
                            ...prev,
                            [plugin.plugin_id]: ev.target.value,
                          }))
                        }
                        placeholder={label("作用范围或 *", "scope or *")}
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
          {/* Bottom-Left: Unified Local BYOK Model Setup Entry */}
          <section className="ib-v5-card" data-testid="openai-byok-quick-card">
            <div className="ib-v5-plugin-top">
              <h2 className="ib-v5-card-title">
                {label("本机模型配置（零云端存 Key）", "Local-Only Model Setup")}
              </h2>
              <Link to="/settings?tab=models" className="ib-v5-rail-link">
                {label("前往配置模型 →", "Configure Models →")}
              </Link>
            </div>
            <p className="ia-diag-muted">
              {label(
                "BYOK 密钥统一在本机浏览器或本机守护进程 Keychain 中配置（终端可执行 interviewbuddy model setup），不再写入云端数据库。",
                "Configure BYOK strictly locally in your browser or via `interviewbuddy model setup` in OS Keychain — never stored in cloud DB.",
              )}
            </p>
            <div className="ia-settings-actions">
              <Link to="/settings?tab=models" className="ib-v5-btn-primary">
                {label("打开 30 秒模型向导 →", "Open 30s Model Setup →")}
              </Link>
            </div>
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
