/**
 * Pure, decoupled streaming Markdown engine utilities:
 * 1. `splitMarkdownBlocks` — O(N) block boundary splitter for React.memo freezing of settled blocks
 * 2. `stabilizeStreamingMarkdown` — zero-flicker block + inline syntax closer for active streaming tail
 * 3. `isLargeUnclosedCodeBlock` — guards 60fps when streaming very long code blocks
 * 4. `rehypeStreamTokenFade` — lightweight HAST plugin giving newly arrived prose tokens a soft fade-in
 */

const FENCE_OPEN_RE = /^[ \t]{0,3}(`{3,}|~{3,})/;
const LIST_ITEM_RE = /^[ \t]*(?:[-*+]|\d+[.)])[ \t]+/;
const BLOCKQUOTE_RE = /^[ \t]*>/;
const TABLE_ROW_RE = /^[ \t]*\|/;

function isClosingFence(line: string, ch: string, len: number): boolean {
  const trimmed = line.trim();
  if (trimmed.length < len) return false;
  for (let i = 0; i < trimmed.length; i++) {
    if (trimmed[i] !== ch) return false;
  }
  return true;
}

function countUnescapedDoubleDollars(line: string): number {
  let count = 0;
  for (let i = 0; i < line.length - 1; i++) {
    if (line[i] === "\\" && line[i + 1] === "$") {
      i += 1;
      continue;
    }
    if (line[i] === "$" && line[i + 1] === "$") {
      count += 1;
      i += 1;
    }
  }
  return count;
}

/**
 * Splits Markdown into top-level render blocks on blank lines without ever breaking
 * inside fenced code blocks, display math (`$$`), tables, blockquotes/callouts, or tight lists.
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

  const flush = () => {
    if (buf.length === 0) return;
    const joined = buf.join("\n").trimEnd();
    if (joined.trim().length > 0) {
      blocks.push(joined);
    }
    buf = [];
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

    const fenceMatch = FENCE_OPEN_RE.exec(line);
    if (fenceMatch) {
      // Start a fresh block before a fenced code block if prior paragraph wasn't separated.
      if (buf.length > 0 && buf[buf.length - 1].trim() === "") {
        flush();
      }
      inFence = true;
      fenceChar = fenceMatch[1][0];
      fenceLen = fenceMatch[1].length;
      buf.push(line);
      continue;
    }

    if (countUnescapedDoubleDollars(line) % 2 === 1) {
      inMath = true;
      buf.push(line);
      continue;
    }

    if (line.trim() === "") {
      // Peek next non-blank line: keep loose ordered/unordered list continuations together
      // so <ol> numbering and list spacing never split awkwardly mid-list.
      let nextIdx = i + 1;
      while (nextIdx < lines.length && lines[nextIdx].trim() === "") nextIdx += 1;
      const nextLine = nextIdx < lines.length ? lines[nextIdx] : "";
      const prevNonEmpty = [...buf].reverse().find((l) => l.trim() !== "") ?? "";

      const continuingList =
        LIST_ITEM_RE.test(prevNonEmpty) &&
        LIST_ITEM_RE.test(nextLine) &&
        buf.length < 36;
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
export function isLargeUnclosedCodeBlock(block: string, lineThreshold = 40): boolean {
  if (!block) return false;
  const lines = block.split(/\r?\n/);
  if (lines.length < lineThreshold) return false;
  let inFence = false;
  let fenceChar = "";
  let fenceLen = 0;
  let codeLines = 0;
  for (const line of lines) {
    if (!inFence) {
      const m = FENCE_OPEN_RE.exec(line);
      if (m) {
        inFence = true;
        fenceChar = m[1][0];
        fenceLen = m[1].length;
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
 * Close or trim unclosed inline Markdown tokens on a single non-code trailing line
 * so raw `**`, `` ` ``, `~~`, or `[label](http...` never flash and cause layout jumps.
 */
function stabilizeTrailingInlineLine(line: string): string {
  if (!line) return line;

  // 1. Walk inline code spans first so markers inside `...` are ignored.
  let inCode = false;
  let codeTickLen = 0;
  let lastCodeOpenPos = -1;
  let outsideStart = 0;

  for (let i = 0; i < line.length; i++) {
    if (line[i] === "\\" && !inCode) {
      i += 1;
      continue;
    }
    if (line[i] === "`") {
      let run = 1;
      while (i + run < line.length && line[i + run] === "`") run += 1;
      if (!inCode) {
        inCode = true;
        codeTickLen = run;
        lastCodeOpenPos = i;
      } else if (run === codeTickLen) {
        inCode = false;
        outsideStart = i + run;
      }
      i += run - 1;
    }
  }

  if (inCode) {
    // Trim dangling bare opener like "`" at very end, otherwise close inline code cleanly.
    if (lastCodeOpenPos + codeTickLen === line.length) {
      return line.slice(0, lastCodeOpenPos);
    }
    return `${line}${"`".repeat(codeTickLen)}`;
  }

  let out = line;

  // 2. Incomplete trailing markdown link: `[label](https://...` -> show `label` cleanly until closed.
  const partialLinkMatch = /\[([^\]\n]+)\]\([^)\n]*$/.exec(out);
  if (partialLinkMatch && partialLinkMatch.index >= outsideStart) {
    out = out.slice(0, partialLinkMatch.index) + partialLinkMatch[1];
  }

  // Strip inline code and inline $...$ spans when counting emphasis markers on this line.
  const masked = out
    .replace(/`+[^`]*`+/g, (m) => " ".repeat(m.length))
    .replace(/(?<!\\)\$[^$\n]+\$/g, (m) => " ".repeat(m.length));

  // 3. Unclosed bold (`**` or `__`) and strikethrough (`~~`)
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
  const maskedAfterBold = out
    .replace(/`+[^`]*`+/g, (m) => " ".repeat(m.length))
    .replace(/(?<!\\)\$[^$\n]+\$/g, (m) => " ".repeat(m.length))
    .replace(/\*\*/g, "  ");
  const singleStarIndices: number[] = [];
  for (let i = 0; i < maskedAfterBold.length; i++) {
    if (maskedAfterBold[i] !== "*") continue;
    if (i > 0 && maskedAfterBold[i - 1] === "\\") continue;
    // Skip unordered list bullet at line start: `   * item`
    if (/^[ \t]*$/.test(maskedAfterBold.slice(0, i)) && /[ \t]/.test(maskedAfterBold[i + 1] ?? "")) {
      continue;
    }
    // Skip arithmetic multiplication `a * b` (spaces on both sides)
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
  let out = text;

  // 1. Track fenced code blocks line-by-line (``` or ~~~)
  const lines = out.split(/\r?\n/);
  let inCodeFence = false;
  let fenceChar = "`";
  let fenceLen = 3;
  const nonCodeLines: string[] = [];

  for (const line of lines) {
    if (!inCodeFence) {
      const m = FENCE_OPEN_RE.exec(line);
      if (m) {
        inCodeFence = true;
        fenceChar = m[1][0];
        fenceLen = m[1].length;
        continue;
      }
      nonCodeLines.push(line);
    } else if (isClosingFence(line, fenceChar, fenceLen)) {
      inCodeFence = false;
    }
  }

  if (inCodeFence) {
    const closeFence = fenceChar.repeat(fenceLen);
    return out.endsWith("\n") ? `${out}${closeFence}` : `${out}\n${closeFence}`;
  }

  // 2. Count unescaped $$ display math delimiters outside code fences and inline code
  const outsideCode = nonCodeLines.join("\n").replace(/`[^`\n]*`/g, "");
  let mathDelimiterCount = 0;
  for (let i = 0; i < outsideCode.length - 1; i++) {
    if (outsideCode[i] === "\\" && outsideCode[i + 1] === "$") {
      i += 1;
      continue;
    }
    if (outsideCode[i] === "$" && outsideCode[i + 1] === "$") {
      mathDelimiterCount += 1;
      i += 1;
    }
  }

  if (mathDelimiterCount % 2 === 1) {
    return out.endsWith("\n") ? `${out}$$` : `${out}\n$$`;
  }

  // 3. Stabilize unclosed inline syntax on the last line of the active prose block.
  const lastNl = out.lastIndexOf("\n");
  const head = lastNl >= 0 ? out.slice(0, lastNl + 1) : "";
  const tailLine = lastNl >= 0 ? out.slice(lastNl + 1) : out;
  const isFenceOrMathLine =
    FENCE_OPEN_RE.test(tailLine) ||
    /^[ \t]{0,3}(?:`{3,}|~{3,})[ \t]*$/.test(tailLine) ||
    /^[ \t]*\$\$[ \t]*$/.test(tailLine);
  if (tailLine.trim().length > 0 && !TABLE_ROW_RE.test(tailLine) && !isFenceOrMathLine) {
    const fixedTail = stabilizeTrailingInlineLine(tailLine);
    if (fixedTail !== tailLine) {
      out = head + fixedTail;
    }
  }

  return out;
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

// Token-sized segmentation: 3 CJK chars, or an ASCII word/number, or punctuation/whitespace.
const STREAM_TOKEN_RE = /[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]{1,3}|[A-Za-z0-9_]+|[^\S\r\n]+|\r?\n|./gu;

function hasSkippedClass(props?: Record<string, unknown>): boolean {
  const cls = props?.className;
  if (Array.isArray(cls)) {
    return cls.some((c) => c === "katex" || c === "katex-display" || c === "cp-stream-tok");
  }
  if (typeof cls === "string") {
    return /\b(?:katex|cp-stream-tok)\b/.test(cls);
  }
  return false;
}

function splitTextToFadeSpans(value: string): HastNode[] {
  const matches = value.match(STREAM_TOKEN_RE);
  if (!matches || matches.length === 0) {
    return [{ type: "text", value }];
  }
  const nodes: HastNode[] = [];
  for (const chunk of matches) {
    if (/^\s+$/.test(chunk)) {
      // Keep pure whitespace as raw text nodes (never animate spaces).
      nodes.push({ type: "text", value: chunk });
    } else {
      nodes.push({
        type: "element",
        tagName: "span",
        properties: { className: ["cp-stream-tok"] },
        children: [{ type: "text", value: chunk }],
      });
    }
  }
  return nodes;
}

function walkHastForFade(node: HastNode): void {
  if (!node.children || node.children.length === 0) return;
  if (
    node.type === "element" &&
    ((node.tagName && SKIP_FADE_TAGS.has(node.tagName)) || hasSkippedClass(node.properties))
  ) {
    return;
  }

  const nextChildren: HastNode[] = [];
  for (const child of node.children) {
    if (child.type === "text" && typeof child.value === "string" && child.value.length > 0) {
      nextChildren.push(...splitTextToFadeSpans(child.value));
    } else {
      walkHastForFade(child);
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
    walkHastForFade(tree);
  };
}
