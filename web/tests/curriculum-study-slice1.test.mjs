import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { parseCurriculumMarkdown } from "../src/interview/study-pane/sections.ts";
import { buildTocTree, splitHeadingPrefix } from "../src/interview/study-pane/tocTree.ts";
import { computeCausalPath, computeDiagramLayout } from "../src/interview/teaching/diagramLayout.ts";

test("parseCurriculumMarkdown matches backend section slugs and parses all 4 visual fences", () => {
  const md = [
    "## 1. 核心架构 {#sec_arch}",
    "段落文本",
    "```python",
    "## not a heading inside code",
    "print('ok')",
    "```",
    "### BM25 & HNSW",
    "```code-walkthrough",
    JSON.stringify({
      title: "HNSW Search",
      language: "python",
      start_line: 244,
      code: "SET LOCAL hnsw.iterative_scan = 'relaxed_order'",
      code_ref: { path: "server/app/ai/rag/bm25_and_hnsw.py", symbol: "_stage1b_pgvector_hnsw", start_line: 244, end_line: 255 },
      annotations: [{ lines: "244", title: "Iterative Scan", body: "Prevents post-filter under-recall." }],
    }),
    "```",
    "```mermaid",
    "flowchart LR\n  A[Query] --> B[Hybrid]",
    "```",
    "```teaching-block",
    JSON.stringify({
      type: "diagram",
      id: "d1",
      title: "Hybrid RAG Topology",
      kind: "architecture",
      direction: "LR",
      nodes: ["Query", "BM25", "HNSW", "RRF"],
      edges: [[0, 1, "lex"], [0, 2, "vec"], [1, 3, "k=60"], [2, 3, "k=60"]],
      clusters: [{ id: "c1", label: "Stage 1 Recall", node_indices: [1, 2], tone: "accent" }],
    }),
    "```",
    "```self-check",
    JSON.stringify({
      prompt: "为什么 HNSW 需要 iterative_scan？",
      answer: "避免带 WHERE workspace_id 过滤时召回不足。",
      key_points: ["post-filter under-recall", "relaxed_order"],
    }),
    "```",
  ].join("\n");

  const { sections, segments } = parseCurriculumMarkdown(md);
  assert.deepEqual(
    sections.map((s) => s.section_id),
    ["sec_arch", "sec_2_bm25_hnsw"],
  );
  const kinds = segments.map((seg) => seg.kind);
  assert.ok(kinds.includes("code-walkthrough"));
  assert.ok(kinds.includes("mermaid"));
  assert.ok(kinds.includes("teaching-block"));
  assert.ok(kinds.includes("self-check"));
});

test("computeDiagramLayout produces non-overlapping Dagre coordinates, clusters, and causal path", () => {
  const block = {
    type: "diagram",
    id: "rag-dag",
    title: "Hybrid RAG v2",
    kind: "architecture",
    direction: "LR",
    nodes: ["Query", "BM25", "HNSW", "RRF Fusion", "Reranker"],
    edges: [
      [0, 1, "CJK"],
      [0, 2, "pgvector"],
      [1, 3, "k=60"],
      [2, 3, "k=60"],
      [3, 4, "top-20"],
    ],
    clusters: [{ id: "recall", label: "Parallel Recall", node_indices: [1, 2], tone: "accent" }],
    node_details: [
      { role: "client", metric: "p95 18ms" },
      { role: "db" },
      { role: "db" },
      { role: "service" },
      { role: "llm", metric: "top-6" },
    ],
  };

  const layout = computeDiagramLayout(block, 720);
  assert.equal(layout.nodes.length, 5);
  assert.equal(layout.edges.length, 5);
  assert.equal(layout.clusters.length, 1);
  assert.ok(layout.width > 200 && layout.height > 100);
  // Query must be strictly left of Reranker in LR topology
  assert.ok(layout.nodes[0].x < layout.nodes[4].x);
  // Causal path from BM25 (1) includes upstream Query (0) and downstream RRF (3) + Reranker (4), excluding sibling HNSW (2)
  const causal = computeCausalPath(block.edges, 1);
  assert.equal(causal.nodes.has(0), true);
  assert.equal(causal.nodes.has(1), true);
  assert.equal(causal.nodes.has(3), true);
  assert.equal(causal.nodes.has(4), true);
  assert.equal(causal.nodes.has(2), false);
});

