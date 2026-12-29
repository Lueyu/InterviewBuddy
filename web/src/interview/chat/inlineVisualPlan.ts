import type { MessagePart, MessageTextPart, MessageVisualPart } from "../../api/client";
import type { TeachingBlock } from "../teaching/teachingTypes";
import type { Message } from "./model";

export type MessageRenderSegment =
  | { kind: "prose"; key: string; text: string }
  | { kind: "visual"; key: string; blocks: TeachingBlock[] };

export interface MessageRenderPlan {
  inlineAnchored: boolean;
  preProseBlocks: TeachingBlock[];
  segments: MessageRenderSegment[];
  postProseBlocks: TeachingBlock[];
}

const ANCHOR_TOKEN_RE =
  /(?:(\*\*|\*|__|_)\s*\[\[\s*visual\s*:\s*([^\]]{0,64})\s*\]\]\s*\1|\[\[\s*visual\s*:\s*([^\]]{0,64})\s*\]\])/gi;
const VALID_ID_RE = /^[a-zA-Z0-9_-]{1,32}$/;
const PARTIAL_TRAILING_ANCHOR_RE =
  /(?:\*\*|\*|__|_)?\[\[\s*(?:v(?:i(?:s(?:u(?:a(?:l(?:\s*(?::(?:\s*[a-zA-Z0-9_-]{0,32}(?:\s*\]?)?)?)?)?)?)?)?)?)?)?$/i;
const FENCE_LINE_RE = /^\s{0,3}(`{3,}|~{3,})/;

type RawAnchorToken =
  | { kind: "text"; value: string }
  | { kind: "anchor"; blockId: string };

/**
 * Trim any incomplete trailing `[[` / `[[visual:...` prefix while streaming so raw anchor syntax never flashes.
 */
export function holdBackPartialVisualAnchor(raw: string): string {
  if (!raw || !raw.includes("[[")) return raw;
  const idx = raw.lastIndexOf("[[");
  if (idx < 0) return raw;
  const tail = raw.slice(idx);
  if (tail.includes("]]") || tail.includes("\n")) return raw;
  // Also absorb immediately preceding bold/italic opener (`**`, `*`, `__`, `_`) if present on the same line.
  let cut = idx;
  for (const wrap of ["**", "__", "*", "_"]) {
    if (cut >= wrap.length && raw.slice(cut - wrap.length, cut) === wrap) {
      cut -= wrap.length;
      break;
    }
  }
  const candidate = raw.slice(cut);
  if (PARTIAL_TRAILING_ANCHOR_RE.test(candidate)) {
    return raw.slice(0, cut);
  }
  return raw;
}

/**
 * Resolve text content for a Plan C `MessageTextPart`, honoring UTF-16 `(start, end)` slices into `content`.
 */
export function resolveTextPartContent(part: MessageTextPart, content: string): string {
  if (part.ref === "content") {
    if (
      typeof part.start === "number" &&
      typeof part.end === "number" &&
      Number.isInteger(part.start) &&
      Number.isInteger(part.end) &&
      part.start >= 0 &&
      part.end >= part.start &&
      part.end <= content.length
    ) {
      return content.slice(part.start, part.end);
    }
    return content;
  }
  return typeof part.text === "string" ? part.text : "";
}

function isClosingFenceLine(line: string, fenceChar: string, fenceLen: number): boolean {
  const trimmed = line.trim();
  return (
    trimmed.length >= fenceLen &&
    trimmed.startsWith(fenceChar.repeat(fenceLen)) &&
    [...trimmed].every((c) => c === fenceChar)
  );
}

function tokenizeOutsideCodeFences(raw: string, streaming: boolean): RawAnchorToken[] {
  const input = streaming ? holdBackPartialVisualAnchor(raw) : raw;
  if (!input) return [];
  const lines = input.split("\n");
  const tokens: RawAnchorToken[] = [];
  let textLines: string[] = [];
  let inFence = false;
  let fenceChar = "";
  let fenceLen = 0;

  const flushTextLines = () => {
    if (textLines.length === 0) return;
    const value = textLines.join("\n");
    textLines = [];
    if (!value) return;
    const prev = tokens[tokens.length - 1];
    if (prev && prev.kind === "text") {
      prev.value = `${prev.value}\n${value}`;
    } else {
      tokens.push({ kind: "text", value });
    }
  };

  for (let li = 0; li < lines.length; li += 1) {
    const line = lines[li];
    const fenceMatch = FENCE_LINE_RE.exec(line);
    if (!inFence && fenceMatch) {
      inFence = true;
      fenceChar = fenceMatch[1][0];
      fenceLen = fenceMatch[1].length;
      textLines.push(line);
      continue;
    }
    if (inFence) {
      textLines.push(line);
      if (isClosingFenceLine(line, fenceChar, fenceLen)) {
        inFence = false;
        fenceChar = "";
        fenceLen = 0;
      }
      continue;
    }

    if (!line.includes("[[")) {
      textLines.push(line);
      continue;
    }

    ANCHOR_TOKEN_RE.lastIndex = 0;
    let cursor = 0;
    let match: RegExpExecArray | null;
    const lineAnchors: Array<{ before: string; blockId: string | null }> = [];

    while ((match = ANCHOR_TOKEN_RE.exec(line)) !== null) {
      const before = line.slice(cursor, match.index);
      const rawId = (match[2] ?? match[3] ?? "").trim();
      const blockId = VALID_ID_RE.test(rawId) ? rawId : null;
      lineAnchors.push({ before, blockId });
      cursor = match.index + match[0].length;
    }
    if (lineAnchors.length === 0) {
      textLines.push(line);
      continue;
    }
    const lineRemainder = line.slice(cursor);

    const hasAnyValid = lineAnchors.some((item) => item.blockId !== null);
    if (!hasAnyValid) {
      const cleanedLine = (lineAnchors.map((i) => i.before).join("") + lineRemainder).trimEnd();
      if (cleanedLine.trim()) {
        textLines.push(cleanedLine);
      }
      continue;
    }

    for (const item of lineAnchors) {
      if (item.before.trim()) {
        textLines.push(item.before.trimEnd());
      }
      if (item.blockId) {
        flushTextLines();
        tokens.push({ kind: "anchor", blockId: item.blockId });
      }
    }
    if (lineRemainder.trim()) {
      textLines.push(lineRemainder.trimStart());
    }
  }

  flushTextLines();
  return tokens;
}

/**
 * Strip all `[[visual:...]]` anchors (and optional bold/italic wrappers) outside fenced code blocks.
 * Preserves blank lines and literal anchor tokens inside fenced code blocks untouched.
 */
export function stripInlineVisualAnchors(raw: string, streaming = false): string {
  const input = streaming ? holdBackPartialVisualAnchor(raw) : raw;
  if (!input || !input.includes("[[")) return input;
  const lines = input.split("\n");
  const out: string[] = [];
  let inFence = false;
  let fenceChar = "";
  let fenceLen = 0;
  let droppedStandalone = false;

  for (const line of lines) {
    const fenceMatch = FENCE_LINE_RE.exec(line);
    if (!inFence && fenceMatch) {
      inFence = true;
      fenceChar = fenceMatch[1][0];
      fenceLen = fenceMatch[1].length;
      out.push(line);
      droppedStandalone = false;
      continue;
    }
    if (inFence) {
      out.push(line);
      if (isClosingFenceLine(line, fenceChar, fenceLen)) {
        inFence = false;
        fenceChar = "";
        fenceLen = 0;
      }
      continue;
    }
    if (droppedStandalone && !line.trim()) {
      if (out.length > 0 && !out[out.length - 1].trim()) {
        continue;
      }
    }
    droppedStandalone = false;
    if (!line.includes("[[")) {
      out.push(line);
      continue;
    }
    ANCHOR_TOKEN_RE.lastIndex = 0;
    const stripped = line.replace(ANCHOR_TOKEN_RE, "").replace(/[ \t]{2,}/g, " ").trimEnd();
    if (stripped !== line) {
      if (stripped.trim()) {
        out.push(stripped);
      } else {
        droppedStandalone = true;
      }
    } else {
      out.push(line);
    }
  }
  return out.join("\n").trim();
}

function collectAllBlocks(message: Pick<Message, "blocks" | "parts" | "trace">): TeachingBlock[] {
  const byId = new Map<string, TeachingBlock>();
  const ordered: TeachingBlock[] = [];
  const add = (blk: TeachingBlock | undefined | null) => {
    if (!blk || typeof blk !== "object" || !blk.id) return;
    if (byId.has(blk.id)) return;
    byId.set(blk.id, blk);
    ordered.push(blk);
  };
  if (Array.isArray(message.blocks)) {
    for (const blk of message.blocks) add(blk);
  }
  const rawParts = message.parts ?? message.trace?.parts ?? [];
  for (const part of rawParts) {
    if (part.kind === "visual" && part.block) {
      add(part.block);
    }
  }
  return ordered;
}

function pushProse(segments: MessageRenderSegment[], key: string, rawText: string, formatSegment: (raw: string) => string) {
  const trimmed = rawText.trim();
  if (!trimmed) return;
  const formatted = formatSegment(trimmed).trim();
  if (!formatted) return;
  const prev = segments[segments.length - 1];
  if (prev && prev.kind === "prose") {
    prev.text = `${prev.text}\n\n${formatted}`;
  } else {
    segments.push({ kind: "prose", key, text: formatted });
  }
}

function pushVisual(segments: MessageRenderSegment[], key: string, block: TeachingBlock) {
  const prev = segments[segments.length - 1];
  if (prev && prev.kind === "visual") {
    if (!prev.blocks.some((b) => b.id === block.id)) {
      prev.blocks.push(block);
    }
  } else {
    segments.push({ kind: "visual", key, blocks: [block] });
  }
}

/**
 * Scheme B dual-insurance render planner:
 * 1. Explicit `[[visual:bN]]` anchors outside fenced code blocks place `bN` at the exact paragraph
 *    (even when a reasoning model called `render_visual` in a silent pre-prose tool round).
 * 2. Plan C `visual` parts place unanchored blocks at their exact interleaved emission order.
 * 3. Historical messages lacking both `visual` parts and valid anchors keep legacy pre/post placement.
 */
export function buildMessageRenderPlan(
  message: Pick<Message, "status" | "content" | "blocks" | "parts" | "trace">,
  formatSegment: (raw: string) => string,
  postProseBlockTypes: ReadonlySet<string>,
): MessageRenderPlan {
  const isGenerating = message.status === "generating";
  const rawContent = (message.content || "").split(/(?:^|\n)```study-blocks\s*(?:\n|$)/, 1)[0];
  const allBlocks = collectAllBlocks(message);
  const primaryBlocks: TeachingBlock[] = [];
  const postProseBlocks: TeachingBlock[] = [];
  const primaryById = new Map<string, TeachingBlock>();

  for (const blk of allBlocks) {
    if (postProseBlockTypes.has(blk.type)) {
      postProseBlocks.push(blk);
    } else {
      primaryBlocks.push(blk);
      primaryById.set(blk.id, blk);
    }
  }

  const rawParts: MessagePart[] = Array.isArray(message.parts) && message.parts.length > 0
    ? message.parts
    : Array.isArray(message.trace?.parts) && message.trace.parts.length > 0
      ? message.trace.parts
      : [];

  const visualParts = rawParts.filter((p): p is MessageVisualPart => p.kind === "visual");
  const textParts = rawParts.filter((p): p is MessageTextPart => p.kind === "text");

  // Pass 1: discover all valid explicitly anchored primary block IDs outside code fences.
  const explicitlyAnchoredIds = new Set<string>();
  const resolvedTextParts = textParts
    .map((tp) => resolveTextPartContent(tp, rawContent))
    .filter((chunk) => chunk.trim().length > 0);
  const scanSources = resolvedTextParts.length > 0 ? resolvedTextParts : [rawContent];
  for (const src of scanSources) {
    for (const tok of tokenizeOutsideCodeFences(src, isGenerating)) {
      if (tok.kind === "anchor" && primaryById.has(tok.blockId)) {
        explicitlyAnchoredIds.add(tok.blockId);
      }
    }
  }

  const hasRenderableVisualPart = visualParts.some(
    (vp) => primaryById.has(vp.block_id) || Boolean(vp.block && !postProseBlockTypes.has(vp.block.type)),
  );
  const useInlineMode = explicitlyAnchoredIds.size > 0 || hasRenderableVisualPart;

  if (!useInlineMode) {
    const cleaned = stripInlineVisualAnchors(rawContent, isGenerating);
    const segments: MessageRenderSegment[] = [];
    pushProse(segments, "prose:full", cleaned, formatSegment);
    return {
      inlineAnchored: false,
      preProseBlocks: message.status === "completed" ? primaryBlocks : [],
      segments,
      postProseBlocks: message.status === "completed" ? postProseBlocks : [],
    };
  }

  const segments: MessageRenderSegment[] = [];
  const placedIds = new Set<string>();

  const emitProseWithAnchors = (rawChunk: string, baseKey: string) => {
    const tokens = tokenizeOutsideCodeFences(rawChunk, isGenerating);
    let pieceIdx = 0;
    let buf: string[] = [];
    const flushBuf = () => {
      if (buf.length === 0) return;
      const joined = buf.join("\n");
      buf = [];
      pushProse(segments, `${baseKey}:${pieceIdx++}`, joined, formatSegment);
    };
    for (const tok of tokens) {
      if (tok.kind === "text") {
        buf.push(tok.value);
        continue;
      }
      const blk = primaryById.get(tok.blockId);
      if (blk && !placedIds.has(blk.id)) {
        flushBuf();
        placedIds.add(blk.id);
        pushVisual(segments, `visual:anchor:${blk.id}`, blk);
      }
    }
    flushBuf();
  };

  if (textParts.length > 0 || visualParts.length > 0) {
    let sawAnyProseText = false;
    for (const part of rawParts) {
      if (part.kind === "visual") {
        const bid = part.block_id;
        // Scheme B: if prose explicitly anchors this block, skip its pre-prose visual part slot
        // so it renders inline at the exact `[[visual:bN]]` paragraph instead of pinned at top.
        if (explicitlyAnchoredIds.has(bid)) {
          continue;
        }
        const blk = primaryById.get(bid) ?? (part.block && !postProseBlockTypes.has(part.block.type) ? part.block : undefined);
        if (blk && !placedIds.has(blk.id)) {
          placedIds.add(blk.id);
          pushVisual(segments, `visual:${part.id}`, blk);
        }
      } else if (part.kind === "text") {
        const chunk = resolveTextPartContent(part, rawContent);
        if (chunk.trim()) {
          sawAnyProseText = true;
          emitProseWithAnchors(chunk, `prose:${part.id}`);
        }
      }
    }
    if (!sawAnyProseText && rawContent.trim()) {
      emitProseWithAnchors(rawContent, "prose:content");
    }
  } else {
    emitProseWithAnchors(rawContent, "prose:content");
  }

  for (const blk of primaryBlocks) {
    if (!placedIds.has(blk.id)) {
      placedIds.add(blk.id);
      pushVisual(segments, `visual:tail:${blk.id}`, blk);
    }
  }

  return {
    inlineAnchored: true,
    preProseBlocks: [],
    segments,
    postProseBlocks: message.status === "completed" ? postProseBlocks : [],
  };
}
