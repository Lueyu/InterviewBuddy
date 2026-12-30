import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Circle,
  CircleDot,
  Clock,
  Code2,
  Copy,
  Database,
  ExternalLink,
  Globe,
  Layers,
  ListTodo,
  Loader2,
  Minus,
  Sparkles,
  Terminal,
  Wrench,
} from "lucide-react";
import {
  fetchToolCallOutput,
  type MessagePlanPart,
  type MessageThoughtPart,
  type MessageToolPart,
  type ToolCallOutputDetail,
} from "../../api/client";
import { UnifiedProse } from "../kit/UnifiedProse";
import type { Message } from "./model";
import { useSmoothStreamText } from "./smoothStreamPacer";
import {
  buildActivityTree,
  extractThoughtTitleClient,
  normalizeMessageParts,
  normalizeToolStatus,
  type ActivityToolNode,
} from "./streamPartsReducer";
import "./agentPartsRail.css";

const SETTLED_FOLD_THRESHOLD = 6;
const DAEMON_START_CMD = "interviewbuddy daemon start";

const TOOL_LABELS: Record<string, [string, string]> = {
  describe_capabilities: ["检查可用能力", "Inspect capabilities"],
  get_settings: ["读取配置状态", "Read settings"],
  propose_settings_patch: ["准备配置调整", "Prepare settings change"],
  query_resources: ["检索个人资料", "Search resources"],
  get_resource: ["读取资料详情", "Read resource"],
  propose_resource_change: ["准备资料变更", "Prepare resource change"],
  search_knowledge: ["检索知识库", "Search library"],
  update_plan: ["更新执行计划", "Update execution plan"],
  web_search: ["搜索外部文档", "Search external docs"],
  load_skill: ["加载专项指导", "Load coaching skill"],
  code_list_tree: ["查看目录结构", "List repository files"],
  code_read_skeletons: ["查看代码结构", "Read code structure"],
  code_read_slices: ["读取代码片段", "Read code excerpts"],
  code_search_text: ["搜索项目源码", "Search project code"],
  run_readonly_command: ["执行只读检查", "Run read-only check"],
  sandbox_run: ["隔离运行代码", "Run in sandbox"],
  run_workflow: ["执行专项工作流", "Run workflow"],
  render_visual: ["生成图解卡片", "Generate visual block"],
  render_diagram: ["绘制架构图解", "Render diagram"],
  ui_navigate: ["定位功能页面", "Navigate workspace"],
  deep_dive_project_source: ["深挖项目源码", "Deep-dive source"],
  search_bank: ["检索题库", "Search question bank"],
  get_user_memory: ["读取长期记忆", "Read long-term memory"],
};

export function formatDuration(ms?: number | null): string {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return "";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const sec = ms / 1000;
  if (sec < 60) return `${sec.toFixed(sec >= 10 ? 0 : 1)}s`;
  const mins = Math.floor(sec / 60);
  const rem = Math.round(sec % 60);
  return `${mins}m${rem}s`;
}

function formatBytes(bytes?: number | null): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes <= 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}

function resolveToolTitle(item: MessageToolPart, english: boolean): string {
  if (english && item.title_en) return item.title_en;
  if (!english && item.title_zh) return item.title_zh;
  const known = TOOL_LABELS[item.tool];
  if (known) return english ? known[1] : known[0];
  if (item.tool.startsWith("render_")) return english ? "Render teaching visual" : "生成教学图解";
  return english ? "Invoke tool" : "调用辅助工具";
}

function ToolGlyph({ tool }: { tool: string }) {
  const size = 13;
  if (tool.startsWith("code_") || tool === "deep_dive_project_source") return <Code2 size={size} aria-hidden="true" />;
  if (tool === "search_knowledge" || tool === "search_bank") return <BookOpen size={size} aria-hidden="true" />;
  if (tool === "web_search") return <Globe size={size} aria-hidden="true" />;
  if (tool === "run_readonly_command" || tool === "sandbox_run") return <Terminal size={size} aria-hidden="true" />;
  if (tool === "query_resources" || tool === "get_resource" || tool === "get_user_memory") {
    return <Database size={size} aria-hidden="true" />;
  }
  if (tool.startsWith("render_")) return <Sparkles size={size} aria-hidden="true" />;
  if (tool === "run_workflow" || tool === "load_skill") return <Layers size={size} aria-hidden="true" />;
  return <Wrench size={size} aria-hidden="true" />;
}

