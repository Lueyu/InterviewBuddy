import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  api,
  normalizeError,
  readMessageStream,
  type MessagePart,
  type MessageStreamEvent,
  type ProcessMeta,
  type ProcessTimelineItem,
  type StructuredError,
} from "../../api/client";
import type { TeachingBlock } from "../teaching/teachingTypes";
import { getActiveQueryClient, useOptionalQueryClient } from "../../query/client";
import { chatSessionQuery, queryKeys } from "../../query/keys";
import {
  changeEvent,
  errorText,
  type Message,
  type MessageTrace,
  type MessageTraceStep,
  type Session,
  type WorkflowRun,
} from "./model";
import { createStreamLiveStore, type StreamLiveStore } from "./streamLiveStore";

export const sessionsPath = "/study/sessions";
export const sessionPath = (id: number) => sessionsPath + "/" + id;

export function notifyHistory() {
  window.dispatchEvent(new Event(changeEvent));
}

export const sessionActivityEvent = "study-session-activity";

export interface SessionActivityDetail {
  sessionId: number;
  generating: boolean;
  stage?: string | null;
}

export const sessionDeleteRequestEvent = "study-session-delete-request";
export const sessionDeletedEvent = "study-session-deleted";

export interface SessionDeleteRequestDetail {
  sessionId: number;
  title: string;
  working?: boolean;
}

const deletingSessionIds = new Set<number>();

export function markSessionDeleting(sessionId: number, active: boolean) {
  if (active) deletingSessionIds.add(sessionId);
  else deletingSessionIds.delete(sessionId);
}

export function isSessionDeleting(sessionId: number): boolean {
  return deletingSessionIds.has(sessionId);
}

export function requestSessionDelete(detail: SessionDeleteRequestDetail) {
  if (typeof window === "undefined" || typeof window.dispatchEvent !== "function") return;
  window.dispatchEvent(new CustomEvent<SessionDeleteRequestDetail>(sessionDeleteRequestEvent, { detail }));
}

export function notifySessionDeleted(sessionId: number) {
  if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
    window.dispatchEvent(new CustomEvent<{ sessionId: number }>(sessionDeletedEvent, { detail: { sessionId } }));
  }
  deletingSessionIds.delete(sessionId);
}

function notifySessionActivity(detail: SessionActivityDetail) {
  if (typeof window === "undefined" || typeof window.dispatchEvent !== "function") return;
  window.dispatchEvent(new CustomEvent<SessionActivityDetail>(sessionActivityEvent, { detail }));
}

const archiveEvent = "study-history-archived";

export function notifyArchived(client: ReturnType<typeof useOptionalQueryClient>) {
  // A previous workspace may finish archiving after an account switch.
  if (client !== getActiveQueryClient()) return;
  client?.removeQueries({ queryKey: ["study", "session"] });
  window.dispatchEvent(new Event(archiveEvent));
  notifyHistory();
}

export interface StreamTelemetry {
  id: number;
  attempt: number;
  content: string;
  error: string | null;
  errorDetail: StructuredError | null;
  model: string | null;
  stage: string | null;
  reasoning: string | null;
  startedAt: number;
  lastStage?: string;
  lastStageAt: number;
  totalMs: number;
  steps: MessageTraceStep[];
  toolSteps: Array<{
    tool: string;
    status: string;
    round?: number;
    elapsed_ms?: number | null;
    duration_ms?: number | null;
    args_summary?: string;
    result_summary?: string;
  }>;
  parts: MessagePart[];
  partsMeta: ProcessMeta | null;
  blocks: TeachingBlock[];
  processTimeline: ProcessTimelineItem[];
  processMeta: ProcessMeta | null;
  lastSeq: number;
}

interface CachedMessageTrace {
  attempt: number;
  model?: string | null;
  trace: MessageTrace;
  parts?: MessagePart[];
  partsMeta?: ProcessMeta | null;
  blocks?: TeachingBlock[];
  processTimeline?: ProcessTimelineItem[];
  processMeta?: ProcessMeta | null;
}

