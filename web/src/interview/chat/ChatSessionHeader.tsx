import { Icon } from "../kit/Icon";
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
  canClearChat?: boolean;
  clearingChat?: boolean;
  onClearChat?: () => Promise<void> | void;
  canSynthesizeNote?: boolean;
  synthesizingNote?: boolean;
  onSynthesizeNote?: () => Promise<void> | void;
  onStudy?: () => void;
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
  canClearChat = false,
  clearingChat = false,
  onClearChat,
  canSynthesizeNote = false,
  synthesizingNote = false,
  onSynthesizeNote,
  onStudy,
  onIntake,
  onPodcast,
  onVoiceCompanion,
  onDeleteSession,
}: Props) {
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
  return (
    <header className={mobile ? "ia-session-header" : "ia-chat-heading"}>
      <h1 className={repeated ? "cp-sr-only" : undefined}>{title}</h1>
      <div
        className={mobile ? "ib-v33-mob-hero-pills" : "ia-session-actions"}
        data-testid="feynman-companion-strip"
      >
        <button type="button" className="ib-v5-skill-pill" data-testid="feynman-pill-cold-start" onClick={onIntake}>
          {!mobile && <Icon name="user" size={14} />}
          <span>{copy("建档", "Intake")}</span>
        </button>
        <button type="button" className="ib-v5-skill-pill" data-testid="feynman-pill-podcast" onClick={onPodcast}>
          {!mobile && <Icon name="headphones" size={14} />}
          <span>{copy("播客", "Podcast")}</span>
        </button>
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
            className={`ib-v5-skill-pill${studyOpen ? " is-active" : ""}`}
            data-testid="header-study-pane-btn"
            aria-pressed={Boolean(studyOpen)}
            onClick={onStudy}
          >
            {!mobile && <Icon name="book" size={14} />}
            <span>{copy("精读", "Study")}</span>
          </button>
        )}
        {onDeleteSession && (
          <button
            type="button"
            className="ib-v5-skill-pill ia-session-delete-btn"
            data-testid="header-delete-session-btn"
            aria-label={copy("删除当前对话", "Delete current conversation")}
            title={copy("删除当前对话", "Delete current conversation")}
            onClick={onDeleteSession}
          >
            {mobile ? (
              <span>
                <Icon name="trash" size={14} />
              </span>
            ) : (
              <Icon name="trash" size={14} />
            )}
          </button>
        )}
      </div>
    </header>
  );
}
