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
export const loadTwinProfileChunk = () =>
  import("../interview/settings/TwinProfile").then((m) => ({ default: m.TwinProfile }));
export const loadPluginsChunk = () =>
  import("../interview/settings/PluginsAndEdgeCenter").then((m) => ({
    default: m.PluginsAndEdgeCenter,
  }));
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
  canRepoScan?: boolean;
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
      safePrefetch(client, memoryListQuery());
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
    if (options?.canRepoScan !== false) {
      safePrefetch(client, devicesListQuery());
      const cachedDevices = client.getQueryData<DevicesListResponse>(queryKeys.devicesList());
      const firstDeviceId = cachedDevices?.items?.[0]?.id;
      if (typeof firstDeviceId === "number" && firstDeviceId > 0) {
        safePrefetch(client, devicePluginsQuery(firstDeviceId));
      }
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

  let pending = true;
  let idleHandle: number | null = null;
  let wave2Timer: ReturnType<typeof setTimeout> | null = null;
  const host = window;

  // A refresh can start before React unmounts. Only guard pending speculative work.
  const release = () => {
    if (!pending) return;
    pending = false;
    host.removeEventListener?.("beforeunload", release);
    host.removeEventListener?.("pagehide", release);
    if (idleHandle !== null) host.cancelIdleCallback?.(idleHandle);
    if (wave2Timer !== null) clearTimeout(wave2Timer);
  };
  host.addEventListener?.("beforeunload", release);
  host.addEventListener?.("pagehide", release);

  const runWarmup = () => {
    if (!pending) return;
    idleHandle = null;
    // Wave 1: static JS chunks only (served from CDN/nginx, zero API load)
    preloadOnce("twin", loadTwinProfileChunk);
    preloadOnce("library", loadLibraryChunk);
    preloadOnce("plugins", loadPluginsChunk);

    // Wave 2: lightweight aggregated read summaries for instant cold clicks
    wave2Timer = setTimeout(() => {
      if (!pending) return;
      wave2Timer = null;
      release();
      safePrefetch(client, packsListQuery());
      safePrefetch(client, onboardingStateQuery());
      safePrefetch(client, settingsModelsQuery());
      safePrefetch(client, twinProfileQuery());
      safePrefetch(client, librarySummaryQuery());
      safePrefetch(client, examsListQuery());
    }, 450);
  };

  if (typeof host.requestIdleCallback === "function") {
    idleHandle = host.requestIdleCallback(runWarmup, { timeout: 1200 });
  } else {
    wave2Timer = setTimeout(runWarmup, 350);
  }

  return release;
}
