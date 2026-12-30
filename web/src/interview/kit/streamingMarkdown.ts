/**
 * Pure, decoupled streaming Markdown engine utilities:
 * 1. `splitMarkdownBlocks` — O(N) block boundary splitter for React.memo freezing of settled blocks
 * 2. `stabilizeStreamingMarkdown` — zero-flicker block + inline syntax closer for active streaming tail
 * 3. `isLargeUnclosedCodeBlock` — guards 60fps when streaming very long code blocks
 * 4. `rehypeStreamTokenFade` — lightweight HAST plugin giving newly arrived prose tokens a soft fade-in
 */

const FENCE_TOP_RE = /^([ \t]{0,3})(`{3,}|~{3,})(.*)$/;
const FENCE_INDENTED_RE = /^([ \t]*)(`{3,}|~{3,})(.*)$/;
const LIST_ITEM_RE = /^[ \t]*(?:[-*+]|\d+[.)])[ \t]+/;
const BLOCKQUOTE_RE = /^[ \t]*>/;
const TABLE_ROW_RE = /^[ \t]*\|/;
const CALLOUT_LEAD_RE = /^(\s*\[!(?:TIP|IMPORTANT|WARNING|NOTE)\](?:[ \t]*\r?\n|[ \t]+|$))([\s\S]*)$/i;

/**
 * CommonMark §4.5 compliant fence opener check:
 * backtick fences cannot contain backticks in their info string (so ```foo``` is an inline code span, not a fence).
 */
function parseFenceOpen(
  line: string,
  allowIndented = false,
): { char: string; len: number; indent: string } | null {
  const m = (allowIndented ? FENCE_INDENTED_RE : FENCE_TOP_RE).exec(line);
  if (!m) return null;
  const indent = m[1] ?? "";
  const char = m[2][0];
  const info = m[3] ?? "";
  if (char === "`" && info.includes("`")) {
    return null;
  }
  return { char, len: m[2].length, indent };
}

function isClosingFence(line: string, ch: string, len: number): boolean {
  const trimmed = line.trim();
  if (trimmed.length < len) return false;
  for (let i = 0; i < trimmed.length; i++) {
    if (trimmed[i] !== ch) return false;
  }
  return true;
}

/**
 * Replace closed inline code spans (matching exact backtick run length, e.g. `` $$ ``)
 * with spaces while preserving line breaks and string length 1:1.
 */
function maskInlineCodeSpans(text: string): string {
  if (!text.includes("`")) return text;
  const chars = text.split("");
  const len = chars.length;
  let i = 0;
  while (i < len) {
    if (chars[i] === "\\" && i + 1 < len) {
      i += 2;
      continue;
    }
    if (chars[i] !== "`") {
      i += 1;
      continue;
    }
    let run = 1;
    while (i + run < len && chars[i + run] === "`") run += 1;
    // Find matching closing run of exact length `run`
    let j = i + run;
    let foundClose = -1;
    while (j < len) {
      if (chars[j] === "`") {
        let closeRun = 1;
        while (j + closeRun < len && chars[j + closeRun] === "`") closeRun += 1;
        if (closeRun === run) {
          foundClose = j + closeRun;
          break;
        }
        j += closeRun;
      } else {
        j += 1;
      }
    }
    if (foundClose > 0) {
      for (let k = i; k < foundClose; k++) {
        if (chars[k] !== "\n" && chars[k] !== "\r") chars[k] = " ";
      }
      i = foundClose;
    } else {
      i += run;
    }
  }
  return chars.join("");
}

function countUnescapedDoubleDollars(line: string): number {
  const masked = maskInlineCodeSpans(line);
  let count = 0;
  for (let i = 0; i < masked.length - 1; i++) {
    if (masked[i] === "\\" && masked[i + 1] === "$") {
      i += 1;
      continue;
    }
    if (masked[i] === "$" && masked[i + 1] === "$") {
      count += 1;
      i += 1;
    }
  }
  return count;
}

/**
 * Splits Markdown into top-level render blocks on blank lines without ever breaking
 * inside fenced code blocks (including indented code fences inside lists), display math (`$$`),
 * tables, blockquotes/callouts, or contiguous lists.
 * Allows settled blocks [0..n-2] to be frozen via `React.memo` so streaming stays O(1) per frame.
 */
