import { memo, useCallback, useRef, type ReactNode } from "react";
import {
  ArrowUpRight,
  BookOpen,
  Briefcase,
  ClipboardCheck,
  FileText,
  FolderGit2,
  FolderOpen,
  Link2,
  Sparkles,
  Target,
} from "lucide-react";
import { Link, type NavigateFunction } from "react-router-dom";
import { useT } from "../../i18n";
import { ErrorNotice } from "../kit/ErrorNotice";
import { Icon as KitIcon } from "../kit/Icon";
import { appendFromChatParam, parseInternalEntityLink } from "../kit/internalLinks";
import { UnifiedProse } from "../kit/UnifiedProse";
import { TeachingLayoutComposer } from "../teaching/TeachingLayoutComposer";
import { HoldToTalkButton } from "../voice/HoldToTalkButton";
import type { SentenceTtsState } from "../voice/useSentenceTts";
import {
  BUILTIN_SKILLS,
  getBuiltinSkill,
  matchPressureIntent,
  type BuiltinSkillSpec,
} from "./builtinSkills";
import {
  attachmentLabel,
  formatTrustDuration,
  isActionReply,
  POST_PROSE_BLOCK_TYPES,
  type ChatPanel,
  type SendMessageOptions,
} from "./chatWorkspaceHelpers";
import { CitationSourceItem } from "./CitationSourceItem";
import type { InspectorTab } from "./ContextInspector";
import { LibraryInventoryCard } from "./DataCards";
import { InlinePressureCard } from "./InlinePressureCard";
import { InlineReferenceCard, isQuestionLinkedReply } from "./InlineReferenceCard";
import { MemoryWritePill } from "./MemoryWritePill";
import { MessageFeedbackBar } from "./MessageFeedbackBar";
import { formatReplySegment } from "./replyPresentation";
import { buildMessageRenderPlan } from "./streamPartsReducer";
import {
  parsePrompt,
  replyProgress,
  roles,
  type ClientEffect,
  type ContextAttachment,
  type InterviewerPressure,
  type Message,
  type ModelOption,
  type Role,
  type Session,
  type StudyQuoteMeta,
} from "./model";
import { PolicyDecisionCard } from "./PolicyDecisionCard";
import { AgentPartsRail } from "./AgentPartsRail";
import { ProjectImportCard } from "./ProjectImportCard";
import { ReplyMoreMenu } from "./ReplyMoreMenu";
import type { useReplyPresentation } from "./replyPresentation";
import { useSmoothStreamText } from "./smoothStreamPacer";
import { useStreamLiveSnapshot, type StreamLiveStore } from "./streamLiveStore";
import { mergeStreamIntoMessage, type StreamTelemetry } from "./useConversation";
import { UserStudyQuoteCard } from "./UserStudyQuoteCard";

const ReplyProse = memo(UnifiedProse);

function SmoothReplyProse({
  text,
  streaming,
  streamKey,
  onInternalLinkClick,
  activeQuestionCode,
}: {
  text: string;
  streaming: boolean;
  streamKey: string;
  onInternalLinkClick?: (href: string) => void;
  activeQuestionCode?: string | null;
}) {
  const { text: displayText, isAnimating, canAnimate } = useSmoothStreamText(
    text,
    streaming,
    streamKey,
  );
  return (
    <ReplyProse
      text={displayText}
      streaming={isAnimating}
      fadeTokens={isAnimating && canAnimate}
      allowLinks="internal"
      onInternalLinkClick={onInternalLinkClick}
      activeQuestionCode={activeQuestionCode}
    />
  );
}

function LiveAssistantSlot({
  message,
  liveStreamStore,
  renderAssistant,
}: {
  message: Message;
  liveStreamStore?: StreamLiveStore<StreamTelemetry>;
  renderAssistant: (effectiveMessage: Message) => ReactNode;
}) {
  const live = useStreamLiveSnapshot(liveStreamStore);
  const effectiveMessage = mergeStreamIntoMessage(message, live);
  return <>{renderAssistant(effectiveMessage)}</>;
}

export interface UserMountedSkillChip {
  id: string;
  command: string;
  title: string;
  paramLabels: string[];
}

