import { useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { triggerTactile } from "../kit/tactileFeedback";
import { computeCausalPath, computeDiagramLayout } from "./diagramLayout";
import type { DiagramBlock, DiagramNodeRole } from "./teachingTypes";

export interface DiagramAskNodePayload {
  title: string;
  nodeIndex: number;
  nodeLabel: string;
  detail?: string;
  codeRef?: {
    repo?: string;
    path: string;
    symbol?: string;
    start_line?: number;
    end_line?: number;
  };
}

function RoleGlyph({ role, x, y }: { role?: DiagramNodeRole; x: number; y: number }) {
  switch (role) {
    case "db":
    case "store":
      return (
        <g transform={`translate(${x}, ${y})`} className="cp-tb-role-glyph" aria-hidden="true">
          <ellipse cx="6" cy="2.5" rx="5" ry="2" />
          <path d="M 1 2.5 V 9.5 C 1 10.6 3.2 11.5 6 11.5 C 8.8 11.5 11 10.6 11 9.5 V 2.5" />
          <path d="M 1 6 C 1 7.1 3.2 8 6 8 C 8.8 8 11 7.1 11 6" />
        </g>
      );
    case "llm":
      return (
        <g transform={`translate(${x}, ${y})`} className="cp-tb-role-glyph" aria-hidden="true">
          <path d="M 6 0.5 L 7.6 4.4 L 11.5 6 L 7.6 7.6 L 6 11.5 L 4.4 7.6 L 0.5 6 L 4.4 4.4 Z" />
        </g>
      );
    case "decision":
      return (
        <g transform={`translate(${x}, ${y})`} className="cp-tb-role-glyph" aria-hidden="true">
          <polygon points="6,1 11,6 6,11 1,6" />
        </g>
      );
    case "cache":
    case "queue":
      return (
        <g transform={`translate(${x}, ${y})`} className="cp-tb-role-glyph" aria-hidden="true">
          <path d="M 3 2 H 9 A 2 2 0 0 1 11 4 V 8 A 2 2 0 0 1 9 10 H 3 A 2 2 0 0 1 1 8 V 4 A 2 2 0 0 1 3 2 Z" />
          <line x1="4.5" y1="2" x2="4.5" y2="10" />
          <line x1="8" y1="2" x2="8" y2="10" />
        </g>
      );
    case "client":
      return (
        <g transform={`translate(${x}, ${y})`} className="cp-tb-role-glyph" aria-hidden="true">
          <circle cx="6" cy="4" r="2.5" />
          <path d="M 1.5 11 C 2 8.4 3.8 7.5 6 7.5 C 8.2 7.5 10 8.4 10.5 11" />
        </g>
      );
    default:
      if (!role) return null;
      return (
        <g transform={`translate(${x}, ${y})`} className="cp-tb-role-glyph" aria-hidden="true">
          <path d="M 3.7 1.5 H 8.3 A 2.2 2.2 0 0 1 10.5 3.7 V 8.3 A 2.2 2.2 0 0 1 8.3 10.5 H 3.7 A 2.2 2.2 0 0 1 1.5 8.3 V 3.7 A 2.2 2.2 0 0 1 3.7 1.5 Z" />
          <circle cx="6" cy="6" r="1.5" />
        </g>
      );
  }
}

export function DiagramCanvas({
  block,
  selected,
  onSelect,
  onAskNode,
  english = false,
}: {
  block: DiagramBlock;
  selected: number;
  onSelect: (index: number) => void;
  onAskNode?: (payload: DiagramAskNodePayload) => void;
  english?: boolean;
}) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const markerId = "arr-" + useId().replace(/:/g, "");
  const activeMarkerId = markerId + "-active";
  const scrollRef = useRef<HTMLDivElement>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);

  const [available, setAvailable] = useState(680);
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
  const [zoom, setZoom] = useState(1);
  const [playbackStep, setPlaybackStep] = useState<number | null>(null);
  const [fullscreen, setFullscreen] = useState(false);

  useLayoutEffect(() => {
    const box = scrollRef.current;
    if (!box) return;
    const measure = () => setAvailable(Math.max(260, box.clientWidth - 8));
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  const layout = useMemo(() => computeDiagramLayout(block, fullscreen ? 1040 : available), [block, available, fullscreen]);

  const totalSteps = Math.max(1, layout.stepOrder.length);
  const focusIdx = playbackStep !== null ? (layout.stepOrder[playbackStep] ?? selected) : (hoveredIdx ?? selected);
  const causal = useMemo(() => computeCausalPath(block.edges, focusIdx), [block.edges, focusIdx]);
  const hasFocus = focusIdx >= 0 && block.edges.length > 0;

  const activeNodeDetail = block.node_details?.[focusIdx];
  const activeNodeLabel = block.nodes[focusIdx] ?? block.nodes[0] ?? "";

  const stepPlayback = () => {
    triggerTactile("tick");
    setPlaybackStep((prev) => {
      const next = prev === null ? 0 : (prev + 1) % totalSteps;
      const targetNode = layout.stepOrder[next] ?? 0;
      onSelect(targetNode);
      return next;
    });
  };

  const openFullscreen = () => {
    setFullscreen(true);
    dialogRef.current?.showModal?.();
  };

  const closeFullscreen = () => {
    setFullscreen(false);
    dialogRef.current?.close?.();
  };

  const renderSvg = (scaleFactor: number) => {
    const scaledW = Math.round(layout.width * scaleFactor);
    const scaledH = Math.round(layout.height * scaleFactor);
    return (
      <svg
        className="cp-tb-svg"
        role="group"
        aria-label={block.title}
        viewBox={`0 0 ${layout.width} ${layout.height}`}
        width={scaledW}
        height={scaledH}
      >
        <defs>
          <marker
            id={markerId}
            viewBox="0 0 10 10"
            refX="8.5"
            refY="5"
            markerWidth="6.5"
            markerHeight="6.5"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 9 5 L 0 9 z" className="cp-tb-svg-arrow" />
          </marker>
          <marker
            id={activeMarkerId}
            viewBox="0 0 10 10"
            refX="8.5"
            refY="5"
            markerWidth="7"
            markerHeight="7"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 9 5 L 0 9 z" className="cp-tb-svg-arrow is-active" />
          </marker>
        </defs>

        {/* Subgraph Clusters */}
        {layout.clusters.map((cl) => (
          <g key={cl.id} className={`cp-tb-cluster cp-tb-cluster-${cl.tone}`}>
            <rect x={cl.x} y={cl.y} width={cl.width} height={cl.height} rx={12} />
            <text x={cl.x + 12} y={cl.y + 18} className="cp-tb-cluster-label">
              {cl.label}
            </text>
          </g>
        ))}

        {/* Sequence lifelines */}
        {layout.lifelines.map((lf, i) => (
          <line key={i} x1={lf.x} x2={lf.x} y1={lf.y1} y2={lf.y2} className="cp-tb-svg-lifeline" />
        ))}

        {/* Edges with causal path tracing + opaque pill labels */}
        {layout.edges.map((edge) => {
          const onPath = causal.edges.has(edge.index);
          const isDirectFromFocus = playbackStep !== null && edge.from === focusIdx;
          const cls = `cp-tb-edge${onPath ? " is-active" : hasFocus ? " is-dimmed" : ""}${isDirectFromFocus ? " is-flow-pulse" : ""}`;
          return (
            <g key={edge.index} className={cls}>
              <title>{`${block.nodes[edge.from]} → ${block.nodes[edge.to]}${edge.label ? `: ${edge.label}` : ""}`}</title>
              <path
                d={edge.path}
                markerEnd={`url(#${onPath ? activeMarkerId : markerId})`}
                className="cp-tb-edge-line"
              />
              {edge.label ? (
                <g className="cp-tb-pill-badge">
                  <rect
                    x={edge.labelX - edge.pillWidth / 2}
                    y={edge.labelY - 10}
                    width={edge.pillWidth}
                    height={20}
                    rx={10}
                  />
                  <text x={edge.labelX} y={edge.labelY + 3.5} textAnchor="middle">
                    {edge.label}
                  </text>
                </g>
              ) : null}
            </g>
          );
        })}

        {/* Semantic Nodes */}
        {layout.nodes.map((node) => {
          const detail = block.node_details?.[node.index];
          const tone = detail?.tone ?? "neutral";
          const isSelected = node.index === focusIdx;
          const onPath = causal.nodes.has(node.index);
          const dimmed = hasFocus && !onPath;
          const rx = block.kind === "state" ? node.height / 2 : 10;
          const left = node.x - node.width / 2;
          const top = node.y - node.height / 2;
          const hasSub = Boolean(node.subtitle || node.metric);
          const titleBaseY = hasSub ? top + 20 : node.y + 4;

          const handleSelect = () => {
            triggerTactile("tick");
            setPlaybackStep(null);
            onSelect(node.index);
          };

          return (
            <g
              key={node.index}
              role="button"
              tabIndex={0}
              aria-pressed={isSelected}
              aria-label={block.nodes[node.index]}
              className={`cp-tb-node cp-tb-node-${tone}${isSelected ? " is-selected" : ""}${onPath && !isSelected ? " is-on-path" : ""}${dimmed ? " is-dimmed" : ""}`}
              onClick={handleSelect}
              onMouseEnter={() => setHoveredIdx(node.index)}
              onMouseLeave={() => setHoveredIdx(null)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  handleSelect();
                }
              }}
            >
              <title>{block.nodes[node.index]}</title>
              <rect x={left} y={top} width={node.width} height={node.height} rx={rx} />
              <RoleGlyph role={detail?.role} x={left + 10} y={top + 11} />
              <text className="cp-tb-node-title" textAnchor={detail?.role ? "start" : "middle"}>
                {node.titleLines.map((line, j) => (
                  <tspan
                    key={j}
                    x={detail?.role ? left + 27 : node.x}
                    y={titleBaseY + j * 15 - (node.titleLines.length > 1 && !hasSub ? 7 : 0)}
                  >
                    {line}
                  </tspan>
                ))}
              </text>
              {node.subtitle ? (
                <text x={left + 12} y={top + node.height - 10} className="cp-tb-node-sub">
                  {node.subtitle.slice(0, 24)}
                </text>
              ) : null}
              {node.metric ? (
                <text
                  x={left + node.width - 10}
                  y={top + node.height - 10}
                  textAnchor="end"
                  className="cp-tb-node-metric"
                >
                  {node.metric}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>
    );
  };

  return (
    <div className="cp-tb-dagre-shell" data-testid="sota-diagram-canvas">
      <div className="cp-tb-dagre-toolbar">
        <div className="cp-tb-dagre-meta">
          <span className="cp-tb-dagre-tag">
            {layout.isSequence
              ? copy("时序交互", "Sequence")
              : `${copy("分层拓扑", "DAG Topology")} · ${layout.direction}`}
          </span>
          {playbackStep !== null ? (
            <span className="cp-tb-dagre-step-pill cp-tabular">
              {copy(`步进 ${playbackStep + 1}/${totalSteps}`, `Step ${playbackStep + 1}/${totalSteps}`)}
            </span>
          ) : null}
        </div>
        <div className="cp-tb-dagre-actions">
          <button
            type="button"
            className="cp-tb-dagre-btn is-primary"
            data-testid="diagram-step-btn"
            onClick={stepPlayback}
          >
            {playbackStep === null
              ? copy("▶ 逐步推演", "▶ Step through")
              : copy(`下一步 (${playbackStep + 1}/${totalSteps})`, `Next (${playbackStep + 1}/${totalSteps})`)}
          </button>
          {playbackStep !== null ? (
            <button
              type="button"
              className="cp-tb-dagre-btn"
              onClick={() => setPlaybackStep(null)}
            >
              {copy("重置", "Reset")}
            </button>
          ) : null}
          <div className="cp-tb-dagre-zoom" role="group" aria-label={copy("缩放控制", "Zoom controls")}>
            <button
              type="button"
              className="cp-tb-dagre-btn"
              onClick={() => setZoom((z) => Math.max(0.65, Number((z - 0.15).toFixed(2))))}
              aria-label={copy("缩小", "Zoom out")}
            >
              −
            </button>
            <button
              type="button"
              className="cp-tb-dagre-btn cp-tabular"
              onClick={() => setZoom(1)}
              title={copy("重置缩放", "Reset zoom")}
            >
              {Math.round(zoom * 100)}%
            </button>
            <button
              type="button"
              className="cp-tb-dagre-btn"
              onClick={() => setZoom((z) => Math.min(1.6, Number((z + 0.15).toFixed(2))))}
              aria-label={copy("放大", "Zoom in")}
            >
              +
            </button>
          </div>
          <button
            type="button"
            className="cp-tb-dagre-btn"
            data-testid="diagram-fullscreen-btn"
            onClick={openFullscreen}
          >
            {copy("全屏", "Expand")}
          </button>
        </div>
      </div>

      <div className="cp-tb-svg-scroll" ref={scrollRef}>
        {renderSvg(zoom)}
      </div>

      {onAskNode && activeNodeLabel ? (
        <div className="cp-tb-dagre-ask-bar">
          <span className="cp-tb-dagre-ask-hint">
            {activeNodeDetail?.detail || activeNodeDetail?.subtitle || activeNodeLabel}
          </span>
          <button
            type="button"
            className="cp-tb-dagre-ask-btn"
            data-testid="diagram-ask-node-btn"
            onClick={() =>
              onAskNode({
                title: block.title,
                nodeIndex: focusIdx,
                nodeLabel: activeNodeLabel,
                detail: activeNodeDetail?.detail,
                codeRef: activeNodeDetail?.code_ref,
              })
            }
          >
            {copy("问 AI 这节点 →", "Ask AI about node →")}
          </button>
        </div>
      ) : null}

      <dialog ref={dialogRef} className="cp-tb-dagre-dialog" onCancel={closeFullscreen}>
        <div className="cp-tb-dagre-dialog-head">
          <strong>{block.title}</strong>
          <button type="button" className="cp-tb-dagre-btn" onClick={closeFullscreen}>
            {copy("关闭", "Close")}
          </button>
        </div>
        <div className="cp-tb-dagre-dialog-body">{fullscreen ? renderSvg(1.15) : null}</div>
      </dialog>
    </div>
  );
}
