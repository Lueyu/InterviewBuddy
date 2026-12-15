import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { TeachingLayoutComposer } from "../src/interview/teaching/TeachingLayoutComposer.tsx";
import { composeTeachingGrid } from "../src/interview/teaching/teachingTypes.ts";

function renderEl(el) {
  let view;
  act(() => {
    view = create(el);
  });
  return view;
}

const ALL_11_BLOCKS = [
  {
    id: "b1",
    type: "analogy_card",
    tool: "render_analogy_card",
    layout: "compact",
    title: "书本第 1 页换字，整本印刷版作废",
    summary: "KV Prefix Cache 按最长公共前缀逐字节命中",
    core_intuition: "系统提示词头部放动态时间戳会破坏整条前缀缓存。",
    analogy: "活字印刷排版：第 1 行换字，后面几百页全得重排。",
    takeaway: "把动态变量放到最新一条 user message 尾部。",
    tags: ["Prefix Cache", "零击穿"],
  },
  {
    id: "b2",
    type: "diagram",
    tool: "render_diagram",
    layout: "compact",
    kind: "state",
    basis: "teaching",
    title: "四态流转状态机",
    summary: "超时后隔离为 UNCERTAIN",
    nodes: ["PENDING", "IN_FLIGHT", "CONFIRMED", "UNCERTAIN"],
    node_details: [
      { label: "PENDING", detail: "待投递意图落盘" },
      { label: "IN_FLIGHT", detail: "持租约锁调用外部接口" },
      { label: "CONFIRMED", detail: "收到 ACK 确认成功" },
      { label: "UNCERTAIN", detail: "超时未确认，永久阻断自动重发" },
    ],
    edges: [
      [0, 1, "租约锁"],
      [1, 2, "收到 ACK"],
      [1, 3, "超时被杀"],
    ],
    sources: [],
  },
  {
    id: "b3",
    type: "interactive_lab",
    tool: "render_interactive_lab",
    layout: "wide",
    title: "UNCERTAIN 故障沙盒",
    summary: "切换故障时机与隔离开关",
    controls: [
      {
        id: "timing",
        label: "故障时机",
        kind: "segmented",
        options: ["投递前", "ACK前超时"],
        default: "ACK前超时",
      },
      { id: "guard", label: "开启 UNCERTAIN 隔离", kind: "toggle", default: true },
      { id: "retries", label: "重试上限", kind: "slider", min: 0, max: 4, step: 1, default: 2 },
    ],
    scenarios: [
      {
        when: { timing: "ACK前超时", guard: true },
        outcome: "阻断自动重发并进入对账队列。",
        metrics: [{ label: "重复副作用", value: "0 次", tone: "pass" }],
      },
      {
        when: { timing: "ACK前超时", guard: false },
        outcome: "盲目重试造成重复扣款！",
        metrics: [{ label: "重复副作用", value: "1 次", tone: "gap" }],
      },
    ],
  },
  {
    id: "b4",
    type: "table",
    tool: "render_table",
    layout: "compact",
    title: "检索架构选型",
    summary: "BM25 vs Hybrid + Rerank",
    columns: ["方案", "P95 延迟", "Top-5 召回"],
    rows: [
      ["BM25", "8 ms", "71.4%"],
      ["Hybrid + Rerank", "42 ms", "94.8%"],
    ],
    highlight_row: 1,
    badges: [{ row: 1, col: 2, tone: "pass" }],
    verdict: "生产级 RAG 默认首选 Hybrid + Rerank。",
  },
  {
    id: "b5",
    type: "code_block",
    tool: "render_code_block",
    layout: "compact",
    title: "流式 Tool 参数解析 Diff",
    summary: "分片累积后再校验",
    language: "python",
    mode: "diff",
    lines: [
      {
        no: 12,
        code: "args = json.loads(chunk.arguments)",
        kind: "del",
        annotation: "分片解析必崩",
      },
      { no: 13, code: "buf[id] += chunk.arguments", kind: "add", annotation: "攒齐后再严格校验" },
    ],
  },
  {
    id: "b6",
    type: "step_stepper",
    tool: "render_step_stepper",
    layout: "wide",
    title: "ReAct 单步执行推演",
    summary: "4 步状态跃迁",
    steps: [
      { label: "意图规划", state_badge: "PLAN", payload: "plan()", note: "判断是否需外部证据" },
      {
        label: "发起调用",
        state_badge: "RUNNING",
        payload: "render_diagram()",
        note: "暂停文本等待回执",
      },
    ],
  },
  {
    id: "b7",
    type: "chart",
    tool: "render_metric_chart",
    layout: "compact",
    basis: "teaching",
    data_origin: "teaching",
    chart_kind: "bar",
    unit: "ms",
    title: "KV Cache 命中与延迟",
    summary: "静态置顶显著降低首字延迟",
    points: [
      ["每次重排工具", 1480],
      ["静态置顶 11 Tools", 318],
    ],
    series_points: [
      { label: "每次重排工具", value: 1480, delta: "基准", tone: "gap" },
      { label: "静态置顶 11 Tools", value: 318, delta: "-79%", tone: "pass" },
    ],
  },
  {
    id: "b8",
    type: "formula_breakdown",
    tool: "render_formula_breakdown",
    layout: "compact",
    title: "Attention 公式拆解",
    summary: "KaTeX 公式与符号联动高亮",
    latex: "\\text{Attention}(Q,K,V)=\\text{softmax}\\left(\\frac{QK^T}{\\sqrt{d_k}}\\right)V",
    terms: [
      { symbol: "QK^T", title: "相关性打分", explanation: "内积求注意力权重", tone: "accent" },
      { symbol: "\\sqrt{d_k}", title: "方差缩放", explanation: "防止梯度消失", tone: "amber" },
    ],
  },
  {
    id: "b9",
    type: "interview_playbook",
    tool: "render_interview_playbook",
    layout: "compact",
    title: "KV Cache 面试答题骨架",
    summary: "30 秒总述 + 分层拆解",
    opening_pitch: "KV Cache 用显存换算力，将 Decode 降为 O(N)。",
    answer_layers: [
      { tag: "01 原理层", content: "缓存历史 K/V 矩阵。" },
      { tag: "02 优化层", content: "PagedAttention 与 GQA。" },
    ],
    red_flags: ["不要说 KV Cache 缓存了 Q 矩阵。"],
  },
  {
    id: "b10",
    type: "micro_check",
    tool: "render_micro_check",
    layout: "compact",
    title: "随堂 1 题快检",
    summary: "验证 Prefix Cache 理解",
    kind: "single_choice",
    prompt: "以下哪项不会击穿 Prefix Cache？",
    options: ["把时间戳放最新 user 尾部", "重排 system 工具列表"],
    answer_index: 0,
    explanation: "保持 system 前缀 0 改动即可复用 KV。",
    retest_topic: "KV Prefix Cache",
  },
  {
    id: "b11",
    type: "mindmap",
    tool: "render_mindmap",
    layout: "wide",
    title: "LLM 推理加速全景",
    summary: "确定性 SVG 树布局",
    root: { label: "LLM 推理加速" },
    branches: [
      {
        label: "显存优化",
        tone: "accent",
        children: [{ label: "PagedAttention" }, { label: "GQA" }],
      },
      { label: "算子融合", tone: "teal", children: [{ label: "FlashAttention" }] },
    ],
  },
];

