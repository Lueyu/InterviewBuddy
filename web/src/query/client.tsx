import {
  notifyManager,
  QueryClient,
  QueryClientContext,
  QueryClientProvider,
  useQuery,
  type DefaultError,
  type QueryKey,
  type UseQueryOptions,
  type UseQueryResult,
} from "@tanstack/react-query";
import { useContext, useEffect, useMemo, useRef, type ReactNode } from "react";
import { DEVICES_CHANGED_EVENT } from "../api/devices";
import { subscribeLocalByok } from "../interview/settings/localByokVault";
import { queryKeys, STALE_TIMES } from "./keys";

// Flush observer updates on microtask rather than setTimeout(0) for zero-lag paints & deterministic tests.
notifyManager.setScheduler((cb) => {
  queueMicrotask(cb);
});

let activeQueryClient: QueryClient | null = null;

export function getActiveQueryClient(): QueryClient | null {
  return activeQueryClient;
}

const IS_NODE_RUNTIME =
  typeof globalThis !== "undefined" &&
  Boolean((globalThis as { process?: { versions?: { node?: string } } }).process?.versions?.node);

export function createAppQueryClient(options?: {
  staleTime?: number;
  gcTime?: number;
  scopeKey?: string;
}): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: options?.staleTime ?? STALE_TIMES.view,
        gcTime: options?.gcTime ?? (IS_NODE_RUNTIME ? Infinity : 10 * 60_000),
        retry: false,
        refetchOnWindowFocus: false,
        refetchOnReconnect: true,
      },
      mutations: {
        retry: false,
      },
    },
  });
}

function refreshCachedKey(client: QueryClient, queryKey: readonly unknown[]) {
  void client.invalidateQueries({ queryKey }, { cancelRefetch: false });
  if (client.getQueryState(queryKey)?.data !== undefined) {
    void client.refetchQueries({ queryKey, type: "inactive" }, { cancelRefetch: false });
  }
}

function invalidateKey(client: QueryClient, queryKey: readonly unknown[]) {
  void client.invalidateQueries({ queryKey }, { cancelRefetch: false });
}

function invalidateWorkspaceContext(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  invalidateKey(client, queryKeys.resource("/learning/daily-plan"));
  invalidateKey(client, queryKeys.settingsOverview());
  invalidateKey(client, queryKeys.settingsAgentMd());
  invalidateKey(client, queryKeys.settingsAuthoredSkills());
  invalidateKey(client, queryKeys.settingsWebSearch());
  invalidateKey(client, queryKeys.onboardingState());
  invalidateKey(client, queryKeys.packsList());
  invalidateKey(client, queryKeys.settingsModels());
  invalidateKey(client, queryKeys.chatHero());
  refreshCachedKey(client, queryKeys.twinProfile());
  refreshCachedKey(client, queryKeys.librarySummary());
  refreshCachedKey(client, queryKeys.memoryList());
}

function invalidatePackSelection(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  invalidateKey(client, queryKeys.packsList());
  invalidateKey(client, queryKeys.onboardingState());
  invalidateKey(client, queryKeys.settingsOverview());
  invalidateKey(client, queryKeys.chatHero());
  refreshCachedKey(client, queryKeys.twinProfile());
  refreshCachedKey(client, queryKeys.librarySummary());
}

function invalidateStudyHistory(
  client: QueryClient | null = activeQueryClient,
  sessionId?: number,
) {
  if (!client) return;
  invalidateKey(client, ["study", "sessions"]);
  invalidateKey(client, queryKeys.chatHero());
  if (sessionId != null) {
    invalidateKey(client, queryKeys.chatSession(sessionId));
  }
  refreshCachedKey(client, queryKeys.twinProfile());
  refreshCachedKey(client, queryKeys.librarySummary());
}

export function invalidateExamState(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  invalidateKey(client, queryKeys.resource("/learning/daily-plan"));
  refreshCachedKey(client, queryKeys.examsList());
  refreshCachedKey(client, queryKeys.twinProfile());
  refreshCachedKey(client, queryKeys.librarySummary());
  invalidateKey(client, queryKeys.chatHero());
  invalidateKey(client, ["resource", "/exams/history"]);
}

export function invalidateTwinAndLibrary(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  refreshCachedKey(client, queryKeys.twinProfile());
  refreshCachedKey(client, queryKeys.memoryList());
  refreshCachedKey(client, queryKeys.librarySummary());
  invalidateKey(client, queryKeys.interviewSets());
  invalidateKey(client, queryKeys.chatHero());
  invalidateKey(client, ["resource"]);
}

