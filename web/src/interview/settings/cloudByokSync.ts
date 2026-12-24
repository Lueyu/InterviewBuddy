import { useEffect, useState } from "react";
import { api } from "../../api/client";
import { invalidateModelState, useOptionalQueryClient } from "../../query/client";
import { settingsModelsQuery } from "../../query/keys";
import {
  currentLocalByokScope,
  readLocalByokVault,
  saveLocalAsr,
  saveLocalTts,
  subscribeLocalByok,
  type LocalAsrConfig,
  type LocalLlmConfig,
  type LocalTtsConfig,
} from "./localByokVault";

interface CloudByokProbeResponse {
  local_byok_only?: boolean;
  has_cloud_byok?: boolean;
}

interface CloudVoiceProbeResponse {
  configured?: boolean;
  has_cloud_key?: boolean;
  local_byok_only?: boolean;
}

const attemptedSyncMarkers = new Set<string>();

export function isValidAsciiApiKey(key: string): boolean {
  const clean = key.trim();
  if (!clean) return false;
  for (let i = 0; i < clean.length; i += 1) {
    const code = clean.charCodeAt(i);
    if (code < 33 || code > 126) return false;
  }
  return true;
}

function nonSecretKeyFingerprint(secret: string): string {
  // FNV-1a 32-bit digest used strictly as an in-memory dedup marker (never persisted or transmitted).
  let hash = 0x811c9dc5;
  for (let i = 0; i < secret.length; i += 1) {
    hash ^= secret.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16);
}

export function buildLegacyByokSyncMarker(scopeKey: string, model: LocalLlmConfig): string {
  return `${scopeKey}:${model.model_id}:${model.tested_at ?? ""}:${model.api_key.length}:${nonSecretKeyFingerprint(model.api_key)}`;
}

function buildLegacyAsrSyncMarker(scopeKey: string, asr: LocalAsrConfig): string {
  return `asr:${scopeKey}:${asr.provider}:${asr.model}:${asr.api_key.length}:${nonSecretKeyFingerprint(asr.api_key)}`;
}

function buildLegacyTtsSyncMarker(scopeKey: string, tts: LocalTtsConfig): string {
  return `tts:${scopeKey}:${tts.provider}:${tts.model}:${tts.voice}:${tts.api_key.length}:${nonSecretKeyFingerprint(tts.api_key)}`;
}

export function claimLegacyByokSyncMarker(marker: string): boolean {
  if (attemptedSyncMarkers.has(marker)) return false;
  attemptedSyncMarkers.add(marker);
  return true;
}

export function resetLegacyByokSyncMarkersForTest(): void {
  attemptedSyncMarkers.clear();
}

export async function syncLocalModelToCloudAccount(model: LocalLlmConfig): Promise<boolean> {
  try {
    const pid = encodeURIComponent(model.provider_id || model.provider || "custom");
    await api.put(`/settings/models/providers/${pid}`, {
      provider: model.provider,
      label: model.label,
      base_url: model.base_url,
      api_key: model.api_key,
      models: [
        {
          model: model.model,
          label: model.label,
          enabled: true,
          capabilities: model.capabilities,
        },
      ],
    });
    await api.put("/settings/models/routing", {
      default_model_id: `${model.provider_id || model.provider || "custom"}::${model.model}`,
    });
    return true;
  } catch {
    return false;
  }
}

export async function syncLocalAsrToCloudAccount(asr: LocalAsrConfig): Promise<boolean> {
  try {
    await api.put("/settings/asr", {
      provider: asr.provider,
      base_url: asr.base_url,
      model: asr.model,
      api_key: asr.api_key,
    });
    return true;
  } catch {
    return false;
  }
}

export async function syncLocalTtsToCloudAccount(tts: LocalTtsConfig): Promise<boolean> {
  try {
    await api.put("/settings/tts", {
      provider: tts.provider,
      base_url: tts.base_url,
      model: tts.model,
      voice: tts.voice,
      voice_secondary: tts.voice_secondary || "",
      instructions: tts.instructions || "",
      api_key: tts.api_key,
    });
    return true;
  } catch {
    return false;
  }
}