export function splitMarkdownBlocks(markdown: string): string[] {
  if (!markdown) return [];
  const lines = markdown.split(/\r?\n/);
  const blocks: string[] = [];
  let buf: string[] = [];
  let inFence = false;
  let fenceChar = "";
  let fenceLen = 0;
  let inMath = false;
  let inListBlock = false;

  const flush = () => {
    if (buf.length === 0) return;
    const joined = buf.join("\n").trimEnd();
    if (joined.trim().length > 0) {
      blocks.push(joined);
    }
    buf = [];
    inListBlock = false;
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    if (inFence) {
      buf.push(line);
      if (isClosingFence(line, fenceChar, fenceLen)) {
        inFence = false;
        fenceChar = "";
        fenceLen = 0;
      }
      continue;
    }

    if (inMath) {
      buf.push(line);
      if (countUnescapedDoubleDollars(line) % 2 === 1) {
        inMath = false;
      }
      continue;
    }

    const fenceOpen = parseFenceOpen(line, inListBlock);
    if (fenceOpen) {
      if (buf.length > 0 && buf[buf.length - 1].trim() === "" && !inListBlock) {
        flush();
      }
      inFence = true;
      fenceChar = fenceOpen.char;
      fenceLen = fenceOpen.len;
      buf.push(line);
      continue;
    }

    if (countUnescapedDoubleDollars(line) % 2 === 1) {
      inMath = true;
      buf.push(line);
      continue;
    }

    if (LIST_ITEM_RE.test(line)) {
      inListBlock = true;
    }

    if (line.trim() === "") {
      let nextIdx = i + 1;
      while (nextIdx < lines.length && lines[nextIdx].trim() === "") nextIdx += 1;
      const nextLine = nextIdx < lines.length ? lines[nextIdx] : "";
      const prevNonEmpty = [...buf].reverse().find((l) => l.trim() !== "") ?? "";

      const indentedContinuation = inListBlock && /^[ \t]{2,}\S/.test(nextLine);
      const continuingList =
        (LIST_ITEM_RE.test(prevNonEmpty) || inListBlock) &&
        (LIST_ITEM_RE.test(nextLine) || indentedContinuation) &&
        buf.length < 48;
      const continuingQuote =
        BLOCKQUOTE_RE.test(prevNonEmpty) && BLOCKQUOTE_RE.test(nextLine);
      const continuingTable =
        TABLE_ROW_RE.test(prevNonEmpty) && TABLE_ROW_RE.test(nextLine);

      if (continuingList || continuingQuote || continuingTable) {
        buf.push(line);
      } else {
        flush();
      }
      continue;
    }

    buf.push(line);
  }

  flush();
  return blocks;
}

/**
 * Returns true when an active streaming block is an unclosed fenced code block
 * exceeding `lineThreshold` lines, allowing syntax highlighting to wait until fence close.
 */
export function isLargeUnclosedCodeBlock(block: string, lineThreshold = 20): boolean {
  if (!block) return false;
  const lines = block.split(/\r?\n/);
  if (lines.length < lineThreshold) return false;
  let inFence = false;
  let fenceChar = "";
  let fenceLen = 0;
  let codeLines = 0;
  let inList = false;
  for (const line of lines) {
    if (!inFence) {
      if (LIST_ITEM_RE.test(line)) inList = true;
      const open = parseFenceOpen(line, inList);
      if (open) {
        inFence = true;
        fenceChar = open.char;
        fenceLen = open.len;
        codeLines = 0;
      }
    } else if (isClosingFence(line, fenceChar, fenceLen)) {
      inFence = false;
      codeLines = 0;
    } else {
      codeLines += 1;
    }
  }
  return inFence && codeLines >= lineThreshold;
}

/**
 * Close or trim unclosed inline Markdown tokens across the trailing non-code/non-math paragraph
 * so multi-line bold/code stays valid while streaming partial tokens never flicker.
 */
