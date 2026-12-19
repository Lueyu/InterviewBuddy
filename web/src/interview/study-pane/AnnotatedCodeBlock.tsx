import { useMemo, useRef, useState } from "react";
import { triggerTactile } from "../kit/tactileFeedback";

export interface WalkthroughCodeRef {
  repo?: string;
  path: string;
  symbol?: string;
  start_line?: number;
  end_line?: number;
}

export interface WalkthroughAnnotation {
  lines: string; // e.g. "247-249" or "250"
  title: string;
  body: string;
  tone?: "accent" | "pass" | "warn" | "risk";
}

export interface WalkthroughBlockSpec {
  title?: string;
  language?: string;
  code: string;
  start_line?: number;
  code_ref?: WalkthroughCodeRef;
  annotations?: WalkthroughAnnotation[];
}

export interface LiveSourceAskPayload {
  quotedText: string;
  codeRef?: WalkthroughCodeRef;
  action: "ask_excerpt" | "explain_with_live_source";
}

function resolveAnnotationLines(ann: WalkthroughAnnotation): string {
  const raw = ann as WalkthroughAnnotation & {
    line?: unknown;
    start_line?: unknown;
    end_line?: unknown;
  };
  if (typeof raw.lines === "string" && raw.lines.trim()) return raw.lines.trim();
  if (typeof raw.lines === "number" && Number.isFinite(raw.lines)) return `L${Math.trunc(raw.lines)}`;
  if (typeof raw.line === "number" && Number.isFinite(raw.line)) return `L${Math.trunc(raw.line)}`;
  if (typeof raw.line === "string" && raw.line.trim()) {
    const trimmed = raw.line.trim();
    return /^L/i.test(trimmed) ? trimmed : `L${trimmed}`;
  }
  if (typeof raw.start_line === "number" && Number.isFinite(raw.start_line)) {
    const start = Math.trunc(raw.start_line);
    if (typeof raw.end_line === "number" && Number.isFinite(raw.end_line) && Math.trunc(raw.end_line) !== start) {
      return `L${start}-L${Math.trunc(raw.end_line)}`;
    }
    return `L${start}`;
  }
  return "";
}

function parseLineRange(spec: unknown): [number, number] | null {
  if (typeof spec !== "string" && typeof spec !== "number") return null;
  const text = String(spec).trim();
  if (!text) return null;
  const m = text.match(/^L?(\d+)(?:\s*[-–~]\s*L?(\d+))?$/i);
  if (!m) return null;
  const start = Number(m[1]);
  const end = m[2] ? Number(m[2]) : start;
  return Number.isFinite(start) && Number.isFinite(end) ? [Math.min(start, end), Math.max(start, end)] : null;
}

const TOKEN_RE =
  /(#[^\n]*$|\/\/[^\n]*$|--[^\n]*$)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)|(\b(?:async|await|def|class|return|if|elif|else|for|while|try|except|finally|with|from|import|as|raise|yield|lambda|None|True|False|const|let|var|function|interface|type|export|SELECT|FROM|WHERE|SET|LOCAL|ORDER|BY|LIMIT|JOIN|INSERT|UPDATE|CREATE|INDEX|AND|OR|NOT|IN|AS)\b)|(\b\d+(?:\.\d+)?\b)/gm;

function renderHighlightedLine(line: string) {
  if (!line) return "\u00a0";
  const parts: Array<{ text: string; cls?: string }> = [];
  let lastIndex = 0;
  TOKEN_RE.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = TOKEN_RE.exec(line)) !== null) {
    if (match.index > lastIndex) {
      parts.push({ text: line.slice(lastIndex, match.index) });
    }
    const cls = match[1]
      ? "cp-syn-cmt"
      : match[2]
        ? "cp-syn-str"
        : match[3]
          ? "cp-syn-kw"
          : "cp-syn-num";
    parts.push({ text: match[0], cls });
    lastIndex = match.index + match[0].length;
    if (match[0].length === 0) TOKEN_RE.lastIndex += 1;
  }
  if (lastIndex < line.length) {
    parts.push({ text: line.slice(lastIndex) });
  }
  return parts.map((p, idx) =>
    p.cls ? (
      <span key={idx} className={p.cls}>
        {p.text}
      </span>
    ) : (
      <span key={idx}>{p.text}</span>
    ),
  );
}