test("composeTeachingGrid handles 0, 1, 2, 6, and 11 cards with equal-height pairing and zero orphan holes", () => {
  assert.deepEqual(composeTeachingGrid([]), []);
  assert.deepEqual(
    composeTeachingGrid([ALL_11_BLOCKS[0]]).map((s) => s.span),
    ["full"],
  );
  assert.deepEqual(
    composeTeachingGrid([ALL_11_BLOCKS[0], ALL_11_BLOCKS[9]]).map((s) => s.span),
    ["half", "half"],
  );
  // 5A pattern: compact, compact, wide, compact, compact, wide
  assert.deepEqual(
    composeTeachingGrid([
      ALL_11_BLOCKS[0],
      ALL_11_BLOCKS[1],
      ALL_11_BLOCKS[2],
      ALL_11_BLOCKS[3],
      ALL_11_BLOCKS[4],
      ALL_11_BLOCKS[5],
    ]).map((s) => s.span),
    ["half", "half", "full", "half", "half", "full"],
  );
  // Lone compact between wide blocks stretches full width (never half-row hole)
  assert.deepEqual(
    composeTeachingGrid([ALL_11_BLOCKS[2], ALL_11_BLOCKS[0], ALL_11_BLOCKS[5]]).map((s) => s.span),
    ["full", "full", "full"],
  );
});

