import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import React from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { ExamReviewPane } from "../src/interview/exam/ExamReviewPane.tsx";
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

test("ExamReviewPane renders pure-Markdown/Mermaid reference_answer via UnifiedProse while keeping HTML sanitized", async () => {
  const mdReference = [
    "> [!TIP]",
    "> 滑动窗口满足 $O(n)$ 且边界 $j <t})$ 不会被误切。",
    "",
    "### 核心原理",
    "",
    "```mermaid",
    "flowchart LR",
    '  A["输入"] --> B["输出"]',
    "```",
  ].join("\n");

  const report = {
    id: 901,
    title: "Markdown Reference Review",
    status: "COMPLETED",
    kind: "bank_exam",
    score: 80,
    gained_points: 4,
    total_points: 5,
    scoring_task: null,
    questions: [
      {
        order_no: 1,
        title: "流式滑动窗口",
        qtype: "open",
        reference_answer: mdReference,
        answer: {
          text_answer: "双指针维护窗口",
          points: 4,
          max_points: 5,
          verdict: "CORRECT",
          feedback: { judge_reasoning: "思路清晰", hit_points: ["双指针"] },
        },
      },
      {
        order_no: 2,
        title: "旧版 HTML 参考题",
        qtype: "open",
        reference_answer: '<p class="ans-tldr">旧版 HTML 答案</p><script>alert(1)</script>',
        answer: {
          text_answer: "我的作答",
          points: 5,
          max_points: 5,
          verdict: "CORRECT",
          feedback: { judge_reasoning: "完整", hit_points: ["要点"] },
        },
      },
    ],
  };

  let view;
  await act(async () => {
    view = create(
      React.createElement(
        MemoryRouter,
        { future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        React.createElement(ExamReviewPane, { examId: 901, initialReport: report, activeOrderNo: 1 }),
      ),
    );
  });

  // Question 1: pure Markdown + Mermaid routed through UnifiedProse -> MermaidFigure
  const proseNodes = view.root.findAllByType(UnifiedProse);
  assert.ok(proseNodes.length >= 1, "expected UnifiedProse for Markdown reference_answer");
  const mermaidNodes = view.root.findAllByType(MermaidFigure);
  assert.equal(mermaidNodes.length, 1);

  // Switch to Question 2: legacy HTML keeps dangerouslySetInnerHTML sanitized path
  const card2 = view.root.findByProps({ "data-testid": "review-question-card-2" });
  await act(async () => card2.findByProps({ role: "button" }).props.onClick());
  const htmlBoxes = view.root.findAllByProps({ className: "ia-exam-answer-html" });
  const legacyHtmlBox = htmlBoxes.find((n) => n.props.dangerouslySetInnerHTML);
  assert.ok(legacyHtmlBox, "expected legacy HTML reference_answer to preserve sanitized HTML path");
  assert.match(legacyHtmlBox.props.dangerouslySetInnerHTML.__html, /旧版 HTML 答案/);
  assert.doesNotMatch(legacyHtmlBox.props.dangerouslySetInnerHTML.__html, /<script/i);

  await act(async () => view.unmount());
});

test("library.css prevents mobile 390px/360px question tag pill mid-word squeezing", () => {
  const css = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/interview/library/library.css"),
    "utf8",
  );
  assert.match(css, /\.cp-q-pillar-tag\s*\{[^}]*white-space:\s*nowrap/s);
  assert.match(css, /\.cp-q-sub-tag\s*\{[^}]*white-space:\s*nowrap/s);
  assert.match(css, /\.ial-questions\s+\.ial-row-trigger\s*\{[^}]*flex-wrap:\s*wrap/s);
});

test("library.css keeps desktop row actions single-line, aligned, and square while preserving mobile wrap", () => {
  const css = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/interview/library/library.css"),
    "utf8",
  );
  assert.match(css, /\.ial-page\s+\.ial-icon-button\s*\{[^}]*min-width:\s*34px/s);
  assert.match(css, /\.ial-page\s+\.ial-row-trigger\s*\{[^}]*flex:\s*1\s+1\s+0/s);
  assert.match(css, /\.ial-page\s+\.ial-row\s*>\s*\.ial-actions\s*\{[^}]*flex:\s*0\s+0\s+auto[^}]*flex-wrap:\s*nowrap/s);
  assert.match(css, /\.ial-page\s+\.ial-row-status\s*\{[^}]*flex-shrink:\s*0[^}]*font-variant-numeric:\s*tabular-nums/s);
  assert.match(css, /@media\s*\(max-width:\s*560px\)[\s\S]*?\.ial-page\s+\.ial-row-trigger\s*\{[^}]*flex:\s*1\s+1\s+100%/s);
  assert.match(css, /\.cp-qref-backdrop\s*\{[^}]*position:\s*fixed/s);
  assert.match(css, /\.cp-qref-dialog\s*\{[^}]*width:\s*min\(1480px,\s*100%\)[^}]*height:\s*100%/s);
  assert.match(
    css,
    /@media\s*\(min-width:\s*769px\)\s+and\s+\(min-height:\s*501px\),\s*\(min-width:\s*769px\)\s+and\s+\(pointer:\s*fine\),\s*\(min-width:\s*1121px\)\s*\{\s*\.ial-page:has\(\.ial-questions[^)]*\)\s*\{[^}]*max-width:\s*1680px/s,
  );
  assert.match(css, /\.cp-qref-modal-body\s+\.cp-prose\s+:is\([^)]*\)\s*\{[^}]*max-width:\s*none/s);
});

test("InterviewShell and editorial-v5.css omit the decorative corner stationery backdrop", () => {
  const shell = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/interview/InterviewShell.tsx"),
    "utf8",
  );
  const artwork = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/interview/kit/ConsoleArtwork.tsx"),
    "utf8",
  );
  const editorialCss = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/interview/styles/editorial-v5.css"),
    "utf8",
  );
  assert.doesNotMatch(shell, /YunlongStationeryBackdrop/);
  assert.doesNotMatch(artwork, /YunlongStationeryBackdrop/);
  assert.doesNotMatch(editorialCss, /ib-v32-stationery-backdrop|ib-v32-stationery-corners/);
});
