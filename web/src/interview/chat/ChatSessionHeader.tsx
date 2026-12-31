import { useEffect, useId, useRef, useState } from "react";
import { Icon } from "../kit/Icon";
import type { ActiveSessionNoteState } from "../layout/ActiveSessionBarContext";
import { StudyChatHeader } from "./StudyChatHeader";

export function titleForPrompt(prompt: string) {
  return prompt.replace(/\s+/g, " ").slice(0, 80);
}

type Props = {
  mobile: boolean;
  english: boolean;
  title: string;
  firstPrompt?: string;
  studyOpen?: boolean;
  messageCount?: number;
  turnCount?: number;
  canClearChat?: boolean;
  clearingChat?: boolean;
  onClearChat?: () => Promise<void> | void;
  canSynthesizeNote?: boolean;
  synthesizingNote?: boolean;
  onSynthesizeNote?: () => Promise<void> | void;
  sessionNote?: ActiveSessionNoteState | null;
  onOpenNote?: (url: string) => void;
  onStudy?: () => void;
  sideThreadCount?: number;
  sideQuestionOpen?: boolean;
  onSideQuestion?: () => void;
  onIntake: () => void;
  onPodcast: () => void;
  onVoiceCompanion: () => void;
  onDeleteSession?: () => void;
};

