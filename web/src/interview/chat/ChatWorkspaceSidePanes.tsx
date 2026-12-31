import type { RefObject } from "react";
import type { StudyMasteryState } from "../../api/curriculum";
import { QuestionPeekPane } from "../study-pane/QuestionPeekPane";
import { SplitResizeHandle } from "../study-pane/SplitResizeHandle";
import { StudySplitPane } from "../study-pane/StudySplitPane";
import ContextInspector, { type InspectorTab } from "./ContextInspector";
import type { Message } from "./model";
import { SideQuestionPane } from "./SideQuestionPane";
import type { useChatHeaderAndMedia } from "./useChatHeaderAndMedia";
import type { useChatStudyActions } from "./useChatStudyActions";
import type { useStudyPaneController } from "./useStudyPaneController";

export interface ChatWorkspaceSidePanesProps {
  studyPane: ReturnType<typeof useStudyPaneController>;
  studyActions: ReturnType<typeof useChatStudyActions>;
  handleStartBattlegroundMock: ReturnType<typeof useChatHeaderAndMedia>["handleStartBattlegroundMock"];
  english: boolean;
  sessionId?: number;
  demoReadonly?: boolean;
  isMobileViewport: boolean;
  composerTextareaRef: RefObject<HTMLTextAreaElement>;
  activeMasteryGate: StudyMasteryState | null;
  repoScanAllowed: boolean;
  liveDeviceOnline: boolean;
  onOpenExam: (topic?: string) => void;
  pickQuestion: (title: string, id?: number) => void;
  inspectorOpen: boolean;
  inspectorTab: InspectorTab;
  setInspectorTab: (tab: InspectorTab) => void;
  closeInspector: () => void;
  inspectedMessage?: Message;
}

export function ChatWorkspaceSidePanes({
  studyPane,
  studyActions,
  handleStartBattlegroundMock,
  english,
  sessionId,
  demoReadonly = false,
  isMobileViewport,
  composerTextareaRef,
  activeMasteryGate,
  repoScanAllowed,
  liveDeviceOnline,
  onOpenExam,
  pickQuestion,
  inspectorOpen,
  inspectorTab,
  setInspectorTab,
  closeInspector,
  inspectedMessage,
}: ChatWorkspaceSidePanesProps) {
  return (
    <>
      {studyPane.isStudySplitOpen && (
        <>
          <SplitResizeHandle
            containerRef={studyPane.workspaceSplitRef}
            ratio={studyPane.chatSplitRatio}
            onRatioChange={studyPane.setChatSplitRatio}
            onDraggingChange={studyPane.setDraggingStudySplit}
            english={english}
          />
          <StudySplitPane
            noteId={studyPane.studyNoteParamId}
            sectionId={studyPane.studySectionParam}
            tab={studyPane.studyTabParam}
            initialSrsFilter={studyPane.studySrsFilterParam}
            initialPatchExamId={studyPane.studyPatchExamParamId}
            onConsumedPatchExamParam={studyPane.clearStudyPatchExamParam}
            masteryGate={activeMasteryGate}
            gateBusy={studyPane.masteryGateBusy}
            onTabChange={studyPane.handleStudyTabChange}
            onSelectLesson={studyPane.handleSelectStudyLesson}
            onActiveSectionChange={studyPane.handleStudySectionChange}
            onClose={studyPane.closeStudyPane}
            onAsk={studyPane.handleAskFromStudyPane}
            onStartMock={(dur) => handleStartBattlegroundMock(dur)}
            onRetest={(topic) => onOpenExam(topic)}
            onStartMasteryGate={studyActions.handleStartMasteryGate}
            onPeekMasteryGate={studyActions.handlePeekMasteryGate}
            onAbortMasteryGate={studyActions.handleAbortMasteryGate}
            onProgressChanged={studyPane.handleStudyProgressChanged}
            repoScanAllowed={repoScanAllowed}
            liveDeviceOnline={liveDeviceOnline}
            cloudSourceAllowed={studyPane.cloudSourceAllowed}
            english={english}
            onLoadedNoteMeta={studyPane.handleLoadedStudyNoteMeta}
            noteDraft={studyActions.pendingNoteDraft}
            synthesizingNote={studyActions.synthesizingNote}
            synthesizeNoteError={studyActions.synthesizeNoteError}
            canSynthesizeFromChat={studyActions.canSynthesizeStudyNote}
            onRequestSynthesizeNote={() => void studyActions.handleSynthesizeStudyNote()}
            onClearNoteDraft={studyActions.clearPendingNoteDraft}
          />
        </>
      )}

      {studyPane.isQuestionPeekOpen && studyPane.questionPeekCode && (
        <>
          <SplitResizeHandle
            containerRef={studyPane.workspaceSplitRef}
            ratio={studyPane.chatSplitRatio}
            onRatioChange={studyPane.setChatSplitRatio}
            onDraggingChange={studyPane.setDraggingStudySplit}
            english={english}
          />
          <QuestionPeekPane
            shortCode={studyPane.questionPeekCode}
            sessionId={sessionId}
            english={english}
            onClose={studyPane.closeQuestionPeek}
            onAnswerInChat={(title, id) => {
              pickQuestion(title, id);
              if (isMobileViewport) studyPane.setMobileStudyTab("chat");
              window.requestAnimationFrame(() => composerTextareaRef.current?.focus?.());
            }}
            onOpenLesson={(noteId) => studyPane.openStudyPane({ noteId, tab: "read" })}
            onRetest={(topic) => onOpenExam(topic)}
            onLoadedMeta={studyPane.setLoadedQuestionPeek}
          />
        </>
      )}

      {studyPane.isSideQuestionOpen && sessionId && (
        <>
          <SplitResizeHandle
            containerRef={studyPane.workspaceSplitRef}
            ratio={studyPane.chatSplitRatio}
            onRatioChange={studyPane.setChatSplitRatio}
            onDraggingChange={studyPane.setDraggingStudySplit}
            english={english}
          />
          <SideQuestionPane
            key={studyPane.sideQuestion.sideThreadParamId ?? "draft"}
            parentSessionId={sessionId}
            sideSessionId={studyPane.sideQuestion.sideThreadParamId}
            pendingDraft={studyPane.sideQuestion.pendingSideDraft}
            initialHandoff={studyPane.sideQuestion.threadHandoff}
            threads={studyPane.sideQuestion.sideThreads}
            threadsLoading={studyPane.sideQuestion.sideThreadsLoading}
            demoReadonly={demoReadonly}
            isMobileViewport={isMobileViewport}
            english={english}
            onSelectThread={(sid) => void studyPane.sideQuestion.openSideThread(sid)}
            onThreadCreated={studyPane.sideQuestion.handleThreadCreated}
            onConsumeHandoff={studyPane.sideQuestion.consumeThreadHandoff}
            onDeleteThread={studyPane.sideQuestion.handleDeleteSideThread}
            onRefreshThreads={() => studyPane.sideQuestion.refreshSideThreads(sessionId)}
            onJumpToAnchor={studyPane.sideQuestion.jumpToAnchorMessage}
            onClose={studyPane.sideQuestion.closeSidePane}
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
    </>
  );
}