export function invalidateLibraryResource(
  client: QueryClient | null = activeQueryClient,
  path?: string | null,
) {
  if (!client) return;
  refreshCachedKey(client, queryKeys.librarySummary());
  if (!path) return;
  if (path.startsWith("/memory") || path.startsWith("/projects")) {
    refreshCachedKey(client, queryKeys.twinProfile());
    invalidateKey(client, queryKeys.chatHero());
  } else if (path.startsWith("/bank") || path.startsWith("/study/notes") || path.startsWith("/podcasts")) {
    invalidateKey(client, queryKeys.interviewSets());
    invalidateKey(client, queryKeys.chatHero());
  } else if (path.startsWith("/exams")) {
    refreshCachedKey(client, queryKeys.examsList());
    refreshCachedKey(client, queryKeys.twinProfile());
  }
}

export function invalidateDeviceState(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  invalidateKey(client, queryKeys.devicesList());
  invalidateKey(client, ["devices", "plugins"]);
}

export function invalidateModelState(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  invalidateKey(client, queryKeys.settingsModels());
  invalidateKey(client, queryKeys.llmSharing());
  invalidateKey(client, queryKeys.settingsOverview());
  refreshCachedKey(client, queryKeys.librarySummary());
}

export function AppQueryProvider({
  scopeKey,
  client: providedClient,
  children,
}: {
  scopeKey: string;
  client?: QueryClient;
  children: ReactNode;
}) {
  const client = useMemo(
    () => providedClient ?? createAppQueryClient({ scopeKey }),
    [providedClient, scopeKey],
  );

  useEffect(() => {
    activeQueryClient = client;
    return () => {
      if (activeQueryClient === client) {
        activeQueryClient = null;
      }
      if (!providedClient) {
        void client.cancelQueries();
        client.clear();
      }
    };
  }, [client, providedClient]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    const onContextChanged = () => invalidateWorkspaceContext(client);
    const onPackChanged = () => invalidatePackSelection(client);
    const onHistoryChanged = () => invalidateStudyHistory(client);
    const onDevicesChanged = () => invalidateDeviceState(client);
    const onModelChanged = () => invalidateModelState(client);
    const onImportFinished = () => invalidateTwinAndLibrary(client);

    window.addEventListener("interview-context-changed", onContextChanged);
    window.addEventListener("interview-pack-changed", onPackChanged);
    window.addEventListener("study-history-changed", onHistoryChanged);
    window.addEventListener(DEVICES_CHANGED_EVENT, onDevicesChanged);
    window.addEventListener("cp-chat-model-updated", onModelChanged);
    window.addEventListener("cp-import-finished", onImportFinished);
    const unsubByok = subscribeLocalByok(onModelChanged);

    return () => {
      window.removeEventListener("interview-context-changed", onContextChanged);
      window.removeEventListener("interview-pack-changed", onPackChanged);
      window.removeEventListener("study-history-changed", onHistoryChanged);
      window.removeEventListener(DEVICES_CHANGED_EVENT, onDevicesChanged);
      window.removeEventListener("cp-chat-model-updated", onModelChanged);
      window.removeEventListener("cp-import-finished", onImportFinished);
      unsubByok();
    };
  }, [client]);

  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

/** Returns the active QueryClient from React context, or null in standalone unit tests without a provider. */
export function useOptionalQueryClient(): QueryClient | null {
  return useContext(QueryClientContext) ?? null;
}

/**
 * Wrapper around TanStack Query's useQuery that automatically falls back to an isolated
 * zero-cache ephemeral QueryClient when a component is mounted standalone in unit tests
 * outside AppQueryProvider.
 */
export function useAppQuery<
  TQueryFnData = unknown,
  TError = DefaultError,
  TData = TQueryFnData,
  TQueryKey extends QueryKey = QueryKey,
>(options: UseQueryOptions<TQueryFnData, TError, TData, TQueryKey>): UseQueryResult<TData, TError> {
  const ctxClient = useContext(QueryClientContext);
  const fallbackRef = useRef<QueryClient | null>(null);
  if (!ctxClient && !fallbackRef.current) {
    fallbackRef.current = createAppQueryClient({ staleTime: 0, gcTime: 0 });
  }
  const client = ctxClient ?? fallbackRef.current!;
  return useQuery(options, client);
}
