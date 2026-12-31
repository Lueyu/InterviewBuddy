import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from "react";
import type { NavigateFunction, SetURLSearchParams } from "react-router-dom";
import {
  curriculumApi,
  type CloudSourcePolicyState,
  type CurriculumLessonSummary,
  type CurriculumNoteDetail,
} from "../../api/curriculum";
import type { QuestionPeekMeta } from "../study-pane/QuestionPeekPane";
import { loadSavedChatSplitRatio } from "../study-pane/SplitResizeHandle";
import type { StudyPaneAskRequest } from "../study-pane/StudyCurriculumReader";
import type { SrsFilterScope } from "../study-pane/StudySrsPanel";
import type { StudyPaneTab } from "../study-pane/StudySplitPane";
import { positiveId } from "./model";
import { useSideQuestionController } from "./useSideQuestionController";

interface UseStudyPaneControllerOptions {
  params: URLSearchParams;
  setParams: SetURLSearchParams;
  navigate: NavigateFunction;
  sessionId?: number;
  sideThreadCountInitial?: number;
  isMobileViewport: boolean;
  isSplitExamOpen: boolean;
  canRepoScan?: boolean;
  inspectorOpen: boolean;
  setInspectorOpen: Dispatch<SetStateAction<boolean>>;
  composerTextareaRef: MutableRefObject<HTMLTextAreaElement | null>;
}

