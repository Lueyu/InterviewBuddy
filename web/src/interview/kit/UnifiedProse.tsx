import {
  Children,
  cloneElement,
  isValidElement,
  memo,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type ReactElement,
  type ReactNode,
} from "react";
import Markdown, { type Components } from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import "katex/dist/katex.min.css";
import { useLocale } from "../../i18n";
import { Icon, type IconName } from "./Icon";
import { isAllowedInternalEntityRoute, parseInternalEntityLink } from "./internalLinks";
import { MermaidFigure } from "./MermaidFigure";
import {
  isLargeUnclosedCodeBlock,
  rehypeStreamTokenFade,
  splitMarkdownBlocks,
  stabilizeStreamingMarkdown,
} from "./streamingMarkdown";
import { useDialogFocusTrap } from "./useDialogFocusTrap";
import "./unifiedProse.css";

export { splitMarkdownBlocks, stabilizeStreamingMarkdown };

const REMARK_PLUGINS = [remarkGfm, remarkMath];
const KATEX_OPTIONS = { trust: false, strict: "ignore", maxExpand: 100, maxSize: 12 } as const;
const HIGHLIGHT_OPTIONS = { detect: false } as const;
const REHYPE_PLUGINS_SETTLED = [
  [rehypeKatex, KATEX_OPTIONS],
  [rehypeHighlight, HIGHLIGHT_OPTIONS],
];
const REHYPE_PLUGINS_STREAMING_ACTIVE = [
  [rehypeKatex, KATEX_OPTIONS],
  [rehypeHighlight, HIGHLIGHT_OPTIONS],
  rehypeStreamTokenFade,
];
const REHYPE_PLUGINS_STREAMING_DEFER_HIGHLIGHT = [
  [rehypeKatex, KATEX_OPTIONS],
  rehypeStreamTokenFade,
];
const REHYPE_PLUGINS_NO_HIGHLIGHT = [[rehypeKatex, KATEX_OPTIONS]];

export type CalloutAlertKind = "tip" | "important" | "warning" | "note";

export interface CalloutAlert {
  kind: CalloutAlertKind;
  titleZh: string;
  titleEn: string;
  body: string;
}

export interface FigureCanvasProps {
  title?: string;
  caption?: string;
  basisLabel?: string;
  children: ReactNode;
  className?: string;
}

export interface UnifiedProseProps {
  text: string;
  streaming?: boolean;
  /** Enables soft per-token fade-in spans on the active streaming tail block (off in settled DOM). */
  fadeTokens?: boolean;
  allowLinks?: boolean | "internal";
  onInternalLinkClick?: (href: string, event: MouseEvent<HTMLAnchorElement>) => void;
  activeQuestionCode?: string | null;
  inlineFigures?: Record<string, ReactNode>;
  className?: string;
}

const CALLOUT_META: Record<
  CalloutAlertKind,
  { titleZh: string; titleEn: string; icon: IconName }
> = {
  tip: { titleZh: "核心直觉", titleEn: "Tip", icon: "sparkles" },
  important: { titleZh: "面试必答得分点", titleEn: "Important", icon: "target" },
  warning: { titleZh: "常见追问陷阱", titleEn: "Warning", icon: "alert" },
  note: { titleZh: "补充说明", titleEn: "Note", icon: "book" },
};

const CALLOUT_PREFIX_RE = /^\s*\[!(TIP|IMPORTANT|WARNING|NOTE)\](?:[ \t]*\r?\n|[ \t]+|$)([\s\S]*)$/i;

const HTML_BLOCK_OR_FORMAT_RE =
  /<(?:p|div|h[1-6]|ul|ol|li|pre|table|thead|tbody|tr|td|th|blockquote|section|article|br|hr|strong|em|dl|dt|dd)\b[^>]*>/i;

export function looksLikeHtml(value: string): boolean {
  return HTML_BLOCK_OR_FORMAT_RE.test(value);
}

const DSML_PAIRED_RE = /<[｜|]+DSML[｜|]+[^>]*>[\s\S]*?<\/[｜|]+DSML[｜|]+[^>]*>/g;
const DSML_TRAILING_UNCLOSED_RE = /<[｜|]+DSML(?:[｜|]+[\s\S]*)?$/g;
const DSML_STRAY_TAG_RE = /<\/?[｜|]+DSML[｜|]+[^>]*>/g;

