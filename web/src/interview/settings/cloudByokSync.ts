import { useEffect, useState } from "react";
import { api } from "../../api/client";
import { invalidateModelState, useOptionalQueryClient } from "../../query/client";
import { settingsModelsQuery } from "../../query/keys";
import {
  currentLocalByokScope,
  readLocalByokVault,
  subscribeLocalByok,
  type LocalLlmConfig,
} from "./localByokVault";

interface CloudByokProbeResponse {
  local_byok_only?: boolean;
  has_cloud_byok?: boolean;
}

const attemptedSyncMarkers = new Set<string>();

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
    const localLlm = readLocalByokVault().llm;
    if (!localLlm || !localLlm.api_key || localLlm.verified === false) return;

    const marker = buildLegacyByokSyncMarker(scope.key, localLlm);
    if (!claimLegacyByokSyncMarker(marker)) return;

    // Intentionally NOT aborted by React StrictMode effect cleanup once claimed:
    // guarded by `scope.stale()` so workspace/account switches still cancel cleanly.
    void (async () => {
      try {
        const probe = queryClient
          ? await queryClient.fetchQuery(settingsModelsQuery<CloudByokProbeResponse>())
          : await api.get<CloudByokProbeResponse>("/settings/models");
        if (scope.stale()) return;
        if (probe?.local_byok_only !== false || probe?.has_cloud_byok === true) return;
        const synced = await syncLocalModelToCloudAccount(localLlm);
        if (scope.stale() || !synced) return;
        if (queryClient) {
          invalidateModelState(queryClient);
        }
        if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
          window.dispatchEvent(new Event("interview-context-changed"));
        }
      } catch {
        /* Best-effort background sync: never surface a blocking error or retry loop */
      }
    })();
  }, [enabled, workspace, vaultTick, queryClient]);
}