function stabilizeTrailingInlineParagraph(paragraph: string): string {
  if (!paragraph) return paragraph;

  // 1. Scan backtick inline code spans across the full trailing paragraph.
  let inCode = false;
  let codeTickLen = 0;
  let lastCodeOpenPos = -1;

  for (let i = 0; i < paragraph.length; i++) {
    if (paragraph[i] === "\\" && !inCode) {
      i += 1;
      continue;
    }
    if (paragraph[i] === "`") {
      let run = 1;
      while (i + run < paragraph.length && paragraph[i + run] === "`") run += 1;
      if (!inCode) {
        inCode = true;
        codeTickLen = run;
        lastCodeOpenPos = i;
      } else if (run === codeTickLen) {
        inCode = false;
      }
      i += run - 1;
    }
  }

  if (inCode) {
    if (lastCodeOpenPos + codeTickLen === paragraph.length) {
      return paragraph.slice(0, lastCodeOpenPos);
    }
    return `${paragraph}${"`".repeat(codeTickLen)}`;
  }

  let out = paragraph;

  // 2. Incomplete trailing markdown link: `[label](https://...` -> show `label` cleanly until closed.
  const maskedForLink = maskInlineCodeSpans(out);
  const partialLinkMatch = /\[([^\]\n]+)\]\([^)\n]*$/.exec(out);
  if (partialLinkMatch) {
    // Only strip when the opening `[` and `](` are outside inline code spans.
    const openBracket = partialLinkMatch.index;
    const midPos = openBracket + partialLinkMatch[1].length + 1;
    if (maskedForLink[openBracket] === "[" && maskedForLink[midPos] === "]") {
      out = out.slice(0, openBracket) + partialLinkMatch[1];
    }
  }

  // Mask closed inline code spans (including multi-backtick spans) and inline $...$ math.
  const masked = maskInlineCodeSpans(out).replace(/(?<!\\)\$[^$\n]+\$/g, (m) => " ".repeat(m.length));

  // 3. Unclosed bold (`**` or `__`) and strikethrough (`~~`) across the full trailing paragraph
  for (const delim of ["**", "__", "~~"] as const) {
    const escaped = delim.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const re = new RegExp(`(?<!\\\\)${escaped}`, "g");
    const matches = [...masked.matchAll(re)];
    if (matches.length % 2 === 1) {
      const lastPos = matches[matches.length - 1].index ?? -1;
      if (lastPos >= 0) {
        const after = out.slice(lastPos + delim.length);
        if (after.trim().length === 0) {
          out = out.slice(0, lastPos);
        } else {
          out = `${out}${delim}`;
        }
      }
    }
  }

  // 4. Unclosed single-asterisk italic (`*text`) — avoid bullet list prefix (`* `) and `a * b`.
  const maskedAfterBold = maskInlineCodeSpans(out)
    .replace(/(?<!\\)\$[^$\n]+\$/g, (m) => " ".repeat(m.length))
    .replace(/\*\*/g, "  ");
  const singleStarIndices: number[] = [];
  for (let i = 0; i < maskedAfterBold.length; i++) {
    if (maskedAfterBold[i] !== "*") continue;
    if (i > 0 && maskedAfterBold[i - 1] === "\\") continue;
    const lineStart = maskedAfterBold.lastIndexOf("\n", i - 1) + 1;
    if (
      /^[ \t]*$/.test(maskedAfterBold.slice(lineStart, i)) &&
      /[ \t]/.test(maskedAfterBold[i + 1] ?? "")
    ) {
      continue;
    }
    if (maskedAfterBold[i - 1] === " " && maskedAfterBold[i + 1] === " ") {
      continue;
    }
    singleStarIndices.push(i);
  }
  if (singleStarIndices.length % 2 === 1) {
    const lastPos = singleStarIndices[singleStarIndices.length - 1];
    const after = out.slice(lastPos + 1);
    if (after.length === 0) {
      out = out.slice(0, lastPos);
    } else if (!/^\s/.test(after)) {
      out = `${out}*`;
    }
  }

  return out;
}

/**
 * Stabilizes partial streaming Markdown so unclosed code fences, `$$` display math blocks,
 * and unclosed inline formatting (`**`, `*`, `` ` ``, `~~`, `[text](url`) do not flicker
 * or cause jarring layout shifts mid-stream.
 */
