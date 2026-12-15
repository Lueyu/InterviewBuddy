import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useIsMobile } from "../mobile/useMobileViewport";
import { AlertTriangle, Check, ChevronDown, Cpu, X } from "lucide-react";
import { authApi } from "../../api/auth";
import { api, workspaceStorageKey } from "../../api/client";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useAppQuery, useOptionalQueryClient } from "../../query/client";
import { settingsModelsQuery } from "../../query/keys";
import { subscribeLocalByok } from "../settings/localByokVault";
import { useLocale } from "../../i18n";
import type { ModelCapabilities, ModelOption } from "./model";

interface RawRegistryModel {
  id?: string;
  model?: string;
  label?: string;
  enabled?: boolean;
  provider_id?: string;
  provider?: string;
  provider_name?: string;
  has_key?: boolean;
  shared?: boolean;
  capabilities?: Partial<ModelCapabilities>;
}

interface RawRegistryProvider {
  id?: string;
  provider?: string;
  name?: string;
  label?: string;
  has_key?: boolean;
  api_key_set?: boolean;
  models?: RawRegistryModel[];
}

interface RawModelsRegistryResponse {
  default_model_id?: string | null;
  fast_model_id?: string | null;
  models?: RawRegistryModel[];
  providers?: RawRegistryProvider[];
}

interface RawLegacyLlmResponse {
  provider?: string | null;
  model?: string | null;
  active?: boolean;
  api_key_set?: boolean;
}

export interface ModelPickerButtonProps {
  sessionId?: number;
  sessionModelId?: string | null;
  selectedModel: ModelOption | null;
  onSelectModel: (model: ModelOption | null) => void;
  hasImageAttachment?: boolean;
  disabled?: boolean;
  onWillOpen?: () => void;
}

export function inferModelCapabilities(modelName: string): ModelCapabilities {
  const low = (modelName || "").toLowerCase();
  const isGemini = low.includes("gemini");
  const isClaude = low.includes("claude");
  const isOpenAiVision = /gpt-4o|gpt-4\.1|gpt-4\.5|gpt-5|gpt-4-vision|o4|o3|o1/.test(low);
  const isKimiVision = /kimi[-_.]k2\.5|kimi[-_.]k3|kimi[-_.]vl/.test(low);
  const isVl =
    /[-_.]vl\b|vision|qwen.*vl|qwen2\.5-vl|qwen3-vl|glm-4(?:\.\d+)?v|deepseek[-_.]vl|pixtral|llava|internvl|doubao-vision|step-1v/.test(
      low,
    );
  const vision = isGemini || isClaude || isOpenAiVision || isKimiVision || isVl;
  const native_pdf = isGemini || isClaude;
  const reasoning = /reasoner|-r1\b|thinking|gemini-2\.5|claude-(?:sonnet|opus)-4|o1|o3|o4/.test(low);
  return { vision, native_pdf, reasoning };
}

function normalizeModelList(data: RawModelsRegistryResponse | null | undefined): {
  models: ModelOption[];
  defaultModelId: string | null;
} {
  if (!data || typeof data !== "object") {
    return { models: [], defaultModelId: null };
  }
  const seen = new Set<string>();
  const out: ModelOption[] = [];

  const pushEntry = (
    raw: RawRegistryModel,
    fallbackProvider?: { id?: string; provider?: string; name?: string; hasKey?: boolean },
  ) => {
    if (raw.enabled === false) return;
    const modelName = String(raw.model || raw.id || "").trim();
    if (!modelName) return;
    const providerId = String(raw.provider_id || fallbackProvider?.id || raw.provider || "").trim();
    const id = String(raw.id || (providerId ? `${providerId}::${modelName}` : modelName)).trim();
    if (seen.has(id)) return;
    seen.add(id);
    const inferred = inferModelCapabilities(modelName);
    const caps: ModelCapabilities = {
      vision: Boolean(raw.capabilities?.vision) || inferred.vision,
      native_pdf: Boolean(raw.capabilities?.native_pdf) || inferred.native_pdf,
      reasoning: Boolean(raw.capabilities?.reasoning) || inferred.reasoning,
    };
    out.push({
      id,
      model: modelName.includes("::") ? modelName.split("::", 2)[1] : modelName,
      label: String(raw.label || modelName).trim(),
      provider_id: providerId || undefined,
      provider: raw.provider || fallbackProvider?.provider,
      provider_name: raw.provider_name || fallbackProvider?.name || fallbackProvider?.provider,
      enabled: true,
      has_key: typeof raw.has_key === "boolean" ? raw.has_key : fallbackProvider?.hasKey,
      shared: raw.shared,
      capabilities: caps,
    });
  };

  if (Array.isArray(data.models) && data.models.length > 0) {
    for (const item of data.models) {
      if (item && typeof item === "object") pushEntry(item);
    }
  } else if (Array.isArray(data.providers)) {
    for (const prov of data.providers) {
      if (!prov || typeof prov !== "object") continue;
      for (const m of prov.models ?? []) {
        if (m && typeof m === "object") {
          pushEntry(m, {
            id: prov.id,
            provider: prov.provider,
            name: prov.name || prov.label || prov.provider,
            hasKey: Boolean(prov.has_key ?? prov.api_key_set),
          });
        }
      }
    }
  }

  return {
    models: out,
    defaultModelId: data.default_model_id ?? null,
  };
}

