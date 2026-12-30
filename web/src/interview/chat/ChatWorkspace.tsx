import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import {
  Link,
  useLocation,
  useNavigate,
  useNavigationType,
  useParams,
  useSearchParams,
} from "react-router-dom";
import type { OnboardingStatePayload } from "../../api/auth";
import { api, getWorkspace, normalizeError, workspaceStorageKey } from "../../api/client";
import { isLiveDevice } from "../../api/devices";
import type { PackSummary } from "../../api/packs";
import { canInspectPromptDiagnostics, useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale, useT } from "../../i18n";
import { useScrollbarGutter } from "../../lib/useScrollbarGutter";
import { useAppQuery } from "../../query/client";
import {
  chatHeroQuery,
  devicesListQuery,
  packsListQuery,
  queryKeys,
  settingsAuthoredSkillsQuery,
  STALE_TIMES,
} from "../../query/keys";
import { useOptionalInterviewAppearance } from "../appearance";
import { ExamReviewPane } from "../exam/ExamReviewPane";
import { safeCopyText } from "../kit/clipboard";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon as KitIcon } from "../kit/Icon";
import { SkeletonRows } from "../kit/MotionFeedback";
import {
  usePublishActiveSessionBar,
  type ActiveSessionBarState,
} from "../layout/ActiveSessionBarContext";
import { useIsMobile } from "../mobile/useMobileViewport";
import { usePackCapabilities } from "../packCapabilities";
import { QuestionPeekPane } from "../study-pane/QuestionPeekPane";
import { SplitResizeHandle } from "../study-pane/SplitResizeHandle";
import { StudySplitPane } from "../study-pane/StudySplitPane";
import { InlineExamTaskCard } from "../tasks/InlineExamTaskCard";
import { useTaskCenter } from "../tasks/TaskCenterContext";
import { useSentenceTts } from "../voice/useSentenceTts";
import "../voice/voice.css";
import {
  authoredSkillToBuiltinSpec,
  BUILTIN_SKILLS,
  getBuiltinSkill,
  mergeCoreAndPackSkills,
  packSkillToBuiltinSpec,
  resolveSkillAlias,
} from "./builtinSkills";
import { ChatConsultingDesktopStarters, ChatEmptyHero } from "./ChatEmptyHero";
import { ChatMessageThread } from "./ChatMessageThread";
import { renderChatPanel } from "./ChatPanelRenderer";
import {
  AnswerQuestion,
  ChatGithubConnectedNotice,
  ChatGuidedImportBar,
  ChatMasteryGateBanner,
  ChatOverlays,
  ChatRetestTaskBanner,
} from "./ChatWorkspaceAux";
import {
  buildPressureDirective,
  deriveHeroStageSummary,
  enMockStageNames,
  remember,
  resolveActivePack,
  restore,
  roleActions,
  type ChatPanel,
  type ChatQuestion,
  type ChatWorkspaceProps,
  type HeroStageSummary,
} from "./chatWorkspaceHelpers";
import {
  ChatMobileSplitTabs,
  ChatWorkspaceTopSlot,
  PendingStudyQuoteChip,
} from "./ChatWorkspaceTopBar";
import type { LiveTurn } from "./clientEffects";
import Composer, { type ComposerMode } from "./Composer";
import { ConditionalWorkflowBanner } from "./ConditionalWorkflowBanner";
import ContextInspector, { type InspectorTab } from "./ContextInspector";
import { ReportCard } from "./DataCards";
import { GrillProgressBar } from "./GrillProgressBar";
import { InChatBankCommitCard } from "./InChatBankCommitCard";
import { InlinePressureCard } from "./InlinePressureCard";
import { useSessionNoteController } from "./MaterialCards";
import { mockInterviewProgress } from "./mockInterview";
import MockInterviewGuide from "./MockInterviewGuide";
import {
  errorText,
  makeExamAttachment,
  positiveId,
  requestedWorkflow,
  workflows,
  type ContextAttachment,
  type ExamReviewMode,
  type ImportStagingState,
  type Message,
  type ModelOption,
  type Role,
  type Workflow,
} from "./model";
import { useReplyPresentation } from "./replyPresentation";
import { SessionInterviewChecklistBar } from "./SessionInterviewChecklistBar";
import { Card } from "./ui";
import { useChatComposerState } from "./useChatComposerState";
import { useChatExamSync } from "./useChatExamSync";
import { useChatStudyActions } from "./useChatStudyActions";
import { useChatTurnEngine } from "./useChatTurnEngine";
import { requestSessionDelete, sessionPath, sessionsPath, useConversation } from "./useConversation";
import { useImportStagingActions } from "./useImportStagingActions";
import { useRetestAndClientEffects } from "./useRetestAndClientEffects";
import { useStudyPaneController } from "./useStudyPaneController";
import "./chat.css";

function isImportParseFailure(message: Message): boolean {
  return (
    message.trace?.error_kind === "import_parse_failed" ||
    message.trace?.error_kind === "import_parse_error" ||
    message.trace?.error_kind === "vision_model_required" ||
    message.error_detail?.retryable === false
  );
}

