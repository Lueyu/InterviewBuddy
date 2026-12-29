import type {
  MessagePart,
  MessagePlanPart,
  MessageStreamEvent,
  MessageTextPart,
  MessageThoughtPart,
  MessageToolPart,
  MessageVisualPart,
  PlanStepItem,
  ProcessMeta,
  ProcessTimelineItem,
} from "../../api/client";
import type { TeachingBlock } from "../teaching/teachingTypes";
import {
  buildMessageRenderPlan,
  holdBackPartialVisualAnchor,
  resolveTextPartContent,
  stripInlineVisualAnchors,
  type MessageRenderPlan,
  type MessageRenderSegment,
} from "./inlineVisualPlan";
import type { Message } from "./model";

export {
  buildMessageRenderPlan,
  holdBackPartialVisualAnchor,
  resolveTextPartContent,
  stripInlineVisualAnchors,
  type MessageRenderPlan,
  type MessageRenderSegment,
};

export interface StreamWireAccumulator {
  id: number;
  attempt: number;
  status: string;
  stage: string | null;
  model: string | null;
  content: string;
  error: string | null;
  error_detail?: MessageStreamEvent["error_detail"];
  reasoning: string | null;
  parts: MessagePart[];
  parts_meta: ProcessMeta | null;
  blocks?: TeachingBlock[];
  tool_steps?: MessageStreamEvent["tool_steps"];
  memory_events?: MessageStreamEvent["memory_events"];
  seq: number;
}

export interface ActivityToolNode {
  part: MessageToolPart;
  children: Array<MessageThoughtPart | MessageToolPart>;
}

export type ActivityRailItem =
  | { kind: "thought"; part: MessageThoughtPart }
  | { kind: "tool"; node: ActivityToolNode }
  | { kind: "tool_batch"; batchId: string; round: number; nodes: ActivityToolNode[] };

function deriveContentFromParts(parts: MessagePart[], fallbackContent: string): string {
  const textChunks = parts
    .filter((p): p is MessageTextPart => p.kind === "text" && typeof p.text === "string" && p.text.length > 0)
    .map((p) => p.text as string);
  if (textChunks.length > 0) return textChunks.join("\n\n");
  return fallbackContent;
}

function deriveReasoningFromParts(parts: MessagePart[], fallback: string | null): string | null {
  const thoughts = parts
    .filter((p): p is MessageThoughtPart => p.kind === "thought" && Boolean(p.text?.trim()))
    .map((p) => p.text.trim());
  return thoughts.length > 0 ? thoughts.join("\n\n") : fallback;
}

function deriveBlocksFromParts(
  parts: MessagePart[],
  fallbackBlocks?: TeachingBlock[],
): TeachingBlock[] | undefined {
  const byId = new Map<string, TeachingBlock>();
  const ordered: TeachingBlock[] = [];
  const add = (blk: TeachingBlock | undefined | null) => {
    if (!blk || typeof blk !== "object" || !blk.id) return;
    if (byId.has(blk.id)) return;
    byId.set(blk.id, blk);
    ordered.push(blk);
  };
  if (Array.isArray(fallbackBlocks)) {
    for (const blk of fallbackBlocks) add(blk);
  }
  for (const part of parts) {
    if (part.kind === "visual" && (part as MessageVisualPart).block) {
      add((part as MessageVisualPart).block);
    }
  }
  return ordered.length > 0 ? ordered : fallbackBlocks;
}

export function createStreamAccumulator(
  init: Partial<StreamWireAccumulator>,
): StreamWireAccumulator {
  return {
    id: Number(init.id ?? 0),
    attempt: Number(init.attempt ?? 1),
    status: init.status || "generating",
    stage: init.stage ?? "generating",
    model: init.model ?? null,
    content: init.content ?? "",
    error: init.error ?? null,
    error_detail: init.error_detail ?? null,
    reasoning: init.reasoning ?? null,
    parts: Array.isArray(init.parts) ? [...init.parts] : [],
    parts_meta: init.parts_meta ?? null,
    blocks: Array.isArray(init.blocks) ? [...init.blocks] : undefined,
    tool_steps: init.tool_steps,
    memory_events: init.memory_events,
    seq: typeof init.seq === "number" ? init.seq : 0,
  };
}

/**
 * Pure reducer handling BOTH Plan C incremental SSE frames (`snapshot`, `part_start`,
 * `part_delta`, `part_update`, `meta`, `done`) and legacy full-snapshot frames.
 */
