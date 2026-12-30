import type { Dispatch, RefObject, SetStateAction } from "react";
import type { NavigateFunction } from "react-router-dom";
import type { PairedDeviceItem } from "../../api/devices";
import { Icon as KitIcon } from "../kit/Icon";
import type { BuiltinSkillSpec } from "./builtinSkills";
import { ChatConsultingDesktopStarters } from "./ChatEmptyHero";
import { buildPressureDirective, enMockStageNames, type ChatPanel } from "./chatWorkspaceHelpers";
import { PendingStudyQuoteChip } from "./ChatWorkspaceTopBar";
import Composer, { type ComposerMode } from "./Composer";
import type { InspectorTab } from "./ContextInspector";
import MockInterviewGuide from "./MockInterviewGuide";
import type {
  InterviewerPressure,
  Message,
  MockConditionalState,
  ModelOption,
  Role,
  Session,
  WorkflowRun,
} from "./model";
import type { useChatComposerState } from "./useChatComposerState";
import type { useChatHeaderAndMedia } from "./useChatHeaderAndMedia";
import type { useChatTurnEngine } from "./useChatTurnEngine";
import type { useStudyPaneController } from "./useStudyPaneController";

export interface ChatMockGuideSlotProps {
  run?: WorkflowRun;
  mockGuideRun?: WorkflowRun;
  messages: Message[];
  busy: boolean;
  unavailable: boolean;
  liveMockConditional?: MockConditionalState;
  pressure: InterviewerPressure;
  interruptEnabled: boolean;
  english: boolean;
  externalTopic?: string;
  selectedModelId?: string;
  composerTextareaRef: RefObject<HTMLTextAreaElement>;
  setMockPressureWidgetOpen: Dispatch<SetStateAction<boolean>>;
  setMockIntroOpen: Dispatch<SetStateAction<boolean>>;
  removeQuery: (...keys: string[]) => void;
  engine: ReturnType<typeof useChatTurnEngine>;
}

export function ChatMockGuideSlot({
  run,
  mockGuideRun,
  messages,
  busy,
  unavailable,
  liveMockConditional,
  pressure,
  interruptEnabled,
  english,
  externalTopic,
  selectedModelId,
  composerTextareaRef,
  setMockPressureWidgetOpen,
  setMockIntroOpen,
  removeQuery,
  engine,
}: ChatMockGuideSlotProps) {
  return (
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
      start={() => void engine.start("mock", externalTopic)}
      send={(purpose, content) =>
        run
          ? engine.sendMessage(
              purpose === "mock_question"
                ? buildPressureDirective(content, english, pressure, interruptEnabled)
                : content,
              "interviewer",
              { modelId: selectedModelId, mock: { run, purpose } },
            )
          : Promise.resolve(false)
      }
      update={engine.updateWorkflow}
      retry={(message) => void engine.changeReply(message, "retry")}
    />
  );
}

export interface ChatWorkspaceComposerSectionProps {
  sessionId?: number;
  session?: Session;
  generating?: Message;
  input: string;
  put: (value: string) => void;
  selectedRole: Role | null;
  showRole: (role: Role | null) => void;
  palette: boolean;
  setPalette: (visible: boolean) => void;
  open: (intent: ChatPanel["intent"], topic?: string, focus?: number) => void;
  busy: boolean;
  unavailable: boolean;
  uploadingImport: boolean;
  pendingFiles: File[];
  composerFileInputRef: RefObject<HTMLInputElement>;
  composerTextareaRef: RefObject<HTMLTextAreaElement>;
  composerState: ReturnType<typeof useChatComposerState>;
  engine: ReturnType<typeof useChatTurnEngine>;
  headerMedia: ReturnType<typeof useChatHeaderAndMedia>;
  studyPane: ReturnType<typeof useStudyPaneController>;
  availableSkills: BuiltinSkillSpec[];
  selectedModel: ModelOption | null;
  sessionModelId?: string;
  onSelectModel: (model: ModelOption | null) => void;
  composerMode: ComposerMode;
  handleModeChange: (next: ComposerMode) => void;
  inspectorOpen: boolean;
  inspectorTab: InspectorTab;
  visiblePanel?: ChatPanel;
  setPanel: Dispatch<SetStateAction<ChatPanel | undefined>>;
  hasActiveExamTask: boolean;
  isSplitExamOpen: boolean;
  activeReportId?: number;
  boundExamTitle: string;
  run?: WorkflowRun;
  isMockAnswerActive: boolean;
  mockCanReanswerSameStage: boolean;
  isMinimalEmpty: boolean;
  isMobileViewport: boolean;
  caps: {
    isConsulting: boolean;
    canRepoScan: boolean;
    canCaseExhibit: boolean;
    canPptxRedaction: boolean;
  };
  liveDevices: PairedDeviceItem[];
  pressure: InterviewerPressure;
  english: boolean;
  t: (key: string) => string;
  label: (zh: string, en: string) => string;
  removeQuery: (...keys: string[]) => void;
  navigate: NavigateFunction;
}

