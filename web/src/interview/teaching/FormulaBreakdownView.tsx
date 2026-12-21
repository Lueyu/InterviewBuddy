import katex from "katex";
import "katex/dist/katex.min.css";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { triggerTactile } from "../kit/tactileFeedback";
import { InlineCodeText } from "./InlineCodeText";
import { VisualCanvasViewport } from "./VisualCanvasViewport";
import type { FormulaBreakdownBlock } from "./teachingTypes";
import { formatDisplayLatex } from "./viewportMath";

type CopyFn = (zh: string, en: string) => string;

const KATEX_OPTIONS = {
  displayMode: true,
  trust: false,
  strict: "ignore" as const,
  maxExpand: 100,
  maxSize: 12,
};

export function FormulaBreakdownView({
  block,
  copy,
  english = false,
}: {
  block: FormulaBreakdownBlock;
  copy: CopyFn;
  english?: boolean;
}) {
  const terms = block.terms ?? [];
  const [activeIdx, setActiveIdx] = useState<number>(0);
  const [dims, setDims] = useState<{ width: number; height: number }>({
    width: 640,
    height: 148,
  });
  const measureRef = useRef<HTMLDivElement>(null);

  const renderedHtml = useMemo(() => {
    const formatted = formatDisplayLatex(block.latex);
    if (formatted !== block.latex) {
      try {
        return katex.renderToString(formatted, { ...KATEX_OPTIONS, throwOnError: true });
      } catch {
        // Fall through to raw LaTeX rendering if gathered wrapping trips an exotic macro
      }
    }
    try {
      return katex.renderToString(block.latex, { ...KATEX_OPTIONS, throwOnError: false });
    } catch {
      return null;
    }
  }, [block.latex]);

  useLayoutEffect(() => {
    const el = measureRef.current;
    if (!el) return;
    let cancelled = false;

    const measure = () => {
      if (cancelled || !measureRef.current) return;
      const node = measureRef.current;
      const rawW = Math.max(node.scrollWidth || 0, node.offsetWidth || 0);
      const rawH = Math.max(node.scrollHeight || 0, node.offsetHeight || 0);
      if (!Number.isFinite(rawW) || !Number.isFinite(rawH) || rawW <= 0 || rawH <= 0) {
        return;
      }
      const nextW = Math.ceil(rawW) + 8;
      const nextH = Math.ceil(rawH) + 8;
      setDims((prev) =>
        Math.abs(prev.width - nextW) <= 1 && Math.abs(prev.height - nextH) <= 1
          ? prev
          : { width: nextW, height: nextH },
      );
    };

    measure();
    const observer =
      typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : null;
    observer?.observe(el);

    if (typeof document !== "undefined" && document.fonts?.ready) {
      void document.fonts.ready.then(() => {
        if (!cancelled) measure();
      });
    }

    return () => {
      cancelled = true;
      observer?.disconnect();
    };
  }, [renderedHtml, block.latex]);

  const safeActiveIdx = terms.length > 0 ? Math.min(Math.max(0, activeIdx), terms.length - 1) : 0;
  const activeTerm = terms[safeActiveIdx];

  return (
    <div className="cp-tb-formula">
      <VisualCanvasViewport
        title={block.title}
        badge={copy("公式拆解", "Formula")}
        contentWidth={dims.width}
        contentHeight={dims.height}
        scaleMode="css-transform"
        shellClassName="cp-tb-dagre-shell cp-tb-formula-shell"
        testId="formula-canvas"
        fullscreenBtnTestId="formula-fullscreen-btn"
        english={english}
        renderContent={({ isFullscreen }) =>
          renderedHtml ? (
            <div
              ref={isFullscreen ? undefined : measureRef}
              className="cp-tb-katex-box"
              dangerouslySetInnerHTML={{ __html: renderedHtml }}
            />
          ) : (
            <div ref={isFullscreen ? undefined : measureRef} className="cp-tb-katex-box">
              <code className="cp-tb-formula-fallback">{block.latex}</code>
            </div>
          )
        }
        renderFooter={
          terms.length > 0
            ? ({ isFullscreen }) => (
                <div className="cp-vp-formula-footer">
                  <div
                    className="cp-tb-term-pills"
                    role="tablist"
                    aria-label={copy("公式符号", "Formula terms")}
                  >
                    {terms.map((term, idx) => (
                      <button
                        key={`${term.symbol}-${idx}`}
                        type="button"
                        role="tab"
                        aria-selected={idx === safeActiveIdx}
                        className={`cp-tb-term-pill cp-tb-tone-${term.tone ?? "accent"}${idx === safeActiveIdx ? " is-active" : ""}`}
                        onClick={() => {
                          triggerTactile("tick");
                          setActiveIdx(idx);
                        }}
                        onMouseEnter={() => setActiveIdx(idx)}
                      >
                        <span className="cp-tabular">{term.symbol}</span>
                      </button>
                    ))}
                  </div>
                  {isFullscreen && activeTerm ? (
                    <div className="cp-vp-formula-detail" aria-live="polite">
                      <strong>{activeTerm.title}</strong>
                      <span>
                        <InlineCodeText text={activeTerm.explanation} />
                      </span>
                    </div>
                  ) : null}
                </div>
              )
            : undefined
        }
      />

      {terms.length > 0 ? (
        <div className="cp-tb-term-grid">
          {terms.map((term, idx) => (
            <button
              key={`${term.symbol}-${idx}`}
              type="button"
              className={`cp-tb-term-card cp-tb-tone-${term.tone ?? "accent"}${idx === safeActiveIdx ? " is-active" : ""}`}
              aria-pressed={idx === safeActiveIdx}
              onMouseEnter={() => setActiveIdx(idx)}
              onClick={() => {
                triggerTactile("tick");
                setActiveIdx(idx);
              }}
            >
              <div className="cp-tb-term-head">
                <span className="cp-tb-term-sym cp-tabular">{term.symbol}</span>
                <strong>{term.title}</strong>
              </div>
              <p>
                <InlineCodeText text={term.explanation} />
              </p>
            </button>
          ))}
        </div>
      ) : null}
      {block.footnote ? (
        <p className="cp-tb-footnote">
          <InlineCodeText text={block.footnote} />
        </p>
      ) : null}
    </div>
  );
}
