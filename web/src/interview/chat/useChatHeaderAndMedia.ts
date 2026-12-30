import { useCallback, useMemo, useState, type Dispatch, type RefObject, type SetStateAction } from "react";
import type { NavigateFunction } from "react-router-dom";
import { getWorkspace } from "../../api/client";
import type { ErrorLike } from "../kit/ErrorNotice";
import { safeCopyText } from "../kit/clipboard";
import {
  usePublishActiveSessionBar,
  type ActiveSessionBarState,
} from "../layout/ActiveSessionBarContext";
import { getBuiltinSkill, resolveSkillAlias, type BuiltinSkillSpec } from "./builtinSkills";
import { useSessionNoteController } from "./MaterialCards";
import { positiveId, type ContextAttachment, type Message, type Session } from "./model";
import { requestSessionDelete } from "./useConversation";
import type { StudyPaneTab } from "../study-pane/StudySplitPane";

const MAX_CHAT_UPLOAD_FILES = 20;
const MAX_CHAT_UPLOAD_BYTES = 20 * 1024 * 1024;

export interface UseChatHeaderAndMediaParams {
  sessionId?: number;
  session?: Session;
  completedAssistantCount: number;
  generating?: Message;
  unavailable: boolean;
  english: boolean;
  locale: string;
  t: (key: string) => string;
  label: (zh: string, en: string) => string;
  isMinimalEmpty: boolean;
  isMobileViewport: boolean;
  isSplitExamOpen: boolean;
  activeReportId?: number;
  hasMountedExamContext: boolean;
  isStudySplitOpen: boolean;
  report?: number;
  workspaceActive?: string | null;
  demoReadonly?: boolean;
  onboardIsDemo?: boolean;
  availableSkills: BuiltinSkillSpec[];
  composerTextareaRef: RefObject<HTMLTextAreaElement>;
  chatTts: {
    state: { active: boolean };
    bargeInStop: () => void;
    unlockAudio: () => void;
    speakOnce: (text: string, english: boolean) => Promise<void>;
  };
  audioMessageId: number | null;
  setAudioMessageId: (id: number | null) => void;
  setVoiceCallOpen: (open: boolean) => void;
  setVoiceMockDuration: (dur: number) => void;
  setPendingFiles: Dispatch<SetStateAction<File[]>>;
  setError: (err: ErrorLike) => void;
  setSplitDismissed: (val: boolean) => void;
  setOpenedReportId: (id: number | undefined) => void;
  setPaneHighlightOrder: (order: number | null) => void;
  setMobileSplitTab: (tab: "report" | "chat") => void;
  removeQuery: (...keys: string[]) => void;
  put: (value: string) => void;
  navigate: NavigateFunction;
  handleSelectSkill: (
    skill: BuiltinSkillSpec,
    prompt?: string,
    defaultParams?: Record<string, string>,
  ) => void;
  toggleStudySplit: () => void;
  openStudyPane: (opts?: {
    noteId?: number;
    tab?: StudyPaneTab;
    section?: string | null;
    srsFilter?: "lesson" | "due" | "weak";
  }) => void;
}

