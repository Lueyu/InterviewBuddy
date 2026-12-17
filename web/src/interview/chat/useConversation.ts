import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  api,
  normalizeError,
  readMessageStream,
  type MessageStreamEvent,
  type StructuredError,
} from "../../api/client";
import { getActiveQueryClient, useOptionalQueryClient } from "../../query/client";
import { chatSessionQuery, queryKeys } from "../../query/keys";
import {
  changeEvent,
  errorText,
  type MessageTrace,
  type MessageTraceStep,
  type Session,
  type WorkflowRun,
} from "./model";

export const sessionsPath = "/study/sessions";
export const sessionPath = (id: number) => sessionsPath + "/" + id;

export function notifyHistory() {
  window.dispatchEvent(new Event(changeEvent));
}

const archiveEvent = "study-history-archived";

export function notifyArchived(client: ReturnType<typeof useOptionalQueryClient>) {
  // A previous workspace may finish archiving after an account switch.
  if (client !== getActiveQueryClient()) return;
  client?.removeQueries({ queryKey: ["study", "session"] });
  window.dispatchEvent(new Event(archiveEvent));
  notifyHistory();
}

interface StreamTelemetry {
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
  toolSteps: Array<{ tool: string; status: string; duration_ms?: number }>;
}

interface CachedMessageTrace {
  attempt: number;
  model?: string | null;
  trace: MessageTrace;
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
  const [stream, setStream] = useState<StreamTelemetry>();
  const sequence = useRef(0);
  const trackerRef = useRef<StreamTelemetry>();
  const completedTracesRef = useRef<Map<number, CachedMessageTrace>>(new Map());

  const refresh = useCallback(async (options?: { preferCache?: boolean }): Promise<Session | undefined> => {
    if (!sessionId) return undefined;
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
    setStream(undefined);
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
  }, [sessionId, queryClient, refresh, invalidate]);

  // Navigation can reopen a cached chat while the archive request is in flight.
  useLayoutEffect(() => {
    if (!sessionId || typeof window === "undefined") return;
    const onArchive = () => {
      trackerRef.current = undefined;
      completedTracesRef.current.clear();
      setStream(undefined);
      setSession(undefined);
      void refresh().catch(() => {});
    };
    window.addEventListener?.(archiveEvent, onArchive);
    return () => window.removeEventListener?.(archiveEvent, onArchive);
  }, [sessionId, refresh]);

  const generating = session?.messages.find((message) => message.status === "generating");
  const messageId = generating?.id;
  const attempt = generating?.attempt;

  // Clean up active stream tracking when generation finishes
  useEffect(() => {
    if (!messageId) {
      trackerRef.current = undefined;
      setStream(undefined);
    }
  }, [messageId]);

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
      if (controller.signal.aborted || terminalReceived) return;
      let latest: Session | undefined;
      try {
        latest = await refresh();
      } catch {
        latest = undefined;
      }
      if (controller.signal.aborted || terminalReceived) return;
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
      if (controller.signal.aborted) return;
      if (terminalReceived) {
        // Stream delivered a terminal non-generating event: reconcile persisted state once and stop.
        await refresh().catch(() => {});
        return;
      }
      await pollDisconnected();
    };

    const recordEvent = (event: MessageStreamEvent) => {
      if (controller.signal.aborted || event.id !== messageId || event.attempt !== attempt) return;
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
      const nextToolSteps = event.tool_steps ?? prev?.toolSteps ?? [];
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
      };
      trackerRef.current = nextSnapshot;

      if (event.memory_events?.length && typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }

      if (event.status !== "generating") {
        terminalReceived = true;
        clearPendingTimer();
        completedTracesRef.current.set(messageId, {
          attempt: nextAttempt,
          model: nextModel,
          trace: {
            stage: nextSnapshot.stage ?? undefined,
            model: nextModel ?? undefined,
            reasoning: nextReasoning ?? undefined,
            totalMs,
            steps,
          },
        });
        if (completedTracesRef.current.size > 20) {
          const oldest = completedTracesRef.current.keys().next().value;
          if (oldest !== undefined) completedTracesRef.current.delete(oldest);
        }
      }

      setStream(nextSnapshot);
    };

    void readMessageStream(
      sessionPath(sessionId) + "/messages/" + messageId + "/stream",
      controller.signal,
      recordEvent,
    ).then(reconcileAfterStream, reconcileAfterStream);

    return () => {
      controller.abort();
      clearPendingTimer();
    };
  }, [sessionId, messageId, attempt, refresh]);

  const messages =
    session?.messages.map((message) => {
      if (
        message.status === "generating" &&
        stream?.id === message.id &&
        stream.attempt === message.attempt
      ) {
        const mergedTrace: MessageTrace = {
          ...(message.trace ?? {}),
          stage: stream.stage ?? message.trace?.stage,
          model: stream.model ?? message.trace?.model ?? message.model ?? undefined,
          reasoning: stream.reasoning ?? message.trace?.reasoning,
          totalMs: stream.totalMs,
          steps: stream.steps.length ? stream.steps : message.trace?.steps,
          live_tool_steps: stream.toolSteps.length ? stream.toolSteps : message.trace?.live_tool_steps,
        };
        return {
          ...message,
          content: stream.content,
          error: stream.error,
          error_detail: stream.errorDetail ?? message.error_detail,
          model: stream.model ?? message.model,
          trace: mergedTrace,
        };
      }

      const cached = completedTracesRef.current.get(message.id);
      if (
        cached &&
        message.role === "assistant" &&
        message.status !== "generating" &&
        cached.attempt === message.attempt
      ) {
        return {
          ...message,
          model: message.model ?? cached.model,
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
    }) ?? [];

  return { session, generating, messages, error, errorDetail, refresh, applyWorkflow, applyInterruption };
}
