import { useSyncExternalStore } from "react";

/**
 * Tiny framework-decoupled external store for high-frequency SSE stream telemetry.
 * Isolates token-level updates to the single active streaming message bubble so
 * the parent ChatWorkspace and historical messages perform zero re-renders during streaming.
 */
export interface StreamLiveStore<T> {
  getSnapshot: () => T | undefined;
  publish: (next: T | undefined) => void;
  subscribe: (listener: () => void) => () => void;
}

export function createStreamLiveStore<T>(initial?: T): StreamLiveStore<T> {
  let current: T | undefined = initial;
  const listeners = new Set<() => void>();

  return {
    getSnapshot: () => current,
    publish: (next: T | undefined) => {
      if (Object.is(current, next)) return;
      current = next;
      for (const listener of listeners) {
        listener();
      }
    },
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}

const noopSubscribe = () => () => {};
const undefinedSnapshot = () => undefined;

export function useStreamLiveSnapshot<T>(store?: StreamLiveStore<T>): T | undefined {
  return useSyncExternalStore(
    store ? store.subscribe : noopSubscribe,
    store ? store.getSnapshot : undefinedSnapshot,
    store ? store.getSnapshot : undefinedSnapshot,
  );
}
