import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import {
  authApi,
  type LlmSharingPayload,
  type WorkspaceLlmConfigPayload,
} from "../../api/auth";
import {
  api,
  normalizeError,
  type AsrSettingsData,
  type AsrTestResult,
  type StructuredError,
} from "../../api/client";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale } from "../../i18n";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { ConfirmDialog } from "../kit/MotionFeedback";
import { HardwareToggle, TactileButton } from "../kit/TactileControls";

import { CloudTtsCard } from "./CloudTtsCard";

type Label = (zh: string, en: string) => string;
type LlmConfigSource = "db" | "env" | "none" | "byok" | "shared";

export interface ModelCapabilities {
  vision: boolean;
  native_pdf: boolean;
  reasoning: boolean;
}

export interface ProviderModelConfig {
  id: string;
  model: string;
  label: string;
  enabled: boolean;
  capabilities: ModelCapabilities;
  input_cny_per_million?: string | null;
  output_cny_per_million?: string | null;
}

export interface ProviderConnectionConfig {
  id: string;
  provider: string;
  label: string;
  base_url: string;
  api_key_set: boolean;
  source?: LlmConfigSource;
  models: ProviderModelConfig[];
}

export interface ModelsRegistryData {
  version?: number;
  default_model_id: string | null;
  fast_model_id: string | null;
  source?: LlmConfigSource;
  providers: ProviderConnectionConfig[];
}

export interface ProviderCatalogEntry {
  id: string;
  provider: string;
  nameZh: string;
  nameEn: string;
  baseUrl: string;
  keyPlaceholder: string;
  docsUrl?: string;
  custom?: boolean;
  models: Array<{
    model: string;
    label: string;
    capabilities: ModelCapabilities;
    inputCny?: string;
    outputCny?: string;
    defaultEnabled?: boolean;
  }>;
}

export const PROVIDER_CATALOG: ProviderCatalogEntry[] = [
  {
    id: "gemini",
    provider: "gemini",
    nameZh: "Google Gemini",
    nameEn: "Google Gemini",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
    keyPlaceholder: "AIza...",
    docsUrl: "https://aistudio.google.com/apikey",
    models: [
      {
        model: "gemini-2.5-pro",
        label: "Gemini 2.5 Pro",
        capabilities: { vision: true, native_pdf: true, reasoning: true },
        inputCny: "9.5",
        outputCny: "72",
        defaultEnabled: true,
      },
      {
        model: "gemini-2.5-flash",
        label: "Gemini 2.5 Flash",
        capabilities: { vision: true, native_pdf: true, reasoning: true },
        inputCny: "1.1",
        outputCny: "4.4",
        defaultEnabled: true,
      },
      {
        model: "gemini-2.5-flash-lite",
        label: "Gemini 2.5 Flash-Lite",
        capabilities: { vision: true, native_pdf: true, reasoning: false },
        inputCny: "0.75",
        outputCny: "3",
      },
    ],
  },
  {
    id: "deepseek",
    provider: "deepseek",
    nameZh: "DeepSeek",
    nameEn: "DeepSeek",
    baseUrl: "https://api.deepseek.com",
    keyPlaceholder: "sk-...",
    docsUrl: "https://platform.deepseek.com/api_keys",
    models: [
      {
        model: "deepseek-chat",
        label: "DeepSeek Chat (V3)",
        capabilities: { vision: false, native_pdf: false, reasoning: false },
        inputCny: "2",
        outputCny: "8",
        defaultEnabled: true,
      },
      {
        model: "deepseek-reasoner",
        label: "DeepSeek Reasoner (R1)",
        capabilities: { vision: false, native_pdf: false, reasoning: true },
        inputCny: "4",
        outputCny: "16",
      },
    ],
  },
  {
    id: "openai",
    provider: "openai",
    nameZh: "OpenAI",
    nameEn: "OpenAI",
    baseUrl: "https://api.openai.com/v1",
    keyPlaceholder: "sk-proj-...",
    docsUrl: "https://platform.openai.com/api-keys",
    models: [
      {
        model: "gpt-4.1-mini",
        label: "GPT-4.1 mini",
        capabilities: { vision: true, native_pdf: false, reasoning: false },
        inputCny: "3",
        outputCny: "12",
        defaultEnabled: true,
      },
      {
        model: "gpt-4.1",
        label: "GPT-4.1",
        capabilities: { vision: true, native_pdf: false, reasoning: false },
        inputCny: "15",
        outputCny: "60",
      },
      {
        model: "gpt-4o-mini",
        label: "GPT-4o mini",
        capabilities: { vision: true, native_pdf: false, reasoning: false },
        inputCny: "1.1",
        outputCny: "4.4",
      },
      {
        model: "o4-mini",
        label: "o4-mini",
        capabilities: { vision: true, native_pdf: false, reasoning: true },
        inputCny: "8",
        outputCny: "32",
      },
    ],
  },
  {
    id: "anthropic",
    provider: "anthropic",
    nameZh: "Anthropic",
    nameEn: "Anthropic (Claude)",
    baseUrl: "https://api.anthropic.com/v1",
    keyPlaceholder: "sk-ant-...",
    docsUrl: "https://console.anthropic.com/settings/keys",
    models: [
      {
        model: "claude-sonnet-4-6",
        label: "Claude Sonnet 4.6",
        capabilities: { vision: true, native_pdf: true, reasoning: true },
        inputCny: "22",
        outputCny: "110",
        defaultEnabled: true,
      },
      {
        model: "claude-haiku-4-5",
        label: "Claude Haiku 4.5",
        capabilities: { vision: true, native_pdf: true, reasoning: false },
        inputCny: "7.5",
        outputCny: "37.5",
      },
      {
        model: "claude-opus-4-6",
        label: "Claude Opus 4.6",
        capabilities: { vision: true, native_pdf: true, reasoning: true },
        inputCny: "110",
        outputCny: "550",
      },
    ],
  },
  {
    id: "siliconflow",
    provider: "siliconflow",
    nameZh: "硅基流动",
    nameEn: "SiliconFlow",
    baseUrl: "https://api.siliconflow.cn/v1",
    keyPlaceholder: "sk-...",
    docsUrl: "https://cloud.siliconflow.cn/account/ak",
    models: [
      {
        model: "deepseek-ai/DeepSeek-V3",
        label: "DeepSeek-V3 (SiliconFlow)",
        capabilities: { vision: false, native_pdf: false, reasoning: false },
        defaultEnabled: true,
      },
      {
        model: "deepseek-ai/DeepSeek-R1",
        label: "DeepSeek-R1 (SiliconFlow)",
        capabilities: { vision: false, native_pdf: false, reasoning: true },
      },
      {
        model: "Qwen/Qwen2.5-VL-72B-Instruct",
        label: "Qwen2.5-VL 72B",
        capabilities: { vision: true, native_pdf: false, reasoning: false },
      },
    ],
  },
  {
    id: "openrouter",
    provider: "openrouter",
    nameZh: "OpenRouter",
    nameEn: "OpenRouter",
    baseUrl: "https://openrouter.ai/api/v1",
    keyPlaceholder: "sk-or-v1-...",
    docsUrl: "https://openrouter.ai/keys",
    models: [
      {
        model: "google/gemini-2.5-pro",
        label: "Gemini 2.5 Pro (OR)",
        capabilities: { vision: true, native_pdf: true, reasoning: true },
        defaultEnabled: true,
      },
      {
        model: "anthropic/claude-sonnet-4",
        label: "Claude Sonnet 4 (OR)",
        capabilities: { vision: true, native_pdf: true, reasoning: true },
      },
      {
        model: "openai/gpt-4.1-mini",
        label: "GPT-4.1 mini (OR)",
        capabilities: { vision: true, native_pdf: false, reasoning: false },
      },
    ],
  },
  {
    id: "custom",
    provider: "custom",
    nameZh: "自定义 OpenAI 兼容网关 (BYOK)",
    nameEn: "Custom OpenAI-Compatible Endpoint",
    baseUrl: "https://api.openai.com/v1",
    keyPlaceholder: "sk-...",
    custom: true,
    models: [
      {
        model: "deepseek-v4-flash",
        label: "deepseek-v4-flash (OpenAI-Compatible)",
        capabilities: { vision: false, native_pdf: false, reasoning: true },
        defaultEnabled: true,
      },
      {
        model: "glm-5.3-flash",
        label: "glm-5.3-flash (OpenAI-Compatible)",
        capabilities: { vision: false, native_pdf: false, reasoning: true },
      },
    ],
  },
];

const EXTRA_LEGACY_CATALOG: Record<
  string,
  { nameZh: string; nameEn: string; baseUrl: string; defaultModel: string }
