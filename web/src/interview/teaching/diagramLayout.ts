import dagre from "@dagrejs/dagre";
import type { DiagramBlock, PaletteTone } from "./teachingTypes";
import { measureVisualCharUnits } from "./viewportMath";

interface LayoutNode {
  index: number;
  x: number;
  y: number;
  width: number;
  height: number;
  titleLines: string[];
  subtitle?: string;
  metric?: string;
}

interface LayoutEdge {
  index: number;
  from: number;
  to: number;
  label: string;
  path: string;
  labelX: number;
  labelY: number;
  pillWidth: number;
}

interface LayoutCluster {
  id: string;
  label: string;
  x: number;
  y: number;
  width: number;
  height: number;
  tone: PaletteTone;
}

export interface DiagramLayoutResult {
  width: number;
  height: number;
  direction: "LR" | "TB";
  isSequence: boolean;
  nodes: LayoutNode[];
  edges: LayoutEdge[];
  clusters: LayoutCluster[];
  lifelines: Array<{ x: number; y1: number; y2: number }>;
  stepOrder: number[];
}

export interface CausalPathSet {
  nodes: Set<number>;
  edges: Set<number>;
}

function measureTextUnits(s: string): number {
  return Array.from(s).reduce((sum, c) => sum + measureVisualCharUnits(c), 0);
}

function wrapLabel(label: string, maxPx: number, fontSize: number, maxLines: number): string[] {
  const clean = String(label || "").trim();
  if (!clean) return [""];
  const budget = Math.max(4, maxPx / fontSize);
  const words = clean.match(/[A-Za-z0-9_()[\]{}=./-]+|./gu) ?? [clean];
  const out: string[] = [];
  let row = "";
  let used = 0;

  for (const token of words.flatMap((w) => (measureTextUnits(w) > budget ? Array.from(w) : [w]))) {
    const u = measureTextUnits(token);
    if (used + u > budget && row) {
      if (out.length === maxLines - 1) {
        const chars = Array.from(row.trimEnd());
        while (chars.length > 1 && measureTextUnits(chars.join("")) + 1.1 > budget) chars.pop();
        row = `${chars.join("")}…`;
        break;
      }
      out.push(row.trim());
      row = "";
      used = 0;
    }
    row += token;
    used += u;
  }
  if (row.trim()) out.push(row.trim());
  return out.length > 0 ? out : [clean];
}

function estimatePillWidth(label: string): number {
  return Math.max(38, Math.min(184, Math.round(measureTextUnits(label) * 10.5 + 18)));
}

function buildSmoothEdgePath(points: Array<{ x: number; y: number }>): string {
  if (points.length === 0) return "";
  if (points.length === 1) return `M ${points[0].x} ${points[0].y}`;
  if (points.length === 2) {
    const [a, b] = points;
    const mx = (a.x + b.x) / 2;
    const my = (a.y + b.y) / 2;
    if (Math.abs(a.x - b.x) >= Math.abs(a.y - b.y)) {
      return `M ${a.x.toFixed(1)} ${a.y.toFixed(1)} C ${mx.toFixed(1)} ${a.y.toFixed(1)}, ${mx.toFixed(1)} ${b.y.toFixed(1)}, ${b.x.toFixed(1)} ${b.y.toFixed(1)}`;
    }
    return `M ${a.x.toFixed(1)} ${a.y.toFixed(1)} C ${a.x.toFixed(1)} ${my.toFixed(1)}, ${b.x.toFixed(1)} ${my.toFixed(1)}, ${b.x.toFixed(1)} ${b.y.toFixed(1)}`;
  }
  let d = `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`;
  for (let i = 1; i < points.length - 1; i++) {
    const curr = points[i];
    const next = points[i + 1];
    const midX = (curr.x + next.x) / 2;
    const midY = (curr.y + next.y) / 2;
    d += ` Q ${curr.x.toFixed(1)} ${curr.y.toFixed(1)}, ${midX.toFixed(1)} ${midY.toFixed(1)}`;
  }
  const last = points[points.length - 1];
  d += ` L ${last.x.toFixed(1)} ${last.y.toFixed(1)}`;
  return d;
}

