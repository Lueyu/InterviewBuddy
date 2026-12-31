import { useEffect, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { getWorkspace } from "../../api/client";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import { resolveReturnToChatTarget } from "../kit/internalLinks";
import { UnifiedProse } from "../kit/UnifiedProse";
import { DuplexInkHalo, type DuplexHaloState } from "./DuplexInkHalo";
import { useBedsideVoiceSession } from "./useBedsideVoiceSession";
import "./bedsideVoice.css";

function formatMmSs(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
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
  const initialTopic = (params.get("topic") || "").trim().slice(0, 120) || undefined;
  const backTarget = resolveReturnToChatTarget(params.get("from")) || "/chat";

  const vc = useBedsideVoiceSession({
    english,
    isDemo,
    initialProjectId,
    initialSessionId,
    initialTopic,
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

  // Escape dismissal across sheets + Spacebar shortcut for stage control when no sheet is open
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
    if (initialTopic) parts.push(initialTopic);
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

  const isHandsFree = vc.duplexMode === "hands_free";
  const isMicLive =
    (isHandsFree && vc.handsFreeArmed && !vc.muted && vc.phase !== "note_ready") ||
    (!isHandsFree && vc.phase === "listening");

  const showDegradedRecovery =
    !isDemo &&
    vc.phase !== "booting" &&
    vc.phase !== "note_ready" &&
    vc.phase !== "finishing" &&
    vc.turnCount === 0 &&
    !vc.liveReplyText &&
    (vc.micDenied || (Boolean(vc.sessionMeta) && !vc.sessionMeta?.audio.asr_configured));

  const haloState: DuplexHaloState = (() => {
    if (vc.phase === "booting") return "skeleton";
    if (showDegradedRecovery) return "degraded";
    if (vc.bargeInFlash) return "bargein";
    if (vc.phase === "listening") return "listening";
    if (vc.phase === "speaking") return "speaking";
    if (vc.phase === "transcribing" || vc.phase === "thinking" || vc.phase === "finishing") {
      return "thinking";
    }
    return "ready";
  })();

  const primaryPrompt = (() => {
    switch (vc.phase) {
      case "booting":
        return label("正在载入上下文…", "Loading context…");
      case "listening":
        return isHandsFree && vc.handsFreeArmed
          ? label("正在听你说", "Listening")
          : label("正在听你说", "Listening");
      case "transcribing":
      case "thinking":
        return vc.stageText || label("正在结合你的项目思考…", "Thinking with your projects…");
      case "speaking":
        return label("正在讲解", "Speaking");
      case "paused":
        return label("已暂停", "Paused");
      case "finishing":
        return label("正在整理学习笔记…", "Synthesizing study notes…");
      default:
        return isHandsFree
          ? label("准备好了，开口就能聊", "Ready to talk")
          : label("轻点声纹开始说话", "Tap to start speaking");
    }
  })();

  const secondaryHint = (() => {
    switch (vc.phase) {
      case "listening":
        return isHandsFree && vc.handsFreeArmed
          ? label("停顿约 1.1 秒自动发送 · 轻点声纹环可立即发给导师", "Auto-sends after a brief pause · Tap halo to send now")
          : label("讲完轻点声纹环发送给导师", "Tap halo again to send");
      case "transcribing":
      case "thinking":
        return label("轻点声纹可取消本轮", "Tap halo to cancel");
      case "speaking":
        return vc.ttsState.totalCount > 1
          ? label(
              `第 ${String(Math.min(vc.ttsState.activeIndex + 1, vc.ttsState.totalCount)).padStart(2, "0")} / ${String(vc.ttsState.totalCount).padStart(2, "0")} 句 · 流畅语音伴学中`,
              `Sentence ${Math.min(vc.ttsState.activeIndex + 1, vc.ttsState.totalCount)} / ${vc.ttsState.totalCount}`,
            )
          : label("流畅语音伴学中", "Voice companion active");
      case "paused":
        return label("点击下方继续播报，或轻点声纹直接提问", "Resume below or tap halo to ask");
      default:
        return label("聊项目架构、拆盲区，结束后可一键整理成学习笔记", "Discuss projects & concepts — save clean notes when done");
    }
  })();

  const activeSubtitle =
    vc.phase === "speaking" || vc.phase === "paused"
      ? vc.ttsState.currentText || vc.liveReplyText
      : vc.phase === "thinking" || vc.phase === "transcribing"
        ? vc.lastUserText
        : vc.liveReplyText;

  const canPauseOrResume =
    vc.phase === "speaking" ||
    vc.phase === "paused" ||
    (vc.phase === "listening" && isHandsFree && vc.handsFreeArmed);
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
      data-duplex-mode={vc.duplexMode}
    >
      <header className="bv-topbar">
        <div className="bv-top-left">
          <Link to={backTarget} className="bv-top-btn bv-back-btn" data-testid="bedside-back-link">
            <Icon name="arrow-left" size={15} />
            <span className="bv-top-btn-label">{label("返回伴学", "Back")}</span>
          </Link>

          {!isDemo && vc.phase !== "booting" && (
            <div
              className="bv-grounding-pill bv-grounding-pill--desktop"
              data-testid="bedside-grounding-summary"
              title={groundingSummary}
            >
              <i className="bv-online-dot" aria-hidden="true" />
              <span>{groundingSummary}</span>
            </div>
          )}
        </div>

        {!isDemo && (
          <div className="bv-top-actions">
            <div
              className="bv-mode-segment"
              role="group"
              aria-label={label("收音模式", "Voice input mode")}
            >
              <button
                type="button"
                className={`bv-mode-seg-btn${isHandsFree ? " is-active" : ""}`}
                data-testid="bedside-mode-handsfree-btn"
                aria-pressed={isHandsFree}
                onClick={() => vc.setDuplexMode("hands_free")}
              >
                {isHandsFree && <i className="bv-online-dot" aria-hidden="true" />}
                <span>{label("免按住", "Hands-free")}</span>
              </button>
              <button
                type="button"
                className={`bv-mode-seg-btn${!isHandsFree ? " is-active" : ""}`}
                data-testid="bedside-mode-tap-btn"
                aria-pressed={!isHandsFree}
                onClick={() => vc.setDuplexMode("tap")}
              >
                <span>{label("点击说", "Tap")}</span>
              </button>
            </div>

            <button
              type="button"
              className={`bv-top-btn${blackoutMode ? " is-active" : ""}`}
              data-testid="bedside-blackout-toggle"
              aria-pressed={blackoutMode}
              onClick={() => setBlackoutMode((v) => !v)}
              title={label("暗屏护眼：隐藏字幕只留微光", "Ultra-dim: hide captions for dark room")}
            >
              <Icon name={blackoutMode ? "eye-off" : "moon"} size={15} />
              <span className="bv-top-btn-label">{label("暗屏", "Dim")}</span>
            </button>

            <button
              type="button"
              className="bv-top-btn"
              data-testid="bedside-fresh-session-btn"
              disabled={vc.phase === "booting" || vc.phase === "finishing"}
              onClick={vc.startFreshTopic}
              title={label("开启新的语音伴学话题", "Start fresh voice companion topic")}
            >
              <Icon name="plus" size={15} />
              <span className="bv-top-btn-label">{label("新话题", "New")}</span>
            </button>
          </div>
        )}
      </header>

      {!isDemo && vc.phase !== "booting" && (
        <div className="bv-grounding-strip">
          <div className="bv-grounding-pill" title={groundingSummary}>
            <i className="bv-online-dot" aria-hidden="true" />
            <span>{groundingSummary}</span>
          </div>
        </div>
      )}

      {isDemo ? (
        <main className="bv-demo-stage" data-testid="bedside-demo-notice">
          <DuplexInkHalo state="ready" label={label("语音伴学只读预览", "Voice companion preview")} />
          <h1>{label("演示工作区仅支持只读体验", "Demo workspace is read-only")}</h1>
          <p>
            {label(
              "演示工作区仅支持只读体验，不会申请麦克风权限也不会发起后台写入。登录个人账号并配置语音与对话模型后，即可语音深度聊项目、学概念，并在结束时一键生成学习笔记。",
              "Demo workspaces are read-only and never request microphone access. Sign in with your workspace and configure speech + LLM keys for hands-free voice learning.",
            )}
          </p>
          <div className="bv-demo-actions">
            <Link to={backTarget} className="bv-pill-btn is-primary">
              <Icon name="arrow-left" size={15} />
              <span>{label("回到伴学对话", "Return to Chat")}</span>
            </Link>
          </div>
        </main>
      ) : vc.phase === "booting" ? (
        <>
          <main className="bv-main" data-testid="bedside-boot-skeleton" aria-busy="true">
            <div className="bv-skeleton-stage">
              <div className="bv-sk-pill" />
              <DuplexInkHalo state="skeleton" />
              <div className="bv-sk-title" />
              <div className="bv-sk-sub" />
            </div>
          </main>
          <footer className="bv-dock-zone" aria-hidden="true">
            <div className="bv-dock bv-dock--skeleton">
              <span className="bv-sk-circle" />
              <span className="bv-sk-circle" />
              <span className="bv-sk-circle" />
              <span className="bv-sk-circle" />
            </div>
          </footer>
        </>
      ) : (
        <>
          <main className="bv-main">
            {showDegradedRecovery ? (
              <section className="bv-degraded-stage" data-testid="bedside-degraded-recovery">
                <DuplexInkHalo state="degraded" label={label("语音服务待配置", "Audio setup required")} />
                <h1 className="bv-status-heading">
                  {vc.micDenied
                    ? label("麦克风权限未开启", "Microphone permission denied")
                    : label("尚未配置语音转写服务", "Speech recognition not configured")}
                </h1>
                <p className="bv-degraded-copy">
                  {vc.micDenied
                    ? label(
                        "浏览器已拒绝访问麦克风。请在地址栏允许麦克风权限后重试，或直接改用打字继续本轮伴学。",
                        "Browser blocked microphone access. Allow access in your browser bar or continue by typing.",
                      )
                    : english
                      ? "No SiliconFlow or compatible ASR key detected. Configure audio settings or type to continue."
                      : ["未检测到硅基流动或兼容语音转写 Key。", "配置后即可开启免按住连续对话，", "或先直接打字发一句。"].map((s) => <span key={s} className="bv-copy-clause">{s}</span>)}
                </p>
                <div className="bv-degraded-actions" data-testid="bedside-audio-config-hint">
                  {vc.micDenied ? (
                    <button
                      type="button"
                      className="bv-pill-btn is-primary"
                      onClick={vc.armHandsFree}
                    >
                      <Icon name="mic" size={15} />
                      <span>{label("重新申请麦克风", "Retry Microphone")}</span>
                    </button>
                  ) : (
                    <Link
                      to="/settings?tab=models&focus=asr"
                      className="bv-pill-btn is-primary"
                    >
                      <Icon name="settings" size={15} />
                      <span>{label("去配置语音服务", "Configure Voice Service")}</span>
                    </Link>
                  )}
                  <button
                    type="button"
                    className="bv-pill-btn"
                    onClick={() => setTextOpen(true)}
                  >
                    {label("改用打字继续聊", "Continue by Typing")}
                  </button>
                </div>
                <p className="bv-degraded-footnote">
                  {english
                    ? "If only cloud TTS is missing, device speech keeps replies audible."
                    : ["若仅缺云端音色，", "将自动切至本机朗读，", "不中断对话。"].map((s) => <span key={s} className="bv-copy-clause">{s}</span>)}
                </p>
              </section>
            ) : (
              <div className="bv-stage-shell">
                <button
                  type="button"
                  className={`bv-tap-stage is-${vc.phase}`}
                  data-testid="bedside-tap-stage"
                  disabled={vc.phase === "finishing"}
                  aria-label={primaryPrompt}
                  onClick={vc.handleStageTap}
                >
                  <DuplexInkHalo
                    state={haloState}
                    bars={vc.phase === "listening" && isHandsFree ? vc.vad.bars : undefined}
                    energy={vc.phase === "listening" && isHandsFree ? vc.vad.level : 0}
                  />

                  <div className="bv-status-row">
                    <h1 className="bv-status-primary" data-testid="bedside-status-primary">
                      {primaryPrompt}
                    </h1>
                    {vc.phase === "listening" && (
                      <span className="bv-timer-chip">{formatMmSs(vc.recordSeconds)}</span>
                    )}
                    {vc.phase === "speaking" && (
                      <span className="bv-bargein-pill">
                        <i className="bv-online-dot" aria-hidden="true" />
                        <span>
                          {isHandsFree && vc.handsFreeArmed && !vc.muted
                            ? label("随时开口即可打断", "Speak anytime to interrupt")
                            : label("轻点声纹随时打断", "Tap halo to interrupt")}
                        </span>
                      </span>
                    )}
                  </div>

                  {vc.phase === "listening" && isHandsFree && (
                    <div className="bv-vad-meter" data-testid="bedside-vad-meter" aria-hidden="true">
                      <span
                        className={`bv-vad-meter-fill${vc.vad.hangoverProgress > 0 ? " is-hangover" : ""}`}
                        style={{
                          width: `${Math.round(
                            Math.max(
                              8,
                              vc.vad.hangoverProgress > 0
                                ? vc.vad.hangoverProgress * 100
                                : vc.vad.level * 100,
                            ),
                          )}%`,
                        }}
                      />
                    </div>
                  )}

                  <p className="bv-status-secondary">{secondaryHint}</p>
                </button>

                {vc.phase === "ready" && (
                  <div className="bv-ready-cta-group">
                    <button
                      type="button"
                      className="bv-pill-btn is-primary"
                      data-testid="bedside-start-duplex-btn"
                      onClick={vc.handleStageTap}
                    >
                      <Icon name="mic" size={15} />
                      <span>
                        {isHandsFree
                          ? label("开启自由对话", "Start Hands-Free Chat")
                          : label("点击开始说话", "Start Speaking")}
                      </span>
                    </button>
                    <button
                      type="button"
                      className="bv-quiet-link"
                      onClick={() => setTextOpen(true)}
                    >
                      {label("也可以先打字发一句", "Or type a message first")}
                    </button>
                  </div>
                )}

                {!blackoutMode && activeSubtitle ? (
                  <div className="bv-subtitle-box" data-testid="bedside-subtitle">
                    {vc.phase === "listening" && (
                      <span className="bv-subtitle-kicker">{label("上一轮要点", "Previous reply")}</span>
                    )}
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
              </div>
            )}

            {vc.errorMsg && !showDegradedRecovery && (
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
                    {label("改用打字继续", "Type instead")}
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
              vc.sessionMeta.audio.asr_configured &&
              !vc.sessionMeta.audio.tts_configured &&
              !vc.errorMsg &&
              !blackoutMode && (
                <div className="bv-config-hint" data-testid="bedside-audio-config-hint">
                  <span>
                    {label("尚未配置云端音色，当前将自动使用本机朗读", "Cloud TTS not configured; using device speech")}
                  </span>
                  <Link to="/settings?tab=models&focus=tts" className="bv-inline-link">
                    {label("去配置音色", "Setup TTS")}
                  </Link>
                </div>
              )}
          </main>

          <footer className="bv-dock-zone" aria-label={label("语音伴学控制", "Voice companion controls")}>
            <div className="bv-dock">
              <button
                type="button"
                className={`bv-dock-btn${isMicLive ? " is-live" : ""}`}
                data-testid="bedside-mic-toggle-btn"
                aria-pressed={isMicLive}
                disabled={vc.phase === "finishing"}
                onClick={vc.toggleMute}
              >
                <span className="bv-dock-circle">
                  <Icon name={isMicLive ? "mic" : "mic-off"} size={17} />
                </span>
                <span className="bv-dock-label">
                  {isMicLive ? label("麦克风开", "Mic On") : label("已静音", "Muted")}
                </span>
                <i className="bv-dock-dot" aria-hidden="true" />
              </button>

              <button
                type="button"
                className="bv-dock-btn"
                data-testid="bedside-pause-btn"
                disabled={!canPauseOrResume}
                onClick={vc.togglePause}
              >
                <span className="bv-dock-circle">
                  <Icon name={vc.phase === "paused" ? "play" : "pause"} size={17} />
                </span>
                <span className="bv-dock-label">
                  {vc.phase === "paused" ? label("继续", "Resume") : label("暂停", "Pause")}
                </span>
                <i className="bv-dock-dot" aria-hidden="true" />
              </button>

              <button
                type="button"
                className="bv-dock-btn"
                data-testid="bedside-replay-prev-btn"
                disabled={!canReplayPrev}
                onClick={vc.replayPrevious}
              >
                <span className="bv-dock-circle">
                  <Icon name="history" size={17} />
                </span>
                <span className="bv-dock-label">{label("重听上句", "Replay")}</span>
                <i className="bv-dock-dot" aria-hidden="true" />
              </button>

              <button
                type="button"
                className={`bv-dock-btn${textOpen ? " is-active" : ""}`}
                data-testid="bedside-text-toggle-btn"
                aria-pressed={textOpen}
                onClick={() => setTextOpen((v) => !v)}
              >
                <span className="bv-dock-circle">
                  <Icon name="edit" size={17} />
                </span>
                <span className="bv-dock-label">{label("打字", "Type")}</span>
                <i className="bv-dock-dot" aria-hidden="true" />
              </button>

              <button
                type="button"
                className="bv-dock-btn is-primary-dock"
                data-testid="bedside-finish-note-btn"
                disabled={!canFinishNote}
                onClick={() => setConfirmFinishOpen(true)}
              >
                <span className="bv-dock-circle">
                  <Icon name="file" size={17} />
                </span>
                <span className="bv-dock-label">{label("记笔记", "Note")}</span>
                <i className="bv-dock-dot" aria-hidden="true" />
              </button>
            </div>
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
              <strong>{label("文字发一句（播报保持开启）", "Type a turn (spoken reply stays on)")}</strong>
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
            aria-labelledby="bv-confirm-finish-title"
            data-testid="bedside-finish-confirm-dialog"
            onClick={(e) => e.stopPropagation()}
          >
            <h2 id="bv-confirm-finish-title">{label("结束本次语音伴学并生成学习笔记？", "End session & generate study notes?")}</h2>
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
                {label("生成学习笔记", "Generate Note")}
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
            aria-labelledby="bv-note-sheet-title"
            data-testid="bedside-note-result-sheet"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="bv-sheet-head">
              <div>
                <p className="bv-note-eyebrow">
                  {label("学习笔记已保存 · 未修改记忆与复习卡", "Study note saved · Memory & SRS untouched")}
                </p>
                <h2 id="bv-note-sheet-title">{vc.noteResult.title}</h2>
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