export function reduceStreamWireFrame(
  prev: StreamWireAccumulator | null,
  raw: Record<string, unknown>,
): { next: StreamWireAccumulator; event: MessageStreamEvent } {
  const frameType = typeof raw.type === "string" ? raw.type : "snapshot";
  const id = Number(raw.id);
  const attempt = typeof raw.attempt === "number" ? raw.attempt : prev?.attempt ?? 1;
  const seq = typeof raw.seq === "number" ? raw.seq : prev?.seq ?? 0;

  const base: StreamWireAccumulator =
    prev && prev.id === id && prev.attempt === attempt
      ? prev
      : {
          id,
          attempt,
          status: "generating",
          stage: "generating",
          model: null,
          content: "",
          error: null,
          error_detail: null,
          reasoning: null,
          parts: [],
          parts_meta: null,
          seq: 0,
        };

  let next: StreamWireAccumulator;

  if (frameType === "part_start" && raw.part && typeof raw.part === "object") {
    const incoming = raw.part as MessagePart;
    const idx = base.parts.findIndex((p) => p.id === incoming.id);
    const parts =
      idx >= 0
        ? base.parts.map((p, i) =>
            i === idx
              ? incoming.kind === "plan"
                ? ({ ...incoming } as MessagePart)
                : ({ ...p, ...incoming } as MessagePart)
              : p,
          )
        : [...base.parts, incoming];
    const content = deriveContentFromParts(parts, base.content);
    next = {
      ...base,
      seq,
      status: "generating",
      stage: "generating",
      parts,
      blocks: deriveBlocksFromParts(parts, base.blocks),
      content,
      reasoning: deriveReasoningFromParts(parts, base.reasoning),
    };
  } else if (frameType === "part_delta" && typeof raw.part_id === "string") {
    const partId = raw.part_id;
    const delta = typeof raw.delta === "string" ? raw.delta : "";
    const elapsedMs = typeof raw.elapsed_ms === "number" ? raw.elapsed_ms : undefined;
    const title = typeof raw.title === "string" && raw.title ? raw.title : undefined;
    let matched = false;
    const parts = base.parts.map((p) => {
      if (p.id !== partId) return p;
      matched = true;
      if (p.kind === "thought") {
        return {
          ...p,
          text: `${p.text || ""}${delta}`,
          ...(elapsedMs !== undefined ? { elapsed_ms: elapsedMs } : {}),
          ...(title ? { title } : {}),
        };
      }
      if (p.kind === "text") {
        return { ...p, text: `${p.text || ""}${delta}` };
      }
      return p;
    });
    if (!matched && delta) {
      if (partId.startsWith("thought:")) {
        parts.push({
          id: partId,
          kind: "thought",
          round: 0,
          status: "streaming",
          title: title || "",
          text: delta,
          elapsed_ms: elapsedMs ?? 0,
        });
      } else if (partId.startsWith("text:")) {
        parts.push({ id: partId, kind: "text", round: 0, status: "streaming", text: delta });
      }
    }
    const content = deriveContentFromParts(parts, base.content);
    next = {
      ...base,
      seq,
      status: "generating",
      stage: "generating",
      parts,
      blocks: deriveBlocksFromParts(parts, base.blocks),
      content,
      reasoning: deriveReasoningFromParts(parts, base.reasoning),
    };
  } else if (frameType === "part_update" && typeof raw.part_id === "string" && raw.patch && typeof raw.patch === "object") {
    const partId = raw.part_id;
    const patch = raw.patch as Partial<MessagePart>;
    let found = false;
    const mapped = base.parts.map((p) => {
      if (p.id !== partId) return p;
      found = true;
      if (p.kind === "plan") {
        const nextPlan = { ...p, ...patch, id: p.id, kind: "plan" } as MessagePlanPart;
        if (!("explanation" in patch)) {
          delete nextPlan.explanation;
        }
        return nextPlan;
      }
      return { ...p, ...patch } as MessagePart;
    });
    if (!found && patch.kind === "plan" && Array.isArray((patch as Partial<MessagePlanPart>).steps)) {
      mapped.push({ ...(patch as MessagePlanPart), id: partId, kind: "plan" });
    }
    const parts = mapped.filter((p) => {
      if (p.id !== partId) return true;
      if (p.kind === "thought" && p.status === "done" && !p.text?.trim()) return false;
      if (p.kind === "text" && p.status === "done" && !p.ref && !p.text) return false;
      return true;
    });
    const content = deriveContentFromParts(parts, "");
    next = {
      ...base,
      seq,
      parts,
      blocks: deriveBlocksFromParts(parts, base.blocks),
      content,
      reasoning: deriveReasoningFromParts(parts, null),
    };
  } else if (frameType === "meta") {
    next = {
      ...base,
      seq,
      stage: typeof raw.stage === "string" ? raw.stage : base.stage,
      model: typeof raw.model === "string" ? raw.model : base.model,
      parts_meta: (raw.parts_meta as ProcessMeta | null | undefined) ?? base.parts_meta,
    };
  } else {
    // `snapshot`, `done`, or legacy snapshot frame without `type`
    const rawParts = Array.isArray(raw.parts)
      ? (raw.parts as MessagePart[])
      : Array.isArray(raw.process_timeline)
        ? (raw.process_timeline as MessagePart[])
        : base.parts;
    const rawContent = typeof raw.content === "string" ? raw.content : base.content;
    const status = typeof raw.status === "string" ? raw.status : base.status;
    const isTerminalOrReset =
      status !== "generating" || (Array.isArray(raw.parts) && raw.parts.length === 0);
    const rawBlocks = Array.isArray(raw.blocks)
      ? (raw.blocks as TeachingBlock[])
      : isTerminalOrReset
        ? []
        : base.blocks;
    const resolvedParts = resolveTextPointerParts(rawParts, rawContent);
    next = {
      ...base,
      seq,
      status,
      stage: typeof raw.stage === "string" ? raw.stage : status !== "generating" ? status : base.stage,
      model: raw.model !== undefined ? (raw.model as string | null) : base.model,
      content: rawContent || deriveContentFromParts(resolvedParts, ""),
      error: raw.error !== undefined ? (raw.error as string | null) : base.error,
      error_detail: (raw.error_detail as MessageStreamEvent["error_detail"]) ?? base.error_detail ?? null,
      reasoning:
        raw.reasoning !== undefined
          ? (raw.reasoning as string | null)
          : deriveReasoningFromParts(resolvedParts, status === "generating" ? base.reasoning : null),
      parts: resolvedParts,
      blocks: deriveBlocksFromParts(resolvedParts, rawBlocks),
      parts_meta:
        (raw.parts_meta as ProcessMeta | null | undefined) ??
        (raw.process_meta as ProcessMeta | null | undefined) ??
        base.parts_meta,
      tool_steps: Array.isArray(raw.tool_steps)
        ? (raw.tool_steps as MessageStreamEvent["tool_steps"])
        : base.tool_steps,
      memory_events: Array.isArray(raw.memory_events)
        ? (raw.memory_events as MessageStreamEvent["memory_events"])
        : undefined,
    };
  }

  const frameClientEffects =
    (frameType === "meta" || frameType === "snapshot" || frameType === "done") &&
    Array.isArray(raw.client_effects) &&
    raw.client_effects.length > 0
      ? (raw.client_effects as Array<Record<string, unknown>>)
      : undefined;
  const activityParts = next.parts.filter(
    (p): p is ProcessTimelineItem => p.kind === "thought" || p.kind === "tool",
  );
  const isAuthoritative = frameType === "snapshot" || frameType === "done";
  const event: MessageStreamEvent = {
    type: frameType as MessageStreamEvent["type"],
    seq: next.seq,
    id: next.id,
    attempt: next.attempt,
    status: next.status,
    stage: next.stage,
    model: next.model,
    content: next.content,
    error: next.error,
    error_detail: next.error_detail,
    reasoning: next.reasoning,
    parts: next.parts,
    parts_meta: next.parts_meta,
    ...(next.blocks !== undefined && (next.blocks.length > 0 || isAuthoritative)
      ? { blocks: next.blocks }
      : {}),
    process_timeline: activityParts.length ? activityParts : undefined,
    process_meta: next.parts_meta,
    tool_steps: next.tool_steps,
    memory_events: next.memory_events,
    ...(frameClientEffects ? { client_effects: frameClientEffects } : {}),
  };
  return { next, event };
}