function formatCapabilityBadges(caps?: ModelCapabilities | null): string {
  if (!caps) return "";
  const badges: string[] = [];
  if (caps.vision) badges.push("视觉");
  if (caps.native_pdf) badges.push("PDF");
  if (caps.reasoning) badges.push("思考");
  return badges.join(" · ");
}

function readStoredModel(key: string): string {
  try {
    return typeof localStorage !== "undefined" ? localStorage.getItem(key) ?? "" : "";
  } catch {
    return "";
  }
}

function writeStoredModel(key: string, value: string) {
  try {
    if (typeof localStorage === "undefined") return;
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch {
    /* ignore private storage errors */
  }
}

export function ModelPickerButton({
  sessionId,
  sessionModelId,
  selectedModel,
  onSelectModel,
  hasImageAttachment = false,
  disabled = false,
  onWillOpen,
}: ModelPickerButtonProps) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const mobile = useIsMobile();
  const { isOwner } = useWorkspaceSession();
  // A choice made before the first message belongs to this draft, not every future chat.
  const storageKey = sessionId == null ? null : workspaceStorageKey(`cp-chat-model:${sessionId}`);
  const draftModelRef = useRef<string | null>(null);

  const queryClient = useOptionalQueryClient();
  const [open, setOpen] = useState(false);
  const [legacyFallback, setLegacyFallback] = useState<{
    models: ModelOption[];
    defaultId: string | null;
    done: boolean;
  }>({ models: [], defaultId: null, done: false });
  const [selectionTick, setSelectionTick] = useState(0);

  const modelsQuery = useAppQuery(settingsModelsQuery<RawModelsRegistryResponse>());
  const { refetch: refetchModels } = modelsQuery;

  const wrapRef = useRef<HTMLDivElement>(null);
  const onSelectModelRef = useRef(onSelectModel);
  onSelectModelRef.current = onSelectModel;
  const selectedModelRef = useRef(selectedModel);
  selectedModelRef.current = selectedModel;

  const normalizedRegistry = useMemo(
    () => (modelsQuery.data ? normalizeModelList(modelsQuery.data) : null),
    [modelsQuery.data],
  );

  const models = normalizedRegistry ? normalizedRegistry.models : legacyFallback.models;
  const defaultModelId = normalizedRegistry
    ? normalizedRegistry.defaultModelId
    : legacyFallback.defaultId;
  const loaded = Boolean(normalizedRegistry) || legacyFallback.done;

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onContextChanged = () => {
      if (!queryClient) {
        void refetchModels();
      }
      setSelectionTick((n) => n + 1);
    };
    const onModelUpdated = (ev: Event) => {
      const detail = (ev as CustomEvent<{ modelId?: string }>).detail;
      if (detail && typeof detail.modelId === "string") {
        if (storageKey) writeStoredModel(storageKey, detail.modelId);
        else draftModelRef.current = detail.modelId;
      }
      if (!queryClient) {
        void refetchModels();
      }
      setSelectionTick((n) => n + 1);
    };
    window.addEventListener("interview-context-changed", onContextChanged);
    window.addEventListener("cp-chat-model-updated", onModelUpdated);
    const unsubByok = subscribeLocalByok(onContextChanged);
    return () => {
      window.removeEventListener("interview-context-changed", onContextChanged);
      window.removeEventListener("cp-chat-model-updated", onModelUpdated);
      unsubByok();
    };
  }, [storageKey, queryClient, refetchModels]);

  // Fallback to legacy endpoint ONLY if /settings/models errored
  useEffect(() => {
    if (!modelsQuery.isError) return;
    let active = true;
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    const loadLegacy = async () => {
      let resolvedList: ModelOption[] = [];
      let defaultId: string | null = null;
      try {
        const legacy: RawLegacyLlmResponse | null = isOwner
          ? await api.get<RawLegacyLlmResponse>("/settings/llm", ctrl?.signal)
          : await authApi.workspaceLlm();
        if (legacy?.model) {
          const prov = legacy.provider || "default";
          const entry: ModelOption = {
            id: `${prov}::${legacy.model}`,
            model: legacy.model,
            label: legacy.model,
            provider_id: prov,
            provider: prov,
            provider_name: prov,
            enabled: true,
            has_key: Boolean(legacy.api_key_set ?? legacy.active),
            capabilities: inferModelCapabilities(legacy.model),
          };
          resolvedList = [entry];
          defaultId = entry.id;
        }
      } catch {
        // Graceful empty state without owner-only 403 noise
      }
      if (active) {
        setLegacyFallback({ models: resolvedList, defaultId, done: true });
      }
    };
    void loadLegacy();
    return () => {
      active = false;
      ctrl?.abort();
    };
  }, [modelsQuery.isError, isOwner]);

  useEffect(() => {
    if (storageKey) draftModelRef.current = null;
    if (!loaded) return;
    if (models.length === 0) {
      if (selectedModelRef.current) onSelectModelRef.current(null);
      return;
    }

    const savedId = storageKey ? readStoredModel(storageKey) : draftModelRef.current;
    const findModel = (target?: string | null) =>
      target ? models.find((m) => m.id === target || m.model === target) : undefined;

    const picked =
      findModel(sessionModelId) ||
      findModel(savedId) ||
      (sessionId !== undefined && !sessionModelId
        ? findModel(selectedModelRef.current?.id)
        : undefined) ||
      findModel(defaultModelId) ||
      models[0];

    const cur = selectedModelRef.current;
    const changed =
      picked &&
      (!cur ||
        cur.id !== picked.id ||
        cur.has_key !== picked.has_key ||
        cur.capabilities?.vision !== picked.capabilities?.vision ||
        cur.capabilities?.native_pdf !== picked.capabilities?.native_pdf ||
        cur.capabilities?.reasoning !== picked.capabilities?.reasoning);
    if (picked && changed) {
      onSelectModelRef.current(picked);
    }
  }, [loaded, models, defaultModelId, storageKey, sessionModelId, sessionId, selectionTick]);

  // Document-level click-outside dismissal + Escape dismissal
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: Event) => {
      const target = event.target as Node | null;
      const wrap = wrapRef.current;
      if (wrap && target && (wrap === target || (typeof wrap.contains === "function" && wrap.contains(target)))) {
        return;
      }
      setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault?.();
        setOpen(false);
      }
    };
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("pointerdown", onPointerDown);
    }
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("keydown", onKeyDown);
    }
    return () => {
      if (typeof document !== "undefined" && typeof document.removeEventListener === "function") {
        document.removeEventListener("pointerdown", onPointerDown);
      }
      if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
        window.removeEventListener("keydown", onKeyDown);
      }
    };
  }, [open]);

  function pick(option: ModelOption) {
    if (storageKey) writeStoredModel(storageKey, option.id);
    else draftModelRef.current = option.id;
    onSelectModel(option);
    setOpen(false);
  }

  const activeCaps = selectedModel?.capabilities ?? null;
  const activeBadges = formatCapabilityBadges(activeCaps);
  const triggerLabel =
    selectedModel?.label || selectedModel?.model || label("默认模型", "Default model");
  const modelName = selectedModel?.model;
  const visibleLabel =
    modelName && (mobile || selectedModel.provider === "custom" || modelName === triggerLabel)
      ? modelName.slice(modelName.lastIndexOf("/") + 1) || modelName
      : triggerLabel;
  const fullLabel = modelName && !triggerLabel.includes(modelName)
    ? `${triggerLabel} · ${modelName}`
    : triggerLabel;
  const showVisionWarning = Boolean(
    hasImageAttachment && selectedModel && !selectedModel.capabilities.vision,
  );

  return (
    <div ref={wrapRef} className="cp-model-picker-wrap">
      {showVisionWarning && (
        <span
          className="cp-model-vision-warn"
          data-testid="model-vision-warning"
          role="alert"
        >
          <AlertTriangle size={12} aria-hidden="true" />
          <span>
            {label(
              "当前模型仅支持纯文本，已挂载的图片无法视觉解析",
              "Text-only model: attached image cannot be inspected visually",
            )}
          </span>
        </span>
      )}

      <button
        type="button"
        className={`cp-model-picker-btn${open ? " is-open" : ""}`}
        data-testid="composer-model-picker"
        aria-haspopup="listbox"
        aria-expanded={open}
        title={fullLabel}
        aria-label={label(`切换对话模型：${fullLabel}`, `Switch model: ${fullLabel}`)}
        disabled={disabled}
        onClick={() => {
          const next = !open;
          if (next) onWillOpen?.();
          setOpen(next);
        }}
      >
        <Cpu size={13} aria-hidden="true" />
        <span className="cp-model-picker-label">{visibleLabel}</span>
        {activeBadges && (
          <span className="cp-model-picker-badges" aria-hidden="true">
            {activeBadges}
          </span>
        )}
        <ChevronDown size={12} className="cp-model-picker-caret" aria-hidden="true" />
      </button>

      {open && (
        <div
          className="cp-model-picker-menu"
          role="listbox"
          data-testid="composer-model-picker-menu"
          aria-label={label("可用模型列表", "Enabled models")}
        >
          <div className="cp-model-picker-menu-head">
            <span>{label("选择当前对话模型", "Select session model")}</span>
            {mobile ? (
              <button
                type="button"
                className="cp-popover-close-btn"
                aria-label={label("关闭模型列表", "Close model list")}
                onClick={() => setOpen(false)}
              >
                <X size={18} aria-hidden="true" />
              </button>
            ) : (
              <small>{label("视觉 · PDF · 思考", "Vision · PDF · Reason")}</small>
            )}
          </div>

          {models.length === 0 ? (
            <p className="cp-model-picker-empty">
              {loaded
                ? label("尚未配置多模型池，当前沿用默认配置", "No custom model pool configured yet")
                : label("正在读取模型池…", "Loading models…")}
            </p>
          ) : (
            <div className="cp-model-picker-list">
              {models.map((item) => {
                const isSelected = selectedModel?.id === item.id;
                const badges = formatCapabilityBadges(item.capabilities);
                return (
                  <button
                    key={item.id}
                    type="button"
                    role="option"
                    aria-selected={isSelected}
                    data-testid={`model-option-${item.id}`}
                    className={`cp-model-picker-option${isSelected ? " is-selected" : ""}`}
                    onClick={() => pick(item)}
                  >
                    <span className="cp-model-option-copy">
                      <strong>{item.provider === "custom" ? item.model : item.label}</strong>
                      <small>
                        {item.provider === "custom"
                          ? label("自定义兼容接口", "Custom endpoint")
                          : item.provider_name || item.provider || item.model}
                      </small>
                    </span>
                    <span className="cp-model-option-meta">
                      {badges && <span className="cp-model-option-caps">{badges}</span>}
                      {isSelected && <Check size={13} aria-hidden="true" />}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          <footer className="cp-model-picker-foot">
            <Link to="/settings?tab=models" onClick={() => setOpen(false)}>
              {label("前往设置管理模型池 →", "Manage model pool in Settings →")}
            </Link>
          </footer>
        </div>
      )}
    </div>
  );
}

export default ModelPickerButton;