function notifyCloudByokSynced(queryClient: ReturnType<typeof useOptionalQueryClient>): void {
  if (queryClient) {
    invalidateModelState(queryClient);
  }
  if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
    window.dispatchEvent(new Event("interview-context-changed"));
  }
}

export function useAutoSyncLegacyByokToCloud({
  enabled,
  workspace,
}: {
  enabled: boolean;
  workspace?: string;
}): void {
  const queryClient = useOptionalQueryClient();
  const [vaultTick, setVaultTick] = useState(0);

  useEffect(() => {
    return subscribeLocalByok(() => setVaultTick((tick) => tick + 1));
  }, []);

  useEffect(() => {
    if (!enabled) return;
    const scope = currentLocalByokScope();
    if (!scope || scope.stale()) return;
    const isStale = () => scope.stale() || currentLocalByokScope() !== scope;
    const vault = readLocalByokVault();

    const localLlm = vault.llm;
    if (localLlm && localLlm.api_key && localLlm.verified !== false && isValidAsciiApiKey(localLlm.api_key)) {
      const marker = buildLegacyByokSyncMarker(scope.key, localLlm);
      if (claimLegacyByokSyncMarker(marker)) {
        // Intentionally NOT aborted by React StrictMode effect cleanup once claimed:
        // guarded by `isStale()` so workspace/account switches and logouts still cancel cleanly.
        void (async () => {
          try {
            const probe = queryClient
              ? await queryClient.fetchQuery(settingsModelsQuery<CloudByokProbeResponse>())
              : await api.get<CloudByokProbeResponse>("/settings/models");
            if (isStale()) return;
            if (probe?.local_byok_only !== false || probe?.has_cloud_byok === true) return;
            const synced = await syncLocalModelToCloudAccount(localLlm);
            if (isStale() || !synced) return;
            notifyCloudByokSynced(queryClient);
          } catch {
            /* Best-effort background sync: never surface a blocking error or retry loop */
          }
        })();
      }
    }

    const localAsr = vault.asr;
    if (localAsr && localAsr.api_key && isValidAsciiApiKey(localAsr.api_key)) {
      const marker = buildLegacyAsrSyncMarker(scope.key, localAsr);
      if (claimLegacyByokSyncMarker(marker)) {
        void (async () => {
          try {
            const probe = await api.get<CloudVoiceProbeResponse>("/settings/asr");
            if (isStale()) return;
            if (probe?.local_byok_only !== false || probe?.has_cloud_key === true) return;
            const synced = await syncLocalAsrToCloudAccount(localAsr);
            if (isStale() || !synced) return;
            try {
              if (!isStale()) saveLocalAsr(null);
            } catch {
              /* ignore if session changed */
            }
            if (!isStale()) notifyCloudByokSynced(queryClient);
          } catch {
            /* Best-effort background sync: never surface a blocking error or retry loop */
          }
        })();
      }
    }

    const localTts = vault.tts;
    if (localTts && localTts.api_key && isValidAsciiApiKey(localTts.api_key)) {
      const marker = buildLegacyTtsSyncMarker(scope.key, localTts);
      if (claimLegacyByokSyncMarker(marker)) {
        void (async () => {
          try {
            const probe = await api.get<CloudVoiceProbeResponse>("/settings/tts");
            if (isStale()) return;
            if (probe?.local_byok_only !== false || probe?.has_cloud_key === true) return;
            const synced = await syncLocalTtsToCloudAccount(localTts);
            if (isStale() || !synced) return;
            try {
              if (!isStale()) saveLocalTts(null);
            } catch {
              /* ignore if session changed */
            }
            if (!isStale()) notifyCloudByokSynced(queryClient);
          } catch {
            /* Best-effort background sync: never surface a blocking error or retry loop */
          }
        })();
      }
    }
  }, [enabled, workspace, vaultTick, queryClient]);
}