export function stabilizeStreamingMarkdown(text: string): string {
  if (!text) return text;

  const lines = text.split(/\r?\n/);
  let inCodeFence = false;
  let fenceChar = "`";
  let fenceLen = 3;
  let fenceIndent = "";
  let inList = false;
  let mathDelimiterCount = 0;
  let lastStructuralBreakLine = -1;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!inCodeFence) {
      if (LIST_ITEM_RE.test(line)) {
        inList = true;
      } else if (line.trim() === "") {
        let nextIdx = i + 1;
        while (nextIdx < lines.length && lines[nextIdx].trim() === "") nextIdx += 1;
        const nextLine = nextIdx < lines.length ? lines[nextIdx] : "";
        if (!LIST_ITEM_RE.test(nextLine) && !/^[ \t]{2,}\S/.test(nextLine)) {
          inList = false;
        }
      }

      const open = parseFenceOpen(line, inList);
      if (open) {
        inCodeFence = true;
        fenceChar = open.char;
        fenceLen = open.len;
        fenceIndent = open.indent;
        lastStructuralBreakLine = i;
        continue;
      }
      const ddCount = countUnescapedDoubleDollars(line);
      if (ddCount > 0) {
        mathDelimiterCount += ddCount;
        lastStructuralBreakLine = i;
      }
      if (line.trim() === "" || TABLE_ROW_RE.test(line)) {
        lastStructuralBreakLine = i;
      }
    } else if (isClosingFence(line, fenceChar, fenceLen)) {
      inCodeFence = false;
      fenceIndent = "";
      lastStructuralBreakLine = i;
    }
  }

  if (inCodeFence) {
    const closeFence = `${fenceIndent}${fenceChar.repeat(fenceLen)}`;
    return text.endsWith("\n") ? `${text}${closeFence}` : `${text}\n${closeFence}`;
  }

  if (mathDelimiterCount % 2 === 1) {
    return text.endsWith("\n") ? `${text}$$` : `${text}\n$$`;
  }

  // Stabilize unclosed inline syntax across the trailing prose paragraph after the last structural break.
  const startLine = lastStructuralBreakLine + 1;
  if (startLine >= lines.length) return text;
  const tailParagraph = lines.slice(startLine).join("\n");
  if (tailParagraph.trim().length === 0) return text;

  const fixedParagraph = stabilizeTrailingInlineParagraph(tailParagraph);
  if (fixedParagraph === tailParagraph) return text;

  const prefix = startLine > 0 ? `${lines.slice(0, startLine).join("\n")}\n` : "";
  return prefix + fixedParagraph;
}

// ---------- Rehype active-block token fade-in plugin (Claude/Gemini silk feel) ----------

interface HastNode {
  type: string;
  tagName?: string;
  value?: string;
  properties?: Record<string, unknown>;
  children?: HastNode[];
}

const SKIP_FADE_TAGS = new Set([
  "pre",
  "code",
  "svg",
  "math",
  "script",
  "style",
  "textarea",
  "kbd",
]);

// Single CJK char, whole ASCII word/number, or punctuation/whitespace (grapheme-safe when modifiers/surrogates exist).
const STREAM_TOKEN_RE = /[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]|[A-Za-z0-9_]+|[^\S\r\n]+|\r?\n|./gu;
let fadeSegmenter: { segment(s: string): Iterable<{ segment: string }> } | null | undefined;

function hasComplexGrapheme(value: string): boolean {
  for (let i = 0; i < value.length; i++) {
    const c = value.charCodeAt(i);
    if ((c >= 0xd800 && c <= 0xdfff) || (c >= 0x0300 && c <= 0x036f) || c === 0x200d || c === 0x20e3 || (c >= 0xfe00 && c <= 0xfe0f)) return true;
  }
  return false;
}

