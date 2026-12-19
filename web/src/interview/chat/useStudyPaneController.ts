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
  type CurriculumListResponse,
  type CurriculumNoteDetail,
  type CurriculumProgressResponse,
} from "../../api/curriculum";
import { loadSavedChatSplitRatio } from "../study-pane/SplitResizeHandle";
import type { StudyPaneAskRequest } from "../study-pane/StudyCurriculumReader";
import type { SrsFilterScope } from "../study-pane/StudySrsPanel";
import type { StudyPaneTab } from "../study-pane/StudySplitPane";
import { positiveId } from "./model";

interface UseStudyPaneControllerOptions {
  params: URLSearchParams;
  setParams: SetURLSearchParams;
  navigate: NavigateFunction;
  sessionId?: number;
  isMobileViewport: boolean;
  isSplitExamOpen: boolean;
  isMinimalEmpty: boolean;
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
  isMobileViewport,
  isSplitExamOpen,
  isMinimalEmpty,
  canRepoScan = true,
  inspectorOpen,
  setInspectorOpen,
  composerTextareaRef,
}: UseStudyPaneControllerOptions) {
  const [mobileStudyTab, setMobileStudyTab] = useState<"chat" | "study">(
    params.has("study_note") ? "study" : "chat",
  );
  const [chatSplitRatio, setChatSplitRatio] = useState<number>(() => loadSavedChatSplitRatio());
  const [draggingStudySplit, setDraggingStudySplit] = useState(false);
  const [loadedStudyNote, setLoadedStudyNote] = useState<CurriculumNoteDetail | null>(null);
  const [pendingStudyQuote, setPendingStudyQuote] = useState<StudyPaneAskRequest | null>(null);
  const [heroCurriculum, setHeroCurriculum] = useState<CurriculumListResponse | null>(null);
  const [heroProgress, setHeroProgress] = useState<CurriculumProgressResponse | null>(null);
  const [heroProgressTick, setHeroProgressTick] = useState(0);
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
  const wantsStudySplit = params.has("study_note");
  const isStudySplitOpen = wantsStudySplit && !isSplitExamOpen;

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
    if (!isMinimalEmpty) return;
    let cancelled = false;
    curriculumApi
      .listLessons()
      .then((res) => {
        if (!cancelled) setHeroCurriculum(res);
      })
      .catch(() => {});
    if (typeof curriculumApi.getProgress === "function") {
      curriculumApi
        .getProgress()
        .then((prog) => {
          if (!cancelled) setHeroProgress(prog);
        })
        .catch(() => {});
    }
    return () => {
      cancelled = true;
    };
  }, [heroProgressTick, isMinimalEmpty]);

  useEffect(() => {
    if (isStudySplitOpen && inspectorOpen) {
      setInspectorOpen(false);
    }
    window.dispatchEvent(
      new CustomEvent("cp-study-split-changed", { detail: { open: isStudySplitOpen } }),
    );
    return () => {
      window.dispatchEvent(new CustomEvent("cp-study-split-changed", { detail: { open: false } }));
    };
  }, [isStudySplitOpen, inspectorOpen, setInspectorOpen]);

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
      if (isMobileViewport) setMobileStudyTab("study");
      if (opts?.targetSessionId && opts.targetSessionId !== sessionId) {
        navigate(`/chat/${opts.targetSessionId}?${nextSearch.toString()}`);
        return;
      }
      const merged = new URLSearchParams(params);
      merged.delete("report");
      merged.delete("focus");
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
      if (lesson.last_study_session_id && lesson.last_study_session_id !== sessionId) {
        navigate(`/chat/${lesson.last_study_session_id}?study_note=${lesson.id}&tab=read`);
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

  const handleLoadedStudyNoteMeta = useCallback((detail: CurriculumNoteDetail) => {
    setLoadedStudyNote(detail);
  }, []);

  const handleStudyProgressChanged = useCallback(() => {
    setHeroProgressTick((t) => t + 1);
  }, []);

  const handleStartFreshStudySession = useCallback(() => {
    const targetNoteId = loadedStudyNote?.id ?? studyNoteParamId;
    const q = new URLSearchParams();
    q.set("study_note", targetNoteId ? String(targetNoteId) : "open");
    q.set("tab", studyTabParam);
    navigate(`/chat?${q.toString()}`);
  }, [loadedStudyNote?.id, navigate, studyNoteParamId, studyTabParam]);

  return {
    mobileStudyTab,
    setMobileStudyTab,
    chatSplitRatio,
    setChatSplitRatio,
    draggingStudySplit,
    setDraggingStudySplit,
    loadedStudyNote,
    pendingStudyQuote,
    setPendingStudyQuote,
    heroCurriculum,
    heroProgress,
    masteryGateBusy,
    setMasteryGateBusy,
    workspaceSplitRef,
    cloudSourceAllowed,
    studyNoteParamId,
    studySectionParam,
    studyTabParam,
    studySrsFilterParam,
    wantsStudySplit,
    isStudySplitOpen,
    openStudyPane,
    closeStudyPane,
    toggleStudySplit,
    handleSelectStudyLesson,
    handleStudyTabChange,
    handleStudySectionChange,
    handleAskFromStudyPane,
    handleLoadedStudyNoteMeta,
    handleStudyProgressChanged,
    handleStartFreshStudySession,
  };
}
