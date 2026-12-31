import type { Dispatch, MutableRefObject, ReactNode, RefObject, SetStateAction } from "react";
import { Link, type NavigateFunction } from "react-router-dom";
import { api, type BackgroundTaskItem } from "../../api/client";
import type { StudyMasteryState } from "../../api/curriculum";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon as KitIcon } from "../kit/Icon";
import { SkeletonRows } from "../kit/MotionFeedback";
import { InlineExamTaskCard } from "../tasks/InlineExamTaskCard";
import type { useTaskCenter } from "../tasks/TaskCenterContext";
import type { SentenceTtsState } from "../voice/useSentenceTts";
import type { BuiltinSkillSpec } from "./builtinSkills";
import { ChatEmptyHero } from "./ChatEmptyHero";
import { ChatMessageThread } from "./ChatMessageThread";
import {
  AnswerQuestion,
  ChatGithubConnectedNotice,
  ChatGuidedImportBar,
  ChatMasteryGateBanner,
  ChatRetestTaskBanner,
} from "./ChatWorkspaceAux";
import type { ChatPanel, ChatQuestion, HeroStageSummary } from "./chatWorkspaceHelpers";
import { ConditionalWorkflowBanner } from "./ConditionalWorkflowBanner";
import type { InspectorTab } from "./ContextInspector";
import { ReportCard } from "./DataCards";
import { GrillProgressBar } from "./GrillProgressBar";
import { InChatBankCommitCard } from "./InChatBankCommitCard";
import { InlinePressureCard } from "./InlinePressureCard";
import {
  requestedWorkflow,
  type ImportStagingState,
  type InterviewerPressure,
  type Message,
  type ModelOption,
  type Workflow,
  type WorkflowRun,
} from "./model";
import type { useReplyPresentation } from "./replyPresentation";
import { SessionInterviewChecklistBar } from "./SessionInterviewChecklistBar";
import { Card } from "./ui";
import type { useChatHeaderAndMedia } from "./useChatHeaderAndMedia";
import type { useChatStudyActions } from "./useChatStudyActions";
import type { useChatTurnEngine } from "./useChatTurnEngine";
import { sessionPath, type useConversation } from "./useConversation";
import type { useImportStagingActions } from "./useImportStagingActions";
import type { useRetestAndClientEffects } from "./useRetestAndClientEffects";
import type { useStudyPaneController } from "./useStudyPaneController";

export interface ChatWorkspaceThreadStageProps {
  contentRef: RefObject<HTMLDivElement>;
  sessionId?: number;
  conversation: Pick<
    ReturnType<typeof useConversation>,
    "session" | "messages" | "generating" | "liveStreamStore" | "refresh" | "error" | "errorDetail"
  >;
  engine: ReturnType<typeof useChatTurnEngine>;
  stagingActions: ReturnType<typeof useImportStagingActions>;
  studyPane: ReturnType<typeof useStudyPaneController>;
  studyActions: ReturnType<typeof useChatStudyActions>;
  headerMedia: ReturnType<typeof useChatHeaderAndMedia>;
  retest: ReturnType<typeof useRetestAndClientEffects>;
  taskCenter: Pick<
    ReturnType<typeof useTaskCenter>,
    "chatTaskBindings" | "setTaskCompactInChat" | "openDrawer"
  >;
  latest?: Message;
  run?: WorkflowRun;
  activeMasteryGate: StudyMasteryState | null;
  activeStaging?: ImportStagingState;
  mockGuideRun?: WorkflowRun;
  mockGuideElement: ReactNode;
  showMockIntro: boolean;
  mockPressureWidgetOpen: boolean;
  pressure: InterviewerPressure;
  updatePressure: (next: InterviewerPressure) => void;
  interruptEnabled: boolean;
  updateInterruptEnabled: (next: boolean) => void;
  isMinimalEmpty: boolean;
  heroStage: HeroStageSummary;
  availableSkills: BuiltinSkillSpec[];
  isMobileViewport: boolean;
  isConsulting: boolean;
  isDeveloper: boolean;
  canInspectPrompt: boolean;
  english: boolean;
  t: (key: string) => string;
  label: (zh: string, en: string) => string;
  busy: boolean;
  unavailable: boolean;
  invalidId: boolean;
  replaceWorkflow?: Workflow;
  setReplaceWorkflow: (wf: Workflow | undefined) => void;
  input: string;
  externalTopic?: string;
  selectedModel: ModelOption | null;
  presentMessage: ReturnType<typeof useReplyPresentation>;
  audioMessageId: number | null;
  ttsState: SentenceTtsState;
  isImportParseFailure: (message: Message) => boolean;
  commitCardOpen: boolean;
  setCommitCardOpen: (open: boolean) => void;
  setStagingOverride: (next: ImportStagingState | undefined) => void;
  sessionTasks: BackgroundTaskItem[];
  activeHandoffTasks: BackgroundTaskItem[];
  question?: ChatQuestion;
  setQuestion: (q: ChatQuestion | undefined) => void;
  visiblePanel?: ChatPanel;
  setPanel: (p: ChatPanel | undefined) => void;
  renderPanel: (activePanel: ChatPanel, reply?: Message) => ReactNode;
  reports: number[];
  report?: number;
  setHiddenReports: Dispatch<SetStateAction<number[]>>;
  params: URLSearchParams;
  promptNeedsModel: boolean;
  error: ErrorLike;
  activeRef: MutableRefObject<boolean>;
  composerTextareaRef: RefObject<HTMLTextAreaElement>;
  openInspector: (tab: InspectorTab, messageId?: number) => void;
  open: (intent: ChatPanel["intent"], topic?: string, focus?: number) => void;
  pickQuestion: (title: string, id?: number) => void;
  handleSelectSkill: (
    skill: BuiltinSkillSpec,
    prompt?: string,
    defaultParams?: Record<string, string>,
  ) => void;
  setInput: (value: string) => void;
  put: (value: string) => void;
  removeQuery: (...keys: string[]) => void;
  navigate: NavigateFunction;
}