export function ChatSessionHeader({
  mobile,
  english,
  title,
  firstPrompt,
  studyOpen,
  messageCount = 0,
  turnCount = 0,
  canClearChat = false,
  clearingChat = false,
  onClearChat,
  canSynthesizeNote = false,
  synthesizingNote = false,
  onSynthesizeNote,
  sessionNote,
  onOpenNote,
  onStudy,
  sideThreadCount = 0,
  sideQuestionOpen = false,
  onSideQuestion,
  onIntake,
  onPodcast,
  onVoiceCompanion,
  onDeleteSession,
}: Props) {
  const [moreOpen, setMoreOpen] = useState(false);
  const moreWrapRef = useRef<HTMLDivElement>(null);
  const moreBtnRef = useRef<HTMLButtonElement>(null);
  const moreMenuId = useId();

  useEffect(() => {
    if (!moreOpen || typeof document === "undefined") return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        setMoreOpen(false);
        moreBtnRef.current?.focus();
      }
    };
    const onDown = (ev: Event) => {
      if (moreWrapRef.current && !moreWrapRef.current.contains(ev.target as Node)) {
        setMoreOpen(false);
      }
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onDown);
    };
  }, [moreOpen]);

  if (studyOpen) {
    return (
      <StudyChatHeader
        mobile={mobile}
        english={english}
        messageCount={messageCount}
        canClearChat={canClearChat}
        clearingChat={clearingChat}
        onClearChat={onClearChat}
        canSynthesizeNote={canSynthesizeNote}
        synthesizingNote={synthesizingNote}
        onSynthesizeNote={onSynthesizeNote}
      />
    );
  }

  const copy = (zh: string, en: string) => (english ? en : zh);
  const repeated = !!firstPrompt && title === titleForPrompt(firstPrompt);
  const noteStatus = sessionNote?.status ?? "idle";
  const noteAccent = noteStatus === "needs_update" || noteStatus === "running";
  const noteDanger = noteStatus === "failed";
  const noteDisabled = Boolean(
    !sessionNote ||
      sessionNote.busy ||
      (noteStatus !== "synced" && !sessionNote.canOrganize),
  );

  return (
    <header
      className={mobile ? "ia-session-header cp-session-sticky-bar is-mobile" : "ia-chat-heading cp-session-sticky-bar"}
      data-testid="chat-session-sticky-header"
    >
      <div className="cp-session-sticky-inner">
        <div className="cp-session-title-group">
          <h1
            className={repeated && mobile ? "cp-sr-only" : undefined}
            title={title}
          >
            {title}
          </h1>
          {turnCount > 0 && (
            <span className="cp-session-turn-count">
              {copy(`${turnCount} 轮`, `${turnCount} turns`)}
            </span>
          )}
        </div>

        <div
          className={mobile ? "ib-v33-mob-hero-pills" : "ia-session-actions"}
          data-testid="feynman-companion-strip"
        >
          {sessionNote && (
            <button
              type="button"
              className={`ib-v5-skill-pill cp-session-note-btn${
                noteAccent ? " is-accent" : ""
              }${noteDanger ? " is-danger" : ""}${
                noteStatus === "synced" ? " is-synced" : ""
              }`}
              data-testid="session-header-note-btn"
              disabled={noteDisabled}
              title={
                sessionNote.error
                  ? sessionNote.error
                  : noteStatus === "synced"
                    ? copy("打开当前会话整理好的复习笔记", "Open compiled study notes for this session")
                    : noteStatus === "needs_update"
                      ? copy("将新增对话增量融合进已有笔记（自动保留你的手改）", "Merge new turns into your note while preserving edits")
                      : copy("一键整理整场对话为结构化学习笔记", "Compile this entire session into structured study notes")
              }
              onClick={() => sessionNote.onPrimaryAction()}
            >
              <Icon
                name={noteStatus === "synced" ? "check" : noteDanger ? "alert" : "file"}
                size={14}
              />
              <span>{sessionNote.label}</span>
              {noteStatus === "needs_update" && (
                <span className="cp-session-note-dot" aria-hidden="true" />
              )}
            </button>
          )}

          <button
            type="button"
            className="ib-v5-skill-pill"
            data-testid="header-voice-companion-btn"
            onClick={onVoiceCompanion}
          >
            {mobile ? (
              <span>
                <Icon name="audio" size={13} />
                {copy("语音伴学", "Voice")}
              </span>
            ) : (
              <>
                <Icon name="audio" size={14} />
                <span>{copy("语音伴学", "Voice")}</span>
              </>
            )}
          </button>

          {onStudy && (
            <button
              type="button"
              className="ib-v5-skill-pill"
              data-testid="header-study-pane-btn"
              aria-pressed={false}
              onClick={onStudy}
            >
              {!mobile && <Icon name="book" size={14} />}
              <span>{copy("精读", "Study")}</span>
            </button>
          )}

          {onSideQuestion && (sideThreadCount > 0 || sideQuestionOpen) && (
            <button
              type="button"
              className={`ib-v5-skill-pill${sideQuestionOpen ? " is-active" : ""}`}
              data-testid="header-side-question-btn"
              aria-pressed={sideQuestionOpen}
              onClick={onSideQuestion}
            >
              {!mobile && <Icon name="git-branch" size={13} />}
              <span>
                {sideThreadCount > 0
                  ? copy(`追问 (${sideThreadCount})`, `Side (${sideThreadCount})`)
                  : copy("追问", "Side")}
              </span>
            </button>
          )}

          <div className="cp-session-more-wrap" ref={moreWrapRef}>
            <button
              ref={moreBtnRef}
              type="button"
              className={`ib-v5-skill-pill cp-session-more-trigger${moreOpen ? " is-open" : ""}`}
              data-testid="session-header-more-btn"
              aria-haspopup="menu"
              aria-expanded={moreOpen}
              aria-controls={moreOpen ? moreMenuId : undefined}
              aria-label={copy("更多会话操作", "More session actions")}
              title={copy("更多会话操作", "More session actions")}
              onClick={() => setMoreOpen((v) => !v)}
            >
              <Icon name="more" size={15} />
            </button>

            {moreOpen && (
              <div
                id={moreMenuId}
                role="menu"
                className="cp-session-more-menu"
                data-testid="session-header-more-menu"
                aria-label={copy("更多会话操作", "More session actions")}
              >
                {sessionNote?.noteId && (
                  <>
                    <button
                      type="button"
                      role="menuitem"
                      className="cp-session-more-item"
                      data-testid="session-more-open-note"
                      onClick={() => {
                        setMoreOpen(false);
                        if (onOpenNote) onOpenNote(sessionNote.viewNoteUrl);
                        else sessionNote.onPrimaryAction();
                      }}
                    >
                      <Icon name="file" size={14} />
                      <span>{copy("查看已整理笔记", "Open compiled notes")}</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="cp-session-more-item"
                      data-testid="session-more-force-full-note"
                      disabled={sessionNote.busy || !sessionNote.canOrganize}
                      onClick={() => {
                        setMoreOpen(false);
                        sessionNote.onForceFull();
                      }}
                    >
                      <Icon name="sparkles" size={14} />
                      <span>{copy("全量重新整理笔记", "Recompile full session notes")}</span>
                    </button>
                    <div className="cp-session-more-sep" role="separator" />
                  </>
                )}

                <button
                  type="button"
                  role="menuitem"
                  className="cp-session-more-item"
                  data-testid="feynman-pill-cold-start"
                  onClick={() => {
                    setMoreOpen(false);
                    onIntake();
                  }}
                >
                  <Icon name="user" size={14} />
                  <span>{copy("反向访谈建档", "Profile Intake")}</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="cp-session-more-item"
                  data-testid="feynman-pill-podcast"
                  onClick={() => {
                    setMoreOpen(false);
                    onPodcast();
                  }}
                >
                  <Icon name="headphones" size={14} />
                  <span>{copy("合成双人播客", "Synthesize Podcast")}</span>
                </button>

                {onDeleteSession && (
                  <>
                    <div className="cp-session-more-sep" role="separator" />
                    <button
                      type="button"
                      role="menuitem"
                      className="cp-session-more-item is-danger"
                      data-testid="header-delete-session-btn"
                      aria-label={copy("删除当前对话", "Delete current conversation")}
                      onClick={() => {
                        setMoreOpen(false);
                        onDeleteSession();
                      }}
                    >
                      <Icon name="trash" size={14} />
                      <span>{copy("删除当前对话", "Delete conversation")}</span>
                    </button>
                  </>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {sessionNote?.error && (
        <div className="cp-session-note-error" role="alert" data-testid="session-header-note-error">
          <Icon name="alert" size={13} />
          <span>{sessionNote.error}</span>
        </div>
      )}

      {!sessionNote?.error && sessionNote?.conflict && sessionNote.noteId && (
        <div className="cp-session-note-conflict" role="status" data-testid="session-header-note-conflict">
          <Icon name="history" size={13} />
          <span>
            {copy(
              "检测到并发手动修改，本次编译已保存为冲突草稿。",
              "Concurrent manual edit detected; saved as a draft version.",
            )}
          </span>
          <button
            type="button"
            className="cp-session-note-conflict-link"
            onClick={() => {
              if (onOpenNote) onOpenNote(sessionNote.viewNoteUrl);
              else sessionNote.onPrimaryAction();
            }}
          >
            {copy("查看版本", "View versions")}
          </button>
        </div>
      )}
    </header>
  );
}