export function useStudyPaneController({
  params,
  setParams,
  navigate,
  sessionId,
  sideThreadCountInitial = 0,
  isMobileViewport,
  isSplitExamOpen,
  canRepoScan = true,
  inspectorOpen,
  setInspectorOpen,
  composerTextareaRef,
}: UseStudyPaneControllerOptions) {
  const [mobileStudyTab, setMobileStudyTab] = useState<"chat" | "study">(
    params.has("study_note") || params.has("question") || params.has("side_thread") ? "study" : "chat",
  );
  const [chatSplitRatio, setChatSplitRatio] = useState<number>(() => loadSavedChatSplitRatio());
  const [draggingStudySplit, setDraggingStudySplit] = useState(false);
  const [loadedStudyNote, setLoadedStudyNote] = useState<CurriculumNoteDetail | null>(null);
  const [loadedQuestionPeek, setLoadedQuestionPeek] = useState<QuestionPeekMeta | null>(null);
  const [pendingStudyQuote, setPendingStudyQuote] = useState<StudyPaneAskRequest | null>(null);
  const [masteryGateBusy, setMasteryGateBusy] = useState(false);
  const [cloudSourcePolicy, setCloudSourcePolicy] = useState<CloudSourcePolicyState | null>(null);
  const workspaceSplitRef = useRef<HTMLDivElement>(null);

  const cloudSourceAllowed = Boolean(cloudSourcePolicy?.effective_allowed);
  const rawStudyNoteParam = params.get("study_note");
  const studyNoteParamId = positiveId(rawStudyNoteParam ?? undefined) ?? null;
  const studySectionParam = params.get("section") || null;
  const rawStudyTabParam = params.get("tab");
  const studyTabParam: StudyPaneTab =
    rawStudyTabParam === "notes" || rawStudyTabParam === "srs" ? rawStudyTabParam : "read";
  const rawSrsFilterParam = params.get("srs_filter");
  const studySrsFilterParam: SrsFilterScope =
    rawSrsFilterParam === "due" || rawSrsFilterParam === "weak" ? rawSrsFilterParam : "lesson";
  const studyPatchExamParamId = positiveId(params.get("patch_exam") ?? undefined) ?? null;
  const questionPeekCode = (params.get("question") || "").trim() || null;
  const wantsStudySplit = params.has("study_note");
  const wantsQuestionPeek = Boolean(questionPeekCode);
  const isStudySplitOpen = wantsStudySplit && !isSplitExamOpen;
  const isQuestionPeekOpen = wantsQuestionPeek && !isSplitExamOpen && !wantsStudySplit;
  const sideQuestion = useSideQuestionController({
    sessionId,
    initialCount: sideThreadCountInitial,
    params,
    setParams,
    isMobileViewport,
    isSplitExamOpen,
    wantsStudySplit,
    wantsQuestionPeek,
    setInspectorOpen,
    setMobileStudyTab,
  });
  const isSideQuestionOpen = sideQuestion.isSideQuestionOpen;
  const isRightSplitOpen = isStudySplitOpen || isQuestionPeekOpen || isSideQuestionOpen;

  useEffect(() => {
    if (!canRepoScan) {
      setCloudSourcePolicy(null);
      return;
    }
    let cancelled = false;
    const refreshPolicy = () => {
      curriculumApi
        .getCloudSourcePolicy()
        .then((res) => {
          if (!cancelled) setCloudSourcePolicy(res);
        })
        .catch(() => {});
    };
    refreshPolicy();
    window.addEventListener("interview-context-changed", refreshPolicy);
    return () => {
      cancelled = true;
      window.removeEventListener("interview-context-changed", refreshPolicy);
    };
  }, [canRepoScan]);

  useEffect(() => {
    if (isRightSplitOpen && inspectorOpen) {
      setInspectorOpen(false);
    }
    window.dispatchEvent(
      new CustomEvent("cp-study-split-changed", { detail: { open: isRightSplitOpen } }),
    );
    return () => {
      window.dispatchEvent(new CustomEvent("cp-study-split-changed", { detail: { open: false } }));
    };
  }, [isRightSplitOpen, inspectorOpen, setInspectorOpen]);

  useEffect(() => {
    if (!isQuestionPeekOpen) {
      setLoadedQuestionPeek(null);
    }
  }, [isQuestionPeekOpen]);

  const openStudyPane = useCallback(
    (opts?: {
      noteId?: number | null;
      section?: string | null;
      tab?: StudyPaneTab;
      srsFilter?: SrsFilterScope;
      targetSessionId?: number | null;
    }) => {
      const targetTab = opts?.tab ?? "read";
      const noteValue = opts?.noteId ? String(opts.noteId) : "open";
      const nextSearch = new URLSearchParams();
      nextSearch.set("study_note", noteValue);
      nextSearch.set("tab", targetTab);
      if (opts?.section) nextSearch.set("section", opts.section);
      if (opts?.srsFilter && opts.srsFilter !== "lesson") {
        nextSearch.set("srs_filter", opts.srsFilter);
      }
      setInspectorOpen(false);
      sideQuestion.setPendingSideDraft(null);
      if (isMobileViewport) setMobileStudyTab("study");
      if (opts?.targetSessionId && opts.targetSessionId !== sessionId) {
        navigate(`/chat/${opts.targetSessionId}?${nextSearch.toString()}`);
        return;
      }
      const merged = new URLSearchParams(params);
      merged.delete("report");
      merged.delete("focus");
      merged.delete("question");
      merged.delete("side_thread");
      merged.set("study_note", noteValue);
      merged.set("tab", targetTab);
      if (opts?.section) merged.set("section", opts.section);
      else merged.delete("section");
      if (opts?.srsFilter && opts.srsFilter !== "lesson") {
        merged.set("srs_filter", opts.srsFilter);
      } else {
        merged.delete("srs_filter");
      }
      setParams(merged, { replace: true });
    },
    [isMobileViewport, navigate, params, sessionId, setInspectorOpen, setParams],
  );

  const openQuestionPeek = useCallback(
    (shortCode: string) => {
      const clean = shortCode.trim();
      if (!clean) return;
      setInspectorOpen(false);
      setPendingStudyQuote(null);
      setLoadedStudyNote(null);
      sideQuestion.setPendingSideDraft(null);
      if (isMobileViewport) setMobileStudyTab("study");
      const merged = new URLSearchParams(params);
      merged.delete("report");
      merged.delete("focus");
      merged.delete("study_note");
      merged.delete("section");
      merged.delete("tab");
      merged.delete("srs_filter");
      merged.delete("side_thread");
      merged.set("question", clean);
      setParams(merged, { replace: true });
    },
    [isMobileViewport, params, setInspectorOpen, setParams],
  );

  const closeQuestionPeek = useCallback(() => {
    setLoadedQuestionPeek(null);
    const next = new URLSearchParams(params);
    next.delete("question");
    setParams(next, { replace: true });
  }, [params, setParams]);

  const closeStudyPane = useCallback(() => {
    setPendingStudyQuote(null);
    setLoadedStudyNote(null);
    const next = new URLSearchParams(params);
    next.delete("study_note");
    next.delete("section");
    next.delete("tab");
    next.delete("srs_filter");
    setParams(next, { replace: true });
  }, [params, setParams]);

  const toggleStudySplit = useCallback(() => {
    if (isStudySplitOpen) {
      closeStudyPane();
    } else {
      openStudyPane({ noteId: loadedStudyNote?.id ?? studyNoteParamId ?? null, tab: "read" });
    }
  }, [closeStudyPane, isStudySplitOpen, loadedStudyNote?.id, openStudyPane, studyNoteParamId]);

  const handleSelectStudyLesson = useCallback(
    (lesson: CurriculumLessonSummary) => {
      setPendingStudyQuote(null);
      setLoadedStudyNote(null);
      if (lesson.last_study_session_id && lesson.last_study_session_id !== sessionId) {
        navigate(`/chat/${lesson.last_study_session_id}?study_note=${lesson.id}&tab=read`);
        return;
      }
      if (!lesson.last_study_session_id && sessionId) {
        navigate(`/chat?study_note=${lesson.id}&tab=read`);
        return;
      }
      openStudyPane({ noteId: lesson.id, tab: "read" });
    },
    [navigate, openStudyPane, sessionId],
  );

  const handleStudyTabChange = useCallback(
    (nextTab: StudyPaneTab) => {
      const next = new URLSearchParams(params);
      next.set("tab", nextTab);
      setParams(next, { replace: true });
    },
    [params, setParams],
  );

  const handleStudySectionChange = useCallback(
    (secId: string) => {
      const next = new URLSearchParams(params);
      next.set("section", secId);
      setParams(next, { replace: true });
    },
    [params, setParams],
  );

  const handleAskFromStudyPane = useCallback(
    (req: StudyPaneAskRequest) => {
      setPendingStudyQuote(req);
      if (isMobileViewport) setMobileStudyTab("chat");
      window.requestAnimationFrame(() => composerTextareaRef.current?.focus?.());
    },
    [composerTextareaRef, isMobileViewport],
  );

  const handleLoadedStudyNoteMeta = useCallback((detail: CurriculumNoteDetail | null) => {
    setLoadedStudyNote(detail);
  }, []);

  const handleStudyProgressChanged = useCallback(() => {
    window.dispatchEvent(new Event("interview-context-changed"));
  }, []);

  const clearStudyPatchExamParam = useCallback(() => {
    if (!params.has("patch_exam")) return;
    const next = new URLSearchParams(params);
    next.delete("patch_exam");
    setParams(next, { replace: true });
  }, [params, setParams]);

  return {
    mobileStudyTab,
    setMobileStudyTab,
    chatSplitRatio,
    setChatSplitRatio,
    draggingStudySplit,
    setDraggingStudySplit,
    loadedStudyNote,
    loadedQuestionPeek,
    setLoadedQuestionPeek,
    pendingStudyQuote,
    setPendingStudyQuote,
    masteryGateBusy,
    setMasteryGateBusy,
    workspaceSplitRef,
    cloudSourceAllowed,
    studyNoteParamId,
    studySectionParam,
    studyTabParam,
    studySrsFilterParam,
    studyPatchExamParamId,
    clearStudyPatchExamParam,
    questionPeekCode,
    wantsStudySplit,
    wantsQuestionPeek,
    isStudySplitOpen,
    isQuestionPeekOpen,
    isSideQuestionOpen,
    sideQuestion,
    isRightSplitOpen,
    openStudyPane,
    closeStudyPane,
    openQuestionPeek,
    closeQuestionPeek,
    toggleStudySplit,
    handleSelectStudyLesson,
    handleStudyTabChange,
    handleStudySectionChange,
    handleAskFromStudyPane,
    handleLoadedStudyNoteMeta,
    handleStudyProgressChanged,
  };
}
