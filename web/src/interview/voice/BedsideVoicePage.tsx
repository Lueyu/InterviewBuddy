import { useEffect, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { getWorkspace } from "../../api/client";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import { UnifiedProse } from "../kit/UnifiedProse";
import { useBedsideVoiceSession } from "./useBedsideVoiceSession";
import "./bedsideVoice.css";

function formatMmSs(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function BedsideInkHalo({ phase }: { phase: string }) {
  return (
    <div className={`bv-halo is-${phase}`} aria-hidden="true">
      <svg viewBox="0 0 220 220" width="220" height="220" className="bv-halo-svg">
        <circle cx="110" cy="110" r="88" className="bv-ring-outer" />
        <circle cx="110" cy="110" r="64" className="bv-ring-mid" />
        <path
          d="M110 38 A72 72 0 0 1 182 110"
          className="bv-arc-orbit"
          strokeLinecap="round"
        />
        <circle cx="110" cy="110" r="10" className="bv-core-dot" />
      </svg>
    </div>
  );
}

export default function BedsideVoicePage() {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const [params] = useSearchParams();
  const { activeWorkspace, demoReadonly } = useWorkspaceSession();
  const workspace = activeWorkspace || getWorkspace();
  const isDemo = workspace === "demo" || Boolean(demoReadonly);

  const rawProj = Number(params.get("project") || 0);
  const rawSid = Number(params.get("session") || 0);
  const initialProjectId = Number.isInteger(rawProj) && rawProj > 0 ? rawProj : undefined;
  const initialSessionId = Number.isInteger(rawSid) && rawSid > 0 ? rawSid : undefined;

  const vc = useBedsideVoiceSession({
    english,
    isDemo,
    initialProjectId,
    initialSessionId,
  });

  const [blackoutMode, setBlackoutMode] = useState(false);
  const [textOpen, setTextOpen] = useState(false);
  const [textDraft, setTextDraft] = useState("");
  const [confirmFinishOpen, setConfirmFinishOpen] = useState(false);
  const [noteSheetDismissed, setNoteSheetDismissed] = useState(false);

  const noteSheetOpen = vc.phase === "note_ready" && Boolean(vc.noteResult) && !noteSheetDismissed;

  useEffect(() => {
    if (vc.noteResult) {
      setNoteSheetDismissed(false);
    }
  }, [vc.noteResult]);

  // Escape dismissal across sheets + Spacebar shortcut for blind-tap stage when no sheet is open
  useEffect(() => {
    if (typeof window === "undefined") return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        if (textOpen) {
          ev.preventDefault();
          setTextOpen(false);
          return;
        }
        if (confirmFinishOpen) {
          ev.preventDefault();
          setConfirmFinishOpen(false);
          return;
        }
        if (noteSheetOpen) {
          ev.preventDefault();
          setNoteSheetDismissed(true);
          return;
        }
      }
      if (ev.code !== "Space" || ev.repeat) return;
      if (textOpen || confirmFinishOpen || noteSheetOpen) return;
      const tag = (ev.target as HTMLElement | null)?.tagName?.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "button" || tag === "a") return;
      ev.preventDefault();
      vc.handleStageTap();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [confirmFinishOpen, noteSheetOpen, textOpen, vc]);

  const groundingProjects = vc.sessionMeta?.grounding.project_names ?? [];
  const groundingJd = vc.sessionMeta?.grounding.active_jd_title ?? null;
  const groundingSummary = (() => {
    const parts: string[] = [];
    if (groundingProjects.length > 0) {
      parts.push(
        groundingProjects.length === 1
          ? groundingProjects[0]
          : `${groundingProjects[0]} +${groundingProjects.length - 1}`,
      );
    }
    if (groundingJd) parts.push(groundingJd);
    if (!parts.length) {
      return label("自由语音伴学 · 项目与概念随时聊", "Voice companion · projects & concepts");
    }
    return label(`已载入 ${parts.join(" · ")}`, `Loaded ${parts.join(" · ")}`);
  })();

  const primaryPrompt = (() => {
    switch (vc.phase) {
      case "booting":
        return label("正在载入你的项目与备战上下文…", "Loading your projects & prep context…");
      case "listening":
        return label(
          `正在听你说 · ${formatMmSs(vc.recordSeconds)} · 轻点屏幕发送`,
          `Listening · ${formatMmSs(vc.recordSeconds)} · Tap anywhere to send`,
        );
      case "transcribing":
      case "thinking":
        return vc.stageText || label("正在结合你的项目思考…", "Thinking with your projects…");
      case "speaking":
        return label("正在讲解 · 轻点屏幕随时打断", "Speaking · Tap anywhere to interrupt");
      case "paused":
        return label("已暂停 · 轻点屏幕直接插话", "Paused · Tap anywhere to speak");
      case "finishing":
        return label("正在整理学习笔记…", "Synthesizing study notes…");
      default:
        return label("轻点屏幕任意处开始聊", "Tap anywhere to start talking");
    }
  })();

  const secondaryHint = (() => {
    switch (vc.phase) {
      case "listening":
        return label("最长可连续口述 5 分钟，讲完再点一下", "Up to 5 minutes per turn; tap again when done");
      case "transcribing":
      case "thinking":
        return label("轻点屏幕可取消本轮", "Tap anywhere to cancel");
      case "speaking":
        return vc.ttsState.totalCount > 1
          ? label(
              `第 ${Math.min(vc.ttsState.activeIndex + 1, vc.ttsState.totalCount)} / ${vc.ttsState.totalCount} 段 · 打断后自动记住你听到哪`,
              `Segment ${Math.min(vc.ttsState.activeIndex + 1, vc.ttsState.totalCount)} / ${vc.ttsState.totalCount}`,
            )
          : label("深度讲解可自动展开至 5 分钟", "Deep walkthroughs adapt naturally up to 5 min");
      case "paused":
        return label("播报已暂停，可随时恢复或轻点屏幕提问", "Playback paused · resume or tap stage to ask");
      default:
        return label("聊项目架构、啃概念、练面试，聊完一键生成学习笔记", "Talk projects, concepts, and interviews — save notes when done");
    }
  })();

  const activeSubtitle =
    vc.phase === "speaking" || vc.phase === "paused"
      ? vc.ttsState.currentText || vc.liveReplyText
      : vc.phase === "thinking" || vc.phase === "transcribing"
        ? vc.lastUserText
        : vc.liveReplyText;

  const canPauseOrResume = vc.phase === "speaking" || vc.phase === "paused";
  const canReplayPrev = (vc.phase === "speaking" || vc.phase === "paused") && vc.ttsState.totalCount > 0;
  const canFinishNote =
    !isDemo &&
    Boolean(vc.sessionId) &&
    vc.phase !== "booting" &&
    vc.phase !== "finishing" &&
    vc.phase !== "note_ready";

  const handleTextSubmit = (ev: FormEvent) => {
    ev.preventDefault();
    const clean = textDraft.trim();
    if (!clean) return;
    setTextDraft("");
    setTextOpen(false);
    void vc.sendTextTurn(clean);
  };

  return (
    <div
      className={`bv-root${blackoutMode ? " is-blackout" : ""}`}
      data-testid="bedside-voice-page"
      data-phase={vc.phase}
    >
      <header className="bv-topbar">
        <Link to="/chat" className="bv-top-btn" data-testid="bedside-back-link">
          <Icon name="arrow-left" size={16} />
          <span>{label("返回", "Back")}</span>
        </Link>

        <div className="bv-top-actions">
          <button
            type="button"
            className={`bv-top-btn${blackoutMode ? " is-active" : ""}`}
            data-testid="bedside-blackout-toggle"
            aria-pressed={blackoutMode}
            onClick={() => setBlackoutMode((v) => !v)}
            title={label("极暗护眼：隐藏字幕只留微光", "Ultra-dim: hide captions for dark room")}
          >
            <Icon name={blackoutMode ? "eye-off" : "moon"} size={15} />
            <span>{label("暗屏", "Dim")}</span>
          </button>
          {!isDemo && (
            <button
              type="button"
              className="bv-top-btn"
              data-testid="bedside-fresh-session-btn"
              disabled={vc.phase === "booting" || vc.phase === "finishing"}
              onClick={vc.startFreshTopic}
              title={label("开启新的语音伴学话题", "Start fresh voice companion topic")}
            >
              <Icon name="plus" size={15} />
              <span>{label("新话题", "New")}</span>
            </button>
          )}
        </div>
      </header>

      <div className="bv-grounding-strip">
        <div className="bv-grounding-pill" data-testid="bedside-grounding-summary" title={groundingSummary}>
          <span>{groundingSummary}</span>
        </div>
      </div>

      {isDemo ? (
        <main className="bv-demo-stage" data-testid="bedside-demo-notice">
          <BedsideInkHalo phase="ready" />
          <h1>{label("语音伴学", "Voice Companion")}</h1>
          <p>
            {label(
              "演示工作区仅支持只读体验。登录个人账号并配置语音与对话模型后，即可语音深度聊项目、学概念，并在结束时一键生成学习笔记。",
              "Demo workspaces are read-only. Sign in with your workspace and configure speech + LLM keys to start hands-free voice learning.",
            )}
          </p>
          <div className="bv-demo-actions">
            <Link to="/chat" className="bv-pill-btn is-primary">
              {label("回到伴学对话", "Return to Chat")}
            </Link>
          </div>
        </main>
      ) : (
        <>
          <main className="bv-main">
            <button
              type="button"
              className={`bv-tap-stage is-${vc.phase}`}
              data-testid="bedside-tap-stage"
              disabled={vc.phase === "booting" || vc.phase === "finishing"}
              aria-label={primaryPrompt}
              onClick={vc.handleStageTap}
            >
              <BedsideInkHalo phase={vc.phase} />

              <p className="bv-status-primary" data-testid="bedside-status-primary">
                {primaryPrompt}
              </p>
              <p className="bv-status-secondary">{secondaryHint}</p>

              {!blackoutMode && activeSubtitle ? (
                <div className="bv-subtitle-box" data-testid="bedside-subtitle">
                  <p>{activeSubtitle}</p>
                </div>
              ) : null}

              {vc.ttsState.degradedToBrowser && !blackoutMode ? (
                <p className="bv-degraded-hint" data-testid="bedside-degraded-hint">
                  {label(
                    "云端音色暂不可用，当前已临时切至本机朗读",
                    "Cloud voice unavailable; temporarily using device speech",
                  )}
                </p>
              ) : null}
            </button>

            {vc.errorMsg && (
              <div className="bv-error-banner" role="alert" data-testid="bedside-error-banner">
                <span>{vc.errorMsg}</span>
                <div className="bv-error-actions">
                  {vc.needsAudioSetup && (
                    <Link
                      to={`/settings?tab=models&focus=${vc.needsAudioSetup}`}
                      className="bv-inline-link"
                    >
                      {label("去配置语音", "Configure Audio")}
                    </Link>
                  )}
                  <button
                    type="button"
                    className="bv-inline-link"
                    onClick={() => {
                      vc.clearError();
                      setTextOpen(true);
                    }}
                  >
                    {label("改用文字发一句", "Type instead")}
                  </button>
                  <button
                    type="button"
                    className="bv-inline-link"
                    onClick={vc.clearError}
                    aria-label={label("关闭提示", "Dismiss")}
                  >
                    <Icon name="close" size={14} />
                  </button>
                </div>
              </div>
            )}

            {vc.sessionMeta &&
              (!vc.sessionMeta.audio.asr_configured || !vc.sessionMeta.audio.tts_configured) &&
              !vc.errorMsg &&
              !blackoutMode && (
                <div className="bv-config-hint" data-testid="bedside-audio-config-hint">
                  <span>
                    {!vc.sessionMeta.audio.asr_configured
                      ? label("尚未配置语音转写，可先用文字发问或前往配置", "ASR key not configured · type or set up")
                      : label("尚未配置云端朗读 Key，当前将使用本机朗读", "Cloud TTS key not configured")}
                  </span>
                  <Link
                    to={`/settings?tab=models&focus=${!vc.sessionMeta.audio.asr_configured ? "asr" : "tts"}`}
                    className="bv-inline-link"
                  >
                    {label("配置", "Setup")}
                  </Link>
                </div>
              )}
          </main>

          <footer className="bv-dock" aria-label={label("语音伴学控制", "Voice companion controls")}>
            <button
              type="button"
              className="bv-dock-btn"
              data-testid="bedside-pause-btn"
              disabled={!canPauseOrResume}
              onClick={vc.togglePause}
            >
              <Icon name={vc.phase === "paused" ? "play" : "pause"} size={16} />
              <span>{vc.phase === "paused" ? label("继续", "Resume") : label("暂停", "Pause")}</span>
            </button>

            <button
              type="button"
              className="bv-dock-btn"
              data-testid="bedside-replay-prev-btn"
              disabled={!canReplayPrev}
              onClick={vc.replayPrevious}
            >
              <Icon name="history" size={16} />
              <span>{label("重听上句", "Replay")}</span>
            </button>

            <button
              type="button"
              className={`bv-dock-btn${textOpen ? " is-active" : ""}`}
              data-testid="bedside-text-toggle-btn"
              aria-pressed={textOpen}
              onClick={() => setTextOpen((v) => !v)}
            >
              <Icon name="edit" size={16} />
              <span>{label("打字", "Type")}</span>
            </button>

            <button
              type="button"
              className="bv-dock-btn is-accent"
              data-testid="bedside-finish-note-btn"
              disabled={!canFinishNote}
              onClick={() => setConfirmFinishOpen(true)}
            >
              <Icon name="file" size={16} />
              <span>{label("结束记笔记", "End & Note")}</span>
            </button>
          </footer>
        </>
      )}

      {textOpen && (
        <div className="bv-sheet-backdrop" onClick={() => setTextOpen(false)}>
          <form
            className="bv-text-sheet"
            role="dialog"
            aria-modal="true"
            aria-label={label("文字发一句", "Type a turn")}
            data-testid="bedside-text-sheet"
            onSubmit={handleTextSubmit}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="bv-sheet-head">
              <strong>{label("文字发一句（同样走语音伴学与朗读）", "Type a turn (spoken reply stays on)")}</strong>
              <button
                type="button"
                className="bv-top-btn"
                onClick={() => setTextOpen(false)}
                aria-label={label("关闭", "Close")}
              >
                <Icon name="close" size={15} />
              </button>
            </div>
            <textarea
              data-testid="bedside-text-input"
              rows={3}
              value={textDraft}
              onChange={(e) => setTextDraft(e.target.value)}
              placeholder={label("例如：结合我项目里的状态机，考我两个并发追问…", "Ask about your projects, concepts, or interview prep…")}
              autoFocus
            />
            <div className="bv-sheet-actions">
              <button type="button" className="bv-pill-btn" onClick={() => setTextOpen(false)}>
                {label("取消", "Cancel")}
              </button>
              <button
                type="submit"
                className="bv-pill-btn is-primary"
                data-testid="bedside-text-send-btn"
                disabled={!textDraft.trim()}
              >
                {label("发送并播报", "Send & Speak")}
              </button>
            </div>
          </form>
        </div>
      )}

      {confirmFinishOpen && (
        <div className="bv-sheet-backdrop" onClick={() => setConfirmFinishOpen(false)}>
          <div
            className="bv-confirm-sheet"
            role="dialog"
            aria-modal="true"
            data-testid="bedside-finish-confirm-dialog"
            onClick={(e) => e.stopPropagation()}
          >
            <h2>{label("结束本次语音伴学并生成学习笔记？", "End session & generate study notes?")}</h2>
            <p>
              {label(
                "系统会去口语化整理刚才讨论的概念、项目面试要点与盲区，仅保存为学习笔记，不会自动改动你的 SRS 复习卡或长期记忆。",
                "We will distill your spoken session into a clean study note without modifying SRS cards or long-term memory.",
              )}
            </p>
            <div className="bv-sheet-actions">
              <button
                type="button"
                className="bv-pill-btn"
                onClick={() => setConfirmFinishOpen(false)}
              >
                {label("继续聊", "Keep talking")}
              </button>
              <button
                type="button"
                className="bv-pill-btn is-primary"
                data-testid="bedside-confirm-finish-btn"
                onClick={() => {
                  setConfirmFinishOpen(false);
                  void vc.finishAndGenerateNote();
                }}
              >
                {label("确认生成笔记", "Generate Note")}
              </button>
            </div>
          </div>
        </div>
      )}

      {noteSheetOpen && vc.noteResult && (
        <div className="bv-sheet-backdrop" onClick={() => setNoteSheetDismissed(true)}>
          <section
            className="bv-note-sheet"
            role="dialog"
            aria-modal="true"
            data-testid="bedside-note-result-sheet"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="bv-sheet-head">
              <div>
                <p className="bv-note-eyebrow">
                  {label("学习笔记已保存 · 未修改记忆与复习卡", "Study note saved · Memory & SRS untouched")}
                </p>
                <h2>{vc.noteResult.title}</h2>
              </div>
              <button
                type="button"
                className="bv-top-btn"
                onClick={() => setNoteSheetDismissed(true)}
                aria-label={label("关闭", "Close")}
              >
                <Icon name="close" size={16} />
              </button>
            </header>

            <div className="bv-note-body" data-testid="bedside-note-body">
              <UnifiedProse text={vc.noteResult.body} />
            </div>

            <footer className="bv-note-footer">
              <Link
                to="/library/notes"
                className="bv-pill-btn is-primary"
                data-testid="bedside-open-notes-library-link"
              >
                {label("在笔记库查看", "Open Notes Library")}
              </Link>
              {vc.sessionId && (
                <Link
                  to={`/chat/${vc.sessionId}`}
                  className="bv-pill-btn"
                  data-testid="bedside-open-chat-transcript-link"
                >
                  {label("查看对话原文", "View Transcript")}
                </Link>
              )}
              <button
                type="button"
                className="bv-pill-btn"
                data-testid="bedside-start-new-round-btn"
                onClick={vc.startFreshTopic}
              >
                {label("开始新一轮", "New Session")}
              </button>
            </footer>
          </section>
        </div>
      )}
    </div>
  );
}
