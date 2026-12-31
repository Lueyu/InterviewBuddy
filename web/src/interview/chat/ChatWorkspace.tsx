import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { useLocation, useNavigate, useNavigationType, useParams, useSearchParams } from "react-router-dom";
import { getWorkspace, workspaceStorageKey } from "../../api/client";
import { canInspectPromptDiagnostics, useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale, useT } from "../../i18n";
import { useScrollbarGutter } from "../../lib/useScrollbarGutter";
import { useOptionalInterviewAppearance } from "../appearance";
import { ExamReviewPane } from "../exam/ExamReviewPane";
import { SelectionAskPopover } from "../study-pane/SelectionAskPopover";
import type { ErrorLike } from "../kit/ErrorNotice";
import { useIsMobile } from "../mobile/useMobileViewport";
import { useTaskCenter } from "../tasks/TaskCenterContext";
import { CHAT_READ_ALOUD_TTS_OPTIONS, useSentenceTts } from "../voice/useSentenceTts";
import "../voice/voice.css";
import { renderChatPanel } from "./ChatPanelRenderer";
import { ChatOverlays } from "./ChatWorkspaceAux";
import { ChatMockGuideSlot, ChatWorkspaceComposerSection } from "./ChatWorkspaceComposerSection";
import {
  remember,
  restore,
  roleActions,
  type ChatPanel,
  type ChatQuestion,
  type ChatWorkspaceProps,
} from "./chatWorkspaceHelpers";
import { ChatWorkspaceSidePanes } from "./ChatWorkspaceSidePanes";
import { ChatWorkspaceThreadStage } from "./ChatWorkspaceThreadStage";
import { ChatMobileSplitTabs, ChatWorkspaceTopSlot } from "./ChatWorkspaceTopBar";
import type { LiveTurn } from "./clientEffects";
import type { ComposerMode } from "./Composer";
import type { InspectorTab } from "./ContextInspector";
import { mockInterviewProgress } from "./mockInterview";
import {
  makeExamAttachment, positiveId, workflows, type ExamReviewMode, type ImportStagingState,
  type Message, type ModelOption, type Role, type Workflow,
} from "./model";
import { useReplyPresentation } from "./replyPresentation";
import { useChatComposerState } from "./useChatComposerState";
import { useChatWorkspaceControllers } from "./useChatWorkspaceControllers";
import { useChatWorkspaceMeta } from "./useChatWorkspaceMeta";
import { useConversation } from "./useConversation";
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
  const setThemePreference = useOptionalInterviewAppearance()?.setPreference;
  const canInspectPrompt = canInspectPromptDiagnostics(workspaceSession);
  const english = locale === "en";
  const isMobileViewport = useIsMobile();
  const label = useCallback((zh: string, en: string) => (english ? en : zh), [english]);
  const navigate = useNavigate();
  const { key: locationKey, state: locationState } = useLocation();
  const navigationType = useNavigationType();
  const [params, setParams] = useSearchParams();
  const conversation = useConversation(sessionId);
  const { session, messages, generating, refresh } = conversation;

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
  const [pendingFiles, setPendingFiles] = useState<File[]>([]);
  const [stagingOverride, setStagingOverride] = useState<ImportStagingState | undefined>(undefined);
  const [commitCardOpen, setCommitCardOpen] = useState(false);
  const [uploadingImport, setUploadingImport] = useState(false);
  const [reviewMode, setReviewMode] = useState<ExamReviewMode>("direct");
  const [openedReportId, setOpenedReportId] = useState<number | undefined>(undefined);
  const [paneHighlightOrder, setPaneHighlightOrder] = useState<number | null>(null);
  const [boundExamTitle, setBoundExamTitle] = useState<string>("");
  const [splitDismissed, setSplitDismissed] = useState<boolean>(false);
  const [voiceCallOpen, setVoiceCallOpen] = useState<boolean>(false);
  const [voiceMockDuration, setVoiceMockDuration] = useState<number>(30);
  const [audioMessageId, setAudioMessageId] = useState<number | null>(null);
  useEffect(() => {
    setOpenedReportId(undefined);
    setPaneHighlightOrder(null);
    setSplitDismissed(false);
  }, [sessionId]);

  const fromExamSend = Boolean((locationState as { fromExamSend?: boolean } | null)?.fromExamSend);
  const [mobileSplitTab, setMobileSplitTab] = useState<"report" | "chat">(
    params.has("report") && !params.has("prompt") && !fromExamSend ? "report" : "chat",
  );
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

  const composerState = useChatComposerState({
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
  const retest = useRetestAndClientEffects({
    params,
    setParams,
    navigate,
    sessionId,
    messages,
    liveTurn,
    english,
    setThemePreference,
    updatePressure: composerState.updatePressure,
    updateInterruptEnabled: composerState.updateInterruptEnabled,
    switchWorkspace,
    refreshSession,
    refresh,
  });
  const {
    onboardWs,
    availableSkills,
    heroStage,
    caps,
    repoScanAllowed,
    liveDevices,
    liveDeviceOnline,
  } = useChatWorkspaceMeta({ sessionId, session });

  const lastMessage = messages[messages.length - 1];
  const previousReplyModel =
    lastMessage?.status === "interrupted" || lastMessage?.status === "failed"
      ? lastMessage.model_id?.trim()
      : undefined;
  const sessionModelId =
    session?.id === sessionId
      ? session?.context?.active_model_id?.trim() || previousReplyModel
      : undefined;
  const [modelChoice, setModelChoice] = useState<{ history?: string; model: ModelOption | null }>();
  const selectedModel =
    modelChoice?.history === sessionModelId ? (modelChoice?.model ?? null) : null;
  const activeMasteryGate = session?.context?.study_mastery ?? null;

  const chatTts = useSentenceTts({
    ...CHAT_READ_ALOUD_TTS_OPTIONS,
    speed: composerState.pressure === "stress" ? 1.12 : 1.0,
  });
  const stopSpeech = chatTts.bargeInStop;
  useEffect(() => {
    stopSpeech();
    setAudioMessageId(null);
  }, [sessionId, locale, stopSpeech]);

  const taskCenter = useTaskCenter();
  const currentSessionKey = sessionId != null ? String(sessionId) : "new";
  const sessionTasks = taskCenter.tasks.filter(
    (task) =>
      task.source === "background_task" &&
      task.kind === "ai_live_exam" &&
      (taskCenter.chatTaskBindings[task.id]?.sessionKey === currentSessionKey ||
        (sessionId != null && task.origin_session_id === sessionId)),
  );
  const activeSessionExamTasks = sessionTasks.filter(
    (task) => task.status === "queued" || task.status === "running",
  );
  const hasActiveExamTask = activeSessionExamTasks.length > 0;
  const activeHandoffTasks = activeSessionExamTasks.filter((task) =>
    Boolean(taskCenter.chatTaskBindings[task.id]?.handoffNotice),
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
  const hasMountedExamContext = composerState.contextAttachments.some(
    (c) => c.kind === "exam" || c.kind === "exam_question",
  );
  const reports = [
    ...new Set([...(report ? [report] : []), ...(session?.exam_reports ?? [])]),
  ].filter((id) => !hiddenReports.includes(id) && id !== activeReportId);
  const externalPrompt = params.get("prompt")?.trim().slice(0, 4000);
  const promptNeedsModel = Boolean(externalPrompt && sessionModelId && !selectedModel);
  const externalFocusOrder = positiveId(params.get("focus"));
  const externalRubricCriterion = params.get("rubric")?.trim().slice(0, 200) || null;
  const linkedWorkflow = workflows.find((item) => item.id === params.get("skill"));
  const externalQuestion = positiveId(params.get("question"));
  const visiblePanel = panel ?? (params.get("kind") === "jd" ? { intent: "jd" as const } : undefined);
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

  const studyPane = useStudyPaneController({
    params,
    setParams,
    navigate,
    sessionId,
    sideThreadCountInitial: session?.side_thread_count ?? 0,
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

  const { engine, activeStaging, stagingActions, studyActions, contentRef, scrollHandlers, headerMedia } =
    useChatWorkspaceControllers({
      sessionId, conversation, composerState, studyPane, taskCenter, chatTts,
      run, isMockAnswerActive, unavailable, busy, setBusy, setError, english, locale, t, label,
      params, setParams, removeQuery, navigate, locationKey, navigationType, liveTurn,
      activeRef: active, inFlightRef: inFlight, createdSessionRef: createdSession,
      pendingSendRef: pendingSend, stickToEndRef: stickToEnd, prevDraftKeyRef, activeDraftKeyRef,
      currentInputRef: currentInput, sentTurnSinceReportRef, syncedExamBindRef, reportArrivedAtRef,
      consumedPromptRef, scrollRef: scroll, composerTextareaRef, chatDraftKey, activeDraftKey,
      draftTopic, input, setInput, put, selectedRole, setLocalRole, showRole, selectedModel,
      sessionModelId, availableSkills, pendingFiles, setPendingFiles, setUploadingImport,
      stagingOverride, setStagingOverride, setCommitCardOpen, activeReportId, report,
      boundExamTitle, externalFocusOrder, externalRubricCriterion, externalPrompt, externalTopic,
      externalQuestion, fromExamSend, promptNeedsModel, reviewMode, isMinimalEmpty,
      isMobileViewport, isSplitExamOpen, hasMountedExamContext, completedAssistantCount,
      canInspectPrompt, inspectorOpen, setInspectorTab, setInspectorOpen, setPaneHighlightOrder,
      setOpenedReportId, setSplitDismissed, setMobileSplitTab, setPalette, setMockIntroOpen,
      setMockPressureWidgetOpen, setReplaceWorkflow, visiblePanel, setPanel, question, setQuestion,
      activeSessionExamTasks, audioMessageId, setAudioMessageId, setVoiceCallOpen,
      setVoiceMockDuration, workspaceActive: workspaceSession.activeWorkspace,
      demoReadonly: workspaceSession.demoReadonly, onboardIsDemo: onboardWs?.is_demo,
    });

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
      activePanel, reply, sessionId, messages, latest, externalTopic, benchmarkRevision,
      unavailable, generating, selectedModelId: selectedModel?.id, english, t, renderExamConfig,
      setPanel, removeQuery, bindTaskToChat: taskCenter.bindTaskToChat, stickToEndRef: stickToEnd,
      setBenchmarkRevision, pickQuestion, openStudyPane: studyPane.openStudyPane,
      sendMessage: engine.sendMessage,
    });

  const showMockGuide = hasMockRun || showMockIntro;
  const mockGuideRun = hasActiveMockRun ? run : showMockIntro ? undefined : hasMockRun ? run : undefined;
  const mockGuideElement = showMockGuide ? (
    <ChatMockGuideSlot
      run={run} mockGuideRun={mockGuideRun} messages={messages} busy={busy}
      unavailable={unavailable} liveMockConditional={liveMockConditional}
      pressure={composerState.pressure} interruptEnabled={composerState.interruptEnabled}
      english={english} externalTopic={externalTopic} selectedModelId={selectedModel?.id}
      composerTextareaRef={composerTextareaRef}
      setMockPressureWidgetOpen={setMockPressureWidgetOpen}
      setMockIntroOpen={setMockIntroOpen} removeQuery={removeQuery} engine={engine}
    />
  ) : null;

  return (
    <section className="ia-chat" aria-label={t("interview.workspace")}>
      <ChatMobileSplitTabs
        isSplitExamOpen={isSplitExamOpen}
        mobileSplitTab={mobileSplitTab}
        setMobileSplitTab={setMobileSplitTab}
        isStudySplitOpen={studyPane.isRightSplitOpen}
        isQuestionPeekOpen={studyPane.isQuestionPeekOpen}
        isSideQuestionOpen={studyPane.isSideQuestionOpen}
        sideThreadCount={studyPane.sideQuestion.sideThreadCount}
        onCloseSideQuestion={studyPane.sideQuestion.closeSidePane}
        mobileStudyTab={studyPane.mobileStudyTab}
        setMobileStudyTab={studyPane.setMobileStudyTab}
        english={english}
      />
      <div
        ref={studyPane.workspaceSplitRef}
        className="ia-chat-workspace"
        data-inspector-open={inspectorOpen ? "true" : "false"}
        data-split-exam={isSplitExamOpen ? "true" : "false"}
        data-split-study={studyPane.isRightSplitOpen ? "true" : "false"}
        data-dragging-split={studyPane.draggingStudySplit ? "true" : undefined}
        data-mobile-split-tab={mobileSplitTab}
        data-mobile-study-tab={studyPane.mobileStudyTab}
        style={
          studyPane.isRightSplitOpen
            ? ({ "--ia-study-chat-w": `${(studyPane.chatSplitRatio * 100).toFixed(2)}%` } as CSSProperties)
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
              onAskQuestion={engine.handleAskFromExamPane}
              onQuoteQuestion={engine.handleQuoteFromExamPane}
              onReportLoaded={(loaded) => {
                setBoundExamTitle(loaded.title);
                const formatted = makeExamAttachment(loaded.id, loaded.title, loaded.score, english);
                composerState.updateContextLabel(formatted.id, {
                  label: formatted.label, subtitle: formatted.subtitle, meta: formatted.meta,
                });
              }}
              onClose={() => engine.closeExamPane()}
            />
          </aside>
        )}
        <div
          className="ia-chat-main"
          data-minimal-empty={isMinimalEmpty ? "true" : undefined}
          data-has-top-bar={headerMedia.showTopBar ? "true" : undefined}
          ref={mainRef}
        >
          {headerMedia.showTopBar && (
            <ChatWorkspaceTopSlot
              isSplitExamOpen={isSplitExamOpen}
              hasMountedExamContext={hasMountedExamContext}
              reviewMode={reviewMode}
              setReviewMode={setReviewMode}
              isMinimalEmpty={isMinimalEmpty}
              isMobileViewport={isMobileViewport}
              isStudySplitOpen={studyPane.isStudySplitOpen}
              english={english}
              title={session?.title || t("interview.heading")}
              firstPrompt={messages.find((message) => message.role === "user")?.content}
              messageCount={messages.length}
              turnCount={completedAssistantCount}
              canClearChat={studyActions.canClearStudyChat}
              clearingChat={studyActions.clearingStudyChat}
              onClearChat={studyActions.handleClearStudyChat}
              canSynthesizeNote={studyActions.canSynthesizeStudyNote}
              synthesizingNote={studyActions.synthesizingNote}
              onSynthesizeNote={() => studyActions.handleSynthesizeStudyNote()}
              sessionNote={headerMedia.sessionNote}
              onOpenNote={(url) => navigate(url)}
              onStudy={studyPane.toggleStudySplit}
              sideThreadCount={studyPane.sideQuestion.sideThreadCount} isSideQuestionOpen={studyPane.isSideQuestionOpen} onSideQuestion={studyPane.sideQuestion.toggleSidePane}
              onIntake={headerMedia.handleHeaderIntake}
              onPodcast={headerMedia.handleHeaderPodcast}
              onVoiceCompanion={headerMedia.handleHeaderVoiceCompanion}
              onDeleteSession={headerMedia.handleHeaderDeleteSession}
            />
          )}
          <div
            className={`ia-chat-scroll${isMinimalEmpty ? " is-minimal-empty" : ""}`}
            ref={scroll}
            {...scrollHandlers}
          >
            {sessionId && messages.length > 0 && !isMinimalEmpty ? (
              <SelectionAskPopover
                containerRef={scroll} repoScanAllowed={false} liveDeviceOnline={false} cloudSourceAllowed={false}
                english={english} requireMessageAnchor excludeSelector="button, a, footer, header, textarea, input, .ia-minimal-reply-footer, .ia-chat-sources, .cp-sel-popover, .ia-chat-tools, [data-no-selection-ask='true']"
                onAsk={(ev) => studyPane.sideQuestion.openSideDraft({ anchorMessageId: ev.messageId ?? null, anchorRole: ev.messageRole ?? "assistant", quotedText: ev.quotedText })}
              />
            ) : null}
            <ChatWorkspaceThreadStage
              contentRef={contentRef} sessionId={sessionId} conversation={conversation}
              engine={engine} stagingActions={stagingActions} studyPane={studyPane}
              studyActions={studyActions} headerMedia={headerMedia} retest={retest}
              taskCenter={taskCenter} latest={latest} run={run}
              activeMasteryGate={activeMasteryGate} activeStaging={activeStaging}
              mockGuideRun={mockGuideRun} mockGuideElement={mockGuideElement}
              showMockIntro={showMockIntro} mockPressureWidgetOpen={mockPressureWidgetOpen}
              pressure={composerState.pressure} updatePressure={composerState.updatePressure}
              interruptEnabled={composerState.interruptEnabled}
              updateInterruptEnabled={composerState.updateInterruptEnabled}
              isMinimalEmpty={isMinimalEmpty} heroStage={heroStage}
              availableSkills={availableSkills} isMobileViewport={isMobileViewport}
              isConsulting={caps.isConsulting} isDeveloper={isDeveloper}
              canInspectPrompt={canInspectPrompt} english={english} t={t} label={label}
              busy={busy} unavailable={unavailable} invalidId={invalidId}
              replaceWorkflow={replaceWorkflow} setReplaceWorkflow={setReplaceWorkflow}
              input={input} externalTopic={externalTopic} selectedModel={selectedModel}
              presentMessage={presentMessage} audioMessageId={audioMessageId}
              ttsState={chatTts.state} isImportParseFailure={isImportParseFailure}
              commitCardOpen={commitCardOpen} setCommitCardOpen={setCommitCardOpen}
              setStagingOverride={setStagingOverride} sessionTasks={sessionTasks}
              activeHandoffTasks={activeHandoffTasks} question={question}
              setQuestion={setQuestion} visiblePanel={visiblePanel} setPanel={setPanel}
              renderPanel={renderPanel} reports={reports} report={report}
              setHiddenReports={setHiddenReports} params={params}
              promptNeedsModel={promptNeedsModel} error={error} activeRef={active}
              composerTextareaRef={composerTextareaRef} openInspector={openInspector}
              open={open} pickQuestion={pickQuestion}
              handleSelectSkill={composerState.handleSelectSkill} setInput={setInput}
              put={put} removeQuery={removeQuery} navigate={navigate}
            />
          </div>
          <ChatWorkspaceComposerSection
            sessionId={sessionId} session={session} generating={generating} input={input}
            put={put} selectedRole={selectedRole} showRole={showRole} palette={palette}
            setPalette={setPalette} open={open} busy={busy} unavailable={unavailable}
            uploadingImport={uploadingImport} pendingFiles={pendingFiles}
            composerFileInputRef={composerFileInputRef} composerTextareaRef={composerTextareaRef}
            composerState={composerState} engine={engine} headerMedia={headerMedia}
            studyPane={studyPane} availableSkills={availableSkills} selectedModel={selectedModel}
            sessionModelId={sessionModelId}
            onSelectModel={(model) => setModelChoice({ history: sessionModelId, model })}
            composerMode={composerMode} handleModeChange={handleModeChange}
            inspectorOpen={inspectorOpen} inspectorTab={inspectorTab} visiblePanel={visiblePanel}
            setPanel={setPanel} hasActiveExamTask={hasActiveExamTask}
            isSplitExamOpen={isSplitExamOpen} activeReportId={activeReportId}
            boundExamTitle={boundExamTitle} run={run} isMockAnswerActive={isMockAnswerActive}
            mockCanReanswerSameStage={mockCanReanswerSameStage} isMinimalEmpty={isMinimalEmpty}
            isMobileViewport={isMobileViewport} caps={caps} liveDevices={liveDevices}
            pressure={composerState.pressure} english={english} t={t} label={label}
            removeQuery={removeQuery} navigate={navigate}
          />
        </div>
        <ChatWorkspaceSidePanes
          studyPane={studyPane} studyActions={studyActions}
          handleStartBattlegroundMock={headerMedia.handleStartBattlegroundMock}
          english={english} sessionId={sessionId} isMobileViewport={isMobileViewport}
          demoReadonly={workspaceSession.demoReadonly || Boolean(onboardWs?.is_demo)}
          composerTextareaRef={composerTextareaRef} activeMasteryGate={activeMasteryGate}
          repoScanAllowed={repoScanAllowed} liveDeviceOnline={liveDeviceOnline}
          onOpenExam={(topic) => open("exam", topic)} pickQuestion={pickQuestion}
          inspectorOpen={inspectorOpen} inspectorTab={inspectorTab}
          setInspectorTab={setInspectorTab} closeInspector={closeInspector}
          inspectedMessage={inspectedMessage}
        />
      </div>
      <ChatOverlays
        voiceCallOpen={voiceCallOpen}
        sessionId={sessionId}
        voiceMockDuration={voiceMockDuration}
        pressure={composerState.pressure}
        english={english}
        busy={busy || unavailable || !!generating}
        onCloseVoiceCall={(acceptedId) => {
          setVoiceCallOpen(false);
          if (acceptedId) void engine.moveTo(acceptedId);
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