export function mergeStreamIntoMessage(
  message: Message,
  stream: StreamTelemetry | undefined,
): Message {
  if (
    message.status !== "generating" ||
    !stream ||
    stream.id !== message.id ||
    stream.attempt !== message.attempt
  ) {
    return message;
  }
  const mergedParts = stream.parts.length
    ? stream.parts
    : message.parts ?? message.trace?.parts;
  const mergedTimeline = stream.processTimeline.length
    ? stream.processTimeline
    : message.process_timeline ?? message.trace?.process_timeline;
  const mergedMeta =
    stream.partsMeta ??
    stream.processMeta ??
    message.parts_meta ??
    message.process_meta ??
    message.trace?.parts_meta ??
    message.trace?.process_meta ??
    null;
  const mergedTrace: MessageTrace = {
    ...(message.trace ?? {}),
    stage: stream.stage ?? message.trace?.stage,
    model: stream.model ?? message.trace?.model ?? message.model ?? undefined,
    reasoning: stream.reasoning ?? message.trace?.reasoning,
    totalMs: stream.totalMs,
    steps: stream.steps.length ? stream.steps : message.trace?.steps,
    live_tool_steps: stream.toolSteps.length
      ? stream.toolSteps
      : message.trace?.live_tool_steps,
    parts: mergedParts ?? undefined,
    parts_meta: mergedMeta,
    process_timeline: mergedTimeline ?? undefined,
    process_meta: mergedMeta,
  };
  return {
    ...message,
    content: stream.content,
    error: stream.error,
    error_detail: stream.errorDetail ?? message.error_detail,
    model: stream.model ?? message.model,
    blocks: stream.blocks,
    parts: mergedParts ?? null,
    parts_meta: mergedMeta,
    process_timeline: mergedTimeline ?? null,
    process_meta: mergedMeta,
    trace: mergedTrace,
  };
}

