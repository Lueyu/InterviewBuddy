import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import {
  Link,
  useLocation,
  useNavigate,
  useNavigationType,
  useParams,
  useSearchParams,
} from "react-router-dom";
import { api, getWorkspace, normalizeError, workspaceStorageKey } from "../../api/client";
import type { OnboardingStatePayload } from "../../api/auth";
import { curriculumApi } from "../../api/curriculum";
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
  STALE_TIMES,
} from "../../query/keys";
import { useOptionalInterviewAppearance } from "../appearance";
import { ExamReviewPane } from "../exam/ExamReviewPane";
import { safeCopyText } from "../kit/clipboard";
import { ChatFountainPenDoodle, WarmBrushHighlight } from "../kit/ConsoleArtwork";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon as KitIcon } from "../kit/Icon";
import { SkeletonRows } from "../kit/MotionFeedback";
import {
  usePublishActiveSessionBar,
  type ActiveSessionBarState,
} from "../layout/ActiveSessionBarContext";
import { useIsMobile } from "../mobile/useMobileViewport";
import { usePackCapabilities } from "../packCapabilities";
import { SplitResizeHandle } from "../study-pane/SplitResizeHandle";
import { StudySplitPane, type StudyNoteDraft } from "../study-pane/StudySplitPane";
import { InlineExamTaskCard } from "../tasks/InlineExamTaskCard";
import { useTaskCenter } from "../tasks/TaskCenterContext";
import { trackReportChatBounce } from "../uxTelemetry";
import { useSentenceTts } from "../voice/useSentenceTts";
import "../voice/voice.css";
import {
  BUILTIN_SKILLS,
  getBuiltinSkill,
  mergeCoreAndPackSkills,
  packSkillToBuiltinSpec,
  resolveSkillAlias,
} from "./builtinSkills";
import { ChatMessageThread } from "./ChatMessageThread";
import { ChatSessionHeader } from "./ChatSessionHeader";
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
  isActionReply,
  remember,
  resolveActivePack,
  restore,
  roleActions,
  type ChatPanel,
  type ChatQuestion,
  type ChatWorkspaceProps,
  type HeroStageSummary,
} from "./chatWorkspaceHelpers";
import type { LiveTurn } from "./clientEffects";
import Composer, { type ComposerMode } from "./Composer";
import { ConditionalWorkflowBanner } from "./ConditionalWorkflowBanner";
import ContextInspector, { type InspectorTab } from "./ContextInspector";
import {
  BenchmarkCard,
  HistoryCard,
  PlanCard,
  ProjectCard,
  QuestionSearchCard,
  ReportCard,
} from "./DataCards";
import { GrillProgressBar } from "./GrillProgressBar";
import { InChatBankCommitCard } from "./InChatBankCommitCard";
import { InlinePressureCard } from "./InlinePressureCard";
import { JdCard, MaterialCard, useSessionNoteController } from "./MaterialCards";
import { mockInterviewProgress } from "./mockInterview";
import MockInterviewGuide from "./MockInterviewGuide";
import {
  errorText,
  examConfigUrl,
  examTopic,
  materialText,
  positiveId,
  requestedWorkflow,
  workflows,
  type ActiveExamFocus,
  type ExamReviewMode,
  type ImportStagingState,
  type Message,
  type ModelOption,
  type Role,
  type StudyQuoteMeta,
  type Workflow,
} from "./model";
import { PracticeCard } from "./PracticeCards";
import { useReplyPresentation } from "./replyPresentation";
import { SessionInterviewChecklistBar } from "./SessionInterviewChecklistBar";
import { SkillIcon } from "./SkillLauncherPopover";
import { Card } from "./ui";
import { useChatComposerState } from "./useChatComposerState";
import { useChatTurnEngine } from "./useChatTurnEngine";
import { notifyHistory, requestSessionDelete, sessionPath, sessionsPath, useConversation } from "./useConversation";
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
  const { key: locationKey } = useLocation();
  const navigationType = useNavigationType();
  const [params, setParams] = useSearchParams();
  const {
    session,
    generating,
    messages,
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
  const [activeExamFocus, setActiveExamFocus] = useState<ActiveExamFocus | null>(null);
  const [boundExamTitle, setBoundExamTitle] = useState<string>("");
  const [splitDismissed, setSplitDismissed] = useState<boolean>(false);
  const [mobileSplitTab, setMobileSplitTab] = useState<"report" | "chat">(
    params.has("report") && !params.has("prompt") ? "report" : "chat",
  );
  const [voiceCallOpen, setVoiceCallOpen] = useState<boolean>(false);
  const [voiceMockDuration, setVoiceMockDuration] = useState<number>(30);
  const [audioMessageId, setAudioMessageId] = useState<number | null>(null);
  const [clearingStudyChat, setClearingStudyChat] = useState(false);
  const [synthesizingNote, setSynthesizingNote] = useState(false);
  const [pendingNoteDraft, setPendingNoteDraft] = useState<StudyNoteDraft | null>(null);
  const [synthesizeNoteError, setSynthesizeNoteError] = useState<ErrorLike>(null);
  const synthReqSeqRef = useRef(0);
  const activeStudyNoteIdRef = useRef<number | null>(null);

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
  const availableSkills = mergeCoreAndPackSkills(
    BUILTIN_SKILLS,
    (activePack?.skills ?? []).map((ps) => packSkillToBuiltinSpec({ ...ps, pack_id: activePack?.id })),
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
  const activeReportId =
    report ??
    (!splitDismissed && session?.context.active_exam_id
      ? positiveId(String(session.context.active_exam_id))
      : undefined);
  const isSplitExamOpen = Boolean(activeReportId);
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
    clearExamFocus,
    handleAskFromExamPane,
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
    activeReportId,
    report,
    externalTopic,
    activeExamFocus,
    setActiveExamFocus,
    reviewMode,
    setSplitDismissed,
    setMobileSplitTab,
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

  // Sync active exam focus & persist active_exam_id binding on session when ?report= arrives
  useEffect(() => {
    if (!activeReportId) {
      setActiveExamFocus(null);
      return;
    }
    // A URL may arrive before its session. Don't latch an empty focus while it loads.
    if (sessionId && !session) return;
    setSplitDismissed(false);
    setActiveExamFocus((prev) => {
      if (prev && prev.examId === activeReportId) {
        return boundExamTitle && prev.examTitle !== boundExamTitle
          ? { ...prev, examTitle: boundExamTitle }
          : prev;
      }
      return {
        examId: activeReportId,
        examTitle: boundExamTitle || undefined,
        orderNo:
          externalFocusOrder ??
          (session?.context.active_exam_id === activeReportId
            ? (session.context.active_question_order ?? null)
            : null),
        rubricCriterion: externalRubricCriterion,
      };
    });
  }, [
    activeReportId,
    boundExamTitle,
    externalFocusOrder,
    externalRubricCriterion,
    sessionId,
    session,
  ]);

  useEffect(() => {
    if (!sessionId || !report || unavailable) return;
    const key = `${sessionId}:${report}`;
    if (syncedExamBindRef.current === key) return;
    syncedExamBindRef.current = key;
    // A submitted tutoring turn already binds the exam and order atomically.
    if (externalPrompt || session?.context.active_exam_id === report) return;
    void api
      .patch(sessionPath(sessionId), {
        active_exam_id: report,
        active_question_order: externalFocusOrder ?? null,
      })
      .catch((err) => {
        if (active.current) setError(normalizeError(err));
      });
  }, [
    sessionId,
    report,
    externalFocusOrder,
    externalPrompt,
    session?.context.active_exam_id,
    unavailable,
  ]);

  // UX-RSI telemetry: detect fast bounce out of ?report= chat without engaging
  useEffect(() => {
    if (!report) return;
    reportArrivedAtRef.current = Date.now();
    sentTurnSinceReportRef.current = false;
    return () => {
      if (reportArrivedAtRef.current != null && !sentTurnSinceReportRef.current) {
        const elapsedMs = Date.now() - reportArrivedAtRef.current;
        if (elapsedMs >= 500 && elapsedMs <= 20_000) {
          trackReportChatBounce(report, elapsedMs);
        }
      }
      reportArrivedAtRef.current = null;
    };
  }, [report]);

  const selectedModelId = selectedModel?.id;

  // A report may arrive before its model, session or draft. Check readiness after
  // each render and consume the signature before dispatch so re-renders cannot resend it.
  useEffect(() => {
    if (!externalPrompt || promptNeedsModel || unavailable || generating || busy) return;
    const sig = JSON.stringify([
      sessionId,
      report,
      externalFocusOrder,
      externalRubricCriterion,
      externalPrompt,
    ]);
    if (consumedPromptRef.current === sig) return;
    consumedPromptRef.current = sig;
    removeQuery("prompt", "focus", "rubric");
    setMobileSplitTab("chat");
    const targetExamId = report ?? activeReportId;
    if (targetExamId) {
      setActiveExamFocus({
        examId: targetExamId,
        examTitle: boundExamTitle || undefined,
        orderNo: externalFocusOrder ?? null,
        rubricCriterion: externalRubricCriterion,
      });
    }
    void sendMessage(externalPrompt, "coach", {
      modelId: selectedModelId,
      examReview: targetExamId
        ? {
            examId: targetExamId,
            examOrderNo: externalFocusOrder ?? null,
            reviewMode,
            rubricCriterion: externalRubricCriterion,
          }
        : undefined,
    }).then((accepted) => {
      if (
        !accepted &&
        active.current &&
        !isMockAnswerActive &&
        consumedPromptRef.current === sig &&
        activeDraftKeyRef.current === activeDraftKey &&
        !currentInput.current
      ) {
        put(externalPrompt);
      }
    });
  }, [
    externalPrompt,
    promptNeedsModel,
    unavailable,
    generating,
    busy,
    sessionId,
    report,
    externalFocusOrder,
    externalRubricCriterion,
    removeQuery,
    activeReportId,
    sendMessage,
    selectedModelId,
    reviewMode,
    boundExamTitle,
    isMockAnswerActive,
    activeDraftKey,
    put,
  ]);

  const latestMsg = messages[messages.length - 1];
  const lastReplyText = latestMsg?.content;
  const lastTimelineTick = `${latestMsg?.process_timeline?.length ?? 0}:${latestMsg?.trace?.reasoning?.length ?? 0}:${latestMsg?.trace?.stage ?? ""}`;
  useEffect(() => {
    const element = scroll.current;
    if (!element) return;
    if (isMinimalEmpty) {
      element.scrollTop = 0;
      stickToEnd.current = true;
    } else if (stickToEnd.current) {
      element.scrollTop = element.scrollHeight;
    }
  }, [
    isMinimalEmpty,
    messages.length,
    lastReplyText,
    lastTimelineTick,
    visiblePanel?.intent,
    visiblePanel?.focus,
    run?.revision,
    question?.id,
    report,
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

  function renderPanel(activePanel: ChatPanel, reply?: Message) {
    const { intent, topic, focus } = activePanel;
    switch (intent) {
      case "exam": {
        const subject = examTopic(topic) ?? externalTopic;
        return (
          <div className="ia-chat-output">
            {renderExamConfig ? (
              renderExamConfig({
                sessionId,
                topic: subject,
                onDismiss: () => {
                  setPanel(undefined);
                  removeQuery("kind");
                },
                onLiveExamStarted: (task) => {
                  bindTaskToChat(task.id, sessionId);
                  setPanel(undefined);
                  removeQuery("kind");
                  stickToEnd.current = true;
                },
              })
            ) : (
              <Card title={t("interview.exam.config")}>
                <Link to={examConfigUrl(sessionId, subject)}>{t("interview.exam.configure")}</Link>
              </Card>
            )}
          </div>
        );
      }
      case "benchmark":
        return <BenchmarkCard key={benchmarkRevision} />;
      case "history":
        return <HistoryCard sessionId={sessionId} />;
      case "plan":
        return <PlanCard sessionId={sessionId} practice={pickQuestion} />;
      case "questions":
        return <QuestionSearchCard content={topic ?? ""} select={pickQuestion} />;
      case "jd":
        return (
          <JdCard
            initial={materialText(topic)}
            onSaved={() => setBenchmarkRevision((current) => current + 1)}
          />
        );
      case "import":
        return <MaterialCard initial={materialText(topic)} sessionId={sessionId} />;
      case "flashcard":
        return (
          <Card
            title={label(
              "艾宾浩斯 SRS 抽查已收口至精读分屏",
              "SRS Spaced Review Moved to Study Split Pane",
            )}
          >
            <p>
              {label(
                "旧版内联闪卡已退役。现在可在右侧精读画布中按 5 阶艾宾浩斯曲线复习全部到期卡，或直接发起闭卷 3 问通关。",
                "Legacy inline flashcards have been retired. Use the right-hand SRS panel for 5-stage spaced repetition and 3-question mastery gates.",
              )}
            </p>
            <button
              type="button"
              className="ia-chat-primary"
              data-testid="open-srs-from-flashcard-bridge-btn"
              onClick={() => openStudyPane({ tab: "srs", srsFilter: "due" })}
            >
              {label("打开今日到期 SRS 抽查 →", "Open Due SRS Cards →")}
            </button>
          </Card>
        );
      case "project":
        return (
          <ProjectCard
            choose={(id, title) =>
              void sendMessage(
                "请结合「" +
                  title +
                  "」的项目资料，帮我用 STAR 梳理本人贡献。明确还需要我补充哪些事实。",
                "resume",
                { projectId: id, modelId: selectedModel?.id },
              )
            }
          />
        );
      case "practice":
      case "quiz":
        if (isActionReply(focus ? messages.find((item) => item.id === focus) : (reply ?? latest))) {
          return (
            <p>
              {label(
                "请在知识讲解下选择练习，操作回执不能用来出题。",
                "Choose a lesson to practice. Action receipts cannot be used as questions.",
              )}
            </p>
          );
        }
        return sessionId ? (
          <PracticeCard
            key={`${sessionId}:${focus ?? reply?.id ?? latest?.id ?? "pending"}`}
            sessionId={sessionId}
            focus={focus ?? reply?.id ?? latest?.id}
            kind={intent === "quiz" ? "quiz" : "explain"}
            disabled={unavailable || !!generating}
          />
        ) : (
          <Card
            title={
              intent === "quiz" ? t("interview.practice.quiz") : t("interview.practice.explain")
            }
          >
            <p>{t("interview.practice.hint")}</p>
          </Card>
        );
    }
  }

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

  const activeStudyNoteId = loadedStudyNote?.id ?? null;
  activeStudyNoteIdRef.current = activeStudyNoteId;

  useEffect(() => {
    synthReqSeqRef.current += 1;
    setSynthesizingNote(false);
    setPendingNoteDraft(null);
    setSynthesizeNoteError(null);
  }, [activeStudyNoteId]);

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
      chatTts.bargeInStop();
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
          modelId: selectedModel?.id,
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

      stickToEnd.current = true;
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
    const sid = sessionId ?? createdSession.current;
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
    const sid = sessionId ?? createdSession.current;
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

  return (
    <section className="ia-chat" aria-label={t("interview.workspace")}>
      {isSplitExamOpen && (
        <div
          className="ia-split-mobile-tabs"
          role="tablist"
          aria-label={label("复盘视图切换", "Review view switcher")}
        >
          <button
            type="button"
            role="tab"
            aria-selected={mobileSplitTab === "report"}
            className={`ia-split-mobile-tab${mobileSplitTab === "report" ? " is-active" : ""}`}
            onClick={() => setMobileSplitTab("report")}
          >
            {label("诊断报告", "Report")}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mobileSplitTab === "chat"}
            className={`ia-split-mobile-tab${mobileSplitTab === "chat" ? " is-active" : ""}`}
            onClick={() => setMobileSplitTab("chat")}
          >
            {label("AI 精讲对话", "AI Tutor Chat")}
          </button>
        </div>
      )}
      {isStudySplitOpen && (
        <div
          className="cp-study-mobile-tabs"
          role="tablist"
          aria-label={label("精读视图切换", "Study view switcher")}
        >
          <button
            type="button"
            role="tab"
            aria-selected={mobileStudyTab === "chat"}
            data-testid="mobile-study-tab-chat"
            className={`cp-study-mobile-tab${mobileStudyTab === "chat" ? " is-active" : ""}`}
            onClick={() => setMobileStudyTab("chat")}
          >
            {label("AI 精讲对话", "AI Tutor Chat")}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mobileStudyTab === "study"}
            data-testid="mobile-study-tab-reader"
            className={`cp-study-mobile-tab${mobileStudyTab === "study" ? " is-active" : ""}`}
            onClick={() => setMobileStudyTab("study")}
          >
            {label("教材精读", "Curriculum")}
          </button>
        </div>
      )}
      <div
        ref={workspaceSplitRef}
        className="ia-chat-workspace"
        data-inspector-open={inspectorOpen ? "true" : "false"}
        data-split-exam={isSplitExamOpen ? "true" : "false"}
        data-split-study={isStudySplitOpen ? "true" : "false"}
        data-dragging-split={draggingStudySplit ? "true" : undefined}
        data-mobile-split-tab={mobileSplitTab}
        data-mobile-study-tab={mobileStudyTab}
        style={
          isStudySplitOpen
            ? ({ "--ia-study-chat-w": `${(chatSplitRatio * 100).toFixed(2)}%` } as CSSProperties)
            : undefined
        }
      >
        {isSplitExamOpen && activeReportId && (
          <aside className="ia-chat-exam-split" data-testid="chat-split-exam-pane">
            <ExamReviewPane
              examId={activeReportId}
              compact
              activeOrderNo={activeExamFocus?.orderNo ?? null}
              revealActive={mobileSplitTab === "report"}
              originSessionId={sessionId}
              onAskQuestion={handleAskFromExamPane}
              onReportLoaded={(loaded) => setBoundExamTitle(loaded.title)}
              onClose={() => clearExamFocus(true)}
            />
          </aside>
        )}
        <div
          className="ia-chat-main"
          data-minimal-empty={isMinimalEmpty ? "true" : undefined}
          data-has-top-bar={
            (isSplitExamOpen && activeReportId) ||
            (!isMinimalEmpty && (!isMobileViewport || isStudySplitOpen)) ||
            (isMobileViewport && !isStudySplitOpen && Boolean(sessionNote?.error || (sessionNote?.conflict && sessionNote?.noteId)))
              ? "true"
              : undefined
          }
          ref={mainRef}
        >
          {((isSplitExamOpen && activeReportId) ||
            (!isMinimalEmpty && (!isMobileViewport || isStudySplitOpen)) ||
            (isMobileViewport && !isStudySplitOpen && Boolean(sessionNote?.error || (sessionNote?.conflict && sessionNote?.noteId)))) && (
            <div className="ia-chat-top-slot">
              {isSplitExamOpen && activeReportId && (
                <div className="ia-tutor-mode-bar" data-testid="exam-tutor-mode-bar">
                  <div className="ia-tutor-bound-pill">
                    <KitIcon name="target" size={13} />
                    <span>
                      {label(
                        `已绑定考试${boundExamTitle ? ` · ${boundExamTitle}` : ""}`,
                        `Bound Exam${boundExamTitle ? ` · ${boundExamTitle}` : ""}`,
                      )}
                    </span>
                  </div>
                  <div
                    className="ia-tutor-mode-pills"
                    role="group"
                    aria-label={label("AI 精讲教学模式", "AI Tutor teaching mode")}
                  >
                    {(
                      [
                        { id: "direct" as const, zh: "直讲精解", en: "Direct" },
                        { id: "socratic" as const, zh: "苏格拉底引导", en: "Socratic" },
                        { id: "interviewer" as const, zh: "面试官追问", en: "Interviewer" },
                      ]
                    ).map((m) => (
                      <button
                        key={m.id}
                        type="button"
                        aria-pressed={reviewMode === m.id}
                        className={`ia-tutor-mode-pill${reviewMode === m.id ? " is-active" : ""}`}
                        onClick={() => setReviewMode(m.id)}
                      >
                        {label(m.zh, m.en)}
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {!isMinimalEmpty && (!isMobileViewport || isStudySplitOpen) && (
                <ChatSessionHeader
                  mobile={isMobileViewport}
                  english={english}
                  title={session?.title || t("interview.heading")}
                  firstPrompt={messages.find((message) => message.role === "user")?.content}
                  studyOpen={isStudySplitOpen}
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
              {isMobileViewport && !isStudySplitOpen && sessionNote?.error && (
                <div className="cp-session-note-error cp-mobile-note-banner" role="alert" data-testid="mobile-session-note-error">
                  <KitIcon name="alert" size={14} />
                  <span>{sessionNote.error}</span>
                </div>
              )}
              {isMobileViewport && !isStudySplitOpen && !sessionNote?.error && sessionNote?.conflict && sessionNote.noteId && (
                <div className="cp-session-note-conflict cp-mobile-note-banner" role="status" data-testid="mobile-session-note-conflict">
                  <KitIcon name="history" size={14} />
                  <span>
                    {label(
                      "检测到并发手改，本次已存为冲突草稿。",
                      "Concurrent edit detected; saved as draft.",
                    )}
                  </span>
                  <button
                    type="button"
                    className="cp-session-note-conflict-link"
                    onClick={() => navigate(sessionNote.viewNoteUrl)}
                  >
                    {label("查看", "View")}
                  </button>
                </div>
              )}
            </div>
          )}
          <div
            className={`ia-chat-scroll${isMinimalEmpty ? " is-minimal-empty" : ""}`}
            ref={scroll}
            onScroll={(event) => {
              const element = event.currentTarget;
              stickToEnd.current =
                element.scrollHeight - element.clientHeight - element.scrollTop < 96;
            }}
          >
            <div className="ia-chat-content">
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

              {isMinimalEmpty &&
                (() => {
                  const isColdStart =
                    heroStage.loaded &&
                    !heroStage.hasProjects &&
                    !heroStage.hasJd &&
                    !heroStage.todayTask &&
                    !heroStage.hasHistory &&
                    heroStage.evidenceTotal === 0;
                  const profileResolved = resolveSkillAlias("profile", availableSkills);
                  const profileSkill =
                    profileResolved.skill ?? getBuiltinSkill("grill", availableSkills);
                  const planSkill = getBuiltinSkill("plan", availableSkills);
                  const drillResolved = resolveSkillAlias("drill", availableSkills);
                  const drillSkill = drillResolved.skill;
                  return (
                    <section
                      className="ia-minimal-hero cp-v5-empty-hero ib-v32-airy-empty-hero"
                      data-testid="minimal-chat-hero"
                      data-hero-stage={
                        !heroStage.loaded ? "loading" : isColdStart ? "cold_start" : "personalized"
                      }
                      aria-label={label("开始对话", "Start conversation")}
                    >
                      <ChatFountainPenDoodle compact={isMobileViewport} />
                      <h1 className="ib-v32-empty-greeting">
                        <span className="ib-v32-greeting-wrap">
                          {!isMobileViewport && <WarmBrushHighlight />}
                          <span>
                            {caps.isConsulting
                              ? label(
                                  isMobileViewport
                                    ? "今天想练哪一道 Case？"
                                    : "今天想练哪一道商业案例或 PEI 追问？",
                                  isMobileViewport
                                    ? "Which case shall we drill aloud?"
                                    : "Which business case or PEI story shall we practice today?",
                                )
                              : label(
                                  isMobileViewport
                                    ? "今天想练哪一段项目？"
                                    : "今天想练哪一段项目或追问？",
                                  isMobileViewport
                                    ? "Which project shall we drill aloud?"
                                    : "What project or follow-up shall we practice today?",
                                )}
                          </span>
                        </span>
                      </h1>
                      {isMobileViewport && (
                        <>
                          <p className="ib-v33-mob-empty-sub">
                            {caps.isConsulting
                              ? label(
                                  "选一个商业问题，按假设先行与 MECE 拆解口述思路。",
                                  "Pick a business problem and structure your answer hypothesis-first.",
                                )
                              : label(
                                  "说说项目里最难的一次取舍，为什么这样选？",
                                  "Talk through a tough decision and why you made it.",
                                )}
                          </p>
                          {caps.isConsulting && (
                            <div
                              className="ib-v33-mob-hero-pills"
                              data-testid="consulting-starter-cards"
                            >
                              <button
                                type="button"
                                data-testid="consulting-starter-mece"
                                onClick={() => {
                                  const caseSk = availableSkills.find((sk) => sk.id === "case");
                                  const prompt = label(
                                    "请作为咨询面试官，带我演练一道 MECE 盈利能力案例模拟题。",
                                    "Act as a consulting interviewer and run a MECE profitability case with me.",
                                  );
                                  if (caseSk) handleSelectSkill(caseSk, prompt);
                                  else put(prompt);
                                  composerTextareaRef.current?.focus();
                                }}
                              >
                                <span>{label("MECE 盈利案例", "MECE Case")}</span>
                              </button>
                              <button
                                type="button"
                                data-testid="consulting-starter-sizing"
                                onClick={() => {
                                  put(
                                    label(
                                      "请给我出一道 Market Sizing 市场规模估算题，并逐层追问我的假设口径与心算核对。",
                                      "Give me a Market Sizing estimation case and challenge my assumptions and math.",
                                    ),
                                  );
                                  composerTextareaRef.current?.focus();
                                }}
                              >
                                <span>{label("Market Sizing", "Market Sizing")}</span>
                              </button>
                              <button
                                type="button"
                                data-testid="consulting-starter-pei"
                                onClick={() => {
                                  const peiSk = availableSkills.find((sk) => sk.id === "pei");
                                  const prompt = label(
                                    "请作为 MBB 面试官，围绕我的团队领导力经历进行 PEI 深度追问。",
                                    "Run a deep PEI leadership probe on one of my team impact stories.",
                                  );
                                  if (peiSk) handleSelectSkill(peiSk, prompt);
                                  else put(prompt);
                                  composerTextareaRef.current?.focus();
                                }}
                              >
                                <span>{label("PEI 领导力", "PEI Probe")}</span>
                              </button>
                            </div>
                          )}
                        </>
                      )}

                      {isColdStart ? (
                        <button
                          type="button"
                          className="cp-hero-cold-cta ib-v32-subtle-intake-link"
                          data-testid="empty-hero-profile-cta"
                          onClick={() => {
                            if (profileSkill) {
                              handleSelectSkill(profileSkill, undefined, profileResolved.defaultParams);
                            }
                          }}
                        >
                          <SkillIcon icon={caps.isConsulting ? "book-open" : "folder-git"} size={14} />
                          <span>
                            {caps.isConsulting
                              ? label(
                                  "粘贴简历或商业案例，30 秒建档 →",
                                  "Paste a resume or case highlight to build your dossier →",
                                )
                              : label(
                                  "粘贴简历或选一个目标岗位，30 秒建档 →",
                                  "Paste a resume or pick a role to build your profile →",
                                )}
                          </span>
                        </button>
                      ) : (
                        (heroStage.todayTask || heroStage.topGap) && (
                          <button
                            type="button"
                            className="cp-hero-prep-capsule ib-v32-prep-capsule"
                            data-testid="empty-hero-prep-capsule"
                            onClick={() => {
                              if (heroStage.todayTask && planSkill) {
                                handleSelectSkill(
                                  planSkill,
                                  english
                                    ? `Let's start today's prep task: ${heroStage.todayTask.title}`
                                    : `开始今日备战任务：${heroStage.todayTask.title}`,
                                );
                              } else if (heroStage.topGap && drillSkill) {
                                handleSelectSkill(
                                  drillSkill,
                                  english
                                    ? `Run a targeted weakness drill on ${heroStage.topGap.name}`
                                    : `针对我当前薄弱项「${heroStage.topGap.name}」进行专项突破`,
                                  drillResolved.defaultParams,
                                );
                              }
                            }}
                          >
                            <span className="cp-hero-capsule-dot" aria-hidden="true" />
                            <span className="cp-hero-capsule-text">
                              {heroStage.todayTask
                                ? `${heroStage.todayTask.title}${heroStage.todayTask.est_minutes ? ` · ${heroStage.todayTask.est_minutes}m` : ""}`
                                : heroStage.topGap
                                  ? `${heroStage.topGap.name}${heroStage.topGap.level != null && heroStage.topGap.target_level != null ? ` (L${heroStage.topGap.level} → L${heroStage.topGap.target_level})` : ""}`
                                  : ""}
                            </span>
                            <span className="cp-hero-capsule-arrow" aria-hidden="true">
                              →
                            </span>
                          </button>
                        )
                      )}
                    </section>
                  );
                })()}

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
                sessionId={sessionId}
                session={session}
                english={english}
                isMobileViewport={isMobileViewport}
                isStudySplitOpen={isStudySplitOpen}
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

          {(() => {
            const pendingStudyQuoteChip = pendingStudyQuote ? (
              <div className="cp-study-quote-chip" data-testid="study-composer-quote-chip">
                <div className="cp-study-quote-chip-main">
                  <span className="cp-study-quote-chip-tag">
                    {pendingStudyQuote.action === "explain_with_live_source"
                      ? label("本机源码联动", "Live Source")
                      : pendingStudyQuote.action === "ask_diagram_node"
                        ? label("架构图节点", "Diagram Node")
                        : label("教材摘录", "Excerpt")}
                  </span>
                  <span className="cp-study-quote-chip-text" title={pendingStudyQuote.quotedText}>
                    {pendingStudyQuote.codeRef?.path
                      ? `${pendingStudyQuote.codeRef.path}${pendingStudyQuote.codeRef.symbol ? ` · ${pendingStudyQuote.codeRef.symbol}` : ""} — `
                      : ""}
                    {pendingStudyQuote.quotedText}
                  </span>
                </div>
                <button
                  type="button"
                  className="cp-study-quote-chip-clear"
                  data-testid="study-composer-quote-clear"
                  aria-label={label("移除摘录引用", "Remove excerpt")}
                  onClick={() => setPendingStudyQuote(null)}
                >
                  <KitIcon name="close" size={14} />
                </button>
              </div>
            ) : null;
            return session?.active_mode === "voice_mock" ? (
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
                    : activeExamFocus
                      ? label(
                          activeExamFocus.orderNo
                            ? `针对第 ${activeExamFocus.orderNo} 题继续追问，或使用语音…`
                            : `直接问整场考试的复盘问题，或点选任意题目精讲…`,
                          activeExamFocus.orderNo
                            ? `Ask follow-ups on question ${activeExamFocus.orderNo}, or use voice…`
                            : `Ask about this exam, or choose any question…`,
                        )
                      : undefined
                }
                activeExamFocus={activeExamFocus}
                onReturnToExamReport={
                  isSplitExamOpen && activeReportId ? () => setMobileSplitTab("report") : undefined
                }
                onClearExamFocus={activeExamFocus ? () => clearExamFocus() : undefined}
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
            );
          })()}
          {isMinimalEmpty && !isMobileViewport && caps.isConsulting && (
            <div className="cp-hero-below-stack">
              <div
                className="ib-v32-empty-pills ib-v32-below-composer-pills"
                data-testid="consulting-starter-cards"
              >
                {[
                  {
                    id: "mece",
                    skillId: "case",
                    zh: "MECE 盈利能力案例模拟",
                    en: "MECE Profitability Case",
                    promptZh: "请作为管理咨询面试官，带我演练一道 MECE 盈利能力案例模拟题：一家连锁零售品牌近两季度利润率下滑 4%，请引导我结构化拆解。",
                    promptEn: "Act as a consulting interviewer and lead a MECE profitability case on a retail chain whose margin dropped 4%.",
                  },
                  {
                    id: "sizing",
                    skillId: "case",
                    zh: "Market Sizing 市场规模估算",
                    en: "Market Sizing Estimation",
                    promptZh: "请给我出一道贴近咨询面试难度的 Market Sizing 市场规模估算题，重点考察我的假设树拆解与心算核对。",
                    promptEn: "Give me a realistic Market Sizing case and challenge my top-down assumptions and math.",
                  },
                  {
                    id: "pei",
                    skillId: "pei",
                    zh: "PEI 领导力深度追问",
                    en: "PEI Leadership Deep Dive",
                    promptZh: "请作为 MBB 面试官，围绕我推动跨团队项目落地的经历开展 PEI 领导力深度追问，层层核查个人贡献。",
                    promptEn: "Conduct a deep PEI behavioral probe on my cross-functional leadership story.",
                  },
                  {
                    id: "pyramid",
                    skillId: null,
                    zh: "商业复盘与金字塔表达",
                    en: "Business Synthesis & Pyramid",
                    promptZh: "请给我一个商业决策场景，训练我的高管汇报与金字塔表达（结论先行 + 3 点论据 + 风险退路）。",
                    promptEn: "Give me an executive synthesis scenario to practice Pyramid Principle delivery (conclusion first, 3 pillars, risks).",
                  },
                ].map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className="ib-v32-quick-pill"
                    data-testid={`consulting-starter-${item.id}`}
                    onClick={() => {
                      const matchedSkill = item.skillId
                        ? availableSkills.find((sk) => sk.id === item.skillId)
                        : undefined;
                      const prompt = label(item.promptZh, item.promptEn);
                      if (matchedSkill) handleSelectSkill(matchedSkill, prompt);
                      else put(prompt);
                      composerTextareaRef.current?.focus();
                    }}
                  >
                    <span>{label(item.zh, item.en)}</span>
                  </button>
                ))}
              </div>
            </div>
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
              onClearNoteDraft={() => {
                setPendingNoteDraft(null);
                setSynthesizeNoteError(null);
              }}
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
