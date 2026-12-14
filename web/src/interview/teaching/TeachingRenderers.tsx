import katex from "katex";
import "katex/dist/katex.min.css";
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
import type {
  AnalogyCardBlock,
  CodeBlock,
  DemoBlock,
  DiagramBlock,
  FormulaBreakdownBlock,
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
        <p>{block.core_intuition}</p>
      </div>
      <p className="cp-tb-analogy-line">
        <strong>{copy("生活类比：", "Analogy: ")}</strong>
        {block.analogy}
      </p>
      {block.takeaway ? <p className="cp-tb-takeaway">{block.takeaway}</p> : null}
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
}: {
  block: DiagramBlock;
  sources: TeachingEvidence[];
  copy: CopyFn;
}) {
  const markerId = useId().replace(/:/g, "");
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

  const isSeq = block.kind === "sequence";
  const isTree = block.kind === "decision_tree";
  const count = Math.max(1, block.nodes.length);
  const nodeDetails = block.node_details ?? [];
  const activeLabel = block.nodes[selectedIdx] ?? block.nodes[0] ?? "";
  const activeDetail =
    nodeDetails[selectedIdx]?.detail ||
    block.edges
      .filter(([from, to]) => from === selectedIdx || to === selectedIdx)
      .map(([from, to, lbl]) => `${block.nodes[from]} → ${block.nodes[to]} (${lbl})`)
      .join(" · ");

  const treeDepth = Math.max(0, Math.floor(Math.log2(Math.max(1, count))));
  const width = isSeq
    ? Math.max(460, count * 148)
    : isTree
      ? Math.max(620, 2 ** treeDepth * 144)
      : Math.max(480, count * 146);
  const height = isSeq
    ? 92 + Math.max(1, block.edges.length) * 52
    : isTree
      ? 74 + (treeDepth + 1) * 86
      : count <= 4
        ? 188
        : 64 + Math.ceil(count / 3) * 102;

  const coords = block.nodes.map((_, i) => {
    if (isSeq) {
      return { x: ((i + 0.5) * width) / count, y: 34 };
    }
    if (isTree) {
      if (i === 0) return { x: width / 2, y: 36 };
      const depth = Math.floor(Math.log2(i + 1));
      const rowCount = 2 ** depth;
      const posInRow = i + 1 - rowCount;
      return {
        x: ((posInRow + 0.5) * width) / rowCount,
        y: 36 + depth * 84,
      };
    }
    if (count <= 4) {
      return { x: ((i + 0.5) * width) / count, y: i % 2 === 0 ? 74 : 114 };
    }
    const cols = 3;
    const col = i % cols;
    const row = Math.floor(i / cols);
    return { x: ((col + 0.5) * width) / cols, y: 46 + row * 94 };
  });

  return (
    <div className="cp-tb-diagram">
      <div className="cp-tb-basis-row">
        <span className={`cp-tb-badge cp-tb-badge-${basisBadge.tone}`}>{basisBadge.text}</span>
      </div>
      <div className="cp-tb-svg-scroll">
        <svg
          className="cp-tb-svg"
          role="img"
          aria-label={block.title}
          viewBox={`0 0 ${width} ${height}`}
          width={width}
          height={height}
        >
          <defs>
            <marker
              id={`arr-${markerId}`}
              viewBox="0 0 10 10"
              refX="8.5"
              refY="5"
              markerWidth="6.5"
              markerHeight="6.5"
              orient="auto-start-reverse"
            >
              <path d="M 0 0 L 10 5 L 0 10 z" className="cp-tb-svg-arrow" />
            </marker>
          </defs>
          {isSeq
            ? coords.map((pt, i) => (
                <line
                  key={`life-${i}`}
                  x1={pt.x}
                  x2={pt.x}
                  y1={54}
                  y2={height - 10}
                  className="cp-tb-svg-lifeline"
                />
              ))
            : null}
          {block.edges.map(([from, to, edgeLabel], i) => {
            const p1 = coords[from] ?? coords[0];
            const p2 = coords[to] ?? coords[0];
            const highlighted = from === selectedIdx || to === selectedIdx;
            if (isSeq) {
              const ly = 78 + i * 50;
              const d =
                from === to ? `M ${p1.x} ${ly} h 42 v 16 h -42` : `M ${p1.x} ${ly} H ${p2.x}`;
              const tx = from === to ? p1.x + 48 : (p1.x + p2.x) / 2;
              return (
                <g key={`e-${i}`} className={highlighted ? "cp-tb-edge is-active" : "cp-tb-edge"}>
                  <title>{`${block.nodes[from]} → ${block.nodes[to]}: ${edgeLabel}`}</title>
                  <path d={d} markerEnd={`url(#arr-${markerId})`} />
                  <text x={tx} y={ly - 7} textAnchor="middle">
                    {`${i + 1}. ${edgeLabel.length > 18 ? edgeLabel.slice(0, 17) + "…" : edgeLabel}`}
                  </text>
                </g>
              );
            }
            const midX = (p1.x + p2.x) / 2;
            const midY = (p1.y + p2.y) / 2;
            const arcLift = from === to ? -44 : i % 2 === 0 ? -24 : 24;
            const d =
              from === to
                ? `M ${p1.x + 24} ${p1.y - 16} C ${p1.x + 68} ${p1.y - 54}, ${p1.x - 68} ${p1.y - 54}, ${p1.x - 24} ${p1.y - 16}`
                : `M ${p1.x} ${p1.y} Q ${midX} ${midY + arcLift} ${p2.x} ${p2.y}`;
            return (
              <g key={`e-${i}`} className={highlighted ? "cp-tb-edge is-active" : "cp-tb-edge"}>
                <title>{`${block.nodes[from]} → ${block.nodes[to]}: ${edgeLabel}`}</title>
                <path d={d} markerEnd={`url(#arr-${markerId})`} />
                <text x={midX} y={midY + arcLift * 0.55 - 5} textAnchor="middle">
                  {edgeLabel.length > 16 ? edgeLabel.slice(0, 15) + "…" : edgeLabel}
                </text>
              </g>
            );
          })}
          {block.nodes.map((node, i) => {
            const pt = coords[i];
            const selected = i === selectedIdx;
            const tone = nodeDetails[i]?.tone ?? "neutral";
            const rx = block.kind === "state" ? 18 : 9;
            return (
              <g
                key={`n-${i}`}
                role="button"
                tabIndex={0}
                aria-pressed={selected}
                className={`cp-tb-node cp-tb-node-${tone}${selected ? " is-selected" : ""}`}
                onClick={() => {
                  triggerTactile("tick");
                  setSelectedIdx(i);
                }}
                onKeyDown={(ev: KeyboardEvent<SVGGElement>) => {
                  if (ev.key === "Enter" || ev.key === " ") {
                    ev.preventDefault();
                    triggerTactile("tick");
                    setSelectedIdx(i);
                  }
                }}
              >
                <title>{node}</title>
                <rect x={pt.x - 62} y={pt.y - 18} width={124} height={36} rx={rx} />
                <text x={pt.x} y={pt.y + 4.5} textAnchor="middle">
                  {node.length > 13 ? node.slice(0, 12) + "…" : node}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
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
  refs: number[];
  sources: TeachingEvidence[];
  copy: CopyFn;
}) {
  const valid = refs.filter((idx) => Boolean(sources[idx]));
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

function TableView({ block, copy }: { block: TableBlock; copy: CopyFn }) {
  const badgeMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const b of block.badges ?? []) {
      map.set(`${b.row}:${b.col}`, b.tone);
    }
    return map;
  }, [block.badges]);

  return (
    <div className="cp-tb-table-wrap">
      <div className="cp-tb-table-scroll">
        <table className="cp-tb-table">
          <thead>
            <tr>
              {block.columns.map((col, idx) => (
                <th key={`${col}-${idx}`}>{col}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {block.rows.map((row, rIdx) => {
              const isHighlighted = block.highlight_row === rIdx;
              return (
                <tr key={rIdx} className={isHighlighted ? "is-highlight" : undefined}>
                  {row.map((cell, cIdx) => {
                    const tone = badgeMap.get(`${rIdx}:${cIdx}`);
                    const numeric = /^[\d.,+\-%<>=~\s]+(ms|s|MB|GB|KB|x|×|%|次|条)?$/i.test(
                      cell.trim(),
                    );
                    return (
                      <td key={cIdx} className={numeric ? "cp-tabular" : undefined}>
                        {tone ? (
                          <span className={`cp-tb-badge cp-tb-badge-${tone}`}>{cell}</span>
                        ) : (
                          <span>
                            {cell}
                            {isHighlighted && cIdx === 0 ? (
                              <span className="cp-tb-rec-pill">{copy("推荐", "Rec")}</span>
                            ) : null}
                          </span>
                        )}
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
          <span>{block.verdict}</span>
        </div>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 4. Interactive Step-by-Step Walkthrough                                    */
/* -------------------------------------------------------------------------- */

function StepStepperView({ block, copy }: { block: StepStepperBlock; copy: CopyFn }) {
  const [stepIdx, setStepIdx] = useState(0);
  const clamped = Math.min(Math.max(0, stepIdx), Math.max(0, block.steps.length - 1));
  const step = block.steps[clamped];

  const move = (next: number) => {
    const target = Math.min(block.steps.length - 1, Math.max(0, next));
    if (target !== clamped) {
      triggerTactile("detent");
      setStepIdx(target);
    }
  };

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
        {block.steps.map((item, idx) => (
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
          <p className="cp-tb-step-note">{step.note}</p>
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
            `Step ${clamped + 1} / ${block.steps.length} · 键盘 ←/→`,
            `Step ${clamped + 1} / ${block.steps.length} · Keys ←/→`,
          )}
        </span>
        <TactileButton
          size="sm"
          variant="primary"
          disabled={clamped >= block.steps.length - 1}
          onClick={() => move(clamped + 1)}
        >
          <span>
            {clamped < block.steps.length - 1
              ? copy(
                  `下一步：${block.steps[clamped + 1].label}`,
                  `Next: ${block.steps[clamped + 1].label}`,
                )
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
      {block.footnote ? <p className="cp-tb-footnote">{block.footnote}</p> : null}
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
  const origin = block.data_origin ?? (block.basis === "observed" ? "observed" : "teaching");
  const isObserved = origin === "observed";
  const series = useMemo(() => {
    if (block.series_points && block.series_points.length > 0) {
      return block.series_points;
    }
    return block.points.map(([label, value, ref]) => ({
      label,
      value,
      delta: "",
      tone: "accent" as const,
      source_ref: ref ?? null,
    }));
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
          const toY = (v: number) => 122 - ((v - minVal) / span) * 92;
          const zeroY = toY(0);
          return (
            <div className="cp-tb-svg-scroll">
              <svg
                className="cp-tb-line-svg"
                role="img"
                aria-label={block.title}
                viewBox="0 0 460 156"
                width={460}
                height={156}
              >
                {minVal < 0 ? (
                  <line x1={32} y1={zeroY} x2={428} y2={zeroY} className="cp-tb-line-zero" />
                ) : null}
                {series.map((pt, i) => {
                  const x = 44 + (i * 372) / Math.max(1, series.length - 1);
                  const y = toY(pt.value);
                  const next = series[i + 1];
                  const nx = next ? 44 + ((i + 1) * 372) / Math.max(1, series.length - 1) : x;
                  const ny = next ? toY(next.value) : y;
                  return (
                    <g key={i}>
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
                      <text x={x} y={144} textAnchor="middle" className="cp-tb-line-lbl">
                        {pt.label.length > 10 ? pt.label.slice(0, 9) + "…" : pt.label}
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

      {block.footnote ? <p className="cp-tb-footnote">{block.footnote}</p> : null}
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
          <p className="cp-tb-check-prompt">{block.prompt}</p>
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
                  <span>{opt}</span>
                </button>
              );
            })}
          </div>
        </>
      ) : (
        <div className="cp-tb-check-sentence">
          {blankSegments.map((seg, idx) =>
            seg.kind === "text" ? (
              <span key={`t-${idx}`}>{seg.text}</span>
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
          <p>{block.explanation}</p>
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
  const [speaking, setSpeaking] = useState(false);
  const [scheduling, setScheduling] = useState(false);
  const [scheduleReceipt, setScheduleReceipt] = useState<ScheduleRetestReceipt | null>(null);
  const [scheduleError, setScheduleError] = useState<string | null>(null);
  const scheduleKeyRef = useRef<string | null>(null);

  const handlePlayPitch = () => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
    try {
      window.speechSynthesis.cancel();
      if (speaking) {
        setSpeaking(false);
        return;
      }
      const Utter = globalThis.SpeechSynthesisUtterance;
      if (!Utter) return;
      const u = new Utter(block.opening_pitch);
      u.onend = () => setSpeaking(false);
      u.onerror = () => setSpeaking(false);
      setSpeaking(true);
      window.speechSynthesis.speak(u);
    } catch {
      setSpeaking(false);
    }
  };

  const handleScheduleRetest = async () => {
    if (scheduling || scheduleReceipt) return;
    if (!scheduleKeyRef.current) {
      scheduleKeyRef.current = crypto.randomUUID();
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
              className="ib-v5-btn ib-v5-btn--sm"
              data-testid="playbook-tts-play-btn"
              onClick={handlePlayPitch}
            >
              {speaking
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
        <p>{block.opening_pitch}</p>
        {scheduleReceipt ? (
          <div
            className="ib-v5-receipt-box is-success"
            role="status"
            data-testid="playbook-schedule-receipt"
          >
            <div className="ib-v5-receipt-head">
              <strong>
                {copy(
                  `已创建学习任务 #${scheduleReceipt.taskId}`,
                  `Created learning task #${scheduleReceipt.taskId}`,
                )}
              </strong>
              {compactDates ? (
                <span className="ib-v5-receipt-dates cp-tabular">{compactDates}</span>
              ) : null}
            </div>
            <p className="ib-v5-receipt-sub">
              {copy(
                `已创建学习任务 #${scheduleReceipt.taskId}${compactDates ? `（${compactDates}）` : ""}；本次仅建复测任务，未自动写入私题库`,
                `Created learning task #${scheduleReceipt.taskId}${compactDates ? ` (${compactDates})` : ""}; scheduled retest only, not added to private bank.`,
              )}
            </p>
            <div className="ib-v5-receipt-foot">
              <span className="ib-v5-receipt-meta">
                {copy("同次提交已幂等去重", "Idempotent submission persisted")}
              </span>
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
                "点击重试将沿用同一提交键，避免网络抖动造成重复建单。",
                "Retrying reuses the same submission key to avoid duplicate tasks.",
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
        {block.answer_layers.map((layer, idx) => (
          <li key={`${layer.tag}-${idx}`}>
            <span className="cp-tb-layer-tag">{layer.tag}</span>
            <span>{layer.content}</span>
          </li>
        ))}
      </ol>

      {block.follow_ups && block.follow_ups.length > 0 ? (
        <div className="cp-tb-followups">
          <span className="cp-tb-kicker">{copy("高频追问防线", "Follow-up Defense")}</span>
          {block.follow_ups.map((fu, idx) => (
            <details key={idx} className="cp-tb-followup-item">
              <summary>{fu.question}</summary>
              <p>{fu.key_point}</p>
            </details>
          ))}
        </div>
      ) : null}

      <div className="cp-tb-redflags">
        <span className="cp-tb-redflag-badge">{copy("避坑红线", "Red Flags")}</span>
        <ul>
          {block.red_flags.map((rf, idx) => (
            <li key={idx}>{rf}</li>
          ))}
        </ul>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 10. KaTeX Formula Breakdown (Bidirectional Interactive Term Highlight)     */
/* -------------------------------------------------------------------------- */

function FormulaBreakdownView({ block, copy }: { block: FormulaBreakdownBlock; copy: CopyFn }) {
  const [activeIdx, setActiveIdx] = useState<number>(0);

  const renderedHtml = useMemo(() => {
    try {
      return katex.renderToString(block.latex, {
        displayMode: true,
        throwOnError: false,
        trust: false,
        strict: "ignore",
        maxExpand: 100,
        maxSize: 12,
      });
    } catch {
      return null;
    }
  }, [block.latex]);

  return (
    <div className="cp-tb-formula">
      <div className="cp-tb-formula-stage">
        {renderedHtml ? (
          <div className="cp-tb-katex-box" dangerouslySetInnerHTML={{ __html: renderedHtml }} />
        ) : (
          <code className="cp-tb-formula-fallback">{block.latex}</code>
        )}
        <div
          className="cp-tb-term-pills"
          role="tablist"
          aria-label={copy("公式符号", "Formula terms")}
        >
          {block.terms.map((term, idx) => (
            <button
              key={`${term.symbol}-${idx}`}
              type="button"
              role="tab"
              aria-selected={idx === activeIdx}
              className={`cp-tb-term-pill cp-tb-tone-${term.tone ?? "accent"}${idx === activeIdx ? " is-active" : ""}`}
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
      </div>

      <div className="cp-tb-term-grid">
        {block.terms.map((term, idx) => (
          <button
            key={`${term.symbol}-${idx}`}
            type="button"
            className={`cp-tb-term-card cp-tb-tone-${term.tone ?? "accent"}${idx === activeIdx ? " is-active" : ""}`}
            aria-pressed={idx === activeIdx}
            onClick={() => {
              triggerTactile("tick");
              setActiveIdx(idx);
            }}
          >
            <div className="cp-tb-term-head">
              <span className="cp-tb-term-sym cp-tabular">{term.symbol}</span>
              <strong>{term.title}</strong>
            </div>
            <p>{term.explanation}</p>
          </button>
        ))}
      </div>
      {block.footnote ? <p className="cp-tb-footnote">{block.footnote}</p> : null}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 11. Deterministic Collapsible SVG Mindmap                                  */
/* -------------------------------------------------------------------------- */

function MindmapView({ block, copy }: { block: MindmapBlock; copy: CopyFn }) {
  const [collapsed, setCollapsed] = useState<Record<number, boolean>>({});
  const [selected, setSelected] = useState<{ label: string; detail: string }>({
    label: block.root.label,
    detail: block.root.detail || block.summary,
  });

  const rows = useMemo(() => {
    const out: {
      bIdx: number;
      branch: MindmapBlock["branches"][number];
      yCenter: number;
      leaves: { label: string; detail: string; y: number }[];
    }[] = [];
    let yCursor = 24;
    block.branches.forEach((branch, bIdx) => {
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
  }, [block.branches, collapsed]);

  const rootY = rows.totalHeight / 2;
  const width = 660;

  return (
    <div className="cp-tb-mindmap">
      <div className="cp-tb-svg-scroll">
        <svg
          className="cp-tb-svg"
          role="img"
          aria-label={block.title}
          viewBox={`0 0 ${width} ${rows.totalHeight}`}
          width={width}
          height={rows.totalHeight}
        >
          {rows.items.map(({ bIdx, branch, yCenter, leaves }) => (
            <g key={`mm-b-${bIdx}`}>
              <path
                className={`cp-tb-mm-edge cp-tb-mm-tone-${branch.tone ?? "accent"}`}
                d={`M 148 ${rootY} C 186 ${rootY}, 186 ${yCenter}, 224 ${yCenter}`}
              />
              {leaves.map((leaf, lIdx) => (
                <path
                  key={`mm-le-${lIdx}`}
                  className={`cp-tb-mm-edge cp-tb-mm-tone-${branch.tone ?? "accent"}`}
                  d={`M 372 ${yCenter} C 400 ${yCenter}, 400 ${leaf.y}, 426 ${leaf.y}`}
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
                  setSelected({ label: branch.label, detail: branch.detail || block.summary });
                }}
                onKeyDown={(ev: KeyboardEvent<SVGGElement>) => {
                  if (ev.key === "Enter" || ev.key === " ") {
                    ev.preventDefault();
                    triggerTactile("tick");
                    setCollapsed((prev) => ({ ...prev, [bIdx]: !prev[bIdx] }));
                    setSelected({ label: branch.label, detail: branch.detail || block.summary });
                  }
                }}
              >
                <rect x={224} y={yCenter - 16} width={148} height={32} rx={10} />
                <text x={298} y={yCenter + 4.5} textAnchor="middle">
                  {collapsed[bIdx] ? "▸ " : "▾ "}
                  {branch.label.length > 12 ? branch.label.slice(0, 11) + "…" : branch.label}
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
                  <rect x={426} y={leaf.y - 14} width={218} height={28} rx={7} />
                  <text x={438} y={leaf.y + 4}>
                    {leaf.label.length > 22 ? leaf.label.slice(0, 21) + "…" : leaf.label}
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
              setSelected({ label: block.root.label, detail: block.root.detail || block.summary });
            }}
            onKeyDown={(ev: KeyboardEvent<SVGGElement>) => {
              if (ev.key === "Enter" || ev.key === " ") {
                ev.preventDefault();
                triggerTactile("tick");
                setSelected({
                  label: block.root.label,
                  detail: block.root.detail || block.summary,
                });
              }
            }}
          >
            <rect x={12} y={rootY - 20} width={136} height={40} rx={12} />
            <text x={80} y={rootY + 5} textAnchor="middle">
              {block.root.label.length > 12
                ? block.root.label.slice(0, 11) + "…"
                : block.root.label}
            </text>
          </g>
        </svg>
      </div>
      <div className="cp-tb-inspector" aria-live="polite">
        <span className="cp-tb-inspector-tag">{selected.label}</span>
        <span>
          {selected.detail ||
            copy(
              "点击分支可折叠/展开，点击节点查看说明。",
              "Click branches to fold/expand, or click nodes for details.",
            )}
        </span>
      </div>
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
}: {
  block: TeachingBlock;
  sources: TeachingEvidence[];
  onRetest?: (topic: string) => void;
  sessionId?: number;
  onStartMock?: (durationMinutes: 15 | 30 | 45, block: JdBattlegroundCardData) => void;
}) {
  const locale = useLocale();
  const copy: CopyFn = (zh, en) => (locale === "en" ? en : zh);
  const resetKey = `${block.id}:${block.type}:${block.version_message_id ?? 0}:${block.title}`;

  switch (block.type) {
    case "analogy_card":
      return <AnalogyCardView key={resetKey} block={block} copy={copy} />;
    case "diagram":
      return <DiagramView key={resetKey} block={block} sources={sources} copy={copy} />;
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
      return <FormulaBreakdownView key={resetKey} block={block} copy={copy} />;
    case "mindmap":
      return <MindmapView key={resetKey} block={block} copy={copy} />;
    case "coach_retake_card":
      return <CoachRetakeCard key={resetKey} block={block} sessionId={sessionId} />;
    case "jd_battleground_card":
      return <JdBattlegroundCard key={resetKey} block={block} onStartMock={onStartMock} />;
  }
}