/**
 * Defense-in-depth sanitizer stripping leaked DeepSeek DSML XML tool-call markup
 * (including incomplete streaming tails) before Markdown rendering or copy/save.
 */
export function stripDsmlMarkup(text: string): string {
  if (!text || !/<\/?[｜|]+DSML/.test(text)) return text;
  return text
    .replace(DSML_PAIRED_RE, "")
    .replace(DSML_TRAILING_UNCLOSED_RE, "")
    .replace(DSML_STRAY_TAG_RE, "")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

const LANGUAGE_LABELS: Record<string, string> = {
  py: "Python",
  python: "Python",
  ts: "TypeScript",
  typescript: "TypeScript",
  tsx: "TSX",
  js: "JavaScript",
  javascript: "JavaScript",
  jsx: "JSX",
  sql: "SQL",
  bash: "Bash",
  sh: "Shell",
  shell: "Shell",
  zsh: "Shell",
  powershell: "PowerShell",
  ps1: "PowerShell",
  json: "JSON",
  yaml: "YAML",
  yml: "YAML",
  go: "Go",
  golang: "Go",
  rust: "Rust",
  rs: "Rust",
  java: "Java",
  cpp: "C++",
  "c++": "C++",
  c: "C",
  html: "HTML",
  xml: "XML",
  css: "CSS",
  scss: "SCSS",
  md: "Markdown",
  markdown: "Markdown",
  dockerfile: "Dockerfile",
  docker: "Dockerfile",
  http: "HTTP",
  graphql: "GraphQL",
  diff: "Diff",
  text: "Text",
  plaintext: "Text",
};

/**
 * Detects GFM alert prefixes ([!TIP], [!IMPORTANT], [!WARNING], [!NOTE]) at the start
 * of a blockquote string and returns structured metadata + body text.
 */
export function parseCalloutAlert(text: string): CalloutAlert | null {
  if (!text) return null;
  const match = CALLOUT_PREFIX_RE.exec(text);
  if (!match) return null;
  const kind = match[1].toLowerCase() as CalloutAlertKind;
  const meta = CALLOUT_META[kind];
  return {
    kind,
    titleZh: meta.titleZh,
    titleEn: meta.titleEn,
    body: match[2].trim(),
  };
}

function isSafeImageSrc(src?: string): boolean {
  if (!src) return false;
  const trimmed = src.trim();
  if (!trimmed) return false;
  if (/^https:\/\//i.test(trimmed)) return true;
  if (trimmed.startsWith("/") && !trimmed.startsWith("//")) return true;
  if (/^data:image\/[a-z0-9.+-]+(?:;[a-z0-9=+-]+)*,/i.test(trimmed)) return true;
  return false;
}

function isSafeLinkHref(href?: string): boolean {
  if (!href) return false;
  const trimmed = href.trim();
  if (!trimmed) return false;
  if (/^https?:\/\//i.test(trimmed)) return true;
  if (trimmed.startsWith("#")) return true;
  if (trimmed.startsWith("/") && !trimmed.startsWith("//")) return true;
  return false;
}

function extractPlainText(node: ReactNode): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractPlainText).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractPlainText(node.props.children);
  }
  return "";
}

function formatLanguageLabel(raw: string): string {
  const lower = raw.toLowerCase();
  if (LANGUAGE_LABELS[lower]) return LANGUAGE_LABELS[lower];
  if (!raw) return "Text";
  return raw.length <= 4 ? raw.toUpperCase() : raw[0].toUpperCase() + raw.slice(1);
}

