import type { FetchQueryOptions, QueryClient, QueryKey } from "@tanstack/react-query";
import { getActiveQueryClient } from "./client";
import {
  chatHeroQuery,
  chatSessionQuery,
  devicePluginsQuery,
  devicesListQuery,
  examsListQuery,
  interviewSetsQuery,
  librarySummaryQuery,
  memoryListQuery,
  onboardingStateQuery,
  packsCatalogQuery,
  packsListQuery,
  queryKeys,
  resourceQuery,
  settingsModelsQuery,
  settingsOverviewQuery,
  storageQuotaQuery,
  twinProfileQuery,
} from "./keys";
import type { DevicesListResponse } from "../api/devices";

// Single source of truth for lazy route chunks (shared with InterviewWorkspace.tsx)
export const loadLibraryChunk = () => import("../interview/library/Library");
export const loadTwinProfileChunk = () => import("../interview/settings/TwinProfile");
export const loadPluginsChunk = () => import("../interview/settings/PluginsAndEdgeCenter");
export const loadDevTelemetryChunk = () => import("../interview/dev/DevTelemetryPage");

const preloadedChunks = new Set<string>();

function preloadOnce(name: string, loader: () => Promise<unknown>) {
  if (preloadedChunks.has(name)) return;
  preloadedChunks.add(name);
  void loader().catch(() => {
    preloadedChunks.delete(name);
  });
}

function safePrefetch<TQueryFnData, TError, TData, TQueryKey extends QueryKey>(
  client: QueryClient,
  opts: FetchQueryOptions<TQueryFnData, TError, TData, TQueryKey>,
) {
  void client.prefetchQuery(opts).catch(() => {});
}

export interface PrefetchRouteOptions {
  client?: QueryClient | null;
  isOwner?: boolean;
}

/**
 * Prefetch both JS chunk and core read queries for a target route on hover / focus / touchStart.
 * Never probes privileged endpoints (/ops/*, /dev/telemetry) for non-owner accounts.
 */
export function prefetchRoute(to: string, options?: PrefetchRouteOptions): void {
  const client = options?.client ?? getActiveQueryClient();
  if (!client) return;

  const clean = (to || "").split(/[?#]/)[0];

  if (clean === "/chat") {
    safePrefetch(client, chatHeroQuery());
    safePrefetch(client, settingsModelsQuery());
    safePrefetch(client, packsListQuery());
    safePrefetch(client, onboardingStateQuery());
    return;
  }

  const chatMatch = /^\/chat\/(\d+)$/.exec(clean);
  if (chatMatch) {
    const sid = Number(chatMatch[1]);
    if (Number.isInteger(sid) && sid > 0) {
      safePrefetch(client, chatSessionQuery(sid));
      safePrefetch(client, settingsModelsQuery());
    }
    return;
  }

  if (clean === "/exam" || clean.startsWith("/exam/")) {
    safePrefetch(client, examsListQuery());
    safePrefetch(client, interviewSetsQuery());
    return;
  }

  if (clean === "/twin" || clean.startsWith("/twin/")) {
    preloadOnce("twin", loadTwinProfileChunk);
    safePrefetch(client, twinProfileQuery());
    safePrefetch(client, memoryListQuery());
    return;
  }

  if (clean === "/library" || clean.startsWith("/library/")) {
    preloadOnce("library", loadLibraryChunk);
    safePrefetch(client, librarySummaryQuery());
    if (clean === "/library/memory") {
      safePrefetch(client, resourceQuery("/memory"));
    } else if (clean === "/library/projects") {
      safePrefetch(client, resourceQuery("/projects"));
    } else if (clean === "/library/materials") {
      safePrefetch(client, resourceQuery("/study/notes"));
    } else if (clean === "/library/history") {
      safePrefetch(client, resourceQuery("/exams/history"));
    }
    return;
  }

  if (clean === "/plugins" || clean.startsWith("/plugins/")) {
    preloadOnce("plugins", loadPluginsChunk);
    safePrefetch(client, devicesListQuery());
    const cachedDevices = client.getQueryData<DevicesListResponse>(queryKeys.devicesList());
    const firstDeviceId = cachedDevices?.items?.[0]?.id;
    if (typeof firstDeviceId === "number" && firstDeviceId > 0) {
      safePrefetch(client, devicePluginsQuery(firstDeviceId));
    }
    return;
  }

  if (clean === "/settings") {
    safePrefetch(client, settingsOverviewQuery());
    safePrefetch(client, settingsModelsQuery());
    safePrefetch(client, storageQuotaQuery());
    return;
  }

  if (clean === "/dev/telemetry" && options?.isOwner) {
    preloadOnce("dev-telemetry", loadDevTelemetryChunk);
  }
}

/**
 * Staggered idle warmup after authenticated workspace shell paints.
 * Wave 1 (idle): preload primary lazy chunks (zero backend load).
 * Wave 2 (+450ms): prefetch core read summaries so even zero-hover clicks are instant.
 * Strictly skips when no AppQueryProvider is mounted (safe for standalone unit tests).
 */
export function scheduleWorkspaceWarmup(options?: PrefetchRouteOptions): () => void {
  const client = options?.client ?? getActiveQueryClient();
  if (!client || typeof window === "undefined") {
    return () => {};
  }

  let cancelled = false;
  let idleHandle: number | null = null;
  let wave2Timer: ReturnType<typeof setTimeout> | null = null;

  const runWarmup = () => {
    if (cancelled) return;
    // Wave 1: static JS chunks only (served from CDN/nginx, zero API load)
    preloadOnce("twin", loadTwinProfileChunk);
    preloadOnce("library", loadLibraryChunk);
    preloadOnce("plugins", loadPluginsChunk);

    // Wave 2: lightweight aggregated read summaries for instant cold clicks
    wave2Timer = setTimeout(() => {
      if (cancelled) return;
      safePrefetch(client, packsCatalogQuery());
      safePrefetch(client, onboardingStateQuery());
      safePrefetch(client, settingsModelsQuery());
      safePrefetch(client, twinProfileQuery());
      safePrefetch(client, librarySummaryQuery());
      safePrefetch(client, examsListQuery());
    }, 450);
  };

  const ric = (window as unknown as { requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number })
    .requestIdleCallback;
  const cic = (window as unknown as { cancelIdleCallback?: (id: number) => void }).cancelIdleCallback;

  if (typeof ric === "function") {
    idleHandle = ric(runWarmup, { timeout: 1200 });
  } else {
    wave2Timer = setTimeout(runWarmup, 350);
  }

  return () => {
    cancelled = true;
    if (idleHandle !== null && typeof cic === "function") {
      cic(idleHandle);
    }
    if (wave2Timer !== null) {
      clearTimeout(wave2Timer);
    }
  };
}
