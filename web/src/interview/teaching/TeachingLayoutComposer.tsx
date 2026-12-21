import { useEffect, useRef, useState } from "react";
import { useLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import { triggerTactile } from "../kit/tactileFeedback";
import type { JdBattlegroundCardData } from "../chat/JdBattlegroundCard";
import { TeachingBlockBody } from "./TeachingRenderers";
import {
  blockCategoryMeta,
  composeTeachingGrid,
  type TeachingBlock,
  type TeachingEvidence,
} from "./teachingTypes";
import "./teaching.css";

interface TeachingLayoutComposerProps {
  messageId: number;
  blocks?: TeachingBlock[] | null;
  sources?: TeachingEvidence[];
  onRetest?: (topic: string) => void;
  sessionId?: number;
  onStartMock?: (durationMinutes: 15 | 30 | 45, block: JdBattlegroundCardData) => void;
}

const BLOCK_VISUAL_PRIORITY: Record<string, number> = {
  diagram: 0,
  analogy_card: 0,
  chart: 1,
  mindmap: 1,
  formula_breakdown: 1,
  table: 2,
  step_stepper: 2,
  code_block: 2,
  interactive_lab: 3,
  demo: 3,
  interview_playbook: 4,
  micro_check: 5,
  coach_retake_card: 6,
  jd_battleground_card: 7,
};

function sortBlocksVisualFirst(blocks: TeachingBlock[]): TeachingBlock[] {
  if (blocks.length <= 1) return blocks;
  return blocks
    .map((block, idx) => ({ block, idx }))
    .sort((a, b) => {
      const pa = BLOCK_VISUAL_PRIORITY[a.block.type] ?? 3;
      const pb = BLOCK_VISUAL_PRIORITY[b.block.type] ?? 3;
      if (pa !== pb) return pa - pb;
      return a.idx - b.idx;
    })
    .map((item) => item.block);
}

function TeachingCard({
  anchorId,
  slotIndex,
  span,
  block,
  sources,
  onRetest,
  sessionId,
  onStartMock,
  copy,
}: {
  anchorId: string;
  slotIndex: number;
  span: "half" | "full";
  block: TeachingBlock;
  sources: TeachingEvidence[];
  onRetest?: (topic: string) => void;
  sessionId?: number;
  onStartMock?: (durationMinutes: 15 | 30 | 45, block: JdBattlegroundCardData) => void;
  copy: (zh: string, en: string) => string;
}) {
  const [zoom, setZoom] = useState(false);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const zoomTrigger = useRef<HTMLButtonElement>(null);
  const meta = blockCategoryMeta(block, copy);

  const closeZoom = () => {
    dialogRef.current?.close?.();
    setZoom(false);
  };

  useEffect(() => {
    if (zoom && dialogRef.current && !dialogRef.current.open) {
      // WebKit does not focus a tapped button. Give the native dialog a return target.
      zoomTrigger.current?.focus({ preventScroll: true });
      dialogRef.current.showModal?.();
    }
  }, [zoom]);

  const sectionNum = String(slotIndex + 1).padStart(2, "0");
  const isLayeredArchitecture =
    block.type === "diagram" &&
    block.kind === "layered_architecture" &&
    Array.isArray(block.layers) &&
    block.layers.length > 0;
  const hasBuiltInViewport =
    block.type === "mindmap" ||
    block.type === "formula_breakdown" ||
    (block.type === "diagram" && !isLayeredArchitecture);

  return (
    <section
      id={anchorId}
      className={`cp-tb-card cp-tb-span-${span} cp-tb-tone-${meta.tone}`}
      data-block-type={block.type}
      data-span={span}
    >
      <header className="cp-tb-card-head">
        <div className="cp-tb-card-title-wrap">
          <span className={`cp-tb-sec-pill cp-tb-sec-${meta.tone}`}>
            <Icon name={meta.icon} size={12} />
            <span className="cp-tabular">
              {copy(`SECTION ${sectionNum} · `, `SEC ${sectionNum} · `)}
              {meta.badgeLabel}
            </span>
          </span>
          <h4 className="cp-tb-card-title">{block.title}</h4>
        </div>
        {!hasBuiltInViewport ? (
          <button
            ref={zoomTrigger}
            type="button"
            className="cp-tb-zoom-btn"
            aria-label={copy(`放大查看：${block.title}`, `Expand: ${block.title}`)}
            onClick={() => {
              triggerTactile("tick");
              setZoom(true);
            }}
          >
            {copy("放大", "Expand")}
          </button>
        ) : null}
      </header>

      <div className="cp-tb-card-body">
        <TeachingBlockBody
          block={block}
          sources={sources}
          onRetest={onRetest}
          sessionId={sessionId}
          onStartMock={onStartMock}
        />
      </div>

      <footer className="cp-tb-card-foot">
        <p className="cp-tb-card-summary">{block.summary}</p>
        <details className="cp-tb-json-disclosure">
          <summary>{copy("结构化源码", "Structured source")}</summary>
          <pre>{JSON.stringify(block, null, 2)}</pre>
        </details>
      </footer>

      {zoom ? (
        <dialog
          ref={dialogRef}
          className="cp-tb-dialog"
          aria-label={block.title}
          onClose={() => setZoom(false)}
          onClick={(ev) => {
            if (ev.target === dialogRef.current) {
              closeZoom();
            }
          }}
        >
          <div className="cp-tb-dialog-head">
            <div>
              <span className={`cp-tb-sec-pill cp-tb-sec-${meta.tone}`}>{meta.badgeLabel}</span>
              <h3>{block.title}</h3>
            </div>
            <button type="button" className="cp-tb-zoom-btn" onClick={closeZoom}>
              {copy("关闭", "Close")}
            </button>
          </div>
          <div className="cp-tb-dialog-body">
            <TeachingBlockBody
              block={block}
              sources={sources}
              sessionId={sessionId}
              onStartMock={
                onStartMock
                  ? (dur, b) => {
                      closeZoom();
                      onStartMock(dur, b);
                    }
                  : undefined
              }
              onRetest={
                onRetest
                  ? (topic) => {
                      closeZoom();
                      onRetest(topic);
                    }
                  : undefined
              }
            />
            <p className="cp-tb-card-summary">{block.summary}</p>
          </div>
        </dialog>
      ) : null}
    </section>
  );
}

/**
 * Dynamic Visual Teaching Composer (W4):
 * - 0 cards -> returns null (pure Markdown response)
 * - 1 card -> single full-width ceramic card
 * - >=2 cards -> dynamic Section quick-nav pill bar + equal-height 2-col/full-width grid
 */
export function TeachingLayoutComposer({
  messageId,
  blocks,
  sources = [],
  onRetest,
  sessionId,
  onStartMock,
}: TeachingLayoutComposerProps) {
  const locale = useLocale();
  const copy = (zh: string, en: string) => (locale === "en" ? en : zh);
  const [activeAnchor, setActiveAnchor] = useState<string>("");

  const safeBlocks = Array.isArray(blocks) ? sortBlocksVisualFirst(blocks) : [];
  if (safeBlocks.length === 0) return null;

  const slots = composeTeachingGrid(safeBlocks);
  const showQuickNav = slots.length >= 2;
  const toolNames = safeBlocks
    .map((b) => b.tool || b.type)
    .filter((v, idx, arr) => arr.indexOf(v) === idx);

  const jumpTo = (anchorId: string) => {
    triggerTactile("tick");
    setActiveAnchor(anchorId);
    if (typeof document !== "undefined") {
      const target = document.getElementById(anchorId);
      target?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
    }
  };

  return (
    <div
      className="cp-tb-composer"
      data-card-count={slots.length}
      aria-label={copy("视觉教学卡片编排", "Visual teaching cards")}
    >
      {showQuickNav ? (
        <div className="cp-tb-nav-bar">
          <div className="cp-tb-nav-meta">
            <span className="cp-tb-live-dot" aria-hidden="true" />
            <span>
              {copy(`自主编排 ${slots.length} 项视觉工具`, `${slots.length} visual teaching tools`)}
            </span>
            <span className="cp-tb-tool-list cp-tabular">
              {toolNames.slice(0, 3).join(" · ")}
              {toolNames.length > 3 ? ` +${toolNames.length - 3}` : ""}
            </span>
          </div>
          <nav
            className="cp-tb-nav-pills"
            aria-label={copy("视觉卡片快速跳转", "Jump to teaching section")}
          >
            {slots.map((slot) => {
              const anchorId = `cp-tb-${messageId}-${slot.block.id}`;
              const meta = blockCategoryMeta(slot.block, copy);
              const isCurrent = activeAnchor === anchorId;
              return (
                <button
                  key={anchorId}
                  type="button"
                  className={`cp-tb-nav-pill${isCurrent ? " is-active" : ""}`}
                  onClick={() => jumpTo(anchorId)}
                >
                  <span className="cp-tabular">{slot.index + 1}</span>
                  <span>{meta.shortLabel}</span>
                </button>
              );
            })}
          </nav>
        </div>
      ) : null}

      <div className="cp-tb-grid">
        {slots.map((slot) => (
          <TeachingCard
            key={slot.block.id}
            anchorId={`cp-tb-${messageId}-${slot.block.id}`}
            slotIndex={slot.index}
            span={slot.span}
            block={slot.block}
            sources={sources}
            onRetest={onRetest}
            sessionId={sessionId}
            onStartMock={onStartMock}
            copy={copy}
          />
        ))}
      </div>
    </div>
  );
}
