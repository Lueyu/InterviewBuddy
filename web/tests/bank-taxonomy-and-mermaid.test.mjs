import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { act, create } from "react-test-renderer";
import { PILLAR_LIST, getPillarMeta, splitQuestionTaxonomy } from "../src/interview/library/bankTaxonomy.ts";
import { MermaidFigure } from "../src/interview/kit/MermaidFigure.tsx";
import { UnifiedProse } from "../src/interview/kit/UnifiedProse.tsx";

test("PILLAR_LIST defines all 9 canonical pillars with distinct mineral tones", () => {
  assert.equal(PILLAR_LIST.length, 9);
  const tones = new Set(PILLAR_LIST.map((p) => p.tone));
  assert.equal(tones.size, 9);
  assert.equal(getPillarMeta("一、工程底子")?.tone, "eng");
  assert.equal(getPillarMeta("七、RAG与记忆系统")?.tone, "rag");
  assert.equal(getPillarMeta("九、算法与数据结构")?.tone, "algo");
});

test("splitQuestionTaxonomy separates multi-pillar tags from sub-tags and drops system noise", () => {
  const res = splitQuestionTaxonomy("一、工程底子", [
    "五、线上工程化",
    "一、工程底子",
    "FastAPI流式与背压",
    "ai_live",
    "open",
    "限流熔断与幂等",
  ]);
  assert.deepEqual(
    res.pillars.map((p) => p.key),
    ["一、工程底子", "五、线上工程化"],
  );
  assert.deepEqual(res.subTags, ["FastAPI流式与背压", "限流熔断与幂等"]);
});

test("UnifiedProse routes mermaid fenced blocks into MermaidFigure canvas (not raw code block) when settled", async () => {
  const md = [
    "> [!TIP]",
    "> 一句话直觉：测试 Mermaid 渲染路由。",
    "",
    "```mermaid",
    "flowchart LR",
    '  A["请求"] --> B["响应"]',
    "```",
  ].join("\n");

  let tree;
  await act(async () => {
    tree = create(React.createElement(UnifiedProse, { text: md, streaming: false }));
  });
  const mermaidNodes = tree.root.findAllByType(MermaidFigure);
  assert.equal(mermaidNodes.length, 1);
  assert.match(mermaidNodes[0].props.code, /flowchart LR/);

  // While streaming, mermaid stays in CodeBlock (not MermaidFigure) so incomplete syntax never flickers
  let streamingTree;
  await act(async () => {
    streamingTree = create(React.createElement(UnifiedProse, { text: md, streaming: true }));
  });
  assert.equal(streamingTree.root.findAllByType(MermaidFigure).length, 0);
  const codeBlocks = streamingTree.root.findAllByProps({ "data-language": "mermaid" });
  assert.equal(codeBlocks.length, 1);

  await act(async () => {
    tree.unmount();
    streamingTree.unmount();
  });
});