function tokenizeForFade(value: string): string[] {
  if (!hasComplexGrapheme(value)) return value.match(STREAM_TOKEN_RE) ?? [value];
  if (fadeSegmenter === undefined) {
    const IntlObj = (globalThis as { Intl?: { Segmenter?: new (l?: string, o?: { granularity: string }) => { segment(s: string): Iterable<{ segment: string }> } } }).Intl;
    fadeSegmenter = IntlObj?.Segmenter ? new IntlObj.Segmenter(undefined, { granularity: "grapheme" }) : null;
  }
  if (!fadeSegmenter) return value.match(STREAM_TOKEN_RE) ?? [value];
  const out: string[] = [];
  let asciiWord = "";
  for (const { segment } of fadeSegmenter.segment(value)) {
    if (/^[A-Za-z0-9_]$/.test(segment) || (asciiWord && /^[A-Za-z0-9_][\u0300-\u036f]+$/.test(segment))) {
      asciiWord += segment;
      continue;
    }
    if (asciiWord) { out.push(asciiWord); asciiWord = ""; }
    if (/^\s+$/.test(segment) && out.length > 0 && /^\s+$/.test(out[out.length - 1])) out[out.length - 1] += segment;
    else out.push(segment);
  }
  if (asciiWord) out.push(asciiWord);
  return out;
}

function hasSkippedClass(props?: Record<string, unknown>): boolean {
  const cls = props?.className;
  if (Array.isArray(cls)) return cls.some((c) => c === "katex" || c === "katex-display" || c === "cp-stream-tok");
  return typeof cls === "string" && /\b(?:katex|cp-stream-tok)\b/.test(cls);
}

function splitTextToFadeSpans(value: string): HastNode[] {
  const chunks = tokenizeForFade(value);
  return chunks.map((chunk) =>
    /^\s+$/.test(chunk)
      ? { type: "text", value: chunk }
      : { type: "element", tagName: "span", properties: { className: ["cp-stream-tok"] }, children: [{ type: "text", value: chunk }] },
  );
}

function walkHastForFade(node: HastNode, preserveCalloutLead = false): void {
  if (!node.children || node.children.length === 0) return;
  if (node.type === "element" && ((node.tagName && SKIP_FADE_TAGS.has(node.tagName)) || hasSkippedClass(node.properties))) {
    return;
  }
  // Scope multi-item lists and table bodies to only the active trailing item/row (O(1) active spans, stable indices).
  if (node.type === "element" && (node.tagName === "ul" || node.tagName === "ol" || node.tagName === "tbody")) {
    const targetTag = node.tagName === "tbody" ? "tr" : "li";
    for (let i = node.children.length - 1; i >= 0; i--) {
      if (node.children[i].type === "element" && node.children[i].tagName === targetTag) {
        walkHastForFade(node.children[i], false);
        break;
      }
    }
    return;
  }
  const isBlockquote = node.type === "element" && node.tagName === "blockquote";
  let seenFirstBlockquoteChild = false;
  let handledLead = false;
  const nextChildren: HastNode[] = [];
  for (const child of node.children) {
    if (child.type === "text" && typeof child.value === "string" && child.value.length > 0) {
      if (preserveCalloutLead && !handledLead) {
        handledLead = true;
        const m = CALLOUT_LEAD_RE.exec(child.value);
        if (m) {
          // Keep `[!TIP]` / `[!IMPORTANT]` prefix raw so extractCalloutFromBlockquote renders <aside> mid-stream.
          nextChildren.push({ type: "text", value: m[1] });
          if (m[2]) nextChildren.push(...splitTextToFadeSpans(m[2]));
          continue;
        }
      }
      nextChildren.push(...splitTextToFadeSpans(child.value));
    } else {
      let childPreserve = false;
      if (isBlockquote && !seenFirstBlockquoteChild && child.type === "element") {
        seenFirstBlockquoteChild = true;
        if (child.tagName === "p") childPreserve = true;
      }
      walkHastForFade(child, childPreserve);
      nextChildren.push(child);
    }
  }
  node.children = nextChildren;
}

/**
 * Rehype plugin mounted ONLY on the single actively-streaming trailing Markdown block.
 * Existing prefix tokens retain stable React child indices (no replay); only newly mounted
 * trailing tokens softly fade in (`cp-stream-tok`). Settled blocks never run this plugin.
 */
export function rehypeStreamTokenFade() {
  return (tree: HastNode) => {
    walkHastForFade(tree, false);
  };
}
