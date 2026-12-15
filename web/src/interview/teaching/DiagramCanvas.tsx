import { useId, useLayoutEffect, useRef, useState } from "react";
import { triggerTactile } from "../kit/tactileFeedback";
import type { DiagramBlock } from "./teachingTypes";

const halfHeight = 22;
type Point = { x: number; y: number };
type Link = Point & { d: string; labelWidth: number; rotate?: number };

// Size the graph for its card, which may be in a grid, a sidebar or the zoom dialog.
function layout(block: DiagramBlock, available: number) {
  const count = Math.max(1, block.nodes.length);
  // Parallel or opposing transitions need their own rows. Only a true
  // sequence carries step numbers, so the state graph implies no ordering.
  const pairs = new Set(block.edges.map(([a, b]) => Math.min(a, b) * count + Math.max(a, b)));
  const lanes = block.kind === "sequence" || pairs.size < block.edges.length;
  const tree = !lanes && block.kind === "decision_tree";
  const depth = Math.floor(Math.log2(count));
  const columns = lanes ? count : tree ? 2 ** depth
    : available < 480 ? 1 : Math.min(count, available < 648 ? 2 : 3);
  const stacked = !lanes && !tree && columns === 1;
  // Swimlanes and tree leaves share a coordinate system. Pan those inside the card.
  const width = lanes || tree
    ? Math.max(columns * (lanes && columns === 2 ? 128 : 144), Math.min(available, columns * 232))
    : Math.min(available, stacked ? 404 : columns * 280);
  const step = width / columns;
  const hasBranch = stacked && block.edges.some(([a, b]) => Math.abs(a - b) > 1);
  const gutter = lanes || tree ? 20 : hasBranch ? 80 : 72;
  const nodeWidth = Math.floor(Math.min(stacked ? 248 : 196, step - gutter));
  const points = block.nodes.map((_, i) => {
    if (lanes) return { x: (i + 0.5) * step, y: 38 };
    if (tree) {
      const level = Math.floor(Math.log2(i + 1));
      const cells = 2 ** level;
      return { x: (i + 1.5 - cells) * width / cells, y: 38 + level * 100 };
    }
    const row = Math.floor(i / columns);
    const col = row % 2 ? columns - 1 - i % columns : i % columns;
    return { x: (col + 0.5) * step, y: stacked ? 38 + row * 80 : 60 + row * 132 };
  });
  const height = lanes ? 86 + block.edges.length * 50 : (points[count - 1]?.y || 38) + 38;
  return { points, width, height, nodeWidth, step, stacked, lanes };
}

function connector(graph: ReturnType<typeof layout>, a: Point, b: Point, i: number): Link {
  const { nodeWidth, step, stacked, lanes, width } = graph;
  const half = nodeWidth / 2;
  const x = (a.x + b.x) / 2;
  const y = (a.y + b.y) / 2;
  const dx = Math.sign(b.x - a.x);
  const dy = Math.sign(b.y - a.y);
  if (lanes) {
    const line = 94 + i * 50;
    return {
      d: a === b ? `M ${a.x} ${line} h 36 v 16 h -36` : `M ${a.x} ${line} H ${b.x}`,
      x, y: line - 7, labelWidth: Math.min(step * 1.5, 2 * Math.min(x, width - x) - 12),
    };
  }
  // Attach arrowheads just outside the node, never under its opaque fill.
  if (a === b) {
    const right = a.x + half;
    const side = stacked ? 24 : Math.min(24, (step - nodeWidth) / 2 - 3);
    return {
      d: `M ${right} ${y - 8} h ${side} v 16 H ${right + 2}`,
      x, y: y - 29, labelWidth: nodeWidth,
    };
  }
  if (stacked) {
    const left = x - half;
    if (Math.abs(a.y - b.y) === 80) {
      const lane = left + 36;
      return {
        d: `M ${lane} ${a.y + dy * halfHeight} V ${b.y - dy * 25}`,
        x: x + 20, y: y + 4, labelWidth: nodeWidth - 52,
      };
    }
    // A branch skipping a state runs beside the column, not through another button.
    const side = x + dy * half;
    return {
      d: `M ${side} ${a.y} h ${dy * 15} V ${b.y} H ${side + dy * 3}`,
      x: side + dy * 20, y, rotate: 90 * dy, labelWidth: Math.abs(a.y - b.y) - 24,
    };
  }
  if (!dy) {
    const far = Math.abs(a.x - b.x) > step + 1;
    return {
      d: far ? `M ${a.x} ${y - halfHeight} V ${y - 45} H ${b.x} V ${y - 25}`
        : `M ${a.x + dx * half} ${y} H ${b.x - dx * (half + 3)}`,
      x, y: y - (far ? 45 : 31), labelWidth: step - 16,
    };
  }
  return {
    d: `M ${a.x} ${a.y + dy * halfHeight} C ${a.x} ${y}, ${b.x} ${y}, ${b.x} ${b.y - dy * 25}`,
    x, y: y + (dx ? 6 : -20), labelWidth: Math.min(step - 14, Math.abs(b.x - a.x) || step - 14),
  };
}

