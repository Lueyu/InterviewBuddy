import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import type { SetURLSearchParams } from "react-router-dom";
import type { StructuredError } from "../../api/client";
import { positiveId } from "./model";
import { sideQuestionApi, type PendingSideDraft, type SideThreadSummary } from "./sideQuestionApi";

export interface SideThreadHandoffState {
  threadId: number;
  error: StructuredError | string | null;
  draftText: string;
}

interface UseSideQuestionControllerOptions {
  sessionId?: number;
  initialCount?: number;
  params: URLSearchParams;
  setParams: SetURLSearchParams;
  isMobileViewport: boolean;
  isSplitExamOpen: boolean;
  wantsStudySplit: boolean;
  wantsQuestionPeek: boolean;
  setInspectorOpen: Dispatch<SetStateAction<boolean>>;
  setMobileStudyTab: Dispatch<SetStateAction<"chat" | "study">>;
}

export function useSideQuestionController({
  sessionId,
  initialCount = 0,
  params,
  setParams,
  isMobileViewport,
  isSplitExamOpen,
  wantsStudySplit,
  wantsQuestionPeek,
  setInspectorOpen,
  setMobileStudyTab,
}: UseSideQuestionControllerOptions) {
  const [pendingSideDraft, setPendingSideDraft] = useState<PendingSideDraft | null>(null);
  const [threadHandoff, setThreadHandoff] = useState<SideThreadHandoffState | null>(null);
  const [sideThreads, setSideThreads] = useState<SideThreadSummary[]>([]);
  const [sideThreadsLoadedFor, setSideThreadsLoadedFor] = useState<number | null>(null);
  const [sideThreadsLoading, setSideThreadsLoading] = useState(false);
  const flashTimerRef = useRef<number | null>(null);
  const activeSessionIdRef = useRef<number | undefined>(sessionId);
  const sideThreadsRef = useRef<SideThreadSummary[]>(sideThreads);
  const listSeqRef = useRef(0);
  activeSessionIdRef.current = sessionId;
  sideThreadsRef.current = sideThreads;

  const sideThreadParamId = positiveId(params.get("side_thread") ?? undefined) ?? null;
  const wantsSideQuestion = Boolean(sessionId && (sideThreadParamId || pendingSideDraft));
  const isSideQuestionOpen =
    wantsSideQuestion && !isSplitExamOpen && !wantsStudySplit && !wantsQuestionPeek;

  useEffect(() => {
    listSeqRef.current += 1;
    sideThreadsRef.current = [];
    setPendingSideDraft(null);
    setThreadHandoff(null);
    setSideThreads([]);
    setSideThreadsLoadedFor(null);
    setSideThreadsLoading(false);
  }, [sessionId]);

  useEffect(() => {
    return () => {
      if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
    };
  }, []);

  const refreshSideThreads = useCallback(
    async (targetParentId?: number): Promise<SideThreadSummary[]> => {
      const pid = targetParentId ?? sessionId;
      if (!pid) return [];
      const seq = ++listSeqRef.current;
      setSideThreadsLoading(true);
      try {
        const res = await sideQuestionApi.list(pid);
        if (activeSessionIdRef.current !== pid || listSeqRef.current !== seq) return [];
        const items = Array.isArray(res.items) ? res.items : [];
        sideThreadsRef.current = items;
        setSideThreads(items);
        setSideThreadsLoadedFor(pid);
        return items;
      } catch {
        return [];
      } finally {
        if (listSeqRef.current === seq) {
          setSideThreadsLoading(false);
        }
      }
    },
    [sessionId],
  );

  // Lazy-fetch thread list once pane opens or URL points to an existing side_thread
  useEffect(() => {
    if (!sessionId || !isSideQuestionOpen) return;
    if (sideThreadsLoadedFor === sessionId) return;
    void refreshSideThreads(sessionId);
  }, [isSideQuestionOpen, refreshSideThreads, sessionId, sideThreadsLoadedFor]);

  const sideThreadCount =
    sideThreadsLoadedFor === sessionId ? sideThreads.length : Math.max(0, initialCount);

  const clearOtherRightParams = (merged: URLSearchParams) => {
    merged.delete("report");
    merged.delete("focus");
    merged.delete("study_note");
    merged.delete("section");
    merged.delete("tab");
    merged.delete("srs_filter");
    merged.delete("question");
  };

  const openSideDraft = useCallback(
    (draft: PendingSideDraft) => {
      if (!sessionId) return;
      const cleanQuote = draft.quotedText.trim().slice(0, 1200);
      if (!cleanQuote) return;
      setInspectorOpen(false);
      setPendingSideDraft({
        anchorMessageId: draft.anchorMessageId ?? null,
        anchorRole: draft.anchorRole ?? "assistant",
        quotedText: cleanQuote,
      });
      if (isMobileViewport) setMobileStudyTab("study");
      const merged = new URLSearchParams(params);
      clearOtherRightParams(merged);
      merged.delete("side_thread");
      setParams(merged, { replace: true });
    },
    [isMobileViewport, params, sessionId, setInspectorOpen, setMobileStudyTab, setParams],
  );

  const openSideThread = useCallback(
    async (sideId?: number | null) => {
      const startSessionId = sessionId;
      if (!startSessionId) return;
      setInspectorOpen(false);
      setPendingSideDraft(null);
      setThreadHandoff(null);
      let targetId = sideId ?? null;
      if (!targetId) {
        const list =
          sideThreadsLoadedFor === startSessionId
            ? sideThreads
            : await refreshSideThreads(startSessionId);
        if (activeSessionIdRef.current !== startSessionId) return;
        targetId = list[0]?.id ?? null;
      }
      if (!targetId || activeSessionIdRef.current !== startSessionId) return;
      if (isMobileViewport) setMobileStudyTab("study");
      const merged = new URLSearchParams(params);
      clearOtherRightParams(merged);
      merged.set("side_thread", String(targetId));
      setParams(merged, { replace: true });
    },
    [
      isMobileViewport,
      params,
      refreshSideThreads,
      sessionId,
      setInspectorOpen,
      setMobileStudyTab,
      setParams,
      sideThreads,
      sideThreadsLoadedFor,
    ],
  );

  const closeSidePane = useCallback(() => {
    setPendingSideDraft(null);
    setThreadHandoff(null);
    if (!params.has("side_thread")) return;
    const next = new URLSearchParams(params);
    next.delete("side_thread");
    setParams(next, { replace: true });
  }, [params, setParams]);

  const toggleSidePane = useCallback(() => {
    if (isSideQuestionOpen) {
      closeSidePane();
      return;
    }
    void openSideThread(sideThreadParamId);
  }, [closeSidePane, isSideQuestionOpen, openSideThread, sideThreadParamId]);

  const handleThreadCreated = useCallback(
    (
      created: SideThreadSummary,
      handoff?: { error: StructuredError | string | null; draftText: string },
    ) => {
      setPendingSideDraft(null);
      setThreadHandoff(
        handoff ? { threadId: created.id, error: handoff.error, draftText: handoff.draftText } : null,
      );
      const nextThreads = [
        created,
        ...sideThreadsRef.current.filter((item) => item.id !== created.id),
      ];
      sideThreadsRef.current = nextThreads;
      setSideThreads(nextThreads);
      if (sessionId) setSideThreadsLoadedFor(sessionId);
      const merged = new URLSearchParams(params);
      clearOtherRightParams(merged);
      merged.set("side_thread", String(created.id));
      setParams(merged, { replace: true });
    },
    [params, sessionId, setParams],
  );

  const consumeThreadHandoff = useCallback(() => {
    setThreadHandoff(null);
  }, []);

  const handleDeleteSideThread = useCallback(
    async (targetSideId: number) => {
      const targetParentId = sessionId;
      if (!targetParentId) return;
      await sideQuestionApi.remove(targetParentId, targetSideId);
      if (activeSessionIdRef.current !== targetParentId) return;
      const nextRemaining = sideThreadsRef.current.filter((item) => item.id !== targetSideId);
      sideThreadsRef.current = nextRemaining;
      setSideThreads(nextRemaining);
      setSideThreadsLoadedFor(targetParentId);
      if (sideThreadParamId === targetSideId) {
        if (nextRemaining.length > 0) {
          const merged = new URLSearchParams(params);
          merged.set("side_thread", String(nextRemaining[0].id));
          setParams(merged, { replace: true });
        } else {
          closeSidePane();
        }
      }
    },
    [closeSidePane, params, sessionId, setParams, sideThreadParamId],
  );

  const jumpToAnchorMessage = useCallback(
    (anchorMessageId?: number | null) => {
      if (!anchorMessageId || typeof document === "undefined") return;
      const scrollAndFlash = () => {
        const el =
          document.getElementById(`study-message-${anchorMessageId}`) ??
          document.querySelector<HTMLElement>(`[data-message-id="${anchorMessageId}"]`);
        if (!el) return;
        el.scrollIntoView({ behavior: "smooth", block: "center" });
        el.classList.remove("is-side-anchor-flash");
        void el.offsetWidth;
        el.classList.add("is-side-anchor-flash");
        if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
        flashTimerRef.current = window.setTimeout(() => {
          el.classList.remove("is-side-anchor-flash");
          flashTimerRef.current = null;
        }, 1400);
      };
      if (isMobileViewport) {
        setMobileStudyTab("chat");
        window.requestAnimationFrame(() => window.requestAnimationFrame(scrollAndFlash));
        return;
      }
      scrollAndFlash();
    },
    [isMobileViewport, setMobileStudyTab],
  );

  return {
    pendingSideDraft,
    setPendingSideDraft,
    threadHandoff,
    consumeThreadHandoff,
    sideThreadParamId,
    sideThreads,
    sideThreadsLoading,
    sideThreadCount,
    wantsSideQuestion,
    isSideQuestionOpen,
    openSideDraft,
    openSideThread,
    closeSidePane,
    toggleSidePane,
    refreshSideThreads,
    handleThreadCreated,
    handleDeleteSideThread,
    jumpToAnchorMessage,
  };
}
