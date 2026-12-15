import { getLocale } from "../../i18n";

/**
 * Account and workspace scoped browser storage. PAT credentials stay in this tab.
 * The backend receives the selected credentials through X-IB-Local-Model-Config for a request.
 */

export const BYOK_NOTICE = {
  zh: "浏览器保存的密钥会随相关请求发给应用后端。使用本机守护进程时，电脑直接连接模型服务商。服务商可能收费。",
  en: "Browser keys are sent to the app backend for relevant requests. The local daemon connects directly to the model provider. Provider fees may apply.",
};

export const LOCAL_BYOK_STORAGE_KEY = "ib.local_byok.v1";
export const LOCAL_BYOK_HEADER_NAME = "X-IB-Local-Model-Config";
export const LOCAL_BYOK_CHANGED_EVENT = "ib-local-byok-changed";

export interface LocalModelCapabilities {
  vision: boolean;
  native_pdf: boolean;
  reasoning: boolean;
}

export interface LocalLlmConfig {
  provider: string;
  provider_id: string;
  label: string;
  base_url: string;
  model: string;
  model_id: string;
  api_key: string;
  capabilities: LocalModelCapabilities;
  verified?: boolean;
  tested_at?: string;
  latency_ms?: number;
}

export interface LocalTtsConfig {
  provider: string;
  base_url: string;
  model: string;
  voice: string;
  voice_secondary?: string;
  instructions?: string;
  api_key: string;
}

export interface LocalAsrConfig {
  provider: string;
  base_url: string;
  model: string;
  api_key: string;
}

export interface LocalByokVault {
  version: 1;
  llm: LocalLlmConfig | null;
  fast_llm: LocalLlmConfig | null;
  extra_models: LocalLlmConfig[];
  tts: LocalTtsConfig | null;
  asr: LocalAsrConfig | null;
}

const EMPTY_VAULT: LocalByokVault = {
  version: 1,
  llm: null,
  fast_llm: null,
  extra_models: [],
  tts: null,
  asr: null,
};

const PAT_PREFIX = "cp:pat:byok:";
let scope: { storage: Storage; key: string; stale: () => boolean } | null = null;

// The old origin-wide key has no verifiable owner. Never adopt it on first login.
export function bindLocalByokScope(account: string, workspace: string, stale: () => boolean) {
  if (!account || account === "cookie") {
    scope = null;
    return;
  }
  const pat = account === "pat";
  const storage = pat ? globalThis.sessionStorage : globalThis.localStorage;
  if (!storage) {
    scope = null;
    return;
  }
  const key = pat ? PAT_PREFIX + workspace : `cp:u:${account}:ws:${workspace}:${LOCAL_BYOK_STORAGE_KEY}`;
  if (scope?.key === key && scope.storage === storage) return;
  scope = { storage, key, stale };
}

export function clearPatVaults() {
  if (scope?.key.startsWith(PAT_PREFIX)) scope = null;
  const storage = globalThis.sessionStorage;
  if (!storage) return;
  for (let i = storage.length - 1; i >= 0; i--) {
    const key = storage.key(i);
    if (key?.startsWith(PAT_PREFIX)) storage.removeItem(key);
  }
}

export function currentLocalByokScope() {
  return scope && !scope.stale() ? scope : null;
}

const VISION_MODEL_TOKENS = [
  "gpt-4o",
  "gpt-4.1",
  "gpt-4.5",
  "gpt-5",
  "o1",
  "o3",
  "o4",
  "gemini-",
  "claude-3",
  "claude-4",
  "claude-sonnet-4",
  "claude-opus-4",
  "claude-haiku-4",
  "qwen-vl",
  "qwen2-vl",
  "qwen2.5-vl",
  "qwen3-vl",
  "glm-4v",
  "glm-4.5v",
  "kimi-k2.5",
  "kimi-k3",
  "kimi-vl",
  "deepseek-vl",
  "doubao-vision",
  "step-1v",
  "pixtral",
  "llava",
  "internvl",
];

const NATIVE_PDF_TOKENS = [
  "gemini-",
  "claude-3-5",
  "claude-3-7",
  "claude-4",
  "claude-sonnet-4",
  "claude-opus-4",
  "claude-haiku-4",
  "gpt-4.1",
  "gpt-4o",
  "gpt-5",
];

const REASONING_TOKENS = [
  "reasoner",
  "deepseek-r1",
  "-r1",
  "qwq",
  "thinking",
  "gemini-2.5-pro",
  "claude-3-7",
  "claude-sonnet-4",
  "claude-opus-4",
  "gpt-5",
];