export function useConversation(sessionId?: number) {
  const queryClient = useOptionalQueryClient();
  const [session, setSession] = useState<Session | undefined>(() =>
    sessionId && queryClient
      ? queryClient.getQueryData<Session>(queryKeys.chatSession(sessionId))
      : undefined,
  );
  const [error, setError] = useState("");
  const [errorDetail, setErrorDetail] = useState<StructuredError | null>(null);
  const liveStreamStoreRef = useRef<StreamLiveStore<StreamTelemetry>>();
  if (!liveStreamStoreRef.current) {
    liveStreamStoreRef.current = createStreamLiveStore<StreamTelemetry>();
  }
  const liveStreamStore = liveStreamStoreRef.current;
  const sequence = useRef(0);
  const trackerRef = useRef<StreamTelemetry>();
  const completedTracesRef = useRef<Map<number, CachedMessageTrace>>(new Map());

  const refresh = useCallback(async (options?: { preferCache?: boolean }): Promise<Session | undefined> => {
    if (!sessionId || isSessionDeleting(sessionId)) return undefined;
    const version = ++sequence.current;
    try {
      const data =
        options?.preferCache && queryClient
          ? await queryClient.fetchQuery(chatSessionQuery(sessionId))
          : await api.get<Session>(sessionPath(sessionId));
      if (sequence.current === version) {
        if (queryClient && !options?.preferCache) {
          queryClient.setQueryData(queryKeys.chatSession(sessionId), data);
        }
        setSession(data);
        setError("");
        setErrorDetail(null);
        return data;
      }
      return undefined;
    } catch (err) {
      if (sequence.current === version) {
        setError(errorText(err));
        setErrorDetail(normalizeError(err));
      }
      throw err;
    }
  }, [sessionId, queryClient]);

  const invalidate = useCallback(() => {
    sequence.current++;
  }, []);

  function applyInterruption(id: number, attempt: number) {
    if (!sessionId) return;
    const partial = trackerRef.current;
    function stop(current: Session | undefined): Session | undefined {
      if (!current || current.id !== sessionId) return current;
      const item = current.messages.find(m => m.id === id && m.attempt === attempt);
      if (!item || item.role !== "assistant" || item.status !== "generating") return current;
      const content = partial?.id === id && partial.attempt === attempt && partial.content.startsWith(item.content)
        ? partial.content : item.content;
      return {
        ...current,
        messages: current.messages.map(m => m === item ? { ...m, status: "interrupted", content } : m),
      };
    }
    invalidate();
    setSession(stop);
    if (queryClient) {
      const queryKey = queryKeys.chatSession(sessionId);
      void queryClient.cancelQueries({ queryKey, exact: true }, { silent: true });
      queryClient.setQueryData<Session>(queryKey, stop);
    }
  }

  const applyWorkflow = useCallback(
    (workflow: WorkflowRun) => {
      invalidate();
      setSession((current) => {
        if (!current) return current;
        const next = {
          ...current,
          context: { ...current.context, interview_workflow: workflow },
        };
        if (queryClient && sessionId) {
          queryClient.setQueryData(queryKeys.chatSession(sessionId), next);
        }
        return next;
      });
    },
    [invalidate, queryClient, sessionId],
  );

  // Clean up active stream tracking & cached traces whenever sessionId changes
  useEffect(() => {
    trackerRef.current = undefined;
    completedTracesRef.current.clear();
    liveStreamStore.publish(undefined);
    if (sessionId && queryClient) {
      const cached = queryClient.getQueryData<Session>(queryKeys.chatSession(sessionId));
      if (cached) {
        setSession(cached);
        setError("");
        setErrorDetail(null);
      }
    }
    void refresh({ preferCache: true }).catch(() => {});
    return invalidate;
  }, [sessionId, queryClient, refresh, invalidate, liveStreamStore]);

  // Navigation can reopen a cached chat while the archive request is in flight.
  useLayoutEffect(() => {
    if (!sessionId || typeof window === "undefined") return;
    const onArchive = () => {
      trackerRef.current = undefined;
      completedTracesRef.current.clear();
      liveStreamStore.publish(undefined);
      setSession(undefined);
      void refresh().catch(() => {});
    };
    const onDeleted = (event: Event) => {
      const detail = (event as CustomEvent<{ sessionId?: number }>).detail;
      if (detail?.sessionId !== sessionId) return;
      invalidate();
      trackerRef.current = undefined;
      completedTracesRef.current.clear();
      liveStreamStore.publish(undefined);
      setSession(undefined);
      setError("");
      setErrorDetail(null);
    };
    window.addEventListener?.(archiveEvent, onArchive);
    window.addEventListener?.(sessionDeletedEvent, onDeleted);
    return () => {
      window.removeEventListener?.(archiveEvent, onArchive);
      window.removeEventListener?.(sessionDeletedEvent, onDeleted);
    };
  }, [sessionId, refresh, invalidate, liveStreamStore]);

  const activeSession = session && session.id === sessionId ? session : undefined;
  const generating = activeSession?.messages.find((message) => message.status === "generating");
  const messageId = generating?.id;
  const attempt = generating?.attempt;
  const lastReportedActivityRef = useRef<{ sessionId?: number; generating: boolean; stage: string | null }>({
    generating: false,
    stage: null,
  });

  const activeSessionId = activeSession?.id ?? null;

  // Clean up active stream tracking & sync sidebar working indicator only when the loaded session matches sessionId
  useEffect(() => {
    if (!messageId) {
      trackerRef.current = undefined;
      liveStreamStore.publish(undefined);
    }
    if (!sessionId || !activeSessionId) return;
    const nextGenerating = Boolean(messageId);
    const nextStage = generating?.trace?.stage ?? null;
    const prev = lastReportedActivityRef.current;
    const stateChanged =
      prev.sessionId !== sessionId || prev.generating !== nextGenerating || prev.stage !== nextStage;
    const generatingToggled =
      (prev.sessionId === sessionId && prev.generating !== nextGenerating) || nextGenerating;
    if (stateChanged) {
      lastReportedActivityRef.current = { sessionId, generating: nextGenerating, stage: nextStage };
      notifySessionActivity({
        sessionId,
        generating: nextGenerating,
        stage: nextStage,
      });
      if (generatingToggled) {
        notifyHistory();
      }
    }
  }, [sessionId, activeSessionId, messageId, generating?.trace?.stage, liveStreamStore]);

  useEffect(() => {
    if (!sessionId || !messageId) return;

    // Evict any prior attempt's cached trace when a retry starts generating
    const priorCached = completedTracesRef.current.get(messageId);
    if (priorCached && priorCached.attempt !== attempt) {
      completedTracesRef.current.delete(messageId);
    }

    const BACKOFF_MS = [2000, 4000, 8000, 10000] as const;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let terminalReceived = false;
    let backoffAttempt = 0;

    const clearPendingTimer = () => {
      if (timer !== undefined) {
        clearTimeout(timer);
        timer = undefined;
      }
    };

    const isStillGenerating = (latest: Session | undefined): boolean => {
      if (!latest) return true;
      const matched = latest.messages.find((message) => message.id === messageId);
      if (!matched) return false;
      return matched.status === "generating" && matched.attempt === attempt;
    };

    const pollDisconnected = async () => {
      if (controller.signal.aborted || terminalReceived || isSessionDeleting(sessionId)) return;
      let latest: Session | undefined;
      try {
        latest = await refresh();
      } catch {
        latest = undefined;
      }
      if (controller.signal.aborted || terminalReceived || isSessionDeleting(sessionId)) return;
      if (!isStillGenerating(latest)) return;
      const delayMs = BACKOFF_MS[Math.min(backoffAttempt, BACKOFF_MS.length - 1)];
      backoffAttempt += 1;
      clearPendingTimer();
      timer = setTimeout(() => {
        timer = undefined;
        void pollDisconnected();
      }, delayMs);
    };

    const reconcileAfterStream = async () => {
      if (controller.signal.aborted || isSessionDeleting(sessionId)) return;
      if (terminalReceived) {
        // Stream delivered a terminal non-generating event: reconcile persisted state once and stop.
        await refresh().catch(() => {});
        return;
      }
      await pollDisconnected();
    };

    const recordEvent = (event: MessageStreamEvent) => {
      if (controller.signal.aborted || isSessionDeleting(sessionId) || event.id !== messageId || event.attempt !== attempt) return;
      const now = Date.now();
      const prev =
        trackerRef.current &&
        trackerRef.current.id === messageId &&
        trackerRef.current.attempt === attempt
          ? trackerRef.current
          : undefined;
      const startedAt = prev?.startedAt ?? now;
      const steps: MessageTraceStep[] = prev ? prev.steps.map((step) => ({ ...step })) : [];
      let lastStage = prev?.lastStage;
      let lastStageAt = prev?.lastStageAt ?? now;
      const nextStage = event.stage?.trim() || null;

      if (nextStage && nextStage !== lastStage) {
        if (steps.length > 0) {
          steps[steps.length - 1] = {
            ...steps[steps.length - 1],
            durationMs: Math.max(0, now - lastStageAt),
          };
        }
        steps.push({ label: nextStage, stage: nextStage, durationMs: 0 });
        lastStage = nextStage;
        lastStageAt = now;
      } else if (steps.length > 0) {
        steps[steps.length - 1] = {
          ...steps[steps.length - 1],
          durationMs: Math.max(0, now - lastStageAt),
        };
      }

      const totalMs = Math.max(0, now - startedAt);
      const nextModel = event.model ?? prev?.model ?? null;
      const nextReasoning = event.reasoning ?? prev?.reasoning ?? null;
      const nextToolSteps = event.tool_steps
        ? event.tool_steps.map((st) => ({
            ...st,
            duration_ms: st.duration_ms ?? st.elapsed_ms ?? undefined,
          }))
        : prev?.toolSteps ?? [];
      const isAuthoritativeSnapshot = event.type === "snapshot" || event.type === "done";
      const nextParts =
        Array.isArray(event.parts) && (event.parts.length > 0 || isAuthoritativeSnapshot)
          ? event.parts
          : prev?.parts ?? [];
      const nextBlocks = Array.isArray(event.blocks)
        ? event.blocks
        : isAuthoritativeSnapshot
          ? []
          : prev?.blocks ?? [];
      const nextPartsMeta = event.parts_meta ?? event.process_meta ?? (isAuthoritativeSnapshot && nextParts.length === 0 ? null : prev?.partsMeta ?? null);
      const nextProcessTimeline = Array.isArray(event.process_timeline)
        ? event.process_timeline
        : isAuthoritativeSnapshot && nextParts.length === 0
          ? []
          : prev?.processTimeline ?? [];
      const nextProcessMeta = nextPartsMeta ?? prev?.processMeta ?? null;
      const nextSeq = typeof event.seq === "number" && event.seq > 0 ? event.seq : prev?.lastSeq ?? 0;
      const nextAttempt = attempt ?? 1;
      const nextSnapshot: StreamTelemetry = {
        id: messageId,
        attempt: nextAttempt,
        content: event.content,
        error: event.error,
        errorDetail: event.error_detail ?? null,
        model: nextModel,
        stage: nextStage ?? prev?.stage ?? null,
        reasoning: nextReasoning,
        startedAt,
        lastStage,
        lastStageAt,
        totalMs,
        steps,
        toolSteps: nextToolSteps,
        parts: nextParts,
        partsMeta: nextPartsMeta,
        blocks: nextBlocks,
        processTimeline: nextProcessTimeline,
        processMeta: nextProcessMeta,
        lastSeq: nextSeq,
      };
      trackerRef.current = nextSnapshot;

      if (event.memory_events?.length && typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }
      if (event.client_effects?.length && typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(
          new CustomEvent("cp-chat-live-client-effects", {
            detail: {
              sessionId,
              messageId,
              attempt: nextAttempt,
              effects: event.client_effects,
            },
          }),
        );
      }

      if (event.status === "generating") {
        const prevAct = lastReportedActivityRef.current;
        if (
          prevAct.sessionId !== sessionId ||
          !prevAct.generating ||
          prevAct.stage !== nextSnapshot.stage
        ) {
          lastReportedActivityRef.current = {
            sessionId,
            generating: true,
            stage: nextSnapshot.stage,
          };
          notifySessionActivity({
            sessionId,
            generating: true,
            stage: nextSnapshot.stage,
          });
        }
      } else {
        terminalReceived = true;
        clearPendingTimer();
        lastReportedActivityRef.current = { sessionId, generating: false, stage: null };
        notifySessionActivity({ sessionId, generating: false, stage: null });
        notifyHistory();
        completedTracesRef.current.set(messageId, {
          attempt: nextAttempt,
          model: nextModel,
          parts: nextParts.length ? nextParts : undefined,
          partsMeta: nextPartsMeta,
          blocks: nextBlocks,
          processTimeline: nextProcessTimeline.length ? nextProcessTimeline : undefined,
          processMeta: nextProcessMeta,
          trace: {
            stage: nextSnapshot.stage ?? undefined,
            model: nextModel ?? undefined,
            reasoning: nextReasoning ?? undefined,
            totalMs,
            steps,
            parts: nextParts.length ? nextParts : undefined,
            parts_meta: nextPartsMeta ?? undefined,
            process_timeline: nextProcessTimeline.length ? nextProcessTimeline : undefined,
            process_meta: nextProcessMeta ?? undefined,
          },
        });
        if (completedTracesRef.current.size > 20) {
          const oldest = completedTracesRef.current.keys().next().value;
          if (oldest !== undefined) completedTracesRef.current.delete(oldest);
        }
      }

      liveStreamStore.publish(nextSnapshot);
    };

    const onDeletedAbort = (event: Event) => {
      const detail = (event as CustomEvent<{ sessionId?: number }>).detail;
      if (detail?.sessionId !== sessionId) return;
      controller.abort();
      clearPendingTimer();
    };
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener(sessionDeletedEvent, onDeletedAbort);
    }

    const prevTracker =
      trackerRef.current &&
      trackerRef.current.id === messageId &&
      trackerRef.current.attempt === attempt &&
      trackerRef.current.lastSeq > 0
        ? trackerRef.current
        : undefined;

    void readMessageStream(
      sessionPath(sessionId) + "/messages/" + messageId + "/stream",
      controller.signal,
      recordEvent,
      prevTracker
        ? {
            lastEventId: prevTracker.lastSeq,
            initialState: {
              id: messageId,
              attempt: attempt ?? 1,
              status: "generating",
              stage: prevTracker.stage,
              model: prevTracker.model,
              content: prevTracker.content,
              error: prevTracker.error,
              error_detail: prevTracker.errorDetail,
              reasoning: prevTracker.reasoning,
              parts: prevTracker.parts,
              parts_meta: prevTracker.partsMeta,
              blocks: prevTracker.blocks,
              seq: prevTracker.lastSeq,
            },
          }
        : undefined,
    ).then(reconcileAfterStream, reconcileAfterStream);

    return () => {
      if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
        window.removeEventListener(sessionDeletedEvent, onDeletedAbort);
      }
      controller.abort();
      clearPendingTimer();
    };
  }, [sessionId, messageId, attempt, refresh, liveStreamStore]);

  const messages = useMemo(
    () =>
      session?.messages.map((message) => {
        const cached = completedTracesRef.current.get(message.id);
        if (
          cached &&
          message.role === "assistant" &&
          message.status !== "generating" &&
          cached.attempt === message.attempt
        ) {
          const persistedParts = message.parts?.length
            ? message.parts
            : cached.parts ?? null;
          const persistedBlocks = Array.isArray(message.blocks)
            ? message.blocks
            : cached.blocks;
          const persistedTimeline = message.process_timeline?.length
            ? message.process_timeline
            : cached.processTimeline ?? null;
          const persistedMeta =
            message.parts_meta ?? message.process_meta ?? cached.partsMeta ?? cached.processMeta ?? null;
          return {
            ...message,
            model: message.model ?? cached.model,
            blocks: persistedBlocks,
            parts: persistedParts,
            parts_meta: persistedMeta,
            process_timeline: persistedTimeline,
            process_meta: persistedMeta,
            trace: message.trace
              ? {
                  ...cached.trace,
                  ...message.trace,
                  steps: message.trace.steps?.length ? message.trace.steps : cached.trace.steps,
                  spans: message.trace.spans?.length ? message.trace.spans : cached.trace.spans,
                }
              : cached.trace,
          };
        }

        return message;
      }) ?? [],
    [session?.messages],
  );

  return {
    session,
    generating,
    messages,
    liveStreamStore,
    error,
    errorDetail,
    refresh,
    applyWorkflow,
    applyInterruption,
  };
}
