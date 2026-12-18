import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Check, Copy, Pin, ShieldCheck, Trash2 } from "lucide-react";
import { api, type TracesData } from "../../api/client";
import GenAISpanTree, {
  buildClientOtlpBundle,
  type OTelSpanNode,
  triggerOtlpDownload,
} from "../../components/observability/GenAISpanTree";
import { canInspectPromptDiagnostics, useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale, useT } from "../../i18n";
import { safeCopyText } from "../kit/clipboard";
import { Icon } from "../kit/Icon";
import { LiquidSegmented } from "../kit/TactileControls";
import {
  roles,
  type ChatSource,
  type Message,
  type PromptAssemblyLayer1Item,
  type PromptAssemblySkippedBlock,
} from "./model";

export type InspectorTab = "prompt" | "trace";

interface ContextInspectorProps {
  open: boolean;
  tab: InspectorTab;
  onTabChange: (tab: InspectorTab) => void;
  onClose: () => void;
  inspectedMessage?: Message;
  onMemoryEvicted?: (memoryId: number) => void;
  sources?: ChatSource[];
}

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

const HIGHER_MODAL_SELECTOR =
  "dialog[open], .cp-cmdk-dialog, .cp-dialog-panel, .ia-drawer, .modal-mask";

const DOCKED_POPOVER_SELECTOR = ".ia-podcast-popover, .ia-chat-palette, .cp-model-picker-menu";

type Focusable = { focus: () => void; isConnected?: boolean };

function isFocusable(value: unknown): value is Focusable {
  return (
    typeof value === "object" && value !== null && typeof (value as Focusable).focus === "function"
  );
}

function isOverlayViewport(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(max-width: 1120px)").matches
  );
}

function hasBlockingOverlay(isOverlay: boolean): boolean {
  const selector = isOverlay
    ? HIGHER_MODAL_SELECTOR
    : `${HIGHER_MODAL_SELECTOR}, ${DOCKED_POPOVER_SELECTOR}`;
  return (
    typeof document !== "undefined" &&
    typeof document.querySelector === "function" &&
    Boolean(document.querySelector(selector))
  );
}