export function resolveUserMessageMountedSkills(
  message: Message,
  pairedAssistant: Message | undefined,
  availableSkills: readonly BuiltinSkillSpec[],
  english: boolean,
): UserMountedSkillChip[] {
  const rawIds: string[] = [];
  const pushIds = (src: Message | undefined) => {
    if (!src) return;
    if (Array.isArray(src.active_skills)) {
      for (const item of src.active_skills) {
        const clean = typeof item === "string" ? item.trim() : "";
        if (clean && !rawIds.includes(clean)) rawIds.push(clean);
      }
    }
    const single = typeof src.active_skill === "string" ? src.active_skill.trim() : "";
    if (single && !rawIds.includes(single)) rawIds.push(single);
  };
  pushIds(message);
  if (rawIds.length === 0) pushIds(pairedAssistant);
  if (rawIds.length === 0) return [];

  const paramsMap = message.skill_params_map ?? pairedAssistant?.skill_params_map ?? null;
  const flatParams = message.skill_params ?? pairedAssistant?.skill_params ?? null;

  return rawIds.map((skillId, idx) => {
    const spec = getBuiltinSkill(skillId, availableSkills);
    const skillParams =
      (paramsMap && typeof paramsMap[skillId] === "object" ? paramsMap[skillId] : null) ??
      (idx === 0 && flatParams && typeof flatParams === "object" ? flatParams : null);
    const paramLabels: string[] = [];
    if (spec && skillParams) {
      for (const pSpec of spec.params) {
        const val = skillParams[pSpec.key];
        if (!val) continue;
        const opt = pSpec.options.find((o) => o.value === val);
        const text = opt ? (english ? opt.labelEn : opt.labelZh) : String(val);
        if (text && !paramLabels.includes(text)) paramLabels.push(text);
      }
    }
    return {
      id: skillId,
      command: spec?.command ?? `/${skillId}`,
      title: spec ? (english ? spec.titleEn : spec.titleZh) : skillId,
      paramLabels,
    };
  });
}

interface ChatMessageThreadProps {
  messages: Message[];
  liveStreamStore?: StreamLiveStore<StreamTelemetry>;
  availableSkills?: readonly BuiltinSkillSpec[];
  sessionId?: number;
  session: Session | undefined;
  english: boolean;
  isMobileViewport: boolean;
  isStudySplitOpen?: boolean;
  isDeveloper: boolean;
  canInspectPrompt: boolean;
  busy: boolean;
  unavailable: boolean;
  generating: Message | undefined;
  selectedModel: ModelOption | null;
  presentMessage: ReturnType<typeof useReplyPresentation>;
  pressure: InterviewerPressure;
  updatePressure: (next: InterviewerPressure) => void;
  interruptEnabled: boolean;
  updateInterruptEnabled: (next: boolean) => void;
  copiedMessageId: number | null;
  copyFailedMessageId: number | null;
  audioMessageId: number | null;
  speakingMessageId: number | null;
  ttsState: SentenceTtsState;
  isImportParseFailure: (message: Message) => boolean;
  canRetryFailedUpload?: boolean;
  onRetryFailedUpload?: () => Promise<void> | void;
  onRestoreFailedUpload?: () => void;
  open: (intent: ChatPanel["intent"], topic?: string, focus?: number) => void;
  renderPanel: (activePanel: ChatPanel, reply?: Message) => ReactNode;
  pickQuestion: (title: string, id?: number) => void;
  sendMessage: (
    content: string,
    role: Role,
    options?: SendMessageOptions,
  ) => Promise<boolean>;
  changeReply: (message: Message, operation: "interrupt" | "retry") => Promise<void>;
  copyReplyText: (messageId: number, content: string) => Promise<void>;
  handleToggleMessageTts: (messageId: number, spokenText: string) => void;
  handleStartBattlegroundMock: (duration: 15 | 30 | 45) => void;
  dispatchChatClientEffects: (effects: ClientEffect[] | null | undefined, dedupKey?: string) => void;
  openInspector: (tab: InspectorTab, messageId?: number) => void;
  onOpenStudyQuote?: (quote: StudyQuoteMeta) => void;
  onOpenContextAttachment?: (att: ContextAttachment) => void;
  onOpenQuestionPeek?: (shortCode: string) => void;
  onOpenStudyLesson?: (
    noteId: number,
    tab?: "read" | "notes" | "srs",
    section?: string | null,
    srsFilter?: "lesson" | "due" | "weak",
  ) => void;
  activeQuestionCode?: string | null;
  navigate: NavigateFunction;
  refresh: () => Promise<unknown>;
}