export function inferLocalModelCapabilities(
  model: string | null | undefined,
  explicit?: Partial<LocalModelCapabilities> | null,
): LocalModelCapabilities {
  const raw = String(model ?? "").trim().toLowerCase();
  const bare = raw.includes("::") ? raw.split("::").pop() ?? "" : raw;
  const target = bare.includes("/") ? bare.split("/").pop() ?? bare : bare;
  const vision =
    Boolean(explicit?.vision) ||
    VISION_MODEL_TOKENS.some((tok) => target.includes(tok));
  const native_pdf =
    Boolean(explicit?.native_pdf) ||
    (NATIVE_PDF_TOKENS.some((tok) => target.includes(tok)) && !target.includes("gpt-4o-mini"));
  const reasoning =
    Boolean(explicit?.reasoning) ||
    REASONING_TOKENS.some((tok) => target.includes(tok)) ||
    target === "o1" ||
    target === "o3" ||
    target === "o4" ||
    target.startsWith("o1-") ||
    target.startsWith("o3-") ||
    target.startsWith("o4-");
  return { vision, native_pdf, reasoning };
}

function hydrateLocalLlm(entry: LocalLlmConfig): LocalLlmConfig {
  return {
    ...entry,
    capabilities: inferLocalModelCapabilities(entry.model, entry.capabilities),
    verified: typeof entry.verified === "boolean" ? entry.verified : true,
  };
}

export function makeLocalModelId(providerId: string, model: string): string {
  const pid = providerId.trim().toLowerCase() || "custom";
  const m = model.trim();
  return `local::${pid}::${m}`;
}

export function readLocalByokVault(): LocalByokVault {
  const active = currentLocalByokScope();
  if (!active) return { ...EMPTY_VAULT, extra_models: [] };
  try {
    const raw = active.storage.getItem(active.key);
    if (!raw) return { ...EMPTY_VAULT, extra_models: [] };
    const parsed = JSON.parse(raw) as Partial<LocalByokVault> | null;
    if (!parsed || typeof parsed !== "object") {
      return { ...EMPTY_VAULT, extra_models: [] };
    }
    return {
      version: 1,
      llm:
        parsed.llm && typeof parsed.llm === "object" && parsed.llm.api_key
          ? hydrateLocalLlm(parsed.llm)
          : null,
      fast_llm:
        parsed.fast_llm && typeof parsed.fast_llm === "object" && parsed.fast_llm.api_key
          ? hydrateLocalLlm(parsed.fast_llm)
          : null,
      extra_models: Array.isArray(parsed.extra_models)
        ? parsed.extra_models
            .filter((item) => item && typeof item === "object" && Boolean(item.api_key))
            .map(hydrateLocalLlm)
        : [],
      tts: parsed.tts && typeof parsed.tts === "object" && parsed.tts.api_key ? parsed.tts : null,
      asr: parsed.asr && typeof parsed.asr === "object" && parsed.asr.api_key ? parsed.asr : null,
    };
  } catch {
    return { ...EMPTY_VAULT, extra_models: [] };
  }
}

function writeVault(vault: LocalByokVault): LocalByokVault {
  const active = currentLocalByokScope();
  if (!active) throw new Error("当前会话已变更，请重新登录后保存。");
  const { storage, key } = active;
  if (vault.llm || vault.fast_llm || vault.extra_models.length || vault.tts || vault.asr) {
    storage.setItem(key, JSON.stringify(vault));
  } else {
    storage.removeItem(key);
  }
  try {
    if (typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent(LOCAL_BYOK_CHANGED_EVENT));
      window.dispatchEvent(new CustomEvent("interview-context-changed"));
    }
  } catch {
    /* ignore */
  }
  return vault;
}

function normalizeLlmConfig(
  input: Omit<LocalLlmConfig, "model_id"> & { model_id?: string },
  defaultVerified: boolean,
): LocalLlmConfig {
  return {
    ...input,
    provider: input.provider.trim().toLowerCase(),
    provider_id: (input.provider_id || input.provider).trim().toLowerCase(),
    base_url: input.base_url.trim().replace(/\/+$/, ""),
    model: input.model.trim(),
    api_key: input.api_key.trim(),
    model_id: input.model_id || makeLocalModelId(input.provider_id || input.provider, input.model),
    capabilities: inferLocalModelCapabilities(input.model, input.capabilities),
    verified: typeof input.verified === "boolean" ? input.verified : defaultVerified,
  };
}

export function saveLocalLlmCandidate(
  input: Omit<LocalLlmConfig, "model_id"> & { model_id?: string },
): LocalByokVault {
  const cur = readLocalByokVault();
  const entry = normalizeLlmConfig({ ...input, verified: false }, false);
  const dedupedExtras = [
    entry,
    ...cur.extra_models.filter((m) => m.model_id !== entry.model_id),
  ].slice(0, 12);
  return writeVault({
    ...cur,
    extra_models: dedupedExtras,
  });
}