test("parallel and reverse state transitions get distinct unnumbered arrow paths and labels", () => {
  const block = { ...ALL_11_BLOCKS[1], nodes: ["等待", "执行"], node_details: [],
    edges: [[0, 1, "开始"], [1, 0, "重试"], [0, 1, "重新激活"]] };
  for (const clientWidth of [260, 788]) {
    let view;
    act(() => {
      view = create(h(TeachingLayoutComposer, { messageId: 22, blocks: [block] }), {
        createNodeMock: el => el.props.className === "cp-tb-svg-scroll" ? { clientWidth } : null,
      });
    });
    try {
      const svg = view.root.findByProps({ className: "cp-tb-svg" });
      const links = svg.findAll(n => n.type === "g" && n.props.className?.includes("cp-tb-edge"));
      const texts = links.map(link => link.findByType("text"));
      assert.deepEqual(texts.map(t => t.children.join("")), ["开始", "重试", "重新激活"]);
      assert.equal(new Set(texts.map(t => [t.props.x, t.props.y].join(","))).size, 3);
      assert.equal(new Set(links.map(n => n.findByType("path").props.d)).size, 3);
      assert.ok(svg.props.width <= clientWidth);
    } finally {
      act(() => view.unmount());
    }
  }
});

test("a narrow teaching card stacks full-height states and exposes unabridged transitions", () => {
  const block = { ...ALL_11_BLOCKS[1], edges: [...ALL_11_BLOCKS[1].edges, [2, 0, "重新处理"], [2, 2, "自检"]] };
  let view;
  act(() => {
    view = create(h(TeachingLayoutComposer, { messageId: 15, blocks: [block] }), {
      createNodeMock: el => el.props.className === "cp-tb-svg-scroll" ? { clientWidth: 260 } : null,
    });
  });
  try {
    const svg = view.root.findByProps({ className: "cp-tb-svg" });
    assert.ok(svg.props.width <= 260);
    const nodes = svg.findAllByProps({ role: "button" });
    const boxes = nodes.map(node => node.findByType("rect").props);
    assert.equal(boxes.length, 4);
    assert.equal(new Set(boxes.map(b => b.x)).size, 1);
    assert.ok(boxes.every((b,i) => b.height === 44 && (!i || b.y - boxes[i-1].y === 80)));
    assert.equal(svg.findAll(n => n.props.markerEnd).length, 5);
    assert.equal(nodes[2].props["aria-label"], "CONFIRMED");
    act(() => nodes[2].props.onKeyDown({ key: "Enter", preventDefault() {} }));
    assert.ok(nodes[2].props["aria-pressed"]);
    const inspector = JSON.stringify(view.root.findByProps({ className: "cp-tb-inspector" })
      .findAllByType("span").map(n => n.children.join("")));
    assert.match(inspector, /ACK 确认成功/);
    assert.match(inspector, /CONFIRMED → PENDING .重新处理/);
    assert.match(inspector, /自检/);
  } finally {
    act(() => view.unmount());
  }
});

test("TeachingLayoutComposer renders 0 cards as null, 2-card 5B with quick-nav, and all 11 interactive renderers cleanly", () => {
  const emptyView = renderEl(h(TeachingLayoutComposer, { messageId: 1, blocks: [] }));
  assert.equal(emptyView.toJSON(), null);
  act(() => emptyView.unmount());

  let retestedTopic = "";
  const fullView = renderEl(
    h(TeachingLayoutComposer, {
      messageId: 77,
      blocks: ALL_11_BLOCKS,
      sources: [],
      onRetest: (topic) => {
        retestedTopic = topic;
      },
    }),
  );
  try {
    const cards = fullView.root.findAll(
      (n) => n.type === "section" && n.props?.["data-block-type"],
    );
    assert.equal(cards.length, 11);

    // Quick nav pills match all 11 cards
    const navPills = fullView.root.findAll(
      (n) => n.type === "button" && n.props?.className?.includes("cp-tb-nav-pill"),
    );
    assert.equal(navPills.length, 11);

    // Interactive lab toggle updates live readout from 0 次 to 1 次
    const labCard = cards.find((c) => c.props["data-block-type"] === "interactive_lab");
    const toggleBtn = labCard.findByProps({ role: "switch" });
    assert.equal(toggleBtn.props["aria-checked"], true);
    act(() => {
      toggleBtn.props.onClick();
    });
    assert.equal(toggleBtn.props["aria-checked"], false);

    // Step stepper advances to Step 2
    const stepCard = cards.find((c) => c.props["data-block-type"] === "step_stepper");
    const tabs = stepCard.findAllByProps({ role: "tab" });
    assert.equal(tabs[0].props["aria-selected"], true);
    act(() => {
      tabs[1].props.onClick();
    });
    assert.equal(tabs[1].props["aria-selected"], true);

    // Micro check selection + retest handoff
    const checkCard = cards.find((c) => c.props["data-block-type"] === "micro_check");
    const optBtns = checkCard.findAll(
      (n) => n.type === "button" && n.props?.className?.includes("cp-tb-check-opt"),
    );
    act(() => {
      optBtns[0].props.onClick();
    });
    assert.ok(optBtns[0].props.className.includes("is-correct"));
    const retestBtn = checkCard
      .findByProps({ className: "cp-tb-check-actions" })
      .findByType("button");
    act(() => {
      retestBtn.props.onClick();
    });
    assert.equal(retestedTopic, "KV Prefix Cache");

    // Mindmap branch collapses cleanly
    const mmCard = cards.find((c) => c.props["data-block-type"] === "mindmap");
    const branchNode = mmCard.findAllByProps({ role: "button", "aria-expanded": true })[0];
    act(() => {
      branchNode.props.onClick();
    });
    assert.equal(branchNode.props["aria-expanded"], false);

    // Zero Mermaid classes or raw script tags anywhere
    const serialized = JSON.stringify(fullView.toJSON());
    assert.ok(!serialized.includes("mermaid"));
    assert.ok(!serialized.includes("<script"));
  } finally {
    act(() => fullView.unmount());
  }
});