function formatDuration(ms?: number): string {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

function parseNumericMemoryId(sourceId?: string | null): number | null {
  if (!sourceId) return null;
  const m = /^(?:mem:)?(\d+)$/.exec(String(sourceId).trim());
  if (!m) return null;
  const id = Number(m[1]);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

function formatTurnProfile(profile: string | undefined, english: boolean): string {
  switch (profile) {
    case "single_question_conceptual":
      return english ? "Single-Question Concept" : "单题概念精讲";
    case "interview_or_project":
      return english ? "Interview / Project Deep-Dive" : "面试 / 项目深挖";
    case "planning_or_benchmark":
      return english ? "Prep Plan & Benchmark" : "备战计划与对标";
    case "general_coaching":
      return english ? "General Coaching" : "通用备战辅导";
    default:
      return profile || (english ? "Standard Turn" : "标准对话轮次");
  }
}

function formatLayer1KindTag(item: PromptAssemblyLayer1Item, english: boolean): string {
  if (item.kind === "semantic_memory") {
    if (item.tier === "short_term") return english ? "Short-Term Memory" : "短期工作记忆";
    if (item.tier === "core") return english ? "Core Identity" : "核心身份";
    return english ? "Long-Term Memory" : "长期记忆";
  }
  if (item.kind === "explicit_context") {
    return english ? "@Context" : "@显式上下文";
  }
  if (item.kind === "skill_directive") {
    return english ? "Skill Directive" : "技能指令";
  }
  if (item.kind === "study_plan_snapshot") {
    return english ? "Study Plan" : "备战计划";
  }
  if (item.kind === "competency_gap_summary") {
    return english ? "Competency Gaps" : "能力短板";
  }
  if (item.kind === "project_dossier") {
    return english ? "Project Dossier" : "项目档案";
  }
  if (item.kind === "target_jd") {
    return english ? "Target JD" : "目标 JD";
  }
  if (item.kind === "pressure_directive") {
    return english ? "Pressure Mode" : "压力指令";
  }
  return item.kind;
}

function formatSkipReason(block: PromptAssemblySkippedBlock, english: boolean): string {
  const raw = block.reason || "";
  if (raw === "single_question_turn_gated") {
    return english
      ? "Skipped on single-question conceptual turn to prevent distraction"
      : "单题概念精讲轮次，按意图门控跳过每日计划";
  }
  if (raw === "interview_turn_skips_daily_calendar") {
    return english
      ? "Skipped daily study calendar during live interview turn"
      : "模拟面试轮次，自动跳过每日学习日程";
  }
  if (raw === "unrelated_to_single_question_turn") {
    return english
      ? "Unrelated to this single conceptual question"
      : "与当前单题无关，按意图门控跳过";
  }
  if (raw === "not_interview_turn") {
    return english
      ? "Skipped because this turn is not an interview round"
      : "非模拟面试轮次，未注入压力指令";
  }
  if (raw === "not_needed_for_turn_intent") {
    return english
      ? "Not needed for this turn's detected intent"
      : "当前对话意图无需该上下文，已智能跳过";
  }
  if (raw.startsWith("below_similarity_threshold:")) {
    const detail = raw.slice("below_similarity_threshold:".length);
    return english
      ? `Below semantic similarity floor (${detail})`
      : `语义相关性低于阈值 (${detail})`;
  }
  if (raw.startsWith("top_k_memory_cap:")) {
    const cap = raw.slice("top_k_memory_cap:".length);
    return english
      ? `Trimmed by per-turn top-${cap} memory cap`
      : `超出单轮 Top-${cap} 记忆数量上限`;
  }
  return raw;
}

export function ContextInspector({
  open,
  tab,
  onTabChange,
  onClose,
  inspectedMessage,
  onMemoryEvicted,
}: ContextInspectorProps) {
  const english = useLocale() === "en";
  const t = useT();
  const label = (zh: string, en: string) => (english ? en : zh);
  const canInspectPrompt = canInspectPromptDiagnostics(useWorkspaceSession());
  const canInspectOtel = canInspectPrompt;
  const effectiveTab: InspectorTab = tab === "trace" && canInspectOtel ? "trace" : "prompt";

  const [isOverlay, setIsOverlay] = useState<boolean>(() => isOverlayViewport());
  const [evictingIds, setEvictingIds] = useState<Set<number>>(() => new Set());
  const [evictedIds, setEvictedIds] = useState<Set<number>>(() => new Set());
  const [evictError, setEvictError] = useState<string>("");
  const [copiedKey, setCopiedKey] = useState<string>("");
  const [copyFailedKey, setCopyFailedKey] = useState<string>("");
  const [showRawJson, setShowRawJson] = useState<boolean>(false);

  async function copyDebugText(key: string, text: string) {
    setCopyFailedKey((cur) => (cur === key ? "" : cur));
    const ok = await safeCopyText(text);
    if (ok) {
      setCopiedKey(key);
      if (typeof window !== "undefined") {
        window.setTimeout(() => setCopiedKey((cur) => (cur === key ? "" : cur)), 1800);
      }
    } else {
      setCopiedKey((cur) => (cur === key ? "" : cur));
      setCopyFailedKey(key);
      if (typeof window !== "undefined") {
        window.setTimeout(() => setCopyFailedKey((cur) => (cur === key ? "" : cur)), 2400);
      }
    }
  }

  const panelRef = useRef<HTMLElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const prevFocusRef = useRef<Focusable | null>(null);
  const backdropDownRef = useRef(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(max-width: 1120px)");
    setIsOverlay(Boolean(mq.matches));
    const onChange = (event?: MediaQueryListEvent) => {
      setIsOverlay(Boolean(event ? event.matches : mq.matches));
    };
    mq.addEventListener?.("change", onChange);
    return () => mq.removeEventListener?.("change", onChange);
  }, []);

  useLayoutEffect(() => {
    if (!open || !isOverlay) return;
    const panel = panelRef.current;
    const focused = typeof document !== "undefined" ? document.activeElement : null;
    const alreadyInside =
      focused !== null &&
      panel !== null &&
      (focused === panel ||
        (typeof panel.contains === "function" && panel.contains(focused as Node)));
    if (!alreadyInside) {
      prevFocusRef.current = isFocusable(focused) ? focused : null;
    }
    if (closeBtnRef.current?.focus) closeBtnRef.current.focus();
    else panel?.focus?.();

    return () => {
      backdropDownRef.current = false;
      const previous = prevFocusRef.current;
      prevFocusRef.current = null;
      if (previous && previous.isConnected !== false) {
        previous.focus();
      }
    };
  }, [open, isOverlay]);

  useEffect(() => {
    if (!open || typeof window === "undefined" || typeof window.addEventListener !== "function") {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (hasBlockingOverlay(isOverlay)) return;

      if (event.key === "Escape") {
        event.preventDefault?.();
        onCloseRef.current();
        return;
      }

      if (isOverlay && event.key === "Tab") {
        const panel = panelRef.current;
        if (!panel || typeof panel.querySelectorAll !== "function") return;
        const items = Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
        if (items.length === 0) return;
        const first = items[0];
        const last = items[items.length - 1];
        const activeEl = typeof document !== "undefined" ? document.activeElement : null;
        const insidePanel =
          activeEl !== null &&
          (activeEl === panel ||
            (typeof panel.contains === "function"
              ? panel.contains(activeEl as Node)
              : items.includes(activeEl as HTMLElement)));
        if (!insidePanel) {
          event.preventDefault?.();
          (event.shiftKey ? last : first).focus?.();
          return;
        }
        if (event.shiftKey) {
          if (activeEl === first || activeEl === panel) {
            event.preventDefault?.();
            last.focus?.();
          }
        } else if (activeEl === last) {
          event.preventDefault?.();
          first.focus?.();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener?.("keydown", onKeyDown);
  }, [open, isOverlay]);

  const [hydratedTrace, setHydratedTrace] = useState<{
    messageId: number;
    traceDbId?: number | null;
    spans: OTelSpanNode[];
    otelTraceId?: string | null;
    shortCode?: string;
    costCny?: number | null;
  } | null>(null);

  const inspectedMessageId = inspectedMessage?.id;
  const traceDbId = inspectedMessage?.trace?.trace_db_id;
  const inlineSpansCount = inspectedMessage?.trace?.spans?.length ?? 0;

  useEffect(() => {
    if (
      !open ||
      !canInspectOtel ||
      effectiveTab !== "trace" ||
      inspectedMessageId == null ||
      !traceDbId ||
      inlineSpansCount > 0
    ) {
      return;
    }
    let active = true;
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    api
      .get<TracesData["items"][number]>(`/observatory/traces/${traceDbId}`, ctrl?.signal)
      .then((detail) => {
        if (!active || !detail?.spans?.length) return;
        setHydratedTrace({
          messageId: inspectedMessageId,
          traceDbId,
          spans: detail.spans,
          otelTraceId: detail.otel_trace_id,
          shortCode: detail.short_code,
          costCny: detail.cost_cny,
        });
      })
      .catch(() => undefined);
    return () => {
      active = false;
      ctrl?.abort();
    };
  }, [open, canInspectOtel, effectiveTab, inspectedMessageId, traceDbId, inlineSpansCount]);

  if (!open || !canInspectPrompt) return null;

  const tabs: { value: InspectorTab; label: string }[] = [
    { value: "prompt", label: label("Prompt 拼装明细", "Prompt Assembly") },
    ...(canInspectOtel ? [{ value: "trace" as const, label: label("执行轨迹 (Trace)", "Execution Trace") }] : []),
  ];

  const roleMeta = inspectedMessage?.agent_role
    ? roles.find((item) => item.id === inspectedMessage.agent_role)
    : undefined;
  const roleTitle = roleMeta
    ? t("interview.role." + roleMeta.id)
    : label("面试 AI 助手", "Interview AI assistant");
  const modelName = inspectedMessage?.model || inspectedMessage?.trace?.model || "";
  const activeSkill = inspectedMessage?.active_skill || inspectedMessage?.trace?.active_skill || "";
  const elapsedMs = inspectedMessage?.trace?.duration_ms ?? inspectedMessage?.trace?.totalMs;
  const ttftMs =
    typeof inspectedMessage?.trace?.latency?.first_visible_body_ms === "number"
      ? inspectedMessage.trace.latency.first_visible_body_ms
      : undefined;
  const prefixCache = inspectedMessage?.trace?.prefix_cache;
  const cacheHitPct =
    typeof prefixCache?.cache_hit_rate === "number"
      ? `${Math.round(prefixCache.cache_hit_rate * 100)}%`
      : null;
  const cachedTokText =
    typeof prefixCache?.cached_tokens === "number" && prefixCache.cached_tokens > 0
      ? ` (${prefixCache.cached_tokens >= 1000 ? `${(prefixCache.cached_tokens / 1000).toFixed(2)}k` : prefixCache.cached_tokens} tok)`
      : "";

  const promptDebug = inspectedMessage?.trace?.prompt_debug ?? null;
  const snapshot = inspectedMessage?.trace?.prompt_assembly_snapshot ?? null;
  const layer0Blocks = snapshot?.layer0_blocks ?? [];
  const layer1Items = snapshot?.layer1_injected ?? [];
  const skippedBlocks = snapshot?.skipped_blocks ?? [];
  const layer2Tools = snapshot?.layer2_available_tools ?? [];
  const layer2Pulls = snapshot?.layer2_tool_pulls ?? [];
  const totalTokens = snapshot?.total_tokens ?? 0;
  const prefixTokens = snapshot?.prefix_cache_tokens ?? 0;
  const layer1Tokens = Math.max(0, totalTokens - prefixTokens);
  const totalSavedTokens = skippedBlocks.reduce(
    (sum, item) => sum + (typeof item.saved_tokens === "number" ? item.saved_tokens : 0),
    0,
  );

  const traceSteps = inspectedMessage?.trace?.steps ?? [];
  const activeHydrated =
    hydratedTrace &&
    inspectedMessage &&
    hydratedTrace.messageId === inspectedMessage.id &&
    (!hydratedTrace.traceDbId || hydratedTrace.traceDbId === traceDbId)
      ? hydratedTrace
      : null;
  const inlineSpans = (inspectedMessage?.trace?.spans as OTelSpanNode[] | undefined) ?? [];
  const spanTreeNodes: OTelSpanNode[] = inlineSpans.length
    ? inlineSpans
    : activeHydrated?.spans?.length
      ? activeHydrated.spans
      : traceSteps.map((step, idx) => ({
          id: `step-${idx}`,
          name: step.label || step.stage || `step-${idx + 1}`,
          status: "OK",
          duration_ms: typeof step.durationMs === "number" ? step.durationMs : 0,
          depth: idx === 0 ? 0 : 1,
          cost_cny: null,
        }));
  const traceShortCode =
    activeHydrated?.shortCode ||
    inspectedMessage?.trace?.trace_short_code ||
    (inspectedMessage ? `#${inspectedMessage.id}` : undefined);

  const statusText = (status: Message["status"]) => {
    if (status === "completed") return label("已完成", "Completed");
    if (status === "generating") return label("生成中", "Generating");
    if (status === "interrupted") return label("已停止", "Interrupted");
    return label("失败", "Failed");
  };

  async function handleEvictMemory(memId: number) {
    if (evictingIds.has(memId) || evictedIds.has(memId)) return;
    setEvictError("");
    setEvictingIds((prev) => new Set(prev).add(memId));
    try {
      await api.del(`/memory/${memId}`);
      setEvictedIds((prev) => new Set(prev).add(memId));
      onMemoryEvicted?.(memId);
    } catch {
      setEvictError(label(`移出记忆 #${memId} 失败，请稍后重试。`, `Failed to evict memory #${memId}.`));
    } finally {
      setEvictingIds((prev) => {
        const next = new Set(prev);
        next.delete(memId);
        return next;
      });
    }
  }

  return (
    <>
      <div
        className="ia-inspector-backdrop"
        aria-hidden="true"
        onMouseDown={(event) => {
          backdropDownRef.current = event.target === event.currentTarget;
        }}
        onClick={(event) => {
          const shouldClose = backdropDownRef.current && event.target === event.currentTarget;
          backdropDownRef.current = false;
          if (shouldClose) onClose();
        }}
      />
      <aside
        ref={panelRef}
        className="ia-inspector"
        data-inspector-tab={effectiveTab}
        role={isOverlay ? "dialog" : undefined}
        aria-modal={isOverlay ? "true" : undefined}
        tabIndex={-1}
        aria-label={label("Prompt 透视与执行轨迹", "Prompt & Trace Inspector")}
      >
        <div className="ia-inspector-handle" aria-hidden="true" />
        <header className="ia-inspector-head">
          <div className="ia-inspector-head-row">
            <div className="ia-inspector-title">
              <Icon name="panel-right" size={16} />
              <h2>{label("Prompt 透视", "Prompt Inspector")}</h2>
              <span className="cp-pdebug-role-badge" data-testid="prompt-inspector-owner-badge">
                <ShieldCheck size={11} aria-hidden="true" />
                <span>{label("Owner / Dev", "Owner / Dev")}</span>
              </span>
            </div>
            <div className="cp-pdebug-head-actions">
              {promptDebug && (
                <button
                  type="button"
                  className="cp-pdebug-copy-btn"
                  data-testid="copy-prompt-debug-json"
                  onClick={() =>
                    void copyDebugText("all", JSON.stringify(promptDebug, null, 2))
                  }
                >
                  {copiedKey === "all" ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
                  <span>
                    {copiedKey === "all"
                      ? label("已复制", "Copied")
                      : copyFailedKey === "all"
                        ? label("复制失败", "Copy failed")
                        : label("复制 Debug JSON", "Copy Debug JSON")}
                  </span>
                </button>
              )}
              <button
                ref={closeBtnRef}
                type="button"
                className="ia-inspector-close"
                aria-label={label("关闭检查器", "Close inspector")}
                onClick={onClose}
              >
                <Icon name="close" size={16} />
              </button>
            </div>
          </div>
          <LiquidSegmented<InspectorTab>
            value={effectiveTab}
            options={tabs}
            onChange={onTabChange}
            ariaLabel={label("检查器标签", "Inspector tabs")}
            size="sm"
          />
        </header>

        <div className="ia-inspector-body">
          {effectiveTab === "prompt" && (
            <div className="ia-inspector-pane cp-prompt-inspector-pane" data-testid="prompt-assembly-pane">
              {inspectedMessage ? (
                <>
                  <div className="ia-inspector-meta-pills">
                    <span className="ia-inspector-chip cp-tabular">{`#${inspectedMessage.id}`}</span>
                    <span className="ia-inspector-chip">{roleTitle}</span>
                    {activeSkill && (
                      <span className="ia-inspector-chip is-accent cp-tabular">/{activeSkill}</span>
                    )}
                    {modelName && <span className="ia-inspector-chip cp-tabular">{modelName}</span>}
                    {snapshot?.turn_profile && (
                      <span className="ia-inspector-chip">
                        {formatTurnProfile(snapshot.turn_profile, english)}
                      </span>
                    )}
                  </div>

                  {promptDebug ? (
                    <div className="cp-pdebug-v2" data-testid="prompt-debug-v2">
                      {/* 1. Real LLM Call KPI Strip */}
                      {(() => {
                        const cs = promptDebug.call_summary;
                        const tb = promptDebug.token_breakdown;
                        const realIn = cs?.prompt_tokens_actual ?? cs?.prompt_tokens_est ?? tb?.total_tokens ?? 0;
                        const realOut = cs?.completion_tokens_actual;
                        const cacheRate =
                          typeof cs?.cache_hit_rate === "number"
                            ? `${Math.round(cs.cache_hit_rate * 100)}%`
                            : cacheHitPct || "—";
                        const segs = tb?.segments ?? [];
                        let cursor = 0;
                        const svgBars = segs
                          .filter((s) => s.tokens > 0)
                          .map((s) => {
                            const w = Math.max(1.5, Math.min(100 - cursor, s.pct || 0));
                            const rect = { key: s.key, x: cursor, w };
                            cursor = Math.min(100, cursor + w);
                            return rect;
                          });
                        return (
                          <>
                            <div className="cp-pdebug-kpi-grid" data-testid="prompt-debug-kpi-grid">
                              <div className="cp-pdebug-kpi-card">
                                <span>{label("真实模型 / 档位", "Model / Tier")}</span>
                                <strong className="cp-tabular">
                                  {cs?.requested_model || modelName || "—"}
                                </strong>
                                <small className="cp-tabular">
                                  {[cs?.tier || "auto", cs?.thinking_mode ? `thinking:${cs.thinking_mode}` : null]
                                    .filter(Boolean)
                                    .join(" · ")}
                                </small>
                              </div>
                              <div className={`cp-pdebug-kpi-card${cs?.headroom_guard_triggered ? " is-warn" : ""}`}>
                                <span>{label("真实 Token (入→出)", "Tokens (In→Out)")}</span>
                                <strong className="cp-tabular">
                                  {realOut != null ? `${realIn.toLocaleString()}→${realOut.toLocaleString()}` : `${realIn.toLocaleString()}`}
                                </strong>
                                <small className="cp-tabular">
                                  {cs?.headroom_guard_triggered
                                    ? label("触发余量保底裁剪", "Headroom guard active")
                                    : label(`输出上限 ${cs?.output_limit ?? "—"}`, `Out limit ${cs?.output_limit ?? "—"}`)}
                                </small>
                              </div>
                              <div className="cp-pdebug-kpi-card">
                                <span>{label("耗时 / 首字", "Elapsed / TTFT")}</span>
                                <strong className="cp-tabular">
                                  {formatDuration(cs?.elapsed_ms ?? elapsedMs)}
                                </strong>
                                <small className="cp-tabular">
                                  {`TTFT ${formatDuration(cs?.ttft_ms ?? ttftMs)}`}
                                </small>
                              </div>
                              <div className="cp-pdebug-kpi-card">
                                <span>{label("缓存命中 / 结束", "Cache / Finish")}</span>
                                <strong className="cp-tabular">{cacheRate}</strong>
                                <small className="cp-tabular">
                                  {`finish: ${cs?.finish_reason || cs?.outcome || statusText(inspectedMessage.status)}`}
                                </small>
                              </div>
                            </div>

                            {/* 2. Real Token Stacked Proportion Bar */}
                            <section className="cp-prompt-budget-card cp-pdebug-breakdown" data-testid="prompt-debug-token-breakdown">
                              <div className="cp-prompt-budget-head">
                                <strong>{label("真实输入 Token 构成分布", "Real Input Token Breakdown")}</strong>
                                <span className="cp-tabular cp-prompt-total-tok">
                                  {tb?.context_window
                                    ? `${(tb.total_tokens || 0).toLocaleString()} / ${tb.context_window.toLocaleString()} ctx${tb.utilization_pct != null ? ` (${tb.utilization_pct}%)` : ""}`
                                    : `${(tb?.total_tokens || 0).toLocaleString()} tok`}
                                </span>
                              </div>
                              <svg
                                className="cp-pdebug-stack-svg"
                                viewBox="0 0 100 6"
                                preserveAspectRatio="none"
                                role="img"
                                aria-label={label("真实输入 Token 构成条", "Real input token proportion bar")}
                              >
                                <rect x="0" y="0" width="100" height="6" rx="3" className="cp-pdebug-seg-track" />
                                {svgBars.map((bar) => (
                                  <rect
                                    key={bar.key}
                                    x={bar.x}
                                    y="0"
                                    width={bar.w}
                                    height="6"
                                    className={`cp-pdebug-seg is-${bar.key}`}
                                  />
                                ))}
                              </svg>
                              <div className="cp-pdebug-legend cp-tabular">
                                {segs.map((seg) => (
                                  <span key={seg.key} className={`cp-pdebug-leg-pill is-${seg.key}`}>
                                    {`${english ? seg.label_en : seg.label_zh} ${seg.tokens.toLocaleString()} (${seg.pct}%)`}
                                  </span>
                                ))}
                              </div>
                              {(cs?.headroom_guard_triggered || cs?.tools_pruned_reason) && (
                                <p className="cp-pdebug-guard-note" data-testid="prompt-debug-guard-note">
                                  {cs?.headroom_guard_triggered
                                    ? label(
                                        `余量保护已触发（${cs.tools_pruned_reason || "headroom_guard"}）：已自动裁剪工具 Schema 以保证输出余量（${cs.output_limit ?? 0} tok）。`,
                                        `Headroom guard triggered (${cs.tools_pruned_reason || "headroom_guard"}): pruned tool schemas to preserve output budget (${cs.output_limit ?? 0} tok).`,
                                      )
                                    : label(
                                        `工具裁剪策略：${cs?.tools_pruned_reason}`,
                                        `Tool pruning policy: ${cs?.tools_pruned_reason}`,
                                      )}
                                </p>
                              )}
                            </section>

                            {/* 3. Real System Prompt */}
                            {promptDebug.system_prompt && (
                              <details className="cp-pdebug-section" open data-testid="prompt-debug-system">
                                <summary className="cp-pdebug-section-head">
                                  <strong>{label("System Prompt · 实际发送指令", "System Prompt · Actual Sent")}</strong>
                                  <span className="cp-pdebug-sec-meta">
                                    <span className="ia-inspector-chip cp-tabular">
                                      {`${promptDebug.system_prompt.tokens.toLocaleString()} tok`}
                                    </span>
                                  </span>
                                </summary>
                                <div className="cp-pdebug-section-body">
                                  <div className="cp-pdebug-code-actions">
                                    <small className="cp-tabular">
                                      {`${promptDebug.system_prompt.full_chars ?? promptDebug.system_prompt.text.length} chars`}
                                      {promptDebug.system_prompt.truncated
                                        ? label("（已按 120KB 预算截断）", " (truncated to 120KB budget)")
                                        : ""}
                                    </small>
                                    <button
                                      type="button"
                                      className="cp-pdebug-mini-btn"
                                      onClick={() =>
                                        void copyDebugText("sys", promptDebug.system_prompt?.text || "")
                                      }
                                    >
                                      {copiedKey === "sys"
                                        ? label("已复制", "Copied")
                                        : copyFailedKey === "sys"
                                          ? label("复制失败", "Copy failed")
                                          : label("复制", "Copy")}
                                    </button>
                                  </div>
                                  <pre className="cp-pdebug-pre">{promptDebug.system_prompt.text}</pre>
                                </div>
                              </details>
                            )}

                            {/* 4. Injected & Filtered Memories */}
                            {promptDebug.memories && (
                              <details className="cp-pdebug-section" open data-testid="prompt-debug-memories">
                                <summary className="cp-pdebug-section-head">
                                  <strong>
                                    {label(
                                      `注入记忆 · ${promptDebug.memories.injected_count} 条命中`,
                                      `Injected Memories · ${promptDebug.memories.injected_count} hit`,
                                    )}
                                  </strong>
                                  <span className="cp-pdebug-sec-meta">
                                    {promptDebug.memories.filtered_out_count > 0 && (
                                      <span className="ia-inspector-chip cp-tabular">
                                        {label(
                                          `滤除 ${promptDebug.memories.filtered_out_count} 条`,
                                          `Filtered ${promptDebug.memories.filtered_out_count}`,
                                        )}
                                      </span>
                                    )}
                                  </span>
                                </summary>
                                <div className="cp-pdebug-section-body">
                                  {evictError && (
                                    <p className="ia-trace-error" role="alert">
                                      {evictError}
                                    </p>
                                  )}
                                  {promptDebug.memories.injected.length > 0 ? (
                                    <ul className="cp-prompt-block-list">
                                      {promptDebug.memories.injected.map((mem, idx) => {
                                        const memId = parseNumericMemoryId(
                                          mem.memory_id != null ? String(mem.memory_id) : null,
                                        );
                                        const isEvicted = memId != null && evictedIds.has(memId);
                                        const isEvicting = memId != null && evictingIds.has(memId);
                                        return (
                                          <li
                                            key={`${mem.memory_id ?? idx}:${idx}`}
                                            className={`cp-prompt-block-row is-layer1${isEvicted ? " is-evicted" : ""}`}
                                          >
                                            <div className="cp-prompt-item-copy">
                                              <div className="cp-prompt-item-tags">
                                                {typeof mem.score === "number" && (
                                                  <small className="cp-tabular cp-prompt-score">
                                                    {`score ${mem.score.toFixed(2)}`}
                                                  </small>
                                                )}
                                                <span className={`cp-prompt-kind-pill is-${mem.tier || "long_term"}`}>
                                                  {mem.mtype}
                                                </span>
                                              </div>
                                              <span className="cp-prompt-block-label">{mem.content}</span>
                                            </div>
                                            {memId != null && (
                                              <div className="cp-prompt-item-right">
                                                <button
                                                  type="button"
                                                  className="cp-prompt-evict-btn"
                                                  data-testid={`evict-memory-${memId}`}
                                                  disabled={isEvicting || isEvicted}
                                                  onClick={() => void handleEvictMemory(memId)}
                                                >
                                                  <Trash2 size={11} aria-hidden="true" />
                                                  <span>
                                                    {isEvicted
                                                      ? label("已移出", "Evicted")
                                                      : isEvicting
                                                        ? label("移出中…", "Evicting…")
                                                        : label("驱逐", "Evict")}
                                                  </span>
                                                </button>
                                              </div>
                                            )}
                                          </li>
                                        );
                                      })}
                                    </ul>
                                  ) : (
                                    <p className="ia-inspector-empty">
                                      {label("本轮未注入长期记忆。", "No long-term memories injected this turn.")}
                                    </p>
                                  )}
                                  {promptDebug.memories.filtered_out_count > 0 && (
                                    <details className="cp-pdebug-subdetails">
                                      <summary>
                                        {label(
                                          `查看被相似度阈值${promptDebug.memories.filtered_threshold != null ? ` (<${promptDebug.memories.filtered_threshold})` : ""} 过滤的 ${promptDebug.memories.filtered_out_count} 条记忆`,
                                          `View ${promptDebug.memories.filtered_out_count} filtered memories${promptDebug.memories.filtered_threshold != null ? ` (<${promptDebug.memories.filtered_threshold})` : ""}`,
                                        )}
                                      </summary>
                                      <ul className="cp-prompt-skipped-list">
                                        {(promptDebug.memories.filtered_samples || []).map((fm, i) => (
                                          <li key={`${fm.memory_id ?? i}:${i}`} className="cp-prompt-skipped-row">
                                            <div className="cp-prompt-skipped-copy">
                                              <strong>{fm.mtype}</strong>
                                              <small>{fm.content}</small>
                                            </div>
                                            {typeof fm.score === "number" && (
                                              <span className="cp-prompt-saved-tok cp-tabular">
                                                {fm.score.toFixed(2)}
                                              </span>
                                            )}
                                          </li>
                                        ))}
                                      </ul>
                                    </details>
                                  )}
                                </div>
                              </details>
                            )}

                            {/* 5. Mounted Tool Schemas */}
                            {promptDebug.tools && (
                              <details className="cp-pdebug-section" open data-testid="prompt-debug-tools">
                                <summary className="cp-pdebug-section-head">
                                  <strong>
                                    {label(
                                      `挂载工具 Schemas · ${promptDebug.tools.active_count} / ${promptDebug.tools.total_available_count} 已激活`,
                                      `Mounted Tools · ${promptDebug.tools.active_count} / ${promptDebug.tools.total_available_count} active`,
                                    )}
                                  </strong>
                                  <span className="ia-inspector-chip cp-tabular">
                                    {`${promptDebug.tools.tokens.toLocaleString()} tok`}
                                  </span>
                                </summary>
                                <div className="cp-pdebug-section-body">
                                  <div className="cp-prompt-tool-pills">
                                    {promptDebug.tools.active_names.length > 0 ? (
                                      promptDebug.tools.active_names.map((name) => (
                                        <code key={name} className="cp-prompt-tool-chip is-active">
                                          {name}
                                        </code>
                                      ))
                                    ) : (
                                      <span className="ia-inspector-empty">
                                        {label("本轮未挂载原生工具。", "No native tools mounted this turn.")}
                                      </span>
                                    )}
                                    {promptDebug.tools.skipped_count > 0 && (
                                      <span className="cp-prompt-tool-chip is-muted cp-tabular">
                                        {label(
                                          `+${promptDebug.tools.skipped_count} 未挂载${promptDebug.tools.saved_tokens_est ? `（节省 ~${promptDebug.tools.saved_tokens_est.toLocaleString()} tok）` : ""}`,
                                          `+${promptDebug.tools.skipped_count} pruned${promptDebug.tools.saved_tokens_est ? ` (~${promptDebug.tools.saved_tokens_est.toLocaleString()} tok saved)` : ""}`,
                                        )}
                                      </span>
                                    )}
                                  </div>
                                </div>
                              </details>
                            )}

                            {/* 6. History Turns */}
                            {promptDebug.history && (
                              <details className="cp-pdebug-section" data-testid="prompt-debug-history">
                                <summary className="cp-pdebug-section-head">
                                  <strong>
                                    {label(
                                      `历史对话上下文 · ${promptDebug.history.turn_count} 轮${promptDebug.history.collapsed_earlier_count ? `（折叠 ${promptDebug.history.collapsed_earlier_count} 轮）` : ""}`,
                                      `Conversation History · ${promptDebug.history.turn_count} turns${promptDebug.history.collapsed_earlier_count ? ` (${promptDebug.history.collapsed_earlier_count} collapsed)` : ""}`,
                                    )}
                                  </strong>
                                </summary>
                                <div className="cp-pdebug-section-body">
                                  {(promptDebug.history.turns || []).length > 0 ? (
                                    <ul className="cp-prompt-block-list">
                                      {(promptDebug.history.turns || []).map((ht, idx) => (
                                        <li key={idx} className="cp-prompt-block-row">
                                          <span className="cp-prompt-block-label">
                                            <code className="cp-pdebug-role-tag">{ht.role}</code> {ht.preview}
                                          </span>
                                          <span className="cp-prompt-block-tok cp-tabular">{`${ht.chars}c`}</span>
                                        </li>
                                      ))}
                                    </ul>
                                  ) : (
                                    <p className="ia-inspector-empty">
                                      {label("首轮对话，暂无前置历史。", "First turn — no prior history.")}
                                    </p>
                                  )}
                                </div>
                              </details>
                            )}

                            {/* 7. ReAct Steps Replay */}
                            {!!promptDebug.react_steps?.length && (
                              <details className="cp-pdebug-section" data-testid="prompt-debug-react">
                                <summary className="cp-pdebug-section-head">
                                  <strong>
                                    {label(
                                      `ReAct 工具调用回放 · ${promptDebug.react_steps.length} 步`,
                                      `ReAct Tool Replay · ${promptDebug.react_steps.length} steps`,
                                    )}
                                  </strong>
                                </summary>
                                <div className="cp-pdebug-section-body">
                                  <ul className="cp-prompt-block-list">
                                    {promptDebug.react_steps.map((st, idx) => (
                                      <li key={`${st.step}:${idx}`} className="cp-prompt-block-row">
                                        <span className="cp-prompt-block-label">
                                          <code className="cp-pdebug-role-tag">{`#${st.step} ${st.tool_name}`}</code>{" "}
                                          {st.result_preview || st.args_preview || st.status}
                                        </span>
                                        {typeof st.duration_ms === "number" && (
                                          <span className="cp-prompt-block-tok cp-tabular">
                                            {formatDuration(st.duration_ms)}
                                          </span>
                                        )}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              </details>
                            )}

                            {/* 8. Raw Redacted Debug Payload */}
                            <details
                              className="cp-pdebug-section"
                              data-testid="prompt-debug-raw-json"
                              onToggle={(e) => setShowRawJson((e.currentTarget as HTMLDetailsElement).open)}
                            >
                              <summary className="cp-pdebug-section-head">
                                <strong>{label("原始脱敏 Debug Payload (JSON)", "Raw Redacted Debug Payload (JSON)")}</strong>
                                {typeof promptDebug.payload_bytes === "number" && (
                                  <span className="ia-inspector-chip cp-tabular">
                                    {`${(promptDebug.payload_bytes / 1024).toFixed(1)} KB`}
                                  </span>
                                )}
                              </summary>
                              {showRawJson && (
                                <div className="cp-pdebug-section-body">
                                  <pre className="cp-pdebug-pre">
                                    {JSON.stringify(promptDebug, null, 2)}
                                  </pre>
                                </div>
                              )}
                            </details>

                            <p className="cp-pdebug-foot-note cp-tabular">
                              {label(
                                `Payload ${typeof promptDebug.payload_bytes === "number" ? (promptDebug.payload_bytes / 1024).toFixed(1) : "—"} KB / 120 KB 上限 · API Key 与 Token 已脱敏`,
                                `Payload ${typeof promptDebug.payload_bytes === "number" ? (promptDebug.payload_bytes / 1024).toFixed(1) : "—"} KB / 120 KB cap · API keys & tokens redacted`,
                              )}
                            </p>
                          </>
                        );
                      })()}
                    </div>
                  ) : snapshot ? (
                    <>
                      <section className="cp-prompt-budget-card" data-testid="prompt-token-bar">
                        <div className="cp-prompt-budget-head">
                          <strong>{label("本轮上下文 Token 构成", "Turn Context Token Budget")}</strong>
                          <span className="cp-tabular cp-prompt-total-tok">
                            {`${totalTokens} tok`}
                          </span>
                        </div>
                        <progress
                          className="cp-prompt-token-meter"
                          value={prefixTokens}
                          max={Math.max(1, totalTokens)}
                          aria-label={label("Layer 0 稳定前缀占比", "Layer 0 stable prefix ratio")}
                        />
                        <div className="cp-prompt-budget-legend cp-tabular">
                          <span className="is-l0">
                            {label(`Layer 0 稳定前缀 ${prefixTokens} tok`, `Layer 0 Prefix ${prefixTokens} tok`)}
                          </span>
                          <span className="is-l1">
                            {label(`Layer 1 动态注入 ${layer1Tokens} tok`, `Layer 1 Injected ${layer1Tokens} tok`)}
                          </span>
                          {totalSavedTokens > 0 && (
                            <span className="is-saved">
                              {label(`跳过节省 ${totalSavedTokens} tok`, `Saved ${totalSavedTokens} tok`)}
                            </span>
                          )}
                        </div>
                      </section>

                      <section className="ia-inspector-section cp-prompt-layer-card" data-testid="prompt-layer0-section">
                        <div className="cp-prompt-section-head">
                          <h3>{label("Layer 0 · 稳定前缀与 KV-Cache", "Layer 0 · Stable Prefix & KV-Cache")}</h3>
                          <span className="cp-prompt-cache-pill cp-tabular">
                            {cacheHitPct
                              ? `${label("缓存命中", "Cache Hit")} ${cacheHitPct}${cachedTokText}`
                              : label("KV-Cache 稳定前缀", "Cache-Stable Prefix")}
                          </span>
                        </div>
                        {snapshot.prefix_sha256 && (
                          <p className="cp-prompt-hash-line cp-tabular">
                            {label("前缀指纹：", "Prefix SHA: ")}
                            <code>{snapshot.prefix_sha256.slice(0, 12)}</code>
                          </p>
                        )}
                        {layer0Blocks.length > 0 ? (
                          <ul className="cp-prompt-block-list">
                            {layer0Blocks.map((block, idx) => (
                              <li key={`${block.kind}:${idx}`} className="cp-prompt-block-row">
                                <span className="cp-prompt-block-label">{block.label}</span>
                                <span className="cp-prompt-block-tok cp-tabular">{`${block.tokens} tok`}</span>
                              </li>
                            ))}
                          </ul>
                        ) : (
                          <p className="ia-inspector-empty">
                            {label("已启用默认系统稳定前缀。", "Default stable system prefix active.")}
                          </p>
                        )}
                      </section>

                      <section className="ia-inspector-section cp-prompt-layer-card" data-testid="prompt-layer1-section">
                        <div className="cp-prompt-section-head">
                          <h3>{label("Layer 1 · 本轮按需注入项", "Layer 1 · Injected Context")}</h3>
                          <span className="ia-inspector-chip cp-tabular">{layer1Items.length}</span>
                        </div>

                        {evictError && (
                          <p className="ia-trace-error" role="alert">
                            {evictError}
                          </p>
                        )}

                        {layer1Items.length > 0 ? (
                          <ul className="cp-prompt-block-list">
                            {layer1Items.map((item, idx) => {
                              const memId =
                                item.kind === "semantic_memory"
                                  ? parseNumericMemoryId(item.source_id)
                                  : null;
                              const isEvicted = memId != null && evictedIds.has(memId);
                              const isEvicting = memId != null && evictingIds.has(memId);
                              return (
                                <li
                                  key={`${item.kind}:${item.source_id ?? idx}:${idx}`}
                                  className={`cp-prompt-block-row is-layer1${isEvicted ? " is-evicted" : ""}`}
                                >
                                  <div className="cp-prompt-item-copy">
                                    <div className="cp-prompt-item-tags">
                                      <span className={`cp-prompt-kind-pill is-${item.tier || item.kind}`}>
                                        {formatLayer1KindTag(item, english)}
                                      </span>
                                      {item.pinned && (
                                        <span className="cp-prompt-pin-pill">
                                          <Pin size={10} aria-hidden="true" />
                                          {label("常驻", "Pinned")}
                                        </span>
                                      )}
                                      {typeof item.score === "number" && item.kind === "semantic_memory" && (
                                        <small className="cp-tabular cp-prompt-score">
                                          {`${Math.round(item.score * 100)}%`}
                                        </small>
                                      )}
                                    </div>
                                    <span className="cp-prompt-block-label">{item.label}</span>
                                  </div>
                                  <div className="cp-prompt-item-right">
                                    <span className="cp-prompt-block-tok cp-tabular">{`${item.tokens} tok`}</span>
                                    {memId != null && (
                                      <button
                                        type="button"
                                        className="cp-prompt-evict-btn"
                                        data-testid={`evict-memory-${memId}`}
                                        disabled={isEvicting || isEvicted}
                                        onClick={() => void handleEvictMemory(memId)}
                                        title={label("立即从记忆库移出该条记忆", "Evict this memory from store")}
                                      >
                                        <Trash2 size={11} aria-hidden="true" />
                                        <span>
                                          {isEvicted
                                            ? label("已移出", "Evicted")
                                            : isEvicting
                                              ? label("移出中…", "Evicting…")
                                              : label("移出", "Evict")}
                                        </span>
                                      </button>
                                    )}
                                  </div>
                                </li>
                              );
                            })}
                          </ul>
                        ) : (
                          <p className="ia-inspector-empty">
                            {label(
                              "本轮为纯粹轻量化对话，未注入额外动态上下文。",
                              "Lightweight turn — no extra dynamic Layer 1 blocks injected.",
                            )}
                          </p>
                        )}
                      </section>

                      {(layer2Tools.length > 0 || layer2Pulls.length > 0) && (
                        <section className="ia-inspector-section cp-prompt-layer-card">
                          <h3>{label("Layer 2 · 按需工具箱 (Pull)", "Layer 2 · On-Demand Pull Tools")}</h3>
                          <div className="cp-prompt-tool-pills">
                            {layer2Tools.map((tool) => (
                              <code key={tool} className="cp-prompt-tool-chip">
                                {tool}
                              </code>
                            ))}
                          </div>
                          {layer2Pulls.length > 0 && (
                            <ul className="cp-prompt-block-list">
                              {layer2Pulls.map((pull, idx) => (
                                <li key={`${pull.tool || pull.name || idx}:${idx}`} className="cp-prompt-block-row">
                                  <span className="cp-prompt-block-label">
                                    {pull.tool || pull.name || `tool #${idx + 1}`}
                                    {pull.summary ? ` · ${pull.summary}` : ""}
                                  </span>
                                  {typeof pull.tokens === "number" && (
                                    <span className="cp-prompt-block-tok cp-tabular">{`${pull.tokens} tok`}</span>
                                  )}
                                </li>
                              ))}
                            </ul>
                          )}
                        </section>
                      )}

                      <details
                        className="cp-prompt-skipped"
                        data-testid="prompt-skipped-section"
                      >
                        <summary>
                          <span>
                            {label(
                              `按意图智能跳过项 (${skippedBlocks.length})`,
                              `Skipped by intent gating (${skippedBlocks.length})`,
                            )}
                          </span>
                          {totalSavedTokens > 0 && (
                            <small className="cp-tabular">
                              {label(`节省 ~${totalSavedTokens} tok`, `Saved ~${totalSavedTokens} tok`)}
                            </small>
                          )}
                        </summary>
                        {skippedBlocks.length > 0 ? (
                          <ul className="cp-prompt-skipped-list">
                            {skippedBlocks.map((block, idx) => (
                              <li
                                key={`${block.kind}:${block.source_id ?? idx}:${idx}`}
                                className="cp-prompt-skipped-row"
                                data-testid={`skipped-block-${block.kind}`}
                              >
                                <div className="cp-prompt-skipped-copy">
                                  <strong>{block.label}</strong>
                                  <small>{formatSkipReason(block, english)}</small>
                                </div>
                                <span className="cp-prompt-saved-tok cp-tabular">
                                  {`-${block.saved_tokens} tok`}
                                </span>
                              </li>
                            ))}
                          </ul>
                        ) : (
                          <p className="ia-inspector-empty">
                            {label("本轮没有被门控跳过的候选项。", "No candidate blocks were skipped on this turn.")}
                          </p>
                        )}
                      </details>
                    </>
                  ) : (
                    <p className="ia-inspector-empty">
                      {label(
                        "该历史回复暂未记录渐进式 Prompt 拼装快照；发送新消息后可实时透视 Layer 0 缓存前缀、Layer 1 注入记忆与智能跳过项。",
                        "No progressive prompt assembly snapshot stored on this historical reply. New turns record Layer 0 prefix cache, Layer 1 memories, and intent-gated skips automatically.",
                      )}
                    </p>
                  )}
                </>
              ) : (
                <p className="ia-inspector-empty">
                  {label(
                    "发送对话或点击任意助手回复底部的「查看当轮 Prompt ↗」，即可透视本轮实际拼装的 Prompt 上下文与跳过项。",
                    'Send a message or click "View turn Prompt ↗" on any assistant reply to inspect its assembled context and skipped items.',
                  )}
                </p>
              )}
            </div>
          )}

          {effectiveTab === "trace" && (
            <div className="ia-inspector-pane" data-testid="execution-trace-pane">
              {inspectedMessage ? (
                <>
                  <div className="ia-trace-grid">
                    <div className="ia-trace-stat">
                      <span>{label("追踪 / 消息", "Trace / Message")}</span>
                      <strong className="cp-tabular">
                        {inspectedMessage.trace?.trace_short_code
                          ? `${inspectedMessage.trace.trace_short_code} · #${inspectedMessage.id}`
                          : `#${inspectedMessage.id}`}
                      </strong>
                    </div>
                    <div className="ia-trace-stat">
                      <span>{label("前缀缓存命中", "Prefix Cache")}</span>
                      <strong className="cp-tabular">
                        {cacheHitPct ? `${cacheHitPct}${cachedTokText}` : "—"}
                      </strong>
                    </div>
                    <div className="ia-trace-stat">
                      <span>{label("模型 · 状态", "Model · Status")}</span>
                      <strong className="cp-tabular">
                        {(modelName || label("未记录", "Not recorded")) +
                          " · " +
                          statusText(inspectedMessage.status)}
                      </strong>
                    </div>
                    <div className="ia-trace-stat">
                      <span>{label("总耗时 / TTFT", "Elapsed / TTFT")}</span>
                      <strong className="cp-tabular">
                        {formatDuration(elapsedMs)}
                        {ttftMs != null ? ` / ${formatDuration(ttftMs)}` : ""}
                      </strong>
                    </div>
                  </div>

                  {(inspectedMessage.trace?.error_kind || inspectedMessage.error) && (
                    <div role="alert" className="ia-trace-error">
                      {inspectedMessage.trace?.error_kind && (
                        <strong className="cp-tabular">{inspectedMessage.trace.error_kind}</strong>
                      )}
                      {inspectedMessage.error && <p>{inspectedMessage.error}</p>}
                    </div>
                  )}

                  <section className="ia-inspector-section">
                    <h3>{label("OTel 调用树与执行时间线", "OTel Span Tree & Timeline")}</h3>
                    {spanTreeNodes.length > 0 ? (
                      <GenAISpanTree
                        shortCode={traceShortCode}
                        otelTraceId={
                          activeHydrated?.otelTraceId ?? inspectedMessage.trace?.otel_trace_id
                        }
                        spans={spanTreeNodes}
                        totalDurationMs={elapsedMs}
                        totalCostCny={activeHydrated?.costCny ?? null}
                        cacheHitRate={prefixCache?.cache_hit_rate ?? null}
                        cacheSavingsCny={prefixCache?.cache_savings_cny ?? null}
                        compact
                        locale={english ? "en" : "zh-CN"}
                        onExportOtlp={
                          canInspectOtel
                            ? async () => {
                                if (traceDbId) {
                                  try {
                                    const payload = await api.get(
                                      `/observatory/traces/${traceDbId}/otlp`,
                                    );
                                    triggerOtlpDownload(
                                      `${traceShortCode || "trace"}-otlp.json`,
                                      payload,
                                    );
                                    return;
                                  } catch {
                                    // Fall back to client bundle below.
                                  }
                                }
                                triggerOtlpDownload(
                                  `${traceShortCode || "trace"}-otlp.json`,
                                  buildClientOtlpBundle(
                                    traceShortCode,
                                    activeHydrated?.otelTraceId ??
                                      inspectedMessage.trace?.otel_trace_id,
                                    spanTreeNodes,
                                  ),
                                );
                              }
                            : undefined
                        }
                      />
                    ) : inspectedMessage.trace?.stage ? (
                      <p className="ia-inspector-empty">{inspectedMessage.trace.stage}</p>
                    ) : (
                      <p className="ia-inspector-empty">
                        {label(
                          "该历史回复仅保留基础元数据，实时流式回复将自动记录阶段耗时。",
                          "Only base metadata is stored for this reply; live streamed replies record step timings automatically.",
                        )}
                      </p>
                    )}
                  </section>

                  {inspectedMessage.trace?.reasoning && (
                    <details className="ia-trace-reasoning">
                      <summary>{label("推理过程摘要", "Reasoning summary")}</summary>
                      <p>{inspectedMessage.trace.reasoning}</p>
                    </details>
                  )}

                  {!!inspectedMessage.sources?.length && (
                    <section className="ia-inspector-section">
                      <h3>{label("检索引用", "Retrieved references")}</h3>
                      <ul className="ia-inspector-sources">
                        {inspectedMessage.sources.map((source, idx) => (
                          <li key={source.kind + ":" + source.id + ":" + idx}>
                            <strong>{source.label}</strong>
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}
                </>
              ) : (
                <p className="ia-inspector-empty">
                  {label(
                    "选择一条助手回复查看执行轨迹、模型与耗时明细。",
                    "Select an assistant reply to inspect its execution trace, model, and timing.",
                  )}
                </p>
              )}

              <footer className="ia-inspector-foot">
                <Link to="/settings?tab=diagnostics" className="ia-inspector-link">
                  <Icon name="settings" size={14} />
                  <span>
                    {label("前往运行诊断与 OTel 链路", "Runtime Diagnostics & OTel Trace")}
                  </span>
                  <Icon name="arrow-right" size={14} />
                </Link>
              </footer>
            </div>
          )}
        </div>
      </aside>
    </>
  );
}

export default ContextInspector;
