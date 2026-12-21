import { useCallback, useEffect, useRef, useState } from "react";
import type { NavigateFunction, SetURLSearchParams } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import { setLastActiveTraceId } from "../../api/feedback";
import { setLocale } from "../../i18n";
import type { ThemePreference } from "../appearance";
import { setTactileSoundEnabled } from "../kit/tactileFeedback";
import { applyClientEffects, completedLiveReply, type LiveTurn } from "./clientEffects";
import { positiveId, type ClientEffect, type InterviewerPressure, type Message } from "./model";

export interface RetestTaskMeta {
  id: number;
  title?: string;
  due_date?: string | null;
  status?: string;
}

interface UseRetestAndClientEffectsOptions {
  params: URLSearchParams;
  setParams: SetURLSearchParams;
  navigate: NavigateFunction;
  sessionId?: number;
  messages: Message[];
  liveTurn: { current: LiveTurn | undefined };
  english: boolean;
  setThemePreference?: (pref: ThemePreference) => void;
  updatePressure: (mode: InterviewerPressure) => void;
  updateInterruptEnabled: (enabled: boolean) => void;
  switchWorkspace?: (slug: string) => void | Promise<void>;
  refreshSession?: () => void | Promise<void>;
  refresh: () => Promise<unknown>;
}

export function useRetestAndClientEffects({
  params,
  setParams,
  navigate,
  sessionId,
  messages,
  liveTurn,
  english,
  setThemePreference,
  updatePressure,
  updateInterruptEnabled,
  switchWorkspace,
  refreshSession,
  refresh,
}: UseRetestAndClientEffectsOptions) {
  const [githubConnectedNotice, setGithubConnectedNotice] = useState(false);
  const retestTaskId = positiveId(params.get("retest_task_id") ?? undefined);
  const [retestTaskMeta, setRetestTaskMeta] = useState<RetestTaskMeta | null>(null);
  const [retestLaunching, setRetestLaunching] = useState(false);
  const [retestError, setRetestError] = useState<string | null>(null);

  useEffect(() => {
    if (!retestTaskId) {
      setRetestTaskMeta(null);
      setRetestError(null);
      return;
    }
    let cancelled = false;
    setRetestError(null);
    void api
      .get<{ id?: number; title?: string; due_date?: string | null; status?: string }>(
        `/learning/tasks/${retestTaskId}`,
      )
      .then((res) => {
        if (!cancelled && res) {
          setRetestTaskMeta({
            id: res.id ?? retestTaskId,
            title: res.title,
            due_date: res.due_date ?? null,
            status: res.status,
          });
        }
      })
      .catch(() => {
        if (!cancelled) {
          setRetestTaskMeta({ id: retestTaskId });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [retestTaskId]);

  async function handleLaunchBoundRetest() {
    if (!retestTaskId || retestLaunching) return;
    setRetestLaunching(true);
    setRetestError(null);
    try {
      const res = await api.post<{ exam_id?: number; attempt_id?: number; id?: number }>(
        `/learning/tasks/${retestTaskId}/retest`,
        {},
      );
      const targetExamId = res?.exam_id ?? res?.attempt_id ?? res?.id;
      if (!targetExamId) {
        throw new Error(
          english
            ? "Server did not return a valid retest attempt ID."
            : "未返回有效的复测场次编号，请稍后重试。",
        );
      }
      navigate(`/exam/${targetExamId}`);
    } catch (err) {
      const msg =
        normalizeError(err).message ||
        (english
          ? "Could not start retest. Check if it is due."
          : "无法启动复测，请确认复测是否已到期。");
      setRetestError(msg);
    } finally {
      setRetestLaunching(false);
    }
  }

  useEffect(() => {
    if (params.get("github_connected") === "1") {
      setGithubConnectedNotice(true);
      window.dispatchEvent(new Event("interview-context-changed"));
      const next = new URLSearchParams(params);
      next.delete("github_connected");
      setParams(next, { replace: true });
    }
  }, [params, setParams]);

  const handlersRef = useRef({
    setThemePreference,
    updatePressure,
    updateInterruptEnabled,
    switchWorkspace,
    refreshSession,
    refresh,
    navigate,
    sessionId,
  });
  handlersRef.current = {
    setThemePreference,
    updatePressure,
    updateInterruptEnabled,
    switchWorkspace,
    refreshSession,
    refresh,
    navigate,
    sessionId,
  };

  const dispatchChatClientEffects = useCallback(
    (effects: ClientEffect[] | null | undefined, dedupKey?: string) => {
      const h = handlersRef.current;
      applyClientEffects(
        effects,
        {
          setTheme: h.setThemePreference,
          setLocale,
          setTactileSound: setTactileSoundEnabled,
          setInterviewerPressure: (mode, interrupt) => {
            h.updatePressure(mode);
            if (typeof interrupt === "boolean") h.updateInterruptEnabled(interrupt);
          },
          switchWorkspace: h.switchWorkspace,
          refreshSession: () => {
            void h.refreshSession?.();
            void h.refresh().catch(() => {});
          },
          navigate: (target, hl) => {
            let resolvedTarget = target;
            if (
              typeof h.sessionId === "number" &&
              h.sessionId > 0 &&
              /^\/chat(?:\?|$)/.test(target)
            ) {
              const qIdx = target.indexOf("?");
              const qs = qIdx >= 0 ? target.slice(qIdx + 1) : "";
              const sp = new URLSearchParams(qs);
              if (sp.has("study_note")) {
                resolvedTarget = `/chat/${h.sessionId}?${sp.toString()}`;
              }
            }
            h.navigate(resolvedTarget);
            if (hl) {
              setTimeout(() => {
                applyClientEffects(
                  [{ type: "highlight", target: hl }],
                  {},
                  `nav-hl:${resolvedTarget}:${hl}:${Date.now()}`,
                );
              }, 180);
            }
          },
        },
        dedupKey,
      );
    },
    [],
  );

  useEffect(() => {
    const reply = completedLiveReply(liveTurn.current, sessionId, messages);
    if (!reply) return;
    liveTurn.current = undefined;
    if (reply.client_effects?.length) {
      dispatchChatClientEffects(reply.client_effects, `msg:${reply.id}:${reply.attempt}`);
    }
  }, [dispatchChatClientEffects, liveTurn, messages, sessionId]);

  useEffect(() => {
    const latest = [...messages].reverse().find((message) => message.role === "assistant");
    const trace = latest?.trace;
    setLastActiveTraceId(
      trace?.otel_trace_id ??
        (typeof trace?.correlation_id === "string" ? trace.correlation_id : null) ??
        trace?.trace_short_code,
    );
    return () => setLastActiveTraceId(null);
  }, [messages, sessionId]);

  return {
    githubConnectedNotice,
    setGithubConnectedNotice,
    retestTaskId,
    retestTaskMeta,
    retestLaunching,
    retestError,
    handleLaunchBoundRetest,
    dispatchChatClientEffects,
  };
}
