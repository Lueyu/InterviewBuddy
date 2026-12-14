import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, getWorkspace } from "../../api/client";
import { authApi } from "../../api/auth";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale } from "../../i18n";
import { invalidateModelState, useAppQuery, useOptionalQueryClient } from "../../query/client";
import { queryKeys, settingsModelsQuery, STALE_TIMES } from "../../query/keys";
import {
  clearLocalByokVault,
  inferLocalModelCapabilities,
  makeLocalModelId,
  currentLocalByokScope,
  readLocalByokVault,
  removeLocalLlmModel,
  saveLocalFastLlm,
  saveLocalLlm,
  saveLocalLlmCandidate,
  subscribeLocalByok,
  type LocalByokVault,
  type LocalLlmConfig,
} from "./localByokVault";
import {
  findPresetById,
  MODEL_PROVIDER_PRESETS,
  type ProviderPresetItem,
} from "./modelPresets";
import { VoiceModelSection } from "./VoiceModelSection";
import "./local-model-setup.css";

interface RemoteModelSummary {
  id: string;
  provider: string;
  provider_name?: string;
  model: string;
  label?: string;
  base_url_host?: string;
  is_default?: boolean;
  storage?: string;
  transport?: string;
  device_name?: string;
  shared?: boolean;
}

interface ModelsApiResponse {
  default_model_id: string | null;
  fast_model_id: string | null;
  models: RemoteModelSummary[];
  browser_models?: RemoteModelSummary[];
  edge_models?: RemoteModelSummary[];
  server_models?: RemoteModelSummary[];
  local_byok_only?: boolean;
  has_legacy_cloud_keys?: boolean;
  scope?: string;
}

interface LocalTestResponse {
  ok: boolean;
  latency_ms?: number;
  model?: string;
  provider?: string;
  storage?: string;
  error?: string;
  hint?: string;
}

export interface ModelsRegistryPanelProps {
  highlightTest?: boolean;
  asrDefaultOpen?: boolean;
  ttsDefaultOpen?: boolean;
  compact?: boolean;
  onModelReady?: (ready: boolean) => void;
}

function LocalKeySpotDoodle() {
  return (
    <svg
      className="lms-doodle"
      width="64"
      height="40"
      viewBox="0 0 64 40"
      fill="none"
      aria-hidden="true"
    >
      <circle cx="16" cy="20" r="8" stroke="currentColor" strokeWidth="1.4" />
      <circle cx="16" cy="20" r="2.2" fill="var(--cp-status-gap-fg)" />
      <path
        d="M24 20H46M40 20V26M45 20V24"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
      <path
        d="M51 12C54.5 15.2 54.5 24.8 51 28"
        stroke="var(--cp-accent-text)"
        strokeWidth="1.3"
        strokeLinecap="round"
      />
      <path
        d="M56 8C61 13.5 61 26.5 56 32"
        stroke="var(--cp-accent-text)"
        strokeWidth="1.2"
        strokeLinecap="round"
        opacity="0.55"
      />
    </svg>
  );
}

const CN_PRESETS = MODEL_PROVIDER_PRESETS.filter((p) => p.region === "cn" && !p.custom);
const GLOBAL_AND_CUSTOM_PRESETS = MODEL_PROVIDER_PRESETS.filter(
  (p) => p.region !== "cn" || p.custom,
);