export function useChatHeaderAndMedia({
  sessionId,
  session,
  completedAssistantCount,
  generating,
  unavailable,
  english,
  locale,
  t,
  label,
  isMinimalEmpty,
  isMobileViewport,
  isSplitExamOpen,
  activeReportId,
  hasMountedExamContext,
  isStudySplitOpen,
  report,
  workspaceActive,
  demoReadonly,
  onboardIsDemo,
  availableSkills,
  composerTextareaRef,
  chatTts,
  audioMessageId,
  setAudioMessageId,
  setVoiceCallOpen,
  setVoiceMockDuration,
  setPendingFiles,
  setError,
  setSplitDismissed,
  setOpenedReportId,
  setPaneHighlightOrder,
  setMobileSplitTab,
  removeQuery,
  put,
  navigate,
  handleSelectSkill,
  toggleStudySplit,
  openStudyPane,
}: UseChatHeaderAndMediaParams) {
  const [copiedMessageId, setCopiedMessageId] = useState<number | null>(null);
  const [copyFailedMessageId, setCopyFailedMessageId] = useState<number | null>(null);
  const speakingMessageId = chatTts.state.active ? audioMessageId : null;

  const handleAddFiles = useCallback(
    (incoming: File[]) => {
      if (!incoming.length) return;
      const valid: File[] = [];
      for (const f of incoming) {
        if (f.size > MAX_CHAT_UPLOAD_BYTES) {
          setError(
            label(
              `文件「${f.name}」超过 20MB 上限，请压缩后再上传。`,
              `File "${f.name}" exceeds the 20MB limit.`,
            ),
          );
          continue;
        }
        valid.push(f);
      }
      if (!valid.length) return;
      setPendingFiles((prev) => {
        const merged = [...prev];
        for (const f of valid) {
          if (merged.length >= MAX_CHAT_UPLOAD_FILES) break;
          if (!merged.some((ex) => ex.name === f.name && ex.size === f.size)) {
            merged.push(f);
          }
        }
        if (prev.length + valid.length > MAX_CHAT_UPLOAD_FILES) {
          setError(
            label(
              `单次最多同时上传 ${MAX_CHAT_UPLOAD_FILES} 个附件。`,
              `Up to ${MAX_CHAT_UPLOAD_FILES} files per upload.`,
            ),
          );
        }
        return merged;
      });
    },
    [label, setError, setPendingFiles],
  );

  const handleRemoveFile = useCallback(
    (index: number) => {
      setPendingFiles((prev) => prev.filter((_, idx) => idx !== index));
    },
    [setPendingFiles],
  );

  const copyReplyText = useCallback(async (messageId: number, content: string) => {
    setCopyFailedMessageId((cur) => (cur === messageId ? null : cur));
    const ok = await safeCopyText(content);
    if (ok) {
      setCopiedMessageId(messageId);
      setTimeout(() => {
        setCopiedMessageId((cur) => (cur === messageId ? null : cur));
      }, 1800);
    } else {
      setCopiedMessageId((cur) => (cur === messageId ? null : cur));
      setCopyFailedMessageId(messageId);
      setTimeout(() => {
        setCopyFailedMessageId((cur) => (cur === messageId ? null : cur));
      }, 2400);
    }
  }, []);

  const handleToggleMessageTts = useCallback(
    (messageId: number, spokenText: string) => {
      if (speakingMessageId === messageId) {
        chatTts.bargeInStop();
        setAudioMessageId(null);
        return;
      }
      chatTts.unlockAudio();
      setAudioMessageId(messageId);
      void chatTts.speakOnce(spokenText, locale === "en");
    },
    [chatTts, locale, setAudioMessageId, speakingMessageId],
  );

  const sessionNote = useSessionNoteController({
    sessionId: session?.id === sessionId ? sessionId : undefined,
    completedAssistantCount,
    generating: Boolean(generating),
    disabled: Boolean(
      unavailable ||
        (workspaceActive || getWorkspace()) === "demo" ||
        demoReadonly ||
        onboardIsDemo,
    ),
    english,
    onNavigate: navigate,
  });

  const handleHeaderIntake = useCallback(() => {
    const intakeResolved = resolveSkillAlias("profile", availableSkills);
    const sk = intakeResolved.skill ?? getBuiltinSkill("grill", availableSkills);
    if (sk) {
      handleSelectSkill(sk, undefined, intakeResolved.defaultParams);
    } else {
      put(
        english
          ? "Start reverse-interview cold-start intake on my resume and repository."
          : "启动反向访谈冷启动建档：结合我的简历与代码库，帮我梳理核心架构亮点与 30 问防线。",
      );
    }
    composerTextareaRef.current?.focus?.();
  }, [availableSkills, composerTextareaRef, english, handleSelectSkill, put]);

  const handleHeaderPodcast = useCallback(() => {
    put(
      english
        ? "Synthesize my current weak spots and project evidence into an 8-minute dual-host commute podcast."
        : "请把本轮薄弱考点与项目证据合成为一期 8 分钟双人通勤播客（面试官追问 + 架构师拆解）。",
    );
    composerTextareaRef.current?.focus?.();
  }, [composerTextareaRef, english, put]);

  const handleHeaderVoiceCompanion = useCallback(() => {
    navigate(sessionId ? `/voice?session=${sessionId}` : "/voice");
  }, [navigate, sessionId]);

  const canDeleteCurrentSession = Boolean(
    sessionId &&
      (workspaceActive || getWorkspace()) !== "demo" &&
      !demoReadonly &&
      !onboardIsDemo,
  );

  const handleHeaderDeleteSession = useMemo(
    () =>
      canDeleteCurrentSession && sessionId
        ? () =>
            requestSessionDelete({
              sessionId,
              title: session?.title || t("interview.heading"),
              working: Boolean(generating),
            })
        : undefined,
    [canDeleteCurrentSession, generating, session?.title, sessionId, t],
  );

  const publishedSessionBar = useMemo<ActiveSessionBarState | null>(() => {
    if (isMinimalEmpty || !sessionId || !sessionNote) return null;
    return {
      sessionId,
      title: session?.title || t("interview.heading"),
      turnCount: completedAssistantCount,
      studyOpen: isStudySplitOpen,
      note: sessionNote,
      onStudy: toggleStudySplit,
      onVoiceCompanion: handleHeaderVoiceCompanion,
      onIntake: handleHeaderIntake,
      onPodcast: handleHeaderPodcast,
      onDeleteSession: handleHeaderDeleteSession,
    };
  }, [
    completedAssistantCount,
    handleHeaderDeleteSession,
    handleHeaderIntake,
    handleHeaderPodcast,
    handleHeaderVoiceCompanion,
    isMinimalEmpty,
    isStudySplitOpen,
    session?.title,
    sessionId,
    sessionNote,
    t,
    toggleStudySplit,
  ]);
  usePublishActiveSessionBar(publishedSessionBar);

  const openVoicePractice = useCallback(() => {
    chatTts.bargeInStop();
    setAudioMessageId(null);
    setVoiceCallOpen(true);
  }, [chatTts, setAudioMessageId, setVoiceCallOpen]);

  const handleStartBattlegroundMock = useCallback(
    (duration: 15 | 30 | 45) => {
      setVoiceMockDuration(duration);
      openVoicePractice();
    },
    [openVoicePractice, setVoiceMockDuration],
  );

  const handleOpenContextAttachment = useCallback(
    (att: ContextAttachment) => {
      if (att.kind !== "exam" && att.kind !== "exam_question") return;
      let examId = typeof att.meta?.exam_id === "number" ? att.meta.exam_id : undefined;
      let orderNo = typeof att.meta?.order_no === "number" ? att.meta.order_no : null;
      const rawRef = String(att.ref_id ?? "").trim();
      if (rawRef) {
        if (rawRef.includes(":")) {
          const [eStr, oStr] = rawRef.split(":", 2);
          examId = examId ?? positiveId(eStr);
          orderNo = orderNo ?? positiveId(oStr) ?? null;
        } else if (!examId) {
          examId = positiveId(rawRef);
        }
      }
      if (!examId) return;
      if (report && report !== examId) {
        removeQuery("report", "focus", "rubric");
      }
      setSplitDismissed(false);
      setOpenedReportId(examId);
      setPaneHighlightOrder(orderNo);
      setMobileSplitTab("report");
    },
    [report, removeQuery, setMobileSplitTab, setOpenedReportId, setPaneHighlightOrder, setSplitDismissed],
  );

  const showTopBar = Boolean(
    (isSplitExamOpen && activeReportId) ||
      hasMountedExamContext ||
      (!isMinimalEmpty && (!isMobileViewport || isStudySplitOpen)) ||
      (isMobileViewport &&
        !isStudySplitOpen &&
        Boolean(sessionNote?.error || (sessionNote?.conflict && sessionNote?.noteId))),
  );

  const handleOpenStudyLesson = useCallback(
    (
      nid: number,
      tab?: "read" | "notes" | "srs",
      sec?: string | null,
      srsFilter?: "lesson" | "due" | "weak",
    ) => {
      openStudyPane({ noteId: nid, tab: tab ?? "read", section: sec ?? null, srsFilter });
    },
    [openStudyPane],
  );

  return {
    copiedMessageId,
    copyFailedMessageId,
    speakingMessageId,
    handleAddFiles,
    handleRemoveFile,
    copyReplyText,
    handleToggleMessageTts,
    sessionNote,
    handleHeaderIntake,
    handleHeaderPodcast,
    handleHeaderVoiceCompanion,
    handleHeaderDeleteSession,
    openVoicePractice,
    handleStartBattlegroundMock,
    handleOpenContextAttachment,
    showTopBar,
    handleOpenStudyLesson,
  };
}
