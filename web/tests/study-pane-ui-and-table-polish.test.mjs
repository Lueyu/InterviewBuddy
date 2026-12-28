import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import React from "react";
import { create, act } from "react-test-renderer";
import {
  TeachingBlockBody,
  isShortTableBadge,
  resolveTablePresentation,
} from "../src/interview/teaching/TeachingRenderers.tsx";
import { StudyCurriculumReader } from "../src/interview/study-pane/StudyCurriculumReader.tsx";
import { StudySrsPanel } from "../src/interview/study-pane/StudySrsPanel.tsx";

const h = React.createElement;

test("TableView suppresses nonsensical '推荐' on transposed dimension row and promotes uniform pass column", () => {
  // Exact reproduction of the user's screenshot payload (transposed dimension rows + highlight_row=1 + 4 long pass badges on col 3)
  const legacyTransposed = {
    id: "tbl-react-loop",
    type: "table",
    layout: "wide",
    title: "Agent 执行循环三类架构方案对比与工程拐点",
    summary: "按步数治理、断点续跑与缓存稳定性对比三类方案",
    columns: [
      "对比维度",
      "裸 while True + 魔鬼步数 (朴素方案)",
      "重型框架全图编排 (过度工程)",
      "Outer-Fuse Bounded ReAct + 轻量 PG 检查点 (本项目)",
    ],
    rows: [
      [
        "步数边界与死循环治理",
        "拍脑袋写死 max_steps=5/12：深查被腰斩",
        "依赖手工声明节点拓扑防环",
        "默认 `max_rounds=None` 交还模型；仅留 256K tok + 90s 流静默",
      ],
      [
        "断点续跑、HITL 与时间旅行",
        "纯内存循环，审批挂起直接重跑",
        "自带重量级 Checkpointer",
        "~850 行 Zero-ORM checkpointer + SHA-256 防篡改",
      ],
      [
        "Prefix KV-Cache 与流式体验",
        "动态增删 tools 击穿缓存",
        "框架黑盒封装 Prompt 组装",
        "会话内常量 Toolset (1,690 tok 恒定) + 收口仅切 `tool_choice='none'`",
      ],
      [
        "架构复杂度与升级拐点",
        "代码 <100 行，仅适合一次性演示脚本",
        "适合跨天多部门审批平台",
        "无框架黑盒、Layer 2 零 ORM 毫秒单测",
      ],
    ],
    highlight_row: 1,
    badges: [
      { row: 0, col: 3, tone: "pass" },
      { row: 1, col: 3, tone: "pass" },
      { row: 2, col: 3, tone: "pass" },
      { row: 3, col: 1, tone: "gap" },
    ],
    verdict: "把外层物理保险丝与轻量检查点握在自己可读可控的薄底座里。",
  };

  const pres = resolveTablePresentation(legacyTransposed);
  assert.equal(pres.isDimensionTable, true);
  assert.equal(pres.recommendedRow, null);
  assert.equal(pres.focusRow, 1);
  assert.equal(pres.highlightCol, 3);
  assert.equal(pres.inferredHighlightCol, true);
  assert.equal(pres.isDenseCols, true);

  // Defensive dict-shaped legacy badges must never crash TableView
  const dictBadgesBlock = { ...legacyTransposed, badges: { "0,3": "pass", "1,3": "pass", "2,3": "pass", "3,1": "gap" } };
  const dictPres = resolveTablePresentation(dictBadgesBlock);
  assert.equal(dictPres.highlightCol, 3);

  let tr;
  act(() => {
    tr = create(h(TeachingBlockBody, { block: legacyTransposed, sources: [] }));
  });
  try {
    // Must NEVER slap "推荐" pill onto dimension row
    assert.equal(tr.root.findAllByProps({ "data-testid": "table-row-rec-pill" }).length, 0);
    // Must promote col 3 to column-header recommendation pill
    const colRecPills = tr.root.findAllByProps({ "data-testid": "table-col-rec-pill" });
    assert.equal(colRecPills.length, 1);
    assert.equal(colRecPills[0].children.join(""), "推荐方案");

    // Must NEVER wrap long multi-clause gap/pass prose into rounded-full .cp-tb-badge pill
    const pillBadges = tr.root.findAll((n) =>
      typeof n.props?.className === "string" && n.props.className.includes("cp-tb-badge"),
    );
    assert.equal(pillBadges.length, 0);

    // Long badged cell (3,1) must render as soft cell-tone block instead of pill
    const softToneCells = tr.root.findAll((n) =>
      typeof n.props?.className === "string" && n.props.className.includes("cp-tb-cell-tone-gap"),
    );
    assert.equal(softToneCells.length, 1);

    // Backticks inside previously-badged col 3 cells must render as InlineCodeText chips
    const inlineCodes = tr.root.findAllByProps({ className: "cp-tb-inline-code" });
    assert.ok(inlineCodes.some((c) => c.children.join("") === "max_rounds=None"));
    assert.ok(inlineCodes.some((c) => c.children.join("") === "tool_choice='none'"));
  } finally {
    act(() => tr.unmount());
  }
});

