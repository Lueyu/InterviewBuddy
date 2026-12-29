import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { act, create } from "react-test-renderer";
import { computeDiagramLayout } from "../src/interview/teaching/diagramLayout.ts";
import { DiagramCanvas } from "../src/interview/teaching/DiagramCanvas.tsx";
import { TeachingBlockBody } from "../src/interview/teaching/TeachingRenderers.tsx";

const h = React.createElement;

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join("");
  return collectText(node.children);
}

test("diagram unlabeled edges: DiagramView inspector omits empty parentheses () and DiagramCanvas skips empty pills", () => {
  const block = {
    id: "diag-unlabeled-1",
    type: "diagram",
    tool: "render_diagram",
    layout: "wide",
    kind: "flow",
    basis: "teaching",
    title: "Hybrid RAG 检索链路",
    summary: "展示倒排索引与向量索引并行召回",
    nodes: ["用户提问", "查询改写", "分发器", "BM25 倒排"],
    edges: [
      [0, 1, ""],
      [1, 2, "   "],
      [2, 3, "关键词"],
    ],
    sources: [],
  };

  let renderer;
  let canvasRenderer;
  try {
    act(() => {
      renderer = create(
        h(TeachingBlockBody, {
          block,
          sources: [],
        }),
      );
    });

    const inspectorNodes = renderer.root.findAll(
      (n) => typeof n.props?.className === "string" && n.props.className.includes("cp-tb-inspector"),
    );
    assert.ok(inspectorNodes.length >= 1, "expected .cp-tb-inspector to render");
    const inspectorText = collectText(inspectorNodes[0]);
    assert.ok(inspectorText.includes("用户提问 → 查询改写"), `got: ${inspectorText}`);
    assert.ok(!inspectorText.includes("()"), `inspector must not render empty parens: ${inspectorText}`);

    act(() => {
      canvasRenderer = create(
        h(DiagramCanvas, {
          block,
          selected: 0,
          onSelect: () => {},
          english: false,
        }),
      );
    });
    const pillTexts = canvasRenderer.root
      .findAll((n) => n.type === "g" && typeof n.props?.className === "string" && n.props.className.includes("cp-tb-pill-badge"))
      .map((n) => collectText(n).trim());
    assert.deepEqual(pillTexts, ["关键词"]);
  } finally {
    act(() => {
      renderer?.unmount();
      canvasRenderer?.unmount();
    });
  }

  const flowLayout = computeDiagramLayout(block, 960);
  assert.equal(flowLayout.edges[0].label, "");
  assert.equal(flowLayout.edges[0].pillWidth, 0);
  assert.equal(flowLayout.edges[1].label, "");
  assert.equal(flowLayout.edges[1].pillWidth, 0);
  assert.equal(flowLayout.edges[2].label, "关键词");
  assert.ok(flowLayout.edges[2].pillWidth > 0);
});

test("diagram unlabeled edges: sequence layout renders step index without trailing dot-space", () => {
  const seqBlock = {
    id: "diag-seq-1",
    type: "diagram",
    tool: "render_diagram",
    layout: "wide",
    kind: "sequence",
    basis: "teaching",
    title: "调用时序",
    summary: "验证无标签消息不带尾随空格",
    nodes: ["Client", "Gateway", "Backend"],
    edges: [
      [0, 1, ""],
      [1, 2, "RPC"],
    ],
    sources: [],
  };

  const layout = computeDiagramLayout(seqBlock, 960);
  assert.equal(layout.isSequence, true);
  assert.equal(layout.edges[0].label, "1");
  assert.equal(layout.edges[1].label, "2. RPC");
});