// Keep mixed Chinese and Latin labels in the box. The inspector and accessible
// names always carry the full text, including transitions on nodes with notes.
function lines(label: string, width: number, size: number, limit: number) {
  const result: string[] = [];
  let row = "";
  let used = 0;
  const unitsOf = (char: string) => /[il.,:;|!\s]/.test(char) ? 0.36
    : /[a-z0-9_()/=-]/.test(char) ? 0.61 : /[A-LN-VX-Z]/.test(char) ? 0.76 : 1;
  const measure = (word: string) => Array.from(word).reduce((n, c) => n + unitsOf(c), 0);
  const words = label.match(/[A-Za-z0-9_()[\]{}=]+|./gu) ?? [];
  for (const word of words.flatMap(w => measure(w) > width / size ? Array.from(w) : [w])) {
    const units = measure(word);
    if (used + units > width / size && row) {
      if (result.length === limit - 1) {
        const end = Array.from(row.trimEnd());
        while (end.length && measure(end.join("")) + 1 > width / size) end.pop();
        row = end.join("") + "…";
        break;
      }
      result.push(row.trim());
      row = "";
      used = 0;
    }
    row += word;
    used += units;
  }
  return [...result, row.trim()];
}

export function DiagramCanvas({ block, selected, onSelect }: {
  block: DiagramBlock;
  selected: number;
  onSelect: (index: number) => void;
}) {
  const marker = "arr-" + useId().replace(/:/g, "");
  const scroll = useRef<HTMLDivElement>(null);
  const [available, setAvailable] = useState(720);
  useLayoutEffect(() => {
    const box = scroll.current;
    if (!box) return;
    const measure = () => setAvailable(Math.max(196, box.clientWidth - 4));
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  const graph = layout(block, available);
  const { points, width, height, nodeWidth, lanes } = graph;
  const sequence = block.kind === "sequence";
  return (
    <div className="cp-tb-svg-scroll" ref={scroll}>
      <svg className="cp-tb-svg" role="group" aria-label={block.title}
        viewBox={`0 0 ${width} ${height}`} width={width} height={height}>
        <defs>
          <marker id={marker} viewBox="0 0 10 10" refX="9" refY="5"
            markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" className="cp-tb-svg-arrow" />
          </marker>
        </defs>
        {lanes && points.map(({ x }, i) => (
          <line key={i} x1={x} x2={x} y1={60} y2={height - 10} className="cp-tb-svg-lifeline" />
        ))}
        {block.edges.map(([from, to, label], i) => {
          const a = points[from], b = points[to];
          if (!a || !b) return null;
          const edge = connector(graph, a, b, i);
          const active = from === selected || to === selected;
          return (
            <g key={i} className={active ? "cp-tb-edge is-active" : "cp-tb-edge"}>
              <title>{`${block.nodes[from]} → ${block.nodes[to]}: ${label}`}</title>
              <path d={edge.d} markerEnd={`url(#${marker})`} />
              <text x={edge.x} y={edge.y} textAnchor="middle"
                transform={edge.rotate ? `rotate(${edge.rotate} ${edge.x} ${edge.y})` : undefined}>
                {lines(sequence ? `${i + 1}. ${label}` : label, edge.labelWidth, 12, 1)[0]}
              </text>
            </g>
          );
        })}
        {block.nodes.map((node, i) => {
          const { x, y } = points[i];
          const tone = block.node_details?.[i]?.tone ?? "neutral";
          const select = () => { triggerTactile("tick"); onSelect(i); };
          const title = lines(node, nodeWidth - 28, 13, 2);
          return (
            <g key={i} role="button" tabIndex={0} aria-pressed={i === selected} aria-label={node}
              className={`cp-tb-node cp-tb-node-${tone}${i === selected ? " is-selected" : ""}`}
              onClick={select} onKeyDown={event => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  select();
                }
              }}>
              <title>{node}</title>
              <rect x={x - nodeWidth / 2} y={y - halfHeight} width={nodeWidth} height={2 * halfHeight}
                rx={block.kind === "state" ? halfHeight : 9} />
              <text textAnchor="middle">
                {title.map((line, j) => (
                  <tspan key={j} x={x} y={y + 4.5 + (2 * j - title.length + 1) * 8.5}>{line}</tspan>
                ))}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}