test("TableView supports explicit highlight_col, custom highlight_label, and keeps short status badges as pills", () => {
  assert.equal(isShortTableBadge("高风险"), true);
  assert.equal(isShortTableBadge("94.8%"), true);
  assert.equal(isShortTableBadge("代码 <100 行，仅适合一次性演示脚本"), false);

  const explicitColTable = {
    id: "tbl-col-explicit",
    type: "table",
    layout: "wide",
    title: "显式推荐列",
    summary: "支持 highlight_col 与短词 badge",
    columns: ["维度", "方案 A", "方案 B"],
    rows: [
      ["延迟", "高风险", "低"],
      ["成本", "中", "可控"],
    ],
    highlight_col: 2,
    highlight_label: "生产首选",
    badges: [
      { row: 0, col: 1, tone: "gap" },
      { row: 0, col: 2, tone: "pass" },
    ],
  };

  let tr;
  act(() => {
    tr = create(h(TeachingBlockBody, { block: explicitColTable, sources: [] }));
  });
  try {
    const colRec = tr.root.findByProps({ "data-testid": "table-col-rec-pill" });
    assert.equal(colRec.children.join(""), "生产首选");
    const shortPills = tr.root.findAll((n) =>
      typeof n.props?.className === "string" && n.props.className.includes("cp-tb-badge-"),
    );
    assert.equal(shortPills.length, 2);
  } finally {
    act(() => tr.unmount());
  }
});

test("MindmapView and MetricChartView handle legacy note fields, string/missing children, and object points without crashing", () => {
  const legacyMindmap = {
    id: "mm-legacy",
    type: "mindmap",
    title: "容错脑图",
    summary: "兼容 note 与字符串叶子",
    root: { label: "Agent Loop", note: "来自旧 Prompt 的 note 字段" },
    branches: [
      { label: "外层保险丝", note: "墙钟与 Token 上限", children: ["256K tok", { label: "90s 静默", note: "单调时钟" }] },
      { label: "无子节点分支" },
    ],
  };
  const objectPointsChart = {
    id: "ch-obj",
    type: "chart",
    title: "对象数组图表",
    summary: "兼容 illustrative 与对象 points",
    basis: "illustrative",
    data_origin: "illustrative",
    chart_kind: "bar",
    unit: "ms",
    points: [
      { label: "BM25", value: 12, tone: "accent" },
      { label: "Hybrid", value: 38, delta: "+26ms", tone: "pass" },
    ],
  };

  let vm;
  let vc;
  act(() => {
    vm = create(h(TeachingBlockBody, { block: legacyMindmap, sources: [] }));
    vc = create(h(TeachingBlockBody, { block: objectPointsChart, sources: [] }));
  });
  try {
    const mmJson = JSON.stringify(vm.toJSON());
    assert.match(mmJson, /来自旧 Prompt 的 note 字段/);
    assert.match(mmJson, /256K tok/);
    const chJson = JSON.stringify(vc.toJSON());
    assert.match(chJson, /教学示意数据/);
    assert.match(chJson, /BM25/);
  } finally {
    act(() => {
      vm.unmount();
      vc.unmount();
    });
  }
});