export function saveLocalLlm(
  input: Omit<LocalLlmConfig, "model_id"> & { model_id?: string },
): LocalByokVault {
  const cur = readLocalByokVault();
  const entry = normalizeLlmConfig(input, true);
  const dedupedExtras = [
    entry,
    ...cur.extra_models.filter((m) => m.model_id !== entry.model_id),
  ].slice(0, 12);
  return writeVault({
    ...cur,
    llm: entry,
    fast_llm: cur.fast_llm?.model_id === entry.model_id ? entry : cur.fast_llm,
    extra_models: dedupedExtras,
  });
}

export function saveLocalFastLlm(entry: LocalLlmConfig | null): LocalByokVault {
  const cur = readLocalByokVault();
  if (entry?.verified === false) throw new Error("请先验证候选模型。");
  return writeVault({ ...cur, fast_llm: entry });
}

export function removeLocalLlmModel(modelId?: string): LocalByokVault {
  const cur = readLocalByokVault();
  if (!modelId) {
    return writeVault({ ...cur, llm: null, fast_llm: null, extra_models: [] });
  }
  const remaining = cur.extra_models.filter((m) => m.model_id !== modelId);
  const nextLlm =
    cur.llm?.model_id === modelId
      ? (remaining.find((m) => m.verified !== false) ?? null)
      : cur.llm;
  const nextFast = cur.fast_llm?.model_id === modelId ? null : cur.fast_llm;
  return writeVault({ ...cur, llm: nextLlm, fast_llm: nextFast, extra_models: remaining });
}

export function saveLocalTts(tts: LocalTtsConfig | null): LocalByokVault {
  const cur = readLocalByokVault();
  return writeVault({ ...cur, tts });
}

export function saveLocalAsr(asr: LocalAsrConfig | null): LocalByokVault {
  const cur = readLocalByokVault();
  return writeVault({ ...cur, asr });
}

export function clearLocalByokVault(): void {
  writeVault({ ...EMPTY_VAULT, extra_models: [] });
}

function encodeUtf8Base64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary);
}

export type LocalByokKind = "llm" | "tts" | "asr" | "catalogue";

// Older sessions stored a bare name or provider::name. Never guess the
// provider when two verified accounts offer the same model.
export function matchingModels<T extends { id?: string; model_id?: string; provider_id?: string; model: string }>(
  models: readonly T[], reference?: string | null,
): T[] {
  const target = reference?.trim();
  if (!target) return [];
  const exact = models.find(m => (m.model_id ?? m.id) === target);
  if (exact) return [exact];
  if (/^(?:local|edge|server)::/.test(target)) return [];
  return models.filter(m => m.model === target || (m.provider_id && `${m.provider_id}::${m.model}` === target));
}

export function encodeLocalByokHeader(
  kinds: readonly LocalByokKind[] = ["llm", "tts", "asr"],
  requestedModel?: string,
): string | null {
  if (!kinds.length) return null;
  const vault = readLocalByokVault();
  const payload: Record<string, unknown> = {};
  if (kinds.includes("llm")) {
    const primary = vault.llm?.verified === false ? null : vault.llm;
    const fast = vault.fast_llm?.verified === false ? null : vault.fast_llm;
    // The server merges both named slots into the catalogue by model_id.
    const verifiedModels = vault.extra_models.filter((m) =>
      m.verified !== false && m.model_id !== primary?.model_id && m.model_id !== fast?.model_id,
    );
    const choices = [primary, fast?.model_id !== primary?.model_id ? fast : null, ...verifiedModels]
      .filter((m): m is LocalLlmConfig => m != null);
    const matches = matchingModels(choices, requestedModel);
    const selected = requestedModel ? matches[0] : primary;
    if (matches.length > 1 || (!selected && requestedModel?.startsWith("local::"))) {
      throw new Error(getLocale() === "en"
        ? "That browser model is unavailable. Choose a verified model before sending."
        : "所选的浏览器模型不可用，请重新选择已验证的模型。");
    }
    if (selected) payload.llm = selected;
    if (fast && fast.model_id !== selected?.model_id && (!requestedModel || selected)) payload.fast_llm = fast;
    if (kinds.includes("catalogue") && verifiedModels.length) payload.models = verifiedModels;
  }
  if (kinds.includes("tts") && vault.tts) payload.tts = vault.tts;
  if (kinds.includes("asr") && vault.asr) payload.asr = vault.asr;
  if (Object.keys(payload).length === 0) return null;
  try {
    return encodeUtf8Base64(JSON.stringify(payload));
  } catch {
    return null;
  }
}

export function subscribeLocalByok(listener: () => void): () => void {
  if (typeof window === "undefined") return () => {};
  const onCustom = () => listener();
  const onStorage = (e: StorageEvent) => {
    if (e.key === currentLocalByokScope()?.key || e.key === null) listener();
  };
  window.addEventListener(LOCAL_BYOK_CHANGED_EVENT, onCustom);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(LOCAL_BYOK_CHANGED_EVENT, onCustom);
    window.removeEventListener("storage", onStorage);
  };
}
