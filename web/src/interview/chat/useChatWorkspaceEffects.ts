import { useEffect, type Dispatch, type MutableRefObject, type SetStateAction } from "react";
import type { NavigateFunction, NavigationType } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import type { ErrorLike } from "../kit/ErrorNotice";
import { remember, restore, type ChatPanel, type ChatQuestion } from "./chatWorkspaceHelpers";
import type { InspectorTab } from "./ContextInspector";
import { errorText, type ImportStagingState, type Role, type Session, type Workflow } from "./model";
import { sessionsPath } from "./useConversation";

export interface UseChatWorkspaceEffectsParams {
  sessionId?: number;
  session?: Session;
  params: URLSearchParams;
  locationKey: string;
  navigationType: NavigationType;
  navigate: NavigateFunction;
  canInspectPrompt: boolean;
  inspectorOpen: boolean;
  chatDraftKey: string;
  activeDraftKey: string;
  draftTopic?: string;
  externalQuestion?: number;
  prevDraftKeyRef: MutableRefObject<string>;
  activeRef: MutableRefObject<boolean>;
  createdSessionRef: MutableRefObject<number | undefined>;
  pendingSendRef: MutableRefObject<{ signature: string; requestId: string } | undefined>;
  setInput: (value: string) => void;
  setLocalRole: (role: Role | null) => void;
  setInspectorTab: (tab: InspectorTab) => void;
  setInspectorOpen: Dispatch<SetStateAction<boolean>>;
  setStagingOverride: (next: ImportStagingState | undefined) => void;
  setPendingFiles: Dispatch<SetStateAction<File[]>>;
  setCommitCardOpen: (open: boolean) => void;
  setPanel: (panel: ChatPanel | undefined) => void;
  setQuestion: (q: ChatQuestion | undefined) => void;
  setPalette: (open: boolean) => void;
  setMockIntroOpen: (open: boolean) => void;
  setMockPressureWidgetOpen: (open: boolean) => void;
  setError: (err: ErrorLike) => void;
  resetForExplicitNew: () => void;
}

export function useChatWorkspaceEffects({
  sessionId,
  session,
  params,
  locationKey,
  navigationType,
  navigate,
  canInspectPrompt,
  inspectorOpen,
  chatDraftKey,
  activeDraftKey,
  draftTopic,
  externalQuestion,
  prevDraftKeyRef,
  activeRef,
  createdSessionRef,
  pendingSendRef,
  setInput,
  setLocalRole,
  setInspectorTab,
  setInspectorOpen,
  setStagingOverride,
  setPendingFiles,
  setCommitCardOpen,
  setPanel,
  setQuestion,
  setPalette,
  setMockIntroOpen,
  setMockPressureWidgetOpen,
  setError,
  resetForExplicitNew,
}: UseChatWorkspaceEffectsParams) {
  useEffect(() => {
    if (prevDraftKeyRef.current !== activeDraftKey) {
      prevDraftKeyRef.current = activeDraftKey;
      setInput(restore(activeDraftKey) || draftTopic || "");
    }
  }, [activeDraftKey, draftTopic, prevDraftKeyRef, setInput]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.dispatchEvent !== "function") return;
    window.dispatchEvent(
      new CustomEvent("interview-prompt-inspector-state", { detail: { open: inspectorOpen } }),
    );
  }, [inspectorOpen]);

  useEffect(() => {
    activeRef.current = true;
    const openPromptInspector = () => {
      if (!canInspectPrompt) {
        navigate("/library/memory");
        return;
      }
      setInspectorTab("prompt");
      setInspectorOpen(true);
    };
    const togglePromptInspector = () => {
      if (!canInspectPrompt) return;
      setInspectorTab("prompt");
      setInspectorOpen((cur) => !cur);
    };
    window.addEventListener("interview-memory-open", openPromptInspector);
    window.addEventListener("interview-prompt-inspector-toggle", togglePromptInspector);
    return () => {
      activeRef.current = false;
      window.removeEventListener("interview-memory-open", openPromptInspector);
      window.removeEventListener("interview-prompt-inspector-toggle", togglePromptInspector);
      window.dispatchEvent(
        new CustomEvent("interview-prompt-inspector-state", { detail: { open: false } }),
      );
    };
  }, [activeRef, canInspectPrompt, navigate, setInspectorOpen, setInspectorTab]);

  useEffect(() => {
    setStagingOverride(undefined);
    setPendingFiles([]);
    setCommitCardOpen(false);
  }, [sessionId, setCommitCardOpen, setPendingFiles, setStagingOverride]);

  useEffect(() => {
    if (session?.context?.interview_import) {
      setStagingOverride(undefined);
      if (session.context.interview_import.show_commit_card) {
        setCommitCardOpen(true);
      }
    }
  }, [session?.context?.interview_import, setCommitCardOpen, setStagingOverride]);

  const explicitNew = !sessionId && params.get("new") === "1";
  useEffect(() => {
    if (!explicitNew || navigationType !== "PUSH") return;
    setInput("");
    remember(chatDraftKey, "");
    setLocalRole(null);
    resetForExplicitNew();
    setPanel(undefined);
    setQuestion(undefined);
    setPalette(false);
    setMockIntroOpen(false);
    setMockPressureWidgetOpen(false);
    setError(null);
    setPendingFiles([]);
    setStagingOverride(undefined);
    setCommitCardOpen(false);
    createdSessionRef.current = undefined;
    pendingSendRef.current = undefined;
  }, [
    chatDraftKey,
    createdSessionRef,
    explicitNew,
    locationKey,
    navigationType,
    pendingSendRef,
    resetForExplicitNew,
    setCommitCardOpen,
    setError,
    setInput,
    setLocalRole,
    setMockIntroOpen,
    setMockPressureWidgetOpen,
    setPalette,
    setPanel,
    setPendingFiles,
    setQuestion,
    setStagingOverride,
  ]);

  const queryMemory = params.get("memory") === "1" || params.get("inspector") === "1";
  const queryPalette = params.get("palette") === "1";
  useEffect(() => {
    if (!queryMemory) return;
    if (!canInspectPrompt) {
      if (params.get("memory") === "1") {
        navigate("/library/memory", { replace: true });
      }
      setInspectorOpen(false);
      return;
    }
    setInspectorTab("prompt");
    setInspectorOpen(true);
  }, [queryMemory, canInspectPrompt, navigate, params, setInspectorOpen, setInspectorTab]);

  useEffect(() => {
    if (queryPalette) setPalette(true);
  }, [queryPalette, setPalette]);

  useEffect(() => {
    if (!externalQuestion) return;
    let current = true;
    void api
      .get<ChatQuestion>(sessionsPath + "/question/" + externalQuestion)
      .then((found) => {
        if (current) setQuestion(found);
      })
      .catch((err) => {
        if (current) setError(normalizeError(err, errorText(err)));
      });
    return () => {
      current = false;
    };
  }, [externalQuestion, setError, setQuestion]);
}