test("MicroCheckView, StudyCurriculumReader collapsible TOC, Expand button, summary & StudySrsPanel prose render cleanly", () => {
  const manySectionsMd = [
    "## 一、痛点 {#s1}",
    "### 1.1 场景 A",
    "### 1.2 场景 B",
    "## 二、原理 {#s2}",
    "### 2.1 机制",
    "### 2.2 权衡",
    "```teaching-block",
    JSON.stringify({
      id: "mc-1",
      type: "micro_check",
      title: "随堂辨析",
      summary: "检查 `max_rounds=None` 设计动机",
      kind: "single_choice",
      prompt: "为什么不硬编码 `max_steps=5`？",
      options: ["因为会腰斩 `deep_dive`", "因为语法不支持"],
      answer_index: 0,
      explanation: "交由模型决定并用外层 `TurnFuse` 兜底。",
    }),
    "```",
    "## 三、源码 {#s3}",
    "### 3.1 入口",
    "### 3.2 落盘",
    "## 四、面试 {#s4}",
  ].join("\n");

  const mockNote = {
    id: 99,
    version_id: 2,
    note_id: 99,
    title: "05 · Bounded ReAct 执行循环",
    order_no: 5,
    body: manySectionsMd,
    kind: "curriculum",
    mastery_status: "IN_PROGRESS",
    personal_notes_md: "",
    personal_notes_updated_at: null,
    sections: [],
    due_cards_count: 1,
    total_cards_count: 1,
    updated_at: "2026-12-28T00:00:00Z",
  };

  let vr;
  act(() => {
    vr = create(
      h(StudyCurriculumReader, {
        note: mockNote,
        repoScanAllowed: true,
        liveDeviceOnline: true,
        cloudSourceAllowed: true,
        onAsk: () => {},
      }),
    );
  });
  try {
    // Editorial hierarchical TOC renders and toggles expand/collapse cleanly
    const tocToggle = vr.root.findByProps({ "data-testid": "study-toc-toggle" });
    assert.equal(tocToggle.props["aria-expanded"], true);
    act(() => tocToggle.props.onClick());
    assert.equal(tocToggle.props["aria-expanded"], false);

    // Teaching block inside StudyCurriculumReader now renders Expand CTA and summary!
    assert.ok(vr.root.findByProps({ "data-testid": "study-tb-zoom-btn" }));
    const codes = vr.root.findAllByProps({ className: "cp-tb-inline-code" });
    assert.ok(codes.some((c) => c.children.join("") === "max_steps=5"));
    assert.ok(codes.some((c) => c.children.join("") === "deep_dive"));
    assert.ok(codes.some((c) => c.children.join("") === "max_rounds=None"));
  } finally {
    act(() => vr.unmount());
  }

  // StudySrsPanel renders Markdown answers and inline-code questions
  const card = {
    id: 801,
    note_id: 99,
    version_id: 2,
    question: "为什么 `TurnFuse` 要在最外层收口？",
    knowledge_point: "TurnFuse",
    status: "ACTIVE",
    stage: 0,
    next_review_at: "2026-12-27T00:00:00Z",
    is_due: true,
  };
  let vs;
  act(() => {
    vs = create(
      h(StudySrsPanel, {
        note: mockNote,
        lessonCards: [card],
        allDueCards: [card],
        progress: null,
        cardsLoading: false,
        revealedAnswers: { 801: "**核心结论**：使用 `tool_choice='none'` 保留 KV-Cache。" },
        reviewingCardId: null,
        masteryGate: null,
        gateBusy: false,
        onRevealCard: () => {},
        onReviewCard: () => {},
        onStartMasteryGate: () => {},
        onAbortMasteryGate: () => {},
        onJumpToLessonRead: () => {},
      }),
    );
  });
  try {
    const qCodes = vs.root.findAllByProps({ className: "cp-tb-inline-code" });
    assert.ok(qCodes.some((c) => c.children.join("") === "TurnFuse"));
    const srsJson = JSON.stringify(vs.toJSON());
    assert.match(srsJson, /"type":"strong".*核心结论/);
    assert.match(srsJson, /tool_choice='none'/);
  } finally {
    act(() => vs.unmount());
  }
});

test("Dark theme study tabs separate cleanly from surface and StudySplitPane cleans duplicate numbering", async () => {
  const studyPaneCss = await readFile(new URL("../src/interview/study-pane/studyPane.css", import.meta.url), "utf8");
  assert.match(studyPaneCss, /\[data-interview-theme="dark"\]\s+\.cp-study-tabs\s*\{[\s\S]{0,80}background:\s*var\(--cp-bg-canvas\)/);
  assert.match(studyPaneCss, /\[data-interview-theme="dark"\]\s+\.cp-study-tab\.is-active\s*\{[\s\S]{0,120}background:\s*var\(--cp-bg-subtle\)/);

  const splitSrc = await readFile(new URL("../src/interview/study-pane/StudySplitPane.tsx", import.meta.url), "utf8");
  assert.match(splitSrc, /cleanCurriculumLessonTitle/);
  assert.match(splitSrc, /study-unsaved-switch-bar/);
});
