import type { Ref } from "react";
import { Icon } from "../kit/Icon";

export function titleForPrompt(prompt: string) {
  return prompt.replace(/\s+/g, " ").slice(0, 80);
}

type Props = {
  mobile: boolean;
  english: boolean;
  title: string;
  firstPrompt?: string;
  onIntake: () => void;
  onPodcast: () => void;
  onDebrief: () => void;
  debriefTrigger?: Ref<HTMLButtonElement>;
  onVoice: () => void;
};

export function ChatSessionHeader({
  mobile, english, title, firstPrompt, onIntake, onPodcast, onDebrief, debriefTrigger, onVoice,
}: Props) {
  const copy = (zh: string, en: string) => english ? en : zh;
  const skills = (
    <>
      <button type="button" className="ib-v5-skill-pill" data-testid="feynman-pill-cold-start" onClick={onIntake}>
        <span>{copy("项目建档", mobile ? "Intake" : "Profile Intake")}</span>
      </button>
      <button type="button" className="ib-v5-skill-pill" data-testid="feynman-pill-podcast" onClick={onPodcast}>
        <span>{mobile ? copy("通勤播客", "Podcast") : copy("合成通勤播客", "Commute Podcast")}</span>
      </button>
    </>
  );
  const actions = (
    <>
      <button type="button" className={mobile ? undefined : "cp-voice-pod-launch-btn"} data-testid="open-debrief-panel-btn"
        ref={debriefTrigger} aria-haspopup="dialog" onClick={onDebrief}>
        {!mobile && <Icon name="history" size={14} />}
        <span>{copy("面后复盘", "Debrief")}</span>
      </button>
      <button type="button" className={mobile ? undefined : "cp-voice-pod-launch-btn"} data-testid="open-voice-call-pod-btn" onClick={onVoice}>
        {!mobile && <Icon name="audio" size={14} />}
        <span>{mobile ? copy("语音模考", "Voice") : copy("语音模拟面", "Voice Mock")}</span>
      </button>
    </>
  );

  if (mobile) {
    const repeated = !!firstPrompt && title === titleForPrompt(firstPrompt);
    return (
      <header className="ia-session-header">
        <h1 className={repeated ? "cp-sr-only" : undefined}>{title}</h1>
        <div className="ib-v33-mob-hero-pills" data-testid="feynman-companion-strip">
          {skills}
          {actions}
        </div>
      </header>
    );
  }

  return (
    <>
      <div className="ib-v5-feynman-strip is-compact" data-testid="feynman-companion-strip">
        <div className="ib-v5-skill-pills">{skills}</div>
      </div>
      <header className="ia-chat-heading ia-chat-heading--minimal">
        <h1>{title}</h1>
        <div className="cp-chat-head-actions">{actions}</div>
      </header>
    </>
  );
}