> = {
  qwen: {
    nameZh: "通义千问",
    nameEn: "Qwen (DashScope)",
    baseUrl: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    defaultModel: "qwen-plus",
  },
  zhipu: {
    nameZh: "智谱 GLM",
    nameEn: "Zhipu GLM",
    baseUrl: "https://open.bigmodel.cn/api/paas/v4",
    defaultModel: "glm-4.5-air",
  },
};

function inferDefaultCapabilities(modelName: string): ModelCapabilities {
  const lower = modelName.toLowerCase();
  const isGemini = lower.includes("gemini");
  const isClaude = lower.includes("claude");
  const isVision =
    isGemini ||
    isClaude ||
    lower.includes("gpt-4o") ||
    lower.includes("gpt-4.1") ||
    lower.includes("gpt-5") ||
    lower.includes("o4") ||
    lower.includes("vl") ||
    lower.includes("vision");
  const isNativePdf = isGemini || isClaude;
  const isReasoning =
    lower.includes("reasoner") ||
    lower.includes("-r1") ||
    lower.includes("qwq") ||
    lower.includes("o1") ||
    lower.includes("o3") ||
    lower.includes("o4") ||
    lower.includes("gemini-2.5-pro") ||
    lower.includes("gemini-2.5-flash") ||
    lower.includes("claude-sonnet-4") ||
    lower.includes("claude-opus-4");
  return { vision: isVision, native_pdf: isNativePdf, reasoning: isReasoning };
}

function findCatalogEntry(provider: string, id?: string): ProviderCatalogEntry | undefined {
  const key = (id || provider || "").toLowerCase();
  const pKey = (provider || "").toLowerCase();
  return (
    PROVIDER_CATALOG.find((c) => c.id === key || c.provider === pKey) ??
    PROVIDER_CATALOG.find((c) => c.id === pKey)
  );
}

function buildProviderFromCatalog(
  entry: ProviderCatalogEntry,
  english: boolean,
  customId?: string,
): ProviderConnectionConfig {
  const id = customId || entry.id;
  return {
    id,
    provider: entry.provider,
    label: english ? entry.nameEn : entry.nameZh,
    base_url: entry.baseUrl,
    api_key_set: false,
    source: "none",
    models: entry.models.map((m, idx) => ({
      id: `${id}::${m.model}`,
      model: m.model,
      label: m.label,
      enabled: Boolean(m.defaultEnabled ?? idx === 0),
      capabilities: { ...m.capabilities },
      input_cny_per_million: m.inputCny ?? null,
      output_cny_per_million: m.outputCny ?? null,
    })),
  };
}

type LegacyLlmPayload = {
  active?: boolean;
  api_key_set?: boolean;
  provider?: string | null;
  base_url?: string | null;
  model?: string | null;
  source?: LlmConfigSource;
  preset_id?: string;
};

type LlmTestApiResponse = {
  ok: boolean;
  saved?: boolean;
  latency_ms?: number;
  model?: string | null;
  error?: string;
  error_detail?: StructuredError | null;
};

type ProviderTestReceipt =
  | { ok: true; saved: boolean; latencyMs: number | null; model: string | null }
  | { ok: false; error: StructuredError };

function normalizeModelItem(
  providerId: string,
  raw: Record<string, unknown>,
): ProviderModelConfig {
  const modelName = String(raw.model ?? raw.name ?? raw.id ?? "").trim();
  const rawId = String(raw.id ?? "").trim();
  const compositeId = rawId.includes("::") ? rawId : `${providerId}::${modelName || rawId}`;
  const rawCaps =
    raw.capabilities && typeof raw.capabilities === "object"
      ? (raw.capabilities as Record<string, unknown>)
      : null;
  const fallbackCaps = inferDefaultCapabilities(modelName);
  return {
    id: compositeId,
    model: modelName || rawId,
    label: String(raw.label ?? modelName ?? rawId),
    enabled: raw.enabled === undefined ? true : Boolean(raw.enabled),
    capabilities: {
      vision:
        typeof rawCaps?.vision === "boolean"
          ? rawCaps.vision
          : typeof raw.vision === "boolean"
            ? raw.vision
            : fallbackCaps.vision,
      native_pdf:
        typeof rawCaps?.native_pdf === "boolean"
          ? rawCaps.native_pdf
          : typeof raw.native_pdf === "boolean"
            ? raw.native_pdf
            : fallbackCaps.native_pdf,
      reasoning:
        typeof rawCaps?.reasoning === "boolean"
          ? rawCaps.reasoning
          : typeof raw.reasoning === "boolean"
            ? raw.reasoning
            : fallbackCaps.reasoning,
    },
    input_cny_per_million:
      raw.input_cny_per_million != null
        ? String(raw.input_cny_per_million)
        : raw.input_cny != null
          ? String(raw.input_cny)
          : null,
    output_cny_per_million:
      raw.output_cny_per_million != null
        ? String(raw.output_cny_per_million)
        : raw.output_cny != null
          ? String(raw.output_cny)
          : null,
  };
}

function normalizeRegistryResponse(
  raw: unknown,
  english: boolean,
): ModelsRegistryData | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  if (!Array.isArray(obj.providers)) return null;

  const providers: ProviderConnectionConfig[] = obj.providers
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((p, index) => {
      const providerKey = String(p.provider ?? p.id ?? "custom").trim() || "custom";
      const id = String(p.id ?? providerKey ?? `provider-${index}`).trim();
      const catalog = findCatalogEntry(providerKey, id);
      const extra = EXTRA_LEGACY_CATALOG[providerKey.toLowerCase()];
      const rawLabel = typeof p.label === "string" ? p.label : typeof p.name === "string" ? p.name : "";
      const labelText =
        rawLabel ||
        (catalog ? (english ? catalog.nameEn : catalog.nameZh) : undefined) ||
        (extra ? (english ? extra.nameEn : extra.nameZh) : undefined) ||
        providerKey;
      const rawModels = Array.isArray(p.models) ? p.models : [];
      const models = rawModels
        .filter((m): m is Record<string, unknown> => Boolean(m && typeof m === "object"))
        .map((m) => normalizeModelItem(id, m));

      return {
        id,
        provider: providerKey,
        label: labelText,
        base_url: String(p.base_url ?? catalog?.baseUrl ?? extra?.baseUrl ?? ""),
        api_key_set: Boolean(p.api_key_set ?? p.has_api_key ?? false),
        source:
          p.source === "db" ||
          p.source === "env" ||
          p.source === "none" ||
          p.source === "byok" ||
          p.source === "shared"
            ? p.source
            : undefined,
        models,
      };
    });

  const defaultId =
    typeof obj.default_model_id === "string" && obj.default_model_id.trim()
      ? obj.default_model_id.trim()
      : typeof obj.primary_model_id === "string" && obj.primary_model_id.trim()
        ? obj.primary_model_id.trim()
        : null;
  const fastId =
    typeof obj.fast_model_id === "string" && obj.fast_model_id.trim()
      ? obj.fast_model_id.trim()
      : null;

  const topSource =
    obj.source === "db" ||
    obj.source === "env" ||
    obj.source === "none" ||
    obj.source === "byok" ||
    obj.source === "shared"
      ? obj.source
      : providers[0]?.source;

  return {
    version: typeof obj.version === "number" ? obj.version : 2,
    default_model_id: defaultId,
    fast_model_id: fastId,
    source: topSource,
    providers,
  };
}

