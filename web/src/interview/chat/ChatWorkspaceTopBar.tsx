import { Icon as KitIcon } from "../kit/Icon";
import type { ActiveSessionNoteState } from "../layout/ActiveSessionBarContext";
import type { StudyPaneAskRequest } from "../study-pane/StudyCurriculumReader";
import { ChatSessionHeader } from "./ChatSessionHeader";
import type { ExamReviewMode } from "./model";

export function ChatMobileSplitTabs({
  isSplitExamOpen,
  mobileSplitTab,
  setMobileSplitTab,
  isStudySplitOpen,
  isQuestionPeekOpen = false,
  isSideQuestionOpen = false,
  sideThreadCount = 0,
  onCloseSideQuestion,
  mobileStudyTab,
  setMobileStudyTab,
  english,
}: {
  isSplitExamOpen: boolean;
  mobileSplitTab: "report" | "chat";
  setMobileSplitTab: (tab: "report" | "chat") => void;
  isStudySplitOpen: boolean;
  isQuestionPeekOpen?: boolean;
  isSideQuestionOpen?: boolean;
  sideThreadCount?: number;
  onCloseSideQuestion?: () => void;
  mobileStudyTab: "chat" | "study";
  setMobileStudyTab: (tab: "chat" | "study") => void;
  english: boolean;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  return (
    <>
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
            {isSideQuestionOpen
              ? label("主对话", "Main Chat")
              : label("AI 精讲对话", "AI Tutor Chat")}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mobileStudyTab === "study"}
            data-testid="mobile-study-tab-reader"
            className={`cp-study-mobile-tab${mobileStudyTab === "study" ? " is-active" : ""}`}
            onClick={() => setMobileStudyTab("study")}
          >
            {isSideQuestionOpen
              ? label(
                  sideThreadCount > 0 ? `侧边追问 (${sideThreadCount})` : "侧边追问",
                  sideThreadCount > 0 ? `Side Q&A (${sideThreadCount})` : "Side Q&A",
                )
              : isQuestionPeekOpen
                ? label("题目预览", "Question Peek")
                : label("教材精读", "Curriculum")}
          </button>
          {isSideQuestionOpen && onCloseSideQuestion ? (
            <button
              type="button"
              className="cp-study-mobile-tab-close"
              data-testid="mobile-side-close-btn"
              aria-label={label("关闭侧边追问", "Close side question")}
              onClick={onCloseSideQuestion}
            >
              <KitIcon name="close" size={16} />
            </button>
          ) : null}
        </div>
      )}
    </>
  );
}

export function ChatWorkspaceTopSlot({
  isSplitExamOpen,
  hasMountedExamContext = false,
  reviewMode,
  setReviewMode,
  isMinimalEmpty,
  isMobileViewport,
  isStudySplitOpen,
  english,
  title,
  firstPrompt,
  messageCount,
  turnCount,
  canClearChat,
  clearingChat,
  onClearChat,
  canSynthesizeNote,
  synthesizingNote,
  onSynthesizeNote,
  sessionNote,
  onOpenNote,
  onStudy,
  sideThreadCount = 0,
  isSideQuestionOpen = false,
  onSideQuestion,
  onIntake,
  onPodcast,
  onVoiceCompanion,
  onDeleteSession,
}: {
  isSplitExamOpen: boolean;
  hasMountedExamContext?: boolean;
  reviewMode: ExamReviewMode;
  setReviewMode: (mode: ExamReviewMode) => void;
  isMinimalEmpty: boolean;
  isMobileViewport: boolean;
  isStudySplitOpen: boolean;
  english: boolean;
  title: string;
  firstPrompt?: string;
  messageCount: number;
  turnCount: number;
  canClearChat: boolean;
  clearingChat: boolean;
  onClearChat: () => void;
  canSynthesizeNote: boolean;
  synthesizingNote: boolean;
  onSynthesizeNote: () => void;
  sessionNote: ActiveSessionNoteState | null;
  onOpenNote: (url: string) => void;
  onStudy: () => void;
  sideThreadCount?: number;
  isSideQuestionOpen?: boolean;
  onSideQuestion?: () => void;
  onIntake: () => void;
  onPodcast: () => void;
  onVoiceCompanion: () => void;
  onDeleteSession?: () => void;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  const showTeachingModeBar = isSplitExamOpen || hasMountedExamContext;
  return (
    <div className="ia-chat-top-slot">
      {showTeachingModeBar && (
        <div className="ia-tutor-mode-bar" data-testid="exam-tutor-mode-bar">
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
          title={title}
          firstPrompt={firstPrompt}
          studyOpen={isStudySplitOpen}
          messageCount={messageCount}
          turnCount={turnCount}
          canClearChat={canClearChat}
          clearingChat={clearingChat}
          onClearChat={onClearChat}
          canSynthesizeNote={canSynthesizeNote}
          synthesizingNote={synthesizingNote}
          onSynthesizeNote={onSynthesizeNote}
          sessionNote={sessionNote}
          onOpenNote={onOpenNote}
          onStudy={onStudy}
          sideThreadCount={sideThreadCount}
          sideQuestionOpen={isSideQuestionOpen}
          onSideQuestion={onSideQuestion}
          onIntake={onIntake}
          onPodcast={onPodcast}
          onVoiceCompanion={onVoiceCompanion}
          onDeleteSession={onDeleteSession}
        />
      )}
      {isMobileViewport && !isStudySplitOpen && sessionNote?.error && (
        <div
          className="cp-session-note-error cp-mobile-note-banner"
          role="alert"
          data-testid="mobile-session-note-error"
        >
          <KitIcon name="alert" size={14} />
          <span>{sessionNote.error}</span>
        </div>
      )}
      {isMobileViewport &&
        !isStudySplitOpen &&
        !sessionNote?.error &&
        sessionNote?.conflict &&
        sessionNote.noteId && (
          <div
            className="cp-session-note-conflict cp-mobile-note-banner"
            role="status"
            data-testid="mobile-session-note-conflict"
          >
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
              onClick={() => onOpenNote(sessionNote.viewNoteUrl)}
            >
              {label("查看", "View")}
            </button>
          </div>
        )}
    </div>
  );
}

export function PendingStudyQuoteChip({
  quote,
  english,
  onClear,
}: {
  quote: StudyPaneAskRequest;
  english: boolean;
  onClear: () => void;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  return (
    <div className="cp-study-quote-chip" data-testid="study-composer-quote-chip">
      <div className="cp-study-quote-chip-main">
        <span className="cp-study-quote-chip-tag">
          {quote.action === "explain_with_live_source"
            ? label("本机源码联动", "Live Source")
            : quote.action === "ask_diagram_node"
              ? label("架构图节点", "Diagram Node")
              : label("教材摘录", "Excerpt")}
        </span>
        <span className="cp-study-quote-chip-text" title={quote.quotedText}>
          {quote.codeRef?.path
            ? `${quote.codeRef.path}${quote.codeRef.symbol ? ` · ${quote.codeRef.symbol}` : ""} — `
            : ""}
          {quote.quotedText}
        </span>
      </div>
      <button
        type="button"
        className="cp-study-quote-chip-clear"
        data-testid="study-composer-quote-clear"
        aria-label={label("移除摘录引用", "Remove excerpt")}
        onClick={onClear}
      >
        <KitIcon name="close" size={14} />
      </button>
    </div>
  );
}