function computeTopologicalOrder(nodeCount: number, edges: [number, number, string][]): number[] {
  const indeg = new Array<number>(nodeCount).fill(0);
  const adj: number[][] = Array.from({ length: nodeCount }, () => []);
  for (const [u, v] of edges) {
    if (u >= 0 && u < nodeCount && v >= 0 && v < nodeCount && u !== v) {
      adj[u].push(v);
      indeg[v] += 1;
    }
  }
  const queue: number[] = [];
  for (let i = 0; i < nodeCount; i++) {
    if (indeg[i] === 0) queue.push(i);
  }
  const order: number[] = [];
  while (queue.length > 0) {
    const cur = queue.shift()!;
    order.push(cur);
    for (const nxt of adj[cur]) {
      indeg[nxt] -= 1;
      if (indeg[nxt] === 0) queue.push(nxt);
    }
  }
  for (let i = 0; i < nodeCount; i++) {
    if (!order.includes(i)) order.push(i);
  }
  return order;
}

export function computeCausalPath(edges: [number, number, string][], focusIdx: number | null): CausalPathSet {
  const nodes = new Set<number>();
  const edgeSet = new Set<number>();
  if (focusIdx === null || focusIdx < 0) return { nodes, edges: edgeSet };
  nodes.add(focusIdx);

  // Forward reachability (downstream)
  const fwd = [focusIdx];
  const seenFwd = new Set<number>([focusIdx]);
  while (fwd.length > 0) {
    const cur = fwd.shift()!;
    edges.forEach(([u, v], idx) => {
      if (u === cur) {
        edgeSet.add(idx);
        nodes.add(v);
        if (!seenFwd.has(v)) {
          seenFwd.add(v);
          fwd.push(v);
        }
      }
    });
  }

  // Backward reachability (upstream)
  const bwd = [focusIdx];
  const seenBwd = new Set<number>([focusIdx]);
  while (bwd.length > 0) {
    const cur = bwd.shift()!;
    edges.forEach(([u, v], idx) => {
      if (v === cur) {
        edgeSet.add(idx);
        nodes.add(u);
        if (!seenBwd.has(u)) {
          seenBwd.add(u);
          bwd.push(u);
        }
      }
    });
  }

  return { nodes, edges: edgeSet };
}

function layoutSequence(block: DiagramBlock, available: number): DiagramLayoutResult {
  const count = Math.max(1, block.nodes.length);
  const colStep = Math.max(156, Math.min(220, Math.floor(Math.max(available, count * 156) / count)));
  const padX = 24;
  const width = Math.max(available, padX * 2 + colStep * count);
  const nodeW = Math.min(176, colStep - 24);
  const nodeH = 54;
  const headerY = 48;
  const rowStart = 112;
  const rowGap = 54;
  const height = Math.max(200, rowStart + block.edges.length * rowGap + 36);

  const nodes: LayoutNode[] = block.nodes.map((label, i) => {
    const detail = block.node_details?.[i];
    return {
      index: i,
      x: padX + (i + 0.5) * colStep,
      y: headerY,
      width: nodeW,
      height: nodeH,
      titleLines: wrapLabel(label, nodeW - 24, 12.5, 2),
      subtitle: detail?.subtitle,
      metric: detail?.metric,
    };
  });

  const lifelines = nodes.map((n) => ({
    x: n.x,
    y1: headerY + nodeH / 2 + 4,
    y2: height - 18,
  }));

  const edges: LayoutEdge[] = block.edges.map(([from, to, rawLabel], i) => {
    const a = nodes[from] ?? nodes[0];
    const b = nodes[to] ?? nodes[0];
    const y = rowStart + i * rowGap;
    const cleanLabel = String(rawLabel || "").trim();
    const text = cleanLabel ? `${i + 1}. ${cleanLabel}` : `${i + 1}`;
    const isSelf = from === to;
    const path = isSelf
      ? `M ${a.x} ${y - 8} H ${a.x + 42} V ${y + 12} H ${a.x + 4}`
      : `M ${a.x} ${y} H ${b.x + (b.x > a.x ? -4 : 4)}`;
    const labelX = isSelf ? a.x + 56 : (a.x + b.x) / 2;
    const labelY = isSelf ? y + 2 : y - 14;
    return {
      index: i,
      from,
      to,
      label: text,
      path,
      labelX,
      labelY,
      pillWidth: estimatePillWidth(text),
    };
  });

  return {
    width,
    height,
    direction: "LR",
    isSequence: true,
    nodes,
    edges,
    clusters: [],
    lifelines,
    stepOrder: nodes.map((n) => n.index),
  };
}