test("narrow mobile stack keeps skip-edge pill labels clear of nodes and non-overlapping", () => {
  const fanInBlock = {
    id: "diag-fanin-mobile",
    type: "diagram",
    tool: "render_diagram",
    layout: "wide",
    kind: "flow",
    basis: "teaching",
    title: "五道物理闸 → 统一收口出口",
    summary: "窄屏多入边图解零重叠验证",
    nodes: ["墙钟死线", "静默看门狗", "Token 账本", "零进展指纹", "派发预留", "统一收口出口"],
    edges: [
      [0, 5, "① 墙钟耗尽"],
      [1, 5, "② 标结果未知"],
      [2, 5, "③ 轮后结算"],
      [3, 5, "④ 判兜圈"],
      [4, 5, "⑤ 拒派记录"],
    ],
    sources: [],
  };

  for (const avail of [280, 340]) {
    const layout = computeDiagramLayout(fanInBlock, avail);
    assert.equal(layout.direction, "TB");
    assert.ok(layout.height <= 380, `expected compact height <= 380 for 6 nodes, got ${layout.height}`);

    const pillRects = layout.edges
      .filter((e) => e.pillWidth > 0)
      .map((e) => ({
        label: e.label,
        left: e.labelX - e.pillWidth / 2,
        right: e.labelX + e.pillWidth / 2,
        top: e.labelY - 10,
        bottom: e.labelY + 10,
      }));
    const nodeRects = layout.nodes.map((n) => ({
      left: n.x - n.width / 2,
      right: n.x + n.width / 2,
      top: n.y - n.height / 2,
      bottom: n.y + n.height / 2,
    }));

    for (const p of pillRects) {
      assert.ok(p.right <= layout.width + 0.5, `pill "${p.label}" overflows SVG width (${p.right} > ${layout.width})`);
      for (const n of nodeRects) {
        const overlaps = p.left < n.right - 0.5 && p.right > n.left + 0.5 && p.top < n.bottom - 0.5 && p.bottom > n.top + 0.5;
        assert.equal(overlaps, false, `pill "${p.label}" overlaps a node box at avail=${avail}`);
      }
    }
    for (let i = 0; i < pillRects.length; i++) {
      for (let j = i + 1; j < pillRects.length; j++) {
        const a = pillRects[i];
        const b = pillRects[j];
        const overlaps = a.left < b.right - 0.5 && a.right > b.left + 0.5 && a.top < b.bottom - 0.5 && a.bottom > b.top + 0.5;
        assert.equal(overlaps, false, `pills "${a.label}" and "${b.label}" overlap at avail=${avail}`);
      }
    }
  }
});

test("narrow mobile stack handles empty nodes, zero edges, self-loops, parallel edges, and long adjacent labels safely", () => {
  const emptyLayout = computeDiagramLayout(
    { id: "e0", type: "diagram", tool: "render_diagram", layout: "wide", kind: "flow", basis: "teaching", title: "Empty", summary: "", nodes: [], edges: [], sources: [] },
    280,
  );
  assert.ok(Number.isFinite(emptyLayout.width) && Number.isFinite(emptyLayout.height));

  const complexBlock = {
    id: "e1",
    type: "diagram",
    tool: "render_diagram",
    layout: "wide",
    kind: "flow",
    basis: "teaching",
    title: "边界验证",
    summary: "",
    nodes: ["A", "B", "C"],
    edges: [
      [0, 1, "这是一段很长很长很长的相邻边标签用于验证左边界不裁切也不撞右泳道"],
      [1, 1, "自环重试"],
      [1, 2, "正向"],
      [2, 1, "反向回退"],
    ],
    sources: [],
  };
  const layout = computeDiagramLayout(complexBlock, 260);
  for (const e of layout.edges) {
    assert.ok(Number.isFinite(e.labelX) && Number.isFinite(e.labelY));
    if (e.pillWidth > 0) {
      assert.ok(e.labelX - e.pillWidth / 2 >= 0, `edge "${e.label}" clipped left`);
      assert.ok(e.labelX + e.pillWidth / 2 <= layout.width + 0.5, `edge "${e.label}" clipped right`);
    }
  }
});