function resolveTextPointerParts(parts: MessagePart[], content: string): MessagePart[] {
  return parts.map((p) => {
    if (p.kind === "text" && p.ref === "content") {
      return { ...p, text: resolveTextPartContent(p, content) };
    }
    return p;
  });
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

export function normalizeToolStatus(
  raw?: string,
  ok?: boolean,
): "running" | "done" | "error" | "pending_approval" {
  const s = (raw || "").toLowerCase();
  if (s === "running" || s === "started" || s === "pending") return "running";
  if (s === "pending_approval") return "pending_approval";
  if (s === "error" || s === "failed" || s === "rejected" || ok === false) return "error";
  return "done";
}

export function extractThoughtTitleClient(text: string): string {
  const lines = (text || "").split(/\r?\n/);
  for (const raw of lines) {
    const cleaned = raw.replace(/^[#>*\-\d.\s`]+/, "").replace(/\*\*/g, "").trim();
    if (!cleaned) continue;
    const stopIdx = cleaned.search(/[。；！？]|\.\s|;\s/);
    const sentence = stopIdx >= 8 && stopIdx <= 68 ? cleaned.slice(0, stopIdx).trim() : cleaned;
    return sentence.length <= 68 ? sentence : `${sentence.slice(0, 67).trimEnd()}…`;
  }
  return "";
}

function normalizePlanPartCandidate(raw: unknown): MessagePlanPart | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  const rawSteps = Array.isArray(obj.steps) ? obj.steps : [];
  const steps: PlanStepItem[] = [];
  const counts = { total: 0, completed: 0, in_progress: 0, pending: 0, skipped: 0, blocked: 0 };
  for (let i = 0; i < rawSteps.length; i += 1) {
    const item = rawSteps[i];
    if (!item || typeof item !== "object") continue;
    const rec = item as Record<string, unknown>;
    const title = typeof rec.title === "string" ? rec.title.trim() : "";
    if (!title) continue;
    const rawSt = typeof rec.status === "string" ? rec.status.trim().toLowerCase() : "pending";
    const status =
      rawSt === "completed" || rawSt === "in_progress" || rawSt === "pending" || rawSt === "skipped" || rawSt === "blocked"
        ? rawSt
        : "pending";
    const id = typeof rec.id === "string" && rec.id.trim() ? rec.id.trim() : `s${i + 1}`;
    const note = typeof rec.note === "string" && rec.note.trim() ? rec.note.trim() : undefined;
    steps.push(note ? { id, title, status, note } : { id, title, status });
    counts.total += 1;
    counts[status] += 1;
  }
  if (steps.length === 0) return null;
  const status =
    counts.blocked > 0
      ? "blocked"
      : counts.completed + counts.skipped === counts.total
        ? "completed"
        : counts.in_progress > 0
          ? "in_progress"
          : "pending";
  const explanation = typeof obj.explanation === "string" && obj.explanation.trim() ? obj.explanation.trim() : undefined;
  return {
    id: typeof obj.id === "string" && obj.id.trim() ? obj.id.trim() : "plan:active",
    kind: "plan",
    round: typeof obj.round === "number" && Number.isFinite(obj.round) ? obj.round : 1,
    status,
    ...(explanation ? { explanation } : {}),
    steps,
    counts,
  };
}

/**
 * Canonical single entry point normalizing Plan C `message.parts`, legacy `process_timeline`,
 * or fallback `trace.reasoning` + `agent_react.steps` into uniform `MessagePart[]` + `ProcessMeta`.
 */
export function normalizeMessageParts(message: Message): {
  planPart: MessagePlanPart | null;
  activityParts: Array<MessageThoughtPart | MessageToolPart>;
  meta: ProcessMeta;
} {
  const directParts = message.parts ?? message.trace?.parts;
  const legacyTimeline = message.process_timeline ?? message.trace?.process_timeline;
  const rawList: MessagePart[] =
    Array.isArray(directParts) && directParts.length > 0
      ? directParts
      : Array.isArray(legacyTimeline) && legacyTimeline.length > 0
        ? legacyTimeline
        : [];
  const rawMeta =
    message.parts_meta ??
    message.process_meta ??
    message.trace?.parts_meta ??
    message.trace?.process_meta ??
    null;

  let planPart: MessagePlanPart | null = null;
  for (let i = rawList.length - 1; i >= 0; i -= 1) {
    if (rawList[i]?.kind === "plan") {
      planPart = normalizePlanPartCandidate(rawList[i]);
      if (planPart) break;
    }
  }
  if (!planPart) {
    const tracePlan = (message.trace?.agent_react as { active_plan?: unknown } | undefined)?.active_plan;
    if (tracePlan) {
      planPart = normalizePlanPartCandidate(tracePlan);
    }
  }

  if (rawList.length > 0) {
    const activity = rawList.filter(
      (it): it is MessageThoughtPart | MessageToolPart => it.kind === "thought" || it.kind === "tool",
    );
    const toolItems = activity.filter((it): it is MessageToolPart => it.kind === "tool");
    const thoughtItems = activity.filter((it): it is MessageThoughtPart => it.kind === "thought");
    const meta: ProcessMeta = {
      total_ms: rawMeta?.total_ms ?? message.trace?.totalMs ?? message.trace?.duration_ms ?? undefined,
      thinking_ms:
        rawMeta?.thinking_ms ??
        thoughtItems.reduce((acc, it) => acc + (typeof it.elapsed_ms === "number" ? it.elapsed_ms : 0), 0),
      tool_count: rawMeta?.tool_count ?? toolItems.length,
      thought_count: rawMeta?.thought_count ?? thoughtItems.length,
      step_count: rawMeta?.step_count ?? activity.length,
      error_count:
        rawMeta?.error_count ??
        toolItems.filter((it) => normalizeToolStatus(it.status) === "error").length,
      has_thought: rawMeta?.has_thought ?? thoughtItems.length > 0,
      has_plan: rawMeta?.has_plan ?? Boolean(planPart),
    };
    return { planPart, activityParts: activity, meta };
  }

  // Fallback for historical messages persisted before Plan C / ProcessTimeline
  const activity: Array<MessageThoughtPart | MessageToolPart> = [];
  const reasoning = message.trace?.reasoning?.trim();
  if (reasoning) {
    activity.push({
      id: "legacy:thought",
      kind: "thought",
      round: 1,
      status: message.status === "generating" ? "streaming" : "done",
      title: extractThoughtTitleClient(reasoning),
      text: reasoning,
      elapsed_ms: message.trace?.totalMs ?? undefined,
    });
  }
  const reactRaw = (message.trace?.agent_react as { steps?: LegacyReactStep[] } | undefined)?.steps;
  const liveRaw = message.trace?.live_tool_steps as LegacyReactStep[] | undefined;
  const fallbackSteps =
    Array.isArray(liveRaw) && liveRaw.length > 0
      ? liveRaw
      : Array.isArray(reactRaw) && reactRaw.length > 0
        ? reactRaw
        : [];
  fallbackSteps.forEach((st, idx) => {
    const toolName = st.tool || st.tool_name || "tool";
    const status = normalizeToolStatus(st.status, st.ok);
    activity.push({
      id: `legacy:tool:${idx}`,
      kind: "tool",
      round: st.round ?? 1,
      tool: toolName,
      args_summary: st.args_summary || st.arguments_preview || "",
      status,
      elapsed_ms: st.elapsed_ms ?? st.duration_ms ?? null,
      result_summary: st.result_summary || st.result_preview || "",
      error_code: st.error_code ?? null,
    });
  });

  const toolItems = activity.filter((it): it is MessageToolPart => it.kind === "tool");
  const thoughtItems = activity.filter((it): it is MessageThoughtPart => it.kind === "thought");
  return {
    planPart,
    activityParts: activity,
    meta: {
      total_ms: rawMeta?.total_ms ?? message.trace?.totalMs ?? message.trace?.duration_ms ?? undefined,
      thinking_ms: rawMeta?.thinking_ms ?? undefined,
      tool_count: toolItems.length,
      thought_count: thoughtItems.length,
      step_count: activity.length,
      error_count: toolItems.filter((it) => normalizeToolStatus(it.status) === "error").length,
      has_thought: Boolean(reasoning),
      has_plan: Boolean(planPart),
    },
  };
}

/**
 * Assemble parent-child subagent trees (`parent_id`) and group adjacent parallel tools (`batch_id`)
 * while preserving exact chronological order.
 */
export function buildActivityTree(
  parts: Array<MessageThoughtPart | MessageToolPart>,
): ActivityRailItem[] {
  const toolNodeById = new Map<string, ActivityToolNode>();
  const topLevel: Array<MessageThoughtPart | ActivityToolNode> = [];

  for (const part of parts) {
    if (part.parent_id && toolNodeById.has(part.parent_id)) {
      toolNodeById.get(part.parent_id)!.children.push(part);
      continue;
    }
    if (part.kind === "tool") {
      const node: ActivityToolNode = { part, children: [] };
      toolNodeById.set(part.id, node);
      topLevel.push(node);
    } else {
      topLevel.push(part);
    }
  }

  const rail: ActivityRailItem[] = [];
  for (const entry of topLevel) {
    if ("kind" in entry) {
      rail.push({ kind: "thought", part: entry });
      continue;
    }
    const batchId = entry.part.batch_id;
    const prev = rail[rail.length - 1];
    if (batchId && prev?.kind === "tool_batch" && prev.batchId === batchId) {
      prev.nodes.push(entry);
    } else if (batchId && prev?.kind === "tool" && prev.node.part.batch_id === batchId) {
      rail[rail.length - 1] = {
        kind: "tool_batch",
        batchId,
        round: entry.part.round,
        nodes: [prev.node, entry],
      };
    } else {
      rail.push({ kind: "tool", node: entry });
    }
  }
  return rail;
}
