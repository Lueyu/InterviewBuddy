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
  void client.invalidateQueries({ queryKey });
  if (client.getQueryState(queryKey)?.data !== undefined) {
    void client.refetchQueries({ queryKey, type: "inactive" });
  }
}

function invalidateWorkspaceContext(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  void client.invalidateQueries({ queryKey: queryKeys.settingsOverview() });
  void client.invalidateQueries({ queryKey: queryKeys.onboardingState() });
  void client.invalidateQueries({ queryKey: queryKeys.packsCatalog() });
  void client.invalidateQueries({ queryKey: queryKeys.packsList() });
  void client.invalidateQueries({ queryKey: queryKeys.settingsModels() });
  void client.invalidateQueries({ queryKey: queryKeys.chatHero() });
  refreshCachedKey(client, queryKeys.twinProfile());
  refreshCachedKey(client, queryKeys.librarySummary());
  refreshCachedKey(client, queryKeys.memoryList());
}

export function invalidatePackSelection(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  void client.invalidateQueries({ queryKey: queryKeys.packsCatalog() });
  void client.invalidateQueries({ queryKey: queryKeys.packsList() });
  void client.invalidateQueries({ queryKey: queryKeys.onboardingState() });
  void client.invalidateQueries({ queryKey: queryKeys.settingsOverview() });
  void client.invalidateQueries({ queryKey: queryKeys.chatHero() });
  refreshCachedKey(client, queryKeys.twinProfile());
  refreshCachedKey(client, queryKeys.librarySummary());
}

export function invalidateStudyHistory(
  client: QueryClient | null = activeQueryClient,
  sessionId?: number,
) {
  if (!client) return;
  void client.invalidateQueries({ queryKey: ["study", "sessions"] });
  void client.invalidateQueries({ queryKey: queryKeys.chatHero() });
  if (sessionId != null) {
    void client.invalidateQueries({ queryKey: queryKeys.chatSession(sessionId) });
  }
  refreshCachedKey(client, queryKeys.twinProfile());
  refreshCachedKey(client, queryKeys.librarySummary());
}

export function invalidateExamState(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  refreshCachedKey(client, queryKeys.examsList());
  refreshCachedKey(client, queryKeys.twinProfile());
  refreshCachedKey(client, queryKeys.librarySummary());
  void client.invalidateQueries({ queryKey: queryKeys.chatHero() });
  void client.invalidateQueries({ queryKey: ["resource", "/exams/history"] });
}

export function invalidateTwinAndLibrary(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  refreshCachedKey(client, queryKeys.twinProfile());
  refreshCachedKey(client, queryKeys.memoryList());
  refreshCachedKey(client, queryKeys.librarySummary());
  void client.invalidateQueries({ queryKey: queryKeys.chatHero() });
  void client.invalidateQueries({ queryKey: ["resource"] });
}

export function invalidateDeviceState(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  void client.invalidateQueries({ queryKey: queryKeys.devicesList() });
  void client.invalidateQueries({ queryKey: ["devices", "plugins"] });
}

export function invalidateModelState(client: QueryClient | null = activeQueryClient) {
  if (!client) return;
  void client.invalidateQueries({ queryKey: queryKeys.settingsModels() });
  void client.invalidateQueries({ queryKey: queryKeys.llmSharing() });
  void client.invalidateQueries({ queryKey: queryKeys.settingsOverview() });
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
    () => providedClient ?? createAppQueryClient(),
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

    window.addEventListener("interview-context-changed", onContextChanged);
    window.addEventListener("interview-pack-changed", onPackChanged);
    window.addEventListener("study-history-changed", onHistoryChanged);
    window.addEventListener(DEVICES_CHANGED_EVENT, onDevicesChanged);
    window.addEventListener("cp-chat-model-updated", onModelChanged);
    const unsubByok = subscribeLocalByok(onModelChanged);

    return () => {
      window.removeEventListener("interview-context-changed", onContextChanged);
      window.removeEventListener("interview-pack-changed", onPackChanged);
      window.removeEventListener("study-history-changed", onHistoryChanged);
      window.removeEventListener(DEVICES_CHANGED_EVENT, onDevicesChanged);
      window.removeEventListener("cp-chat-model-updated", onModelChanged);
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