function layoutNarrowStack(block: DiagramBlock, available: number): DiagramLayoutResult {
  const baseWidth = Math.max(240, Math.min(available, 360));
  const nodeH = 36;
  const pitch = 58;
  const topY = 24;

  const pairCounts = new Map<string, number>();
  for (const [u, v] of block.edges) {
    const key = `${Math.min(u, v)}:${Math.max(u, v)}`;
    pairCounts.set(key, (pairCounts.get(key) ?? 0) + 1);
  }

  // Reserve a clean right lane whenever skip/multi/self edges carry labels so pills never overlap nodes.
  let maxRightPillW = 0;
  for (const [from, to, rawLabel] of block.edges) {
    const clean = String(rawLabel || "").trim();
    if (!clean) continue;
    const key = `${Math.min(from, to)}:${Math.max(from, to)}`;
    const isRightLane = from === to || Math.abs(to - from) !== 1 || (pairCounts.get(key) ?? 1) > 1;
    if (isRightLane) {
      maxRightPillW = Math.max(maxRightPillW, estimatePillWidth(clean));
    }
  }

  const rightLaneReserve = maxRightPillW > 0 ? Math.min(126, maxRightPillW + 24) : 44;
  const padLeft = 10;
  const nodeW = Math.max(114, Math.min(168, baseWidth - rightLaneReserve - padLeft - 10));
  const cx = Math.round(padLeft + nodeW / 2);
  const rightEdge = cx + nodeW / 2;

  const nodes: LayoutNode[] = block.nodes.map((label, i) => {
    const det = block.node_details?.[i];
    return {
      index: i,
      x: cx,
      y: topY + i * pitch,
      width: nodeW,
      height: nodeH,
      titleLines: wrapLabel(label, nodeW - 22, 11.5, 1),
      subtitle: det?.subtitle,
      metric: det?.metric,
    };
  });

  const pairSeen = new Map<string, number>();
  const edges: LayoutEdge[] = [];
  const rightLaneEdgeIndices: number[] = [];
  let skipCounter = 0;

  block.edges.forEach(([from, to, rawLabel], i) => {
    const a = nodes[from];
    const b = nodes[to];
    if (!a || !b) return;
    const cleanLabel = String(rawLabel || "").trim();
    const pillWidth = cleanLabel ? estimatePillWidth(cleanLabel) : 0;
    const key = `${Math.min(from, to)}:${Math.max(from, to)}`;
    const total = pairCounts.get(key) ?? 1;
    const slot = pairSeen.get(key) ?? 0;
    pairSeen.set(key, slot + 1);

    if (from === to) {
      const loopW = 28 + slot * 14;
      const path = `M ${rightEdge} ${a.y - 8} C ${rightEdge + loopW} ${a.y - 20}, ${rightEdge + loopW} ${a.y + 20}, ${rightEdge} ${a.y + 8}`;
      const edgeIdx = edges.length;
      edges.push({
        index: i,
        from,
        to,
        label: cleanLabel,
        path,
        labelX: rightEdge + 12 + pillWidth / 2,
        labelY: a.y,
        pillWidth,
      });
      if (cleanLabel) rightLaneEdgeIndices.push(edgeIdx);
      return;
    }

    const forward = to > from;
    const isAdjacent = Math.abs(to - from) === 1;
    if (isAdjacent && total === 1) {
      const y1 = forward ? a.y + a.height / 2 : a.y - a.height / 2;
      const y2 = forward ? b.y - b.height / 2 : b.y + b.height / 2;
      const midY = (y1 + y2) / 2;
      // Keep single adjacent-edge pill within node column so it never clips < 0 or enters the right lane.
      const maxAdjPillW = Math.max(44, nodeW + 4);
      const adjLabel = cleanLabel
        ? wrapLabel(cleanLabel, maxAdjPillW - 16, 10.5, 1)[0]
        : "";
      const adjPillW = adjLabel ? Math.min(maxAdjPillW, estimatePillWidth(adjLabel)) : 0;
      const adjLabelX = adjPillW > 0 ? Math.max(adjPillW / 2 + 4, Math.min(rightEdge + 4 - adjPillW / 2, a.x)) : a.x;
      edges.push({
        index: i,
        from,
        to,
        label: adjLabel,
        path: `M ${a.x} ${y1} L ${b.x} ${y2}`,
        labelX: adjLabelX,
        labelY: midY,
        pillWidth: adjPillW,
      });
      return;
    }

    // Dedicated right-side curve lane + pill strictly to the right of `rightEdge + 10` (0 node overlap)
    const laneIdx = isAdjacent ? slot : skipCounter++;
    const curveReach = 20 + Math.min(laneIdx, 4) * 9;
    const ctrlX = rightEdge + curveReach;
    const y1 = a.y + (slot - (total - 1) / 2) * 6;
    const y2 = b.y + (slot - (total - 1) / 2) * 6;
    const idealLabelY = (y1 + y2) / 2;
    const path = `M ${rightEdge} ${y1.toFixed(1)} Q ${ctrlX.toFixed(1)} ${idealLabelY.toFixed(1)}, ${rightEdge} ${y2.toFixed(1)}`;
    const edgeIdx = edges.length;
    edges.push({
      index: i,
      from,
      to,
      label: cleanLabel,
      path,
      labelX: rightEdge + 10 + pillWidth / 2,
      labelY: idealLabelY,
      pillWidth,
    });
    if (cleanLabel) rightLaneEdgeIndices.push(edgeIdx);
  });

  // Deterministic vertical de-collision for right-lane edge pills (pill height=20 + 4px gap)
  let height = Math.max(150, topY + (nodes.length - 1) * pitch + nodeH / 2 + 22);
  if (rightLaneEdgeIndices.length > 1) {
    const sorted = [...rightLaneEdgeIndices].sort((a, b) => edges[a].labelY - edges[b].labelY);
    const minGap = 24;
    let cursorY = 14;
    for (const idx of sorted) {
      const y = Math.max(cursorY, edges[idx].labelY);
      edges[idx].labelY = y;
      cursorY = y + minGap;
    }
    const lastIdx = sorted[sorted.length - 1];
    const maxBottom = edges[lastIdx].labelY + 14;
    if (maxBottom > height) {
      // Shift upward if there is spare room at the top before expanding height
      const overflow = maxBottom - height;
      const topRoom = Math.max(0, edges[sorted[0]].labelY - 14);
      const shift = Math.min(overflow, topRoom);
      if (shift > 0) {
        for (const idx of sorted) edges[idx].labelY -= shift;
      }
      height = Math.max(height, Math.ceil(edges[lastIdx].labelY + 14));
    }
  }

  let maxRightX = baseWidth;
  for (const e of edges) {
    if (e.pillWidth > 0) {
      maxRightX = Math.max(maxRightX, Math.ceil(e.labelX + e.pillWidth / 2 + 8));
    }
  }
  const width = Math.max(baseWidth, maxRightX);

  return {
    width,
    height,
    direction: "TB",
    isSequence: false,
    nodes,
    edges,
    clusters: [],
    lifelines: [],
    stepOrder: computeTopologicalOrder(block.nodes.length, block.edges),
  };
}

