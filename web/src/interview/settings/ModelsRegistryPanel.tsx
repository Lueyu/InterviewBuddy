import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { authApi } from "../../api/auth";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale } from "../../i18n";
import { invalidateModelState, useAppQuery, useOptionalQueryClient } from "../../query/client";
import { queryKeys, settingsModelsQuery, STALE_TIMES } from "../../query/keys";
import { usePackCapabilities } from "../packCapabilities";
import { HardwareToggle } from "../kit/TactileControls";
import {
  BYOK_NOTICE,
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
  buildLegacyByokSyncMarker,
  claimLegacyByokSyncMarker,
  isValidAsciiApiKey,
  syncLocalModelToCloudAccount,
} from "./cloudByokSync";
import {
  findPresetById,
  MODEL_PROVIDER_PRESETS,
  type ProviderPresetItem,
} from "./modelPresets";
import { RagRetrievalSection } from "./RagRetrievalSection";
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
  has_cloud_byok?: boolean;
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
  focusSection?: "llm" | "asr" | "tts" | "voice" | "rag" | null;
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

export function LocalModelSetupPanel({
  highlightTest = false,
  asrDefaultOpen = false,
  ttsDefaultOpen = false,
  focusSection = null,
  compact = false,
  onModelReady,
}: ModelsRegistryPanelProps) {
  const locale = useLocale();
  const isEn = locale === "en";
  const text = (zh: string, en: string) => (isEn ? en : zh);
  const { isOwner } = useWorkspaceSession();
  const caps = usePackCapabilities();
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

  const initialPreset = findPresetById(vault.llm?.provider_id || vault.llm?.provider || "deepseek");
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
  const feedbackRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (feedback) feedbackRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [feedback]);
  const [voiceOpen, setVoiceOpen] = useState<boolean>(Boolean(asrDefaultOpen || ttsDefaultOpen));
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(false);
  const [confirmClearKeys, setConfirmClearKeys] = useState<boolean>(false);
  const [copiedCmd, setCopiedCmd] = useState<boolean>(false);
  const [copyCmdFailed, setCopyCmdFailed] = useState<boolean>(false);
  const [promotingModelId, setPromotingModelId] = useState<string | null>(null);
  const [switchingCloudModelId, setSwitchingCloudModelId] = useState<string | null>(null);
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

  const edgeModels = useMemo(() => remote?.edge_models ?? [], [remote?.edge_models]);
  const serverModels = useMemo(() => remote?.server_models ?? [], [remote?.server_models]);
  const cloudByokEnabled = remote?.local_byok_only === false;
  const hasCloudByok = remote?.has_cloud_byok === true;
  const syncModelToCloudAccount = useCallback(
    (model: LocalLlmConfig) => syncLocalModelToCloudAccount(model),
    [],
  );

  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (isDemo || !cloudByokEnabled || hasCloudByok) return;
    const localLlm = vault.llm;
    if (!localLlm || !localLlm.api_key || localLlm.verified === false || !isValidAsciiApiKey(localLlm.api_key)) return;
    const scope = currentLocalByokScope();
    if (!scope || scope.stale()) return;
    const syncMarker = buildLegacyByokSyncMarker(scope.key, localLlm);
    if (!claimLegacyByokSyncMarker(syncMarker)) return;
    void (async () => {
      const synced = await syncModelToCloudAccount(localLlm);
      if (!mountedRef.current || scope.stale() || currentLocalByokScope() !== scope) return;
      if (synced) {
        void loadRemote();
      }
    })();
  }, [isDemo, cloudByokEnabled, hasCloudByok, vault.llm, syncModelToCloudAccount, loadRemote]);

  const activeSummary = useMemo(() => {
    if (vault.llm) {
      const preset = findPresetById(vault.llm.provider_id || vault.llm.provider);
      const lat = vault.llm.latency_ms ? ` · ${vault.llm.latency_ms} ms` : "";
      return {
        ready: true,
        text: isEn ? `Active: ${preset.nameEn} · ${vault.llm.model}` : `当前生效：${preset.name} · ${vault.llm.model}`,
        meta: isEn
          ? `${hasCloudByok ? "Encrypted in cloud account" : "Browser local storage"}${lat}`
          : `${hasCloudByok ? "云端账号加密保存" : "本机浏览器保存"}${lat}`,
        source: "browser_local" as const,
      };
    }
    if (edgeModels.length > 0) {
      const def = edgeModels.find((m) => m.is_default) || edgeModels[0];
      return {
        ready: true,
        text: isEn ? `Active: ${def.provider_name || def.provider} · ${def.model}` : `当前生效：${def.provider_name || def.provider} · ${def.model}`,
        meta: isEn ? "Desktop helper keychain" : "本机电脑助手直连",
        source: "edge_daemon" as const,
      };
    }
    if (serverModels.length > 0) {
      const def = serverModels[0];
      return {
        ready: true,
        text: isEn ? `Active: ${def.provider_name || def.provider} · ${def.model}` : `当前生效：${def.provider_name || def.provider} · ${def.model}`,
        meta: isEn
          ? hasCloudByok ? "Encrypted in cloud account" : "Deployment built-in"
          : hasCloudByok ? "云端账号加密同步" : "服务端默认内置模型",
        source: hasCloudByok ? ("cloud_byok" as const) : ("server_env" as const),
      };
    }
    if (modelsQuery.isPending && !remote) {
      return { ready: false, text: isEn ? "Checking connected models…" : "正在读取已连接的模型配置…", meta: "", source: "none" as const };
    }
    return { ready: false, text: isEn ? "No model configured yet." : "尚未配置个人模型。", meta: "", source: "none" as const };
  }, [vault.llm, edgeModels, serverModels, isEn, modelsQuery.isPending, remote, hasCloudByok]);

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
      return isEn ? "Desktop Helper (Keychain)" : "本机电脑助手（钥匙串直连）";
    }
    if (remote?.scope === "global") {
      return isEn ? "Global" : "全局";
    }
    if (remote?.scope === "workspace") {
      return isEn ? "Workspace" : "工作区";
    }
    return isEn ? "Browser Local" : "本机浏览器";
  }, [storageMode, remote?.scope, isEn]);

  const loadBrowserForm = (preset: ProviderPresetItem, entry?: LocalLlmConfig | null) => {
    const model = entry?.model ?? preset.defaultModel;
    setSelectedPresetId(preset.id);
    setBaseUrlInput(entry?.base_url ?? preset.baseUrl);
    setApiKeyInput(entry?.api_key ?? "");
    setShowKey(false);
    setModelInput(model);
    setCustomModelMode(Boolean(preset.custom || !preset.models.some((m) => m.id === model)));
    setCustomVisionEnabled(Boolean(entry?.capabilities?.vision));
    setFeedback(null);
  };

  const handleSelectPreset = (preset: ProviderPresetItem) => {
    const existing = vault.extra_models.find(
      (m) =>
        m.provider_id === preset.id ||
        (!preset.custom && m.provider_id !== "custom" && m.provider === preset.provider),
    );
    loadBrowserForm(preset, existing);
  };

  const handleRemoveModel = (entry: LocalLlmConfig) => {
    const next = removeLocalLlmModel(entry.model_id);
    setVault(next);
    if (entry.model_id === makeLocalModelId(activePreset.id, modelInput)) {
      loadBrowserForm(next.llm ? findPresetById(next.llm.provider_id || next.llm.provider) : activePreset, next.llm);
    }
    setFeedback({
      ok: true,
      message: text("已移除模型 ", "Removed model ") + entry.model,
    });
  };

  const changeCustomModel = (model: string) => {
    const saved = vault.extra_models.find((m) => m.model_id === makeLocalModelId(activePreset.id, model));
    setModelInput(model);
    setCustomVisionEnabled(Boolean(saved?.capabilities?.vision));
    setFeedback(null);
  };

  const validateBrowserForm = (): LocalLlmConfig | null => {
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
    if (!isValidAsciiApiKey(cleanKey)) {
      setFeedback({
        ok: false,
        message: text(
          "API Key 包含无效字符（如空格、换行、省略号或中文），请粘贴完整原始密钥。",
          "API key contains invalid characters (spaces, ellipsis, or non-ASCII). Please paste the raw key.",
        ),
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
      provider: activePreset.provider,
      provider_id: activePreset.id,
      model: cleanModel,
      model_id: makeLocalModelId(activePreset.id, cleanModel),
      base_url: cleanUrl,
      api_key: cleanKey,
      label: presetModelMeta?.label || `${activePreset.name} · ${cleanModel}`,
      capabilities: resolvedCaps,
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
    const current = readLocalByokVault().llm;
    if (current?.model_id === validated.model_id) {
      setFeedback({
        ok: false,
        message: text(
          "该模型已是主力。如需更新连接信息，请测试连通并设为主力。",
          "This model is already active. Test and set it as default to update its connection.",
        ),
      });
      return;
    }
    const prevDefault = current?.model || activeDefaultLabel;
    setVault(saveLocalLlmCandidate(validated));
    setFeedback({
      ok: true,
      message: isEn
        ? `Saved "${validated.model}" as an unverified candidate. Active default remains unchanged${prevDefault ? ` (${prevDefault})` : " (none active)"}.`
        : `已保存为候选（未校验连通性），当前主力默认保持不变${prevDefault ? `（仍为 ${prevDefault}）` : "（当前尚未设置主力默认）"}。`,
    });
  };

  const testBrowserModel = async (
    action: "enable" | "promote" | "retest",
    model: LocalLlmConfig | null,
  ) => {
    if (isDemo || testing || !model) return;
    const scope = currentLocalByokScope();
    const previous = readLocalByokVault().llm?.model || activeDefaultLabel;
    const failure = (reason: string, hint?: string) => {
      const unchanged = previous && action !== "retest"
        ? text(" 原主力默认 " + previous + " 保持不变。", " Previous default (" + previous + ") remains active.")
        : "";
      setFeedback({ ok: false, message: reason + unchanged, hint });
    };
    if (action === "promote") setPromotingModelId(model.model_id);
    setTesting(true);
    setFeedback(null);
    try {
      const res = await api.post<LocalTestResponse>("/settings/local-byok/test", {
        kind: "llm",
        transport: "browser_local",
        provider: model.provider,
        base_url: model.base_url,
        model: model.model,
        api_key: model.api_key,
      });
      if (scope !== currentLocalByokScope()) return;
      if (!res.ok) {
        failure(res.error || text("连接测试未通过。", "Connection test failed."), res.hint);
        return;
      }
      const latency = res.latency_ms == null ? "" : " (" + res.latency_ms + " ms)";
      if (action === "retest") {
        let retestSynced = false;
        if (cloudByokEnabled) {
          retestSynced = await syncModelToCloudAccount(model);
          if (retestSynced) void loadRemote();
        }
        setFeedback({
          ok: true,
          message:
            model.model +
            text(" 连接正常", " is reachable") +
            latency +
            (retestSynced
              ? text("，已加密同步到云端账号（跨设备通用）。", " and synced encrypted to your account.")
              : ""),
        });
        return;
      }
      const nextVault = saveLocalLlm({
        ...model,
        verified: true,
        tested_at: new Date().toISOString(),
        latency_ms: res.latency_ms,
      });
      setVault(nextVault);
      let cloudSynced = false;
      if (cloudByokEnabled) {
        cloudSynced = await syncModelToCloudAccount(model);
      }
      if (action === "promote") {
        loadBrowserForm(findPresetById(model.provider_id || model.provider), model);
      }
      setShowKey(false);
      setFeedback({
        ok: true,
        message:
          text("连接成功", "Connected") +
          latency +
          (cloudSynced
            ? text(
                "，已加密保存到云端账号并设为默认（换设备或清缓存不丢失）。",
                " and saved encrypted to your account as default.",
              )
            : text(
                "，已设为主力默认并保存到本机浏览器。",
                " and set as default locally.",
              )),
      });
      void loadRemote();
    } catch (err) {
      if (scope === currentLocalByokScope()) {
        failure(err instanceof Error ? err.message : text("连接测试失败，请稍后重试。", "Connection test failed."));
      }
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
            ? `Desktop helper model verified (${res.latency_ms ?? 0} ms).`
            : `本机电脑助手模型测通成功（${res.latency_ms ?? 0} ms），由本机直连服务商。`,
        });
      } else {
        setFeedback({
          ok: false,
          message: res.error || text("本机电脑助手测试失败。", "Desktop helper test failed."),
          hint: res.hint,
        });
      }
    } catch (err) {
      setFeedback({
        ok: false,
        message: err instanceof Error ? err.message : text("本机电脑助手测试失败。", "Desktop helper test failed."),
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
            <h2>{text("连接你的 AI 模型", "Connect your AI model")}</h2>
            <p>
              {caps.canRepoScan
                ? text(BYOK_NOTICE.zh, BYOK_NOTICE.en)
                : text(
                    "密钥加密保存于当前账号，支持电脑与手机同步使用，服务商按实际用量计费。",
                    "API keys are encrypted in your account for web and mobile sync; providers bill by actual usage.",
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
          <span className="lms-status-text">
            <span className="lms-status-main">{activeSummary.text}</span>
            {activeSummary.meta && (
              <span className="lms-status-mode" data-testid="model-readiness-mode">
                {activeSummary.meta}
              </span>
            )}
          </span>
        </div>
        {activeSummary.ready &&
          (activeSummary.source === "browser_local" || activeSummary.source === "edge_daemon") &&
          !isDemo && (
          <button
            type="button"
            className="lms-secondary-btn"
            disabled={testing}
            onClick={() =>
              void (activeSummary.source === "edge_daemon"
                ? handleTestDaemonModel()
                : testBrowserModel("retest", vault.llm))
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

      {/* Storage mode segmented switch (hide desktop daemon helper for non-code tracks) */}
      {caps.canRepoScan && (
        <div className="lms-mode-segmented" role="tablist" aria-label={text("密钥存放方式", "Key storage mode")}>
          <button
            type="button"
            role="tab"
            aria-selected={storageMode === "browser"}
            className={`lms-mode-btn${storageMode === "browser" ? " is-active" : ""}`}
            data-testid="mode-browser-local"
            onClick={() => setStorageMode("browser")}
          >
            {cloudByokEnabled
              ? text("云端账号与浏览器保存", "Cloud account & browser")
              : text("本机浏览器保存", "Browser storage")}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={storageMode === "daemon"}
            className={`lms-mode-btn${storageMode === "daemon" ? " is-active" : ""}`}
            data-testid="mode-edge-daemon"
            onClick={() => setStorageMode("daemon")}
          >
            {text("本机电脑助手（钥匙串直连）", "Desktop Helper (Keychain)")}
          </button>
        </div>
      )}

      {/* Single elevated focal setup card */}
      <section className="lms-focal-card" aria-label={text("模型配置主面板", "Model setup panel")}>
        {storageMode === "browser" || !caps.canRepoScan ? (
          <>
            {/* Step 1: Provider selection */}
            <div className="lms-chip-group">
              <div className="lms-step-head">
                <span className="lms-step-title">{text("第一步 · 选择服务商", "Step 1 · Choose Provider")}</span>
                <span className="lms-step-note">
                  {text("建议优先选国内直连", "Direct mainland endpoints recommended")}
                </span>
              </div>
              <div className="lms-chip-row" role="group" aria-label={text("选择服务商", "Choose provider")}>
                {MODEL_PROVIDER_PRESETS.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    disabled={isDemo}
                    aria-pressed={selectedPresetId === p.id}
                    data-testid={`preset-chip-${p.id}`}
                    className={`lms-chip${p.region !== "cn" || p.custom ? " is-secondary" : ""}${selectedPresetId === p.id ? " is-active" : ""}`}
                    onClick={() => handleSelectPreset(p)}
                  >
                    <span>{isEn ? p.nameEn : p.name}</span>
                    {p.recommended && (
                      <span className="lms-rec-tag">{text("推荐", "Best")}</span>
                    )}
                  </button>
                ))}
              </div>
            </div>

            {activePreset.region === "global" && (
              <div className="lms-overseas-tip" role="note">
                {caps.canRepoScan
                  ? text(
                      "云端连接海外接口可能超时。可改用本机电脑助手直连，或选择国内服务商。",
                      "If the cloud server times out, try the desktop helper or a mainland provider.",
                    )
                  : text(
                      "连接海外接口可能出现波动，建议优先选择国内直连服务商（如 DeepSeek、通义千问、Kimi）。",
                      "Global endpoints may time out from mainland networks; domestic providers are recommended.",
                    )}
              </div>
            )}

            <hr className="lms-hairline" />

            {/* Step 2: credentials and destination */}
            <div className="lms-step-head">
              <span className="lms-step-title">
                {text("第二步 · 填写模型信息", "Step 2 · Model details")}
              </span>
              {activePreset.docsUrl ? (
                <a
                  href={activePreset.docsUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="lms-docs-link"
                >
                  {isEn
                    ? `Create and copy a key at ${activePreset.nameEn} ↗`
                    : `去 ${activePreset.name} 创建并复制密钥 ↗`}
                </a>
              ) : (
                <span className="lms-step-note">
                  {text(
                    "使用网关的模型 ID，接口地址填到 /v1。",
                    "Use the exact model ID and a base URL ending in /v1.",
                  )}
                </span>
              )}
            </div>

            <div className="lms-inputs-grid">
              <div className="lms-field">
                <label htmlFor="lms-api-key-input">
                  {cloudByokEnabled
                    ? text("模型密钥 (API Key，加密保存到云端账号，手机与电脑通用)", "Model Key (API Key · encrypted in your account, synced across devices)")
                    : text("模型密钥 (API Key，保存在此浏览器)", "Model Key (API Key · saved in this browser)")}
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
                <label htmlFor="lms-model-input" className="lms-model-label">
                  {text("主力模型", "Primary model")}
                  {!customModelMode && modelInput && <span>{modelInput}</span>}
                </label>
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
                        changeCustomModel("");
                      } else {
                        setModelInput(e.target.value);
                      }
                    }}
                  >
                    {activePreset.models.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.label}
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
                    onChange={(e) => changeCustomModel(e.target.value)}
                  />
                )}
              </div>
            </div>

            {customModelMode && (
              <div className="lms-field">
                {inferLocalModelCapabilities(modelInput).vision ? (
                  <div className="lms-action-hint" data-testid="local-byok-vision-inferred">
                    {text(
                      "根据模型名推测支持图片，实际能力取决于所用接口。",
                      "The model name suggests image support. Availability depends on your endpoint.",
                    )}
                  </div>
                ) : (
                  <label className="lms-checkbox-row">
                    <input
                      type="checkbox"
                      data-testid="local-byok-vision-checkbox"
                      checked={customVisionEnabled}
                      disabled={isDemo}
                      onChange={(e) => setCustomVisionEnabled(e.target.checked)}
                    />
                    <span>
                      {text(
                        "支持视觉识图（用于面经截图和照片解析）",
                        "Supports images and screenshots",
                      )}
                    </span>
                  </label>
                )}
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
                  ? `${scopeLabel} · Default: ${activeDefaultLabel || "None"}`
                  : `${scopeLabel} · 当前主力：${activeDefaultLabel || "未设置"}`}
              </strong>
              <span>
                {text(
                  "「仅保存为候选」不验证、不切换。「测试连通并设为主力」成功后才会切换。",
                  "Save as Candidate skips testing and keeps the default. Test & Set Default switches only on success.",
                )}
              </span>
            </div>

            {/* Step 3: Action bar */}
            <div className="lms-action-bar">
              {caps.canRepoScan ? (
                <span className="lms-action-hint">
                  {hostDisplay
                    ? isEn
                      ? `Endpoint ${hostDisplay} · via app backend`
                      : `经应用后端连接 ${hostDisplay}`
                    : text("通过应用后端连接 OpenAI 兼容接口", "OpenAI-compatible endpoint via the app backend")}
                </span>
              ) : (
                <span aria-hidden="true" />
              )}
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
                  onClick={() => void testBrowserModel("enable", validateBrowserForm())}
                >
                  {testing
                    ? text("正在测通…", "Testing…")
                    : text("测试连通并设为主力", "Test & Set Default")}
                </button>
              </div>
            </div>

            {!compact && hasCloudByok && serverModels.length > 0 && (
              <div className="lms-field" data-testid="saved-cloud-models-list">
                <label>{text("云端账号已同步模型（手机与电脑通用）", "Cloud-Synced Account Models (Shared Across Devices)")}</label>
                <div className="lms-daemon-list">
                  {serverModels.map((m) => {
                    const localShadowKey = vault.llm
                      ? `${vault.llm.provider_id || vault.llm.provider}::${vault.llm.model}`
                      : null;
                    const isPrimary = localShadowKey
                      ? localShadowKey === m.id
                      : remote?.default_model_id === m.id;
                    return (
                      <div
                        key={m.id}
                        data-testid={`saved-cloud-model-row-${m.id}`}
                        className={`lms-daemon-row${isPrimary ? " is-default" : ""}`}
                      >
                        <div>
                          <div className="lms-daemon-name lms-daemon-name-row">
                            <span>{m.label || `${m.provider_name || m.provider} · ${m.model}`}</span>
                            <span className="lms-pill-online">{text("云端已同步", "Synced")}</span>
                          </div>
                          <div className="lms-daemon-host">
                            {m.provider_name || m.provider} · {m.model}
                          </div>
                        </div>
                        <div className="lms-btn-row">
                          {isPrimary ? (
                            <span className="lms-pill-online">{text("当前主力", "Primary")}</span>
                          ) : (
                            <button
                              type="button"
                              data-testid={`cloud-model-set-default-${m.id}`}
                              className="lms-secondary-btn"
                              disabled={isDemo || testing || switchingCloudModelId !== null}
                              onClick={async () => {
                                const scope = currentLocalByokScope();
                                setSwitchingCloudModelId(m.id);
                                try {
                                  await api.put("/settings/models/routing", { default_model_id: m.id });
                                  if (scope !== currentLocalByokScope()) return;
                                  const curVault = readLocalByokVault();
                                  if (curVault.llm) {
                                    const matchingLocal = curVault.extra_models.find(
                                      (item) =>
                                        item.verified !== false &&
                                        `${item.provider_id || item.provider}::${item.model}` === m.id,
                                    );
                                    if (matchingLocal) {
                                      setVault(saveLocalLlm(matchingLocal));
                                    } else {
                                      setVault(removeLocalLlmModel());
                                    }
                                  }
                                  await loadRemote();
                                  setFeedback({
                                    ok: true,
                                    message: isEn
                                      ? `Switched cloud default model to ${m.model}.`
                                      : `已将主力默认模型切换为 ${m.model}（手机与电脑同步生效）。`,
                                  });
                                } catch {
                                  setFeedback({
                                    ok: false,
                                    message: text("切换默认模型失败，请稍后重试。", "Could not switch default model."),
                                  });
                                } finally {
                                  setSwitchingCloudModelId(null);
                                }
                              }}
                            >
                              {switchingCloudModelId === m.id
                                ? text("切换中…", "Switching…")
                                : text("设为主力", "Set Default")}
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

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
                              className={isVerified ? "lms-pill-online" : "lms-pill-warn"}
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
                              onClick={() => void testBrowserModel("promote", m)}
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
                            onClick={() => updateLocalKeys(() => handleRemoveModel(m))}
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
                  ? "Keys stay in your local OS keychain and never persist to the cloud."
                  : "密钥仅存于本机系统钥匙串，不写入云端数据库；测速失败不会覆盖已有配置。"}
              </span>
            </div>

            <div className="lms-step-head">
              <span className="lms-step-title">
                {edgeModels.length > 0
                  ? isEn
                    ? `Desktop helper discovered ${edgeModels.length} model(s)`
                    : `本机电脑助手已发现 ${edgeModels.length} 个本地密钥模型`
                  : text("连接本机电脑助手，直接调用模型", "Connect desktop helper to call models directly")}
              </span>
              <span className="lms-pill-online">
                {edgeModels.length > 0
                  ? text("密钥由本机系统钥匙串管理", "Managed by the OS keychain")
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
                        {m.base_url_host || text("本机电脑助手", "Desktop helper")} {m.device_name ? `· ${m.device_name}` : ""}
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
                <span>1. {text("在「本地设备与配对」用 6 位配对码连接电脑", "Pair this computer in Local Devices & Pairing")}</span>
                <span>2. {text("在终端运行下方命令", "Run the command below in your terminal")}</span>
                <span>3. {text("启动本地连接后，此处自动显示你的本机模型", "Once connected, your local models appear automatically")}</span>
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
                {isEn ? (
                  <>
                    Run <code>interviewbuddy up</code> after setup (or use one-click wake in Devices) to keep your computer connected silently.
                  </>
                ) : (
                  <>
                    配置完成后运行 <code>interviewbuddy up</code>（首次配对后默认无窗常驻）即可保持本机实时连接并同步给网页端。
                  </>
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
            ref={feedbackRef}
            data-testid="local-byok-feedback"
            className={`lms-feedback ${feedback.ok ? "is-ok" : "is-err"}`}
          >
            <div>{feedback.message}</div>
            {feedback.hint ? <div className="lms-feedback-hint">{feedback.hint}</div> : null}
          </div>
        )}
      </section>

      {/* Wave 2 · Desktop-only RAG Retrieval Enhancement (hidden on mobile & compact onboarding) */}
      {!compact && <RagRetrievalSection focused={focusSection === "rag"} />}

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
                  {caps.canRepoScan
                    ? text("语音模型（播客音色 TTS & 语音转写 ASR）", "Voice Models (TTS & ASR)")
                    : text("语音朗读与口述转写设置", "Voice Playback & Speech Input")}
                </span>
                <span className="lms-disclosure-sub">
                  {cloudByokEnabled
                    ? text(
                        "可选 · 加密保存于云端账号，手机与电脑自动同步；未配时自动使用浏览器语音",
                        "Optional · Encrypted in your cloud account & synced across devices; browser speech fallback when unset",
                      )
                    : text(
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
                cloudByokEnabled={remote ? remote.local_byok_only === false : undefined}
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
                  {caps.canRepoScan
                    ? text("高级选项（多模型 · 轻量路由 · 清除本机密钥）", "Advanced (Multi-Model · Fast Slot · Reset)")
                    : text("高级模型设置（多模型与密钥管理）", "Advanced Model Settings (Multi-Model & Key Reset)")}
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
                    <HardwareToggle
                      id="lms-owner-sharing-toggle"
                      checked={sharingEnabled}
                      disabled={sharingBusy}
                      onChange={() => void handleToggleSharing()}
                      label={text("允许其他注册账号复用服务端内置模型", "Allow other accounts to share server built-in model")}
                    />
                  </div>
                )}

                <div className="lms-btn-row">
                  {confirmClearKeys ? (
                    <>
                      <span className="lms-action-hint">
                        {text("确定清除此工作区保存在浏览器的模型与语音密钥？", "Clear all local model and voice keys in this workspace?")}
                      </span>
                      <button
                        type="button"
                        data-testid="confirm-clear-local-byok-btn"
                        className="lms-secondary-btn lms-danger-btn"
                        disabled={isDemo || testing}
                        onClick={() => updateLocalKeys(() => {
                          clearLocalByokVault();
                          setConfirmClearKeys(false);
                          setVoiceOpen(false);
                          loadBrowserForm(activePreset);
                          setFeedback({
                            ok: true,
                            message: text("已清除当前账号在此工作区的本地模型与语音密钥。", "Cleared all locally stored keys for this account and workspace."),
                          });
                        })}
                      >
                        {text("确认清除", "Confirm Clear")}
                      </button>
                      <button
                        type="button"
                        data-testid="cancel-clear-local-byok-btn"
                        className="lms-secondary-btn"
                        disabled={isDemo || testing}
                        onClick={() => setConfirmClearKeys(false)}
                      >
                        {text("取消", "Cancel")}
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      data-testid="clear-local-byok-btn"
                      className="lms-secondary-btn lms-danger-btn"
                      disabled={isDemo || testing}
                      onClick={() => setConfirmClearKeys(true)}
                    >
                      {text("清除此工作区的本地密钥", "Clear Local Keys for This Workspace")}
                    </button>
                  )}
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