export function AnnotatedCodeBlock({
  spec,
  repoScanAllowed = true,
  liveDeviceOnline = false,
  cloudSourceAllowed = true,
  onAsk,
  english = false,
}: {
  spec: WalkthroughBlockSpec;
  repoScanAllowed?: boolean;
  liveDeviceOnline?: boolean;
  cloudSourceAllowed?: boolean;
  onAsk?: (payload: LiveSourceAskPayload) => void;
  english?: boolean;
}) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const startLine = spec.start_line ?? spec.code_ref?.start_line ?? 1;
  const codeLines = useMemo(() => spec.code.replace(/\r\n/g, "\n").split("\n"), [spec.code]);
  const annotations = useMemo(
    () =>
      Array.isArray(spec.annotations)
        ? spec.annotations.filter((ann): ann is WalkthroughAnnotation => Boolean(ann && typeof ann === "object"))
        : [],
    [spec.annotations],
  );
  const [activeAnnIdx, setActiveAnnIdx] = useState<number>(annotations.length > 0 ? 0 : -1);
  const [copied, setCopied] = useState(false);
  const lineRefs = useRef<Map<number, HTMLDivElement>>(new Map());

  const resolvedLines = useMemo(
    () => annotations.map((ann) => resolveAnnotationLines(ann)),
    [annotations],
  );
  const parsedRanges = useMemo(
    () => resolvedLines.map((lineSpec) => parseLineRange(lineSpec)),
    [resolvedLines],
  );
  const activeRange = activeAnnIdx >= 0 ? parsedRanges[activeAnnIdx] : null;

  const canReadLiveSource = Boolean(spec.code_ref && repoScanAllowed && liveDeviceOnline && cloudSourceAllowed);
  const liveDisabledReason = !liveDeviceOnline
    ? copy("本地电脑未连接，将先基于讲义片段讲解（如需读取本地源码请运行 interviewbuddy daemon start）", "Local computer offline; explaining from lesson excerpt.")
    : !cloudSourceAllowed
      ? copy("请在「设置 → 设备与隐私」开启本机源码联动授权", "Enable local source transfer in Settings → Devices.")
      : "";

  const selectAnnotation = (idx: number) => {
    triggerTactile("tick");
    setActiveAnnIdx(idx);
    const rng = parsedRanges[idx];
    if (rng) {
      const targetEl = lineRefs.current.get(rng[0]);
      targetEl?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  };

  const selectLine = (lineNo: number) => {
    const matchIdx = parsedRanges.findIndex((rng) => rng && lineNo >= rng[0] && lineNo <= rng[1]);
    if (matchIdx >= 0) {
      triggerTactile("tick");
      setActiveAnnIdx(matchIdx);
    }
  };

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(spec.code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      /* ignore clipboard denial */
    }
  };

  const activeSnippet = useMemo(() => {
    if (!activeRange) return spec.code.slice(0, 900);
    const [s, e] = activeRange;
    return codeLines
      .map((text, idx) => ({ no: startLine + idx, text }))
      .filter((item) => item.no >= s && item.no <= e)
      .map((item) => `${item.no}: ${item.text}`)
      .join("\n")
      .slice(0, 1000);
  }, [activeRange, codeLines, spec.code, startLine]);

  const effectiveCodeRef = useMemo<WalkthroughCodeRef | undefined>(() => {
    if (!spec.code_ref) return undefined;
    return {
      ...spec.code_ref,
      start_line: activeRange ? activeRange[0] : (spec.code_ref.start_line ?? startLine),
      end_line: activeRange ? activeRange[1] : (spec.code_ref.end_line ?? startLine + codeLines.length - 1),
    };
  }, [activeRange, codeLines.length, spec.code_ref, startLine]);

  return (
    <section
      className="cp-ac-card"
      data-testid="annotated-code-block"
      data-code-ref={spec.code_ref ? JSON.stringify(spec.code_ref) : undefined}
    >
      <header className="cp-ac-head">
        <div className="cp-ac-path-group">
          <span className="cp-ac-path cp-tabular">
            {spec.code_ref?.path || spec.title || (spec.language ?? "code")}
          </span>
          {spec.code_ref?.symbol ? (
            <span className="cp-ac-symbol cp-tabular">
              {spec.code_ref.symbol} · L{startLine}-{startLine + codeLines.length - 1}
            </span>
          ) : null}
        </div>
        <div className="cp-ac-actions">
          {spec.code_ref && repoScanAllowed ? (
            <span className={`cp-ac-live-badge${canReadLiveSource ? " is-online" : " is-offline"}`}>
              <span className="cp-ac-live-dot" aria-hidden="true" />
              {canReadLiveSource
                ? copy("本机已连接", "Local ready")
                : !liveDeviceOnline
                  ? copy("本机未连接", "Offline")
                  : copy("未授权上云", "Opt-in required")}
            </span>
          ) : null}
          <button type="button" className="cp-ac-btn" onClick={() => void handleCopy()}>
            {copied ? copy("已复制", "Copied") : copy("复制", "Copy")}
          </button>
          {onAsk ? (
            <button
              type="button"
              className="cp-ac-btn"
              data-testid="code-ask-excerpt-btn"
              onClick={() =>
                onAsk({
                  quotedText: activeSnippet,
                  codeRef: effectiveCodeRef,
                  action: "ask_excerpt",
                })
              }
            >
              {copy("问这段", "Ask this")}
            </button>
          ) : null}
          {onAsk && spec.code_ref && repoScanAllowed ? (
            <button
              type="button"
              className="cp-ac-btn is-primary"
              data-testid="code-explain-live-btn"
              disabled={!canReadLiveSource}
              title={liveDisabledReason || copy("核对本机最新代码讲透", "Verify against live code from your paired computer")}
              onClick={() =>
                onAsk({
                  quotedText: activeSnippet,
                  codeRef: effectiveCodeRef,
                  action: "explain_with_live_source",
                })
              }
            >
              {copy("读本机源码讲透", "Read live source")}
            </button>
          ) : null}
        </div>
      </header>

      <div className={`cp-ac-body${annotations.length > 0 ? " has-annotations" : ""}`}>
        <div className="cp-ac-code" role="region" aria-label={spec.code_ref?.path || "Source code"}>
          {codeLines.map((line, idx) => {
            const lineNo = startLine + idx;
            const isHighlighted = Boolean(activeRange && lineNo >= activeRange[0] && lineNo <= activeRange[1]);
            const hasLinkedAnn = parsedRanges.some((rng) => rng && lineNo >= rng[0] && lineNo <= rng[1]);
            return (
              <div
                key={lineNo}
                ref={(el) => {
                  if (el) lineRefs.current.set(lineNo, el);
                  else lineRefs.current.delete(lineNo);
                }}
                className={`cp-ac-line${isHighlighted ? " is-highlighted" : ""}${hasLinkedAnn ? " is-clickable" : ""}`}
                onClick={() => selectLine(lineNo)}
              >
                <span className="cp-ac-ln cp-tabular" aria-hidden="true">
                  {lineNo}
                </span>
                <code className="cp-ac-src">{renderHighlightedLine(line)}</code>
              </div>
            );
          })}
        </div>

        {annotations.length > 0 ? (
          <aside className="cp-ac-notes" aria-label={copy("逐段机制批注", "Line annotations")}>
            {annotations.map((ann, idx) => {
              const active = idx === activeAnnIdx;
              const rawAnn = ann as WalkthroughAnnotation & { label?: unknown; explanation?: unknown };
              const lineSpec = resolvedLines[idx] ?? "";
              const lineBadge = lineSpec ? `L${lineSpec.replace(/^L/i, "")}` : "";
              const noteTitle =
                typeof ann.title === "string" && ann.title.trim()
                  ? ann.title
                  : typeof rawAnn.label === "string"
                    ? rawAnn.label
                    : "";
              const noteBody =
                typeof ann.body === "string" && ann.body.trim()
                  ? ann.body
                  : typeof rawAnn.explanation === "string"
                    ? rawAnn.explanation
                    : "";
              return (
                <button
                  key={`${lineSpec}-${idx}`}
                  type="button"
                  className={`cp-ac-note-card${active ? " is-active" : ""}${ann.tone ? ` is-${ann.tone}` : ""}`}
                  aria-pressed={active}
                  onClick={() => selectAnnotation(idx)}
                >
                  <div className="cp-ac-note-head">
                    {lineBadge ? <span className="cp-ac-note-range cp-tabular">{lineBadge}</span> : null}
                    <strong>{noteTitle}</strong>
                  </div>
                  {noteBody ? <p>{noteBody}</p> : null}
                </button>
              );
            })}
          </aside>
        ) : null}
      </div>
    </section>
  );
}
