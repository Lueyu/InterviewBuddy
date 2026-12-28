import { useCallback, useEffect, useRef, useState, type MutableRefObject } from "react";
import type { NavigateFunction, SetURLSearchParams } from "react-router-dom";
import { normalizeError } from "../../api/client";
import { curriculumApi, type CurriculumNoteDetail } from "../../api/curriculum";
import type { ErrorLike } from "../kit/ErrorNotice";
import type { SrsFilterScope } from "../study-pane/StudySrsPanel";
import type { StudyNoteDraft, StudyPaneTab } from "../study-pane/StudySplitPane";
import type { ChatPanel } from "./chatWorkspaceHelpers";
import { errorText, type Message, type Role, type StudyQuoteMeta } from "./model";
import { notifyHistory } from "./useConversation";

export function useChatStudyActions({
  sessionId,
  createdSessionRef,
  messages,
  generating,
  unavailable,
  english,
  isMobileViewport,
  isStudySplitOpen,
  loadedStudyNote,
  studyNoteParamId,
  studySectionParam,
  studyTabParam,
  mobileStudyTab,
  setMobileStudyTab,
  openStudyPane,
  handleStudyTabChange,
  masteryGateBusy,
  setMasteryGateBusy,
  params,
  setParams,
  navigate,
  refresh,
  ensureSession,
  sendTo,
  selectedModelId,
  rebindUnscopedTasks,
  stickToEndRef,
  stopSpeech,
  setAudioMessageId,
  setPanel,
  setError,
}: {
  sessionId?: number;
  createdSessionRef: MutableRefObject<number | undefined>;
  messages: Message[];
  generating: Message | undefined;
  unavailable: boolean;
  english: boolean;
  isMobileViewport: boolean;
  isStudySplitOpen: boolean;
  loadedStudyNote: CurriculumNoteDetail | null;
  studyNoteParamId: number | null;
  studySectionParam: string | null;
  studyTabParam: "read" | "notes" | "srs";
  mobileStudyTab: "chat" | "study";
  setMobileStudyTab: (tab: "chat" | "study") => void;
  openStudyPane: (opts?: {
    noteId?: number | null;
    section?: string | null;
    tab?: StudyPaneTab;
    srsFilter?: SrsFilterScope;
  }) => void;
  handleStudyTabChange: (tab: "read" | "notes" | "srs") => void;
  masteryGateBusy: boolean;
  setMasteryGateBusy: (busy: boolean) => void;
  params: URLSearchParams;
  setParams: SetURLSearchParams;
  navigate: NavigateFunction;
  refresh: () => Promise<unknown>;
  ensureSession: (title: string) => Promise<number>;
  sendTo: (
    sid: number,
    content: string,
    role: Role,
    options?: {
      actionOverride?: string;
      modelId?: string;
      studyContext?: {
        note_id: number;
        active_section_id: string | null;
        toc_outline: { id: string; title: string }[];
      };
    },
  ) => Promise<unknown>;
  selectedModelId?: string;
  rebindUnscopedTasks: (sessionId: number) => void;
  stickToEndRef: MutableRefObject<boolean>;
  stopSpeech: () => void;
  setAudioMessageId: (id: number | null) => void;
  setPanel: (next: ChatPanel | undefined) => void;
  setError: (err: ErrorLike) => void;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  const [clearingStudyChat, setClearingStudyChat] = useState(false);
  const [synthesizingNote, setSynthesizingNote] = useState(false);
  const [pendingNoteDraft, setPendingNoteDraft] = useState<StudyNoteDraft | null>(null);
  const [synthesizeNoteError, setSynthesizeNoteError] = useState<ErrorLike>(null);
  const synthReqSeqRef = useRef(0);
  const activeStudyNoteIdRef = useRef<number | null>(null);

  const activeStudyNoteId = loadedStudyNote?.id ?? null;
  activeStudyNoteIdRef.current = activeStudyNoteId;

  useEffect(() => {
    synthReqSeqRef.current += 1;
    setSynthesizingNote(false);
    setPendingNoteDraft(null);
    setSynthesizeNoteError(null);
  }, [activeStudyNoteId]);

  const handleOpenStudyQuote = useCallback(
    (quote: StudyQuoteMeta) => {
      if (!quote.note_id) return;
      const sameLessonAndSection =
        isStudySplitOpen &&
        (loadedStudyNote?.id ?? studyNoteParamId) === quote.note_id &&
        studyTabParam === "read" &&
        (!quote.active_section_id || studySectionParam === quote.active_section_id);
      if (sameLessonAndSection && quote.active_section_id) {
        const secId = quote.active_section_id;
        const scrollToSection = () => {
          const escaped =
            typeof CSS !== "undefined" && typeof CSS.escape === "function"
              ? CSS.escape(secId)
              : secId.replace(/["\\]/g, "\\$&");
          const target = document.querySelector<HTMLElement>(
            `.cp-study-pane [data-section="${escaped}"]`,
          );
          target?.scrollIntoView({ behavior: "smooth", block: "start" });
        };
        if (isMobileViewport && mobileStudyTab !== "study") {
          setMobileStudyTab("study");
          window.requestAnimationFrame(scrollToSection);
          return;
        }
        scrollToSection();
        return;
      }
      openStudyPane({
        noteId: quote.note_id,
        section: quote.active_section_id ?? null,
        tab: "read",
      });
    },
    [
      isMobileViewport,
      isStudySplitOpen,
      loadedStudyNote?.id,
      mobileStudyTab,
      openStudyPane,
      setMobileStudyTab,
      studyNoteParamId,
      studySectionParam,
      studyTabParam,
    ],
  );

  const canClearStudyChat = Boolean(
    sessionId &&
      messages.length > 0 &&
      !generating &&
      !unavailable &&
      !synthesizingNote &&
      !clearingStudyChat,
  );
  const canSynthesizeStudyNote = Boolean(
    sessionId &&
      activeStudyNoteId !== null &&
      messages.some((m) => m.status === "completed") &&
      !generating &&
      !unavailable &&
      !clearingStudyChat,
  );

  async function handleClearStudyChat() {
    if (!sessionId || clearingStudyChat || synthesizingNote || generating) return;
    synthReqSeqRef.current += 1;
    setClearingStudyChat(true);
    setError("");
    setPendingNoteDraft(null);
    setSynthesizeNoteError(null);
    try {
      await curriculumApi.clearSessionMessages(sessionId);
      stopSpeech();
      setAudioMessageId(null);
      setPanel(undefined);
      await refresh();
      notifyHistory();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setClearingStudyChat(false);
    }
  }

  async function handleSynthesizeStudyNote(focusMessageId?: number) {
    const targetNoteId = activeStudyNoteIdRef.current;
    if (!sessionId || targetNoteId === null || synthesizingNote || clearingStudyChat || generating) {
      return;
    }
    const reqSeq = ++synthReqSeqRef.current;
    setSynthesizingNote(true);
    setSynthesizeNoteError(null);
    try {
      const res = await curriculumApi.synthesizeNoteFromChat(sessionId, {
        noteId: targetNoteId,
        focusMessageId: focusMessageId ?? null,
      });
      if (synthReqSeqRef.current !== reqSeq || activeStudyNoteIdRef.current !== targetNoteId) {
        return;
      }
      setPendingNoteDraft({
        noteId: targetNoteId,
        markdown: res.markdown,
        model: res.model ?? null,
        messageCount: res.message_count,
      });
      handleStudyTabChange("notes");
      if (isMobileViewport) setMobileStudyTab("study");
    } catch (err) {
      if (synthReqSeqRef.current !== reqSeq || activeStudyNoteIdRef.current !== targetNoteId) {
        return;
      }
      setSynthesizeNoteError(normalizeError(err));
      handleStudyTabChange("notes");
      if (isMobileViewport) setMobileStudyTab("study");
    } finally {
      if (synthReqSeqRef.current === reqSeq) {
        setSynthesizingNote(false);
      }
    }
  }

  const handleStartMasteryGate = async (targetNoteId: number, targetCardId?: number | null) => {
    if (masteryGateBusy) return;
    setMasteryGateBusy(true);
    try {
      const sameLoadedNote = loadedStudyNote?.id === targetNoteId;
      const lessonTitle = sameLoadedNote ? loadedStudyNote.title : `精讲 #${targetNoteId}`;
      const sid = await ensureSession(`无情 3 问通关：${lessonTitle}`);
      const gateRes = await curriculumApi.startMasteryGate(sid, targetNoteId, targetCardId ?? null);
      const dims = (gateRes.state?.required_dimensions ?? [])
        .map((d) => (english ? d.label_en || d.key : d.label_zh || d.key))
        .filter(Boolean);
      const firstDim = dims[0] || label("第一项必填维度", "the first required dimension");
      const dimTrail =
        dims.length > 0
          ? dims.join(" → ")
          : label("当前职业包全部必填维度", "all required pack dimensions");

      // Send opening message BEFORE navigate/refresh (aligns with sendMessage) so the newly
      // mounted or refreshed Conversation immediately loads the generating turn & subscribes to SSE.
      if (!unavailable && !generating) {
        const openingPrompt = targetCardId
          ? label(
              `请开始这张知识点卡片（#${targetCardId}）的无情 3 问闭卷通关：不要透露参考答案，直接从第 1 问「${firstDim}」开始追问我。`,
              `Start the closed-book 3-question mastery gate for knowledge card #${targetCardId}: do not reveal reference answers, begin directly with Question 1 (${firstDim}).`,
            )
          : label(
              `请开始本讲「${lessonTitle}」的无情 3 问闭卷通关：按「${dimTrail}」连追 3 问，不要提前泄露答案，直接提出第 1 问。`,
              `Start the closed-book 3-question mastery gate for "${lessonTitle}": probe ${dimTrail} across 3 rounds without leaking answers. Ask Question 1 directly.`,
            );
        await sendTo(sid, openingPrompt, "coach", {
          actionOverride: "explain",
          modelId: selectedModelId,
          studyContext: {
            note_id: targetNoteId,
            active_section_id: sameLoadedNote ? studySectionParam : null,
            toc_outline: sameLoadedNote
              ? (loadedStudyNote?.sections ?? [])
                  .slice(0, 24)
                  .map((s) => ({ id: s.section_id, title: s.title }))
              : [],
          },
        });
      }

      stickToEndRef.current = true;
      if (isMobileViewport) setMobileStudyTab("chat");
      if (sid !== sessionId) {
        notifyHistory();
        if (!sessionId) rebindUnscopedTasks(sid);
        navigate(`/chat/${sid}?study_note=${targetNoteId}&tab=srs`, { replace: true });
      } else {
        const next = new URLSearchParams(params);
        next.set("study_note", String(targetNoteId));
        next.set("tab", "srs");
        setParams(next, { replace: true });
        await refresh().catch(() => {});
      }
    } catch (err) {
      setError(errorText(err));
    } finally {
      setMasteryGateBusy(false);
    }
  };

  const handlePeekMasteryGate = async (targetCardId?: number | null) => {
    const sid = sessionId ?? createdSessionRef.current;
    if (!sid || masteryGateBusy) return;
    setMasteryGateBusy(true);
    try {
      await curriculumApi.peekMasteryGate(sid, targetCardId ?? null);
      await refresh().catch(() => {});
    } catch (err) {
      setError(errorText(err));
    } finally {
      setMasteryGateBusy(false);
    }
  };

  const handleAbortMasteryGate = async () => {
    const sid = sessionId ?? createdSessionRef.current;
    if (!sid || masteryGateBusy) return;
    setMasteryGateBusy(true);
    try {
      await curriculumApi.abortMasteryGate(sid, "user_aborted");
      await refresh().catch(() => {});
    } catch (err) {
      setError(errorText(err));
    } finally {
      setMasteryGateBusy(false);
    }
  };

  const clearPendingNoteDraft = () => {
    setPendingNoteDraft(null);
    setSynthesizeNoteError(null);
  };

  return {
    clearingStudyChat,
    synthesizingNote,
    pendingNoteDraft,
    synthesizeNoteError,
    canClearStudyChat,
    canSynthesizeStudyNote,
    handleOpenStudyQuote,
    handleClearStudyChat,
    handleSynthesizeStudyNote,
    handleStartMasteryGate,
    handlePeekMasteryGate,
    handleAbortMasteryGate,
    clearPendingNoteDraft,
  };
}