interface ThoughtRowProps {
  part: MessageThoughtPart;
  messageId: number;
  attempt?: number;
  isGenerating: boolean;
  isActiveStreaming: boolean;
  liveNowMs: number;
  english: boolean;
  isChild?: boolean;
  openOverride?: boolean;
  onToggle: (id: string, next: boolean) => void;
}

function ThoughtPartRow({
  part,
  messageId,
  attempt,
  isGenerating,
  isActiveStreaming,
  liveNowMs,
  english,
  isChild = false,
  openOverride,
  onToggle,
}: ThoughtRowProps) {
  const streaming = isGenerating && part.status === "streaming";
  const expanded = openOverride !== undefined ? openOverride : isActiveStreaming;
  const serverMs = typeof part.elapsed_ms === "number" ? part.elapsed_ms : 0;
  const anchorKey = `${messageId}:${attempt ?? 1}:${part.id}`;
  const anchorRef = useRef<{ key: string; serverMs: number; at: number; maxMs: number }>({
    key: anchorKey,
    serverMs,
    at: liveNowMs,
    maxMs: serverMs,
  });
  if (anchorRef.current.key !== anchorKey) {
    anchorRef.current = { key: anchorKey, serverMs, at: liveNowMs, maxMs: serverMs };
  } else if (serverMs > anchorRef.current.serverMs) {
    anchorRef.current.serverMs = serverMs;
    anchorRef.current.at = liveNowMs;
  }
  const candidateMs = streaming
    ? Math.max(serverMs, anchorRef.current.serverMs + Math.max(0, liveNowMs - anchorRef.current.at))
    : serverMs;
  if (streaming) {
    anchorRef.current.maxMs = Math.max(anchorRef.current.maxMs, candidateMs);
  }
  const effectiveElapsedMs = streaming ? anchorRef.current.maxMs : part.elapsed_ms;
  const { text: displayThoughtText, isAnimating: thoughtAnimating, canAnimate: canAnimateThought } =
    useSmoothStreamText(part.text || "", streaming, `thought:${anchorKey}`);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const pinnedToBottomRef = useRef<boolean>(true);
  useEffect(() => {
    pinnedToBottomRef.current = true;
  }, [part.id, streaming]);
  useEffect(() => {
    if (!thoughtAnimating || !expanded || !pinnedToBottomRef.current) return;
    const el = bodyRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [displayThoughtText, thoughtAnimating, expanded]);
  const handleBodyScroll = useCallback(() => {
    const el = bodyRef.current;
    if (!el) return;
    pinnedToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 36;
  }, []);
  const dur = formatDuration(effectiveElapsedMs);
  const title = (part.title || extractThoughtTitleClient(part.text)).trim();
  const durLabel = streaming
    ? english
      ? `Thinking${dur ? ` ${dur}` : ""}`
      : `思考中${dur ? ` ${dur}` : ""}`
    : isChild
      ? english
        ? `Sub-thought${dur ? ` ${dur}` : ""}`
        : `子思考${dur ? ` ${dur}` : ""}`
      : english
        ? `Thought${dur ? ` ${dur}` : ""}`
        : `思考${dur ? ` ${dur}` : ""}`;

  return (
    <div
      className={`cp-apr-thought${streaming ? " is-streaming" : ""}${expanded ? " is-open" : ""}`}
      data-testid="process-timeline-thought"
      data-part-id={part.id}
      data-expanded={expanded ? "true" : "false"}
    >
      <button
        type="button"
        className="cp-apr-thought-head"
        aria-expanded={expanded}
        onClick={() => onToggle(part.id, !expanded)}
      >
        <span className="cp-apr-caret" aria-hidden="true">
          {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </span>
        {streaming && (
          <Loader2 size={12} className="cp-apr-spin cp-apr-accent-icon" aria-hidden="true" />
        )}
        <span className="cp-apr-thought-dur cp-tabular">{durLabel}</span>
        {title && (
          <>
            <span className="cp-apr-dot" aria-hidden="true">·</span>
            <span className="cp-apr-thought-title">{title}</span>
          </>
        )}
      </button>

      {expanded && part.text && (
        <div
          ref={bodyRef}
          className="cp-apr-thought-body"
          data-testid="process-timeline-thought-body"
          onScroll={handleBodyScroll}
        >
          <div className="cp-apr-thought-prose">
            <UnifiedProse
              text={displayThoughtText}
              streaming={thoughtAnimating}
              fadeTokens={thoughtAnimating && canAnimateThought}
              allowLinks={false}
            />
          </div>
        </div>
      )}
    </div>
  );
}

interface ToolRowProps {
  node: ActivityToolNode;
  sessionId?: number;
  messageId: number;
  attempt?: number;
  isGenerating: boolean;
  isDeveloper: boolean;
  english: boolean;
  expanded: boolean;
  onToggle: (id: string) => void;
  thoughtOverrides: Record<string, boolean>;
  onToggleThought: (id: string, next: boolean) => void;
  toolExpanded: Record<string, boolean>;
  onNavigateSettings?: () => void;
  activeStreamingThoughtId: string | null;
  liveNowMs: number;
}

function ToolPartRow({
  node,
  sessionId,
  messageId,
  attempt,
  isGenerating,
  isDeveloper,
  english,
  expanded,
  onToggle,
  thoughtOverrides,
  onToggleThought,
  toolExpanded,
  onNavigateSettings,
  activeStreamingThoughtId,
  liveNowMs,
}: ToolRowProps) {
  const { part, children } = node;
  const status = normalizeToolStatus(part.status);
  const title = resolveToolTitle(part, english);
  const durText = formatDuration(part.elapsed_ms);
  const label = (zh: string, en: string) => (english ? en : zh);

  const [fullDetail, setFullDetail] = useState<ToolCallOutputDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [showRawJson, setShowRawJson] = useState(false);
  const [copiedCmd, setCopiedCmd] = useState(false);

  const obs = part.observation_preview;
  const inputFields = part.input_fields ?? [];
  const obsItems = fullDetail?.items?.length
    ? fullDetail.items
    : obs?.items?.length
      ? obs.items
      : part.result_summary
        ? [part.result_summary]
        : [];
  const codeExcerpt = fullDetail?.code_excerpt ?? obs?.code_excerpt ?? null;
  const textExcerpt = fullDetail?.text_excerpt ?? null;
  const recoveryHint = fullDetail?.recovery_hint ?? obs?.recovery_hint ?? null;
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    return () => {
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    };
  }, []);

  const canLoadFull = Boolean(
    !fullDetail &&
      !isGenerating &&
      status !== "running" &&
      sessionId &&
      part.tool_call_id &&
      !part.tool_call_id.startsWith("sub:") &&
      (part.has_full_output ?? obs?.has_full_output ?? isDeveloper),
  );
  const byteBadge = formatBytes(fullDetail?.total_bytes ?? obs?.total_bytes);

  const handleLoadFull = useCallback(async () => {
    if (!sessionId || !part.tool_call_id || loadingDetail) return;
    setLoadingDetail(true);
    setDetailError(null);
    try {
      const detail = await fetchToolCallOutput(sessionId, messageId, part.tool_call_id);
      setFullDetail(detail);
    } catch {
      setDetailError(english ? "Unable to load full output right now" : "暂无法读取完整输出记录");
    } finally {
      setLoadingDetail(false);
    }
  }, [sessionId, messageId, part.tool_call_id, loadingDetail, english]);

  const handleCopyDaemonCmd = useCallback(() => {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      void navigator.clipboard
        .writeText(DAEMON_START_CMD)
        .then(() => {
          setCopiedCmd(true);
          if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
          copyTimerRef.current = setTimeout(() => {
            copyTimerRef.current = null;
            setCopiedCmd(false);
          }, 1800);
        })
        .catch(() => {});
    }
  }, []);

  const compactHint = useMemo(() => {
    if (children.length > 0) {
      return english ? `${children.length} sub-steps` : `${children.length} 步子查证`;
    }
    if (!part.result_summary) return "";
    const short = part.result_summary.split(" · ")[0];
    return short.length <= 24 ? short : "";
  }, [children.length, part.result_summary, english]);

  const isDeviceOffline =
    part.recovery_kind === "device_offline" ||
    part.error_code === "DEVICE_OFFLINE" ||
    part.error_code === "DEVICE_REQUIRED";

  return (
    <div className="cp-apr-tool-group">
      <div
        className={`cp-apr-tool is-${status}${expanded ? " is-open" : ""}`}
        data-testid="process-timeline-tool"
        data-tool-name={part.tool}
        data-tool-status={status}
        data-part-id={part.id}
      >
        <button
          type="button"
          className="cp-apr-tool-head"
          aria-expanded={expanded}
          onClick={() => onToggle(part.id)}
        >
          <span className="cp-apr-tool-row-top">
            <span className="cp-apr-tool-ident">
              <span className={`cp-apr-tool-icon is-${status}`} aria-hidden="true">
                <ToolGlyph tool={part.tool} />
              </span>
              <span className="cp-apr-tool-title">{title}</span>
              {part.args_summary && (
                <code className="cp-apr-tool-target cp-apr-desktop-only" title={part.args_summary}>
                  {part.args_summary}
                </code>
              )}
            </span>

            <span className="cp-apr-tool-right">
              {compactHint && !expanded && (
                <span className={`cp-apr-tool-hint${status === "error" ? " is-error" : ""}`}>
                  {compactHint}
                </span>
              )}
              {status === "running" ? (
                <span className="cp-apr-badge is-running">
                  <Loader2 size={11} className="cp-apr-spin" aria-hidden="true" />
                  <span className="cp-tabular">
                    {durText ? `${label("执行中", "Running")} · ${durText}` : label("执行中", "Running")}
                  </span>
                </span>
              ) : status === "error" ? (
                <span className="cp-apr-badge is-error">
                  <AlertCircle size={11} aria-hidden="true" />
                  <span>{label("失败", "Failed")}</span>
                  {durText && <span className="cp-tabular">· {durText}</span>}
                </span>
              ) : status === "pending_approval" ? (
                <span className="cp-apr-badge is-pending">
                  <Clock size={11} aria-hidden="true" />
                  <span>{label("待确认", "Pending")}</span>
                </span>
              ) : (
                <span className="cp-apr-done-meta">
                  <Check size={12} className="cp-apr-check-icon" aria-hidden="true" />
                  <span className="cp-tabular">{durText || label("完成", "Done")}</span>
                </span>
              )}
              <span className="cp-apr-caret" aria-hidden="true">
                {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
              </span>
            </span>
          </span>

          {part.args_summary && (
            <code className="cp-apr-tool-target cp-apr-mobile-only" title={part.args_summary}>
              {part.args_summary}
            </code>
          )}
        </button>

        {expanded && (
          <div className="cp-apr-drawer" data-testid="process-timeline-observation">
            {inputFields.length > 0 && (
              <div className="cp-apr-drawer-inputs">
                <span className="cp-apr-drawer-label">{label("入参", "Input")}</span>
                <div className="cp-apr-input-chips">
                  {inputFields.map((field, idx) => (
                    <code key={`${field.k}:${idx}`} className="cp-apr-input-chip">
                      {field.k}: {field.v}
                    </code>
                  ))}
                </div>
              </div>
            )}

            <div className="cp-apr-drawer-obs">
              <span className="cp-apr-drawer-label">{label("观察结果", "Observation")}</span>
              {obsItems.length > 0 ? (
                <ul className={`cp-apr-obs-list${status === "error" ? " is-error" : ""}`}>
                  {obsItems.map((line, i) => (
                    <li key={i}>{line}</li>
                  ))}
                </ul>
              ) : (
                <p className="cp-apr-obs-empty">
                  {status === "running"
                    ? label("等待工具返回观察结果…", "Waiting for tool observation…")
                    : label("已完成执行", "Completed")}
                </p>
              )}

              {codeExcerpt && <pre className="cp-apr-code-block">{codeExcerpt}</pre>}
              {textExcerpt && textExcerpt !== codeExcerpt && (
                <pre className="cp-apr-code-block">{textExcerpt}</pre>
              )}
              {recoveryHint && <p className="cp-apr-recovery-hint">{recoveryHint}</p>}

              {isDeviceOffline && (
                <div className="cp-apr-recovery-actions">
                  <button
                    type="button"
                    className="cp-apr-chip-btn"
                    onClick={handleCopyDaemonCmd}
                  >
                    <Copy size={11} aria-hidden="true" />
                    <span>
                      {copiedCmd
                        ? label("已复制启动命令", "Copied command")
                        : `${label("复制", "Copy")} ${DAEMON_START_CMD}`}
                    </span>
                  </button>
                  {onNavigateSettings && (
                    <button
                      type="button"
                      className="cp-apr-chip-btn is-accent"
                      onClick={onNavigateSettings}
                    >
                      <span>{label("前往设备配对", "Pair device")}</span>
                      <ExternalLink size={11} aria-hidden="true" />
                    </button>
                  )}
                </div>
              )}

              {detailError && <p className="cp-apr-recovery-hint is-error">{detailError}</p>}

              {(canLoadFull || (isDeveloper && (fullDetail?.raw_json || part.error_code))) && (
                <div className="cp-apr-drawer-footer">
                  {canLoadFull && (
                    <button
                      type="button"
                      className="cp-apr-link-btn"
                      data-testid="process-timeline-load-full"
                      disabled={loadingDetail}
                      onClick={() => void handleLoadFull()}
                    >
                      {loadingDetail
                        ? label("正在读取完整输出…", "Loading full output…")
                        : label(
                            `查看完整输出${byteBadge ? ` (${byteBadge})` : ""} ↗`,
                            `View full output${byteBadge ? ` (${byteBadge})` : ""} ↗`,
                          )}
                    </button>
                  )}
                  {isDeveloper && (
                    <button
                      type="button"
                      className="cp-apr-dev-btn"
                      data-testid="process-timeline-raw-json-toggle"
                      onClick={() => {
                        if (!fullDetail && canLoadFull) {
                          void handleLoadFull().then(() => setShowRawJson(true));
                        } else {
                          setShowRawJson((v) => !v);
                        }
                      }}
                    >
                      {showRawJson
                        ? label("收起原始 JSON", "Hide raw JSON")
                        : label("原始 JSON（开发者）", "Raw JSON (Dev)")}
                    </button>
                  )}
                </div>
              )}

              {isDeveloper && showRawJson && (
                <pre className="cp-apr-code-block is-raw" data-testid="process-timeline-raw-json">
                  {fullDetail?.raw_json ||
                    JSON.stringify(
                      {
                        tool: part.tool,
                        tool_call_id: part.tool_call_id,
                        status: part.status,
                        error_code: part.error_code ?? null,
                        observation_preview: part.observation_preview ?? null,
                      },
                      null,
                      2,
                    )}
                </pre>
              )}
            </div>
          </div>
        )}
      </div>

      {children.length > 0 && (
        <div className="cp-apr-subagent-tree" data-testid="process-timeline-subagent">
          {children.map((child) =>
            child.kind === "thought" ? (
              <ThoughtPartRow
                key={child.id}
                part={child}
                messageId={messageId}
                attempt={attempt}
                isGenerating={isGenerating}
                isActiveStreaming={child.id === activeStreamingThoughtId}
                liveNowMs={liveNowMs}
                english={english}
                isChild
                openOverride={thoughtOverrides[child.id]}
                onToggle={onToggleThought}
              />
            ) : (
              <ToolPartRow
                key={child.id}
                node={{ part: child, children: [] }}
                sessionId={sessionId}
                messageId={messageId}
                attempt={attempt}
                isGenerating={isGenerating}
                isDeveloper={isDeveloper}
                english={english}
                expanded={Boolean(toolExpanded[child.id])}
                onToggle={onToggle}
                thoughtOverrides={thoughtOverrides}
                onToggleThought={onToggleThought}
                toolExpanded={toolExpanded}
                onNavigateSettings={onNavigateSettings}
                activeStreamingThoughtId={activeStreamingThoughtId}
                liveNowMs={liveNowMs}
              />
            ),
          )}
        </div>
      )}
    </div>
  );
}

