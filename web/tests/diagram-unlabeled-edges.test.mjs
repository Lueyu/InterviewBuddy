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