export function ChatWorkspaceThreadStage({
  contentRef,
  sessionId,
  conversation,
  engine,
  stagingActions,
  studyPane,
  studyActions,
  headerMedia,
  retest,
  taskCenter,
  latest,
  run,
  activeMasteryGate,
  activeStaging,
  mockGuideRun,
  mockGuideElement,
  showMockIntro,
  mockPressureWidgetOpen,
  pressure,
  updatePressure,
  interruptEnabled,
  updateInterruptEnabled,
  isMinimalEmpty,
  heroStage,
  availableSkills,
  isMobileViewport,
  isConsulting,
  isDeveloper,
  canInspectPrompt,
  english,
  t,
  label,
  busy,
  unavailable,
  invalidId,
  replaceWorkflow,
  setReplaceWorkflow,
  input,
  externalTopic,
  selectedModel,
  presentMessage,
  audioMessageId,
  ttsState,
  isImportParseFailure,
  commitCardOpen,
  setCommitCardOpen,
  setStagingOverride,
  sessionTasks,
  activeHandoffTasks,
  question,
  setQuestion,
  visiblePanel,
  setPanel,
  renderPanel,
  reports,
  report,
  setHiddenReports,
  params,
  promptNeedsModel,
  error,
  activeRef,
  composerTextareaRef,
  openInspector,
  open,
  pickQuestion,
  handleSelectSkill,
  setInput,
  put,
  removeQuery,
  navigate,
}: ChatWorkspaceThreadStageProps) {
  const {
    session,
    messages,
    generating,
    liveStreamStore,
    refresh,
    error: readError,
    errorDetail: readErrorDetail,
  } = conversation;

  return (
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
            void engine.perform(async () => {
              await api.patch(sessionPath(session.id), { active_mode: "free" });
              await engine.moveTo(session.id);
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
            void engine.perform(async () => {
              await engine.sendTo(session.id, "退出 grill", "coach", {
                actionOverride: "explain",
                modelId: selectedModel?.id,
              });
              await engine.moveTo(session.id);
            });
          }}
        />
      )}

      {activeMasteryGate?.active && (
        <ChatMasteryGateBanner
          gate={activeMasteryGate}
          english={english}
          onOpenProgress={() =>
            studyPane.openStudyPane({ noteId: activeMasteryGate.note_id, tab: "srs" })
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
          onSelectQuestion={(idx, item) => void stagingActions.handleSelectImportQuestion(idx, item)}
          onOpenCommitCard={() => void stagingActions.handleOpenCommitCard()}
          onStartGrill={() => void stagingActions.handleStartImportGrill()}
          onStartMock={() => void stagingActions.handleStartImportMock()}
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

      {retest.retestTaskId ? (
        <ChatRetestTaskBanner
          retestTaskId={retest.retestTaskId}
          retestTaskMeta={retest.retestTaskMeta}
          retestError={retest.retestError}
          retestLaunching={retest.retestLaunching}
          english={english}
          onLaunch={() => void retest.handleLaunchBoundRetest()}
          onDismiss={() => removeQuery("retest_task_id")}
        />
      ) : null}

      {retest.githubConnectedNotice ? (
        <ChatGithubConnectedNotice
          english={english}
          onFillPrompt={() => {
            retest.setGithubConnectedNotice(false);
            setInput(
              label(
                "列出我的 GitHub 仓库，我要导入项目",
                "List my GitHub repositories to import",
              ),
            );
          }}
          onDismiss={() => retest.setGithubConnectedNotice(false)}
        />
      ) : null}

      {isMinimalEmpty && (
        <ChatEmptyHero
          heroStage={heroStage}
          availableSkills={availableSkills}
          isMobileViewport={isMobileViewport}
          isConsulting={isConsulting}
          english={english}
          handleSelectSkill={handleSelectSkill}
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
          recoveryAction={
            sessionId &&
            !session &&
            (readErrorDetail?.status === 404 || readErrorDetail?.code === "NOT_FOUND") ? (
              <Link
                to="/chat?new=1"
                className="cp-error-notice-action is-primary"
                data-testid="chat-notfound-new-btn"
              >
                {label("新建对话", "New chat")}
              </Link>
            ) : undefined
          }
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
              void engine.perform(async () => {
                await api.patch(sessionPath(session.id), { status: "active" });
                await engine.moveTo(session.id);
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
                void engine.start(next, externalTopic, true, requestedWorkflow(input) === next);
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

      {studyPane.isStudySplitOpen && session && messages.length === 0 && !generating && !readError && (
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
        isStudySplitOpen={studyPane.isRightSplitOpen}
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
        copiedMessageId={headerMedia.copiedMessageId}
        copyFailedMessageId={headerMedia.copyFailedMessageId}
        audioMessageId={audioMessageId}
        speakingMessageId={headerMedia.speakingMessageId}
        ttsState={ttsState}
        isImportParseFailure={isImportParseFailure}
        canRetryFailedUpload={engine.hasRecoverableUpload}
        onRetryFailedUpload={engine.retryLastFailedUpload}
        onRestoreFailedUpload={engine.restoreLastFailedUpload}
        open={open}
        renderPanel={renderPanel}
        pickQuestion={pickQuestion}
        sendMessage={engine.sendMessage}
        changeReply={engine.changeReply}
        copyReplyText={headerMedia.copyReplyText}
        handleToggleMessageTts={headerMedia.handleToggleMessageTts}
        handleStartBattlegroundMock={headerMedia.handleStartBattlegroundMock}
        dispatchChatClientEffects={retest.dispatchChatClientEffects}
        openInspector={openInspector}
        onOpenStudyQuote={studyActions.handleOpenStudyQuote}
        onOpenContextAttachment={headerMedia.handleOpenContextAttachment}
        onOpenQuestionPeek={studyPane.openQuestionPeek}
        onOpenStudyLesson={headerMedia.handleOpenStudyLesson}
        activeQuestionCode={studyPane.isQuestionPeekOpen ? studyPane.questionPeekCode : null}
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
          onSelectQuestion={(idx, item) => void stagingActions.handleSelectImportQuestion(idx, item)}
          onStartGrill={() => void stagingActions.handleStartImportGrill()}
          onStartMock={() => void stagingActions.handleStartImportMock()}
          onOpenCommitCard={() => void stagingActions.handleOpenCommitCard()}
          onAdvanceQuestion={() => void stagingActions.handleAdvanceImportQuestion()}
          onToggleSelectCurrent={() => void stagingActions.handleToggleSelectCurrentImport()}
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
            void stagingActions.patchImportStaging({ show_commit_card: false }).catch(() => {});
          }}
        />
      ) : null}

      {sessionTasks.length > 0 && (
        <div className="ia-chat-live-tasks" data-testid="chat-live-exam-tasks">
          {sessionTasks.map((task) => (
            <InlineExamTaskCard
              key={task.id}
              task={task}
              compact={Boolean(taskCenter.chatTaskBindings[task.id]?.compact)}
              onToggleCompact={(next) => taskCenter.setTaskCompactInChat(task.id, next, { sessionId })}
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
                onClick={() => taskCenter.openDrawer("active", task.id)}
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
            const ok = await engine.sendMessage(
              "请按这道题评价我的作答，指出正确处、缺失项和原因。\n\n题目：" +
                question.title +
                "\n\n我的作答：" +
                answer,
              "interviewer",
              { questionId: question.id, modelId: selectedModel?.id },
            );
            if (ok && activeRef.current) {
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
  );
}