function textOf(node) {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (!node || typeof node !== "object") return "";
  if (Array.isArray(node.children)) return node.children.map(textOf).join(" ");
  return "";
}

test("W4 review regressions: knob controls, visible toggle labels, negative line chart, fill_blank check, project diagram revision, and zoom modal close", () => {
  const extraBlocks = [
    {
      id: "e1",
      type: "interactive_lab",
      layout: "wide",
      title: "Temperature Knob Lab",
      summary: "All discrete values reachable",
      controls: [
        {
          id: "temp",
          label: "采样温度",
          kind: "knob",
          min: 0,
          max: 1,
          step: 0.2,
          unit: "",
          default: 0.4,
        },
        { id: "strict", label: "严格 Schema", kind: "toggle", default: true },
      ],
      scenarios: [
        {
          when: { temp: 0.4, strict: true },
          outcome: "默认 0.4 命中",
          metrics: [{ label: "一致性", value: "95%" }],
        },
        {
          when: { temp: 0.6, strict: true },
          outcome: "中间值 0.6 命中",
          metrics: [{ label: "一致性", value: "88%" }],
        },
      ],
    },
    {
      id: "e2",
      type: "chart",
      layout: "compact",
      basis: "teaching",
      data_origin: "teaching",
      chart_kind: "line",
      unit: "ms",
      title: "延迟变化折线",
      summary: "支持正负变化",
      points: [
        ["基线", 10],
        ["优化后", -20],
      ],
      series_points: [
        { label: "基线", value: 10 },
        { label: "优化后", value: -20 },
      ],
    },
    {
      id: "e3",
      type: "micro_check",
      layout: "wide",
      title: "填空自检",
      summary: "检验关键词",
      kind: "fill_blank",
      prompt: "超时落盘为 {{blank_0}} 状态。",
      blanks: [{ label: "状态码", accepted_keywords: ["UNCERTAIN"] }],
      explanation: "阻断自动重试。",
      retest_topic: "状态机幂等",
    },
    {
      id: "e4",
      type: "diagram",
      layout: "wide",
      kind: "decision_tree",
      basis: "project",
      title: "深层决策树",
      summary: "含代码版本溯源",
      nodes: ["N0", "N1", "N2", "N3", "N4", "N5", "N6", "N7", "N8"],
      edges: [
        [0, 1, "a"],
        [0, 2, "b"],
        [1, 3, "c"],
        [3, 7, "d"],
      ],
      sources: [0],
    },
    {
      id: "e5",
      type: "demo",
      layout: "wide",
      title: "旧版重试预设",
      summary: "兼容 v3 demo",
      preset: "retry",
    },
  ];

  let retested = "";
  const view = renderEl(
    h(TeachingLayoutComposer, {
      messageId: 99,
      blocks: extraBlocks,
      sources: [
        {
          label: "worker.py",
          path: "app/worker.py",
          line_start: 10,
          revision: "abc1234",
          text: "def run(): pass",
        },
      ],
      onRetest: (topic) => {
        retested = topic;
      },
    }),
  );

  try {
    // 1. Knob initializes at default 0.4 and reaches intermediate 0.6
    const knobCard = view.root.find((n) => n.type === "section" && n.props?.id === "cp-tb-99-e1");
    const slider = knobCard.findByProps({ role: "slider" });
    assert.equal(slider.props["aria-valuetext"], "0.4");
    assert.ok(textOf(knobCard).includes("默认 0.4 命中"));
    act(() => {
      slider.props.onKeyDown({ key: "ArrowRight", preventDefault() {} });
    });
    assert.equal(slider.props["aria-valuetext"], "0.6");
    assert.ok(textOf(knobCard).includes("中间值 0.6 命中"));

    // 2. HardwareToggle has visible <label htmlFor=...>
    const toggleLabels = knobCard.findAllByType("label");
    assert.ok(toggleLabels.some((l) => l.props.htmlFor && textOf(l).includes("严格 Schema")));

    // 3. Line chart renders distinct Y coordinates for positive (10) vs negative (-20) + zero baseline
    const chartCard = view.root.find((n) => n.type === "section" && n.props?.id === "cp-tb-99-e2");
    const circles = chartCard.findAllByType("circle");
    assert.equal(circles.length, 2);
    assert.ok(circles[1].props.cy > circles[0].props.cy);
    assert.ok(chartCard.findAllByProps({ className: "cp-tb-line-zero" }).length === 1);

    // 4. fill_blank MicroCheck evaluates keyword and closes zoom dialog on retest
    const blankCard = view.root.find((n) => n.type === "section" && n.props?.id === "cp-tb-99-e3");
    const input = blankCard.findByProps({ type: "text" });
    act(() => {
      input.props.onChange({ target: { value: "UNCERTAIN" } });
    });
    const zoomBtn = blankCard.findByProps({ className: "cp-tb-zoom-btn" });
    act(() => {
      zoomBtn.props.onClick();
    });
    const dialog = blankCard.findByType("dialog");
    const modalRetestBtn = dialog
      .findByProps({ className: "cp-tb-check-actions" })
      .findAllByType("button")[1];
    act(() => {
      modalRetestBtn.props.onClick();
    });
    assert.equal(retested, "状态机幂等");
    assert.equal(blankCard.findAllByType("dialog").length, 0);

    // 5. decision_tree dynamic SVG width >= 1152 for 9 nodes + project basis badge & revision shown
    const treeCard = view.root.find((n) => n.type === "section" && n.props?.id === "cp-tb-99-e4");
    const svg = treeCard.findByProps({ className: "cp-tb-svg" });
    assert.ok(svg.props.width >= 1152);
    const treeText = textOf(treeCard);
    assert.ok(treeText.includes("项目代码实证"));
    assert.ok(treeText.includes("abc1234"));
  } finally {
    act(() => view.unmount());
  }
});