function Conversation({
  sessionId,
  invalidId,
  liveTurn,
  renderExamConfig,
}: ChatWorkspaceProps & {
  sessionId?: number;
  invalidId: boolean;
  liveTurn: { current: LiveTurn | undefined };
}) {
  const t = useT();
  const locale = useLocale();
  const workspaceSession = useWorkspaceSession();
  const { isDeveloper, switchWorkspace, refreshSession } = workspaceSession;
  const appearanceCtx = useOptionalInterviewAppearance();
  const setThemePreference = appearanceCtx?.setPreference;
  const canInspectPrompt = canInspectPromptDiagnostics(workspaceSession);
  const english = locale === "en";
  const isMobileViewport = useIsMobile();
  const label = (zh: string, en: string) => (english ? en : zh);
  const navigate = useNavigate();
  const { key: locationKey, state: locationState } = useLocation();
  const navigationType = useNavigationType();
  const [params, setParams] = useSearchParams();
  const {
    session,
    generating,
    messages,
    liveStreamStore,
    error: readError,
    errorDetail: readErrorDetail,
    refresh,
    applyWorkflow,
    applyInterruption,
  } = useConversation(sessionId);
  const presentMessage = useReplyPresentation(session?.messages, english);
  const completedAssistantCount = useMemo(
    () => messages.filter((m) => m.role === "assistant" && m.status === "completed").length,
    [messages],
  );

  const run = session?.context.interview_workflow;
  const mockState = run?.id === "mock" ? mockInterviewProgress(run, messages) : undefined;
  const liveMockConditional =
    session?.conditional_workflow &&
    session.conditional_workflow.mode === "mock_adaptive" &&
    "step" in session.conditional_workflow &&
    session.conditional_workflow.step === run?.current
      ? session.conditional_workflow
      : undefined;
  const mockCanReanswerSameStage = Boolean(
    mockState?.phase === "ready" &&
      liveMockConditional &&
      "allow_same_stage_reanswer" in liveMockConditional &&
      liveMockConditional.allow_same_stage_reanswer,
  );
  const isMockAnswerActive = Boolean(
    run?.id === "mock" &&
      run.status === "running" &&
      (mockState?.phase === "answer" || mockCanReanswerSameStage),
  );

  const externalTopic = params.get("topic")?.trim().slice(0, 500);
  // A library handoff is an editable draft. Keep unsent free-form chat and mock answers separate.
  const draftTopic =
    !sessionId && !params.has("prompt") && !params.has("new") ? externalTopic : undefined;
  const chatDraftKey = workspaceStorageKey(
    "ia-chat-draft:" + (sessionId ?? (draftTopic ? "topic:" + draftTopic : "new")),
  );
  const activeDraftKey =
    isMockAnswerActive && run
      ? workspaceStorageKey(
          `mock-draft:${sessionId}:${run.run_id}:${run.current}:${run.step_revision}`,
        )
      : chatDraftKey;

  const [input, setInput] = useState(() => restore(activeDraftKey) || draftTopic || "");
  const currentInput = useRef(input);
  currentInput.current = input;
  const prevDraftKeyRef = useRef(activeDraftKey);
  const activeDraftKeyRef = useRef(activeDraftKey);
  activeDraftKeyRef.current = activeDraftKey;

  const active = useRef(true);
  const inFlight = useRef(false);
  const createdSession = useRef<number>();
  const pendingSend = useRef<{ signature: string; requestId: string }>();
  const mainRef = useRef<HTMLDivElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  useScrollbarGutter(mainRef, scroll);
  const composerTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const composerFileInputRef = useRef<HTMLInputElement | null>(null);
  const stickToEnd = useRef(true);
  const consumedPromptRef = useRef<string>("");
  const syncedExamBindRef = useRef<string>("");
  const reportArrivedAtRef = useRef<number | null>(null);
  const sentTurnSinceReportRef = useRef<boolean>(false);

  const [selectedRole, setLocalRole] = useState<Role | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const [palette, setPalette] = useState(params.get("palette") === "1");
  const [inspectorOpen, setInspectorOpen] = useState(
    () => canInspectPrompt && (params.get("memory") === "1" || params.get("inspector") === "1"),
  );
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("prompt");
  const [inspectedMessageId, setInspectedMessageId] = useState<number>();
  const [mockPressureWidgetOpen, setMockPressureWidgetOpen] = useState(false);
  const [mockIntroOpen, setMockIntroOpen] = useState(false);
  const [panel, setPanel] = useState<ChatPanel>();
  const [question, setQuestion] = useState<ChatQuestion>();
  const [replaceWorkflow, setReplaceWorkflow] = useState<Workflow>();
  const [benchmarkRevision, setBenchmarkRevision] = useState(0);
  const [hiddenReports, setHiddenReports] = useState<number[]>([]);
  const [copiedMessageId, setCopiedMessageId] = useState<number | null>(null);
  const [copyFailedMessageId, setCopyFailedMessageId] = useState<number | null>(null);
  const [pendingFiles, setPendingFiles] = useState<File[]>([]);
  const [stagingOverride, setStagingOverride] = useState<ImportStagingState | undefined>(undefined);
  const [commitCardOpen, setCommitCardOpen] = useState(false);
  const [uploadingImport, setUploadingImport] = useState(false);
  const [reviewMode, setReviewMode] = useState<ExamReviewMode>("direct");
  const [openedReportId, setOpenedReportId] = useState<number | undefined>(undefined);
  const [paneHighlightOrder, setPaneHighlightOrder] = useState<number | null>(null);
  const [boundExamTitle, setBoundExamTitle] = useState<string>("");
  const [splitDismissed, setSplitDismissed] = useState<boolean>(false);

  useEffect(() => {
    setOpenedReportId(undefined);
    setPaneHighlightOrder(null);
    setSplitDismissed(false);
  }, [sessionId]);
  const fromExamSend = Boolean(
    (locationState as { fromExamSend?: boolean } | null)?.fromExamSend,
  );
  const [mobileSplitTab, setMobileSplitTab] = useState<"report" | "chat">(
    params.has("report") && !params.has("prompt") && !fromExamSend ? "report" : "chat",
  );
  const [voiceCallOpen, setVoiceCallOpen] = useState<boolean>(false);
  const [voiceMockDuration, setVoiceMockDuration] = useState<number>(30);
  const [audioMessageId, setAudioMessageId] = useState<number | null>(null);

  const removeQuery = useCallback(
    (...keys: string[]) => {
      if (!keys.some((key) => params.has(key))) return;
      const next = new URLSearchParams(params);
      keys.forEach((key) => next.delete(key));
      setParams(next, { replace: true });
    },
    [params, setParams],
  );

  const put = useCallback(
    (value: string) => {
      setInput(value);
      remember(activeDraftKey, value);
    },
    [activeDraftKey],
  );

  const {
    thinkingMode,
    handleChangeThinkingMode,
    pressure,
    interruptEnabled,
    updatePressure,
    updateInterruptEnabled,
    activeSkills,
    activeSkill,
    skillParamsById,
    handleSelectSkill,
    handleRemoveSkill,
    handleClearSkill,
    handleChangeSkillParam,
    authorizedFolder,
    pendingFolderPayload,
    folderAuthorizing,
    handleAuthorizeFolder,
    handleRevokeFolder,
    contextAttachments,
    unpinnedHistory,
    handleAddContext,
    updateContextLabel,
    handleRemoveContext,
    handleTogglePinContext,
    clearPendingFolderPayload,
    clearEphemeralContexts,
    resetForExplicitNew,
  } = useChatComposerState({
    sessionId,
    session,
    messages,
    activeDraftKey,
    activeDraftKeyRef,
    activeRef: active,
    composerTextareaRef,
    english,
    setError,
    put,
  });

  const {
    githubConnectedNotice,
    setGithubConnectedNotice,
    retestTaskId,
    retestTaskMeta,
    retestLaunching,
    retestError,
    handleLaunchBoundRetest,
    dispatchChatClientEffects,
  } = useRetestAndClientEffects({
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
  });

  const packsQuery = useAppQuery(packsListQuery());
  const chatOnboardQuery = useAppQuery({
    queryKey: queryKeys.onboardingState(),
    queryFn: ({ signal }) => api.get<OnboardingStatePayload>("/onboarding/state", signal),
    staleTime: STALE_TIMES.meta,
  });
  const heroQuery = useAppQuery({
    ...chatHeroQuery(),
    enabled: !sessionId,
  });
  const authoredSkillsQuery = useAppQuery(settingsAuthoredSkillsQuery());
  const refetchAuthoredSkills = authoredSkillsQuery.refetch;
  useEffect(() => {
    if (typeof window === "undefined") return;
    const onCtxChange = () => {
      void refetchAuthoredSkills();
    };
    window.addEventListener("interview-context-changed", onCtxChange);
    return () => window.removeEventListener("interview-context-changed", onCtxChange);
  }, [refetchAuthoredSkills]);

  const packCatalog: PackSummary[] = useMemo(
    () => (Array.isArray(packsQuery.data?.packs) ? packsQuery.data.packs : []),
    [packsQuery.data],
  );
  const defaultPackId = packsQuery.data?.default_pack_id || "ai-engineering";
  const heroWs = heroQuery.data?.dash?.workspace;
  const onboardWs = chatOnboardQuery.data?.workspace;
  const workspacePackHint: { packId?: string; industryKey?: string } = {
    packId: (heroWs?.pack_id ?? onboardWs?.pack_id ?? undefined) || undefined,
    industryKey: (heroWs?.industry_key ?? onboardWs?.industry_key ?? undefined) || undefined,
  };
  const sessionPackIdRaw = (session?.context as Record<string, unknown> | undefined)
    ?.pinned_pack_id;
  const sessionPackId =
    typeof sessionPackIdRaw === "string" && sessionPackIdRaw ? sessionPackIdRaw : undefined;
  const activePack = resolveActivePack(
    packCatalog,
    sessionPackId ?? workspacePackHint.packId,
    workspacePackHint.industryKey,
    defaultPackId,
  );
  const availableSkills = useMemo(
    () =>
      mergeCoreAndPackSkills(
        BUILTIN_SKILLS,
        (activePack?.skills ?? []).map((ps) => packSkillToBuiltinSpec({ ...ps, pack_id: activePack?.id })),
        (authoredSkillsQuery.data?.items ?? []).map((wsSkill) => authoredSkillToBuiltinSpec(wsSkill)),
      ),
    [activePack, authoredSkillsQuery.data?.items],
  );

  const lastMessage = messages[messages.length - 1];
  const previousReplyModel =
    lastMessage?.status === "interrupted" || lastMessage?.status === "failed"
      ? lastMessage.model_id?.trim()
      : undefined;
  const sessionModelId =
    session?.id === sessionId
      ? session?.context?.active_model_id?.trim() || previousReplyModel
      : undefined;
  // The catalogue can load before history. Its initial default must not
  // override a different model when the session arrives.
  const [modelChoice, setModelChoice] = useState<{ history?: string; model: ModelOption | null }>();
  const selectedModel = modelChoice?.history === sessionModelId ? (modelChoice?.model ?? null) : null;

  const heroStage: HeroStageSummary = useMemo(
    () => deriveHeroStageSummary(heroQuery.data),
    [heroQuery.data],
  );

  const activeMasteryGate = session?.context?.study_mastery ?? null;
  const caps = usePackCapabilities({
    onboarding: chatOnboardQuery.data,
    packId: sessionPackId ?? workspacePackHint.packId,
    industryKey: workspacePackHint.industryKey,
  });
  const repoScanAllowed = caps.canRepoScan;
  const devicesQuery = useAppQuery({
    ...devicesListQuery(),
    enabled: caps.hydrated && repoScanAllowed,
  });
  const liveDevices = useMemo(
    () => (repoScanAllowed ? (devicesQuery.data?.items ?? []).filter(isLiveDevice) : []),
    [devicesQuery.data?.items, repoScanAllowed],
  );
  const liveDeviceOnline = liveDevices.length > 0;

  const chatTts = useSentenceTts({ speed: pressure === "stress" ? 1.12 : 1.0 });
  const speakingMessageId = chatTts.state.active ? audioMessageId : null;
  const stopSpeech = chatTts.bargeInStop;
  useEffect(() => {
    stopSpeech();
    setAudioMessageId(null);
  }, [sessionId, locale, stopSpeech]);

  const {
    tasks: allWorkspaceTasks,
    chatTaskBindings,
    bindTaskToChat,
    setTaskCompactInChat,
    rebindUnscopedTasks,
    openDrawer: openTaskCenter,
  } = useTaskCenter();
  const currentSessionKey = sessionId != null ? String(sessionId) : "new";
  const sessionTasks = allWorkspaceTasks.filter(
    (task) =>
      task.source === "background_task" &&
      task.kind === "ai_live_exam" &&
      (chatTaskBindings[task.id]?.sessionKey === currentSessionKey ||
        (sessionId != null && task.origin_session_id === sessionId)),
  );
  const activeSessionExamTasks = sessionTasks.filter(
    (task) => task.status === "queued" || task.status === "running",
  );
  const hasActiveExamTask = activeSessionExamTasks.length > 0;
  const activeHandoffTasks = activeSessionExamTasks.filter((task) =>
    Boolean(chatTaskBindings[task.id]?.handoffNotice),
  );

  const latest = [...messages]
    .reverse()
    .find((message) => message.role === "assistant" && message.status === "completed");
  const inspectedMessage =
    (inspectedMessageId != null
      ? messages.find((message) => message.id === inspectedMessageId)
      : undefined) ?? latest;

  const report = positiveId(params.get("report"));
  const prevReportParamRef = useRef<number | undefined>(report);
  useEffect(() => {
    if (report !== prevReportParamRef.current) {
      prevReportParamRef.current = report;
      if (report) setOpenedReportId(undefined);
    }
  }, [report]);
  const activeReportId =
    openedReportId ??
    report ??
    (!splitDismissed && session?.context.active_exam_id
      ? positiveId(String(session.context.active_exam_id))
      : undefined);
  const isSplitExamOpen = Boolean(activeReportId);
  const hasMountedExamContext = contextAttachments.some(
    (c) => c.kind === "exam" || c.kind === "exam_question",
  );
  const reports = [
    ...new Set([...(report ? [report] : []), ...(session?.exam_reports ?? [])]),
  ].filter((id) => !hiddenReports.includes(id) && id !== activeReportId);
  const externalPrompt = params.get("prompt")?.trim().slice(0, 4000);
  const promptNeedsModel = Boolean(externalPrompt && sessionModelId && !selectedModel);
  const externalFocusOrder = positiveId(params.get("focus"));
  const externalRubricCriterion = params.get("rubric")?.trim().slice(0, 200) || null;
  const externalSkill = params.get("skill");
  const linkedWorkflow = workflows.find((item) => item.id === externalSkill);
  const externalQuestion = positiveId(params.get("question"));
  const queryPanel: ChatPanel | undefined =
    params.get("kind") === "jd" ? { intent: "jd" } : undefined;
  const visiblePanel = panel ?? queryPanel;
  const unavailable = invalidId || (!!sessionId && (!session || session.status !== "active"));

  const hasMockRun = run?.id === "mock";
  const hasActiveMockRun = hasMockRun && run.status !== "completed";
  const showMockIntro =
    (!run || run.status === "completed") && (linkedWorkflow?.id === "mock" || mockIntroOpen);
  const isPracticePanel =
    visiblePanel?.intent === "practice" ||
    visiblePanel?.intent === "quiz" ||
    visiblePanel?.intent === "questions" ||
    visiblePanel?.intent === "exam" ||
    selectedRole === "exam";
  const composerMode: ComposerMode =
    isMockAnswerActive || showMockIntro || (hasActiveMockRun && !isPracticePanel)
      ? "mock"
      : isPracticePanel
        ? "practice"
        : "chat";

  const isMinimalEmpty =
    !sessionId &&
    !invalidId &&
    messages.length === 0 &&
    !report &&
    !params.has("study_note") &&
    !visiblePanel &&
    !showMockIntro &&
    sessionTasks.length === 0;

  const {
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
  } = useStudyPaneController({
    params,
    setParams,
    navigate,
    sessionId,
    isMobileViewport,
    isSplitExamOpen,
    canRepoScan: caps.hydrated && caps.canRepoScan,
    inspectorOpen,
    setInspectorOpen,
    composerTextareaRef,
  });

  function openInspector(tab: InspectorTab, messageId?: number) {
    if (!canInspectPrompt) return;
    if (messageId != null) setInspectedMessageId(messageId);
    setInspectorTab(tab);
    setInspectorOpen(true);
  }

  function closeInspector() {
    setInspectorOpen(false);
    removeQuery("memory", "inspector");
  }

  function open(intent: ChatPanel["intent"], topic?: string, focus?: number) {
    stickToEnd.current = true;
    setMockIntroOpen(false);
    setPanel({ intent, topic, focus });
  }

  function showRole(role: Role | null) {
    setLocalRole(role);
    if (role) open(roleActions[role]);
  }

  function handleModeChange(next: ComposerMode) {
    if (next === "mock") {
      setPanel(undefined);
      if (selectedRole === "exam") setLocalRole(null);
      setMockIntroOpen(true);
      return;
    }
    setMockIntroOpen(false);
    removeQuery("skill");
    if (next === "practice") {
      open(sessionId ? "practice" : "questions");
      return;
    }
    if (selectedRole === "exam") setLocalRole(null);
    if (
      visiblePanel?.intent === "practice" ||
      visiblePanel?.intent === "quiz" ||
      visiblePanel?.intent === "questions" ||
      visiblePanel?.intent === "exam"
    ) {
      setPanel(undefined);
    }
  }

  const {
    perform,
    ensureSession,
    moveTo,
    sendTo,
    sendMessage,
    closeExamPane,
    handleAskFromExamPane,
    handleQuoteFromExamPane,
    updateWorkflow,
    start,
    send,
    changeReply,
    hasRecoverableUpload,
    retryLastFailedUpload,
    restoreLastFailedUpload,
  } = useChatTurnEngine({
    sessionId,
    session,
    messages,
    run,
    isMockAnswerActive,
    unavailable,
    generating,
    busy,
    setBusy,
    setError,
    english,
    params,
    removeQuery,
    navigate,
    refresh,
    applyWorkflow,
    applyInterruption,
    liveTurn,
    activeRef: active,
    inFlightRef: inFlight,
    createdSessionRef: createdSession,
    pendingSendRef: pendingSend,
    stickToEndRef: stickToEnd,
    activeDraftKeyRef,
    sentTurnSinceReportRef,
    syncedExamBindRef,
    activeDraftKey,
    input,
    setInput,
    put,
    selectedRole,
    showRole,
    selectedModel,
    sessionModelId,
    thinkingMode,
    pressure,
    interruptEnabled,
    activeSkills,
    availableSkills,
    skillParamsById,
    authorizedFolder,
    pendingFolderPayload,
    folderAuthorizing,
    contextAttachments,
    unpinnedHistory,
    pendingFiles,
    setPendingFiles,
    setUploadingImport,
    setStagingOverride,
    pendingStudyQuote,
    setPendingStudyQuote,
    wantsStudySplit,
    loadedStudyNote,
    studySectionParam,
    wantsQuestionPeek,
    loadedQuestionPeek,
    activeReportId,
    report,
    externalTopic,
    setPaneHighlightOrder,
    setOpenedReportId,
    reviewMode,
    setSplitDismissed,
    setMobileSplitTab,
    onAddContext: handleAddContext,
    composerTextareaRef,
    setPalette,
    setMockIntroOpen,
    setReplaceWorkflow,
    visiblePanel,
    setPanel,
    activeSessionExamTasks,
    setTaskCompactInChat,
    rebindUnscopedTasks,
    clearSkillsAfterSend: handleClearSkill,
    clearPendingFolderAfterSend: clearPendingFolderPayload,
    clearEphemeralContextsAfterSend: clearEphemeralContexts,
  });

  const activeStaging = stagingOverride ?? session?.context?.interview_import;

  const {
    patchImportStaging,
    handleSelectImportQuestion,
    handleAdvanceImportQuestion,
    handleStartImportGrill,
    handleStartImportMock,
    handleToggleSelectCurrentImport,
    handleOpenCommitCard,
  } = useImportStagingActions({
    sessionId,
    activeStaging,
    busy,
    generating,
    unavailable,
    english,
    availableSkills,
    selectedModel,
    activeRef: active,
    stickToEndRef: stickToEnd,
    setStagingOverride,
    setCommitCardOpen,
    sendMessage,
    start,
  });

  const {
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
  } = useChatStudyActions({
    sessionId,
    createdSessionRef: createdSession,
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
    selectedModelId: selectedModel?.id,
    rebindUnscopedTasks,
    stickToEndRef: stickToEnd,
    stopSpeech,
    setAudioMessageId,
    setPanel,
    setError,
  });

  // Sync draft when switching between normal chat and per-step mock answer draft
  useEffect(() => {
    if (prevDraftKeyRef.current !== activeDraftKey) {
      prevDraftKeyRef.current = activeDraftKey;
      setInput(restore(activeDraftKey) || draftTopic || "");
    }
  }, [activeDraftKey, draftTopic]);

  // Sync inspector open state with InterviewShell topbar button
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.dispatchEvent !== "function") return;
    window.dispatchEvent(
      new CustomEvent("interview-prompt-inspector-state", { detail: { open: inspectorOpen } }),
    );
  }, [inspectorOpen]);

  useEffect(() => {
    active.current = true;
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
      active.current = false;
      window.removeEventListener("interview-memory-open", openPromptInspector);
      window.removeEventListener("interview-prompt-inspector-toggle", togglePromptInspector);
      window.dispatchEvent(
        new CustomEvent("interview-prompt-inspector-state", { detail: { open: false } }),
      );
    };
  }, [canInspectPrompt, navigate]);

  useEffect(() => {
    setStagingOverride(undefined);
    setPendingFiles([]);
    setCommitCardOpen(false);
  }, [sessionId]);

  useEffect(() => {
    if (session?.context?.interview_import) {
      setStagingOverride(undefined);
      if (session.context.interview_import.show_commit_card) {
        setCommitCardOpen(true);
      }
    }
  }, [session?.context?.interview_import]);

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
    createdSession.current = undefined;
    pendingSend.current = undefined;
  }, [chatDraftKey, explicitNew, locationKey, navigationType, resetForExplicitNew]);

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
  }, [queryMemory, canInspectPrompt, navigate, params]);
  useEffect(() => {
    if (queryPalette) setPalette(true);
  }, [queryPalette]);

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
  }, [externalQuestion]);

  useChatExamSync({
    sessionId,
    session,
    report,
    activeReportId,
    boundExamTitle,
    externalFocusOrder,
    externalRubricCriterion,
    externalPrompt,
    fromExamSend,
    promptNeedsModel,
    unavailable,
    generating,
    busy,
    english,
    selectedModelId: selectedModel?.id,
    reviewMode,
    isMockAnswerActive,
    activeDraftKey,
    activeDraftKeyRef,
    currentInputRef: currentInput,
    activeRef: active,
    syncedExamBindRef,
    reportArrivedAtRef,
    sentTurnSinceReportRef,
    consumedPromptRef,
    setSplitDismissed,
    setPaneHighlightOrder,
    setMobileSplitTab,
    onAddContext: handleAddContext,
    removeQuery,
    sendMessage,
    put,
  });

  const contentRef = useRef<HTMLDivElement>(null);
  const scrollRafRef = useRef<number | null>(null);
  const lastScrollTopRef = useRef(0);
  const lastScrollHeightRef = useRef(0);
  const lastUpIntentMsRef = useRef(0);
  const touchStartYRef = useRef<number | null>(null);

  const canNestedContainerScrollUp = useCallback(
    (target: EventTarget | null, boundary: HTMLElement): boolean => {
      let node: Element | null = target instanceof Element ? target : null;
      while (node && node !== boundary) {
        if (node.scrollHeight > node.clientHeight + 2 && node.scrollTop > 0) {
          const ov = typeof window !== "undefined" ? window.getComputedStyle(node).overflowY : "";
          if (ov === "auto" || ov === "scroll" || ov === "overlay") {
            return true;
          }
        }
        node = node.parentElement;
      }
      return false;
    },
    [],
  );

  const scheduleScrollToBottom = useCallback(() => {
    if (!stickToEnd.current) return;
    if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
      if (scrollRafRef.current !== null) return;
      scrollRafRef.current = window.requestAnimationFrame(() => {
        scrollRafRef.current = null;
        const el = scroll.current;
        if (!el || !stickToEnd.current) return;
        el.scrollTop = el.scrollHeight;
        lastScrollTopRef.current = el.scrollTop;
        lastScrollHeightRef.current = el.scrollHeight;
      });
    } else {
      const el = scroll.current;
      if (el) {
        el.scrollTop = el.scrollHeight;
        lastScrollTopRef.current = el.scrollTop;
        lastScrollHeightRef.current = el.scrollHeight;
      }
    }
  }, []);

  useEffect(() => {
    const contentEl = contentRef.current;
    if (!contentEl || typeof ResizeObserver !== "function") return;
    const observer = new ResizeObserver(() => {
      if (stickToEnd.current) {
        scheduleScrollToBottom();
      }
    });
    observer.observe(contentEl);
    return () => {
      observer.disconnect();
      if (scrollRafRef.current !== null && typeof window !== "undefined") {
        window.cancelAnimationFrame(scrollRafRef.current);
        scrollRafRef.current = null;
      }
    };
  }, [scheduleScrollToBottom]);

  useEffect(() => {
    const element = scroll.current;
    if (!element) return;
    if (isMinimalEmpty) {
      element.scrollTop = 0;
      lastScrollTopRef.current = 0;
      stickToEnd.current = true;
    } else if (stickToEnd.current) {
      scheduleScrollToBottom();
    }
  }, [
    isMinimalEmpty,
    messages.length,
    generating?.id,
    visiblePanel?.intent,
    visiblePanel?.focus,
    run?.revision,
    question?.id,
    report,
    scheduleScrollToBottom,
  ]);

  const MAX_CHAT_UPLOAD_FILES = 20;
  const MAX_CHAT_UPLOAD_BYTES = 20 * 1024 * 1024;

  function handleAddFiles(incoming: File[]) {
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
  }

  function handleRemoveFile(index: number) {
    setPendingFiles((prev) => prev.filter((_, idx) => idx !== index));
  }

  function pickQuestion(title: string, id?: number) {
    if (id) {
      setQuestion({ id, title });
      stickToEnd.current = true;
    } else {
      put("请带我练习「" + title + "」。先说明这项练习考察什么，再给我一道题。");
    }
  }

  const renderPanel = (activePanel: ChatPanel, reply?: Message) =>
    renderChatPanel({
      activePanel,
      reply,
      sessionId,
      messages,
      latest,
      externalTopic,
      benchmarkRevision,
      unavailable,
      generating,
      selectedModelId: selectedModel?.id,
      english,
      t,
      renderExamConfig,
      setPanel,
      removeQuery,
      bindTaskToChat,
      stickToEndRef: stickToEnd,
      setBenchmarkRevision,
      pickQuestion,
      openStudyPane,
      sendMessage,
    });

  const showMockGuide = hasMockRun || showMockIntro;
  const mockGuideRun = hasActiveMockRun
    ? run
    : showMockIntro
      ? undefined
      : hasMockRun
        ? run
        : undefined;

  const mockGuideElement = showMockGuide ? (
    <MockInterviewGuide
      key={`${mockGuideRun?.run_id ?? "intro"}:${mockGuideRun?.step_revision ?? 0}`}
      run={mockGuideRun}
      messages={messages}
      busy={busy || unavailable}
      canConverge={Boolean(
        liveMockConditional?.can_converge ||
          liveMockConditional?.transition === "CONVERGE_TO_REPORT",
      )}
      pressure={pressure}
      onOpenPressure={() => setMockPressureWidgetOpen((cur) => !cur)}
      onFocusComposer={() => composerTextareaRef.current?.focus?.()}
      onCloseIntro={
        !mockGuideRun
          ? () => {
              setMockIntroOpen(false);
              removeQuery("skill");
            }
          : undefined
      }
      start={() => void start("mock", externalTopic)}
      send={(purpose, content) =>
        run
          ? sendMessage(
              purpose === "mock_question"
                ? buildPressureDirective(content, english, pressure, interruptEnabled)
                : content,
              "interviewer",
              { modelId: selectedModel?.id, mock: { run, purpose } },
            )
          : Promise.resolve(false)
      }
      update={updateWorkflow}
      retry={(message) => void changeReply(message, "retry")}
    />
  ) : null;

  const mockStageIndex = run ? Math.min(run.current, 5) : 0;
  const mockStageName = run
    ? english
      ? (enMockStageNames[mockStageIndex] ?? run.steps[mockStageIndex] ?? "")
      : (run.steps[mockStageIndex] ?? "")
    : "";

  async function copyReplyText(messageId: number, content: string) {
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
  }

  function handleToggleMessageTts(messageId: number, spokenText: string) {
    if (speakingMessageId === messageId) {
      chatTts.bargeInStop();
      setAudioMessageId(null);
      return;
    }
    chatTts.unlockAudio();
    setAudioMessageId(messageId);
    void chatTts.speakOnce(spokenText, locale === "en");
  }

  const sessionNote = useSessionNoteController({
    sessionId: session?.id === sessionId ? sessionId : undefined,
    completedAssistantCount,
    generating: Boolean(generating),
    disabled: Boolean(
      unavailable ||
        (workspaceSession.activeWorkspace || getWorkspace()) === "demo" ||
        workspaceSession.demoReadonly ||
        onboardWs?.is_demo,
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
  }, [availableSkills, english, handleSelectSkill, put]);

  const handleHeaderPodcast = useCallback(() => {
    put(
      english
        ? "Synthesize my current weak spots and project evidence into an 8-minute dual-host commute podcast."
        : "请把本轮薄弱考点与项目证据合成为一期 8 分钟双人通勤播客（面试官追问 + 架构师拆解）。",
    );
    composerTextareaRef.current?.focus?.();
  }, [english, put]);

  const handleHeaderVoiceCompanion = useCallback(() => {
    navigate(sessionId ? `/voice?session=${sessionId}` : "/voice");
  }, [navigate, sessionId]);

  const canDeleteCurrentSession = Boolean(
    sessionId &&
      (workspaceSession.activeWorkspace || getWorkspace()) !== "demo" &&
      !workspaceSession.demoReadonly &&
      !onboardWs?.is_demo,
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

  function openVoicePractice() {
    chatTts.bargeInStop();
    setAudioMessageId(null);
    setVoiceCallOpen(true);
  }

  function handleStartBattlegroundMock(duration: 15 | 30 | 45) {
    setVoiceMockDuration(duration);
    openVoicePractice();
  }

  function handleOpenContextAttachment(att: ContextAttachment) {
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
  }

  const showTopBar = Boolean(
    (isSplitExamOpen && activeReportId) ||
      hasMountedExamContext ||
      (!isMinimalEmpty && (!isMobileViewport || isStudySplitOpen)) ||
      (isMobileViewport &&
        !isStudySplitOpen &&
        Boolean(sessionNote?.error || (sessionNote?.conflict && sessionNote?.noteId))),
  );

  const pendingStudyQuoteChip = pendingStudyQuote ? (
    <PendingStudyQuoteChip
      quote={pendingStudyQuote}
      english={english}
      onClear={() => setPendingStudyQuote(null)}
    />
  ) : isQuestionPeekOpen && loadedQuestionPeek ? (
    <div
      className="cp-qpeek-composer-pill"
      data-testid="question-peek-composer-context"
    >
      <span>
        {label("附带当前查看题目：", "Peeking question: ")}
        {loadedQuestionPeek.short_code} · {loadedQuestionPeek.title}
      </span>
      <button
        type="button"
        aria-label={label("关闭题目预览", "Close question preview")}
        onClick={closeQuestionPeek}
      >
        <KitIcon name="close" size={12} />
      </button>
    </div>
  ) : null;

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

  return (
    <section className="ia-chat" aria-label={t("interview.workspace")}>
      <ChatMobileSplitTabs
        isSplitExamOpen={isSplitExamOpen}
        mobileSplitTab={mobileSplitTab}
        setMobileSplitTab={setMobileSplitTab}
        isStudySplitOpen={isRightSplitOpen}
        isQuestionPeekOpen={isQuestionPeekOpen}
        mobileStudyTab={mobileStudyTab}
        setMobileStudyTab={setMobileStudyTab}
        english={english}
      />
      <div
        ref={workspaceSplitRef}
        className="ia-chat-workspace"
        data-inspector-open={inspectorOpen ? "true" : "false"}
        data-split-exam={isSplitExamOpen ? "true" : "false"}
        data-split-study={isRightSplitOpen ? "true" : "false"}
        data-dragging-split={draggingStudySplit ? "true" : undefined}
        data-mobile-split-tab={mobileSplitTab}
        data-mobile-study-tab={mobileStudyTab}
        style={
          isRightSplitOpen
            ? ({ "--ia-study-chat-w": `${(chatSplitRatio * 100).toFixed(2)}%` } as CSSProperties)
            : undefined
        }
      >
        {isSplitExamOpen && activeReportId && (
          <aside className="ia-chat-exam-split" data-testid="chat-split-exam-pane">
            <ExamReviewPane
              examId={activeReportId}
              compact
              activeOrderNo={paneHighlightOrder}
              revealActive={mobileSplitTab === "report"}
              originSessionId={sessionId}
              onAskQuestion={handleAskFromExamPane}
              onQuoteQuestion={handleQuoteFromExamPane}
              onReportLoaded={(loaded) => {
                setBoundExamTitle(loaded.title);
                const formatted = makeExamAttachment(loaded.id, loaded.title, loaded.score, english);
                updateContextLabel(formatted.id, {
                  label: formatted.label,
                  subtitle: formatted.subtitle,
                  meta: formatted.meta,
                });
              }}
              onClose={() => closeExamPane()}
            />
          </aside>
        )}
        <div
          className="ia-chat-main"
          data-minimal-empty={isMinimalEmpty ? "true" : undefined}
          data-has-top-bar={showTopBar ? "true" : undefined}
          ref={mainRef}
        >
          {showTopBar && (
            <ChatWorkspaceTopSlot
              isSplitExamOpen={isSplitExamOpen}
              hasMountedExamContext={hasMountedExamContext}
              reviewMode={reviewMode}
              setReviewMode={setReviewMode}
              isMinimalEmpty={isMinimalEmpty}
              isMobileViewport={isMobileViewport}
              isStudySplitOpen={isStudySplitOpen}
              english={english}
              title={session?.title || t("interview.heading")}
              firstPrompt={messages.find((message) => message.role === "user")?.content}
              messageCount={messages.length}
              turnCount={completedAssistantCount}
              canClearChat={canClearStudyChat}
              clearingChat={clearingStudyChat}
              onClearChat={handleClearStudyChat}
              canSynthesizeNote={canSynthesizeStudyNote}
              synthesizingNote={synthesizingNote}
              onSynthesizeNote={() => handleSynthesizeStudyNote()}
              sessionNote={sessionNote}
              onOpenNote={(url) => navigate(url)}
              onStudy={toggleStudySplit}
              onIntake={handleHeaderIntake}
              onPodcast={handleHeaderPodcast}
              onVoiceCompanion={handleHeaderVoiceCompanion}
              onDeleteSession={handleHeaderDeleteSession}
            />
          )}
          <div
            className={`ia-chat-scroll${isMinimalEmpty ? " is-minimal-empty" : ""}`}
            ref={scroll}
            onWheel={(event) => {
              const el = event.currentTarget;
              if (
                event.deltaY < 0 &&
                el.scrollHeight > el.clientHeight + 2 &&
                !canNestedContainerScrollUp(event.target, el)
              ) {
                stickToEnd.current = false;
                lastUpIntentMsRef.current =
                  typeof performance !== "undefined" ? performance.now() : Date.now();
              }
            }}
            onTouchStart={(event) => {
              touchStartYRef.current = event.touches[0]?.clientY ?? null;
            }}
            onTouchMove={(event) => {
              const el = event.currentTarget;
              const startY = touchStartYRef.current;
              const curY = event.touches[0]?.clientY;
              if (
                startY !== null &&
                curY !== undefined &&
                curY - startY > 6 &&
                el.scrollHeight > el.clientHeight + 2 &&
                !canNestedContainerScrollUp(event.target, el)
              ) {
                stickToEnd.current = false;
                lastUpIntentMsRef.current =
                  typeof performance !== "undefined" ? performance.now() : Date.now();
              }
            }}
            onScroll={(event) => {
              const element = event.currentTarget;
              const prevTop = lastScrollTopRef.current;
              const prevHeight = lastScrollHeightRef.current;
              const curTop = element.scrollTop;
              const curHeight = element.scrollHeight;
              lastScrollTopRef.current = curTop;
              lastScrollHeightRef.current = curHeight;
              const distFromBottom = curHeight - element.clientHeight - curTop;
              const heightShrank = prevHeight > 0 && curHeight < prevHeight - 2;
              const nowMs =
                typeof performance !== "undefined" ? performance.now() : Date.now();
              if (!heightShrank && curTop < prevTop - 2 && distFromBottom > 24) {
                stickToEnd.current = false;
                lastUpIntentMsRef.current = nowMs;
              } else if (distFromBottom < 48 && nowMs - lastUpIntentMsRef.current > 160) {
                stickToEnd.current = true;
              }
            }}
          >
            <div className="ia-chat-content" ref={contentRef}>
              {session?.context?.archived_message_count ? (
                <p className="ia-archive-notice" role="status" data-testid="archived-chat-notice">
                  <KitIcon name="history" size={16} />
                  {label(
                    `此前 ${session.context.archived_message_count} 条消息已归档。会话摘要已保留，原文已删除。`,
                    `${session.context.archived_message_count} earlier messages archived. The summary was kept and the original messages were deleted.`,
                  )}
                </p>
              ) : null}

              {(session?.active_mode === "mock" || session?.active_mode === "interview") && (
                <ConditionalWorkflowBanner
                  activeMode={session.active_mode}
                  workflowRun={run}
                  liveConditional={session.conditional_workflow}
                  disabled={busy || !!generating || unavailable}
                  isDeveloper={isDeveloper}
                  onExitMode={() =>
                    void perform(async () => {
                      await api.patch(sessionPath(session.id), { active_mode: "free" });
                      await moveTo(session.id);
                    })
                  }
                />
              )}

              {(session?.grill_state || session?.context?.grill_state)?.active && (
                <GrillProgressBar
                  grillState={(session?.grill_state || session?.context?.grill_state)!}
                  disabled={busy || !!generating || unavailable}
                  onExitGrill={() => {
                    if (!session) return;
                    void perform(async () => {
                      await sendTo(session.id, "退出 grill", "coach", {
                        actionOverride: "explain",
                        modelId: selectedModel?.id,
                      });
                      await moveTo(session.id);
                    });
                  }}
                />
              )}

              {activeMasteryGate?.active && (
                <ChatMasteryGateBanner
                  gate={activeMasteryGate}
                  english={english}
                  onOpenProgress={() =>
                    openStudyPane({ noteId: activeMasteryGate.note_id, tab: "srs" })
                  }
                />
              )}

              {activeStaging?.items?.length ? (
                <SessionInterviewChecklistBar
                  staging={activeStaging}
                  busy={busy || !!generating || unavailable}
                  hidePostImportActions={Boolean(
                    sessionId &&
                      latest &&
                      !generating &&
                      !unavailable &&
                      !activeStaging.committed_at,
                  )}
                  onSelectQuestion={(idx, item) => void handleSelectImportQuestion(idx, item)}
                  onOpenCommitCard={() => void handleOpenCommitCard()}
                  onStartGrill={() => void handleStartImportGrill()}
                  onStartMock={() => void handleStartImportMock()}
                />
              ) : null}

              {mockGuideRun && mockGuideElement}

              {mockPressureWidgetOpen && (
                <InlinePressureCard
                  pressure={pressure}
                  onPressureChange={updatePressure}
                  interruptEnabled={interruptEnabled}
                  onInterruptEnabledChange={updateInterruptEnabled}
                />
              )}

              {retestTaskId ? (
                <ChatRetestTaskBanner
                  retestTaskId={retestTaskId}
                  retestTaskMeta={retestTaskMeta}
                  retestError={retestError}
                  retestLaunching={retestLaunching}
                  english={english}
                  onLaunch={() => void handleLaunchBoundRetest()}
                  onDismiss={() => removeQuery("retest_task_id")}
                />
              ) : null}

              {githubConnectedNotice ? (
                <ChatGithubConnectedNotice
                  english={english}
                  onFillPrompt={() => {
                    setGithubConnectedNotice(false);
                    setInput(
                      label(
                        "列出我的 GitHub 仓库，我要导入项目",
                        "List my GitHub repositories to import",
                      ),
                    );
                  }}
                  onDismiss={() => setGithubConnectedNotice(false)}
                />
              ) : null}

              {isMinimalEmpty && (
                <ChatEmptyHero
                  heroStage={heroStage}
                  availableSkills={availableSkills}
                  isMobileViewport={isMobileViewport}
                  isConsulting={caps.isConsulting}
                  english={english}
                  handleSelectSkill={handleSelectSkill}
                  put={put}
                  composerTextareaRef={composerTextareaRef}
                />
              )}

              {invalidId && (
                <p role="alert">
                  {t("interview.conversation.invalid")}{" "}
                  <Link to="/chat?new=1">{t("interview.conversation.new")}</Link>
                </p>
              )}
              {readError && (
                <ErrorNotice
                  error={readErrorDetail ?? readError}
                  onRetry={() => void refresh().catch(() => {})}
                />
              )}
              {sessionId && !session && !readError && (
                <SkeletonRows rows={3} label={t("interview.conversation.loading")} />
              )}
              {session?.status === "ended" && (
                <div className="ia-chat-actions">
                  <p>{t("interview.conversation.ended")}</p>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void perform(async () => {
                        await api.patch(sessionPath(session.id), { status: "active" });
                        await moveTo(session.id);
                      })
                    }
                  >
                    {t("interview.conversation.resume")}
                  </button>
                </div>
              )}

              {replaceWorkflow && (
                <Card title={t("interview.workflow.replace")}>
                  <p>{t("interview.workflow.replaceHint")}</p>
                  <div className="ia-chat-actions">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        const next = replaceWorkflow;
                        setReplaceWorkflow(undefined);
                        void start(next, externalTopic, true, requestedWorkflow(input) === next);
                      }}
                    >
                      {t("interview.workflow.switch")}
                    </button>
                    <button type="button" onClick={() => setReplaceWorkflow(undefined)}>
                      {t("interview.cancel")}
                    </button>
                  </div>
                </Card>
              )}

              {isStudySplitOpen && session && messages.length === 0 && !generating && !readError && (
                <p className="cp-study-chat-empty-hint" data-testid="study-chat-empty-hint">
                  {label(
                    "当前伴学对话为空。围绕右侧精讲继续提问或划词追问，右侧「个人笔记」会持续保留。",
                    "This study chat is empty. Ask anything about the lesson or highlight text on the right; your Personal Notes stay intact.",
                  )}
                </p>
              )}

              <ChatMessageThread
                messages={messages}
                liveStreamStore={liveStreamStore}
                availableSkills={availableSkills}
                sessionId={sessionId}
                session={session}
                english={english}
                isMobileViewport={isMobileViewport}
                isStudySplitOpen={isRightSplitOpen}
                isDeveloper={isDeveloper}
                canInspectPrompt={canInspectPrompt}
                busy={busy}
                unavailable={unavailable}
                generating={generating}
                selectedModel={selectedModel}
                presentMessage={presentMessage}
                pressure={pressure}
                updatePressure={updatePressure}
                interruptEnabled={interruptEnabled}
                updateInterruptEnabled={updateInterruptEnabled}
                copiedMessageId={copiedMessageId}
                copyFailedMessageId={copyFailedMessageId}
                audioMessageId={audioMessageId}
                speakingMessageId={speakingMessageId}
                ttsState={chatTts.state}
                isImportParseFailure={isImportParseFailure}
                canRetryFailedUpload={hasRecoverableUpload}
                onRetryFailedUpload={retryLastFailedUpload}
                onRestoreFailedUpload={restoreLastFailedUpload}
                open={open}
                renderPanel={renderPanel}
                pickQuestion={pickQuestion}
                sendMessage={sendMessage}
                changeReply={changeReply}
                copyReplyText={copyReplyText}
                handleToggleMessageTts={handleToggleMessageTts}
                handleStartBattlegroundMock={handleStartBattlegroundMock}
                dispatchChatClientEffects={dispatchChatClientEffects}
                openInspector={openInspector}
                onOpenStudyQuote={handleOpenStudyQuote}
                onOpenContextAttachment={handleOpenContextAttachment}
                onOpenQuestionPeek={openQuestionPeek}
                onOpenStudyLesson={handleOpenStudyLesson}
                activeQuestionCode={isQuestionPeekOpen ? questionPeekCode : null}
                navigate={navigate}
                refresh={refresh}
              />

              {sessionId &&
              activeStaging?.items?.length &&
              latest &&
              !generating &&
              !unavailable &&
              !activeStaging.committed_at ? (
                <ChatGuidedImportBar
                  activeStaging={activeStaging}
                  busy={busy}
                  english={english}
                  onSelectQuestion={(idx, item) => void handleSelectImportQuestion(idx, item)}
                  onStartGrill={() => void handleStartImportGrill()}
                  onStartMock={() => void handleStartImportMock()}
                  onOpenCommitCard={() => void handleOpenCommitCard()}
                  onAdvanceQuestion={() => void handleAdvanceImportQuestion()}
                  onToggleSelectCurrent={() => void handleToggleSelectCurrentImport()}
                  onTryAnswering={(curItem) => {
                    put(
                      english
                        ? `Let me try answering Question ${curItem.order_no} ("${curItem.title}"): `
                        : `我来试答第 ${curItem.order_no} 题（${curItem.title}）：`,
                    );
                    composerTextareaRef.current?.focus?.();
                  }}
                />
              ) : null}

              {sessionId &&
              activeStaging?.items?.length &&
              (commitCardOpen || activeStaging.show_commit_card) ? (
                <InChatBankCommitCard
                  sessionId={sessionId}
                  staging={activeStaging}
                  onUpdated={(next) => {
                    setStagingOverride(next);
                    void refresh().catch(() => {});
                  }}
                  onStartExam={(topic) => open("exam", topic)}
                  onDismiss={() => {
                    setCommitCardOpen(false);
                    void patchImportStaging({ show_commit_card: false }).catch(() => {});
                  }}
                />
              ) : null}

              {sessionTasks.length > 0 && (
                <div className="ia-chat-live-tasks" data-testid="chat-live-exam-tasks">
                  {sessionTasks.map((task) => (
                    <InlineExamTaskCard
                      key={task.id}
                      task={task}
                      compact={Boolean(chatTaskBindings[task.id]?.compact)}
                      onToggleCompact={(next) => setTaskCompactInChat(task.id, next, { sessionId })}
                    />
                  ))}
                </div>
              )}

              {activeHandoffTasks.length > 0 && (
                <div className="ia-chat-handoff-notices">
                  {activeHandoffTasks.map((task) => (
                    <div
                      key={`handoff:${task.id}`}
                      className="cp-bg-handoff-notice"
                      role="status"
                      data-testid="exam-background-handoff-notice"
                    >
                      <span className="cp-bg-handoff-notice-text">
                        <KitIcon name="sparkles" size={14} />
                        <span>
                          {label(
                            `组卷任务「${task.title}」已转入后台继续，完成后将在消息中心与本对话通知你，你可以继续正常提问。`,
                            `Exam task "${task.title}" moved to background. You'll be notified here and in Task Center when ready.`,
                          )}
                        </span>
                      </span>
                      <button
                        type="button"
                        className="cp-task-link-btn is-accent"
                        onClick={() => openTaskCenter("active", task.id)}
                      >
                        {label("查看思考流 ↗", "View trace ↗")}
                      </button>
                    </div>
                  ))}
                </div>
              )}

              {!mockGuideRun && showMockIntro && mockGuideElement}

              {question && (
                <AnswerQuestion
                  key={question.id}
                  question={question}
                  disabled={busy || !!generating || unavailable}
                  submit={async (answer) => {
                    const ok = await sendMessage(
                      "请按这道题评价我的作答，指出正确处、缺失项和原因。\n\n题目：" +
                        question.title +
                        "\n\n我的作答：" +
                        answer,
                      "interviewer",
                      { questionId: question.id, modelId: selectedModel?.id },
                    );
                    if (ok && active.current) {
                      setQuestion(undefined);
                      removeQuery("question");
                    }
                    return ok;
                  }}
                />
              )}

              {visiblePanel && (
                <div className="ia-chat-tools">
                  {renderPanel(visiblePanel)}
                  <button
                    type="button"
                    className="ia-chat-dismiss"
                    onClick={() => {
                      setPanel(undefined);
                      removeQuery("kind");
                    }}
                  >
                    {t("interview.panel.dismiss")}
                  </button>
                </div>
              )}

              {reports.map((id) => (
                <ReportCard
                  key={id}
                  id={id}
                  close={() => {
                    setHiddenReports((current) => [...current, id]);
                    if (id === report) removeQuery("report");
                  }}
                />
              ))}

              {params.has("report") && !report && (
                <p role="alert">{t("interview.report.invalid")}</p>
              )}
              {promptNeedsModel && !unavailable && (
                <p role="status">
                  {label(
                    "已保留复盘问题，确认对话模型后会自动发送。",
                    "Your review question will be sent once the chat model is confirmed.",
                  )}
                </p>
              )}
              {error && <ErrorNotice error={error} />}
            </div>
          </div>

          {session?.active_mode === "voice_mock" ? (
            <>
              {pendingStudyQuoteChip}
              <button
                className="cp-voice-pod-launch-btn"
                type="button"
                onClick={openVoicePractice}
              >
                {label("继续口述练习 · 可打字回答", "Resume practice · voice or text")}
              </button>
            </>
          ) : (
            <Composer
              key={sessionId ?? "new"}
              input={input}
              put={put}
              role={selectedRole}
              selectRole={showRole}
              palette={palette}
              togglePalette={(visible) => {
                setPalette(visible);
                if (!visible) removeQuery("palette");
              }}
              start={(id) => void start(id)}
              open={open}
              disabled={busy || unavailable || folderAuthorizing}
              submitting={uploadingImport || busy}
              running={!!generating}
              status={
                uploadingImport
                  ? label("正在上传附件…", "Uploading attachments…")
                  : busy
                    ? t("interview.saving")
                    : undefined
              }
              send={() => void send()}
              attachments={pendingFiles}
              onAddFiles={handleAddFiles}
              onRemoveFile={handleRemoveFile}
              fileInputRef={composerFileInputRef}
              activeSkill={activeSkill}
              activeSkills={activeSkills}
              availableSkills={availableSkills}
              skillParamsById={skillParamsById}
              onSelectSkill={(skill) => handleSelectSkill(skill)}
              onRemoveSkill={handleRemoveSkill}
              onClearSkill={handleClearSkill}
              onChangeSkillParam={handleChangeSkillParam}
              authorizedFolder={authorizedFolder}
              onAuthorizeFolder={handleAuthorizeFolder}
              onRevokeFolder={handleRevokeFolder}
              folderAuthorizing={folderAuthorizing}
              contextAttachments={contextAttachments}
              onAddContext={handleAddContext}
              onRemoveContext={handleRemoveContext}
              onTogglePinContext={handleTogglePinContext}
              selectedModel={selectedModel}
              onSelectModel={(model) => setModelChoice({ history: sessionModelId, model })}
              sessionId={sessionId}
              sessionModelId={sessionModelId ?? null}
              thinkingMode={thinkingMode}
              onChangeThinkingMode={handleChangeThinkingMode}
              interrupt={() => {
                if (generating) void changeReply(generating, "interrupt");
              }}
              mode={composerMode}
              onModeChange={handleModeChange}
              pressure={pressure}
              inspectorOpen={inspectorOpen}
              inspectorTab={inspectorTab}
              examActive={visiblePanel?.intent === "exam"}
              onToggleExam={() => {
                if (visiblePanel?.intent === "exam") setPanel(undefined);
                else open("exam");
              }}
              onStartMock={() => handleModeChange("mock")}
              placeholderOverride={
                hasActiveExamTask
                  ? label(
                      "组卷正在后台流式生成，你随时可以继续发消息聊其他问题…",
                      "Exam is streaming in the background — feel free to keep asking questions…",
                    )
                  : isSplitExamOpen
                    ? label(
                        "继续追问，或从左侧引用题目 / 点下方「挂载资料」附加报告…",
                        "Ask a follow-up, quote a question on the left, or attach a report below…",
                      )
                    : undefined
              }
              activeReportId={activeReportId}
              boundExamTitle={boundExamTitle}
              mockMode={
                isMockAnswerActive && run
                  ? {
                      active: true,
                      stageIndex: mockStageIndex,
                      totalStages: run.steps.length || 6,
                      stageName: mockStageName,
                      draftSaved: Boolean(input.trim()),
                      submitLabel: mockCanReanswerSameStage
                        ? label("补充回答", "Submit follow-up")
                        : label("提交回答", "Submit answer"),
                    }
                  : undefined
              }
              hasPendingQuote={Boolean(pendingStudyQuote)}
              topSlot={pendingStudyQuoteChip}
              showPaperSwallow={isMinimalEmpty}
              textareaRef={composerTextareaRef}
              canRepoScan={caps.canRepoScan}
              canCaseExhibit={caps.canCaseExhibit}
              canPptxRedaction={caps.canPptxRedaction}
              liveDevices={liveDevices}
              onOpenStudyPane={caps.canRepoScan ? openStudyPane : undefined}
              onOpenVoiceCompanion={isMinimalEmpty ? () => navigate("/voice") : undefined}
            />
          )}
          {isMinimalEmpty && !isMobileViewport && caps.isConsulting && (
            <ChatConsultingDesktopStarters
              availableSkills={availableSkills}
              english={english}
              handleSelectSkill={handleSelectSkill}
              put={put}
              composerTextareaRef={composerTextareaRef}
            />
          )}
        </div>

        {isStudySplitOpen && (
          <>
            <SplitResizeHandle
              containerRef={workspaceSplitRef}
              ratio={chatSplitRatio}
              onRatioChange={setChatSplitRatio}
              onDraggingChange={setDraggingStudySplit}
              english={english}
            />
            <StudySplitPane
              noteId={studyNoteParamId}
              sectionId={studySectionParam}
              tab={studyTabParam}
              initialSrsFilter={studySrsFilterParam}
              initialPatchExamId={studyPatchExamParamId}
              onConsumedPatchExamParam={clearStudyPatchExamParam}
              masteryGate={activeMasteryGate}
              gateBusy={masteryGateBusy}
              onTabChange={handleStudyTabChange}
              onSelectLesson={handleSelectStudyLesson}
              onActiveSectionChange={handleStudySectionChange}
              onClose={closeStudyPane}
              onAsk={handleAskFromStudyPane}
              onStartMock={(dur) => handleStartBattlegroundMock(dur)}
              onRetest={(topic) => open("exam", topic)}
              onStartMasteryGate={handleStartMasteryGate}
              onPeekMasteryGate={handlePeekMasteryGate}
              onAbortMasteryGate={handleAbortMasteryGate}
              onProgressChanged={handleStudyProgressChanged}
              repoScanAllowed={repoScanAllowed}
              liveDeviceOnline={liveDeviceOnline}
              cloudSourceAllowed={cloudSourceAllowed}
              english={english}
              onLoadedNoteMeta={handleLoadedStudyNoteMeta}
              noteDraft={pendingNoteDraft}
              synthesizingNote={synthesizingNote}
              synthesizeNoteError={synthesizeNoteError}
              canSynthesizeFromChat={canSynthesizeStudyNote}
              onRequestSynthesizeNote={() => void handleSynthesizeStudyNote()}
              onClearNoteDraft={clearPendingNoteDraft}
            />
          </>
        )}

        {isQuestionPeekOpen && questionPeekCode && (
          <>
            <SplitResizeHandle
              containerRef={workspaceSplitRef}
              ratio={chatSplitRatio}
              onRatioChange={setChatSplitRatio}
              onDraggingChange={setDraggingStudySplit}
              english={english}
            />
            <QuestionPeekPane
              shortCode={questionPeekCode}
              sessionId={sessionId}
              english={english}
              onClose={closeQuestionPeek}
              onAnswerInChat={(title, id) => {
                pickQuestion(title, id);
                if (isMobileViewport) setMobileStudyTab("chat");
                window.requestAnimationFrame(() => composerTextareaRef.current?.focus?.());
              }}
              onOpenLesson={(noteId) => openStudyPane({ noteId, tab: "read" })}
              onRetest={(topic) => open("exam", topic)}
              onLoadedMeta={setLoadedQuestionPeek}
            />
          </>
        )}

        <ContextInspector
          open={inspectorOpen}
          tab={inspectorTab}
          onTabChange={setInspectorTab}
          onClose={closeInspector}
          inspectedMessage={inspectedMessage}
          onMemoryEvicted={() => {
            if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
              window.dispatchEvent(new Event("interview-context-changed"));
            }
          }}
        />
      </div>
      <ChatOverlays
        voiceCallOpen={voiceCallOpen}
        sessionId={sessionId}
        voiceMockDuration={voiceMockDuration}
        pressure={pressure}
        english={english}
        busy={busy || unavailable || !!generating}
        onCloseVoiceCall={(acceptedId) => {
          setVoiceCallOpen(false);
          if (acceptedId) void moveTo(acceptedId);
        }}
      />
    </section>
  );
}

export default function ChatWorkspace(props: ChatWorkspaceProps) {
  const { sessionId: raw } = useParams();
  const sessionId = positiveId(raw);
  const liveTurn = useRef<LiveTurn>();
  useEffect(() => {
    if (liveTurn.current?.sessionId !== sessionId) liveTurn.current = undefined;
  }, [sessionId]);
  return (
    <Conversation
      key={getWorkspace() + ":" + (raw ?? "new")}
      {...props}
      liveTurn={liveTurn}
      sessionId={sessionId}
      invalidId={!!raw && !sessionId}
    />
  );
}
