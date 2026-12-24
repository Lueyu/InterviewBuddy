import { useEffect, useRef, useState } from "react";
import { Icon } from "../kit/Icon";

export interface StudyChatHeaderProps {
  mobile: boolean;
  english: boolean;
  messageCount?: number;
  canClearChat?: boolean;
  clearingChat?: boolean;
  onClearChat?: () => Promise<void> | void;
  canSynthesizeNote?: boolean;
  synthesizingNote?: boolean;
  onSynthesizeNote?: () => Promise<void> | void;
}

export function StudyChatHeader({
  mobile,
  english,
  messageCount = 0,
  canClearChat = false,
  clearingChat = false,
  onClearChat,
  canSynthesizeNote = false,
  synthesizingNote = false,
  onSynthesizeNote,
}: StudyChatHeaderProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const [confirmClearOpen, setConfirmClearOpen] = useState(false);
  const confirmRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!confirmClearOpen) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setConfirmClearOpen(false);
    };
    const onDown = (ev: Event) => {
      if (confirmRef.current && !confirmRef.current.contains(ev.target as Node)) {
        setConfirmClearOpen(false);
      }
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onDown);
    };
  }, [confirmClearOpen]);

  useEffect(() => {
    if (!canClearChat && confirmClearOpen) setConfirmClearOpen(false);
  }, [canClearChat, confirmClearOpen]);

  async function handleConfirmClear() {
    if (!onClearChat || clearingChat) return;
    await onClearChat();
    setConfirmClearOpen(false);
  }

  return (
    <header
      className={`cp-study-chat-header${mobile ? " is-mobile" : ""}`}
      data-testid="study-chat-header"
      ref={confirmRef}
    >
      <div className="cp-study-chat-header-bar">
        <div className="cp-study-chat-header-title">
          <h1>{copy("精讲伴学对话", "Study Chat")}</h1>
          {messageCount > 0 && (
            <span className="cp-study-chat-count">
              {copy(`${messageCount} 条消息`, `${messageCount} msgs`)}
            </span>
          )}
        </div>
        <div className="cp-study-chat-header-actions">
          {onSynthesizeNote && (
            <button
              type="button"
              className="cp-study-hdr-btn is-accent"
              data-testid="study-header-synthesize-note-btn"
              disabled={!canSynthesizeNote || synthesizingNote}
              title={
                !canSynthesizeNote
                  ? copy("请先加载精讲教材且有已完成的对话后再生成笔记", "Load a lesson with completed replies to synthesize notes")
                  : copy("从当前精讲对话提炼 Markdown 笔记草稿", "Synthesize Markdown notes from this chat")
              }
              onClick={() => void onSynthesizeNote()}
            >
              <Icon name="sparkles" size={14} />
              <span>
                {synthesizingNote
                  ? copy("提炼中…", "Synthesizing…")
                  : copy("生成笔记", "Make Notes")}
              </span>
            </button>
          )}
          {onClearChat && (
            <button
              type="button"
              className={`cp-study-hdr-btn${confirmClearOpen ? " is-danger-active" : ""}`}
              data-testid="study-header-clear-chat-btn"
              aria-expanded={confirmClearOpen}
              disabled={!canClearChat || clearingChat}
              onClick={() => setConfirmClearOpen((v) => !v)}
            >
              <Icon name="trash" size={14} />
              <span>{clearingChat ? copy("清空中…", "Clearing…") : copy("清空对话", "Clear Chat")}</span>
            </button>
          )}
        </div>
      </div>

      {confirmClearOpen && (
        <div
          className="cp-study-clear-confirm"
          role="alertdialog"
          aria-label={copy("清空当前精讲对话", "Clear current study chat")}
          data-testid="study-clear-confirm-popover"
        >
          <div className="cp-study-clear-confirm-head">
            <Icon name="trash" size={15} />
            <strong>{copy("清空当前精讲对话？", "Clear this study chat?")}</strong>
          </div>
          <p>
            {copy(
              `将清空左侧 ${messageCount} 条历史消息与临时上下文；右侧「个人笔记」及精讲教材不受影响。`,
              `This deletes all ${messageCount} messages in this chat. Your right-hand Personal Notes and lesson stay untouched.`,
            )}
          </p>
          <div className="cp-study-clear-confirm-actions">
            <button
              type="button"
              className="cp-study-hdr-btn"
              disabled={clearingChat}
              onClick={() => setConfirmClearOpen(false)}
            >
              {copy("取消", "Cancel")}
            </button>
            <button
              type="button"
              className="cp-study-hdr-btn is-danger-solid"
              data-testid="study-clear-confirm-btn"
              disabled={clearingChat}
              onClick={() => void handleConfirmClear()}
            >
              {clearingChat ? copy("清空中…", "Clearing…") : copy("确认清空", "Clear")}
            </button>
          </div>
        </div>
      )}
    </header>
  );
}