export function LocalModelSetupPanel({
  highlightTest = false,
  asrDefaultOpen = false,
  ttsDefaultOpen = false,
  compact = false,
  onModelReady,
}: ModelsRegistryPanelProps) {
  const locale = useLocale();
  const isEn = locale === "en";
  const text = (zh: string, en: string) => (isEn ? en : zh);
  const { isOwner } = useWorkspaceSession();
  const isDemo = false;

  const queryClient = useOptionalQueryClient();
  const [vault, setVault] = useState<LocalByokVault>(() => readLocalByokVault());
  const modelsQuery = useAppQuery(settingsModelsQuery<ModelsApiResponse>());
  const sharingQuery = useAppQuery({
    queryKey: queryKeys.llmSharing(),
    queryFn: () => authApi.llmSharing(),
    enabled: Boolean(isOwner),
    staleTime: STALE_TIMES.meta,
  });
  const remote: ModelsApiResponse | null = modelsQuery.data ?? null;
  const [storageMode, setStorageMode] = useState<"browser" | "daemon">(() =>
    modelsQuery.data?.edge_models?.length && !readLocalByokVault().llm ? "daemon" : "browser",
  );

  const initialPreset = findPresetById(vault.llm?.provider || "deepseek");
  const [selectedPresetId, setSelectedPresetId] = useState<string>(initialPreset.id);
  const [apiKeyInput, setApiKeyInput] = useState<string>(vault.llm?.api_key || "");
  const [showKey, setShowKey] = useState<boolean>(false);
  const [modelInput, setModelInput] = useState<string>(
    vault.llm?.model || initialPreset.defaultModel || "deepseek-chat",
  );
  const [customModelMode, setCustomModelMode] = useState<boolean>(
    Boolean(
      vault.llm?.model &&
        !initialPreset.models.some((m) => m.id === vault.llm?.model),
    ),
  );
  const [baseUrlInput, setBaseUrlInput] = useState<string>(
    vault.llm?.base_url || initialPreset.baseUrl,
  );
  const [customVisionEnabled, setCustomVisionEnabled] = useState<boolean>(() =>
    inferLocalModelCapabilities(
      vault.llm?.model || initialPreset.defaultModel || "",
      vault.llm?.capabilities,
    ).vision,
  );
  const verifiedModels = vault.extra_models.filter((model) => model.verified !== false);

  const [testing, setTesting] = useState(false);
  const [feedback, setFeedback] = useState<{
    ok: boolean;
    message: string;
    hint?: string;
  } | null>(null);
  const [voiceOpen, setVoiceOpen] = useState<boolean>(Boolean(asrDefaultOpen || ttsDefaultOpen));
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(false);
  const [copiedCmd, setCopiedCmd] = useState<boolean>(false);
  const [copyCmdFailed, setCopyCmdFailed] = useState<boolean>(false);
  const [promotingModelId, setPromotingModelId] = useState<string | null>(null);
  const [cleaningCloud, setCleaningCloud] = useState<boolean>(false);
  const [sharingOverride, setSharingOverride] = useState<boolean | null>(null);
  const sharingEnabled = sharingOverride ?? Boolean(sharingQuery.data?.enabled);
  const setSharingEnabled = useCallback(
    (next: boolean) => {
      if (queryClient) {
        queryClient.setQueryData(queryKeys.llmSharing(), { enabled: next });
        setSharingOverride(null);
      } else {
        setSharingOverride(next);
      }
    },
    [queryClient],
  );
  const [sharingBusy, setSharingBusy] = useState<boolean>(false);
  const testBtnRef = useRef<HTMLButtonElement | null>(null);
  const storageModeInitializedRef = useRef<boolean>(
    Boolean(modelsQuery.data?.edge_models?.length && !readLocalByokVault().llm),
  );

  useEffect(() => {
    if (highlightTest) {
      testBtnRef.current?.focus?.();
    }
  }, [highlightTest]);

  useEffect(() => {
    if (storageModeInitializedRef.current || !remote) return;
    storageModeInitializedRef.current = true;
    if (remote.edge_models && remote.edge_models.length > 0 && !readLocalByokVault().llm) {
      setStorageMode("daemon");
    }
  }, [remote]);

  const activePreset: ProviderPresetItem = useMemo(
    () => findPresetById(selectedPresetId),
    [selectedPresetId],
  );

  const { refetch: refetchModels } = modelsQuery;
  const { refetch: refetchSharing } = sharingQuery;

  const loadRemote = useCallback(async () => {
    setSharingOverride(null);
    if (queryClient) {
      invalidateModelState(queryClient);
      return;
    }
    await refetchModels();
    if (isOwner) {
      await refetchSharing();
    }
  }, [isOwner, queryClient, refetchModels, refetchSharing]);

  useEffect(() => {
    const unsub = subscribeLocalByok(() => {
      setVault(readLocalByokVault());
      if (!queryClient) {
        void refetchModels();
      }
    });
    return unsub;
  }, [queryClient, refetchModels]);

  useEffect(() => {
    if (asrDefaultOpen || ttsDefaultOpen) {
      setVoiceOpen(true);
    }
  }, [asrDefaultOpen, ttsDefaultOpen]);

  const edgeModels = remote?.edge_models ?? [];
  const serverModels = remote?.server_models ?? [];
  const activeSummary = useMemo(() => {
    if (vault.llm) {
      const preset = findPresetById(vault.llm.provider);
      const lat = vault.llm.latency_ms ? `，延迟 ${vault.llm.latency_ms} ms` : "";
      return {
        ready: true,
        text: isEn
          ? `Active: ${preset.nameEn} · ${vault.llm.model} (Browser local storage)`
          : `当前生效：${preset.name} · ${vault.llm.model}（本机浏览器保存${lat}）`,
        source: "browser_local" as const,
      };
    }
    if (edgeModels.length > 0) {
      const def = edgeModels.find((m) => m.is_default) || edgeModels[0];
      return {
        ready: true,
        text: isEn
          ? `Active: ${def.provider_name || def.provider} · ${def.model} (Local daemon Keychain)`
          : `当前生效：${def.provider_name || def.provider} · ${def.model}（本机守护进程 Keychain 直连）`,
        source: "edge_daemon" as const,
      };
    }
    if (serverModels.length > 0) {
      const def = serverModels[0];
      return {
        ready: true,
        text: isEn
          ? `Active: ${def.provider_name || def.provider} · ${def.model} (Deployment built-in)`
          : `当前生效：${def.provider_name || def.provider} · ${def.model}（服务端默认内置模型）`,
        source: "server_env" as const,
      };
    }
    if (modelsQuery.isPending && !remote) {
      return {
        ready: false,
        text: isEn ? "Checking connected models…" : "正在读取已连接的模型配置…",
        source: "none" as const,
      };
    }
    return {
      ready: false,
      text: isEn
        ? "No model configured yet — pick a provider, paste your API key, and click Test & Enable."
        : "尚未配置个人模型 · 选一家服务商，粘入 Key 后一键测试即可开始面试",
      source: "none" as const,
    };
  }, [vault.llm, edgeModels, serverModels, isEn, modelsQuery.isPending, remote]);

  const onModelReadyRef = useRef(onModelReady);
  onModelReadyRef.current = onModelReady;
  const prevReadyRef = useRef<boolean | null>(null);

  useEffect(() => {
    if (prevReadyRef.current !== activeSummary.ready) {
      prevReadyRef.current = activeSummary.ready;
      onModelReadyRef.current?.(activeSummary.ready);
    }
  }, [activeSummary.ready]);

  const activeDefaultLabel = useMemo(() => {
    if (vault.llm) return vault.llm.model;
    if (edgeModels.length > 0) {
      const def = edgeModels.find((m) => m.is_default) || edgeModels[0];
      return def.model;
    }
    if (serverModels.length > 0) {
      return serverModels[0].model;
    }
    return "";
  }, [vault.llm, edgeModels, serverModels]);

  const scopeLabel = useMemo(() => {
    if (storageMode === "daemon") {
      return isEn ? "Local Daemon Keychain" : "本机守护进程 Keychain";
    }
    if (remote?.scope === "global") {
      return isEn ? "Global" : "全局";
    }
    if (remote?.scope === "workspace") {
      return isEn ? "Workspace" : "工作区";
    }
    return isEn ? "Browser Local" : "本机浏览器";
  }, [storageMode, remote?.scope, isEn]);

  const handleSelectPreset = (preset: ProviderPresetItem) => {
    setSelectedPresetId(preset.id);
    setBaseUrlInput(preset.baseUrl);
    const existing = vault.extra_models.find(
      (m) =>
        m.provider_id === preset.id ||
        (!preset.custom && m.provider_id !== "custom" && m.provider === preset.provider),
    );
    if (existing) {
      setApiKeyInput(existing.api_key);
      setModelInput(existing.model);
      setBaseUrlInput(existing.base_url);
      setCustomModelMode(
        Boolean(preset.custom || !preset.models.some((m) => m.id === existing.model)),
      );
    } else {
      setApiKeyInput("");
      if (preset.custom) {
        setCustomModelMode(true);
        setModelInput("");
      } else {
        setCustomModelMode(false);
        setModelInput(preset.defaultModel);
      }
    }
    setFeedback(null);
  };

  const validateBrowserForm = () => {
    const cleanKey = apiKeyInput.trim();
    const cleanModel = modelInput.trim();
    const cleanUrl = (baseUrlInput.trim() || activePreset.baseUrl).replace(/\/+$/, "");

    if (!cleanUrl) {
      setFeedback({
        ok: false,
        message: text("请填写兼容接口地址 (Base URL)。", "Please enter a valid Base URL."),
      });
      return null;
    }
    if (!cleanKey) {
      setFeedback({
        ok: false,
        message: text("请先粘贴你的 API Key。", "Please paste your API key first."),
        hint: activePreset.docsUrl
          ? text(
              "可以点击右上角链接前往服务商控制台免费/快速创建 Key。",
              "Use the console link above to create an API key.",
            )
          : undefined,
      });
      return null;
    }
    if (!cleanModel) {
      setFeedback({
        ok: false,
        message: text("请选择或输入模型名称。", "Please select or enter a model name."),
      });
      return null;
    }
    const presetModelMeta = activePreset.models.find((m) => m.id === cleanModel);
    const resolvedCaps = inferLocalModelCapabilities(cleanModel, {
      vision: Boolean(presetModelMeta?.vision) || (customModelMode && customVisionEnabled),
      native_pdf: Boolean(presetModelMeta?.native_pdf),
      reasoning: Boolean(presetModelMeta?.reasoning),
    });
    return {
      cleanKey,
      cleanModel,
      cleanUrl,
      label: presetModelMeta?.label || `${activePreset.name} · ${cleanModel}`,
      resolvedCaps,
    };
  };

  const updateLocalKeys = (action: () => void) => {
    try {
      action();
    } catch {
      setFeedback({
        ok: false,
        message: text(
          "密钥未保存。请检查当前登录状态和浏览器的存储权限。",
          "Changes were not saved. Check your session and browser storage permissions.",
        ),
      });
    }
  };

  const handleSaveCandidate = () => {
    if (isDemo) return;
    const validated = validateBrowserForm();
    if (!validated) return;
    const prevDefault = readLocalByokVault().llm?.model || activeDefaultLabel;
    const nextVault = saveLocalLlmCandidate({
      provider: activePreset.provider,
      provider_id: activePreset.id,
      label: validated.label,
      base_url: validated.cleanUrl,
      model: validated.cleanModel,
      model_id: makeLocalModelId(activePreset.id, validated.cleanModel),
      api_key: validated.cleanKey,
      capabilities: validated.resolvedCaps,
      verified: false,
    });
    setVault(nextVault);
    setFeedback({
      ok: true,
      message: isEn
        ? `Saved "${validated.cleanModel}" as an unverified candidate. Active default remains unchanged${prevDefault ? ` (${prevDefault})` : " (none active)"}.`
        : `已保存为候选（未校验连通性），当前主力默认保持不变${prevDefault ? `（仍为 ${prevDefault}）` : "（当前尚未设置主力默认）"}。`,
    });
  };

  const handleTestAndEnableBrowserKey = async () => {
    if (isDemo) return;
    const validated = validateBrowserForm();
    if (!validated) return;

    const prevDefault = readLocalByokVault().llm?.model || activeDefaultLabel;
    setTesting(true);
    setFeedback(null);
    const scope = currentLocalByokScope();
    try {
      const res = await api.post<LocalTestResponse>("/settings/local-byok/test", {
        kind: "llm",
        transport: "browser_local",
        provider: activePreset.provider,
        base_url: validated.cleanUrl,
        model: validated.cleanModel,
        api_key: validated.cleanKey,
      });
      if (scope !== currentLocalByokScope()) return;
      if (!res.ok) {
        const baseErr = res.error || text("连接测试未通过。", "Connection test failed.");
        setFeedback({
          ok: false,
          message: prevDefault
            ? isEn
              ? `${baseErr} Previous default (${prevDefault}) remains active.`
              : `${baseErr}；原主力默认 ${prevDefault} 保持不变。`
            : baseErr,
          hint: res.hint,
        });
        return;
      }
      const nextVault = saveLocalLlm({
        provider: activePreset.provider,
        provider_id: activePreset.id,
        label: validated.label,
        base_url: validated.cleanUrl,
        model: validated.cleanModel,
        model_id: makeLocalModelId(activePreset.id, validated.cleanModel),
        api_key: validated.cleanKey,
        capabilities: validated.resolvedCaps,
        verified: true,
        tested_at: new Date().toISOString(),
        latency_ms: res.latency_ms,
      });
      setVault(nextVault);
      await loadRemote();
      setFeedback({
        ok: true,
        message: isEn
          ? `Connected (${res.latency_ms ?? 0} ms) and set as default locally — never uploaded to cloud DB.`
          : `连接成功（${res.latency_ms ?? 0} ms），已设为主力默认并保存到本机浏览器。`,
      });
    } catch (err) {
      const baseErr =
        err instanceof Error
          ? err.message
          : text("连接测试失败，请稍后重试。", "Connection test failed.");
      setFeedback({
        ok: false,
        message: prevDefault
          ? isEn
            ? `${baseErr} Previous default (${prevDefault}) remains active.`
            : `${baseErr}；原主力默认 ${prevDefault} 保持不变。`
          : baseErr,
      });
    } finally {
      setTesting(false);
    }
  };

  const handlePromoteCandidateToDefault = async (candidate: LocalLlmConfig) => {
    if (isDemo || testing || promotingModelId) return;
    const prevDefault = readLocalByokVault().llm?.model || activeDefaultLabel;
    setPromotingModelId(candidate.model_id);
    setTesting(true);
    setFeedback(null);
    const scope = currentLocalByokScope();
    try {
      const res = await api.post<LocalTestResponse>("/settings/local-byok/test", {
        kind: "llm",
        transport: "browser_local",
        provider: candidate.provider,
        base_url: candidate.base_url,
        model: candidate.model,
        api_key: candidate.api_key,
      });
      if (scope !== currentLocalByokScope()) return;
      if (!res.ok) {
        const baseErr = res.error || text("候选模型连通测试未通过。", "Candidate connection test failed.");
        setFeedback({
          ok: false,
          message: prevDefault
            ? isEn
              ? `${baseErr} Previous default (${prevDefault}) remains active.`
              : `${baseErr}；原主力默认 ${prevDefault} 保持不变。`
            : baseErr,
          hint: res.hint,
        });
        return;
      }
      const nextVault = saveLocalLlm({
        ...candidate,
        verified: true,
        tested_at: new Date().toISOString(),
        latency_ms: res.latency_ms,
      });
      setVault(nextVault);
      await loadRemote();
      setFeedback({
        ok: true,
        message: isEn
          ? `Verified "${candidate.model}" (${res.latency_ms ?? 0} ms) and switched active default.`
          : `候选模型 ${candidate.model} 测通成功（${res.latency_ms ?? 0} ms），已切换为当前主力默认。`,
      });
    } catch (err) {
      const baseErr =
        err instanceof Error
          ? err.message
          : text("候选模型连通测试失败。", "Candidate connection test failed.");
      setFeedback({
        ok: false,
        message: prevDefault
          ? isEn
            ? `${baseErr} Previous default (${prevDefault}) remains active.`
            : `${baseErr}；原主力默认 ${prevDefault} 保持不变。`
          : baseErr,
      });
    } finally {
      setPromotingModelId(null);
      setTesting(false);
    }
  };

  const handleTestDaemonModel = async (modelId?: string) => {
    setTesting(true);
    setFeedback(null);
    try {
      const res = await api.post<LocalTestResponse>("/settings/local-byok/test", {
        kind: "llm",
        transport: "edge_daemon",
        model_id: modelId,
      });
      if (res.ok) {
        setFeedback({
          ok: true,
          message: isEn
            ? `Local daemon model verified (${res.latency_ms ?? 0} ms).`
            : `本机守护进程模型测通成功（${res.latency_ms ?? 0} ms），密钥全程未离开本机。`,
        });
      } else {
        setFeedback({
          ok: false,
          message: res.error || text("本机守护进程测试失败。", "Local daemon test failed."),
          hint: res.hint,
        });
      }
    } catch (err) {
      setFeedback({
        ok: false,
        message: err instanceof Error ? err.message : text("本机守护进程测试失败。", "Local daemon test failed."),
      });
    } finally {
      setTesting(false);
    }
  };

  const handleCopyCommand = async (cmd: string) => {
    setCopyCmdFailed(false);
    setCopiedCmd(false);
    try {
      const clipboard = globalThis.navigator?.clipboard;
      if (!clipboard?.writeText) throw new Error("Clipboard unavailable");
      await clipboard.writeText(cmd);
      setCopiedCmd(true);
      window.setTimeout(() => setCopiedCmd(false), 1800);
    } catch {
      setCopyCmdFailed(true);
    }
  };

  const handleCleanupLegacyCloudKeys = async () => {
    setCleaningCloud(true);
    try {
      const res = await api.del<{ cleaned_count: number }>("/settings/cloud-byok-cleanup");
      setFeedback({
        ok: true,
        message: isEn
          ? `Removed ${res.cleaned_count} legacy cloud key record(s).`
          : `已清除云端历史残留密钥（共 ${res.cleaned_count} 条），今后所有 BYOK 密钥仅存于本机。`,
      });
      await loadRemote();
    } catch (err) {
      setFeedback({
        ok: false,
        message: err instanceof Error ? err.message : text("清除失败。", "Cleanup failed."),
      });
    } finally {
      setCleaningCloud(false);
    }
  };

  const handleToggleSharing = async () => {
    setSharingBusy(true);
    try {
      const next = !sharingEnabled;
      await authApi.updateLlmSharing({ enabled: next });
      setSharingEnabled(next);
    } catch {
      /* ignore */
    } finally {
      setSharingBusy(false);
    }
  };

  const guideSteps = isEn ? activePreset.guideStepsEn : activePreset.guideStepsZh;
  const hostDisplay = useMemo(() => {
    try {
      return baseUrlInput ? new URL(baseUrlInput).host : "";
    } catch {
      return baseUrlInput;
    }
  }, [baseUrlInput]);

  return (
    <div
      className={`lms-root${compact ? " is-compact" : ""}`}
      data-testid="local-model-setup-panel"
    >
      {!compact && (
        <header className="lms-hero">
          <div className="lms-hero-copy">
            <h2>{text("30 秒配好你的 AI 模型", "Set up your AI model in 30 seconds")}</h2>
            <p>
              {text(
                "API Key 仅留在你的本机（浏览器或本机守护进程），绝不写入云端数据库，零计费门槛。",
                "Your API key stays strictly local (browser or local daemon) — never persisted to cloud DB, zero billing friction.",
              )}
            </p>
          </div>
          <LocalKeySpotDoodle />
        </header>
      )}

      {/* Single clean readiness status strip */}
      <div
        className={`lms-status-strip${activeSummary.ready ? " is-ready" : ""}`}
        role="status"
        data-testid="model-readiness-strip"
      >
        <div className="lms-status-left">
          <span className="lms-dot" aria-hidden="true" />
          <span className="lms-status-text">{activeSummary.text}</span>
        </div>
        {activeSummary.ready && !isDemo && (
          <button
            type="button"
            className="lms-secondary-btn"
            disabled={testing}
            onClick={() =>
              void (activeSummary.source === "edge_daemon"
                ? handleTestDaemonModel()
                : handleTestAndEnableBrowserKey())
            }
          >
            {testing ? text("测速中…", "Testing…") : text("重新测速", "Retest")}
          </button>
        )}
      </div>

      {/* Legacy cloud key wipe banner (only shown if historical DB keys exist on cloud) */}
      {remote?.has_legacy_cloud_keys && !isDemo && (
        <div className="lms-legacy-banner" data-testid="legacy-cloud-key-banner">
          <span>
            {text(
              "检测到云端数据库保留有旧版本写入的个人密钥，建议一键清除以保持纯本地存储。",
              "Legacy API keys from an earlier version still exist in cloud DB. Remove them for strict local-only storage.",
            )}
          </span>
          <button
            type="button"
            className="lms-secondary-btn lms-danger-btn"
            disabled={cleaningCloud}
            onClick={() => void handleCleanupLegacyCloudKeys()}
          >
            {cleaningCloud ? text("清除中…", "Clearing…") : text("一键清除云端残留", "Clear Cloud Keys")}
          </button>
        </div>
      )}

      {/* Storage mode segmented switch */}
      <div className="lms-mode-segmented" role="tablist" aria-label={text("密钥存放方式", "Key storage mode")}>
        <button
          type="button"
          role="tab"
          aria-selected={storageMode === "browser"}
          className={`lms-mode-btn${storageMode === "browser" ? " is-active" : ""}`}
          data-testid="mode-browser-local"
          onClick={() => setStorageMode("browser")}
        >
          {text("本机浏览器保存 · 0 安装即开即用", "Browser Local · Zero install")}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={storageMode === "daemon"}
          className={`lms-mode-btn${storageMode === "daemon" ? " is-active" : ""}`}
          data-testid="mode-edge-daemon"
          onClick={() => setStorageMode("daemon")}
        >
          {text("本机守护进程 Keychain · 海外 / Ollama", "Local Daemon Keychain · Zero-egress")}
        </button>
      </div>

      {/* Single elevated focal setup card */}
      <section className="lms-focal-card" aria-label={text("模型配置主面板", "Model setup panel")}>
        {storageMode === "browser" ? (
          <>
            {/* Step 1: Provider selection */}
            <div className="lms-chip-group">
              <div className="lms-step-head">
                <span className="lms-step-title">{text("第一步 · 选择服务商", "Step 1 · Choose Provider")}</span>
                <span className="lms-step-note">
                  {text("国内直连推荐优先，填一次即可", "Direct mainland endpoints recommended")}
                </span>
              </div>
              <div className="lms-chip-row">
                {CN_PRESETS.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    disabled={isDemo}
                    data-testid={`preset-chip-${p.id}`}
                    className={`lms-chip${selectedPresetId === p.id ? " is-active" : ""}`}
                    onClick={() => handleSelectPreset(p)}
                  >
                    <span>{isEn ? p.nameEn : p.name}</span>
                    {p.recommended ? (
                      <span className="lms-rec-tag">{text("推荐", "Best")}</span>
                    ) : null}
                  </button>
                ))}
              </div>
              <div className="lms-chip-row">
                {GLOBAL_AND_CUSTOM_PRESETS.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    disabled={isDemo}
                    data-testid={`preset-chip-${p.id}`}
                    className={`lms-chip is-secondary${selectedPresetId === p.id ? " is-active" : ""}`}
                    onClick={() => handleSelectPreset(p)}
                  >
                    <span>{isEn ? p.nameEn : p.name}</span>
                  </button>
                ))}
              </div>
            </div>

            {activePreset.region === "global" && (
              <div className="lms-overseas-tip" role="note">
                {text(
                  "提示：国内云端节点直连海外官方接口容易超时。若遇超时，推荐切到上方「本机守护进程 Keychain」走你电脑的网络直连，或改用 DeepSeek / 通义千问 / 智谱 / 硅基流动。",
                  "Note: Mainland cloud servers may time out reaching overseas endpoints. Use Local Daemon Keychain to route through your own machine's network.",
                )}
              </div>
            )}

            <hr className="lms-hairline" />

            {/* Step 2: Key + Model + 3-step beginner guide */}
            <div className="lms-step-head">
              <span className="lms-step-title">
                {isEn
                  ? `Step 2 · Paste ${activePreset.nameEn} API Key`
                  : `第二步 · 粘贴 ${activePreset.name} API Key`}
              </span>
              {activePreset.docsUrl ? (
                <a
                  href={activePreset.docsUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="lms-docs-link"
                >
                  {isEn
                    ? `Get ${activePreset.nameEn} key ↗`
                    : `没有 Key？去 ${activePreset.name} 控制台获取 ↗`}
                </a>
              ) : null}
            </div>

            <div className="lms-guide-strip" aria-label={text("三步上手指引", "Quick setup guide")}>
              <span>1. {guideSteps[0]}</span>
              <span>2. {guideSteps[1]}</span>
              <span>3. {guideSteps[2]}</span>
            </div>

            <div className="lms-inputs-grid">
              <div className="lms-field">
                <label htmlFor="lms-api-key-input">
                  {text("API Key（仅存本机浏览器）", "API Key (Browser local only)")}
                </label>
                <div className="lms-input-wrap">
                  <input
                    id="lms-api-key-input"
                    data-testid="local-byok-key-input"
                    type={showKey ? "text" : "password"}
                    className="lms-input has-toggle"
                    value={apiKeyInput}
                    disabled={isDemo}
                    autoComplete="off"
                    spellCheck={false}
                    placeholder={activePreset.keyPlaceholder}
                    onChange={(e) => setApiKeyInput(e.target.value)}
                  />
                  <button
                    type="button"
                    className="lms-eye-btn"
                    onClick={() => setShowKey((v) => !v)}
                  >
                    {showKey ? text("隐藏", "Hide") : text("显示", "Show")}
                  </button>
                </div>
              </div>

              <div className="lms-field">
                <label htmlFor="lms-model-input">{text("主力模型", "Primary Model")}</label>
                {!customModelMode && activePreset.models.length > 0 ? (
                  <select
                    id="lms-model-input"
                    data-testid="local-byok-model-select"
                    className="lms-select"
                    value={modelInput}
                    disabled={isDemo}
                    onChange={(e) => {
                      if (e.target.value === "__custom__") {
                        setCustomModelMode(true);
                        setModelInput("");
                      } else {
                        setModelInput(e.target.value);
                      }
                    }}
                  >
                    {activePreset.models.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.label} ({m.id})
                      </option>
                    ))}
                    <option value="__custom__">{text("手动输入其他模型 ID…", "Enter custom model ID…")}</option>
                  </select>
                ) : (
                  <input
                    id="lms-model-input"
                    data-testid="local-byok-model-input"
                    type="text"
                    className="lms-input"
                    value={modelInput}
                    disabled={isDemo}
                    placeholder="deepseek-chat"
                    onChange={(e) => {
                      const nextModel = e.target.value;
                      setModelInput(nextModel);
                      if (inferLocalModelCapabilities(nextModel).vision) {
                        setCustomVisionEnabled(true);
                      }
                    }}
                  />
                )}
              </div>
            </div>

            {customModelMode && (
              <div className="lms-field">
                <label className="lms-checkbox-row">
                  <input
                    type="checkbox"
                    data-testid="local-byok-vision-checkbox"
                    checked={customVisionEnabled || inferLocalModelCapabilities(modelInput).vision}
                    disabled={isDemo}
                    onChange={(e) => setCustomVisionEnabled(e.target.checked)}
                  />
                  <span>
                    {text(
                      "支持视觉识图（Vision，用于面经截图 / 照片解析）",
                      "Supports Vision (image / screenshot parsing)",
                    )}
                  </span>
                </label>
              </div>
            )}

            {(activePreset.custom || advancedOpen) && (
              <div className="lms-field">
                <label htmlFor="lms-base-url-input">
                  {text("接口地址 (Base URL)", "Base URL")}
                </label>
                <input
                  id="lms-base-url-input"
                  data-testid="local-byok-baseurl-input"
                  type="url"
                  className="lms-input"
                  value={baseUrlInput}
                  disabled={isDemo}
                  placeholder="https://api.deepseek.com/v1"
                  onChange={(e) => setBaseUrlInput(e.target.value)}
                />
              </div>
            )}

            {/* Scope & Change Impact summary */}
            <div className="lms-guide-strip" data-testid="model-scope-summary" role="note">
              <strong>
                {isEn
                  ? `Scope: ${scopeLabel} · Current Default: ${activeDefaultLabel || "None"}`
                  : `当前作用域：${scopeLabel} · 当前主力默认：${activeDefaultLabel || "未设置"}`}
              </strong>
              <span>
                {isEn
                  ? `Save as Candidate: stores "${modelInput.trim() || activePreset.defaultModel}" locally as unverified; keeps current default unchanged.`
                  : `「仅保存为候选」：写入本机候选列表（未校验连通性），当前主力默认保持不变。`}
              </span>
              <span>
                {isEn
                  ? `Test & Set Default: verifies connectivity first; switches default only on success, preserving current default if test fails.`
                  : `「测试连通并设为主力」：先实测连通成功才切换主力默认；若测试失败，原默认保持不变。`}
              </span>
            </div>

            {/* Step 3: Action bar */}
            <div className="lms-action-bar">
              <span className="lms-action-hint">
                {hostDisplay
                  ? isEn
                    ? `Endpoint ${hostDisplay} · Stored strictly locally`
                    : `已预设接口 ${hostDisplay} · 密钥仅存本机`
                  : text("支持任意 OpenAI 兼容接口 · 密钥仅存本机", "Any OpenAI-compatible endpoint · Local only")}
              </span>
              <div className="lms-btn-row">
                <button
                  type="button"
                  data-testid="local-byok-save-candidate-btn"
                  className="lms-secondary-btn"
                  disabled={isDemo || testing}
                  onClick={() => updateLocalKeys(handleSaveCandidate)}
                >
                  {text("仅保存为候选", "Save as Candidate")}
                </button>
                <button
                  ref={testBtnRef}
                  type="button"
                  data-testid="local-byok-test-enable-btn"
                  data-highlight={highlightTest ? "true" : undefined}
                  className="lms-primary-btn"
                  disabled={isDemo || testing}
                  onClick={() => void handleTestAndEnableBrowserKey()}
                >
                  {testing
                    ? text("正在测通…", "Testing…")
                    : text("测试连通并设为主力", "Test & Set Default")}
                </button>
              </div>
            </div>

            {!compact && vault.extra_models.length > 0 && (
              <div className="lms-field" data-testid="saved-browser-models-list">
                <label>{text("本机浏览器候选与已校验模型", "Saved Browser-Local Candidates & Models")}</label>
                <div className="lms-daemon-list">
                  {vault.extra_models.map((m) => {
                    const isPrimary = vault.llm?.model_id === m.model_id;
                    const isVerified = m.verified !== false;
                    return (
                      <div
                        key={m.model_id}
                        data-testid={`saved-candidate-row-${m.model_id}`}
                        className={`lms-daemon-row${isPrimary ? " is-default" : ""}`}
                      >
                        <div>
                          <div className="lms-daemon-name lms-daemon-name-row">
                            <span>{m.label}</span>
                            <span
                              data-testid={`candidate-verified-badge-${m.model_id}`}
                              className={isVerified ? "lms-pill-online" : "lms-rec-tag"}
                            >
                              {isVerified ? text("已校验", "Verified") : text("未校验", "Unverified")}
                            </span>
                          </div>
                          <div className="lms-daemon-host">{m.base_url}</div>
                        </div>
                        <div className="lms-btn-row">
                          {!isPrimary ? (
                            <button
                              type="button"
                              className="lms-secondary-btn"
                              data-testid={`candidate-set-default-${m.model_id}`}
                              disabled={isDemo || testing}
                              onClick={() => void handlePromoteCandidateToDefault(m)}
                            >
                              {promotingModelId === m.model_id
                                ? text("正在测通…", "Testing…")
                                : text("设为主力", "Set Default")}
                            </button>
                          ) : (
                            <span className="lms-pill-online">{text("当前主力", "Primary")}</span>
                          )}
                          <button
                            type="button"
                            className="lms-secondary-btn lms-danger-btn"
                            data-testid={`candidate-remove-${m.model_id}`}
                            disabled={isDemo || testing}
                            onClick={() => updateLocalKeys(() => removeLocalLlmModel(m.model_id))}
                          >
                            {text("移除", "Remove")}
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </>
        ) : (
          /* Edge Daemon Local Keychain Mode */
          <>
            <div className="lms-guide-strip" data-testid="model-scope-summary" role="note">
              <strong>
                {isEn
                  ? `Scope: ${scopeLabel} · Current Default: ${activeDefaultLabel || "None"}`
                  : `当前作用域：${scopeLabel} · 当前主力默认：${activeDefaultLabel || "未设置"}`}
              </strong>
              <span>
                {isEn
                  ? "Keys stay in your local OS Keychain and never persist to cloud DB."
                  : "密钥仅存于本机系统 Keychain，不写入云端数据库；测速失败不会覆盖已有配置。"}
              </span>
            </div>

            <div className="lms-step-head">
              <span className="lms-step-title">
                {edgeModels.length > 0
                  ? isEn
                    ? `Local daemon discovered ${edgeModels.length} model(s)`
                    : `本机守护进程已发现 ${edgeModels.length} 个本地密钥模型`
                  : text("连接本机守护进程，实现零密钥出本机", "Connect Local Daemon for Zero-Egress Keys")}
              </span>
              <span className="lms-pill-online">
                {edgeModels.length > 0
                  ? text("密钥留在本机 OS Keychain · 零出机", "OS Keychain · Zero-egress")
                  : text("支持海外官方接口与本机 Ollama", "Supports OpenAI / Claude / Ollama")}
              </span>
            </div>

            {edgeModels.length > 0 ? (
              <div className="lms-daemon-list" data-testid="edge-daemon-models-list">
                {edgeModels.map((m) => (
                  <div
                    key={m.id}
                    className={`lms-daemon-row${m.is_default ? " is-default" : ""}`}
                  >
                    <div>
                      <div className="lms-daemon-name">
                        {m.provider_name || m.provider} · {m.model}
                      </div>
                      <div className="lms-daemon-host">
                        {m.base_url_host || "local-daemon"} {m.device_name ? `· ${m.device_name}` : ""}
                      </div>
                    </div>
                    <div className="lms-btn-row">
                      {m.is_default ? (
                        <span className="lms-pill-online">{text("当前默认", "Default")}</span>
                      ) : null}
                      <button
                        type="button"
                        className="lms-secondary-btn"
                        disabled={testing}
                        onClick={() => void handleTestDaemonModel(m.id)}
                      >
                        {text("测速", "Test")}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="lms-guide-strip">
                <span>1. {text("在「设备与账号」完成本机 6 位配对码配对", "Pair this computer under Devices & Account")}</span>
                <span>2. {text("终端运行下方 30 秒模型向导命令", "Run the 30s guided CLI command below")}</span>
                <span>3. {text("启动守护进程后，此处自动显示你的本机模型", "Start the daemon and models appear automatically")}</span>
              </div>
            )}

            <hr className="lms-hairline" />

            <div className="lms-field">
              <label>{text("终端一行命令交互式配好本机模型", "Interactive 3-step terminal model wizard")}</label>
              <div className="lms-cmd-box">
                <code>interviewbuddy model setup</code>
                <button
                  type="button"
                  className="lms-secondary-btn"
                  onClick={() => void handleCopyCommand("interviewbuddy model setup")}
                >
                  {copyCmdFailed
                    ? text("复制失败，请手动复制", "Copy failed")
                    : copiedCmd
                      ? text("已复制", "Copied")
                      : text("复制命令", "Copy")}
                </button>
              </div>
            </div>

            <div className="lms-action-bar">
              <span className="lms-action-hint">
                {text(
                  "配置完成后运行 `interviewbuddy daemon start` 即可在线同步给网页端。",
                  "Run `interviewbuddy daemon start` after setup to sync live with the web app.",
                )}
              </span>
              <Link className="lms-secondary-btn" to="/settings?tab=devices">
                {text("管理配对设备 →", "Manage Paired Devices →")}
              </Link>
            </div>
          </>
        )}

        {feedback && (
          <div
            role={feedback.ok ? "status" : "alert"}
            data-testid="local-byok-feedback"
            className={`lms-feedback ${feedback.ok ? "is-ok" : "is-err"}`}
          >
            <div>{feedback.message}</div>
            {feedback.hint ? <div className="lms-feedback-hint">{feedback.hint}</div> : null}
          </div>
        )}
      </section>

      {/* De-boxed hairline progressive disclosures (hidden in compact onboarding step) */}
      {!compact && (
        <>
          <div className="lms-disclosure">
            <button
              type="button"
              className="lms-disclosure-trigger"
              aria-expanded={voiceOpen}
              data-testid="toggle-voice-section"
              onClick={() => setVoiceOpen((v) => !v)}
            >
              <span>
                <span className="lms-disclosure-title">
                  {text("语音模型（播客音色 TTS & 语音转写 ASR）", "Voice Models (TTS & ASR)")}
                </span>
                <span className="lms-disclosure-sub">
                  {text(
                    "可选 · 同样仅存于本机浏览器，未配时自动使用浏览器内置免费语音",
                    "Optional · Stored locally only; uses built-in browser speech when unset",
                  )}
                </span>
              </span>
              <span className="lms-disclosure-chevron">
                {voiceOpen ? text("收起 ▴", "Hide ▴") : text("展开 ▾", "Expand ▾")}
              </span>
            </button>
            {voiceOpen && (
              <VoiceModelSection
                isDemo={isDemo}
                defaultFocus={asrDefaultOpen ? "asr" : ttsDefaultOpen ? "tts" : null}
              />
            )}
          </div>

          <div className="lms-disclosure">
            <button
              type="button"
              className="lms-disclosure-trigger"
              aria-expanded={advancedOpen}
              data-testid="toggle-advanced-section"
              onClick={() => setAdvancedOpen((v) => !v)}
            >
              <span>
                <span className="lms-disclosure-title">
                  {text("高级选项（多模型 · 轻量路由 · 清除本机密钥）", "Advanced (Multi-Model · Fast Slot · Reset)")}
                </span>
                <span className="lms-disclosure-sub">
                  {text(
                    "默认与主力模型共用，大多数情况无需修改",
                    "Defaults to primary model — no extra setup needed",
                  )}
                </span>
              </span>
              <span className="lms-disclosure-chevron">
                {advancedOpen ? text("收起 ▴", "Hide ▴") : text("展开 ▾", "Expand ▾")}
              </span>
            </button>

            {advancedOpen && (
              <div className="lms-disclosure-body" data-testid="advanced-local-options">
                {verifiedModels.length > 1 && (
                  <div className="lms-field">
                    <label htmlFor="lms-fast-slot-select">
                      {text("轻量任务路由模型（摘要 / 路由，可选）", "Fast Route Model (Optional)")}
                    </label>
                    <select
                      id="lms-fast-slot-select"
                      className="lms-select"
                      value={vault.fast_llm?.model_id || ""}
                      onChange={(e) => {
                        const nextId = e.target.value;
                        const match = verifiedModels.find((m) => m.model_id === nextId) ?? null;
                        updateLocalKeys(() => saveLocalFastLlm(match));
                      }}
                    >
                      <option value="">{text("跟随主力模型（推荐）", "Same as primary (Recommended)")}</option>
                      {verifiedModels.map((m) => (
                        <option key={m.model_id} value={m.model_id}>
                          {m.label} ({m.model})
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                {isOwner && (
                  <div className="lms-daemon-row">
                    <div>
                      <div className="lms-daemon-name">
                        {text("允许其他注册账号复用服务端内置模型", "Allow other accounts to share server built-in model")}
                      </div>
                      <div className="lms-daemon-host">
                        {text(
                          "仅针对部署环境变量中的内置模型，让其他注册账号开箱即用",
                          "Applies only to the deployment env model for out-of-the-box access",
                        )}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="lms-secondary-btn"
                      disabled={sharingBusy}
                      onClick={() => void handleToggleSharing()}
                    >
                      {sharingEnabled ? text("已开启 · 点击关闭", "Enabled · Turn Off") : text("已关闭 · 点击开启", "Disabled · Turn On")}
                    </button>
                  </div>
                )}

                <div className="lms-btn-row">
                  <button
                    type="button"
                    data-testid="clear-local-byok-btn"
                    className="lms-secondary-btn lms-danger-btn"
                    disabled={isDemo}
                    onClick={() => updateLocalKeys(() => {
                      clearLocalByokVault();
                      setVoiceOpen(false);
                      setApiKeyInput("");
                      setFeedback({
                        ok: true,
                        message: text("已清除当前账号在此工作区的本地模型与语音密钥。", "Cleared all locally stored keys for this account and workspace."),
                      });
                    })}
                  >
                    {text("清除此工作区的本地密钥", "Clear Local Keys for This Workspace")}
                  </button>
                </div>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}

export default LocalModelSetupPanel;