function extractLanguageFromCodeChild(children: ReactNode): { raw: string; label: string } {
  const arr = Children.toArray(children);
  for (const child of arr) {
    if (isValidElement<{ className?: string }>(child)) {
      const cls = String(child.props.className ?? "");
      const m = /language-([a-zA-Z0-9_+#.-]+)/i.exec(cls);
      if (m && m[1]) {
        return { raw: m[1].toLowerCase(), label: formatLanguageLabel(m[1]) };
      }
    }
  }
  return { raw: "", label: "Text" };
}

function extractCalloutFromBlockquote(
  children: ReactNode,
): { alert: CalloutAlert; content: ReactNode[] } | null {
  const nodes = Children.toArray(children);
  const firstIdx = nodes.findIndex((item) => !(typeof item === "string" && item.trim() === ""));
  if (firstIdx < 0) return null;

  const first = nodes[firstIdx];
  const rest = nodes.slice(firstIdx + 1);

  if (typeof first === "string") {
    const parsed = parseCalloutAlert(first);
    if (!parsed) return null;
    const content: ReactNode[] = parsed.body ? [parsed.body, ...rest] : rest;
    return { alert: parsed, content };
  }

  if (
    isValidElement<{ children?: ReactNode }>(first) &&
    first.type !== "blockquote" &&
    first.type !== "aside"
  ) {
    const pChildren = Children.toArray(first.props.children);
    if (pChildren.length === 0) return null;
    const lead = pChildren[0];
    if (typeof lead !== "string") return null;
    const parsed = parseCalloutAlert(lead);
    if (!parsed) return null;

    const match = CALLOUT_PREFIX_RE.exec(lead);
    const strippedLead = match ? match[2] : parsed.body;
    const nextPChildren: ReactNode[] = [];
    if (strippedLead) nextPChildren.push(strippedLead);
    nextPChildren.push(...pChildren.slice(1));

    const content: ReactNode[] = [];
    const hasMeaningfulP = nextPChildren.some(
      (c) => !(typeof c === "string" && c.trim() === ""),
    );
    if (hasMeaningfulP) {
      content.push(cloneElement(first as ReactElement<{ children?: ReactNode }>, {}, ...nextPChildren));
    }
    content.push(...rest);
    return { alert: parsed, content };
  }

  return null;
}

type ProseSegment =
  | { kind: "markdown"; content: string; key: string }
  | { kind: "figure"; figureKey: string; node: ReactNode; key: string };

const FIGURE_ANCHOR_RE = /<!--\s*figure:([a-zA-Z0-9_.-]+)\s*-->/g;

function splitMarkdownWithFigures(
  text: string,
  inlineFigures?: Record<string, ReactNode>,
): ProseSegment[] {
  if (!inlineFigures || Object.keys(inlineFigures).length === 0) {
    return [{ kind: "markdown", content: text, key: "md-0" }];
  }

  const lines = text.split(/\r?\n/);
  const segments: ProseSegment[] = [];
  let mdBuffer: string[] = [];
  let inCodeFence = false;
  let segIndex = 0;

  const flushMd = () => {
    if (mdBuffer.length > 0) {
      const joined = mdBuffer.join("\n");
      if (joined.trim().length > 0) {
        segments.push({ kind: "markdown", content: joined, key: `md-${segIndex++}` });
      }
      mdBuffer = [];
    }
  };

  for (const line of lines) {
    if (/^[ \t]*```/.test(line)) {
      inCodeFence = !inCodeFence;
      mdBuffer.push(line);
      continue;
    }

    if (inCodeFence) {
      mdBuffer.push(line);
      continue;
    }

    FIGURE_ANCHOR_RE.lastIndex = 0;
    if (!FIGURE_ANCHOR_RE.test(line)) {
      mdBuffer.push(line);
      continue;
    }

    FIGURE_ANCHOR_RE.lastIndex = 0;
    let lastPos = 0;
    let match: RegExpExecArray | null;
    while ((match = FIGURE_ANCHOR_RE.exec(line)) !== null) {
      const before = line.slice(lastPos, match.index);
      if (before.trim()) mdBuffer.push(before);

      const figKey = match[1];
      if (Object.prototype.hasOwnProperty.call(inlineFigures, figKey)) {
        flushMd();
        segments.push({
          kind: "figure",
          figureKey: figKey,
          node: inlineFigures[figKey],
          key: `fig-${figKey}-${segIndex++}`,
        });
      }
      lastPos = match.index + match[0].length;
    }

    const after = line.slice(lastPos);
    if (after.trim()) mdBuffer.push(after);
  }

  flushMd();

  if (segments.length === 0) {
    return [{ kind: "markdown", content: text, key: "md-0" }];
  }
  return segments;
}

export function FigureCanvas({
  title,
  caption,
  basisLabel,
  children,
  className,
}: FigureCanvasProps) {
  const english = useLocale() === "en";
  const figureRef = useRef<HTMLElement | null>(null);
  const lightboxPanelRef = useRef<HTMLDivElement | null>(null);
  const [zoomOpen, setZoomOpen] = useState(false);
  const [inlineExpanded, setInlineExpanded] = useState(false);

  useDialogFocusTrap({
    open: zoomOpen,
    containerRef: lightboxPanelRef,
    onClose: () => setZoomOpen(false),
  });

  function handleZoomToggle() {
    const insideDialog =
      Boolean(figureRef.current) &&
      typeof figureRef.current?.closest === "function" &&
      Boolean(figureRef.current.closest('[role="dialog"], [role="alertdialog"], dialog[open]'));
    if (insideDialog) {
      setInlineExpanded((prev) => !prev);
      return;
    }
    setZoomOpen(true);
  }

  const zoomLabel = inlineExpanded
    ? english
      ? "Restore figure size"
      : "恢复原尺寸"
    : english
      ? "Zoom figure"
      : "放大查看";
  const closeLabel = english ? "Close lightbox" : "关闭预览";
  const headingText = title || caption || (english ? "Figure preview" : "图表预览");

  return (
    <>
      <figure
        ref={figureRef}
        className={`cp-figure-canvas${inlineExpanded ? " is-inline-expanded" : ""}${className ? ` ${className}` : ""}`}
      >
        <div className="cp-figure-head">
          <div className="cp-figure-meta">
            {title && <span className="cp-figure-title">{title}</span>}
            {basisLabel && <span className="cp-figure-basis">{basisLabel}</span>}
          </div>
          <button
            type="button"
            className="cp-figure-zoom-btn"
            data-testid="figure-zoom-btn"
            aria-label={zoomLabel}
            aria-expanded={inlineExpanded || undefined}
            onClick={handleZoomToggle}
          >
            <Icon name="eye" size={14} />
            <span>
              {inlineExpanded
                ? english
                  ? "Shrink"
                  : "收起"
                : english
                  ? "Zoom"
                  : "放大"}
            </span>
          </button>
        </div>
        <div className="cp-figure-stage">{children}</div>
        {caption && <figcaption className="cp-figure-caption">{caption}</figcaption>}
      </figure>

      {zoomOpen && (
        <div
          className="cp-figure-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label={headingText}
          data-testid="figure-lightbox"
          onClick={(event) => {
            if (event.target === event.currentTarget) {
              setZoomOpen(false);
            }
          }}
        >
          <div ref={lightboxPanelRef} tabIndex={-1} className="cp-figure-lightbox-panel">
            <div className="cp-figure-lightbox-bar">
              <div className="cp-figure-lightbox-copy">
                {title && <strong className="cp-figure-lightbox-title">{title}</strong>}
                {caption && <span className="cp-figure-lightbox-caption">{caption}</span>}
              </div>
              <button
                type="button"
                className="cp-figure-lightbox-close"
                aria-label={closeLabel}
                onClick={() => setZoomOpen(false)}
              >
                <Icon name="close" size={16} />
              </button>
            </div>
            <div className="cp-figure-lightbox-stage">{children}</div>
          </div>
        </div>
      )}
    </>
  );
}

function CodeBlock({ children, streaming }: { children?: ReactNode; streaming?: boolean }) {
  const english = useLocale() === "en";
  const preRef = useRef<HTMLPreElement>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

  const { raw: langRaw, label: langLabel } = useMemo(
    () => extractLanguageFromCodeChild(children),
    [children],
  );
  const plainCode = useMemo(() => extractPlainText(children), [children]);

  useEffect(() => {
    return () => {
      if (timerRef.current != null) clearTimeout(timerRef.current);
    };
  }, []);

  if (langRaw === "mermaid" && !streaming && plainCode.trim()) {
    return <MermaidFigure code={plainCode} />;
  }

  async function handleCopy() {
    const codeText = preRef.current?.textContent ?? extractPlainText(children);
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(codeText);
        setCopyState("copied");
      } else {
        setCopyState("failed");
      }
    } catch {
      setCopyState("failed");
    }
    if (timerRef.current != null) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => {
      setCopyState("idle");
    }, 2000);
  }

  const buttonText =
    copyState === "copied"
      ? english
        ? "Copied ✓"
        : "已复制 ✓"
      : copyState === "failed"
        ? english
          ? "Select to copy"
          : "请手动复制"
        : english
          ? "Copy code"
          : "复制代码";

  return (
    <div className="cp-prose-code" data-language={langRaw || "text"}>
      <div className="cp-prose-code-head">
        <span className="cp-prose-code-lang" data-testid="code-lang-badge">
          {langLabel}
        </span>
        <button
          type="button"
          className={`cp-prose-code-copy${copyState === "copied" ? " is-copied" : ""}`}
          data-testid="code-copy-btn"
          onClick={() => void handleCopy()}
        >
          <span className="cp-prose-code-pill">
            <Icon name={copyState === "copied" ? "check" : "clipboard"} size={13} />
            <span>{buttonText}</span>
          </span>
        </button>
      </div>
      <pre ref={preRef}>{children}</pre>
    </div>
  );
}

interface MarkdownBlockProps {
  content: string;
  components: Components;
  allowLinks: boolean | "internal";
  fadeTokens?: boolean;
  deferHighlight?: boolean;
}

const MemoMarkdownBlock = memo(function MemoMarkdownBlock({
  content,
  components,
  allowLinks,
  fadeTokens = false,
  deferHighlight = false,
}: MarkdownBlockProps) {
  const rehypePlugins = fadeTokens
    ? deferHighlight
      ? REHYPE_PLUGINS_STREAMING_DEFER_HIGHLIGHT
      : REHYPE_PLUGINS_STREAMING_ACTIVE
    : deferHighlight
      ? REHYPE_PLUGINS_NO_HIGHLIGHT
      : REHYPE_PLUGINS_SETTLED;
  return (
    <Markdown
      skipHtml
      remarkPlugins={REMARK_PLUGINS}
      rehypePlugins={rehypePlugins as never}
      components={components}
      disallowedElements={allowLinks ? undefined : ["a"]}
      unwrapDisallowed={!allowLinks}
    >
      {content}
    </Markdown>
  );
});

export function UnifiedProse({
  text,
  streaming = false,
  fadeTokens = false,
  allowLinks = true,
  onInternalLinkClick,
  activeQuestionCode,
  inlineFigures,
  className,
}: UnifiedProseProps) {
  const english = useLocale() === "en";

  const sanitizedText = useMemo(() => stripDsmlMarkup(text), [text]);

  const segments = useMemo(
    () => splitMarkdownWithFigures(sanitizedText, inlineFigures),
    [sanitizedText, inlineFigures],
  );

  const lastMarkdownSegIdx = useMemo(() => {
    for (let i = segments.length - 1; i >= 0; i--) {
      if (segments[i].kind === "markdown") return i;
    }
    return -1;
  }, [segments]);

  const components = useMemo<Components>(
    () => ({
      pre: ({ children }) => <CodeBlock streaming={streaming}>{children}</CodeBlock>,
      table: ({ children }) => (
        <div className="cp-prose-table-wrap">
          <table className="cp-prose-table">{children}</table>
        </div>
      ),
      p: ({ node, children }) => {
        const hasImageChild = Boolean(
          node?.children?.some(
            (child) => child.type === "element" && child.tagName === "img",
          ),
        );
        if (hasImageChild) {
          return <div className="cp-prose-figure-paragraph">{children}</div>;
        }
        return <p>{children}</p>;
      },
      img: ({ src, alt, title }) => {
        if (!isSafeImageSrc(src)) {
          return (
            <span className="cp-prose-img-fallback">
              {alt || (english ? "Image" : "图片")}
            </span>
          );
        }
        return (
          <FigureCanvas title={title || undefined} caption={alt || undefined}>
            <img
              src={src}
              alt={alt ?? ""}
              loading="lazy"
              decoding="async"
              className="cp-figure-img"
            />
          </FigureCanvas>
        );
      },
      blockquote: ({ children }) => {
        const extracted = extractCalloutFromBlockquote(children);
        if (extracted) {
          const { alert, content } = extracted;
          const meta = CALLOUT_META[alert.kind];
          return (
            <aside
              className={`cp-prose-callout cp-prose-callout--${alert.kind}`}
              data-callout-kind={alert.kind}
              role="note"
            >
              <div className="cp-prose-callout-head">
                <span className="cp-prose-callout-icon" aria-hidden="true">
                  <Icon name={meta.icon} size={15} />
                </span>
                <span className="cp-prose-callout-title">
                  {english ? alert.titleEn : alert.titleZh}
                </span>
              </div>
              <div className="cp-prose-callout-body">{content}</div>
            </aside>
          );
        }
        return <blockquote className="cp-prose-quote">{children}</blockquote>;
      },
      a: ({ href, children }) => {
        if (allowLinks === "internal") {
          if (!isAllowedInternalEntityRoute(href)) {
            return <span>{children}</span>;
          }
          const parsed = parseInternalEntityLink(href);
          const chipIcon: IconName =
            parsed.kind === "question"
              ? "book"
              : parsed.kind === "lesson"
                ? "sparkles"
                : parsed.kind === "project"
                  ? "folder"
                  : parsed.kind === "exam"
                    ? "target"
                    : "file";
          const isActive =
            Boolean(activeQuestionCode) &&
            parsed.kind === "question" &&
            parsed.shortCode === activeQuestionCode;
          return (
            <a
              href={href}
              className={`cp-prose-entity-chip cp-prose-entity-chip--${parsed.kind}${isActive ? " is-active" : ""}`}
              data-entity-kind={parsed.kind}
              data-question-code={parsed.shortCode}
              data-testid={
                parsed.kind === "question" && parsed.shortCode
                  ? `chat-entity-link-${parsed.shortCode}`
                  : "chat-entity-link"
              }
              onClick={(event) => {
                if (
                  !onInternalLinkClick ||
                  event.metaKey ||
                  event.ctrlKey ||
                  event.shiftKey ||
                  event.altKey ||
                  event.button !== 0
                ) {
                  return;
                }
                event.preventDefault();
                onInternalLinkClick(href, event);
              }}
            >
              <span className="cp-prose-entity-chip-icon" aria-hidden="true">
                <Icon name={chipIcon} size={12} />
              </span>
              <span className="cp-prose-entity-chip-label">{children}</span>
              {parsed.shortCode ? (
                <span className="cp-prose-entity-chip-code">{parsed.shortCode}</span>
              ) : null}
            </a>
          );
        }
        if (!allowLinks || !isSafeLinkHref(href)) {
          return <span>{children}</span>;
        }
        const external = /^https?:\/\//i.test(href ?? "");
        return (
          <a
            href={href}
            target={external ? "_blank" : undefined}
            rel={external ? "noopener noreferrer" : undefined}
          >
            {children}
          </a>
        );
      },
    }),
    [activeQuestionCode, allowLinks, english, onInternalLinkClick, streaming],
  );

  return (
    <div
      className={`cp-prose${streaming ? " is-streaming" : ""}${className ? ` ${className}` : ""}`}
      data-streaming={streaming ? "true" : undefined}
    >
      {segments.map((segment, segIdx) => {
        if (segment.kind === "figure") {
          return (
            <div
              key={segment.key}
              className="cp-prose-inline-figure"
              data-figure-key={segment.figureKey}
            >
              {segment.node}
            </div>
          );
        }
        const isActiveSeg = streaming && segIdx === lastMarkdownSegIdx;
        if (!isActiveSeg) {
          return (
            <MemoMarkdownBlock
              key={segment.key}
              content={segment.content}
              components={components}
              allowLinks={allowLinks}
            />
          );
        }
        // Streaming block-level memoization: settled blocks [0..n-2] stay frozen in O(1);
        // only the trailing active block stabilizes & fades in newly arrived tokens.
        const blocks = splitMarkdownBlocks(segment.content);
        if (blocks.length === 0) return null;
        return blocks.map((blk, blkIdx) => {
          const isTail = blkIdx === blocks.length - 1;
          const content = isTail ? stabilizeStreamingMarkdown(blk) : blk;
          const deferHighlight = isTail && isLargeUnclosedCodeBlock(blk);
          return (
            <MemoMarkdownBlock
              key={`${segment.key}-b${blkIdx}`}
              content={content}
              components={components}
              allowLinks={allowLinks}
              fadeTokens={isTail && fadeTokens}
              deferHighlight={deferHighlight}
            />
          );
        });
      })}
    </div>
  );
}

export default UnifiedProse;