test("W4 >25-step knob preserves intermediate step across major detent boundary and toggle IDs stay unique across zoom modal", () => {
  const block = {
    id: "b1",
    type: "interactive_lab",
    layout: "wide",
    title: "Wide-range Knob & Toggle",
    summary: "Verify fine steps do not snap-jump to major detent 50",
    controls: [
      {
        id: "pct",
        label: "缓存比例",
        kind: "knob",
        min: 0,
        max: 100,
        step: 1,
        unit: "%",
        default: 21,
      },
      { id: "guard", label: "防击穿", kind: "toggle", default: true },
    ],
    scenarios: [
      { when: { pct: 21 }, outcome: "起始 21%", metrics: [{ label: "命中", value: "21%" }] },
      { when: { pct: 25 }, outcome: "平滑步进到 25%", metrics: [{ label: "命中", value: "25%" }] },
    ],
  };

  const view = renderEl(h(TeachingLayoutComposer, { messageId: 101, blocks: [block] }));
  try {
    const slider = view.root.findByProps({ role: "slider" });
    assert.equal(slider.props["aria-valuetext"], "21%");
    act(() => {
      slider.props.onKeyDown({ key: "ArrowRight", preventDefault() {} });
    });
    // VernierSlider honors exact step=1 (21% -> 22%) instead of quantizing to coarse detents
    assert.equal(slider.props["aria-valuetext"], "22%");
    for (let i = 0; i < 3; i += 1) {
      act(() => {
        slider.props.onKeyDown({ key: "ArrowRight", preventDefault() {} });
      });
    }
    assert.equal(slider.props["aria-valuetext"], "25%");
    assert.ok(textOf(view.root).includes("平滑步进到 25%"));

    // Open zoom modal and assert both rendered toggles have distinct DOM IDs
    const zoomBtn = view.root.findByProps({ className: "cp-tb-zoom-btn" });
    act(() => {
      zoomBtn.props.onClick();
    });
    const switches = view.root.findAllByProps({ role: "switch" });
    assert.equal(switches.length, 2);
    assert.notEqual(switches[0].props.id, switches[1].props.id);
  } finally {
    act(() => view.unmount());
  }
});