function legacyPayloadToRegistry(
  legacy: LegacyLlmPayload,
  english: boolean,
): ModelsRegistryData {
  const source: LlmConfigSource =
    legacy.source === "db" ||
    legacy.source === "env" ||
    legacy.source === "none" ||
    legacy.source === "byok" ||
    legacy.source === "shared"
      ? legacy.source
      : legacy.active
        ? "env"
        : "none";

  const providerKey = (legacy.provider ?? legacy.preset_id ?? "deepseek").trim() || "deepseek";
  const catalog = findCatalogEntry(providerKey, legacy.preset_id);
  const extra = EXTRA_LEGACY_CATALOG[providerKey.toLowerCase()];
  const activeModelName =
    (legacy.model ?? "").trim() ||
    catalog?.models[0]?.model ||
    extra?.defaultModel ||
    "deepseek-chat";
  const baseUrl = (legacy.base_url ?? "").trim() || catalog?.baseUrl || extra?.baseUrl || "";
  const id = catalog?.id ?? providerKey;
  const labelText = catalog
    ? english
      ? catalog.nameEn
      : catalog.nameZh
    : extra
      ? english
        ? extra.nameEn
        : extra.nameZh
      : providerKey;

  const baseModels: ProviderModelConfig[] = catalog
    ? catalog.models.map((m) => ({
        id: `${id}::${m.model}`,
        model: m.model,
        label: m.label,
        enabled: m.model === activeModelName,
        capabilities: { ...m.capabilities },
        input_cny_per_million: m.inputCny ?? null,
        output_cny_per_million: m.outputCny ?? null,
      }))
    : [];

  if (activeModelName && !baseModels.some((m) => m.model === activeModelName)) {
    baseModels.unshift({
      id: `${id}::${activeModelName}`,
      model: activeModelName,
      label: activeModelName,
      enabled: true,
      capabilities: inferDefaultCapabilities(activeModelName),
      input_cny_per_million: null,
      output_cny_per_million: null,
    });
  }

  const defaultModelId =
    legacy.active || legacy.api_key_set || activeModelName ? `${id}::${activeModelName}` : null;

  return {
    version: 2,
    default_model_id: defaultModelId,
    fast_model_id: null,
    source,
    providers: [
      {
        id,
        provider: providerKey,
        label: labelText,
        base_url: baseUrl,
        api_key_set: Boolean(legacy.api_key_set),
        source,
        models: baseModels,
      },
    ],
  };
}

const ASR_PRESETS = [
  {
    id: "siliconflow",
    zh: "硅基流动 · SenseVoiceSmall（推荐）",
    en: "SiliconFlow · SenseVoiceSmall (Recommended)",
    provider: "siliconflow",
    base_url: "https://api.siliconflow.cn/v1/audio/transcriptions",
    model: "FunAudioLLM/SenseVoiceSmall",
    key_placeholder: "sk-...",
  },
  {
    id: "openai",
    zh: "OpenAI Whisper",
    en: "OpenAI Whisper",
    provider: "openai",
    base_url: "https://api.openai.com/v1/audio/transcriptions",
    model: "whisper-1",
    key_placeholder: "sk-proj-...",
  },
  {
    id: "custom",
    zh: "自定义 OpenAI 兼容 ASR",
    en: "Custom OpenAI-Compatible ASR",
    provider: "custom",
    base_url: "",
    model: "",
    key_placeholder: "API Key",
  },
] as const;

