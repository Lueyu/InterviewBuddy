import type { Dispatch, MutableRefObject, RefObject, SetStateAction } from "react";
import type { NavigateFunction, NavigationType, SetURLSearchParams } from "react-router-dom";
import type { BackgroundTaskItem } from "../../api/client";
import type { ErrorLike } from "../kit/ErrorNotice";
import type { useTaskCenter } from "../tasks/TaskCenterContext";
import type { useSentenceTts } from "../voice/useSentenceTts";
import type { BuiltinSkillSpec } from "./builtinSkills";
import type { ChatPanel, ChatQuestion } from "./chatWorkspaceHelpers";
import type { LiveTurn } from "./clientEffects";
import type { InspectorTab } from "./ContextInspector";
import type {
  ExamReviewMode,
  ImportStagingState,
  ModelOption,
  Role,
  Workflow,
  WorkflowRun,
} from "./model";
import type { useChatComposerState } from "./useChatComposerState";
import { useChatExamSync } from "./useChatExamSync";
import { useChatHeaderAndMedia } from "./useChatHeaderAndMedia";
import { useChatScrollLock } from "./useChatScrollLock";
import { useChatStudyActions } from "./useChatStudyActions";
import { useChatTurnEngine } from "./useChatTurnEngine";
import type { useConversation } from "./useConversation";
import { useChatWorkspaceEffects } from "./useChatWorkspaceEffects";
import { useImportStagingActions } from "./useImportStagingActions";
import type { useStudyPaneController } from "./useStudyPaneController";

export interface UseChatWorkspaceControllersParams {
  sessionId?: number;
  conversation: ReturnType<typeof useConversation>;
  composerState: ReturnType<typeof useChatComposerState>;
  studyPane: ReturnType<typeof useStudyPaneController>;
  taskCenter: ReturnType<typeof useTaskCenter>;
  chatTts: ReturnType<typeof useSentenceTts>;
  run?: WorkflowRun;
  isMockAnswerActive: boolean;
  unavailable: boolean;
  busy: boolean;
  setBusy: Dispatch<SetStateAction<boolean>>;
  setError: Dispatch<SetStateAction<ErrorLike>>;
  english: boolean;
  locale: string;
  t: (key: string) => string;
  label: (zh: string, en: string) => string;
  params: URLSearchParams;
  setParams: SetURLSearchParams;
  removeQuery: (...keys: string[]) => void;
  navigate: NavigateFunction;
  locationKey: string;
  navigationType: NavigationType;
  liveTurn: { current: LiveTurn | undefined };
  activeRef: MutableRefObject<boolean>;
  inFlightRef: MutableRefObject<boolean>;
  createdSessionRef: MutableRefObject<number | undefined>;
  pendingSendRef: MutableRefObject<{ signature: string; requestId: string } | undefined>;
  stickToEndRef: MutableRefObject<boolean>;
  prevDraftKeyRef: MutableRefObject<string>;
  activeDraftKeyRef: MutableRefObject<string>;
  currentInputRef: MutableRefObject<string>;
  sentTurnSinceReportRef: MutableRefObject<boolean>;
  syncedExamBindRef: MutableRefObject<string>;
  reportArrivedAtRef: MutableRefObject<number | null>;
  consumedPromptRef: MutableRefObject<string>;
  scrollRef: RefObject<HTMLDivElement>;
  composerTextareaRef: RefObject<HTMLTextAreaElement>;
  chatDraftKey: string;
  activeDraftKey: string;
  draftTopic?: string;
  input: string;
  setInput: Dispatch<SetStateAction<string>>;
  put: (value: string) => void;
  selectedRole: Role | null;
  setLocalRole: (role: Role | null) => void;
  showRole: (role: Role | null) => void;
  selectedModel: ModelOption | null;
  sessionModelId?: string;
  availableSkills: BuiltinSkillSpec[];
  pendingFiles: File[];
  setPendingFiles: Dispatch<SetStateAction<File[]>>;
  setUploadingImport: Dispatch<SetStateAction<boolean>>;
  stagingOverride: ImportStagingState | undefined;
  setStagingOverride: Dispatch<SetStateAction<ImportStagingState | undefined>>;
  setCommitCardOpen: Dispatch<SetStateAction<boolean>>;
  activeReportId?: number;
  report?: number;
  boundExamTitle: string;
  externalFocusOrder?: number;
  externalRubricCriterion: string | null;
  externalPrompt?: string;
  externalTopic?: string;
  externalQuestion?: number;
  fromExamSend: boolean;
  promptNeedsModel: boolean;
  reviewMode: ExamReviewMode;
  isMinimalEmpty: boolean;
  isMobileViewport: boolean;
  isSplitExamOpen: boolean;
  hasMountedExamContext: boolean;
  completedAssistantCount: number;
  canInspectPrompt: boolean;
  inspectorOpen: boolean;
  setInspectorTab: Dispatch<SetStateAction<InspectorTab>>;
  setInspectorOpen: Dispatch<SetStateAction<boolean>>;
  setPaneHighlightOrder: Dispatch<SetStateAction<number | null>>;
  setOpenedReportId: Dispatch<SetStateAction<number | undefined>>;
  setSplitDismissed: Dispatch<SetStateAction<boolean>>;
  setMobileSplitTab: Dispatch<SetStateAction<"report" | "chat">>;
  setPalette: Dispatch<SetStateAction<boolean>>;
  setMockIntroOpen: Dispatch<SetStateAction<boolean>>;
  setMockPressureWidgetOpen: Dispatch<SetStateAction<boolean>>;
  setReplaceWorkflow: Dispatch<SetStateAction<Workflow | undefined>>;
  visiblePanel?: ChatPanel;
  setPanel: Dispatch<SetStateAction<ChatPanel | undefined>>;
  question?: ChatQuestion;
  setQuestion: Dispatch<SetStateAction<ChatQuestion | undefined>>;
  activeSessionExamTasks: BackgroundTaskItem[];
  audioMessageId: number | null;
  setAudioMessageId: Dispatch<SetStateAction<number | null>>;
  setVoiceCallOpen: Dispatch<SetStateAction<boolean>>;
  setVoiceMockDuration: Dispatch<SetStateAction<number>>;
  workspaceActive?: string | null;
  demoReadonly?: boolean;
  onboardIsDemo?: boolean;
}

