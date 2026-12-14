/**
 * Browser-Local BYOK Vault (`localStorage` only — NEVER persisted to Cloud DB).
 * Attached ephemerally per request via `X-IB-Local-Model-Config` (same-origin `/api/v1/*` only).
 */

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

function getStorage(): Storage | null {
  try {
    return typeof globalThis !== "undefined" && "localStorage" in globalThis
      ? globalThis.localStorage
      : null;
  } catch {
    return null;
  }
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
  const storage = getStorage();
  if (!storage) return { ...EMPTY_VAULT, extra_models: [] };
  try {
    const raw = storage.getItem(LOCAL_BYOK_STORAGE_KEY);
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
  const storage = getStorage();
  if (storage) {
    try {
      const hasAny = Boolean(
        vault.llm || vault.fast_llm || vault.extra_models.length || vault.tts || vault.asr,
      );
      if (hasAny) {
        storage.setItem(LOCAL_BYOK_STORAGE_KEY, JSON.stringify(vault));
      } else {
        storage.removeItem(LOCAL_BYOK_STORAGE_KEY);
      }
    } catch {
      /* ignore quota errors */
    }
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
  const entry = normalizeLlmConfig(input, false);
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
    extra_models: dedupedExtras,
  });
}

export function saveLocalFastLlm(entry: LocalLlmConfig | null): LocalByokVault {
  const cur = readLocalByokVault();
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

export function encodeLocalByokHeader(): string | null {
  const vault = readLocalByokVault();
  const verifiedModels = vault.extra_models.filter((m) => m.verified !== false);
  const hasAny = Boolean(
    vault.llm || vault.fast_llm || verifiedModels.length || vault.tts || vault.asr,
  );
  if (!hasAny) return null;
  const payload: Record<string, unknown> = {};
  if (vault.llm) payload.llm = vault.llm;
  if (vault.fast_llm) payload.fast_llm = vault.fast_llm;
  if (verifiedModels.length) payload.models = verifiedModels;
  if (vault.tts) payload.tts = vault.tts;
  if (vault.asr) payload.asr = vault.asr;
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
    if (e.key === LOCAL_BYOK_STORAGE_KEY || e.key === null) listener();
  };
  window.addEventListener(LOCAL_BYOK_CHANGED_EVENT, onCustom);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(LOCAL_BYOK_CHANGED_EVENT, onCustom);
    window.removeEventListener("storage", onStorage);
  };
}