function CloudAsrCard({ label, defaultOpen = false }: { label: Label; defaultOpen?: boolean }) {
  const [config, setConfig] = useState<AsrSettingsData | null>(null);
  const [expanded, setExpanded] = useState<boolean>(defaultOpen);
  const [presetId, setPresetId] = useState<string>("siliconflow");
  const [provider, setProvider] = useState<string>("siliconflow");
  const [baseUrl, setBaseUrl] = useState<string>(
    "https://api.siliconflow.cn/v1/audio/transcriptions",
  );
  const [model, setModel] = useState<string>("FunAudioLLM/SenseVoiceSmall");
  const [apiKey, setApiKey] = useState<string>("");
  const [loaded, setLoaded] = useState<boolean>(false);
  const [busy, setBusy] = useState<boolean>(false);
  const [testing, setTesting] = useState<boolean>(false);
  const [message, setMessage] = useState<string>("");
  const [testResult, setTestResult] = useState<AsrTestResult | null>(null);
  const [error, setError] = useState<ErrorLike>(null);
  const mountedRef = useRef(true);

  const hydrate = useCallback((data: AsrSettingsData) => {
    setConfig(data);
    const p = (data.provider || "siliconflow").toLowerCase();
    const matched = ASR_PRESETS.find((item) => item.id === p);
    setPresetId(matched ? matched.id : "custom");
    setProvider(data.provider || "siliconflow");
    setBaseUrl(data.base_url || "https://api.siliconflow.cn/v1/audio/transcriptions");
    setModel(data.model || "FunAudioLLM/SenseVoiceSmall");
    setApiKey("");
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    const controller = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    void api
      .get<AsrSettingsData>("/settings/asr", controller?.signal)
      .then((data) => {
        if (!mountedRef.current) return;
        hydrate(data);
        setLoaded(true);
      })
      .catch(() => {
        if (mountedRef.current && !controller?.signal.aborted) {
          setLoaded(true);
        }
      });
    return () => {
      mountedRef.current = false;
      controller?.abort();
    };
  }, [hydrate]);

  function selectPreset(id: string) {
    setPresetId(id);
    const found = ASR_PRESETS.find((item) => item.id === id);
    if (!found) return;
    setProvider(found.provider);
    if (found.id !== "custom") {
      setBaseUrl(found.base_url);
      setModel(found.model);
    }
    setMessage("");
    setTestResult(null);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setMessage("");
    setTestResult(null);
    try {
      const payload: Record<string, string> = {
        provider: provider.trim() || "siliconflow",
        base_url: baseUrl.trim(),
        model: model.trim(),
      };
      if (apiKey.trim()) payload.api_key = apiKey.trim();
      const updated = await api.put<AsrSettingsData>("/settings/asr", payload);
      if (!mountedRef.current) return;
      hydrate(updated);
      setMessage(label("云端语音转写配置已加密保存", "Cloud ASR settings encrypted and saved"));
    } catch (reason) {
      if (mountedRef.current) setError(normalizeError(reason));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  async function runTest() {
    setTesting(true);
    setError(null);
    setMessage("");
    setTestResult(null);
    try {
      const payload: Record<string, string> = {
        provider: provider.trim() || "siliconflow",
        base_url: baseUrl.trim(),
        model: model.trim(),
      };
      if (apiKey.trim()) payload.api_key = apiKey.trim();
      const res = await api.post<AsrTestResult>("/settings/asr/test", payload);
      if (!mountedRef.current) return;
      setTestResult(res);
      if (res.config) hydrate(res.config);
    } catch (reason) {
      if (mountedRef.current) setError(normalizeError(reason));
    } finally {
      if (mountedRef.current) setTesting(false);
    }
  }

  async function resetToDefault() {
    setBusy(true);
    setError(null);
    setMessage("");
    setTestResult(null);
    try {
      const res = await api.del<AsrSettingsData>("/settings/asr");
      if (!mountedRef.current) return;
      hydrate(res);
      setMessage(label("已清除当前工作区 ASR 覆盖并恢复默认", "Cleared workspace ASR override"));
    } catch (reason) {
      if (mountedRef.current) setError(normalizeError(reason));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  return (
    <section className="ia-settings-card" data-section="asr" data-testid="cloud-asr-card">
      <header className="ia-settings-card-head">
        <span className="ia-settings-icon" aria-hidden="true">
          <Icon name="audio" size={18} />
        </span>
        <div className="ia-settings-card-title">
          <div className="ia-settings-card-title-row">
            <h2>{label("云端语音转写 (Cloud ASR)", "Cloud Speech-to-Text (ASR)")}</h2>
          </div>
          <p>
            {label(
              "点击开始录音，说完后将录音上传至所选语音服务转写。也可以直接输入文字。",
              "Tap to record. When you finish, audio uploads to the selected transcription service. You can also type.",
            )}
          </p>
        </div>
        <div className="ia-settings-card-actions">
          <TactileButton
            variant="secondary"
            size="sm"
            onClick={() => setExpanded((cur) => !cur)}
          >
            {expanded ? label("收起配置", "Hide config") : label("配置云端 ASR", "Configure ASR")}
          </TactileButton>
        </div>
      </header>

      <ErrorNotice error={error} />
      {(() => {
        const isAsrActive = Boolean(config?.active ?? config?.configured);
        const maskedHint = config?.key_masked ? ` · ${config.key_masked}` : "";
        return (
          <div className="ia-settings-inline-meta">
            <span className="ia-diag-pill" data-status={isAsrActive ? "pass" : "partial"}>
              <span className="ia-diag-pill-label">{label("状态", "Status")}</span>
              <strong>
                {isAsrActive
                  ? label(
                      `已就绪 (${config?.model || model}${maskedHint})`,
                      `Ready (${config?.model || model}${maskedHint})`,
                    )
                  : label(
                      "未配置 API Key（可使用浏览器语音兜底）",
                      "API Key missing (browser fallback available)",
                    )}
              </strong>
            </span>
          </div>
        );
      })()}

      {loaded && expanded && (
        <form
          className="ia-settings-form"
          onSubmit={(e) => void save(e)}
          data-testid="asr-settings-form"
        >
          <div
            className="ia-settings-actions"
            role="group"
            aria-label={label("云端 ASR 服务预设", "Cloud ASR preset")}
          >
            {ASR_PRESETS.map((item) => (
              <TactileButton
                key={item.id}
                variant={presetId === item.id ? "primary" : "secondary"}
                size="sm"
                disabled={busy || testing}
                onClick={() => selectPreset(item.id)}
              >
                {label(item.zh, item.en)}
              </TactileButton>
            ))}
          </div>

          <label>
            {label("接口地址 (Transcriptions Endpoint)", "Endpoint URL")}
            <input
              type="url"
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              placeholder="https://api.siliconflow.cn/v1/audio/transcriptions"
              required
              disabled={busy || testing}
            />
          </label>

          <label>
            {label("转写模型", "Model")}
            <input
              value={model}
              onChange={(event) => setModel(event.target.value)}
              placeholder="FunAudioLLM/SenseVoiceSmall"
              required
              disabled={busy || testing}
            />
          </label>

          <label>
            {label(
              Boolean(config?.api_key_set ?? config?.configured)
                ? "API Key（已加密保存，留空表示保持不变）"
                : "API Key（必填，支持免费额度）",
              Boolean(config?.api_key_set ?? config?.configured)
                ? "API Key (encrypted — leave blank to keep)"
                : "API Key",
            )}
            <input
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              placeholder={
                Boolean(config?.api_key_set ?? config?.configured)
                  ? label(
                      `${config?.key_masked || "sk-****"}（已保存，留空保持不变）`,
                      `${config?.key_masked || "sk-****"} (saved; leave blank to keep)`,
                    )
                  : "sk-..."
              }
              disabled={busy || testing}
            />
          </label>

          <div className="ia-settings-actions">
            <TactileButton type="submit" variant="primary" disabled={busy || testing}>
              {busy ? label("保存中…", "Saving…") : label("保存 ASR 配置", "Save ASR config")}
            </TactileButton>
            <TactileButton
              variant="secondary"
              disabled={busy || testing}
              onClick={() => void runTest()}
            >
              {testing ? label("探测中…", "Testing…") : label("测试连通性", "Test connectivity")}
            </TactileButton>
            {(config?.source === "db" || config?.source === "workspace") && (
              <TactileButton
                variant="ghost"
                disabled={busy || testing}
                onClick={() => void resetToDefault()}
              >
                {label("恢复默认", "Reset")}
              </TactileButton>
            )}
          </div>

          {message && (
            <p role="status" className="ia-settings-inline-status">
              {message}
            </p>
          )}
          {testResult && (
            <p
              role="status"
              className="ia-settings-inline-status"
              data-testid="asr-test-receipt"
            >
              {testResult.ok
                ? label(
                    `连通性正常 · ${testResult.model ?? model}${testResult.latency_ms != null ? ` · ${testResult.latency_ms}ms` : ""}`,
                    `Connected · ${testResult.model ?? model}${testResult.latency_ms != null ? ` · ${testResult.latency_ms}ms` : ""}`,
                  )
                : label(
                    `探测失败：${testResult.error || testResult.code || "请检查 API Key 或地址"}`,
                    `Test failed: ${testResult.error || testResult.code || "Check API key or URL"}`,
                  )}
            </p>
          )}
        </form>
      )}
    </section>
  );
}

export interface ModelsRegistryPanelProps {
  highlightTest?: boolean;
  asrDefaultOpen?: boolean;
  ttsDefaultOpen?: boolean;
}

export default function ModelsRegistryPanel({
  highlightTest = false,
  asrDefaultOpen = false,
  ttsDefaultOpen = false,
}: ModelsRegistryPanelProps) {
  const english = useLocale() === "en";
  const label: Label = (zh, en) => (english ? en : zh);
  const { isOwner } = useWorkspaceSession();

  const [registry, setRegistry] = useState<ModelsRegistryData | null>(null);
  const [legacyFallback, setLegacyFallback] = useState(false);
  const [loadError, setLoadError] = useState<ErrorLike>(null);

  // Dual-slot routing selections
  const [primaryModelId, setPrimaryModelId] = useState<string>("");
  const [fastModelId, setFastModelId] = useState<string>("");
  const [routingBusy, setRoutingBusy] = useState(false);
  const [routingStatus, setRoutingStatus] = useState("");
  const [routingError, setRoutingError] = useState<ErrorLike>(null);

  // Per-provider interactive UI state
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [apiKeyDrafts, setApiKeyDrafts] = useState<Record<string, string>>({});
  const [showKeyMap, setShowKeyMap] = useState<Record<string, boolean>>({});
  const [customModelDrafts, setCustomModelDrafts] = useState<Record<string, string>>({});
  const [savingId, setSavingId] = useState<string | null>(null);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [providerNotices, setProviderNotices] = useState<Record<string, string>>({});
  const [providerErrors, setProviderErrors] = useState<Record<string, ErrorLike>>({});
  const [testReceipts, setTestReceipts] = useState<Record<string, ProviderTestReceipt | null>>({});

  // Confirm dialogs (custom modal, no native dialogs)
  const [removeTarget, setRemoveTarget] = useState<ProviderConnectionConfig | null>(null);
  const [resetOpen, setResetOpen] = useState(false);
  const [resetting, setResetting] = useState(false);

  // Owner shared-LLM policy state
  const [sharing, setSharing] = useState<LlmSharingPayload | null>(null);
  const [sharingBusy, setSharingBusy] = useState(false);

  const mountedRef = useRef(true);
  const loadSeqRef = useRef(0);
  const resettingRef = useRef(false);
  const primaryTestBtnRef = useRef<HTMLButtonElement | null>(null);
  const focusedForQueryRef = useRef(false);

  const applyRegistry = useCallback((next: ModelsRegistryData, isLegacy: boolean) => {
    setRegistry(next);
    setLegacyFallback(isLegacy);
    setPrimaryModelId(next.default_model_id ?? "");
    setFastModelId(next.fast_model_id ?? "");
    setExpandedIds((prev) => {
      if (Object.keys(prev).length > 0) return prev;
      const initial: Record<string, boolean> = {};
      if (next.providers[0]) initial[next.providers[0].id] = true;
      return initial;
    });
  }, []);

  const loadRegistry = useCallback(
    async (signal?: AbortSignal): Promise<boolean> => {
      const seq = ++loadSeqRef.current;
      try {
        // 1. Prefer v5 multi-provider registry endpoint
        try {
          const rawModels = await api.get<unknown>("/settings/models", signal);
          const parsed = normalizeRegistryResponse(rawModels, english);
          if (parsed) {
            if (!mountedRef.current || seq !== loadSeqRef.current || signal?.aborted) return false;
            applyRegistry(parsed, false);
            setLoadError(null);
            return true;
          }
        } catch {
          // Graceful fallback to legacy endpoints below
        }

        // 2. Fallback to legacy /settings/llm (or workspace-llm for non-owner)
        if (isOwner) {
          const legacy = await api.get<LegacyLlmPayload>("/settings/llm", signal);
          if (!mountedRef.current || seq !== loadSeqRef.current || signal?.aborted) return false;
          applyRegistry(legacyPayloadToRegistry(legacy, english), true);
          setLoadError(null);
          return true;
        }

        let wsConfig: WorkspaceLlmConfigPayload | null = null;
        try {
          wsConfig = await authApi.workspaceLlm();
        } catch {
          if (!mountedRef.current || seq !== loadSeqRef.current || signal?.aborted) return false;
          applyRegistry(legacyPayloadToRegistry({ active: false, api_key_set: false, source: "none" }, english), true);
          setLoadError(null);
          return true;
        }
        if (!mountedRef.current || seq !== loadSeqRef.current || signal?.aborted) return false;
        applyRegistry(
          legacyPayloadToRegistry(
            {
              active: wsConfig.active,
              api_key_set: wsConfig.api_key_set,
              provider: wsConfig.provider,
              base_url: wsConfig.base_url,
              model: wsConfig.model,
              source:
                wsConfig.source === "byok" || wsConfig.source === "shared"
                  ? wsConfig.source
                  : wsConfig.active
                    ? "env"
                    : "none",
              preset_id: wsConfig.preset_id,
            },
            english,
          ),
          true,
        );
        setLoadError(null);
        return true;
      } catch (reason) {
        if (!mountedRef.current || seq !== loadSeqRef.current || signal?.aborted) return false;
        setLoadError(normalizeError(reason));
        return false;
      }
    },
    [applyRegistry, english, isOwner],
  );

  useEffect(() => {
    mountedRef.current = true;
    const controller = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    void loadRegistry(controller?.signal);
    if (isOwner) {
      void authApi
        .llmSharing()
        .then((res) => {
          if (mountedRef.current && res && typeof res.enabled === "boolean") {
            setSharing(res);
          }
        })
        .catch(() => undefined);
    }
    return () => {
      mountedRef.current = false;
      controller?.abort();
    };
  }, [loadRegistry, isOwner]);

  const handlePrimaryTestBtnRef = useCallback(
    (node: HTMLButtonElement | null) => {
      primaryTestBtnRef.current = node;
      if (node && highlightTest && !focusedForQueryRef.current) {
        focusedForQueryRef.current = true;
        node.focus?.();
      }
    },
    [highlightTest],
  );

  useEffect(() => {
    if (!highlightTest) {
      focusedForQueryRef.current = false;
      return;
    }
    if (registry && !focusedForQueryRef.current && primaryTestBtnRef.current) {
      focusedForQueryRef.current = true;
      primaryTestBtnRef.current.focus?.();
    }
  }, [highlightTest, registry]);

  const enabledModelOptions = useMemo(() => {
    if (!registry) return [];
    const options: Array<{
      id: string;
      label: string;
      providerLabel: string;
      capabilities: ModelCapabilities;
    }> = [];
    for (const p of registry.providers) {
      for (const m of p.models) {
        if (!m.enabled) continue;
        const badges = [
          m.capabilities.vision ? "👁️" : "",
          m.capabilities.native_pdf ? "📄" : "",
          m.capabilities.reasoning ? "🧠" : "",
        ]
          .filter(Boolean)
          .join("");
        options.push({
          id: m.id,
          providerLabel: p.label,
          label: `${p.label} · ${m.label}${badges ? ` ${badges}` : ""}`,
          capabilities: m.capabilities,
        });
      }
    }
    return options;
  }, [registry]);

  const source = registry?.source ?? registry?.providers[0]?.source ?? "none";
  const sourceLabel =
    source === "db"
      ? label("数据库覆盖", "DB override")
      : source === "env"
        ? label("环境变量", "Environment")
        : source === "byok"
          ? label("专属 BYOK", "Workspace BYOK")
          : source === "shared"
            ? label("实例共享", "Shared default")
            : label("未配置", "Not configured");

  function updateProvider(
    providerId: string,
    updater: (cur: ProviderConnectionConfig) => ProviderConnectionConfig,
  ) {
    setRegistry((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        providers: prev.providers.map((item) => (item.id === providerId ? updater(item) : item)),
      };
    });
    setProviderNotices((prev) => ({ ...prev, [providerId]: "" }));
    setProviderErrors((prev) => ({ ...prev, [providerId]: null }));
    setTestReceipts((prev) => ({ ...prev, [providerId]: null }));
  }

  function addProviderFromCatalog(entry: ProviderCatalogEntry) {
    setRegistry((prev) => {
      const current = prev ?? {
        version: 2,
        default_model_id: null,
        fast_model_id: null,
        source: "none" as LlmConfigSource,
        providers: [],
      };
      const existing = !entry.custom
        ? current.providers.find((p) => p.id === entry.id || p.provider === entry.provider)
        : null;
      if (existing) {
        setExpandedIds((exp) => ({ ...exp, [existing.id]: true }));
        return current;
      }
      let nextId = entry.id;
      if (entry.custom || current.providers.some((p) => p.id === nextId)) {
        let suffix = 1;
        while (current.providers.some((p) => p.id === `${entry.id}-${suffix}`)) {
          suffix += 1;
        }
        nextId = `${entry.id}-${suffix}`;
      }
      const created = buildProviderFromCatalog(entry, english, nextId);
      setExpandedIds((exp) => ({ ...exp, [created.id]: true }));
      return {
        ...current,
        providers: [...current.providers, created],
      };
    });
  }

  function addCustomModelToProvider(providerId: string) {
    const rawName = (customModelDrafts[providerId] ?? "").trim();
    if (!rawName) return;
    updateProvider(providerId, (cur) => {
      if (cur.models.some((m) => m.model === rawName)) return cur;
      return {
        ...cur,
        models: [
          ...cur.models,
          {
            id: `${cur.id}::${rawName}`,
            model: rawName,
            label: rawName,
            enabled: true,
            capabilities: inferDefaultCapabilities(rawName),
            input_cny_per_million: null,
            output_cny_per_million: null,
          },
        ],
      };
    });
    setCustomModelDrafts((prev) => ({ ...prev, [providerId]: "" }));
  }

  function toggleModelEnabled(providerId: string, modelId: string, enabled: boolean) {
    updateProvider(providerId, (cur) => ({
      ...cur,
      models: cur.models.map((m) => (m.id === modelId ? { ...m, enabled } : m)),
    }));
  }

  function toggleModelCapability(
    providerId: string,
    modelId: string,
    cap: keyof ModelCapabilities,
  ) {
    updateProvider(providerId, (cur) => ({
      ...cur,
      models: cur.models.map((m) =>
        m.id === modelId
          ? { ...m, capabilities: { ...m.capabilities, [cap]: !m.capabilities[cap] } }
          : m,
      ),
    }));
  }

  async function saveRouting(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (routingBusy) return;
    setRoutingBusy(true);
    setRoutingStatus("");
    setRoutingError(null);
    try {
      const payload = {
        default_model_id: primaryModelId || null,
        fast_model_id: fastModelId || null,
      };
      const updated = await api.put<unknown>("/settings/models/routing", payload);
      if (!mountedRef.current) return;
      const parsed = normalizeRegistryResponse(updated, english);
      if (parsed) {
        applyRegistry(parsed, false);
      } else {
        setRegistry((prev) =>
          prev
            ? {
                ...prev,
                default_model_id: payload.default_model_id,
                fast_model_id: payload.fast_model_id,
              }
            : prev,
        );
      }
      setRoutingStatus(label("全局双槽路由已保存", "Global model routing saved"));
      window.dispatchEvent(new Event("interview-context-changed"));
    } catch (reason) {
      if (mountedRef.current) setRoutingError(normalizeError(reason));
    } finally {
      if (mountedRef.current) setRoutingBusy(false);
    }
  }

  async function saveProvider(
    provider: ProviderConnectionConfig,
    event?: FormEvent<HTMLFormElement>,
  ) {
    event?.preventDefault();
    const firstEnabled = provider.models.find((m) => m.enabled);
    if (!provider.provider.trim() || !provider.base_url.trim() || !firstEnabled?.model.trim()) {
      setProviderErrors((prev) => ({
        ...prev,
        [provider.id]: label(
          "请填写接口地址，并至少启用一个模型。",
          "Please fill in the API base URL and enable at least one model.",
        ),
      }));
      return;
    }

    const keyDraft = (apiKeyDrafts[provider.id] ?? "").trim();
    setSavingId(provider.id);
    setProviderErrors((prev) => ({ ...prev, [provider.id]: null }));
    setProviderNotices((prev) => ({ ...prev, [provider.id]: "" }));
    setTestReceipts((prev) => ({ ...prev, [provider.id]: null }));

    try {
      if (!legacyFallback) {
        const payload: Record<string, unknown> = {
          provider: provider.provider.trim(),
          label: provider.label.trim() || provider.provider.trim(),
          base_url: provider.base_url.trim(),
          models: provider.models.map((m) => ({
            id: m.id,
            model: m.model,
            label: m.label,
            enabled: m.enabled,
            capabilities: m.capabilities,
            input_cny_per_million: m.input_cny_per_million ?? undefined,
            output_cny_per_million: m.output_cny_per_million ?? undefined,
          })),
        };
        if (keyDraft) payload.api_key = keyDraft;
        const resp = await api.put<unknown>(
          `/settings/models/providers/${encodeURIComponent(provider.id)}`,
          payload,
        );
        if (!mountedRef.current) return;
        const parsed = normalizeRegistryResponse(resp, english);
        if (parsed) {
          applyRegistry(parsed, false);
        } else {
          updateProvider(provider.id, (cur) => ({
            ...cur,
            api_key_set: cur.api_key_set || Boolean(keyDraft),
            source: "db",
          }));
        }
      } else if (isOwner) {
        const legacyPayload: Record<string, string> = {
          provider: provider.provider.trim(),
          base_url: provider.base_url.trim(),
          model: firstEnabled.model.trim(),
        };
        if (keyDraft) legacyPayload.api_key = keyDraft;
        const updated = await api.put<LegacyLlmPayload>("/settings/llm", legacyPayload);
        if (!mountedRef.current) return;
        applyRegistry(legacyPayloadToRegistry(updated, english), true);
      } else {
        const updated = await authApi.updateWorkspaceLlm({
          provider: provider.provider.trim(),
          base_url: provider.base_url.trim(),
          model: firstEnabled.model.trim(),
          api_key: keyDraft,
        });
        if (!mountedRef.current) return;
        applyRegistry(
          legacyPayloadToRegistry(
            {
              active: updated.active,
              api_key_set: updated.api_key_set,
              provider: updated.provider,
              base_url: updated.base_url,
              model: updated.model,
              source: "byok",
              preset_id: updated.preset_id,
            },
            english,
          ),
          true,
        );
      }

      setApiKeyDrafts((prev) => ({ ...prev, [provider.id]: "" }));
      setProviderNotices((prev) => ({ ...prev, [provider.id]: label("已保存", "Saved") }));
      window.dispatchEvent(new Event("interview-context-changed"));
    } catch (reason) {
      if (mountedRef.current) {
        setProviderErrors((prev) => ({ ...prev, [provider.id]: normalizeError(reason) }));
      }
    } finally {
      if (mountedRef.current) setSavingId(null);
    }
  }

  async function testProviderConnectivity(provider: ProviderConnectionConfig) {
    const targetModel = provider.models.find((m) => m.enabled) ?? provider.models[0];
    if (!provider.provider.trim() || !provider.base_url.trim() || !targetModel?.model.trim()) {
      setProviderErrors((prev) => ({
        ...prev,
        [provider.id]: label(
          "请先填写接口地址和模型名称后再测试连通性。",
          "Enter API base URL and enable a model before testing connectivity.",
        ),
      }));
      return;
    }

    const keyDraft = (apiKeyDrafts[provider.id] ?? "").trim();
    setTestingId(provider.id);
    setProviderErrors((prev) => ({ ...prev, [provider.id]: null }));
    setProviderNotices((prev) => ({ ...prev, [provider.id]: "" }));
    setTestReceipts((prev) => ({ ...prev, [provider.id]: null }));

    const payload: Record<string, unknown> = {
      provider: provider.provider.trim(),
      base_url: provider.base_url.trim(),
      model: targetModel.model.trim(),
      save_on_success: true,
    };
    if (keyDraft) payload.api_key = keyDraft;

    try {
      const result = isOwner
        ? await api.post<LlmTestApiResponse>("/settings/llm/test", payload)
        : await authApi.testWorkspaceLlm({
            provider: provider.provider.trim(),
            base_url: provider.base_url.trim(),
            model: targetModel.model.trim(),
            api_key: keyDraft || undefined,
            save_on_success: true,
          });
      if (!mountedRef.current) return;
      if (result && result.ok) {
        if (keyDraft) {
          setApiKeyDrafts((prev) => ({ ...prev, [provider.id]: "" }));
        }
        setTestReceipts((prev) => ({
          ...prev,
          [provider.id]: {
            ok: true,
            saved: Boolean(result.saved),
            latencyMs: typeof result.latency_ms === "number" ? result.latency_ms : null,
            model: result.model ?? targetModel.model,
          },
        }));
        window.dispatchEvent(new Event("interview-context-changed"));
      } else {
        const errorDetail =
          result && "error_detail" in result ? result.error_detail : undefined;
        const structured = errorDetail
          ? normalizeError(errorDetail)
          : normalizeError(
              result?.error ||
                label(
                  "连通性测试未通过，请检查接口地址、模型名称和密钥。",
                  "Connectivity test failed. Check base URL, model name, and API key.",
                ),
            );
        setTestReceipts((prev) => ({ ...prev, [provider.id]: { ok: false, error: structured } }));
      }
    } catch (reason) {
      if (!mountedRef.current) return;
      setTestReceipts((prev) => ({
        ...prev,
        [provider.id]: {
          ok: false,
          error: normalizeError(
            reason,
            label("连通性测试请求失败，请稍后重试。", "Connectivity test request failed."),
          ),
        },
      }));
    } finally {
      if (mountedRef.current) setTestingId(null);
    }
  }

  async function confirmRemoveProvider() {
    if (!removeTarget) return;
    const target = removeTarget;
    setRemoveTarget(null);
    try {
      if (!legacyFallback) {
        const res = await api.del<unknown>(
          `/settings/models/providers/${encodeURIComponent(target.id)}`,
        );
        if (!mountedRef.current) return;
        const parsed = normalizeRegistryResponse(res, english);
        if (parsed) {
          applyRegistry(parsed, false);
          window.dispatchEvent(new Event("interview-context-changed"));
          return;
        }
      }
      setRegistry((prev) =>
        prev ? { ...prev, providers: prev.providers.filter((p) => p.id !== target.id) } : prev,
      );
      window.dispatchEvent(new Event("interview-context-changed"));
    } catch (reason) {
      if (mountedRef.current) {
        setProviderErrors((prev) => ({ ...prev, [target.id]: normalizeError(reason) }));
      }
    }
  }

  async function confirmResetEnvDefaults() {
    if (resettingRef.current) return;
    resettingRef.current = true;
    setResetting(true);
    setLoadError(null);
    setRoutingStatus("");
    setProviderNotices({});
    try {
      await api.del("/settings/llm");
      if (!mountedRef.current) return;
      setResetOpen(false);
      setApiKeyDrafts({});
      window.dispatchEvent(new Event("interview-context-changed"));
      const reloaded = await loadRegistry();
      if (!mountedRef.current) return;
      if (reloaded) {
        setRoutingStatus(label("已恢复环境变量默认配置", "Reset to environment defaults"));
      }
    } catch (reason) {
      if (mountedRef.current) {
        setResetOpen(false);
        setLoadError(normalizeError(reason));
      }
    } finally {
      resettingRef.current = false;
      if (mountedRef.current) setResetting(false);
    }
  }

  async function handleToggleSharing(enabled: boolean) {
    if (!sharing || sharingBusy) return;
    setSharingBusy(true);
    try {
      const next = await authApi.updateLlmSharing({
        enabled,
        per_workspace_daily_limit_cny: sharing.per_workspace_daily_limit_cny,
      });
      if (mountedRef.current) setSharing(next);
    } finally {
      if (mountedRef.current) setSharingBusy(false);
    }
  }

  return (
    <div className="ia-settings-panel-stack" data-testid="models-registry-panel">
      {/* 1. Dual-Slot Global Model Routing Card */}
      <section
        className="ia-settings-card"
        data-section="models-routing"
        data-testid="models-routing-card"
      >
        <header className="ia-settings-card-head">
          <span className="ia-settings-icon" aria-hidden="true">
            <Icon name="sliders" size={18} />
          </span>
          <div className="ia-settings-card-title">
            <div className="ia-settings-card-title-row">
              <h2>{label("全局双槽模型路由", "Global dual-slot model routing")}</h2>
              <span className="ia-settings-source-badge" data-source={source}>
                {sourceLabel}
              </span>
            </div>
            <p>
              {label(
                "为主对话与后台轻量任务（意图路由、记忆初筛、对话摘要、异步面经策展）分别指定默认模型。",
                "Assign default models for primary chat and fast background tasks (routing, triage, summaries, async curation).",
              )}
            </p>
          </div>
        </header>

        <ErrorNotice error={loadError} />
        <ErrorNotice error={routingError} />

        {!registry ? (
          !loadError && (
            <p role="status">{label("正在读取模型连接池…", "Loading model registry…")}</p>
          )
        ) : (
          <form className="ia-settings-form" onSubmit={(e) => void saveRouting(e)}>
            <div className="ia-models-routing-grid">
              <label>
                {label("默认主对话模型", "Primary chat model")}
                <select
                  className="ia-settings-select"
                  data-testid="primary-model-select"
                  value={primaryModelId}
                  disabled={routingBusy}
                  onChange={(event) => {
                    setPrimaryModelId(event.target.value);
                    setRoutingStatus("");
                  }}
                >
                  <option value="">
                    {label("请选择默认主对话模型…", "Select primary chat model…")}
                  </option>
                  {enabledModelOptions.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {opt.label}
                    </option>
                  ))}
                  {primaryModelId &&
                    !enabledModelOptions.some((opt) => opt.id === primaryModelId) && (
                      <option value={primaryModelId}>{primaryModelId}</option>
                    )}
                </select>
              </label>

              <label>
                {label(
                  "后台轻量模型 (Fast Model — 路由/初筛/摘要)",
                  "Fast Model (Routing / Triage / Summary)",
                )}
                <select
                  className="ia-settings-select"
                  data-testid="fast-model-select"
                  value={fastModelId}
                  disabled={routingBusy}
                  onChange={(event) => {
                    setFastModelId(event.target.value);
                    setRoutingStatus("");
                  }}
                >
                  <option value="">
                    {label(
                      "跟随默认主对话模型（未单独指定）",
                      "Follow primary chat model (unset)",
                    )}
                  </option>
                  {enabledModelOptions.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {opt.label}
                    </option>
                  ))}
                  {fastModelId &&
                    !enabledModelOptions.some((opt) => opt.id === fastModelId) && (
                      <option value={fastModelId}>{fastModelId}</option>
                    )}
                </select>
              </label>
            </div>

            <div className="ia-settings-actions">
              <TactileButton
                type="submit"
                variant="primary"
                size="sm"
                disabled={routingBusy}
                data-testid="save-routing-btn"
              >
                {routingBusy
                  ? label("保存路由中…", "Saving routing…")
                  : label("保存路由配置", "Save routing")}
              </TactileButton>
              {source === "db" && isOwner && (
                <TactileButton
                  variant="ghost"
                  size="sm"
                  disabled={resetting}
                  onClick={() => setResetOpen(true)}
                >
                  {label("恢复环境变量默认", "Reset to environment defaults")}
                </TactileButton>
              )}
              {routingStatus && (
                <span role="status" className="ia-settings-inline-status">
                  {routingStatus}
                </span>
              )}
            </div>
          </form>
        )}
      </section>

      {/* 2. Multi-Provider Connection Pool */}
      <section
        className="ia-settings-card"
        data-section="llm"
        data-highlight={highlightTest ? "true" : undefined}
        data-testid="models-provider-pool"
      >
        <header className="ia-settings-card-head">
          <span className="ia-settings-icon" aria-hidden="true">
            <Icon name="model" size={18} />
          </span>
          <div className="ia-settings-card-title">
            <div className="ia-settings-card-title-row">
              <h2>{label("多服务商连接池与多模态能力", "Multi-provider connection pool")}</h2>
            </div>
            <p>
              {label(
                "支持同时接入多个模型服务商（API 密钥经 AES-GCM 加密存储），并在单服务商下勾选启用多个模型与能力标签。",
                "Connect multiple providers with AES-GCM encrypted API keys, enable multiple models per provider, and configure multimodal capability flags.",
              )}
            </p>
          </div>
        </header>

        {highlightTest && (
          <p className="ia-settings-focus-cue" role="status">
            {label(
              "已通过快捷命令定位至模型连接设置。",
              "Focused on LLM connection setup from command palette.",
            )}
          </p>
        )}

        <div
          className="ia-provider-add-bar"
          data-testid="add-provider-bar"
          role="group"
          aria-label={label("添加模型服务商", "Add model provider")}
        >
          <span className="ia-provider-add-label">
            {label("添加服务商：", "Add provider:")}
          </span>
          {PROVIDER_CATALOG.map((entry) => (
            <button
              key={entry.id}
              type="button"
              className="ia-provider-add-chip"
              data-testid={`add-provider-${entry.id}`}
              onClick={() => addProviderFromCatalog(entry)}
            >
              <Icon name="plus" size={12} />
              <span>{english ? entry.nameEn : entry.nameZh}</span>
            </button>
          ))}
        </div>

        <div className="ia-provider-pool-list">
          {(registry?.providers ?? []).map((providerItem, idx) => {
            const expanded = Boolean(expandedIds[providerItem.id]);
            const isSaving = savingId === providerItem.id;
            const isTesting = testingId === providerItem.id;
            const busy = isSaving || isTesting;
            const keyVal = apiKeyDrafts[providerItem.id] ?? "";
            const showKey = Boolean(showKeyMap[providerItem.id]);
            const notice = providerNotices[providerItem.id] ?? "";
            const err = providerErrors[providerItem.id] ?? null;
            const receipt = testReceipts[providerItem.id] ?? null;
            const enabledCount = providerItem.models.filter((m) => m.enabled).length;
            const catalogEntry = findCatalogEntry(providerItem.provider, providerItem.id);

            return (
              <article
                key={providerItem.id}
                className="ia-provider-pool-card"
                data-testid={`provider-pool-card-${providerItem.id}`}
              >
                <div className="ia-provider-pool-head">
                  <div className="ia-provider-pool-meta">
                    <strong className="ia-provider-pool-name">{providerItem.label}</strong>
                    <code className="ia-provider-pool-slug">{providerItem.provider}</code>
                    <span
                      className="ia-provider-key-badge"
                      data-configured={providerItem.api_key_set ? "true" : "false"}
                    >
                      {providerItem.api_key_set
                        ? label("AES-GCM 密钥已配置", "AES-GCM key saved")
                        : label("待填密钥", "Key needed")}
                    </span>
                    <span className="ia-provider-count-pill cp-tabular">
                      {label(`${enabledCount} 个已启用`, `${enabledCount} enabled`)}
                    </span>
                  </div>
                  <div className="ia-provider-pool-head-actions">
                    <button
                      type="button"
                      className="ia-advanced-toggle"
                      aria-expanded={expanded}
                      data-testid={`provider-toggle-${providerItem.id}`}
                      onClick={() =>
                        setExpandedIds((prev) => ({
                          ...prev,
                          [providerItem.id]: !prev[providerItem.id],
                        }))
                      }
                    >
                      <span>{expanded ? label("收起", "Collapse") : label("展开配置", "Configure")}</span>
                      <Icon
                        name="chevron"
                        size={14}
                        className={expanded ? "is-rotated" : undefined}
                      />
                    </button>
                  </div>
                </div>

                {expanded && (
                  <form
                    className="ia-settings-form ia-provider-pool-body"
                    onSubmit={(e) => void saveProvider(providerItem, e)}
                  >
                    <ErrorNotice error={err} />

                    <div className="ia-advanced-grid">
                      <label>
                        {label("接口地址 (Base URL)", "API base URL")}
                        <input
                          type="url"
                          value={providerItem.base_url}
                          disabled={busy}
                          placeholder={catalogEntry?.baseUrl || "https://api.example.com/v1"}
                          onChange={(event) =>
                            updateProvider(providerItem.id, (cur) => ({
                              ...cur,
                              base_url: event.target.value,
                            }))
                          }
                          required
                        />
                      </label>

                      <label>
                        <span className="ia-key-field-head">
                          <span>{label("API 密钥 (AES-GCM)", "API key (AES-GCM)")}</span>
                          {catalogEntry?.docsUrl && (
                            <a
                              href={catalogEntry.docsUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="ia-key-docs-link"
                            >
                              {label("获取密钥 ↗", "Get key ↗")}
                            </a>
                          )}
                        </span>
                        <div className="ia-key-input-wrap">
                          <input
                            type={showKey ? "text" : "password"}
                            autoComplete="off"
                            value={keyVal}
                            disabled={busy}
                            placeholder={
                              providerItem.api_key_set
                                ? label(
                                    "已加密保存，留空保持不变",
                                    "Encrypted — leave blank to keep",
                                  )
                                : (catalogEntry?.keyPlaceholder || "sk-...")
                            }
                            onChange={(event) => {
                              setApiKeyDrafts((prev) => ({
                                ...prev,
                                [providerItem.id]: event.target.value,
                              }));
                              setProviderNotices((prev) => ({ ...prev, [providerItem.id]: "" }));
                              setTestReceipts((prev) => ({ ...prev, [providerItem.id]: null }));
                            }}
                          />
                          <button
                            type="button"
                            className="ia-key-visibility-btn"
                            disabled={busy}
                            onClick={() =>
                              setShowKeyMap((prev) => ({
                                ...prev,
                                [providerItem.id]: !prev[providerItem.id],
                              }))
                            }
                          >
                            {showKey ? label("隐藏", "Hide") : label("显示", "Show")}
                          </button>
                        </div>
                      </label>
                    </div>

                    <div
                      className="ia-provider-models-box"
                      data-testid={`provider-models-list-${providerItem.id}`}
                    >
                      <div className="ia-provider-models-head">
                        <span>{label("启用模型与多模态能力标签", "Enabled models & capabilities")}</span>
                      </div>

                      {providerItem.models.length === 0 ? (
                        <p className="ia-provider-models-empty">
                          {label(
                            "暂无模型，请在下方添加至少一个模型 ID。",
                            "No models yet. Add at least one model ID below.",
                          )}
                        </p>
                      ) : (
                        <ul className="ia-provider-models-list">
                          {providerItem.models.map((m) => (
                            <li
                              key={m.id}
                              className={`ia-provider-model-row${m.enabled ? " is-enabled" : ""}`}
                              data-testid={`model-row-${providerItem.id}-${m.model}`}
                            >
                              <label className="ia-model-check-label">
                                <input
                                  type="checkbox"
                                  checked={m.enabled}
                                  disabled={busy}
                                  onChange={(event) =>
                                    toggleModelEnabled(providerItem.id, m.id, event.target.checked)
                                  }
                                />
                                <span className="ia-model-check-title">{m.label}</span>
                                <code className="ia-model-id-code">{m.model}</code>
                              </label>

                              <div
                                className="ia-capability-pills"
                                role="group"
                                aria-label={label(
                                  `${m.label} 能力标签`,
                                  `${m.label} capability flags`,
                                )}
                              >
                                <button
                                  type="button"
                                  className={`ia-cap-pill${m.capabilities.vision ? " is-active" : ""}`}
                                  data-capability="vision"
                                  data-testid={`cap-vision-${providerItem.id}-${m.model}`}
                                  aria-pressed={m.capabilities.vision}
                                  disabled={busy}
                                  onClick={() =>
                                    toggleModelCapability(providerItem.id, m.id, "vision")
                                  }
                                >
                                  {label("👁️ 视觉 Vision", "👁️ Vision")}
                                </button>
                                <button
                                  type="button"
                                  className={`ia-cap-pill${m.capabilities.native_pdf ? " is-active" : ""}`}
                                  data-capability="native_pdf"
                                  data-testid={`cap-pdf-${providerItem.id}-${m.model}`}
                                  aria-pressed={m.capabilities.native_pdf}
                                  disabled={busy}
                                  onClick={() =>
                                    toggleModelCapability(providerItem.id, m.id, "native_pdf")
                                  }
                                >
                                  {label("📄 原生 PDF", "📄 Native PDF")}
                                </button>
                                <button
                                  type="button"
                                  className={`ia-cap-pill${m.capabilities.reasoning ? " is-active" : ""}`}
                                  data-capability="reasoning"
                                  data-testid={`cap-reasoning-${providerItem.id}-${m.model}`}
                                  aria-pressed={m.capabilities.reasoning}
                                  disabled={busy}
                                  onClick={() =>
                                    toggleModelCapability(providerItem.id, m.id, "reasoning")
                                  }
                                >
                                  {label("🧠 深度思考", "🧠 Reasoning")}
                                </button>
                              </div>
                            </li>
                          ))}
                        </ul>
                      )}

                      <div className="ia-provider-add-model-row">
                        <input
                          type="text"
                          value={customModelDrafts[providerItem.id] ?? ""}
                          disabled={busy}
                          placeholder={label(
                            "输入自定义模型 ID，例如 gemini-2.5-pro",
                            "Add custom model ID, e.g. gemini-2.5-pro",
                          )}
                          onChange={(event) =>
                            setCustomModelDrafts((prev) => ({
                              ...prev,
                              [providerItem.id]: event.target.value,
                            }))
                          }
                        />
                        <TactileButton
                          variant="secondary"
                          size="sm"
                          disabled={busy}
                          onClick={() => addCustomModelToProvider(providerItem.id)}
                        >
                          {label("+ 添加模型", "+ Add model")}
                        </TactileButton>
                      </div>
                    </div>

                    <div className="ia-settings-actions">
                      <button
                        ref={idx === 0 ? handlePrimaryTestBtnRef : undefined}
                        type="button"
                        data-testid={idx === 0 ? "llm-test-btn" : `provider-test-btn-${providerItem.id}`}
                        className="cp-btn cp-btn--primary cp-btn--sm"
                        disabled={busy}
                        onClick={() => void testProviderConnectivity(providerItem)}
                      >
                        <span className="cp-btn-icon" aria-hidden="true">
                          <Icon name="sparkles" size={14} />
                        </span>
                        <span>
                          {isTesting
                            ? label("正在测试并连接…", "Testing & connecting…")
                            : label("测试并连接", "Test & connect")}
                        </span>
                      </button>

                      <TactileButton
                        type="submit"
                        variant="secondary"
                        size="sm"
                        disabled={busy}
                        data-testid={`provider-save-btn-${providerItem.id}`}
                      >
                        {isSaving
                          ? label("保存中…", "Saving…")
                          : label("保存服务商", "Save provider")}
                      </TactileButton>

                      {(registry?.providers.length ?? 0) > 1 && (
                        <TactileButton
                          variant="ghost"
                          size="sm"
                          disabled={busy}
                          data-testid={`provider-remove-btn-${providerItem.id}`}
                          onClick={() => setRemoveTarget(providerItem)}
                        >
                          {label("移除服务商", "Remove provider")}
                        </TactileButton>
                      )}

                      {notice && (
                        <span role="status" className="ia-settings-inline-status">
                          {notice}
                        </span>
                      )}
                    </div>

                    {receipt &&
                      (receipt.ok ? (
                        <div role="status" className="ia-llm-receipt is-ok">
                          <span className="ia-llm-receipt-icon" aria-hidden="true">
                            <Icon name="check" size={15} />
                          </span>
                          <span className="ia-llm-receipt-label">
                            {receipt.saved
                              ? label("已连接并保存", "Connected & saved")
                              : label("连接正常", "Connection verified")}
                          </span>
                          {receipt.latencyMs !== null && (
                            <span className="ia-llm-receipt-metric cp-tabular">
                              {`${receipt.latencyMs} ms`}
                            </span>
                          )}
                          {receipt.model && (
                            <span className="ia-llm-receipt-model cp-tabular">
                              {receipt.model}
                            </span>
                          )}
                        </div>
                      ) : (
                        <ErrorNotice
                          error={receipt.error}
                          onRetry={() => void testProviderConnectivity(providerItem)}
                        />
                      ))}
                  </form>
                )}
              </article>
            );
          })}
        </div>
      </section>

      {/* 3. Owner Shared Default Model Policy */}
      {isOwner && sharing && (
        <section
          className="ia-settings-card"
          data-section="llm-sharing"
          data-testid="owner-llm-sharing-card"
        >
          <header className="ia-settings-card-head">
            <span className="ia-settings-icon" aria-hidden="true">
              <Icon name="shield-check" size={18} />
            </span>
            <div className="ia-settings-card-title">
              <div className="ia-settings-card-title-row">
                <h2>{label("多用户共享默认模型策略（Owner 专属）", "Shared Default Model Policy (Owner)")}</h2>
              </div>
              <p>
                {label(
                  "开启后，其他新注册用户无需自备 API Key 即可体验你配置好的全局默认模型（受单工作区日预算上限保护）。",
                  "Allow newly registered users to share your configured default model under a per-workspace daily budget cap.",
                )}
              </p>
            </div>
          </header>

          <div className="cp-tactile-pref-row">
            <div className="cp-tactile-pref-copy">
              <label htmlFor="cp-owner-llm-sharing-toggle">
                {label(
                  `允许其他工作区共享默认模型（单工作区日上限 ¥${sharing.per_workspace_daily_limit_cny}）`,
                  `Enable shared default model for other workspaces (¥${sharing.per_workspace_daily_limit_cny}/day cap)`,
                )}
              </label>
            </div>
            <HardwareToggle
              id="cp-owner-llm-sharing-toggle"
              checked={sharing.enabled}
              disabled={sharingBusy}
              onChange={(next) => void handleToggleSharing(next)}
              label={label("允许其他工作区共享默认模型", "Enable shared default model")}
            />
          </div>
        </section>
      )}

      {/* 4. Natural Cloud TTS (MiniMax / OpenAI / SiliconFlow) & Cloud ASR BYOK Cards */}
      <CloudTtsCard label={label} defaultOpen={ttsDefaultOpen} />
      <CloudAsrCard label={label} defaultOpen={asrDefaultOpen} />

      <ConfirmDialog
        open={removeTarget !== null}
        title={label(
          `移除服务商「${removeTarget?.label ?? ""}」？`,
          `Remove provider "${removeTarget?.label ?? ""}"?`,
        )}
        description={label(
          "移除后该服务商下加密保存的 API Key 与模型列表将从连接池中清除。",
          "Removing this provider clears its encrypted API key and enabled models from your pool.",
        )}
        confirmLabel={label("确认移除", "Remove")}
        cancelLabel={label("取消", "Cancel")}
        closeLabel={label("关闭对话框", "Close dialog")}
        danger={true}
        onCancel={() => setRemoveTarget(null)}
        onConfirm={() => void confirmRemoveProvider()}
      />

      <ConfirmDialog
        open={resetOpen}
        title={label("恢复环境变量默认配置？", "Reset to environment defaults?")}
        description={label(
          "将清除数据库中保存的模型覆盖与自定义计费配置，并立即回退到环境变量中的默认模型连接。",
          "This clears database model overrides and falls back to the environment configuration immediately.",
        )}
        confirmLabel={label("确认恢复", "Reset defaults")}
        cancelLabel={label("取消", "Cancel")}
        closeLabel={label("关闭对话框", "Close dialog")}
        danger={true}
        onCancel={() => {
          if (!resettingRef.current) setResetOpen(false);
        }}
        onConfirm={() => void confirmResetEnvDefaults()}
      />
    </div>
  );
}