export function computeDiagramLayout(block: DiagramBlock, available: number): DiagramLayoutResult {
  if (block.kind === "sequence") {
    return layoutSequence(block, available);
  }
  if (available <= 360 && !block.direction && !(block.clusters && block.clusters.length > 0)) {
    return layoutNarrowStack(block, available);
  }

  const direction: "LR" | "TB" =
    block.direction ??
    (block.kind === "decision_tree" ? "TB" : available < 520 && block.nodes.length > 3 ? "TB" : "LR");

  const g = new dagre.graphlib.Graph({ compound: true, multigraph: true });
  g.setGraph({
    rankdir: direction,
    nodesep: block.kind === "decision_tree" ? 54 : direction === "LR" ? 36 : 40,
    ranksep: direction === "LR" ? 76 : 60,
    edgesep: 24,
    marginx: 28,
    marginy: 28,
  });
  g.setDefaultEdgeLabel(() => ({}));

  const clusterMembership = new Map<number, string>();
  const clusterMeta = new Map<string, { label: string; tone: PaletteTone }>();
  for (const cl of block.clusters ?? []) {
    const cid = `cluster_${cl.id}`;
    g.setNode(cid, {
      label: cl.label,
      clusterLabelPos: "top",
      paddingTop: 30,
      paddingBottom: 16,
      paddingLeft: 16,
      paddingRight: 16,
    });
    clusterMeta.set(cid, { label: cl.label, tone: cl.tone ?? "accent" });
    for (const idx of cl.node_indices ?? []) {
      if (idx >= 0 && idx < block.nodes.length && !clusterMembership.has(idx)) {
        clusterMembership.set(idx, cid);
      }
    }
  }

  const preparedMeta = block.nodes.map((raw, i) => {
    const det = block.node_details?.[i];
    const hasSub = Boolean(det?.subtitle || det?.metric);
    const titleWidth = Math.round(measureTextUnits(raw) * 12.5 + (det?.role ? 44 : 32));
    const subUnits = det?.subtitle ? measureTextUnits(det.subtitle) : 0;
    const metricUnits = det?.metric ? measureTextUnits(det.metric) : 0;
    const subMetricWidth =
      det?.subtitle && det?.metric
        ? Math.round(subUnits * 11 + metricUnits * 11.5 + 48)
        : det?.subtitle
          ? Math.round(subUnits * 11 + 28)
          : det?.metric
            ? Math.round(metricUnits * 11.5 + 28)
            : 0;
    const width = Math.max(146, Math.min(264, Math.max(titleWidth, subMetricWidth)));
    const titleLines = wrapLabel(raw, width - (det?.role ? 38 : 28), 12.5, 2);
    const height = Math.max(54, titleLines.length * 17 + (hasSub ? 28 : 22));
    return { width, height, titleLines, subtitle: det?.subtitle, metric: det?.metric };
  });

  preparedMeta.forEach((meta, i) => {
    const id = `n_${i}`;
    g.setNode(id, { width: meta.width, height: meta.height });
    const parentCluster = clusterMembership.get(i);
    if (parentCluster) {
      g.setParent(id, parentCluster);
    }
  });

  block.edges.forEach(([from, to, label], i) => {
    if (from < 0 || from >= block.nodes.length || to < 0 || to >= block.nodes.length || from === to) return;
    const cleanLabel = String(label || "").trim();
    g.setEdge(
      `n_${from}`,
      `n_${to}`,
      {
        label: cleanLabel,
        width: cleanLabel ? estimatePillWidth(cleanLabel) : 12,
        height: cleanLabel ? 22 : 8,
        labelpos: "c",
      },
      `e_${i}`,
    );
  });

  dagre.layout(g);

  const graphDims = g.graph();
  const rawW = Number(graphDims?.width ?? 640);
  const rawH = Number(graphDims?.height ?? 240);
  const minWidth = block.kind === "decision_tree" && block.nodes.length >= 7 ? 1160 : 240;
  const width = Math.max(minWidth, Math.ceil(rawW + 24));
  const height = Math.max(180, Math.ceil(rawH + 24));

  const nodes: LayoutNode[] = preparedMeta.map((meta, i) => {
    const pos = g.node(`n_${i}`);
    return {
      index: i,
      x: pos ? pos.x : 80 + i * 160,
      y: pos ? pos.y : 80,
      width: meta.width,
      height: meta.height,
      titleLines: meta.titleLines,
      subtitle: meta.subtitle,
      metric: meta.metric,
    };
  });

  const clusters: LayoutCluster[] = [];
  for (const [cid, meta] of clusterMeta.entries()) {
    const pos = g.node(cid);
    if (!pos || !pos.width || !pos.height) continue;
    clusters.push({
      id: cid,
      label: meta.label,
      x: pos.x - pos.width / 2,
      y: pos.y - pos.height / 2,
      width: pos.width,
      height: pos.height,
      tone: meta.tone,
    });
  }

  const pairCounts = new Map<string, number>();
  const pairSeen = new Map<string, number>();
  for (const [u, v] of block.edges) {
    const key = `${Math.min(u, v)}:${Math.max(u, v)}`;
    pairCounts.set(key, (pairCounts.get(key) ?? 0) + 1);
  }

  const edges: LayoutEdge[] = [];
  block.edges.forEach(([from, to, label], i) => {
    const cleanLabel = String(label || "").trim();
    const a = nodes[from];
    const b = nodes[to];
    if (!a || !b) return;
    const key = `${Math.min(from, to)}:${Math.max(from, to)}`;
    const total = pairCounts.get(key) ?? 1;
    const slot = pairSeen.get(key) ?? 0;
    pairSeen.set(key, slot + 1);

    if (from === to) {
      const rx = a.x + a.width / 2;
      const loopW = 36 + slot * 16;
      edges.push({
        index: i,
        from,
        to,
        label: cleanLabel,
        path: `M ${rx} ${a.y - 12} C ${rx + loopW} ${a.y - 26}, ${rx + loopW} ${a.y + 26}, ${rx} ${a.y + 12}`,
        labelX: rx + loopW + 12,
        labelY: a.y,
        pillWidth: cleanLabel ? estimatePillWidth(cleanLabel) : 0,
      });
      return;
    }

    // Separate parallel or reverse edges cleanly along perpendicular normal
    if (total > 1) {
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const len = Math.max(1, Math.hypot(dx, dy));
      const nx = -dy / len;
      const ny = dx / len;
      const offset = (slot - (total - 1) / 2) * 34;
      const x1 = a.x + (dx / len) * (a.width * 0.45);
      const y1 = a.y + (dy / len) * (a.height * 0.45);
      const x2 = b.x - (dx / len) * (b.width * 0.45);
      const y2 = b.y - (dy / len) * (b.height * 0.45);
      const cx = (x1 + x2) / 2 + nx * offset;
      const cy = (y1 + y2) / 2 + ny * offset;
      const labelX = (x1 + 2 * cx + x2) / 4;
      const labelY = (y1 + 2 * cy + y2) / 4;
      edges.push({
        index: i,
        from,
        to,
        label: cleanLabel,
        path: `M ${x1.toFixed(1)} ${y1.toFixed(1)} Q ${cx.toFixed(1)} ${cy.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`,
        labelX,
        labelY,
        pillWidth: cleanLabel ? estimatePillWidth(cleanLabel) : 0,
      });
      return;
    }

    const eData = g.edge({ v: `n_${from}`, w: `n_${to}`, name: `e_${i}` });
    if (!eData || !Array.isArray(eData.points) || eData.points.length === 0) return;
    const pts = eData.points;
    const mid = pts[Math.floor(pts.length / 2)];
    const labelX = typeof eData.x === "number" ? eData.x : mid.x;
    const labelY = typeof eData.y === "number" ? eData.y : mid.y;
    edges.push({
      index: i,
      from,
      to,
      label: cleanLabel,
      path: buildSmoothEdgePath(pts),
      labelX,
      labelY,
      pillWidth: cleanLabel ? estimatePillWidth(cleanLabel) : 0,
    });
  });

  let finalW = width;
  let finalH = height;
  for (const edge of edges) {
    if (edge.pillWidth > 0) {
      edge.labelX = Math.max(edge.pillWidth / 2 + 8, edge.labelX);
      edge.labelY = Math.max(16, edge.labelY);
      finalW = Math.max(finalW, Math.ceil(edge.labelX + edge.pillWidth / 2 + 14));
      finalH = Math.max(finalH, Math.ceil(edge.labelY + 20));
    }
  }
  for (const n of nodes) {
    finalW = Math.max(finalW, Math.ceil(n.x + n.width / 2 + 18));
    finalH = Math.max(finalH, Math.ceil(n.y + n.height / 2 + 18));
  }

  return {
    width: finalW,
    height: finalH,
    direction,
    isSequence: false,
    nodes,
    edges,
    clusters,
    lifelines: [],
    stepOrder: computeTopologicalOrder(block.nodes.length, block.edges),
  };
}
