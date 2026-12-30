import { useState } from "react";
import { Icon } from "../../kit/Icon";
import { triggerTactile } from "../../kit/tactileFeedback";
import { DiagramCanvas, type DiagramAskNodePayload } from "../DiagramCanvas";
import { InlineCodeText } from "../InlineCodeText";
import { VisualCanvasViewport } from "../VisualCanvasViewport";
import type { AnalogyCardBlock, DiagramBlock, TeachingEvidence } from "../teachingTypes";

export type CopyFn = (zh: string, en: string) => string;

/* -------------------------------------------------------------------------- */
/* 1. Analogy Card                                                            */
/* -------------------------------------------------------------------------- */

export function AnalogyCardView({ block, copy }: { block: AnalogyCardBlock; copy: CopyFn }) {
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

export function DiagramView({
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

export function DiagramSources({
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