test("Editorial selection highlight and full-width chat reply CSS tokens exist", async () => {
  const tokensCss = await readFile(new URL("../src/interview/styles/tokens-v4.css", import.meta.url), "utf8");
  const chatCss = await readFile(new URL("../src/interview/chat/chat.css", import.meta.url), "utf8");
  const headerTsx = await readFile(new URL("../src/interview/chat/ChatSessionHeader.tsx", import.meta.url), "utf8");

  assert.match(tokensCss, /--cp-selection-bg:\s*rgba\(42,\s*85,\s*104,\s*0\.20?\)/);
  assert.match(tokensCss, /--cp-selection-bg:\s*rgba\(122,\s*176,\s*199,\s*0\.30?\)/);
  assert.match(tokensCss, /\.interview-app ::selection[\s\S]*var\(--cp-selection-bg\)/);
  assert.match(chatCss, /\.ia-chat-assistant\s*\{[\s\S]*--cp-prose-measure:\s*100%/);
  assert.match(chatCss, /\[data-split-study="true"\]/);
  // Header stays <= 5 top-level bar buttons (overflow menu items live behind `role="menuitem"`,
  // and conditional alert/conflict banner links live outside the action bar)
  const actionBarMatch = headerTsx.match(/data-testid="feynman-companion-strip"[\s\S]*?(?=\{\s*sessionNote\?\.error)/);
  const actionBarSource = actionBarMatch ? actionBarMatch[0] : headerTsx;
  const allButtons = actionBarSource.match(/<button\b[\s\S]*?>/g) ?? [];
  const topLevelButtons = allButtons.filter((tag) => !tag.includes('role="menuitem"'));
  assert.ok(
    topLevelButtons.length <= 5,
    `Expected <= 5 top-level buttons in ChatSessionHeader, found ${topLevelButtons.length}`,
  );

  // Regression guard: zero undefined var(--cp-accent) in study-pane / teaching / interview CSS
  const studyCss = await readFile(new URL("../src/interview/study-pane/studyPane.css", import.meta.url), "utf8");
  const teachingCss = await readFile(new URL("../src/interview/teaching/teaching.css", import.meta.url), "utf8");
  assert.doesNotMatch(studyCss, /var\(--cp-accent\)/);
  assert.doesNotMatch(teachingCss, /var\(--cp-accent\)/);
  // Editorial TOC retired legacy flat pill cloud and never uses max-width: 360px breakpoint
  assert.doesNotMatch(studyCss, /\.cp-study-toc-pill\b/);
  assert.doesNotMatch(studyCss, /max-width:\s*360px/);
});

test("Editorial TOC tree groups H2 chapters with nested H3 subsections and splits heading prefixes cleanly", async () => {
  const md = [
    "## 一、痛点现场与全局架构",
    "## 二、底层原理、生活类比与手算推演",
    "### 2.1 时间安全与反饥饿的核心数学约束",
    "### 2.2 手算推演",
    "## 三、项目完整代码链路走读",
    "### 3.1 持久化检查点防篡改（`checkpointer.py` / `api/v1/checkpoints.py`）",
    "## 四、专家级面试攻防演练",
    "## 五、诚实工程边界与系统短板",
    "### 两周下一代演进清单",
  ].join("\n");

  const { sections } = parseCurriculumMarkdown(md);
  const tree = buildTocTree(sections);
  assert.equal(tree.chapterCount, 5);
  assert.equal(tree.totalCount, 9);
  assert.equal(tree.hasSubsections, true);
  assert.equal(tree.chapters[0].parts.prefix, "一、");
  assert.equal(tree.chapters[0].parts.label, "痛点现场与全局架构");
  assert.equal(tree.chapters[1].children.length, 2);
  assert.equal(tree.chapters[1].children[0].parts.prefix, "2.1");
  assert.equal(tree.chapters[2].children[0].parts.prefix, "3.1");
  assert.match(tree.chapters[2].children[0].parts.label, /`checkpointer\.py`/);
  assert.equal(tree.chapters[4].children[0].parts.prefix, null);
  assert.equal(tree.chapters[4].children[0].parts.label, "两周下一代演进清单");

  // All-H3 lessons stay flat top-level chapters instead of falsely nesting siblings under the first H3
  const allH3 = buildTocTree([
    { section_id: "s1", title: "1.1 开场", level: 3, start_line: 0 },
    { section_id: "s2", title: "1.2 原理", level: 3, start_line: 5 },
    { section_id: "s3", title: "1.3 实测", level: 3, start_line: 10 },
  ]);
  assert.equal(allH3.chapterCount, 3);
  assert.equal(allH3.totalCount, 3);
  assert.equal(allH3.hasSubsections, false);
  assert.deepEqual(splitHeadingPrefix("1.1 开场"), { prefix: "1.1", label: "开场" });
  // Metric / unit titles like "2.5x 加速" or "1.5GB 显存" are NOT split into fake numeric prefixes
  assert.deepEqual(splitHeadingPrefix("2.5x 加速与延迟优化"), { prefix: null, label: "2.5x 加速与延迟优化" });
  assert.deepEqual(splitHeadingPrefix("1.5GB 显存边界"), { prefix: null, label: "1.5GB 显存边界" });

  // Reader and TOC both format inline code spans in headings instead of leaking raw backticks
  const readerTsx = await readFile(new URL("../src/interview/study-pane/StudyCurriculumReader.tsx", import.meta.url), "utf8");
  const tocTsx = await readFile(new URL("../src/interview/study-pane/StudyEditorialToc.tsx", import.meta.url), "utf8");
  assert.match(readerTsx, /<InlineCodeText text=\{seg\.title\} \/>/);
  assert.match(tocTsx, /<InlineCodeText text=\{chapter\.parts\.label\} \/>/);
  assert.match(tocTsx, /<InlineCodeText text=\{sub\.parts\.label\} \/>/);
});
