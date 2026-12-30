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
import { UserStudyQuoteCard } from "./UserStudyQuoteCard";

const ReplyProse = memo(UnifiedProse);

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
  onOpenStudyLesson?: (noteId: number, tab?: "read" | "notes" | "srs", section?: string | null) => void;
  activeQuestionCode?: string | null;
  navigate: NavigateFunction;
  refresh: () => Promise<unknown>;
}

export function ChatMessageThread({
  messages,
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
      deps.onOpenStudyLesson(parsed.noteId, parsed.studyTab ?? "read", parsed.studySection ?? null);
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
              className="ia-chat-user"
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
        const intent =
          !user?.workflow && user?.agent_role && parsePrompt(user.content, user.agent_role).intent;
        const role = roles.find((item) => item.id === message.agent_role);
        const roleTitle = message.voice_generation
          ? message.voice_generation === "llm"
            ? label("口述练习 · 面试官", "Practice interviewer")
            : label("口述练习 · 题单", "Practice questions")
          : ((role && t("interview.role." + role.id)) ?? t("interview.assistant"));
        const inventory = message.library_inventory;
        const { citations, text } = presentMessage(message, index);
        const renderPlan = buildMessageRenderPlan(
          message,
          (segment) => formatReplySegment(segment, message, citations, english),
          POST_PROSE_BLOCK_TYPES,
        );
        const primaryVisualBlocks = renderPlan.preProseBlocks;
        const postProseBlocks = renderPlan.postProseBlocks;
        const hasRenderedBody =
          renderPlan.segments.length > 0 || primaryVisualBlocks.length > 0 || Boolean(text);
        const modelName = message.model || message.trace?.model || "";
        const durationLabel = formatTrustDuration(
          message.trace?.duration_ms ?? message.trace?.totalMs,
        );
        const cacheHitRate = message.trace?.prefix_cache?.cache_hit_rate;
        const cacheHitBadge =
          typeof cacheHitRate === "number" && cacheHitRate > 0
            ? ` · ${Math.round(cacheHitRate * 100)}% cached`
            : "";
        const matchedUserPressure = user ? matchPressureIntent(user.content) : null;
        const showInlinePressure =
          message.status !== "generating" &&
          (Boolean(message.pressure_control?.open_widget) ||
            Boolean(matchedUserPressure?.open_widget));
        const showInlineReference = isQuestionLinkedReply(message, user);
        const untrustedUrlSources = (message.sources ?? []).filter(
          (src) =>
            Boolean(src.untrusted) ||
            src.source_authority === "UNTRUSTED_SOURCE_V1" ||
            src.kind === "inline_url_context" ||
            src.provenance === "inline_url",
        );
        const hasMoreActions = Boolean(
          !isStudySplitOpen &&
            text &&
            !message.workflow &&
            !isActionReply(message) &&
            message.status === "completed" &&
            sessionId,
        );
        const copyLabel =
          copiedMessageId === message.id
            ? label("已复制", "Copied")
            : copyFailedMessageId === message.id
              ? label("请手动复制", "Copy failed")
              : label("复制", "Copy");
        const listenLabel = label("朗读", "Read aloud");
        const voiceSource = speakingMessageId === message.id && ttsState.degradedToBrowser && (
          <span className="cp-chat-tts-badge">{label("浏览器语音", "Browser TTS")}</span>
        );

        return (
          <article
            id={"study-message-" + message.id}
            className="ia-chat-assistant"
            key={message.id}
            aria-label={roleTitle}
          >
            <header>
              <span className="ia-chat-card-icon">
                <KitIcon name="target" size={16} />
              </span>
              <strong>{roleTitle}</strong>
              {message.status !== "generating" && (
                <small className="ia-chat-message-ref cp-tabular" data-status={message.status}>
                  {message.status === "completed"
                    ? label("已回复", "Answered")
                    : message.status === "interrupted"
                      ? label("已中断", "Interrupted")
                      : label("生成失败", "Failed")}
                </small>
              )}
            </header>

            <AgentPartsRail
              message={message}
              sessionId={sessionId}
              english={english}
              isDeveloper={isDeveloper}
              fallbackStageLabel={
                message.status === "generating"
                  ? replyProgress(message.trace?.stage, english, t("interview.message.preparing"))
                  : undefined
              }
              onNavigateSettings={() => navigate("/settings?tab=devices")}
            />

            {message.status !== "generating" && message.nl_bound_project && (
              <div
                className="cp-live-tools-strip"
                data-testid={`nl-bound-project-chip-${message.id}`}
              >
                <span className="cp-live-tool-pill is-done">
                  <Link2 size={12} aria-hidden="true" />
                  <span>
                    {label(
                      `已自动关联项目：${message.nl_bound_project.name}`,
                      `Auto-linked project: ${message.nl_bound_project.name}`,
                    )}
                  </span>
                </span>
                {user?.content && !message.workflow && (
                  <button
                    type="button"
                    className="ial-button"
                    data-testid={`nl-unbind-retry-${message.id}`}
                    disabled={busy || unavailable || Boolean(generating)}
                    onClick={() =>
                      void sendMessage(user.content, message.agent_role || "coach", {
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

            {message.status !== "generating" && untrustedUrlSources.length > 0 && (
              <div
                className="cp-live-tools-strip"
                data-testid={`untrusted-url-strip-${message.id}`}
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

            {message.status === "completed" && primaryVisualBlocks.length > 0 ? (
              <TeachingLayoutComposer
                messageId={message.id}
                blocks={primaryVisualBlocks}
                sources={message.sources ?? []}
                isDeveloper={isDeveloper}
                onRetest={(topic) => open("exam", topic)}
                sessionId={sessionId}
                onStartMock={(dur) => handleStartBattlegroundMock(dur)}
              />
            ) : null}

            {renderPlan.segments.map((seg, segIdx) => {
              if (seg.kind === "visual") {
                return (
                  <TeachingLayoutComposer
                    key={seg.key}
                    messageId={message.id}
                    blocks={seg.blocks}
                    sources={message.sources ?? []}
                    isDeveloper={isDeveloper}
                    onRetest={(topic) => open("exam", topic)}
                    sessionId={sessionId}
                    onStartMock={(dur) => handleStartBattlegroundMock(dur)}
                    preserveOrder
                  />
                );
              }
              const isLastProseSegment =
                message.status === "generating" &&
                segIdx === renderPlan.segments.length - 1;
              return (
                <div className="ia-chat-prose" key={seg.key}>
                  <ReplyProse
                    text={seg.text}
                    streaming={isLastProseSegment}
                    allowLinks="internal"
                    onInternalLinkClick={handleInternalEntityLinkClick}
                    activeQuestionCode={activeQuestionCode}
                  />
                </div>
              );
            })}

            {showInlinePressure && (
              <InlinePressureCard
                pressure={pressure}
                onPressureChange={updatePressure}
                interruptEnabled={interruptEnabled}
                onInterruptEnabledChange={updateInterruptEnabled}
                requestedMode={
                  message.pressure_control?.requested_mode ?? matchedUserPressure?.requested_mode
                }
                messageId={message.id}
              />
            )}

            {message.secret_redacted ? (
              <div className="cp-cfg-secret-alert" role="status">
                {label(
                  "安全提示：检测到你在消息中粘贴了敏感密钥，服务端已在入库前自动脱敏拦截。请使用下方加密安全卡片填写。",
                  "Security notice: raw credentials were automatically scrubbed before storage. Please use the masked secret card below.",
                )}
              </div>
            ) : null}

            {message.status !== "generating" && message.project_import ? (
              <ProjectImportCard
                payload={message.project_import}
                onImported={() => void refresh().catch(() => {})}
              />
            ) : null}

            {message.status !== "generating" && message.policy_cards?.length ? (
              <div className="cp-cfg-stack">
                {message.policy_cards.map((pCard, pIdx) => (
                  <PolicyDecisionCard
                    key={`${message.id}-pdc-${pIdx}`}
                    card={pCard}
                    disabled={unavailable}
                    onClientEffects={(effs) => dispatchChatClientEffects(effs)}
                    onMutated={() => void refresh().catch(() => {})}
                  />
                ))}
              </div>
            ) : null}
            {message.status !== "generating" && message.config_cards?.length ? (
              <div className="cp-cfg-stack">
                {message.config_cards.map((cfgCard, cfgIdx) => (
                  <PolicyDecisionCard
                    key={`${message.id}-cfg-${cfgIdx}`}
                    card={cfgCard}
                    disabled={unavailable}
                    onClientEffects={(effs) => dispatchChatClientEffects(effs)}
                    onMutated={() => void refresh().catch(() => {})}
                  />
                ))}
              </div>
            ) : null}

            {showInlineReference && (
              <InlineReferenceCard message={message} isDeveloper={isDeveloper} />
            )}

            {inventory && (
              <LibraryInventoryCard
                inventory={inventory}
                select={pickQuestion}
                disabled={unavailable || busy || !!generating}
              />
            )}

            {message.status === "completed" &&
              !hasRenderedBody &&
              !message.tool_proposals?.length &&
              !message.config_cards?.length && (
                <p>{message.blocks?.[0]?.summary || t("interview.message.empty")}</p>
              )}

            {message.status === "completed" && postProseBlocks.length > 0 ? (
              <TeachingLayoutComposer
                messageId={message.id}
                blocks={postProseBlocks}
                sources={message.sources ?? []}
                isDeveloper={isDeveloper}
                onRetest={(topic) => open("exam", topic)}
                sessionId={sessionId}
                onStartMock={(dur) => handleStartBattlegroundMock(dur)}
              />
            ) : null}

            {message.status === "completed" && message.tool_proposals?.length ? (
              <div className="cp-hitl-stack">
                {message.tool_proposals.map((prop) => (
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

            {message.status === "completed" && message.memory_events?.length ? (
              <MemoryWritePill
                events={message.memory_events}
                onOpenMemory={() =>
                  canInspectPrompt
                    ? openInspector("prompt", message.id)
                    : navigate("/library/memory")
                }
                onMutated={() => void refresh().catch(() => {})}
              />
            ) : null}

            {(message.status === "failed" || message.status === "interrupted") &&
              (() => {
                const importParseFailure = isImportParseFailure(message);
                const isLatestFailed = index === messages.length - 1;
                const canRetryReply =
                  isLatestFailed && !busy && !unavailable && !importParseFailure;
                const showUploadRecovery =
                  isLatestFailed &&
                  importParseFailure &&
                  canRetryFailedUpload &&
                  Boolean(onRetryFailedUpload);
                const errTextForModelCheck =
                  message.error_detail?.message || message.error || "";
                const needsModelLink =
                  isLatestFailed &&
                  message.error_detail?.action?.type !== "open_model_settings" &&
                  (message.trace?.error_kind === "vision_model_required" ||
                    /未配置|模型|model|unavailable|api\s*key|vision|视觉/i.test(
                      errTextForModelCheck,
                    ));
                return (
                  <div role="status">
                    {message.error_detail ? (
                      <>
                        <ErrorNotice
                          error={message.error_detail}
                          compact
                          onRetry={
                            canRetryReply ? () => void changeReply(message, "retry") : undefined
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
                          {message.error ||
                            (message.status === "interrupted"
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
                                onClick={() => void changeReply(message, "retry")}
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

            {intent && !(inventory && intent === "questions") && user && message.status !== "generating" && (
              <div className="ia-chat-tools">
                {renderPanel(
                  { intent, topic: user.content },
                  message.status === "completed" ? message : undefined,
                )}
              </div>
            )}

            {message.status !== "generating" && (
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
                      onClick={() => void copyReplyText(message.id, text)}
                    >
                      <KitIcon
                        name={copiedMessageId === message.id ? "check" : "clipboard"}
                        size={isMobileViewport ? 16 : 13}
                      />
                      <span className="ia-copy-label">{copyLabel}</span>
                    </button>
                  )}
                  {text && message.status === "completed" && (
                    <button
                      type="button"
                      className={`ia-minimal-action-btn cp-chat-tts-btn${speakingMessageId === message.id ? " is-speaking" : ""}`}
                      data-testid={`message-tts-toggle-${message.id}`}
                      aria-label={speakingMessageId === message.id ? label("停止朗读", "Stop reading") : listenLabel}
                      aria-pressed={speakingMessageId === message.id}
                      onClick={() => handleToggleMessageTts(message.id, text)}
                    >
                      {speakingMessageId === message.id ? (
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
                  {audioMessageId === message.id && ttsState.failure && (
                    <span role="status" className="cp-chat-tts-notice">
                      {ttsState.failure === "busy"
                        ? label("其他内容正在朗读，请稍后再试。", "Another voice is playing. Try again shortly.")
                        : ttsState.failure === "empty"
                          ? label("这条消息没有可朗读的文字。", "No text to read in this message.")
                          : label("语音不可用，请阅读文字或检查语音设置。", "Audio unavailable. Read the text or check your voice settings.")}
                    </span>
                  )}
                  {message.status === "completed" && sessionId && (
                    <MessageFeedbackBar
                      sessionId={sessionId}
                      messageId={message.id}
                      initial={message.feedback ?? null}
                      traceId={
                        message.trace?.otel_trace_id ??
                        (typeof message.trace?.correlation_id === "string"
                          ? message.trace.correlation_id
                          : null) ??
                        message.trace?.trace_short_code ??
                        null
                      }
                      contextSummary={{
                        active_mode: session?.active_mode ?? "free",
                        model: modelName || null,
                        prompt_bundle_version: message.trace?.prompt_debug?.version ?? null,
                        tool_count: Array.isArray(
                          (message.trace?.agent_react as { steps?: unknown[] } | undefined)?.steps,
                        )
                          ? (message.trace?.agent_react as { steps: unknown[] }).steps.length
                          : 0,
                      }}
                      english={english}
                      renderVoiceTrigger={(onText) => (
                        <HoldToTalkButton
                          variant="compact"
                          english={english}
                          onTranscript={onText}
                          testId={`feedback-voice-${message.id}`}
                        />
                      )}
                    />
                  )}
                  {hasMoreActions && (
                    <ReplyMoreMenu
                      onSelect={(action) => open(action, undefined, message.id)}
                    />
                  )}
                </div>
                {isMobileViewport && voiceSource}
                {canInspectPrompt ? (
                  <button
                    type="button"
                    className="ia-minimal-reply-meta cp-tabular"
                    data-testid={`reply-prompt-meta-${message.id}`}
                    onClick={() => openInspector("prompt", message.id)}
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
      })}
    </>
  );
}