export function useChatWorkspaceControllers(p: UseChatWorkspaceControllersParams) {
  const { session, messages, generating, refresh, applyWorkflow, applyInterruption } = p.conversation;
  const { composerState, studyPane, taskCenter, chatTts } = p;

  const engine = useChatTurnEngine({
    sessionId: p.sessionId,
    session,
    messages,
    run: p.run,
    isMockAnswerActive: p.isMockAnswerActive,
    unavailable: p.unavailable,
    generating,
    busy: p.busy,
    setBusy: p.setBusy,
    setError: p.setError,
    english: p.english,
    params: p.params,
    removeQuery: p.removeQuery,
    navigate: p.navigate,
    refresh,
    applyWorkflow,
    applyInterruption,
    liveTurn: p.liveTurn,
    activeRef: p.activeRef,
    inFlightRef: p.inFlightRef,
    createdSessionRef: p.createdSessionRef,
    pendingSendRef: p.pendingSendRef,
    stickToEndRef: p.stickToEndRef,
    activeDraftKeyRef: p.activeDraftKeyRef,
    sentTurnSinceReportRef: p.sentTurnSinceReportRef,
    syncedExamBindRef: p.syncedExamBindRef,
    activeDraftKey: p.activeDraftKey,
    input: p.input,
    setInput: p.setInput,
    put: p.put,
    selectedRole: p.selectedRole,
    showRole: p.showRole,
    selectedModel: p.selectedModel,
    sessionModelId: p.sessionModelId,
    thinkingMode: composerState.thinkingMode,
    pressure: composerState.pressure,
    interruptEnabled: composerState.interruptEnabled,
    activeSkills: composerState.activeSkills,
    availableSkills: p.availableSkills,
    skillParamsById: composerState.skillParamsById,
    authorizedFolder: composerState.authorizedFolder,
    pendingFolderPayload: composerState.pendingFolderPayload,
    folderAuthorizing: composerState.folderAuthorizing,
    contextAttachments: composerState.contextAttachments,
    unpinnedHistory: composerState.unpinnedHistory,
    pendingFiles: p.pendingFiles,
    setPendingFiles: p.setPendingFiles,
    setUploadingImport: p.setUploadingImport,
    setStagingOverride: p.setStagingOverride,
    pendingStudyQuote: studyPane.pendingStudyQuote,
    setPendingStudyQuote: studyPane.setPendingStudyQuote,
    wantsStudySplit: studyPane.wantsStudySplit,
    loadedStudyNote: studyPane.loadedStudyNote,
    studySectionParam: studyPane.studySectionParam,
    wantsQuestionPeek: studyPane.wantsQuestionPeek,
    loadedQuestionPeek: studyPane.loadedQuestionPeek,
    activeReportId: p.activeReportId,
    report: p.report,
    externalTopic: p.externalTopic,
    setPaneHighlightOrder: p.setPaneHighlightOrder,
    setOpenedReportId: p.setOpenedReportId,
    reviewMode: p.reviewMode,
    setSplitDismissed: p.setSplitDismissed,
    setMobileSplitTab: p.setMobileSplitTab,
    onAddContext: composerState.handleAddContext,
    composerTextareaRef: p.composerTextareaRef,
    setPalette: p.setPalette,
    setMockIntroOpen: p.setMockIntroOpen,
    setReplaceWorkflow: p.setReplaceWorkflow,
    visiblePanel: p.visiblePanel,
    setPanel: p.setPanel,
    activeSessionExamTasks: p.activeSessionExamTasks,
    setTaskCompactInChat: taskCenter.setTaskCompactInChat,
    rebindUnscopedTasks: taskCenter.rebindUnscopedTasks,
    clearSkillsAfterSend: composerState.handleClearSkill,
    clearPendingFolderAfterSend: composerState.clearPendingFolderPayload,
    clearEphemeralContextsAfterSend: composerState.clearEphemeralContexts,
  });

  const activeStaging = p.stagingOverride ?? session?.context?.interview_import;
  const stagingActions = useImportStagingActions({
    sessionId: p.sessionId,
    activeStaging,
    busy: p.busy,
    generating,
    unavailable: p.unavailable,
    english: p.english,
    availableSkills: p.availableSkills,
    selectedModel: p.selectedModel,
    activeRef: p.activeRef,
    stickToEndRef: p.stickToEndRef,
    setStagingOverride: p.setStagingOverride,
    setCommitCardOpen: p.setCommitCardOpen,
    sendMessage: engine.sendMessage,
    start: engine.start,
  });

  const studyActions = useChatStudyActions({
    sessionId: p.sessionId,
    createdSessionRef: p.createdSessionRef,
    messages,
    generating,
    unavailable: p.unavailable,
    english: p.english,
    isMobileViewport: p.isMobileViewport,
    isStudySplitOpen: studyPane.isStudySplitOpen,
    loadedStudyNote: studyPane.loadedStudyNote,
    studyNoteParamId: studyPane.studyNoteParamId,
    studySectionParam: studyPane.studySectionParam,
    studyTabParam: studyPane.studyTabParam,
    mobileStudyTab: studyPane.mobileStudyTab,
    setMobileStudyTab: studyPane.setMobileStudyTab,
    openStudyPane: studyPane.openStudyPane,
    handleStudyTabChange: studyPane.handleStudyTabChange,
    masteryGateBusy: studyPane.masteryGateBusy,
    setMasteryGateBusy: studyPane.setMasteryGateBusy,
    params: p.params,
    setParams: p.setParams,
    navigate: p.navigate,
    refresh,
    ensureSession: engine.ensureSession,
    sendTo: engine.sendTo,
    selectedModelId: p.selectedModel?.id,
    rebindUnscopedTasks: taskCenter.rebindUnscopedTasks,
    stickToEndRef: p.stickToEndRef,
    stopSpeech: chatTts.bargeInStop,
    setAudioMessageId: p.setAudioMessageId,
    setPanel: p.setPanel,
    setError: p.setError,
  });

  useChatWorkspaceEffects({
    sessionId: p.sessionId,
    session,
    params: p.params,
    locationKey: p.locationKey,
    navigationType: p.navigationType,
    navigate: p.navigate,
    canInspectPrompt: p.canInspectPrompt,
    inspectorOpen: p.inspectorOpen,
    chatDraftKey: p.chatDraftKey,
    activeDraftKey: p.activeDraftKey,
    draftTopic: p.draftTopic,
    externalQuestion: p.externalQuestion,
    prevDraftKeyRef: p.prevDraftKeyRef,
    activeRef: p.activeRef,
    createdSessionRef: p.createdSessionRef,
    pendingSendRef: p.pendingSendRef,
    setInput: p.setInput,
    setLocalRole: p.setLocalRole,
    setInspectorTab: p.setInspectorTab,
    setInspectorOpen: p.setInspectorOpen,
    setStagingOverride: p.setStagingOverride,
    setPendingFiles: p.setPendingFiles,
    setCommitCardOpen: p.setCommitCardOpen,
    setPanel: p.setPanel,
    setQuestion: p.setQuestion,
    setPalette: p.setPalette,
    setMockIntroOpen: p.setMockIntroOpen,
    setMockPressureWidgetOpen: p.setMockPressureWidgetOpen,
    setError: p.setError,
    resetForExplicitNew: composerState.resetForExplicitNew,
  });

  useChatExamSync({
    sessionId: p.sessionId,
    session,
    report: p.report,
    activeReportId: p.activeReportId,
    boundExamTitle: p.boundExamTitle,
    externalFocusOrder: p.externalFocusOrder,
    externalRubricCriterion: p.externalRubricCriterion,
    externalPrompt: p.externalPrompt,
    fromExamSend: p.fromExamSend,
    promptNeedsModel: p.promptNeedsModel,
    unavailable: p.unavailable,
    generating,
    busy: p.busy,
    english: p.english,
    selectedModelId: p.selectedModel?.id,
    reviewMode: p.reviewMode,
    isMockAnswerActive: p.isMockAnswerActive,
    activeDraftKey: p.activeDraftKey,
    activeDraftKeyRef: p.activeDraftKeyRef,
    currentInputRef: p.currentInputRef,
    activeRef: p.activeRef,
    syncedExamBindRef: p.syncedExamBindRef,
    reportArrivedAtRef: p.reportArrivedAtRef,
    sentTurnSinceReportRef: p.sentTurnSinceReportRef,
    consumedPromptRef: p.consumedPromptRef,
    setSplitDismissed: p.setSplitDismissed,
    setPaneHighlightOrder: p.setPaneHighlightOrder,
    setMobileSplitTab: p.setMobileSplitTab,
    onAddContext: composerState.handleAddContext,
    removeQuery: p.removeQuery,
    sendMessage: engine.sendMessage,
    put: p.put,
  });

  const { contentRef, scrollHandlers } = useChatScrollLock({
    scrollRef: p.scrollRef,
    stickToEndRef: p.stickToEndRef,
    isMinimalEmpty: p.isMinimalEmpty,
    messagesLength: messages.length,
    generatingId: generating?.id,
    visiblePanelIntent: p.visiblePanel?.intent,
    visiblePanelFocus: p.visiblePanel?.focus,
    runRevision: p.run?.revision,
    questionId: p.question?.id,
    report: p.report,
  });

  const headerMedia = useChatHeaderAndMedia({
    sessionId: p.sessionId,
    session,
    completedAssistantCount: p.completedAssistantCount,
    generating,
    unavailable: p.unavailable,
    english: p.english,
    locale: p.locale,
    t: p.t,
    label: p.label,
    isMinimalEmpty: p.isMinimalEmpty,
    isMobileViewport: p.isMobileViewport,
    isSplitExamOpen: p.isSplitExamOpen,
    activeReportId: p.activeReportId,
    hasMountedExamContext: p.hasMountedExamContext,
    isStudySplitOpen: studyPane.isStudySplitOpen,
    report: p.report,
    workspaceActive: p.workspaceActive,
    demoReadonly: p.demoReadonly,
    onboardIsDemo: p.onboardIsDemo,
    availableSkills: p.availableSkills,
    composerTextareaRef: p.composerTextareaRef,
    chatTts,
    audioMessageId: p.audioMessageId,
    setAudioMessageId: p.setAudioMessageId,
    setVoiceCallOpen: p.setVoiceCallOpen,
    setVoiceMockDuration: p.setVoiceMockDuration,
    setPendingFiles: p.setPendingFiles,
    setError: p.setError,
    setSplitDismissed: p.setSplitDismissed,
    setOpenedReportId: p.setOpenedReportId,
    setPaneHighlightOrder: p.setPaneHighlightOrder,
    setMobileSplitTab: p.setMobileSplitTab,
    removeQuery: p.removeQuery,
    put: p.put,
    navigate: p.navigate,
    handleSelectSkill: composerState.handleSelectSkill,
    toggleStudySplit: studyPane.toggleStudySplit,
    openStudyPane: studyPane.openStudyPane,
  });

  return {
    engine,
    activeStaging,
    stagingActions,
    studyActions,
    contentRef,
    scrollHandlers,
    headerMedia,
  };
}