export function ChatWorkspaceComposerSection({
  sessionId,
  session,
  generating,
  input,
  put,
  selectedRole,
  showRole,
  palette,
  setPalette,
  open,
  busy,
  unavailable,
  uploadingImport,
  pendingFiles,
  composerFileInputRef,
  composerTextareaRef,
  composerState,
  engine,
  headerMedia,
  studyPane,
  availableSkills,
  selectedModel,
  sessionModelId,
  onSelectModel,
  composerMode,
  handleModeChange,
  inspectorOpen,
  inspectorTab,
  visiblePanel,
  setPanel,
  hasActiveExamTask,
  isSplitExamOpen,
  activeReportId,
  boundExamTitle,
  run,
  isMockAnswerActive,
  mockCanReanswerSameStage,
  isMinimalEmpty,
  isMobileViewport,
  caps,
  liveDevices,
  pressure,
  english,
  t,
  label,
  removeQuery,
  navigate,
}: ChatWorkspaceComposerSectionProps) {
  const mockStageIndex = run ? Math.min(run.current, 5) : 0;
  const mockStageName = run
    ? english
      ? (enMockStageNames[mockStageIndex] ?? run.steps[mockStageIndex] ?? "")
      : (run.steps[mockStageIndex] ?? "")
    : "";

  const pendingStudyQuoteChip = studyPane.pendingStudyQuote ? (
    <PendingStudyQuoteChip
      quote={studyPane.pendingStudyQuote}
      english={english}
      onClear={() => studyPane.setPendingStudyQuote(null)}
    />
  ) : studyPane.isQuestionPeekOpen && studyPane.loadedQuestionPeek ? (
    <div className="cp-qpeek-composer-pill" data-testid="question-peek-composer-context">
      <span>
        {label("附带当前查看题目：", "Peeking question: ")}
        {studyPane.loadedQuestionPeek.short_code} · {studyPane.loadedQuestionPeek.title}
      </span>
      <button
        type="button"
        aria-label={label("关闭题目预览", "Close question preview")}
        onClick={studyPane.closeQuestionPeek}
      >
        <KitIcon name="close" size={12} />
      </button>
    </div>
  ) : null;

  return (
    <>
      {session?.active_mode === "voice_mock" ? (
        <>
          {pendingStudyQuoteChip}
          <button
            className="cp-voice-pod-launch-btn"
            type="button"
            onClick={headerMedia.openVoicePractice}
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
          start={(id) => void engine.start(id)}
          open={open}
          disabled={busy || unavailable || composerState.folderAuthorizing}
          submitting={uploadingImport || busy}
          running={!!generating}
          status={
            uploadingImport
              ? label("正在上传附件…", "Uploading attachments…")
              : busy
                ? t("interview.saving")
                : undefined
          }
          send={() => void engine.send()}
          attachments={pendingFiles}
          onAddFiles={headerMedia.handleAddFiles}
          onRemoveFile={headerMedia.handleRemoveFile}
          fileInputRef={composerFileInputRef}
          activeSkill={composerState.activeSkill}
          activeSkills={composerState.activeSkills}
          availableSkills={availableSkills}
          skillParamsById={composerState.skillParamsById}
          onSelectSkill={(skill) => composerState.handleSelectSkill(skill)}
          onRemoveSkill={composerState.handleRemoveSkill}
          onClearSkill={composerState.handleClearSkill}
          onChangeSkillParam={composerState.handleChangeSkillParam}
          authorizedFolder={composerState.authorizedFolder}
          onAuthorizeFolder={composerState.handleAuthorizeFolder}
          onRevokeFolder={composerState.handleRevokeFolder}
          folderAuthorizing={composerState.folderAuthorizing}
          contextAttachments={composerState.contextAttachments}
          onAddContext={composerState.handleAddContext}
          onRemoveContext={composerState.handleRemoveContext}
          onTogglePinContext={composerState.handleTogglePinContext}
          selectedModel={selectedModel}
          onSelectModel={onSelectModel}
          sessionId={sessionId}
          sessionModelId={sessionModelId ?? null}
          thinkingMode={composerState.thinkingMode}
          onChangeThinkingMode={composerState.handleChangeThinkingMode}
          interrupt={() => {
            if (generating) void engine.changeReply(generating, "interrupt");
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
          hasPendingQuote={Boolean(studyPane.pendingStudyQuote)}
          topSlot={pendingStudyQuoteChip}
          showPaperSwallow={isMinimalEmpty}
          textareaRef={composerTextareaRef}
          canRepoScan={caps.canRepoScan}
          canCaseExhibit={caps.canCaseExhibit}
          canPptxRedaction={caps.canPptxRedaction}
          liveDevices={liveDevices}
          onOpenStudyPane={caps.canRepoScan ? studyPane.openStudyPane : undefined}
          onOpenVoiceCompanion={isMinimalEmpty ? () => navigate("/voice") : undefined}
        />
      )}
      {isMinimalEmpty && !isMobileViewport && caps.isConsulting && (
        <ChatConsultingDesktopStarters
          availableSkills={availableSkills}
          english={english}
          handleSelectSkill={composerState.handleSelectSkill}
          put={put}
          composerTextareaRef={composerTextareaRef}
        />
      )}
    </>
  );
}
