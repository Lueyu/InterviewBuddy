import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Code2,
  Cpu,
  Database,
  Globe,
  Layers,
  Loader2,
  Sparkles,
  Terminal,
  Wrench,
} from "lucide-react";
import type {
  ProcessMeta,
  ProcessTimelineItem,
  ProcessTimelineToolItem,
} from "../../api/client";
import type { Message } from "./model";

const TOOL_LABELS: Record<string, [string, string]> = {
  describe_capabilities: ["检查可用能力", "Inspect capabilities"],
  get_settings: ["读取配置状态", "Read settings"],
  propose_settings_patch: ["准备配置调整", "Prepare settings change"],
  query_resources: ["检索个人资料", "Search resources"],
  get_resource: ["读取资料详情", "Read resource"],
  propose_resource_change: ["准备资料变更", "Prepare resource change"],
  search_knowledge: ["检索知识库", "Search library"],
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

function resolveToolTitle(item: ProcessTimelineToolItem, english: boolean): string {
  if (english && item.title_en) return item.title_en;
  if (!english && item.title_zh) return item.title_zh;
  const known = TOOL_LABELS[item.tool];
  if (known) return english ? known[1] : known[0];
  if (item.tool.startsWith("render_")) return english ? "Render teaching visual" : "生成教学图解";
  return english ? "Invoke tool" : "调用辅助工具";
}

function normalizeToolStatus(raw?: string, ok?: boolean): "running" | "done" | "error" | "pending_approval" {
  const s = (raw || "").toLowerCase();
  if (s === "running" || s === "started" || s === "pending") return "running";
  if (s === "pending_approval") return "pending_approval";
  if (s === "error" || s === "failed" || s === "rejected" || ok === false) return "error";
  return "done";
}

function ToolGlyph({ tool }: { tool: string }) {
  const size = 13;
  if (tool.startsWith("code_") || tool === "deep_dive_project_source") {
    return <Code2 size={size} aria-hidden="true" />;
  }
  if (tool === "search_knowledge" || tool === "search_bank") {
    return <BookOpen size={size} aria-hidden="true" />;
  }
  if (tool === "web_search") {
    return <Globe size={size} aria-hidden="true" />;
  }
  if (tool === "run_readonly_command" || tool === "sandbox_run") {
    return <Terminal size={size} aria-hidden="true" />;
  }
  if (tool === "query_resources" || tool === "get_resource" || tool === "get_user_memory") {
    return <Database size={size} aria-hidden="true" />;
  }
  if (tool.startsWith("render_")) {
    return <Sparkles size={size} aria-hidden="true" />;
  }
  if (tool === "run_workflow" || tool === "load_skill") {
    return <Layers size={size} aria-hidden="true" />;
  }
  return <Wrench size={size} aria-hidden="true" />;
}

interface LegacyReactStep {
  tool?: string;
  tool_name?: string;
  status?: string;
  ok?: boolean;
  round?: number;
  elapsed_ms?: number | null;
  duration_ms?: number | null;
  args_summary?: string;
  arguments_preview?: string;
  result_summary?: string;
  result_preview?: string;
  error_code?: string | null;
}

export function resolveTimelineData(message: Message): {
  items: ProcessTimelineItem[];
  meta: ProcessMeta;
} {
  const direct = message.process_timeline ?? message.trace?.process_timeline;
  const directMeta = message.process_meta ?? message.trace?.process_meta ?? null;

  if (Array.isArray(direct) && direct.length > 0) {
    const toolItems = direct.filter((it): it is ProcessTimelineToolItem => it.kind === "tool");
    const thoughtItems = direct.filter((it) => it.kind === "thought");
    const meta: ProcessMeta = {
      total_ms: directMeta?.total_ms ?? message.trace?.totalMs ?? message.trace?.duration_ms ?? undefined,
      thinking_ms:
        directMeta?.thinking_ms ??
        thoughtItems.reduce((acc, it) => acc + (typeof it.elapsed_ms === "number" ? it.elapsed_ms : 0), 0),
      tool_count: directMeta?.tool_count ?? toolItems.length,
      error_count:
        directMeta?.error_count ??
        toolItems.filter((it) => normalizeToolStatus(it.status) === "error").length,
      has_thought: directMeta?.has_thought ?? thoughtItems.length > 0,
    };
    return { items: direct, meta };
  }

  // Graceful fallback for streaming turns before first timeline snapshot or legacy persisted messages
  const items: ProcessTimelineItem[] = [];
  const reasoning = message.trace?.reasoning?.trim();
  if (reasoning) {
    items.push({
      id: "legacy:thought",
      kind: "thought",
      round: 1,
      status: message.status === "generating" ? "streaming" : "done",
      text: reasoning,
      elapsed_ms: message.trace?.totalMs ?? undefined,
    });
  }

  const reactRaw = (message.trace?.agent_react as { steps?: LegacyReactStep[] } | undefined)?.steps;
  const liveRaw = message.trace?.live_tool_steps as LegacyReactStep[] | undefined;
  const fallbackSteps = Array.isArray(liveRaw) && liveRaw.length > 0
    ? liveRaw
    : Array.isArray(reactRaw) && reactRaw.length > 0
      ? reactRaw
      : [];

  fallbackSteps.forEach((st, idx) => {
    const toolName = st.tool || st.tool_name || "tool";
    const ms = st.elapsed_ms ?? st.duration_ms ?? null;
    const status = normalizeToolStatus(st.status, st.ok);
    items.push({
      id: `legacy:tool:${idx}`,
      kind: "tool",
      round: st.round ?? 1,
      tool: toolName,
      args_summary: st.args_summary || st.arguments_preview || "",
      status,
      elapsed_ms: ms,
      result_summary: st.result_summary || st.result_preview || "",
      error_code: st.error_code ?? null,
    });
  });

  const toolItems = items.filter((it): it is ProcessTimelineToolItem => it.kind === "tool");
  const meta: ProcessMeta = {
    total_ms: directMeta?.total_ms ?? message.trace?.totalMs ?? message.trace?.duration_ms ?? undefined,
    thinking_ms: directMeta?.thinking_ms ?? undefined,
    tool_count: toolItems.length,
    error_count: toolItems.filter((it) => normalizeToolStatus(it.status) === "error").length,
    has_thought: Boolean(reasoning),
  };
  return { items, meta };
}

function stageLabel(stage: string | undefined, english: boolean): string {
  const s = (stage || "").trim().toLowerCase();
  if (!s) return english ? "Thinking & verifying" : "正在思考与查证";
  if (s.includes("tool") || s.includes("search") || s.includes("code")) {
    return english ? "Running verification tools" : "正在调用工具查证";
  }
  if (s.includes("context") || s.includes("memory") || s.includes("source")) {
    return english ? "Gathering context" : "正在整理上下文";
  }
  if (s.includes("stream") || s.includes("answer") || s.includes("draft")) {
    return english ? "Writing response" : "正在组织回答";
  }
  return english ? "Thinking & verifying" : "正在思考与查证";
}

export interface ProcessTimelineProps {
  message: Message;
  english?: boolean;
  fallbackStageLabel?: string;
}

export function ProcessTimeline({
  message,
  english = false,
  fallbackStageLabel,
}: ProcessTimelineProps) {
  const isGenerating = message.status === "generating";
  const { items, meta } = useMemo(() => resolveTimelineData(message), [message]);

  // Auto-expanded while generating; auto-collapsed once finished (user toggle always wins)
  const [userToggled, setUserToggled] = useState<boolean | null>(null);
  const prevGeneratingRef = useRef<boolean>(isGenerating);
  const [liveElapsedMs, setLiveElapsedMs] = useState<number>(0);
  const mountTsRef = useRef<number>(Date.now());

  useEffect(() => {
    if (prevGeneratingRef.current && !isGenerating) {
      // Transitioned generating -> completed: auto-collapse unless user manually interacted after finish
      setUserToggled(false);
    } else if (!prevGeneratingRef.current && isGenerating) {
      mountTsRef.current = Date.now();
      setLiveElapsedMs(0);
      setUserToggled(null);
    }
    prevGeneratingRef.current = isGenerating;
  }, [isGenerating]);

  useEffect(() => {
    if (!isGenerating) return;
    const tick = () => {
      const base = meta.total_ms ?? message.trace?.totalMs ?? 0;
      const wall = Date.now() - mountTsRef.current;
      setLiveElapsedMs(Math.max(base, wall));
    };
    tick();
    const id = setInterval(tick, 250);
    return () => clearInterval(id);
  }, [isGenerating, meta.total_ms, message.trace?.totalMs]);

  const expanded = userToggled !== null ? userToggled : isGenerating;

  // Hide completely on finished messages that genuinely have neither thought nor tools
  if (!isGenerating && items.length === 0) {
    return null;
  }

  const toolItems = items.filter((it): it is ProcessTimelineToolItem => it.kind === "tool");
  const doneTools = toolItems.filter((it) => normalizeToolStatus(it.status) !== "running").length;
  const totalTools = toolItems.length;
  const errorCount = meta.error_count ?? toolItems.filter((it) => normalizeToolStatus(it.status) === "error").length;

  const displayMs = isGenerating
    ? liveElapsedMs
    : meta.total_ms ?? meta.thinking_ms ?? message.trace?.totalMs ?? message.trace?.duration_ms;
  const formattedTotal = formatDuration(displayMs);

  const label = (zh: string, en: string) => (english ? en : zh);

  const headerTitle = (() => {
    if (isGenerating) {
      const base = fallbackStageLabel || stageLabel(message.trace?.stage, english);
      const parts: string[] = [base];
      if (formattedTotal) parts.push(formattedTotal);
      if (totalTools > 0) {
        parts.push(
          english
            ? `${doneTools}/${totalTools} steps`
            : `已完成 ${doneTools}/${totalTools} 步`,
        );
      }
      return parts.join(" · ");
    }

    const parts: string[] = [];
    if (meta.has_thought) {
      const thinkDur = formatDuration(meta.thinking_ms || displayMs);
      parts.push(
        thinkDur
          ? label(`已思考 ${thinkDur}`, `Thought for ${thinkDur}`)
          : label("已完成深度思考", "Deep thinking"),
      );
    }
    if (totalTools > 0) {
      parts.push(
        label(`调用 ${totalTools} 个工具`, `${totalTools} tool ${totalTools > 1 ? "calls" : "call"}`),
      );
    }
    if (!parts.length) {
      parts.push(label("查看处理过程", "View process"));
    }
    return parts.join(" · ");
  })();

  const toggleHint = expanded
    ? label("收起过程", "Collapse")
    : label("展开详情", "Details");

  return (
    <section
      className={`cp-ptl${isGenerating ? " is-streaming" : " is-settled"}${expanded ? " is-open" : ""}`}
      data-testid={isGenerating ? "process-timeline-live" : "process-timeline"}
      data-state={isGenerating ? "streaming" : "settled"}
      aria-label={label("思考与工具调用过程", "Thinking and tool execution timeline")}
    >
      <button
        type="button"
        className="cp-ptl-header"
        data-testid="process-timeline-toggle"
        aria-expanded={expanded}
        onClick={() => setUserToggled(!expanded)}
      >
        <span className="cp-ptl-header-left">
          <span className={`cp-ptl-lead-icon${isGenerating ? " is-spinning" : ""}`} aria-hidden="true">
            {isGenerating ? <Loader2 size={14} /> : <Cpu size={14} />}
          </span>
          <span className="cp-ptl-header-title cp-tabular">{headerTitle}</span>
          {!isGenerating && errorCount > 0 && (
            <span className="cp-ptl-error-pill" data-testid="process-timeline-error-count">
              <AlertCircle size={11} aria-hidden="true" />
              <span>{label(`${errorCount} 项异常`, `${errorCount} failed`)}</span>
            </span>
          )}
        </span>
        <span className="cp-ptl-header-right">
          <span className="cp-ptl-toggle-hint">{toggleHint}</span>
          {expanded ? (
            <ChevronDown size={14} aria-hidden="true" />
          ) : (
            <ChevronRight size={14} aria-hidden="true" />
          )}
        </span>
      </button>

      {expanded && (
        <div className="cp-ptl-body" data-testid="process-timeline-body">
          {items.length === 0 && isGenerating && (
            <div className="cp-ptl-empty-streaming">
              <span className="cp-ptl-caret-dot" aria-hidden="true" />
              <span>
                {label("正在梳理问题与检索策略…", "Analyzing your question and planning checks…")}
              </span>
            </div>
          )}

          {items.map((item) => {
            if (item.kind === "thought") {
              const isThoughtStreaming = isGenerating && item.status === "streaming";
              return (
                <div
                  key={item.id}
                  className={`cp-ptl-thought${isThoughtStreaming ? " is-streaming" : ""}`}
                  data-testid="process-timeline-thought"
                >
                  <div className="cp-ptl-thought-text">
                    {item.text}
                    {isThoughtStreaming && <span className="cp-ptl-cursor" aria-hidden="true" />}
                  </div>
                </div>
              );
            }

            const status = normalizeToolStatus(item.status);
            const title = resolveToolTitle(item, english);
            const durText = formatDuration(item.elapsed_ms);

            return (
              <div
                key={item.id}
                className={`cp-ptl-tool is-${status}`}
                data-testid="process-timeline-tool"
                data-tool-name={item.tool}
                data-tool-status={status}
              >
                <div className="cp-ptl-tool-top">
                  <div className="cp-ptl-tool-main">
                    <span className={`cp-ptl-tool-icon is-${status}`} aria-hidden="true">
                      <ToolGlyph tool={item.tool} />
                    </span>
                    <span className="cp-ptl-tool-title">{title}</span>
                    {item.args_summary ? (
                      <code className="cp-ptl-tool-args" title={item.args_summary}>
                        {item.args_summary}
                      </code>
                    ) : null}
                  </div>
                  <div className="cp-ptl-tool-meta">
                    {status === "running" ? (
                      <span className="cp-ptl-status-badge is-running">
                        <Loader2 size={11} className="cp-ptl-spin" aria-hidden="true" />
                        <span>{label("执行中…", "Running…")}</span>
                      </span>
                    ) : status === "error" ? (
                      <span className="cp-ptl-status-badge is-error">
                        <AlertCircle size={11} aria-hidden="true" />
                        <span>{label("失败", "Failed")}</span>
                        {durText && <span className="cp-tabular">· {durText}</span>}
                      </span>
                    ) : status === "pending_approval" ? (
                      <span className="cp-ptl-status-badge is-pending">
                        <Clock size={11} aria-hidden="true" />
                        <span>{label("待确认", "Pending")}</span>
                      </span>
                    ) : (
                      <span className="cp-ptl-status-badge is-done">
                        <Check size={11} aria-hidden="true" />
                        <span className="cp-tabular">{durText || label("完成", "Done")}</span>
                      </span>
                    )}
                  </div>
                </div>

                {item.result_summary ? (
                  <p className={`cp-ptl-tool-summary${status === "error" ? " is-error" : ""}`}>
                    {item.result_summary}
                  </p>
                ) : null}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
