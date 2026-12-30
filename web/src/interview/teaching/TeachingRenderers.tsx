import { createRequestId } from "../../lib/requestId";
import { useCloudFirstSpeech } from "../voice/useSentenceTts";
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import { api, getWorkspace, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import { parseBlankSegments } from "../exam/examState";
import { CoachRetakeCard } from "../chat/CoachRetakeCard";
import { JdBattlegroundCard, type JdBattlegroundCardData } from "../chat/JdBattlegroundCard";
import { ProvenanceBadge } from "../kit/EditorialProvenance";
import {
  formatCompactScheduleDates,
  isVerifiedCodeAnchor,
  parseScheduleRetestReceipt,
  type ScheduleRetestApiResponse,
  type ScheduleRetestReceipt,
} from "../kit/retestSchedule";
import { Icon } from "../kit/Icon";
import { VernierSlider } from "../kit/PrecisionControls";
import { HardwareToggle, LiquidSegmented, TactileButton } from "../kit/TactileControls";
import { triggerTactile } from "../kit/tactileFeedback";
import { DiagramCanvas, type DiagramAskNodePayload } from "./DiagramCanvas";
import { FormulaBreakdownView } from "./FormulaBreakdownView";
import { InlineCodeText } from "./InlineCodeText";
import { VisualCanvasViewport } from "./VisualCanvasViewport";
import { truncateVisualText } from "./viewportMath";
import type {
  AnalogyCardBlock,
  CodeBlock,
  DemoBlock,
  DiagramBlock,
  InteractiveLabBlock,
  InterviewPlaybookBlock,
  MetricChartBlock,
  MicroCheckBlock,
  MindmapBlock,
  StepStepperBlock,
  TableBlock,
  TeachingBlock,
  TeachingEvidence,
} from "./teachingTypes";

type CopyFn = (zh: string, en: string) => string;

/* -------------------------------------------------------------------------- */
/* 1. Analogy Card                                                            */
/* -------------------------------------------------------------------------- */

function AnalogyCardView({ block, copy }: { block: AnalogyCardBlock; copy: CopyFn }) {
  return (
    <div className="cp-tb-analogy">
      <div className="cp-tb-intuition-box">
        <span className="cp-tb-kicker">{copy("核心直觉", "Core intuition")}</span>
        <p>
          <InlineCodeText text={block.core_intuition} />
        </p>
      </div>
      <p className="cp-tb-analogy-line">
        <strong>{copy("生活类比：", "Analogy: ")}</strong>
        <InlineCodeText text={block.analogy} />
      </p>
      {block.takeaway ? (
        <p className="cp-tb-takeaway">
          <InlineCodeText text={block.takeaway} />
        </p>
      ) : null}
      {block.tags && block.tags.length > 0 ? (
        <div className="cp-tb-tag-row">
          {block.tags.map((tag, idx) => (
            <span key={`${tag}-${idx}`} className="cp-tb-chip">
              {tag}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 2. Interactive Deterministic SVG Diagram (6 kinds, zero Mermaid)           */
/* -------------------------------------------------------------------------- */

function DiagramView({
  block,
  sources,
  copy,
  onAskNode,
  english = false,
}: {
  block: DiagramBlock;
  sources: TeachingEvidence[];
  copy: CopyFn;
  onAskNode?: (payload: DiagramAskNodePayload) => void;
  english?: boolean;
}) {
  const [selectedIdx, setSelectedIdx] = useState<number>(0);
  const basisBadge =
    block.basis === "project"
      ? { tone: "pass", text: copy("● 项目代码实证", "● Project code evidence") }
      : block.basis === "proposal"
        ? { tone: "accent", text: copy("● 建议方案设计", "● Proposed design") }
        : { tone: "partial", text: copy("● 教学示意结构", "● Teaching illustration") };

  if (block.kind === "layered_architecture" && block.layers && block.layers.length > 0) {
    const flatNodes = block.layers.flatMap((layer, lIdx) =>
      layer.nodes.map((node, nIdx) => ({
        ...node,
        layerLabel: `${layer.level} ${layer.label}`,
        key: `${lIdx}-${nIdx}`,
      })),
    );
    const active = flatNodes[selectedIdx] ?? flatNodes[0];
    let cursor = 0;
    return (
      <div className="cp-tb-diagram">
        <div className="cp-tb-basis-row">
          <span className={`cp-tb-badge cp-tb-badge-${basisBadge.tone}`}>{basisBadge.text}</span>
        </div>
        <div className="cp-tb-layers" role="group" aria-label={block.title}>
          {block.layers.map((layer, lIdx) => (
            <div
              key={`${layer.level}-${lIdx}`}
              className={`cp-tb-layer cp-tb-tone-${layer.tone ?? "accent"}`}
            >
              <div className="cp-tb-layer-head">
                <span className="cp-tb-layer-lvl cp-tabular">{layer.level}</span>
                <span className="cp-tb-layer-name">{layer.label}</span>
              </div>
              <div className="cp-tb-layer-nodes">
                {layer.nodes.map((node, nIdx) => {
                  const flatIndex = cursor++;
                  const isSelected = flatIndex === selectedIdx;
                  return (
                    <button
                      key={`${lIdx}-${nIdx}-${node.label}`}
                      type="button"
                      className={`cp-tb-layer-node${isSelected ? " is-selected" : ""}`}
                      aria-pressed={isSelected}
                      onClick={() => {
                        triggerTactile("tick");
                        setSelectedIdx(flatIndex);
                      }}
                    >
                      {node.label}
                    </button>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
        {active ? (
          <div className="cp-tb-inspector" aria-live="polite">
            <span className="cp-tb-inspector-tag">
              {copy("已选中", "Selected")} · {active.label}
            </span>
            <span>{active.detail || active.layerLabel}</span>
          </div>
        ) : null}
        <DiagramSources refs={block.sources} sources={sources} copy={copy} />
      </div>
    );
  }

  const nodes = block.nodes ?? [];
  const edges = block.edges ?? [];
  const nodeDetails = block.node_details ?? [];
  const activeLabel = nodes[selectedIdx] ?? nodes[0] ?? "";
  const activeDetail = [
    nodeDetails[selectedIdx]?.detail,
    ...edges
      .filter(([from, to]) => from === selectedIdx || to === selectedIdx)
      .map(([from, to, lbl]) => {
        const cleanLbl = String(lbl ?? "").trim();
        return cleanLbl ? `${nodes[from]} → ${nodes[to]} (${cleanLbl})` : `${nodes[from]} → ${nodes[to]}`;
      })
  ].filter(Boolean).join(" · ");

  return (
    <div className="cp-tb-diagram">
      <div className="cp-tb-basis-row">
        <span className={`cp-tb-badge cp-tb-badge-${basisBadge.tone}`}>{basisBadge.text}</span>
      </div>
      <DiagramCanvas
        block={block}
        selected={selectedIdx}
        onSelect={setSelectedIdx}
        onAskNode={onAskNode}
        english={english}
      />
      <div className="cp-tb-inspector" aria-live="polite">
        <span className="cp-tb-inspector-tag">
          {copy("节点详情", "Node")} · {activeLabel}
        </span>
        <span>
          {activeDetail ||
            copy("点击任意节点查看流转约束", "Click any node to inspect transitions.")}
        </span>
      </div>
      <DiagramSources refs={block.sources} sources={sources} copy={copy} />
    </div>
  );
}

function DiagramSources({
  refs,
  sources,
  copy,
}: {
  refs?: number[];
  sources: TeachingEvidence[];
  copy: CopyFn;
}) {
  const valid = (refs ?? []).filter((idx) => Boolean(sources[idx]));
  if (valid.length === 0) return null;
  return (
    <div className="cp-tb-evidence-list">
      {valid.map((idx) => {
        const src = sources[idx];
        return (
          <details key={idx} className="cp-tb-evidence-item">
            <summary>
              {copy("支撑证据", "Evidence")}: {src.label ?? `#${idx + 1}`}
            </summary>
            {src.path ? (
              <p className="cp-tabular">
                {src.path}
                {src.line_start ? `:${src.line_start}-${src.line_end ?? src.line_start}` : ""}{" "}
                {src.symbol ?? ""}
              </p>
            ) : null}
            <small className="cp-tabular">
              {copy("版本：", "Revision: ")}
              {src.revision || copy("未验证", "unverified")}
            </small>
            {src.text ? <pre>{src.text}</pre> : null}
          </details>
        );
      })}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 3. Structured Trade-off Table                                              */
/* -------------------------------------------------------------------------- */

const DIMENSION_COL0_RE =
  /维度|指标|方面|对比维度|对比项|特性|属性|阶段|场景|能力|评价项|维度项|dimension|metric|aspect|criterion|feature/i;
const OPTION_COL0_RE = /方案|策略|模型|框架|option|approach|candidate/i;
const PROJECT_COL_RE = /本项目|推荐|ours|recommended/i;
const VALID_BADGE_TONES = new Set(["pass", "partial", "gap", "accent", "neutral"]);
const MULTI_CLAUSE_RE = /[。；！!?\n]|，[^，]*，|,\s*[^,]+,\s*/;

export function isShortTableBadge(text: string): boolean {
  const clean = text.trim();
  if (!clean || clean.length > 16) return false;
  return !MULTI_CLAUSE_RE.test(clean);
}

export interface TablePresentation {
  isDimensionTable: boolean;
  highlightCol: number | null;
  inferredHighlightCol: boolean;
  recommendedRow: number | null;
  focusRow: number | null;
  isDenseCols: boolean;
}

interface NormalizedTableBadge {
  row: number;
  col: number;
  tone: string;
}

function normalizeTableBadges(raw: unknown): NormalizedTableBadge[] {
  if (Array.isArray(raw)) {
    const out: NormalizedTableBadge[] = [];
    for (const item of raw) {
      if (!item || typeof item !== "object") continue;
      const b = item as Record<string, unknown>;
      const row = b.row;
      const col = b.col;
      const tone = typeof b.tone === "string" ? b.tone.trim().toLowerCase() : "";
      if (
        typeof row === "number" &&
        typeof col === "number" &&
        Number.isInteger(row) &&
        Number.isInteger(col) &&
        row >= 0 &&
        col >= 0 &&
        VALID_BADGE_TONES.has(tone)
      ) {
        out.push({ row, col, tone });
      }
    }
    return out;
  }
  if (raw && typeof raw === "object") {
    const out: NormalizedTableBadge[] = [];
    for (const [key, val] of Object.entries(raw as Record<string, unknown>)) {
      const m = /^(\d+)\s*[,:]\s*(\d+)$/.exec(key.trim());
      const tone = typeof val === "string" ? val.trim().toLowerCase() : "";
      if (!m || !VALID_BADGE_TONES.has(tone)) continue;
      out.push({ row: Number(m[1]), col: Number(m[2]), tone });
    }
    return out;
  }
  return [];
}

export function resolveTablePresentation(block: TableBlock): TablePresentation {
  const columns = Array.isArray(block.columns) ? block.columns : [];
  const rows = Array.isArray(block.rows) ? block.rows : [];
  const badges = normalizeTableBadges(block.badges);
  const colCount = columns.length;
  const rowCount = rows.length;

  const explicitCol =
    typeof block.highlight_col === "number" &&
    Number.isInteger(block.highlight_col) &&
    block.highlight_col >= 0 &&
    block.highlight_col < colCount
      ? block.highlight_col
      : null;

  const col0 = String(columns[0] ?? "");
  const isDimensionTable =
    explicitCol !== null ||
    (colCount >= 3 && DIMENSION_COL0_RE.test(col0) && !OPTION_COL0_RE.test(col0));

  let highlightCol = explicitCol;
  let inferredHighlightCol = false;

  // Smart legacy compatibility: transposed tables generated before `highlight_col`
  // often tagged an entire option column with long `pass` badges to indicate the recommended column.
  if (highlightCol === null && isDimensionTable && rowCount >= 2 && colCount >= 3) {
    const passCountByCol = new Map<number, number>();
    const longPassByCol = new Map<number, number>();
    for (const b of badges) {
      if (b.tone !== "pass") continue;
      if (b.col < 1 || b.col >= colCount || b.row < 0 || b.row >= rowCount) continue;
      passCountByCol.set(b.col, (passCountByCol.get(b.col) ?? 0) + 1);
      const cellTxt = String(rows[b.row]?.[b.col] ?? "");
      if (!isShortTableBadge(cellTxt)) {
        longPassByCol.set(b.col, (longPassByCol.get(b.col) ?? 0) + 1);
      }
    }
    const minNeeded = Math.max(2, Math.ceil(rowCount * 0.6));
    const candidates = [...passCountByCol.entries()]
      .filter(([col, count]) => count >= minNeeded && (longPassByCol.get(col) ?? 0) >= 2)
      .map(([col]) => col);
    if (candidates.length === 1) {
      highlightCol = candidates[0];
      inferredHighlightCol = true;
    } else if (candidates.length > 1) {
      const preferred = candidates.find((c) => PROJECT_COL_RE.test(String(columns[c] ?? "")));
      if (preferred !== undefined) {
        highlightCol = preferred;
        inferredHighlightCol = true;
      }
    }
  }

  const validRow =
    typeof block.highlight_row === "number" &&
    Number.isInteger(block.highlight_row) &&
    block.highlight_row >= 0 &&
    block.highlight_row < rowCount
      ? block.highlight_row
      : null;

  const recommendedRow = isDimensionTable ? null : validRow;
  const focusRow = isDimensionTable ? validRow : null;

  let maxCellLen = 0;
  for (const r of rows) {
    if (!Array.isArray(r)) continue;
    for (const cell of r) {
      const len = String(cell ?? "").length;
      if (len > maxCellLen) maxCellLen = len;
    }
  }
  const isDenseCols = colCount >= 4 && (colCount >= 5 || maxCellLen >= 24);

  return {
    isDimensionTable,
    highlightCol,
    inferredHighlightCol,
    recommendedRow,
    focusRow,
    isDenseCols,
  };
}

function TableView({ block, copy }: { block: TableBlock; copy: CopyFn }) {
  const columns = Array.isArray(block.columns) ? block.columns : [];
  const rows = Array.isArray(block.rows) ? block.rows : [];
  const colCount = columns.length;
  const badgeMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const b of normalizeTableBadges(block.badges)) {
      map.set(`${b.row}:${b.col}`, b.tone);
    }
    return map;
  }, [block.badges]);

  const pres = useMemo(() => resolveTablePresentation(block), [block]);
  const customLabel = (block.highlight_label ?? "").trim();
  const colRecLabel =
    customLabel ||
    (pres.highlightCol !== null && PROJECT_COL_RE.test(String(columns[pres.highlightCol] ?? ""))
      ? copy("推荐方案", "Recommended")
      : copy("推荐", "Rec"));
  const rowRecLabel = customLabel || copy("推荐", "Rec");

  return (
    <div className="cp-tb-table-wrap">
      {pres.isDenseCols || colCount >= 6 ? (
        <div className="cp-tb-table-scroll-hint" aria-hidden="true">
          {copy("← 首列固定 · 左右滑动对比全部列 →", "← Sticky 1st col · Scroll horizontally to compare →")}
        </div>
      ) : null}
      <div
        className={`cp-tb-table-scroll${pres.isDenseCols || colCount >= 6 ? " is-scrollable" : ""}`}
      >
        <table
          className="cp-tb-table"
          data-wide-table={colCount >= 6 ? "true" : undefined}
          data-many-cols={colCount >= 4 ? "true" : undefined}
          data-dense-cols={pres.isDenseCols ? "true" : undefined}
          data-highlight-col={pres.highlightCol !== null ? String(pres.highlightCol) : undefined}
        >
          <thead>
            <tr>
              {columns.map((col, idx) => {
                const isColRec = pres.highlightCol === idx;
                return (
                  <th
                    key={`${col}-${idx}`}
                    className={`${idx === 0 ? "is-first-col" : ""}${isColRec ? " is-col-highlight" : ""}`.trim() || undefined}
                  >
                    {isColRec ? (
                      <span className="cp-tb-col-rec-pill" data-testid="table-col-rec-pill">
                        {colRecLabel}
                      </span>
                    ) : null}
                    <span className="cp-tb-th-label">
                      <InlineCodeText text={col} />
                    </span>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, rIdx) => {
              const safeRow = Array.isArray(row) ? row : [];
              const isRecRow = pres.recommendedRow === rIdx;
              const isFocusRow = pres.focusRow === rIdx;
              const rowCls = isRecRow
                ? "is-highlight"
                : isFocusRow
                  ? "is-focus-row"
                  : undefined;
              return (
                <tr key={rIdx} className={rowCls}>
                  {safeRow.map((cell, cIdx) => {
                    const cellText = String(cell ?? "");
                    const rawTone = badgeMap.get(`${rIdx}:${cIdx}`);
                    const isColRec = pres.highlightCol === cIdx;
                    // Suppress redundant long `pass` cell tint when the whole column is already highlighted
                    const effectiveTone =
                      isColRec && rawTone === "pass" && !isShortTableBadge(cellText)
                        ? undefined
                        : rawTone;
                    const shortBadge = effectiveTone ? isShortTableBadge(cellText) : false;
                    const numeric = /^[\d.,+\-%<>=~\s]+(ms|s|MB|GB|KB|x|×|%|次|条)?$/i.test(
                      cellText.trim(),
                    );
                    const tdCls = [
                      numeric ? "cp-tabular" : "",
                      cIdx === 0 ? "is-first-col" : "",
                      isColRec ? "is-col-highlight" : "",
                    ]
                      .filter(Boolean)
                      .join(" ");
                    return (
                      <td key={cIdx} className={tdCls || undefined}>
                        {effectiveTone ? (
                          shortBadge ? (
                            <span className={`cp-tb-badge cp-tb-badge-${effectiveTone}`}>
                              <InlineCodeText text={cellText} />
                            </span>
                          ) : (
                            <div className={`cp-tb-cell-tone cp-tb-cell-tone-${effectiveTone}`}>
                              <InlineCodeText text={cellText} />
                            </div>
                          )
                        ) : (
                          <span>
                            <InlineCodeText text={cellText} />
                          </span>
                        )}
                        {isRecRow && cIdx === 0 ? (
                          <span className="cp-tb-rec-pill" data-testid="table-row-rec-pill">
                            {rowRecLabel}
                          </span>
                        ) : null}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {block.verdict ? (
        <div className="cp-tb-callout">
          <strong>{copy("决策备注：", "Verdict: ")}</strong>
          <span>
            <InlineCodeText text={block.verdict} />
          </span>
        </div>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 4. Interactive Step-by-Step Walkthrough                                    */
/* -------------------------------------------------------------------------- */

function StepStepperView({ block, copy }: { block: StepStepperBlock; copy: CopyFn }) {
  const steps = Array.isArray(block.steps) ? block.steps : [];
  const [stepIdx, setStepIdx] = useState(0);
  const clamped = Math.min(Math.max(0, stepIdx), Math.max(0, steps.length - 1));
  const step = steps[clamped];

  if (steps.length === 0) return null;

  const move = (next: number) => {
    const target = Math.min(steps.length - 1, Math.max(0, next));
    if (target !== clamped) {
      triggerTactile("detent");
      setStepIdx(target);
    }
  };

  const nextStepLabel = clamped < steps.length - 1 ? String(steps[clamped + 1]?.label ?? "") : "";
  const compactNextLabel =
    nextStepLabel.length > 12 ? `${nextStepLabel.slice(0, 11)}…` : nextStepLabel;

  return (
    <div
      className="cp-tb-stepper"
      tabIndex={0}
      onKeyDown={(ev) => {
        if (ev.key === "ArrowLeft") {
          ev.preventDefault();
          move(clamped - 1);
        } else if (ev.key === "ArrowRight") {
          ev.preventDefault();
          move(clamped + 1);
        }
      }}
    >
      <div className="cp-tb-step-pills" role="tablist" aria-label={block.title}>
        {steps.map((item, idx) => (
          <button
            key={`${item.label}-${idx}`}
            type="button"
            role="tab"
            aria-selected={idx === clamped}
            className={`cp-tb-step-pill${idx === clamped ? " is-active" : ""}${idx < clamped ? " is-done" : ""}`}
            onClick={() => move(idx)}
          >
            <span className="cp-tabular">{idx + 1}.</span> {item.label}
          </button>
        ))}
      </div>

      {step ? (
        <div className="cp-tb-step-panel" role="tabpanel" aria-live="polite">
          <div className="cp-tb-step-head">
            <strong>{step.label}</strong>
            {step.state_badge ? (
              <span className="cp-tb-badge cp-tb-badge-accent cp-tabular">{step.state_badge}</span>
            ) : null}
          </div>
          {step.payload ? <pre className="cp-tb-step-payload">{step.payload}</pre> : null}
          {step.metrics && step.metrics.length > 0 ? (
            <div className="cp-tb-metric-pills">
              {step.metrics.map((m, mIdx) => (
                <div key={`${m.label}-${mIdx}`} className="cp-tb-metric-pill">
                  <span>{m.label}</span>
                  <strong className={`cp-tabular cp-tb-val-${m.tone ?? "neutral"}`}>
                    {m.value}
                  </strong>
                </div>
              ))}
            </div>
          ) : null}
          <p className="cp-tb-step-note">
            <InlineCodeText text={step.note} />
          </p>
        </div>
      ) : null}

      <div className="cp-tb-step-footer">
        <TactileButton
          size="sm"
          variant="secondary"
          disabled={clamped <= 0}
          leadingIcon={<Icon name="arrow-left" size={14} />}
          onClick={() => move(clamped - 1)}
        >
          {copy("上一步", "Previous")}
        </TactileButton>
        <span className="cp-tb-step-count cp-tabular">
          {copy(
            `Step ${clamped + 1} / ${steps.length} · 键盘 ←/→`,
            `Step ${clamped + 1} / ${steps.length} · Keys ←/→`,
          )}
        </span>
        <TactileButton
          size="sm"
          variant="primary"
          disabled={clamped >= steps.length - 1}
          title={nextStepLabel ? copy(`下一步：${nextStepLabel}`, `Next: ${nextStepLabel}`) : undefined}
          onClick={() => move(clamped + 1)}
        >
          <span className="cp-tb-step-next-label">
            {clamped < steps.length - 1
              ? copy(`下一步：${compactNextLabel}`, `Next: ${compactNextLabel}`)
              : copy("推演完毕", "Complete")}
          </span>
          <Icon name="arrow-right" size={14} />
        </TactileButton>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 5. Interactive Lab (Legacy 4 Presets + Generic Declarative Tactile Lab)    */
/* -------------------------------------------------------------------------- */

function LegacyPresetLab({ block, copy }: { block: DemoBlock; copy: CopyFn }) {
  const storageKey = block.version_message_id
    ? JSON.stringify([
        "coach-demo",
        getWorkspace(),
        block.version_message_id,
        block.id,
        block.preset,
      ])
    : "";
  const maxN = block.preset === "checkpoint" ? 3 : 6;
  const [controls, setControls] = useState<{ n: number; flag: boolean }>(() => {
    if (storageKey && typeof localStorage !== "undefined") {
      try {
        const parsed = JSON.parse(localStorage.getItem(storageKey) || "null");
        if (
          parsed &&
          Number.isInteger(parsed.n) &&
          parsed.n >= 1 &&
          parsed.n <= maxN &&
          typeof parsed.flag === "boolean"
        ) {
          return parsed;
        }
      } catch {
        /* Optional storage. */
      }
    }
    return { n: Math.min(2, maxN), flag: true };
  });

  const update = (next: { n: number; flag: boolean }) => {
    setControls(next);
    if (storageKey && typeof localStorage !== "undefined") {
      try {
        localStorage.setItem(storageKey, JSON.stringify(next));
      } catch {
        /* Optional storage. */
      }
    }
  };

  const sample = copy(
    "系统在调用外部工具前必须写入幂等意图记录，并在超时后隔离不确定状态避免重复扣款。",
    "Write an idempotent intent before invoking external side effects, and quarantine timeouts as UNCERTAIN.",
  );
  const { n, flag } = controls;
  const chunkLen = n * 6;
  const chunkCount = Math.ceil(sample.length / chunkLen);
  const batches = Math.ceil(12 / n);
  const delays = Array.from({ length: n }, (_, i) => (flag ? 2 ** i : 1));
  const totalDelay = delays.reduce((a, b) => a + b, 0);

  const sliderLabel =
    block.preset === "chunk"
      ? copy("单块字符数", "Chunk size")
      : block.preset === "retry"
        ? copy("失败重试次数", "Failure retries")
        : block.preset === "queue"
          ? copy("并发 Worker 数", "Concurrent workers")
          : copy("故障发生阶段", "Failure point");

  const checkpointToggleId = useId();
  const retryToggleId = useId();
  const checkpointLabels = [
    copy("投递前崩溃", "Before side effect"),
    copy("投递后 · ACK 前超时", "After effect · before ACK"),
    copy("落盘完成后崩溃", "After checkpoint"),
  ];

  return (
    <div className="cp-tb-lab">
      <div className="cp-tb-lab-controls">
        {block.preset === "checkpoint" ? (
          <div className="cp-tb-lab-row">
            <span className="cp-tb-lab-label">{sliderLabel}</span>
            <LiquidSegmented<string>
              value={String(n)}
              options={checkpointLabels.map((lbl, idx) => ({ value: String(idx + 1), label: lbl }))}
              onChange={(val) => update({ n: Number(val), flag })}
              ariaLabel={sliderLabel}
              size="sm"
            />
          </div>
        ) : (
          <VernierSlider
            label={sliderLabel}
            value={n}
            min={1}
            max={maxN}
            step={1}
            unit={block.preset === "chunk" ? copy("×6 字", "×6 ch") : ""}
            onChange={(val) => update({ n: Math.round(val), flag })}
          />
        )}
        {block.preset === "checkpoint" ? (
          <div className="cp-tb-toggle-row">
            <label htmlFor={checkpointToggleId} className="cp-tb-lab-label">
              {copy("开启 UNCERTAIN 幂等隔离开关", "Enable UNCERTAIN idempotency isolation")}
            </label>
            <HardwareToggle
              id={checkpointToggleId}
              checked={flag}
              onChange={(checked) => update({ n, flag: checked })}
              label={copy("开启 UNCERTAIN 幂等隔离开关", "Enable UNCERTAIN idempotency isolation")}
            />
          </div>
        ) : null}
        {block.preset === "retry" ? (
          <div className="cp-tb-toggle-row">
            <label htmlFor={retryToggleId} className="cp-tb-lab-label">
              {copy("指数退避 (Exponential Backoff)", "Exponential Backoff")}
            </label>
            <HardwareToggle
              id={retryToggleId}
              checked={flag}
              onChange={(checked) => update({ n, flag: checked })}
              label={copy("指数退避 (Exponential Backoff)", "Exponential Backoff")}
            />
          </div>
        ) : null}
      </div>

      <div className="cp-tb-lab-readout" aria-live="polite">
        {block.preset === "chunk" ? (
          <>
            <div className="cp-tb-lab-kpis">
              <div className="cp-tb-kpi-box">
                <span>{copy("切片数", "Chunks")}</span>
                <strong className="cp-tabular">{chunkCount}</strong>
              </div>
              <div className="cp-tb-kpi-box">
                <span>{copy("单块长度", "Chars/chunk")}</span>
                <strong className="cp-tabular">{chunkLen}</strong>
              </div>
            </div>
            <div className="cp-tb-chunk-list">
              {Array.from({ length: chunkCount }, (_, i) => (
                <span key={i} className="cp-tb-chunk-pill">
                  #{i + 1} {sample.slice(i * chunkLen, (i + 1) * chunkLen)}
                </span>
              ))}
            </div>
          </>
        ) : block.preset === "queue" ? (
          <div className="cp-tb-lab-kpis">
            <div className="cp-tb-kpi-box">
              <span>{copy("12 任务批次数", "Batches (12 jobs)")}</span>
              <strong className="cp-tabular">{batches}</strong>
            </div>
            <div className="cp-tb-kpi-box">
              <span>{copy("预计完成时间", "Est. finish")}</span>
              <strong className="cp-tabular">{batches}s</strong>
            </div>
          </div>
        ) : block.preset === "retry" ? (
          <>
            <div className="cp-tb-lab-kpis">
              <div className="cp-tb-kpi-box">
                <span>{copy("总等待耗时", "Total wait")}</span>
                <strong className="cp-tabular">{totalDelay}s</strong>
              </div>
              <div className="cp-tb-kpi-box">
                <span>{copy("第 N 次成功", "Success attempt")}</span>
                <strong className="cp-tabular">#{n + 1}</strong>
              </div>
            </div>
            <p className="cp-tb-lab-outcome cp-tabular">
              {copy("退避序列：", "Backoff: ")} {delays.map((d) => `${d}s`).join(" → ")}
            </p>
          </>
        ) : (
          <>
            <div className="cp-tb-lab-kpis">
              <div className="cp-tb-kpi-box">
                <span>{copy("重复副作用", "Duplicate effects")}</span>
                <strong
                  className={`cp-tabular ${n === 2 && !flag ? "cp-tb-val-gap" : "cp-tb-val-pass"}`}
                >
                  {n === 2 && !flag ? copy("1 次风险", "1 risk") : copy("0 次", "0")}
                </strong>
              </div>
              <div className="cp-tb-kpi-box">
                <span>{copy("人工对账队列", "Reconcile queue")}</span>
                <strong className="cp-tabular">
                  {n === 2 && flag ? copy("+1 条", "+1 item") : copy("0 条", "0")}
                </strong>
              </div>
            </div>
            <p className="cp-tb-lab-outcome">
              {n === 1
                ? copy(
                    "副作用尚未发出，可直接安全重试。",
                    "Crashed before side effect: safe to retry.",
                  )
                : n === 2
                  ? flag
                    ? copy(
                        "已落盘 UNCERTAIN，阻断自动重发并转人工对账，零重复扣款。",
                        "Marked UNCERTAIN: auto-retry blocked, queued for reconciliation.",
                      )
                    : copy(
                        "未启用隔离：自动重发将触发二次外部副作用！",
                        "No isolation: blind retry triggers duplicate external side effect!",
                      )
                  : copy(
                      "检查点已落盘，幂等键直接命中跳过重执行。",
                      "Checkpoint committed: idempotency key skips re-execution.",
                    )}
            </p>
          </>
        )}
      </div>
    </div>
  );
}

function DeclarativeLabView({ block, copy }: { block: InteractiveLabBlock; copy: CopyFn }) {
  const labId = useId();
  const [state, setState] = useState<Record<string, string | number | boolean>>(() => {
    const init: Record<string, string | number | boolean> = {};
    for (const c of block.controls) {
      init[c.id] = c.default;
    }
    return init;
  });

  const matched = useMemo(() => {
    let best = block.scenarios[0];
    let bestScore = -1;
    for (const sc of block.scenarios) {
      const entries = Object.entries(sc.when);
      const exact = entries.every(([k, expected]) => {
        const actual = state[k];
        if (typeof expected === "number" && typeof actual === "number") {
          return Math.abs(actual - expected) < 1e-6;
        }
        return actual === expected;
      });
      if (exact && entries.length > bestScore) {
        best = sc;
        bestScore = entries.length;
      }
    }
    if (bestScore >= 0) return best;
    return {
      outcome: block.default_outcome || best?.outcome || block.summary,
      metrics: block.default_metrics?.length ? block.default_metrics : (best?.metrics ?? []),
    };
  }, [block.default_metrics, block.default_outcome, block.scenarios, block.summary, state]);

  return (
    <div className="cp-tb-lab">
      <div className="cp-tb-lab-controls">
        {block.controls.map((ctrl) => {
          const val = state[ctrl.id];
          if (ctrl.kind === "segmented" && ctrl.options && ctrl.options.length >= 2) {
            return (
              <div key={ctrl.id} className="cp-tb-lab-row">
                <span className="cp-tb-lab-label">{ctrl.label}</span>
                <LiquidSegmented<string>
                  value={String(val)}
                  options={ctrl.options.map((opt) => ({ value: opt, label: opt }))}
                  onChange={(next) => setState((prev) => ({ ...prev, [ctrl.id]: next }))}
                  ariaLabel={ctrl.label}
                  size="sm"
                />
              </div>
            );
          }
          if (ctrl.kind === "toggle") {
            const toggleId = `${labId}-${ctrl.id}`;
            return (
              <div key={ctrl.id} className="cp-tb-toggle-row">
                <label htmlFor={toggleId} className="cp-tb-lab-label">
                  {ctrl.label}
                </label>
                <HardwareToggle
                  id={toggleId}
                  checked={Boolean(val)}
                  onChange={(checked) => setState((prev) => ({ ...prev, [ctrl.id]: checked }))}
                  label={ctrl.label}
                />
              </div>
            );
          }
          return (
            <VernierSlider
              key={ctrl.id}
              label={ctrl.label}
              value={Number(val)}
              min={ctrl.min ?? 0}
              max={ctrl.max ?? 10}
              step={ctrl.step ?? 1}
              unit={ctrl.unit ?? ""}
              onChange={(next) => setState((prev) => ({ ...prev, [ctrl.id]: next }))}
            />
          );
        })}
      </div>

      <div className="cp-tb-lab-readout" aria-live="polite">
        <div className="cp-tb-lab-kpis">
          {matched.metrics.map((m, idx) => (
            <div key={`${m.label}-${idx}`} className="cp-tb-kpi-box">
              <span>{m.label}</span>
              <strong className={`cp-tabular cp-tb-val-${m.tone ?? "neutral"}`}>{m.value}</strong>
            </div>
          ))}
        </div>
        <p className="cp-tb-lab-outcome">
          <span className="cp-tb-kicker">{copy("实时结果", "Outcome")}</span>
          {matched.outcome}
        </p>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 6. Code Block (Annotated / Diff, dual-theme ceramic/obsidian)              */
/* -------------------------------------------------------------------------- */

const MAX_MICRO_TEACHING_CODE_LINES = 25;

function CodeBlockView({ block, copy }: { block: CodeBlock; copy: CopyFn }) {
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const totalLines = block.lines.length;
  const visibleLines =
    expanded || totalLines <= MAX_MICRO_TEACHING_CODE_LINES
      ? block.lines
      : block.lines.slice(0, MAX_MICRO_TEACHING_CODE_LINES);
  const hasVerifiedCodePath = isVerifiedCodeAnchor(block.title);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        globalThis.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const handleCopy = async () => {
    const raw = block.lines
      .filter((l) => l.kind !== "del")
      .map((l) => l.code)
      .join("\n");
    try {
      await navigator.clipboard.writeText(raw);
      triggerTactile("tick");
      setCopied(true);
      if (copyTimerRef.current !== null) {
        globalThis.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = globalThis.setTimeout(() => {
        copyTimerRef.current = null;
        setCopied(false);
      }, 1600);
    } catch {
      /* Clipboard unavailable in headless/non-HTTPS contexts. */
    }
  };

  return (
    <div className="cp-tb-code-wrap">
      <div className="cp-tb-code-bar">
        <div className="ib-v5-hub-toolbar">
          <span className="cp-tb-code-lang cp-tabular">
            {block.language} · {block.mode === "diff" ? "diff" : copy("逐行剖析", "annotated")}
          </span>
          <ProvenanceBadge
            source={hasVerifiedCodePath ? "code_ast" : "rubric"}
            anchor={hasVerifiedCodePath ? block.title : undefined}
          />
        </div>
        <div className="ib-v5-hub-toolbar">
          {totalLines > MAX_MICRO_TEACHING_CODE_LINES ? (
            <button
              type="button"
              className="cp-tb-copy-btn"
              data-testid="code-block-expand-toggle"
              onClick={() => setExpanded((v) => !v)}
            >
              <span>
                {expanded
                  ? copy("收起至 25 行", "Cap at 25 lines")
                  : copy(`展开全部 ${totalLines} 行`, `Show all ${totalLines} lines`)}
              </span>
            </button>
          ) : null}
          <button type="button" className="cp-tb-copy-btn" onClick={() => void handleCopy()}>
            <Icon name={copied ? "check" : "clipboard"} size={13} />
            <span>{copied ? copy("已复制", "Copied") : copy("复制", "Copy")}</span>
          </button>
        </div>
      </div>
      <div className="cp-tb-code-scroll">
        <div className="cp-tb-code-lines" role="region" aria-label={block.title}>
          {visibleLines.map((line, idx) => {
            const prefix =
              block.mode === "diff"
                ? line.kind === "add"
                  ? "+"
                  : line.kind === "del"
                    ? "-"
                    : " "
                : "";
            return (
              <div key={idx} className={`cp-tb-code-line cp-tb-code-${line.kind ?? "context"}`}>
                <span className="cp-tb-code-no cp-tabular">{line.no ?? idx + 1}</span>
                {block.mode === "diff" ? (
                  <span className="cp-tb-code-sign cp-tabular" aria-hidden="true">
                    {prefix}
                  </span>
                ) : null}
                <code className="cp-tb-code-text">{line.code}</code>
                {line.annotation ? (
                  <span className="cp-tb-code-anno"># {line.annotation}</span>
                ) : null}
              </div>
            );
          })}
        </div>
      </div>
      {block.footnote ? (
        <p className="cp-tb-footnote">
          <InlineCodeText text={block.footnote} />
        </p>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 7. Honest Metric Chart (Mandatory Observed vs Teaching Provenance)         */
/* -------------------------------------------------------------------------- */

function MetricChartView({
  block,
  sources,
  copy,
}: {
  block: MetricChartBlock;
  sources: TeachingEvidence[];
  copy: CopyFn;
}) {
  const originRaw = String(block.data_origin || block.basis || "teaching").toLowerCase();
  const isObserved = originRaw === "observed";
  const series = useMemo(() => {
    if (Array.isArray(block.series_points) && block.series_points.length > 0) {
      return block.series_points.map((pt) => ({
        label: String(pt?.label ?? ""),
        value: Number(pt?.value ?? 0) || 0,
        delta: pt?.delta ?? "",
        tone: pt?.tone ?? ("accent" as const),
        source_ref: typeof pt?.source_ref === "number" ? pt.source_ref : null,
      }));
    }
    const rawPoints = Array.isArray(block.points) ? block.points : [];
    return rawPoints
      .map((item) => {
        if (Array.isArray(item)) {
          const [label, value, ref] = item;
          return {
            label: String(label ?? ""),
            value: Number(value ?? 0) || 0,
            delta: "",
            tone: "accent" as const,
            source_ref: typeof ref === "number" ? ref : null,
          };
        }
        if (item && typeof item === "object") {
          return {
            label: String(item.label ?? ""),
            value: Number(item.value ?? 0) || 0,
            delta: item.delta ?? "",
            tone: item.tone ?? ("accent" as const),
            source_ref: typeof item.source_ref === "number" ? item.source_ref : null,
          };
        }
        return null;
      })
      .filter((pt): pt is NonNullable<typeof pt> => pt !== null && Boolean(pt.label));
  }, [block.points, block.series_points]);

  const maxVal = Math.max(1, ...series.map((p) => Math.abs(p.value)));
  const sourceRefs = [
    ...new Set(series.map((p) => p.source_ref).filter((r): r is number => typeof r === "number")),
  ];

  return (
    <div className="cp-tb-chart">
      <div className="cp-tb-chart-origin">
        <span className={`cp-tb-badge ${isObserved ? "cp-tb-badge-pass" : "cp-tb-badge-partial"}`}>
          {isObserved
            ? copy("● 真实观测数据（来源可溯）", "● Observed data (source-verified)")
            : copy("● 教学示意数据（非线上实测）", "● Teaching illustration (not live telemetry)")}
        </span>
        <span className="cp-tb-chart-unit cp-tabular">
          {copy("单位：", "Unit: ")}
          {block.unit}
        </span>
      </div>

      {block.chart_kind === "line" && series.length >= 2 ? (
        (() => {
          const minVal = Math.min(0, ...series.map((p) => p.value));
          const maxPos = Math.max(0, ...series.map((p) => p.value));
          const span = Math.max(1e-6, maxPos - minVal);
          const toY = (v: number) => 126 - ((v - minVal) / span) * 94;
          const zeroY = toY(0);
          const chartW = 520;
          const padX = 56;
          const stepX = (chartW - padX * 2) / Math.max(1, series.length - 1);
          const maxLabelUnits = Math.max(4.5, Math.min(10, Math.floor((stepX - 8) / 10.5)));
          return (
            <div className="cp-tb-line-wrap">
              <svg
                className="cp-tb-line-svg"
                role="img"
                aria-label={block.title}
                viewBox={`0 0 ${chartW} 164`}
                width={chartW}
                height={164}
                style={{ width: "100%", maxWidth: 560, height: "auto" }}
              >
                {minVal < 0 ? (
                  <line x1={32} y1={zeroY} x2={chartW - 32} y2={zeroY} className="cp-tb-line-zero" />
                ) : null}
                {series.map((pt, i) => {
                  const x = padX + i * stepX;
                  const y = toY(pt.value);
                  const next = series[i + 1];
                  const nx = next ? padX + (i + 1) * stepX : x;
                  const ny = next ? toY(next.value) : y;
                  return (
                    <g key={i}>
                      <title>{`${pt.label}: ${pt.value} ${block.unit}`}</title>
                      {next ? (
                        <line x1={x} y1={y} x2={nx} y2={ny} className="cp-tb-line-seg" />
                      ) : null}
                      <circle cx={x} cy={y} r={4.5} className="cp-tb-line-dot" />
                      <text
                        x={x}
                        y={y - 10}
                        textAnchor="middle"
                        className="cp-tb-line-val cp-tabular"
                      >
                        {pt.value}
                      </text>
                      <text x={x} y={148} textAnchor="middle" className="cp-tb-line-lbl">
                        {truncateVisualText(pt.label, maxLabelUnits)}
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>
          );
        })()
      ) : (
        <div className="cp-tb-bars">
          {series.map((pt, idx) => {
            const pct = Math.max(4, Math.min(100, (Math.abs(pt.value) / maxVal) * 100));
            return (
              <div key={`${pt.label}-${idx}`} className="cp-tb-bar-row">
                <div className="cp-tb-bar-head">
                  <span className="cp-tb-bar-label">{pt.label}</span>
                  <span className="cp-tb-bar-vals cp-tabular">
                    <strong>
                      {pt.value} {block.unit}
                    </strong>
                    {pt.delta ? (
                      <span className={`cp-tb-badge cp-tb-badge-${pt.tone ?? "neutral"}`}>
                        {pt.delta}
                      </span>
                    ) : null}
                  </span>
                </div>
                <div className="cp-tb-bar-track">
                  <div
                    className={`cp-tb-bar-fill cp-tb-bar-${pt.tone ?? "accent"}`}
                    style={{ width: `${pct}%` }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}

      {block.footnote ? (
        <p className="cp-tb-footnote">
          <InlineCodeText text={block.footnote} />
        </p>
      ) : null}
      {isObserved ? <DiagramSources refs={sourceRefs} sources={sources} copy={copy} /> : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 8. Micro Check (Instant self-check + Retest handoff into W3 Exam)          */
/* -------------------------------------------------------------------------- */

function MicroCheckView({
  block,
  copy,
  onRetest,
}: {
  block: MicroCheckBlock;
  copy: CopyFn;
  onRetest?: (topic: string) => void;
}) {
  const [picked, setPicked] = useState<number | null>(null);
  const [blanks, setBlanks] = useState<string[]>(() =>
    Array.from({ length: block.blanks?.length ?? 0 }, () => ""),
  );
  const [checked, setChecked] = useState(false);

  const blankResults = useMemo(() => {
    if (block.kind !== "fill_blank" || !block.blanks) return [];
    return block.blanks.map((spec, idx) => {
      const val = (blanks[idx] ?? "").trim().toLowerCase();
      if (!val) return false;
      return spec.accepted_keywords.some((kw) => val.includes(kw.trim().toLowerCase()));
    });
  }, [blanks, block.blanks, block.kind]);

  const isCorrect =
    block.kind === "single_choice"
      ? picked !== null && picked === block.answer_index
      : checked && blankResults.length > 0 && blankResults.every(Boolean);

  const blankSegments = useMemo(
    () =>
      block.kind === "fill_blank"
        ? parseBlankSegments(block.prompt, block.blanks?.length ?? 1)
        : [],
    [block.blanks?.length, block.kind, block.prompt],
  );

  return (
    <div className="cp-tb-check">
      {block.kind === "single_choice" ? (
        <>
          <p className="cp-tb-check-prompt">
            <InlineCodeText text={block.prompt} />
          </p>
          <div className="cp-tb-check-options">
            {(block.options ?? []).map((opt, idx) => {
              const selected = picked === idx;
              const correct = checked && idx === block.answer_index;
              const wrong = checked && selected && idx !== block.answer_index;
              return (
                <button
                  key={idx}
                  type="button"
                  aria-pressed={selected}
                  className={`cp-tb-check-opt${selected ? " is-selected" : ""}${correct ? " is-correct" : ""}${wrong ? " is-wrong" : ""}`}
                  onClick={() => {
                    triggerTactile("tick");
                    setPicked(idx);
                    setChecked(true);
                  }}
                >
                  <span className="cp-tb-check-letter cp-tabular">
                    {String.fromCharCode(65 + idx)}.
                  </span>
                  <span>
                    <InlineCodeText text={opt} />
                  </span>
                </button>
              );
            })}
          </div>
        </>
      ) : (
        <div className="cp-tb-check-sentence">
          {blankSegments.map((seg, idx) =>
            seg.kind === "text" ? (
              <span key={`t-${idx}`}>
                <InlineCodeText text={seg.text} />
              </span>
            ) : (
              <input
                key={`b-${idx}-${seg.index}`}
                type="text"
                className={`cp-tb-blank-input${checked ? (blankResults[seg.index] ? " is-correct" : " is-wrong") : ""}`}
                aria-label={
                  block.blanks?.[seg.index]?.label ||
                  copy(`第 ${seg.index + 1} 空`, `Blank ${seg.index + 1}`)
                }
                placeholder={
                  block.blanks?.[seg.index]?.label || copy(`输入关键词…`, `Enter keyword…`)
                }
                value={blanks[seg.index] ?? ""}
                onChange={(ev) => {
                  const next = [...blanks];
                  next[seg.index] = ev.target.value;
                  setBlanks(next);
                  setChecked(false);
                }}
              />
            ),
          )}
        </div>
      )}

      {checked ? (
        <div
          className={`cp-tb-check-feedback ${isCorrect ? "is-correct" : "is-wrong"}`}
          aria-live="polite"
        >
          <strong>
            {isCorrect
              ? copy("答对了！概念已掌握", "Correct!")
              : copy("还差一点，对照解析复盘：", "Not quite — review the key point:")}
          </strong>
          <p>
            <InlineCodeText text={block.explanation} />
          </p>
        </div>
      ) : null}

      <div className="cp-tb-check-actions">
        {block.kind === "fill_blank" ? (
          <TactileButton
            size="sm"
            variant="secondary"
            onClick={() => {
              triggerTactile("detent");
              setChecked(true);
            }}
          >
            {copy("校验答案", "Check answer")}
          </TactileButton>
        ) : null}
        {onRetest ? (
          <TactileButton
            size="sm"
            variant="primary"
            onClick={() => {
              triggerTactile("detent");
              onRetest(block.retest_topic || block.title);
            }}
          >
            <span>
              {copy("学透了 · 抽同域新题独立复测", "Mastered · Launch independent retest")}
            </span>
            <Icon name="arrow-right" size={14} />
          </TactileButton>
        ) : null}
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 9. Interview Playbook                                                      */
/* -------------------------------------------------------------------------- */

function InterviewPlaybookView({ block, copy }: { block: InterviewPlaybookBlock; copy: CopyFn }) {
  const inRouter = useInRouterContext();
  const isEn = useLocale() === "en";
  const [scheduling, setScheduling] = useState(false);
  const [scheduleReceipt, setScheduleReceipt] = useState<ScheduleRetestReceipt | null>(null);
  const [scheduleError, setScheduleError] = useState<string | null>(null);
  const [maskMode, setMaskMode] = useState(false);
  const [revealedPitch, setRevealedPitch] = useState(false);
  const speech = useCloudFirstSpeech(block.opening_pitch, isEn);
  const scheduleKeyRef = useRef<string | null>(null);

  const handleScheduleRetest = async () => {
    if (scheduling || scheduleReceipt) return;
    if (!scheduleKeyRef.current) {
      scheduleKeyRef.current = createRequestId();
    }
    const submissionKey = scheduleKeyRef.current;
    setScheduling(true);
    setScheduleError(null);
    try {
      const res = await api.post<ScheduleRetestApiResponse>("/learning/retests/schedule", {
        title: block.title || block.opening_pitch.slice(0, 40),
        intervals_days: [1, 3, 7],
        source_type: "interview_playbook",
        client_submission_key: submissionKey,
      });
      const receipt = parseScheduleRetestReceipt(res, isEn);
      setScheduleReceipt(receipt);
    } catch (err) {
      const detail =
        normalizeError(err).message || copy("服务暂不可用", "Service unavailable");
      setScheduleError(detail);
    } finally {
      setScheduling(false);
    }
  };

  const compactDates = scheduleReceipt ? formatCompactScheduleDates(scheduleReceipt.scheduledDates) : "";

  return (
    <div className="cp-tb-playbook">
      <div className="cp-tb-pitch-box">
        <div className="ib-v5-section-head">
          <span className="cp-tb-kicker">{copy("30 秒破题总述", "30-Second Opening Pitch")}</span>
          <div className="ib-v5-hub-toolbar">
            <button
              type="button"
              className={`ib-v5-btn ib-v5-btn--sm${maskMode ? " is-active" : ""}`}
              data-testid="playbook-mask-toggle-btn"
              onClick={() => {
                triggerTactile("tick");
                setMaskMode((prev) => !prev);
                setRevealedPitch(false);
              }}
            >
              {maskMode ? copy("自测遮罩：已开启", "Self-Test Mask: ON") : copy("遮住自测", "Cover to Test")}
            </button>
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--sm"
              data-testid="playbook-tts-play-btn"
              onClick={speech.toggle}
            >
              {speech.status === "starting" ? (isEn ? "Cancel" : "取消朗读") : speech.active
                ? copy("停止示范", "Stop")
                : copy("▶ 朗读一句口语示范", "▶ Play Spoken Model")}
            </button>
            {!scheduleReceipt ? (
              <button
                type="button"
                className="ib-v5-btn ib-v5-btn--sm"
                data-testid="playbook-enqueue-retest-btn"
                disabled={scheduling}
                onClick={() => void handleScheduleRetest()}
              >
                {scheduling
                  ? copy("正在排期…", "Scheduling…")
                  : copy("+ 排 1/3/7 天复测", "+ Schedule 1/3/7d Retest")}
              </button>
            ) : null}
          </div>
        </div>
        {speech.notice && <p role="status">{speech.notice}</p>}
        <div
          className={`cp-tb-maskable${maskMode && !revealedPitch ? " is-masked" : ""}`}
          onClick={() => {
            if (maskMode && !revealedPitch) setRevealedPitch(true);
          }}
        >
          <p>
            <InlineCodeText text={block.opening_pitch} />
          </p>
          {maskMode && !revealedPitch ? (
            <span className="cp-tb-mask-hint">{copy("先自己口述一遍，点击揭晓参考话术", "Speak first, click to reveal")}</span>
          ) : null}
        </div>
        {scheduleReceipt ? (
          <div
            className="ib-v5-receipt-box is-success"
            role="status"
            data-testid="playbook-schedule-receipt"
            data-task-id={scheduleReceipt.taskId}
          >
            <div className="ib-v5-receipt-head">
              <strong>
                {copy(
                  "已创建学习任务",
                  "Created learning task",
                )}
              </strong>
              {compactDates ? (
                <span className="ib-v5-receipt-dates cp-tabular">{compactDates}</span>
              ) : null}
            </div>
            <p className="ib-v5-receipt-sub">
              {copy(
                "本次仅建复测任务，未自动写入私题库",
                "Retest scheduled. Your private question bank is unchanged.",
              )}
            </p>
            <div className="ib-v5-receipt-foot">
              {inRouter ? (
                <Link to="/twin" className="ib-v5-quiet-link" data-testid="playbook-twin-link">
                  {copy("在备战档案查看今日复测 →", "View due retests in Prep Dossier →")}
                </Link>
              ) : (
                <a href="/twin" className="ib-v5-quiet-link" data-testid="playbook-twin-link">
                  {copy("在备战档案查看今日复测 →", "View due retests in Prep Dossier →")}
                </a>
              )}
            </div>
          </div>
        ) : null}
        {scheduleError ? (
          <div
            className="ib-v5-receipt-box is-error"
            role="alert"
            data-testid="playbook-schedule-error"
          >
            <div className="ib-v5-receipt-head">
              <strong>
                {copy(
                  `排期保存失败（${scheduleError}），原稿已保留`,
                  `Failed to save schedule (${scheduleError}); draft preserved.`,
                )}
              </strong>
            </div>
            <p className="ib-v5-receipt-sub">
              {copy(
                "重试会自动去重，不会重复创建任务。",
                "Retrying is deduplicated and will not create duplicate tasks.",
              )}
            </p>
            <div className="ib-v5-receipt-foot">
              <span className="ib-v5-receipt-meta">
                {copy("当前状态：未入库", "Status: Not persisted")}
              </span>
              <button
                type="button"
                className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
                data-testid="playbook-schedule-retry-btn"
                disabled={scheduling}
                onClick={() => void handleScheduleRetest()}
              >
                {scheduling ? copy("重试中…", "Retrying…") : copy("重试保存", "Retry Save")}
              </button>
            </div>
          </div>
        ) : null}
      </div>

      <ol className="cp-tb-layers-list">
        {(block.answer_layers ?? []).map((rawLayer, idx) => {
          const isStr = typeof rawLayer === "string";
          const tag = isStr ? copy(`第 ${idx + 1} 层`, `Layer ${idx + 1}`) : String(rawLayer?.tag ?? copy(`第 ${idx + 1} 层`, `Layer ${idx + 1}`));
          const content = isStr ? rawLayer : String(rawLayer?.content ?? "");
          return (
            <li key={`${tag}-${idx}`}>
              <span className="cp-tb-layer-tag">{tag}</span>
              <span>
                <InlineCodeText text={content} />
              </span>
            </li>
          );
        })}
      </ol>

      {block.follow_ups && block.follow_ups.length > 0 ? (
        <div className="cp-tb-followups">
          <span className="cp-tb-kicker">{copy("高频追问防线", "Follow-up Defense")}</span>
          {block.follow_ups.map((fu, idx) => (
            <details key={idx} className="cp-tb-followup-item">
              <summary>
                <InlineCodeText text={fu.question} />
              </summary>
              <p>
                <InlineCodeText text={fu.key_point} />
              </p>
            </details>
          ))}
        </div>
      ) : null}

      {block.red_flags && block.red_flags.length > 0 ? (
        <div className="cp-tb-redflags">
          <span className="cp-tb-redflag-badge">{copy("避坑红线", "Red Flags")}</span>
          <ul>
            {block.red_flags.map((rf, idx) => (
              <li key={idx}>
                <InlineCodeText text={rf} />
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 10. Deterministic Collapsible SVG Mindmap                                  */
/* -------------------------------------------------------------------------- */

function MindmapView({
  block,
  copy,
  english = false,
}: {
  block: MindmapBlock;
  copy: CopyFn;
  english?: boolean;
}) {
  const safeRoot = useMemo(() => {
    const r = block.root && typeof block.root === "object" ? block.root : { label: block.title || "Root" };
    return {
      label: String(r.label || block.title || "Root"),
      detail: String(r.detail || r.note || block.summary || ""),
    };
  }, [block.root, block.summary, block.title]);

  const safeBranches = useMemo(() => {
    const raw = Array.isArray(block.branches) ? block.branches : [];
    return raw
      .filter((b): b is NonNullable<typeof b> => Boolean(b && typeof b === "object"))
      .map((br) => {
        const rawChildren = Array.isArray(br.children) ? br.children : [];
        const normChildren = rawChildren
          .map((ch) => {
            if (typeof ch === "string") {
              const trimmed = ch.trim();
              return trimmed ? { label: trimmed, detail: "" } : null;
            }
            if (ch && typeof ch === "object") {
              const lbl = String(ch.label ?? "").trim();
              if (!lbl) return null;
              return { label: lbl, detail: String(ch.detail || ch.note || "") };
            }
            return null;
          })
          .filter((x): x is { label: string; detail: string } => x !== null);
        return {
          label: String(br.label || ""),
          detail: String(br.detail || br.note || ""),
          tone: br.tone ?? ("accent" as const),
          children: normChildren,
        };
      })
      .filter((br) => Boolean(br.label));
  }, [block.branches]);

  const [collapsed, setCollapsed] = useState<Record<number, boolean>>({});
  const [selected, setSelected] = useState<{ label: string; detail: string }>({
    label: safeRoot.label,
    detail: safeRoot.detail,
  });

  const rows = useMemo(() => {
    const out: {
      bIdx: number;
      branch: (typeof safeBranches)[number];
      yCenter: number;
      leaves: { label: string; detail: string; y: number }[];
    }[] = [];
    let yCursor = 24;
    safeBranches.forEach((branch, bIdx) => {
      const isClosed = Boolean(collapsed[bIdx]);
      const visibleChildren = isClosed ? [] : branch.children;
      const count = Math.max(1, visibleChildren.length);
      const blockH = count * 38;
      const yCenter = yCursor + blockH / 2;
      const leaves = visibleChildren.map((child, cIdx) => ({
        label: child.label,
        detail: child.detail || branch.detail || branch.label,
        y: yCursor + cIdx * 38 + 19,
      }));
      out.push({ bIdx, branch, yCenter, leaves });
      yCursor += blockH + 14;
    });
    return { items: out, totalHeight: Math.max(150, yCursor + 12) };
  }, [safeBranches, collapsed]);

  const rootY = rows.totalHeight / 2;
  const width = 760;
  const allCollapsed =
    safeBranches.length > 0 && safeBranches.every((_, idx) => Boolean(collapsed[idx]));

  const toggleAllBranches = () => {
    triggerTactile("tick");
    if (allCollapsed) {
      setCollapsed({});
    } else {
      const next: Record<number, boolean> = {};
      safeBranches.forEach((_, idx) => {
        next[idx] = true;
      });
      setCollapsed(next);
    }
  };

  const renderSvg = (scaleFactor: number) => {
    const scaledW = Math.round(width * scaleFactor);
    const scaledH = Math.round(rows.totalHeight * scaleFactor);
    return (
      <svg
        className="cp-tb-svg"
        role="img"
        aria-label={block.title}
        viewBox={`0 0 ${width} ${rows.totalHeight}`}
        width={scaledW}
        height={scaledH}
      >
        {rows.items.map(({ bIdx, branch, yCenter, leaves }) => (
          <g key={`mm-b-${bIdx}`}>
            <path
              className={`cp-tb-mm-edge cp-tb-mm-tone-${branch.tone ?? "accent"}`}
              d={`M 164 ${rootY} C 202 ${rootY}, 202 ${yCenter}, 240 ${yCenter}`}
            />
            {leaves.map((leaf, lIdx) => (
              <path
                key={`mm-le-${lIdx}`}
                className={`cp-tb-mm-edge cp-tb-mm-tone-${branch.tone ?? "accent"}`}
                d={`M 412 ${yCenter} C 442 ${yCenter}, 442 ${leaf.y}, 470 ${leaf.y}`}
              />
            ))}
            <g
              role="button"
              tabIndex={0}
              className={`cp-tb-mm-branch cp-tb-mm-tone-${branch.tone ?? "accent"}`}
              aria-expanded={!collapsed[bIdx]}
              onClick={() => {
                triggerTactile("tick");
                setCollapsed((prev) => ({ ...prev, [bIdx]: !prev[bIdx] }));
                setSelected({ label: branch.label, detail: branch.detail || safeRoot.detail });
              }}
              onKeyDown={(ev: KeyboardEvent<SVGGElement>) => {
                if (ev.key === "Enter" || ev.key === " ") {
                  ev.preventDefault();
                  triggerTactile("tick");
                  setCollapsed((prev) => ({ ...prev, [bIdx]: !prev[bIdx] }));
                  setSelected({ label: branch.label, detail: branch.detail || safeRoot.detail });
                }
              }}
            >
              <title>{branch.label}</title>
              <rect x={240} y={yCenter - 16} width={172} height={32} rx={10} />
              <text x={326} y={yCenter + 4.5} textAnchor="middle">
                {collapsed[bIdx] ? "▸ " : "▾ "}
                {truncateVisualText(branch.label, 10.5)}
              </text>
            </g>
            {leaves.map((leaf, lIdx) => (
              <g
                key={`mm-l-${lIdx}`}
                role="button"
                tabIndex={0}
                className={`cp-tb-mm-leaf${selected.label === leaf.label ? " is-selected" : ""}`}
                onClick={() => {
                  triggerTactile("tick");
                  setSelected({ label: leaf.label, detail: leaf.detail });
                }}
                onKeyDown={(ev: KeyboardEvent<SVGGElement>) => {
                  if (ev.key === "Enter" || ev.key === " ") {
                    ev.preventDefault();
                    triggerTactile("tick");
                    setSelected({ label: leaf.label, detail: leaf.detail });
                  }
                }}
              >
                <title>{leaf.label}</title>
                <rect x={470} y={leaf.y - 14} width={274} height={28} rx={7} />
                <text x={482} y={leaf.y + 4}>
                  {truncateVisualText(leaf.label, 20.5)}
                </text>
              </g>
            ))}
          </g>
        ))}

        <g
          role="button"
          tabIndex={0}
          className="cp-tb-mm-root"
          onClick={() => {
            triggerTactile("tick");
            setSelected({ label: safeRoot.label, detail: safeRoot.detail });
          }}
          onKeyDown={(ev: KeyboardEvent<SVGGElement>) => {
            if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              triggerTactile("tick");
              setSelected({
                label: safeRoot.label,
                detail: safeRoot.detail,
              });
            }
          }}
        >
          <title>{safeRoot.label}</title>
          <rect x={12} y={rootY - 20} width={152} height={40} rx={12} />
          <text x={88} y={rootY + 5} textAnchor="middle">
            {truncateVisualText(safeRoot.label, 10.2)}
          </text>
        </g>
      </svg>
    );
  };

  return (
    <div className="cp-tb-mindmap">
      <VisualCanvasViewport
        title={block.title}
        badge={copy("概念导图", "Mindmap")}
        contentWidth={width}
        contentHeight={rows.totalHeight}
        testId="mindmap-canvas"
        fullscreenBtnTestId="mindmap-fullscreen-btn"
        english={english}
        toolbarActions={
          safeBranches.length > 1 ? (
            <button
              type="button"
              className="cp-tb-dagre-btn"
              data-testid="mindmap-toggle-all-btn"
              onClick={toggleAllBranches}
            >
              {allCollapsed ? copy("全部展开", "Expand all") : copy("全部收起", "Collapse all")}
            </button>
          ) : null
        }
        renderContent={({ isFullscreen, inlineScale }) => renderSvg(isFullscreen ? 1 : inlineScale)}
        renderFooter={() => (
          <div className="cp-tb-inspector cp-vp-mm-inspector" aria-live="polite">
            <span className="cp-tb-inspector-tag">{selected.label}</span>
            <span>
              {selected.detail ||
                copy(
                  "点击分支可折叠/展开，点击节点查看说明。",
                  "Click branches to fold/expand, or click nodes for details.",
                )}
            </span>
          </div>
        )}
      />
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Unified Dispatcher                                                         */
/* -------------------------------------------------------------------------- */

export function TeachingBlockBody({
  block,
  sources,
  onRetest,
  sessionId,
  onStartMock,
  onAskNode,
}: {
  block: TeachingBlock;
  sources: TeachingEvidence[];
  onRetest?: (topic: string) => void;
  sessionId?: number;
  onStartMock?: (durationMinutes: 15 | 30 | 45, block: JdBattlegroundCardData) => void;
  onAskNode?: (payload: DiagramAskNodePayload) => void;
}) {
  const locale = useLocale();
  const english = locale === "en";
  const copy: CopyFn = (zh, en) => (english ? en : zh);
  const resetKey = `${block.id}:${block.type}:${block.version_message_id ?? 0}:${block.title}`;

  switch (block.type) {
    case "analogy_card":
      return <AnalogyCardView key={resetKey} block={block} copy={copy} />;
    case "diagram":
      return <DiagramView key={resetKey} block={block} sources={sources} copy={copy} onAskNode={onAskNode} english={english} />;
    case "table":
      return <TableView key={resetKey} block={block} copy={copy} />;
    case "step_stepper":
      return <StepStepperView key={resetKey} block={block} copy={copy} />;
    case "demo":
      return <LegacyPresetLab key={resetKey} block={block} copy={copy} />;
    case "interactive_lab":
      return <DeclarativeLabView key={resetKey} block={block} copy={copy} />;
    case "code_block":
      return <CodeBlockView key={resetKey} block={block} copy={copy} />;
    case "chart":
      return <MetricChartView key={resetKey} block={block} sources={sources} copy={copy} />;
    case "micro_check":
      return <MicroCheckView key={resetKey} block={block} copy={copy} onRetest={onRetest} />;
    case "interview_playbook":
      return <InterviewPlaybookView key={resetKey} block={block} copy={copy} />;
    case "formula_breakdown":
      return <FormulaBreakdownView key={resetKey} block={block} copy={copy} english={english} />;
    case "mindmap":
      return <MindmapView key={resetKey} block={block} copy={copy} english={english} />;
    case "coach_retake_card":
      return <CoachRetakeCard key={resetKey} block={block} sessionId={sessionId} />;
    case "jd_battleground_card":
      return <JdBattlegroundCard key={resetKey} block={block} onStartMock={onStartMock} />;
  }
}