function PlanStepGlyph({ status, isGenerating }: { status: string; isGenerating: boolean }) {
  if (status === "completed") {
    return <Check size={12} className="cp-apr-plan-glyph is-completed" aria-hidden="true" />;
  }
  if (status === "in_progress") {
    return isGenerating ? (
      <Loader2 size={12} className="cp-apr-spin cp-apr-plan-glyph is-active" aria-hidden="true" />
    ) : (
      <CircleDot size={12} className="cp-apr-plan-glyph is-active" aria-hidden="true" />
    );
  }
  if (status === "blocked") {
    return <AlertCircle size={12} className="cp-apr-plan-glyph is-blocked" aria-hidden="true" />;
  }
  if (status === "skipped") {
    return <Minus size={12} className="cp-apr-plan-glyph is-skipped" aria-hidden="true" />;
  }
  return <Circle size={11} className="cp-apr-plan-glyph is-pending" aria-hidden="true" />;
}

interface PlanChecklistStripProps {
  plan: MessagePlanPart;
  isGenerating: boolean;
  english: boolean;
  openOverride: boolean | null;
  onToggle: (next: boolean) => void;
}

function PlanChecklistStrip({
  plan,
  isGenerating,
  english,
  openOverride,
  onToggle,
}: PlanChecklistStripProps) {
  const label = (zh: string, en: string) => (english ? en : zh);
  const total = plan.counts?.total ?? plan.steps.length;
  const completed = plan.counts?.completed ?? plan.steps.filter((s) => s.status === "completed").length;
  const blockedCount = plan.counts?.blocked ?? plan.steps.filter((s) => s.status === "blocked").length;
  const activeStep = plan.steps.find((s) => s.status === "in_progress");
  const blockedStep = plan.steps.find((s) => s.status === "blocked");
  const allFinished = total > 0 && plan.steps.every((s) => s.status === "completed" || s.status === "skipped");

  const expanded = openOverride !== null ? openOverride : isGenerating || blockedCount > 0;
  const previewTitle = blockedStep?.title || activeStep?.title || "";
  const headingText = allFinished
    ? label(`执行计划 · 已完成 ${completed}/${total}`, `Plan · ${completed}/${total} done`)
    : label(`执行计划 · ${completed}/${total}`, `Plan · ${completed}/${total}`);

  return (
    <div
      className={`cp-apr-plan${expanded ? " is-open" : ""}${blockedCount > 0 ? " is-blocked" : ""}`}
      data-testid="process-plan-checklist"
      data-plan-status={plan.status}
      data-expanded={expanded ? "true" : "false"}
    >
      <button
        type="button"
        className="cp-apr-plan-head"
        data-testid="process-plan-toggle"
        aria-expanded={expanded}
        onClick={() => onToggle(!expanded)}
      >
        <span className="cp-apr-plan-head-left">
          <span className="cp-apr-plan-icon" aria-hidden="true">
            <ListTodo size={13} />
          </span>
          <span className="cp-apr-plan-title cp-tabular">{headingText}</span>
          {previewTitle && !expanded && (
            <>
              <span className="cp-apr-dot cp-apr-plan-preview" aria-hidden="true">·</span>
              <span className="cp-apr-plan-preview" title={previewTitle}>
                {previewTitle}
              </span>
            </>
          )}
        </span>
        <span className="cp-apr-plan-head-right">
          {blockedCount > 0 && (
            <span className="cp-apr-badge is-error" data-testid="process-plan-blocked-badge">
              <AlertCircle size={11} aria-hidden="true" />
              <span>{label(`${blockedCount} 项受阻`, `${blockedCount} blocked`)}</span>
            </span>
          )}
          <span className="cp-apr-caret" aria-hidden="true">
            {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          </span>
        </span>
      </button>

      {expanded && (
        <div className="cp-apr-plan-body" data-testid="process-plan-body">
          {plan.explanation && <p className="cp-apr-plan-explanation">{plan.explanation}</p>}
          <ol className="cp-apr-plan-steps">
            {plan.steps.map((step) => {
              const st = step.status || "pending";
              return (
                <li
                  key={step.id}
                  className={`cp-apr-plan-step is-${st}`}
                  data-testid="process-plan-step"
                  data-step-status={st}
                >
                  <span className="cp-apr-plan-step-glyph">
                    <PlanStepGlyph status={st} isGenerating={isGenerating} />
                  </span>
                  <span className="cp-apr-plan-step-copy">
                    <span className="cp-apr-plan-step-title">{step.title}</span>
                    {step.note && <span className="cp-apr-plan-step-note">{step.note}</span>}
                  </span>
                  {st === "blocked" && (
                    <span className="cp-apr-badge is-error cp-apr-plan-step-flag">
                      {label("受阻", "Blocked")}
                    </span>
                  )}
                </li>
              );
            })}
          </ol>
        </div>
      )}
    </div>
  );
}

export interface AgentPartsRailProps {
  message: Message;
  sessionId?: number;
  english?: boolean;
  isDeveloper?: boolean;
  fallbackStageLabel?: string;
  onNavigateSettings?: () => void;
}

export function AgentPartsRail({
  message,
  sessionId,
  english = false,
  isDeveloper = false,
  fallbackStageLabel,
  onNavigateSettings,
}: AgentPartsRailProps) {
  const isGenerating = message.status === "generating";
  const { planPart, activityParts, meta } = useMemo(() => normalizeMessageParts(message), [message]);
  const railItems = useMemo(() => buildActivityTree(activityParts), [activityParts]);

  const [thoughtOverrides, setThoughtOverrides] = useState<Record<string, boolean>>({});
  const [toolExpanded, setToolExpanded] = useState<Record<string, boolean>>({});
  const [railExpandedOverride, setRailExpandedOverride] = useState<boolean | null>(null);
  const [planOpenOverride, setPlanOpenOverride] = useState<boolean | null>(null);
  const [liveElapsedMs, setLiveElapsedMs] = useState<number>(0);
  const [liveNowMs, setLiveNowMs] = useState<number>(() => Date.now());
  const mountTsRef = useRef<number>(Date.now());
  const prevGeneratingRef = useRef<boolean>(isGenerating);
  const baseMsRef = useRef<number>(0);
  baseMsRef.current = meta.total_ms ?? message.trace?.totalMs ?? 0;

  useEffect(() => {
    setThoughtOverrides({});
    setToolExpanded({});
    setRailExpandedOverride(null);
    setPlanOpenOverride(null);
  }, [message.attempt]);

  useEffect(() => {
    if (!prevGeneratingRef.current && isGenerating) {
      const now = Date.now();
      mountTsRef.current = now;
      setLiveNowMs(now);
      setLiveElapsedMs(0);
      setRailExpandedOverride(null);
      setPlanOpenOverride(null);
    } else if (prevGeneratingRef.current && !isGenerating) {
      // Settled: auto-fold long (>6 step) rails and collapse settled non-blocked plans
      setRailExpandedOverride(null);
      setPlanOpenOverride(null);
    }
    prevGeneratingRef.current = isGenerating;
  }, [isGenerating]);

  useEffect(() => {
    if (!isGenerating) return;
    const tick = () => {
      const now = Date.now();
      setLiveNowMs(now);
      setLiveElapsedMs(Math.max(baseMsRef.current, now - mountTsRef.current));
    };
    tick();
    const win = typeof window !== "undefined" ? window : null;
    const startTimer = win && typeof win.setInterval === "function" ? win.setInterval.bind(win) : setInterval;
    const stopTimer = win && typeof win.clearInterval === "function" ? win.clearInterval.bind(win) : clearInterval;
    const id = startTimer(tick, 250);
    return () => stopTimer(id);
  }, [isGenerating]);

  const handleToggleThought = useCallback((id: string, next: boolean) => {
    setThoughtOverrides((prev) => ({ ...prev, [id]: next }));
  }, []);

  const handleToggleTool = useCallback((id: string) => {
    setToolExpanded((prev) => ({ ...prev, [id]: !prev[id] }));
  }, []);

  if (!isGenerating && activityParts.length === 0 && !planPart) {
    return null;
  }

  // Only auto-expand the latest actively streaming thought if it is still the tail part (auto-fold old thoughts!)
  const lastPart = activityParts[activityParts.length - 1];
  const activeStreamingThoughtId =
    isGenerating && lastPart?.kind === "thought" && lastPart.status === "streaming"
      ? lastPart.id
      : null;

  const toolCount = meta.tool_count ?? activityParts.filter((p) => p.kind === "tool").length;
  const thoughtCount = meta.thought_count ?? activityParts.filter((p) => p.kind === "thought").length;
  const errorCount = meta.error_count ?? 0;
  const totalStepCount = activityParts.length;
  const shouldFoldLongSettled = !isGenerating && totalStepCount > SETTLED_FOLD_THRESHOLD;
  const isRailOpen = railExpandedOverride !== null ? railExpandedOverride : !shouldFoldLongSettled;

  const displayMs = isGenerating
    ? liveElapsedMs
    : meta.total_ms ?? meta.thinking_ms ?? message.trace?.totalMs ?? message.trace?.duration_ms;
  const formattedTotal = formatDuration(displayMs);
  const label = (zh: string, en: string) => (english ? en : zh);

  const summaryText = (() => {
    const segs: string[] = [];
    if (thoughtCount > 0) {
      segs.push(label(`${thoughtCount} 轮思考`, `${thoughtCount} thought${thoughtCount > 1 ? "s" : ""}`));
    }
    if (toolCount > 0) {
      segs.push(label(`${toolCount} 次查证`, `${toolCount} tool call${toolCount > 1 ? "s" : ""}`));
    }
    if (!segs.length) {
      segs.push(label("查看处理过程", "View activity"));
    }
    if (formattedTotal) segs.push(formattedTotal);
    return segs.join(" · ");
  })();

  const rawStage = (message.trace?.stage ?? "").trim().toLowerCase();
  const hasDistinctStage =
    Boolean(fallbackStageLabel) &&
    Boolean(rawStage) &&
    !["generating", "thinking", "streaming", "starting", "preparing", "completed", "done"].includes(
      rawStage,
    );

  return (
    <section
      className={`cp-apr${isGenerating ? " is-streaming" : " is-settled"}`}
      data-testid={isGenerating ? "process-timeline-live" : "process-timeline"}
      data-state={isGenerating ? "streaming" : "settled"}
      aria-label={label("思考与工具查证过程", "Thinking and tool activity rail")}
    >
      {planPart && (
        <PlanChecklistStrip
          plan={planPart}
          isGenerating={isGenerating}
          english={english}
          openOverride={planOpenOverride}
          onToggle={setPlanOpenOverride}
        />
      )}

      {shouldFoldLongSettled && (
        <button
          type="button"
          className="cp-apr-fold-bar"
          data-testid="process-timeline-toggle"
          aria-expanded={isRailOpen}
          onClick={() => setRailExpandedOverride(!isRailOpen)}
        >
          <span className="cp-apr-caret" aria-hidden="true">
            {isRailOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          </span>
          <span className="cp-apr-fold-title cp-tabular">
            {label(`已完成 ${summaryText}`, `Completed · ${summaryText}`)}
          </span>
          {errorCount > 0 && (
            <span className="cp-apr-badge is-error" data-testid="process-timeline-error-count">
              <AlertCircle size={11} aria-hidden="true" />
              <span>{label(`${errorCount} 项异常`, `${errorCount} failed`)}</span>
            </span>
          )}
        </button>
      )}

      {isRailOpen && (isGenerating || activityParts.length > 0) && (
        <div className="cp-apr-rail" data-testid="process-timeline-body">
          {isGenerating && activityParts.length === 0 && (
            <div className="cp-apr-empty-streaming" data-testid="process-timeline-stage">
              <Loader2 size={13} className="cp-apr-spin cp-apr-accent-icon" aria-hidden="true" />
              <span>
                {fallbackStageLabel ||
                  label("正在梳理问题与查证策略…", "Analyzing your question and planning checks…")}
              </span>
              {formattedTotal && <span className="cp-apr-muted-mono cp-tabular">{formattedTotal}</span>}
            </div>
          )}

          {railItems.map((item) => {
            if (item.kind === "thought") {
              return (
                <ThoughtPartRow
                  key={item.part.id}
                  part={item.part}
                  messageId={message.id}
                  attempt={message.attempt}
                  isGenerating={isGenerating}
                  isActiveStreaming={item.part.id === activeStreamingThoughtId}
                  liveNowMs={liveNowMs}
                  english={english}
                  openOverride={thoughtOverrides[item.part.id]}
                  onToggle={handleToggleThought}
                />
              );
            }
            if (item.kind === "tool_batch") {
              return (
                <div
                  key={item.batchId}
                  className="cp-apr-parallel-batch"
                  data-testid="process-timeline-batch"
                >
                  {item.nodes.map((node) => (
                    <ToolPartRow
                      key={node.part.id}
                      node={node}
                      sessionId={sessionId}
                      messageId={message.id}
                      attempt={message.attempt}
                      isGenerating={isGenerating}
                      isDeveloper={isDeveloper}
                      english={english}
                      expanded={Boolean(toolExpanded[node.part.id])}
                      onToggle={handleToggleTool}
                      thoughtOverrides={thoughtOverrides}
                      onToggleThought={handleToggleThought}
                      toolExpanded={toolExpanded}
                      onNavigateSettings={onNavigateSettings}
                      activeStreamingThoughtId={activeStreamingThoughtId}
                      liveNowMs={liveNowMs}
                    />
                  ))}
                </div>
              );
            }
            return (
              <ToolPartRow
                key={item.node.part.id}
                node={item.node}
                sessionId={sessionId}
                messageId={message.id}
                attempt={message.attempt}
                isGenerating={isGenerating}
                isDeveloper={isDeveloper}
                english={english}
                expanded={Boolean(toolExpanded[item.node.part.id])}
                onToggle={handleToggleTool}
                thoughtOverrides={thoughtOverrides}
                onToggleThought={handleToggleThought}
                toolExpanded={toolExpanded}
                onNavigateSettings={onNavigateSettings}
                activeStreamingThoughtId={activeStreamingThoughtId}
                liveNowMs={liveNowMs}
              />
            );
          })}

          {isGenerating && activityParts.length > 0 && hasDistinctStage && (
            <div className="cp-apr-empty-streaming" data-testid="process-timeline-stage">
              <Loader2 size={13} className="cp-apr-spin cp-apr-accent-icon" aria-hidden="true" />
              <span>{fallbackStageLabel}</span>
              {formattedTotal && <span className="cp-apr-muted-mono cp-tabular">{formattedTotal}</span>}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