export function ChatMessageThread({
  messages,
  liveStreamStore,
  availableSkills = BUILTIN_SKILLS,
  sessionId,
  session,
  english,
  isMobileViewport,
  isStudySplitOpen = false,
  isDeveloper,
  canInspectPrompt,
  busy,
  unavailable,
  generating,
  selectedModel,
  presentMessage,
  pressure,
  updatePressure,
  interruptEnabled,
  updateInterruptEnabled,
  copiedMessageId,
  copyFailedMessageId,
  audioMessageId,
  speakingMessageId,
  ttsState,
  isImportParseFailure,
  canRetryFailedUpload = false,
  onRetryFailedUpload,
  onRestoreFailedUpload,
  open,
  renderPanel,
  pickQuestion,
  sendMessage,
  changeReply,
  copyReplyText,
  handleToggleMessageTts,
  handleStartBattlegroundMock,
  dispatchChatClientEffects,
  openInspector,
  onOpenStudyQuote,
  onOpenContextAttachment,
  onOpenQuestionPeek,
  onOpenStudyLesson,
  activeQuestionCode,
  navigate,
  refresh,
}: ChatMessageThreadProps) {
  const t = useT();
  const label = (zh: string, en: string) => (english ? en : zh);
  const entityLinkDepsRef = useRef({
    isMobileViewport,
    onOpenQuestionPeek,
    onOpenStudyLesson,
    navigate,
    sessionId,
  });
  entityLinkDepsRef.current = {
    isMobileViewport,
    onOpenQuestionPeek,
    onOpenStudyLesson,
    navigate,
    sessionId,
  };
  const handleInternalEntityLinkClick = useCallback((href: string) => {
    const deps = entityLinkDepsRef.current;
    const parsed = parseInternalEntityLink(href);
    if (parsed.kind === "question" && parsed.shortCode) {
      if (!deps.isMobileViewport && deps.onOpenQuestionPeek) {
        deps.onOpenQuestionPeek(parsed.shortCode);
        return;
      }
      deps.navigate(
        appendFromChatParam(
          `/library/questions?code=${encodeURIComponent(parsed.shortCode)}`,
          deps.sessionId,
        ),
      );
      return;
    }
    if (parsed.kind === "lesson" && parsed.noteId && deps.onOpenStudyLesson) {
      deps.onOpenStudyLesson(
        parsed.noteId,
        parsed.studyTab ?? "read",
        parsed.studySection ?? null,
        parsed.studySrsFilter,
      );
      return;
    }
    deps.navigate(appendFromChatParam(href, deps.sessionId));
  }, []);

  function renderContextCapsuleIcon(kind: ContextAttachment["kind"]) {
    switch (kind) {
      case "exam":
        return <ClipboardCheck size={12.5} aria-hidden="true" />;
      case "exam_question":
        return <Target size={12.5} aria-hidden="true" />;
      case "project":
        return <FolderGit2 size={12.5} aria-hidden="true" />;
      case "local_folder":
        return <FolderOpen size={12.5} aria-hidden="true" />;
      case "url":
        return <Link2 size={12.5} aria-hidden="true" />;
      case "question":
        return <Sparkles size={12.5} aria-hidden="true" />;
      case "jd":
        return <Briefcase size={12.5} aria-hidden="true" />;
      case "note":
        return <BookOpen size={12.5} aria-hidden="true" />;
      default:
        return <FileText size={12.5} aria-hidden="true" />;
    }
  }

  function contextCapsulePrefix(att: ContextAttachment): string {
    if (att.kind === "exam") return label("已挂载报告 · ", "Attached report · ");
    if (att.kind === "exam_question") return label("已挂载题目 · ", "Attached question · ");
    return "";
  }

  return (
    <>
      {messages.map((message, index) => {
        if (message.role === "user") {
          const pairedAssistant =
            index + 1 < messages.length &&
            messages[index + 1].role === "assistant" &&
            Boolean(message.request_id) &&
            messages[index + 1].request_id === message.request_id
              ? messages[index + 1]
              : undefined;
          const mountedSkills = resolveUserMessageMountedSkills(
            message,
            pairedAssistant,
            availableSkills,
            english,
          );
          return (
            <article
              className="ia-chat-user" data-message-id={message.id} data-message-role="user"
              key={message.id}
              aria-label={t("interview.message.mine")}
            >
              <div className="cp-user-bubble-body">
                {mountedSkills.length > 0 ? (
                  <div
                    className="cp-user-skill-attachments"
                    data-testid="user-message-mounted-skills"
                  >
                    {mountedSkills.map((sk) => (
                      <span
                        key={sk.id}
                        className="cp-user-skill-capsule"
                        data-testid={`user-mounted-skill-${sk.id}`}
                        title={sk.title}
                      >
                        <Sparkles size={11.5} className="cp-user-skill-capsule__icon" aria-hidden="true" />
                        <span className="cp-user-skill-capsule__cmd">{sk.command}</span>
                        {sk.title && sk.title !== sk.id ? (
                          <span className="cp-user-skill-capsule__title">{sk.title}</span>
                        ) : null}
                        {sk.paramLabels.length > 0 ? (
                          <span
                            className="cp-user-skill-capsule__param"
                            title={sk.paramLabels.join(" · ")}
                          >
                            {sk.paramLabels.join(" · ")}
                          </span>
                        ) : null}
                      </span>
                    ))}
                  </div>
                ) : null}
                {message.study_quote?.selected_excerpt ? (
                  <UserStudyQuoteCard
                    quote={message.study_quote}
                    english={english}
                    onJump={onOpenStudyQuote}
                  />
                ) : null}
                {message.context_attachments?.length ? (
                  <div
                    className="cp-user-context-attachments"
                    data-testid="user-message-context-attachments"
                  >
                    {message.context_attachments
                      .filter((att) => att && !att.unpin)
                      .map((att, attIdx) => {
                        const isExam = att.kind === "exam" || att.kind === "exam_question";
                        const canOpen = Boolean(onOpenContextAttachment && isExam);
                        const body = (
                          <>
                            <span className="cp-user-context-capsule__icon" aria-hidden="true">
                              {renderContextCapsuleIcon(att.kind)}
                            </span>
                            <span
                              className="cp-user-context-capsule__label"
                              title={att.subtitle || att.label}
                            >
                              {contextCapsulePrefix(att)}
                              {att.label}
                            </span>
                            {att.pinned ? (
                              <small className="cp-user-context-capsule__pin">
                                {label("常驻", "Pinned")}
                              </small>
                            ) : null}
                            {canOpen ? (
                              <ArrowUpRight
                                size={12}
                                className="cp-user-context-capsule__jump"
                                aria-hidden="true"
                              />
                            ) : null}
                          </>
                        );
                        return canOpen ? (
                          <button
                            key={`${att.kind}:${att.ref_id ?? att.id ?? attIdx}`}
                            type="button"
                            className="cp-user-context-capsule is-clickable"
                            data-testid={`user-context-capsule-${att.kind}-${att.ref_id ?? attIdx}`}
                            onClick={() => onOpenContextAttachment?.(att)}
                          >
                            {body}
                          </button>
                        ) : (
                          <span
                            key={`${att.kind}:${att.ref_id ?? att.id ?? attIdx}`}
                            className="cp-user-context-capsule"
                            data-testid={`user-context-capsule-${att.kind}-${att.ref_id ?? attIdx}`}
                          >
                            {body}
                          </span>
                        );
                      })}
                  </div>
                ) : null}
                {message.attachments?.length ? (
                  <div className="cp-user-attachments" data-testid="user-message-attachments">
                    {message.attachments.map((att, attIdx) => (
                      <span key={`${att.name}:${attIdx}`} className="cp-user-attach-chip">
                        <KitIcon name={att.kind === "image" ? "file" : "paperclip"} size={12} />
                        <span>{att.name}</span>
                        <small>{attachmentLabel(att, english)}</small>
                      </span>
                    ))}
                  </div>
                ) : null}
                <p>{message.content}</p>
              </div>
              <span aria-hidden="true">{t("interview.message.me")}</span>
            </article>
          );
        }

        const user =
          index > 0 && messages[index - 1].request_id === message.request_id
            ? messages[index - 1]
            : undefined;
        const renderAssistant = (effectiveMessage: Message) => {
          const intent =
            !user?.workflow && user?.agent_role && parsePrompt(user.content, user.agent_role).intent;
          const role = roles.find((item) => item.id === effectiveMessage.agent_role);
          const roleTitle = effectiveMessage.voice_generation
            ? effectiveMessage.voice_generation === "llm"
              ? label("口述练习 · 面试官", "Practice interviewer")
              : label("口述练习 · 题单", "Practice questions")
            : ((role && t("interview.role." + role.id)) ?? t("interview.assistant"));
          const inventory = effectiveMessage.library_inventory;
          const { citations, text } = presentMessage(effectiveMessage, index);
          const renderPlan = buildMessageRenderPlan(
            effectiveMessage,
            (segment) => formatReplySegment(segment, effectiveMessage, citations, english),
            POST_PROSE_BLOCK_TYPES,
          );
          const primaryVisualBlocks = renderPlan.preProseBlocks;
          const postProseBlocks = renderPlan.postProseBlocks;
          const hasRenderedBody =
            renderPlan.segments.length > 0 || primaryVisualBlocks.length > 0 || Boolean(text);
          const modelName = effectiveMessage.model || effectiveMessage.trace?.model || "";
          const durationLabel = formatTrustDuration(
            effectiveMessage.trace?.duration_ms ?? effectiveMessage.trace?.totalMs,
          );
          const cacheHitRate = effectiveMessage.trace?.prefix_cache?.cache_hit_rate;
          const cacheHitBadge =
            typeof cacheHitRate === "number" && cacheHitRate > 0
              ? ` · ${Math.round(cacheHitRate * 100)}% cached`
              : "";
          const matchedUserPressure = user ? matchPressureIntent(user.content) : null;
          const showInlinePressure =
            effectiveMessage.status !== "generating" &&
            (Boolean(effectiveMessage.pressure_control?.open_widget) ||
              Boolean(matchedUserPressure?.open_widget));
          const showInlineReference = isQuestionLinkedReply(effectiveMessage, user);
          const untrustedUrlSources = (effectiveMessage.sources ?? []).filter(
            (src) =>
              Boolean(src.untrusted) ||
              src.source_authority === "UNTRUSTED_SOURCE_V1" ||
              src.kind === "inline_url_context" ||
              src.provenance === "inline_url",
          );
          const hasMoreActions = Boolean(
            !isStudySplitOpen &&
              text &&
              !effectiveMessage.workflow &&
              !isActionReply(effectiveMessage) &&
              effectiveMessage.status === "completed" &&
              sessionId,
          );
          const copyLabel =
            copiedMessageId === effectiveMessage.id
              ? label("已复制", "Copied")
              : copyFailedMessageId === effectiveMessage.id
                ? label("请手动复制", "Copy failed")
                : label("复制", "Copy");
          const listenLabel = label("朗读", "Read aloud");
          const voiceSource = speakingMessageId === effectiveMessage.id && ttsState.degradedToBrowser && (
            <span className="cp-chat-tts-badge">{label("浏览器语音", "Browser TTS")}</span>
          );

          return (
            <article
              id={"study-message-" + effectiveMessage.id} data-message-id={effectiveMessage.id} data-message-role="assistant"
              className="ia-chat-assistant"
              key={effectiveMessage.id}
              aria-label={roleTitle}
            >
              <header>
                <span className="ia-chat-card-icon">
                  <KitIcon name="target" size={16} />
                </span>
                <strong>{roleTitle}</strong>
                {effectiveMessage.status !== "generating" && (
                  <small className="ia-chat-message-ref cp-tabular" data-status={effectiveMessage.status}>
                    {effectiveMessage.status === "completed"
                      ? label("已回复", "Answered")
                      : effectiveMessage.status === "interrupted"
                        ? label("已中断", "Interrupted")
                        : label("生成失败", "Failed")}
                  </small>
                )}
              </header>

              <AgentPartsRail
                message={effectiveMessage}
                sessionId={sessionId}
                english={english}
                isDeveloper={isDeveloper}
                fallbackStageLabel={
                  effectiveMessage.status === "generating"
                    ? replyProgress(effectiveMessage.trace?.stage, english, t("interview.message.preparing"))
                    : undefined
                }
                onNavigateSettings={() => navigate("/settings?tab=devices")}
              />

              {effectiveMessage.status !== "generating" && effectiveMessage.nl_bound_project && (
                <div
                  className="cp-live-tools-strip"
                  data-testid={`nl-bound-project-chip-${effectiveMessage.id}`}
                >
                  <span className="cp-live-tool-pill is-done">
                    <Link2 size={12} aria-hidden="true" />
                    <span>
                      {label(
                        `已自动关联项目：${effectiveMessage.nl_bound_project.name}`,
                        `Auto-linked project: ${effectiveMessage.nl_bound_project.name}`,
                      )}
                    </span>
                  </span>
                  {user?.content && !effectiveMessage.workflow && (
                    <button
                      type="button"
                      className="ial-button"
                      data-testid={`nl-unbind-retry-${effectiveMessage.id}`}
                      disabled={busy || unavailable || Boolean(generating)}
                      onClick={() =>
                        void sendMessage(user.content, effectiveMessage.agent_role || "coach", {
                          disableNlProjectBind: true,
                          modelId: selectedModel?.id,
                        })
                      }
                    >
                      {label("不关联项目重新回答", "Retry without project")}
                    </button>
                  )}
                </div>
              )}

              {effectiveMessage.status !== "generating" && untrustedUrlSources.length > 0 && (
                <div
                  className="cp-live-tools-strip"
                  data-testid={`untrusted-url-strip-${effectiveMessage.id}`}
                >
                  <span className="cp-live-tool-pill" data-testid="untrusted-external-source-badge">
                    {label("外部网页·未验证", "External Web · Unverified")}
                  </span>
                  {untrustedUrlSources.map((src, uIdx) => (
                    <span key={`${src.id}:${uIdx}`} className="cp-live-tools-label">
                      {src.label}
                    </span>
                  ))}
                </div>
              )}

              {effectiveMessage.status === "completed" && primaryVisualBlocks.length > 0 ? (
                <TeachingLayoutComposer
                  messageId={effectiveMessage.id}
                  blocks={primaryVisualBlocks}
                  sources={effectiveMessage.sources ?? []}
                  isDeveloper={isDeveloper}
                  onRetest={(topic) => open("exam", topic)}
                  sessionId={sessionId}
                  onStartMock={(dur) => handleStartBattlegroundMock(dur)}
                />
              ) : null}

              {(() => {
                let lastProseIdx = -1;
                for (let i = renderPlan.segments.length - 1; i >= 0; i--) {
                  if (renderPlan.segments[i].kind === "prose") {
                    lastProseIdx = i;
                    break;
                  }
                }
                return renderPlan.segments.map((seg, segIdx) => {
                  if (seg.kind === "visual") {
                    return (
                      <TeachingLayoutComposer
                        key={seg.key}
                        messageId={effectiveMessage.id}
                        blocks={seg.blocks}
                        sources={effectiveMessage.sources ?? []}
                        isDeveloper={isDeveloper}
                        onRetest={(topic) => open("exam", topic)}
                        sessionId={sessionId}
                        onStartMock={(dur) => handleStartBattlegroundMock(dur)}
                        preserveOrder
                      />
                    );
                  }
                  const isTailProse = segIdx === lastProseIdx;
                  const isLastProseSegment =
                    effectiveMessage.status === "generating" &&
                    segIdx === renderPlan.segments.length - 1;
                  return (
                    <div className="ia-chat-prose" key={seg.key}>
                      {isTailProse ? (
                        <SmoothReplyProse
                          text={seg.text}
                          streaming={isLastProseSegment}
                          streamKey={`msg:${effectiveMessage.id}:${effectiveMessage.attempt ?? 1}:${seg.key}`}
                          onInternalLinkClick={handleInternalEntityLinkClick}
                          activeQuestionCode={activeQuestionCode}
                        />
                      ) : (
                        <ReplyProse
                          text={seg.text}
                          streaming={false}
                          allowLinks="internal"
                          onInternalLinkClick={handleInternalEntityLinkClick}
                          activeQuestionCode={activeQuestionCode}
                        />
                      )}
                    </div>
                  );
                });
              })()}

              {showInlinePressure && (
                <InlinePressureCard
                  pressure={pressure}
                  onPressureChange={updatePressure}
                  interruptEnabled={interruptEnabled}
                  onInterruptEnabledChange={updateInterruptEnabled}
                  requestedMode={
                    effectiveMessage.pressure_control?.requested_mode ?? matchedUserPressure?.requested_mode
                  }
                  messageId={effectiveMessage.id}
                />
              )}

              {effectiveMessage.secret_redacted ? (
                <div className="cp-cfg-secret-alert" role="status">
                  {label(
                    "安全提示：检测到你在消息中粘贴了敏感密钥，服务端已在入库前自动脱敏拦截。请使用下方加密安全卡片填写。",
                    "Security notice: raw credentials were automatically scrubbed before storage. Please use the masked secret card below.",
                  )}
                </div>
              ) : null}

              {effectiveMessage.status !== "generating" && effectiveMessage.project_import ? (
                <ProjectImportCard
                  payload={effectiveMessage.project_import}
                  onImported={() => void refresh().catch(() => {})}
                />
              ) : null}

              {effectiveMessage.status !== "generating" && effectiveMessage.policy_cards?.length ? (
                <div className="cp-cfg-stack">
                  {effectiveMessage.policy_cards.map((pCard, pIdx) => (
                    <PolicyDecisionCard
                      key={`${effectiveMessage.id}-pdc-${pIdx}`}
                      card={pCard}
                      disabled={unavailable}
                      onClientEffects={(effs) => dispatchChatClientEffects(effs)}
                      onMutated={() => void refresh().catch(() => {})}
                    />
                  ))}
                </div>
              ) : null}
              {effectiveMessage.status !== "generating" && effectiveMessage.config_cards?.length ? (
                <div className="cp-cfg-stack">
                  {effectiveMessage.config_cards.map((cfgCard, cfgIdx) => (
                    <PolicyDecisionCard
                      key={`${effectiveMessage.id}-cfg-${cfgIdx}`}
                      card={cfgCard}
                      disabled={unavailable}
                      onClientEffects={(effs) => dispatchChatClientEffects(effs)}
                      onMutated={() => void refresh().catch(() => {})}
                    />
                  ))}
                </div>
              ) : null}

              {showInlineReference && (
                <InlineReferenceCard message={effectiveMessage} isDeveloper={isDeveloper} />
              )}

              {inventory && (
                <LibraryInventoryCard
                  inventory={inventory}
                  select={pickQuestion}
                  disabled={unavailable || busy || !!generating}
                />
              )}

              {effectiveMessage.status === "completed" &&
                !hasRenderedBody &&
                !effectiveMessage.tool_proposals?.length &&
                !effectiveMessage.config_cards?.length && (
                  <p>{effectiveMessage.blocks?.[0]?.summary || t("interview.message.empty")}</p>
                )}

              {effectiveMessage.status === "completed" && postProseBlocks.length > 0 ? (
                <TeachingLayoutComposer
                  messageId={effectiveMessage.id}
                  blocks={postProseBlocks}
                  sources={effectiveMessage.sources ?? []}
                  isDeveloper={isDeveloper}
                  onRetest={(topic) => open("exam", topic)}
                  sessionId={sessionId}
                  onStartMock={(dur) => handleStartBattlegroundMock(dur)}
                />
              ) : null}

              {effectiveMessage.status === "completed" && effectiveMessage.tool_proposals?.length ? (
                <div className="cp-hitl-stack">
                  {effectiveMessage.tool_proposals.map((prop) => (
                    <PolicyDecisionCard
                      key={prop.invocation_id}
                      proposal={prop}
                      disabled={unavailable}
                      onClientEffects={(effs) => dispatchChatClientEffects(effs)}
                      onUpdated={() => void refresh().catch(() => {})}
                    />
                  ))}
                </div>
              ) : null}

              {effectiveMessage.status === "completed" && effectiveMessage.memory_events?.length ? (
                <MemoryWritePill
                  events={effectiveMessage.memory_events}
                  onOpenMemory={() =>
                    canInspectPrompt
                      ? openInspector("prompt", effectiveMessage.id)
                      : navigate("/library/memory")
                  }
                  onMutated={() => void refresh().catch(() => {})}
                />
              ) : null}

              {(effectiveMessage.status === "failed" || effectiveMessage.status === "interrupted") &&
                (() => {
                  const importParseFailure = isImportParseFailure(effectiveMessage);
                  const isLatestFailed = index === messages.length - 1;
                  const canRetryReply =
                    isLatestFailed && !busy && !unavailable && !importParseFailure;
                  const showUploadRecovery =
                    isLatestFailed &&
                    importParseFailure &&
                    canRetryFailedUpload &&
                    Boolean(onRetryFailedUpload);
                  const errTextForModelCheck =
                    effectiveMessage.error_detail?.message || effectiveMessage.error || "";
                  const needsModelLink =
                    isLatestFailed &&
                    effectiveMessage.error_detail?.action?.type !== "open_model_settings" &&
                    (effectiveMessage.trace?.error_kind === "vision_model_required" ||
                      /未配置|模型|model|unavailable|api\s*key|vision|视觉/i.test(
                        errTextForModelCheck,
                      ));
                  return (
                    <div role="status">
                      {effectiveMessage.error_detail ? (
                        <>
                          <ErrorNotice
                            error={effectiveMessage.error_detail}
                            compact
                            onRetry={
                              canRetryReply ? () => void changeReply(effectiveMessage, "retry") : undefined
                            }
                          />
                          {(showUploadRecovery || needsModelLink) && (
                            <div
                              style={{
                                display: "flex",
                                flexWrap: "wrap",
                                alignItems: "center",
                                gap: 8,
                                marginTop: 8,
                              }}
                            >
                              {showUploadRecovery && (
                                <>
                                  <button
                                    type="button"
                                    className="ia-chat-primary"
                                    data-testid="chat-retry-failed-upload-btn"
                                    disabled={busy || unavailable}
                                    onClick={() => void onRetryFailedUpload?.()}
                                  >
                                    {label("保留原附件重试", "Retry with original files")}
                                  </button>
                                  {onRestoreFailedUpload && (
                                    <button
                                      type="button"
                                      className="ia-secondary"
                                      data-testid="chat-restore-failed-upload-btn"
                                      disabled={busy || unavailable}
                                      onClick={() => onRestoreFailedUpload()}
                                    >
                                      {label("恢复附件到输入框", "Restore files to input")}
                                    </button>
                                  )}
                                </>
                              )}
                              {needsModelLink && (
                                <Link
                                  to="/settings?tab=models"
                                  className="ia-secondary"
                                  data-testid="chat-error-models-settings-link"
                                  style={{
                                    display: "inline-flex",
                                    alignItems: "center",
                                    padding: "6px 12px",
                                    borderRadius: 8,
                                    textDecoration: "none",
                                    fontSize: 13,
                                  }}
                                >
                                  {label("前往模型设置 →", "Configure Model →")}
                                </Link>
                              )}
                            </div>
                          )}
                        </>
                      ) : (
                        <>
                          <p>
                            {effectiveMessage.error ||
                              (effectiveMessage.status === "interrupted"
                                ? t("interview.message.stopped")
                                : t("interview.message.failed"))}
                          </p>
                          {isLatestFailed && (
                            <div
                              style={{
                                display: "flex",
                                flexWrap: "wrap",
                                alignItems: "center",
                                gap: 8,
                              }}
                            >
                              {!importParseFailure && (
                                <button
                                  type="button"
                                  disabled={busy || unavailable}
                                  onClick={() => void changeReply(effectiveMessage, "retry")}
                                >
                                  {t("interview.message.retry")}
                                </button>
                              )}
                              {showUploadRecovery && (
                                <>
                                  <button
                                    type="button"
                                    className="ia-chat-primary"
                                    data-testid="chat-retry-failed-upload-btn"
                                    disabled={busy || unavailable}
                                    onClick={() => void onRetryFailedUpload?.()}
                                  >
                                    {label("保留原附件重试", "Retry with original files")}
                                  </button>
                                  {onRestoreFailedUpload && (
                                    <button
                                      type="button"
                                      className="ia-secondary"
                                      data-testid="chat-restore-failed-upload-btn"
                                      disabled={busy || unavailable}
                                      onClick={() => onRestoreFailedUpload()}
                                    >
                                      {label("恢复附件到输入框", "Restore files to input")}
                                    </button>
                                  )}
                                </>
                              )}
                              {needsModelLink && (
                                <Link
                                  to="/settings?tab=models"
                                  className="ia-secondary"
                                  data-testid="chat-error-models-settings-link"
                                  style={{
                                    display: "inline-flex",
                                    alignItems: "center",
                                    padding: "6px 12px",
                                    borderRadius: 8,
                                    textDecoration: "none",
                                    fontSize: 13,
                                  }}
                                >
                                  {label("前往模型设置 →", "Configure Model →")}
                                </Link>
                              )}
                            </div>
                          )}
                        </>
                      )}
                    </div>
                  );
                })()}

              {!!citations?.length && (
                <details className="ia-chat-sources ib-v32-chat-sources">
                  <summary className="ib-v32-evidence-pill">
                    {label(
                      `参考资料与范围说明 · ${citations.length} 条 ▾`,
                      `References · ${citations.length} ▾`,
                    )}
                  </summary>
                  <ul>
                    {citations.map((source, sourceIndex) => (
                      <li key={source.kind + ":" + source.id + ":" + sourceIndex}>
                        <CitationSourceItem source={source} isDeveloper={isDeveloper} />
                      </li>
                    ))}
                  </ul>
                </details>
              )}

              {intent && !(inventory && intent === "questions") && user && effectiveMessage.status !== "generating" && (
                <div className="ia-chat-tools">
                  {renderPanel(
                    { intent, topic: user.content },
                    effectiveMessage.status === "completed" ? effectiveMessage : undefined,
                  )}
                </div>
              )}

              {effectiveMessage.status !== "generating" && (
                <footer
                  className="ia-minimal-reply-footer"
                  data-mobile={isMobileViewport || undefined}
                >
                  <div className="ia-minimal-reply-actions">
                    {text && (
                      <button
                        type="button"
                        className="ia-minimal-action-btn"
                        aria-label={copyLabel}
                        title={copyLabel}
                        onClick={() => void copyReplyText(effectiveMessage.id, text)}
                      >
                        <KitIcon
                          name={copiedMessageId === effectiveMessage.id ? "check" : "clipboard"}
                          size={isMobileViewport ? 16 : 13}
                        />
                        <span className="ia-copy-label">{copyLabel}</span>
                      </button>
                    )}
                    {text && effectiveMessage.status === "completed" && (
                      <button
                        type="button"
                        className={`ia-minimal-action-btn cp-chat-tts-btn${speakingMessageId === effectiveMessage.id ? " is-speaking" : ""}`}
                        data-testid={`message-tts-toggle-${effectiveMessage.id}`}
                        aria-label={speakingMessageId === effectiveMessage.id ? label("停止朗读", "Stop reading") : listenLabel}
                        aria-pressed={speakingMessageId === effectiveMessage.id}
                        onClick={() => handleToggleMessageTts(effectiveMessage.id, text)}
                      >
                        {speakingMessageId === effectiveMessage.id ? (
                          <>
                            <KitIcon name="pause" size={isMobileViewport ? 15 : 13} />
                            <span>
                              {ttsState.speaking || ttsState.ttfaMs !== null
                                ? label("停止朗读", "Stop")
                                : label("取消朗读", "Cancel")}
                            </span>
                          </>
                        ) : (
                          <>
                            <KitIcon name="volume" size={isMobileViewport ? 15 : 13} />
                            <span className="ia-action-full">{listenLabel}</span>
                            <span className="ia-action-short">{listenLabel}</span>
                          </>
                        )}
                        {!isMobileViewport && voiceSource}
                      </button>
                    )}
                    {audioMessageId === effectiveMessage.id && ttsState.failure && (
                      <span role="status" className="cp-chat-tts-notice">
                        {ttsState.failure === "busy"
                          ? label("其他内容正在朗读，请稍后再试。", "Another voice is playing. Try again shortly.")
                          : ttsState.failure === "empty"
                            ? label("这条消息没有可朗读的文字。", "No text to read in this message.")
                            : label("语音不可用，请阅读文字或检查语音设置。", "Audio unavailable. Read the text or check your voice settings.")}
                      </span>
                    )}
                    {effectiveMessage.status === "completed" && sessionId && (
                      <MessageFeedbackBar
                        sessionId={sessionId}
                        messageId={effectiveMessage.id}
                        initial={effectiveMessage.feedback ?? null}
                        traceId={
                          effectiveMessage.trace?.otel_trace_id ??
                          (typeof effectiveMessage.trace?.correlation_id === "string"
                            ? effectiveMessage.trace.correlation_id
                            : null) ??
                          effectiveMessage.trace?.trace_short_code ??
                          null
                        }
                        contextSummary={{
                          active_mode: session?.active_mode ?? "free",
                          model: modelName || null,
                          prompt_bundle_version: effectiveMessage.trace?.prompt_debug?.version ?? null,
                          tool_count: Array.isArray(
                            (effectiveMessage.trace?.agent_react as { steps?: unknown[] } | undefined)?.steps,
                          )
                            ? (effectiveMessage.trace?.agent_react as { steps: unknown[] }).steps.length
                            : 0,
                        }}
                        english={english}
                        renderVoiceTrigger={(onText) => (
                          <HoldToTalkButton
                            variant="compact"
                            english={english}
                            onTranscript={onText}
                            testId={`feedback-voice-${effectiveMessage.id}`}
                          />
                        )}
                      />
                    )}
                    {hasMoreActions && (
                      <ReplyMoreMenu
                        onSelect={(action) => open(action, undefined, effectiveMessage.id)}
                      />
                    )}
                  </div>
                  {isMobileViewport && voiceSource}
                  {canInspectPrompt ? (
                    <button
                      type="button"
                      className="ia-minimal-reply-meta cp-tabular"
                      data-testid={`reply-prompt-meta-${effectiveMessage.id}`}
                      onClick={() => openInspector("prompt", effectiveMessage.id)}
                      title={label("查看当轮 Prompt 拼装明细", "Inspect turn Prompt Assembly")}
                    >
                      {modelName || roleTitle}
                      {durationLabel ? ` · ${durationLabel}` : ""}
                      {cacheHitBadge}
                      {" · "}
                      {label("查看当轮 Prompt ↗", "View turn Prompt ↗")}
                    </button>
                  ) : modelName || durationLabel ? (
                    <span className="ia-minimal-reply-meta cp-tabular">
                      {modelName}
                      {modelName && durationLabel ? " · " : ""}
                      {durationLabel}
                    </span>
                  ) : null}
                </footer>
              )}
            </article>
          );
        };

        return (
          <LiveAssistantSlot
            key={message.id}
            message={message}
            liveStreamStore={message.status === "generating" ? liveStreamStore : undefined}
            renderAssistant={renderAssistant}
          />
        );
      })}
    </>
  );
}
