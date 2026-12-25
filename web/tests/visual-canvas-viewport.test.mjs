import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import React from "react";
import { act, create } from "react-test-renderer";
import {
  computeCenteredTransform,
  computeFitTransform,
  computeInlineFitScale,
  formatDisplayLatex,
  parseSvgIntrinsicSize,
  truncateVisualText,
  zoomAroundPoint,
} from "../src/interview/teaching/viewportMath.ts";
import { DiagramCanvas } from "../src/interview/teaching/DiagramCanvas.tsx";
import { TeachingLayoutComposer } from "../src/interview/teaching/TeachingLayoutComposer.tsx";
import { TeachingBlockBody } from "../src/interview/teaching/TeachingRenderers.tsx";

const h = React.createElement;

test("viewportMath: inline fit shrinks wide diagrams to container width and never enlarges narrow ones", () => {
  assert.equal(computeInlineFitScale(1400, 700), 0.5);
  assert.equal(computeInlineFitScale(480, 700), 1);
  assert.equal(computeInlineFitScale(1400, null), 1);
  assert.equal(computeInlineFitScale(5000, 400), 0.2);
});

test("viewportMath: fullscreen fit centers content cleanly and zoomAroundPoint preserves anchor point", () => {
  const fit = computeFitTransform(1600, 400, 1280, 720);
  // Available width 1200 / 1600 = 0.75
  assert.equal(fit.scale, 0.75);
  assert.equal(fit.tx, (1280 - 1600 * 0.75) / 2);
  assert.equal(fit.ty, (720 - 400 * 0.75) / 2);

  // Small diagram scales up gently capped at 1.35
  const smallFit = computeFitTransform(400, 200, 1440, 900);
  assert.equal(smallFit.scale, 1.35);

  // Cursor-anchored zoom keeps exact world point under cursor stationary
  const anchorX = 430;
  const anchorY = 260;
  const worldBeforeX = (anchorX - fit.tx) / fit.scale;
  const worldBeforeY = (anchorY - fit.ty) / fit.scale;
  const zoomed = zoomAroundPoint(fit, 1.8, anchorX, anchorY);
  const worldAfterX = (anchorX - zoomed.tx) / zoomed.scale;
  const worldAfterY = (anchorY - zoomed.ty) / zoomed.scale;
  assert.ok(Math.abs(worldAfterX - worldBeforeX) < 1e-9);
  assert.ok(Math.abs(worldAfterY - worldBeforeY) < 1e-9);

  // Centered 1:1 reset
  const actual = computeCenteredTransform(1000, 400, 1200, 800, 1);
  assert.deepEqual(actual, { scale: 1, tx: 100, ty: 200 });
});

test("viewportMath: parseSvgIntrinsicSize reads viewBox first and ignores percentage widths", () => {
  assert.deepEqual(
    parseSvgIntrinsicSize(`<svg width="100%" viewBox="0 0 1240.4 380.2" xmlns="http://www.w3.org/2000/svg"></svg>`),
    { width: 1241, height: 381 },
  );
  assert.deepEqual(
    parseSvgIntrinsicSize(`<svg width="820px" height="290px"></svg>`),
    { width: 820, height: 290 },
  );
  assert.equal(parseSvgIntrinsicSize(`<svg width="100%" height="auto"></svg>`), null);
});

test("DiagramCanvas auto-fits wide LR flowchart inline, supports LR/TB toggle, and opens interactive fullscreen lightbox", () => {
  const wideBlock = {
    id: "flow-wide",
    type: "diagram",
    layout: "wide",
    basis: "teaching",
    kind: "flow",
    direction: "LR",
    title: "Multi-Stage Agent Pipeline",
    summary: "Wide 6-stage horizontal flow",
    nodes: ["User Query", "Intent Router", "Hybrid Recall", "RRF Fusion", "Reranker", "Answer Grounding"],
    edges: [
      [0, 1, "classify"],
      [1, 2, "dispatch"],
      [2, 3, "k=60"],
      [3, 4, "top-20"],
      [4, 5, "top-6"],
    ],
    node_details: [
      { role: "client", detail: "Natural language question" },
      { role: "decision", detail: "Deterministic intent routing" },
      { role: "db", detail: "BM25 + pgvector HNSW" },
      { role: "service", detail: "Reciprocal rank fusion" },
      { role: "llm", detail: "Cross-encoder reranking" },
      { role: "service", detail: "Citation verification" },
    ],
  };

  let asked = null;
  let dialogShowCalls = 0;
  let dialogCloseCalls = 0;
  let view;
  act(() => {
    view = create(
      h(DiagramCanvas, {
        block: wideBlock,
        selected: 2,
        onSelect: () => {},
        onAskNode: (payload) => {
          asked = payload;
        },
      }),
      {
        createNodeMock: (el) => {
          if (el.props.className === "cp-tb-svg-scroll") return { clientWidth: 560 };
          if (el.type === "dialog") {
            return {
              open: false,
              showModal() {
                this.open = true;
                dialogShowCalls += 1;
              },
              close() {
                this.open = false;
                dialogCloseCalls += 1;
              },
            };
          }
          if (el.props["data-testid"] === "viewport-fullscreen-stage") {
            return {
              clientWidth: 1360,
              clientHeight: 740,
              addEventListener() {},
              removeEventListener() {},
              getBoundingClientRect: () => ({ left: 0, top: 0, width: 1360, height: 740 }),
            };
          }
          return null;
        },
      },
    );
  });

  try {
    // 1. Inline SVG auto-fits into 560px container with zero horizontal overflow
    const inlineSvg = view.root.findByProps({ className: "cp-tb-svg" });
    assert.ok(inlineSvg.props.width <= 560, `Expected inline SVG width <= 560, got ${inlineSvg.props.width}`);
    const inlineFitBtn = view.root.findByProps({ "data-testid": "viewport-inline-fit-btn" });
    assert.match(inlineFitBtn.children.join(""), /%$/);

    // 2. Direction toggle flips LR -> TB and changes badge
    const dirBtn = view.root.findByProps({ "data-testid": "diagram-direction-btn" });
    assert.equal(dirBtn.children.join(""), "切换竖排");
    act(() => {
      dirBtn.props.onClick();
    });
    assert.equal(
      view.root.findByProps({ "data-testid": "diagram-direction-btn" }).children.join(""),
      "切换横排",
    );

    // 3. Open fullscreen lightbox -> renders world transform + floating zoom controls
    const fsBtn = view.root.findByProps({ "data-testid": "diagram-fullscreen-btn" });
    act(() => {
      fsBtn.props.onClick();
    });
    assert.equal(dialogShowCalls, 1);
    const world = view.root.findByProps({ "data-testid": "viewport-world" });
    assert.match(world.props.style.transform, /^translate3d\(/);
    assert.equal(world.props.style.transformOrigin, "top left");

    // 4. Zoom in and reset to 1:1 inside fullscreen
    const zoomInBtn = view.root.findByProps({ "data-testid": "viewport-zoom-in-btn" });
    const reset100Btn = view.root.findByProps({ "data-testid": "viewport-reset-100-btn" });
    const readout = () => view.root.findByProps({ "data-testid": "viewport-zoom-readout" }).children.join("");
    act(() => {
      reset100Btn.props.onClick();
    });
    assert.equal(readout(), "100%");
    act(() => {
      zoomInBtn.props.onClick();
    });
    assert.equal(readout(), "125%");

    // 5. Clicking "Ask AI about node" from fullscreen closes lightbox and fires callback
    const askBtns = view.root.findAllByProps({ "data-testid": "diagram-ask-node-btn" });
    assert.equal(askBtns.length, 2, "Ask node CTA available in both inline and fullscreen footer");
    act(() => {
      askBtns[1].props.onClick();
    });
    assert.equal(dialogCloseCalls, 1);
    assert.equal(asked?.nodeLabel, "Hybrid Recall");
  } finally {
    act(() => view.unmount());
  }
});

test("MindmapView fits narrow container inline, supports collapse-all toggle, and opens unified fullscreen lightbox", () => {
  const mmBlock = {
    id: "mm-1",
    type: "mindmap",
    layout: "wide",
    title: "Agent 系统核心能力",
    summary: "总览导图",
    root: { label: "Agent 系统", detail: "根节点" },
    branches: [
      {
        label: "工具编排",
        tone: "accent",
        children: [{ label: "常量工具集", detail: "保 KV Prefix Cache" }],
      },
      {
        label: "容错机制",
        tone: "pass",
        children: [{ label: "外层预算兜底", detail: "墙钟与 Token 预算" }],
      },
    ],
  };

  let view;
  act(() => {
    view = create(h(TeachingBlockBody, { block: mmBlock, sources: [] }), {
      createNodeMock: (el) => {
        if (el.props.className === "cp-tb-svg-scroll") return { clientWidth: 420 };
        if (el.type === "dialog") {
          return { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
        }
        if (el.props["data-testid"] === "viewport-fullscreen-stage") {
          return {
            clientWidth: 1280,
            clientHeight: 720,
            addEventListener() {},
            removeEventListener() {},
            getBoundingClientRect: () => ({ left: 0, top: 0, width: 1280, height: 720 }),
          };
        }
        return null;
      },
    });
  });

  try {
    const svg = view.root.findByProps({ className: "cp-tb-svg" });
    assert.ok(svg.props.width <= 420, `Mindmap should auto-fit <= 420px, got ${svg.props.width}`);

    const toggleAllBtn = view.root.findByProps({ "data-testid": "mindmap-toggle-all-btn" });
    assert.equal(toggleAllBtn.children.join(""), "全部收起");
    act(() => {
      toggleAllBtn.props.onClick();
    });
    assert.equal(
      view.root.findByProps({ "data-testid": "mindmap-toggle-all-btn" }).children.join(""),
      "全部展开",
    );

    const fsBtn = view.root.findByProps({ "data-testid": "mindmap-fullscreen-btn" });
    act(() => {
      fsBtn.props.onClick();
    });
    const world = view.root.findByProps({ "data-testid": "viewport-world" });
    assert.ok(world);

    // P1-3 regression: manual zoom inside fullscreen must NOT reset when toggling mindmap branches
    const reset100 = view.root.findByProps({ "data-testid": "viewport-reset-100-btn" });
    const zoomIn = view.root.findByProps({ "data-testid": "viewport-zoom-in-btn" });
    act(() => {
      reset100.props.onClick();
    });
    act(() => {
      zoomIn.props.onClick();
    });
    assert.equal(
      view.root.findByProps({ "data-testid": "viewport-zoom-readout" }).children.join(""),
      "125%",
    );
    const fsToggleAll = view.root.findAllByProps({ "data-testid": "mindmap-toggle-all-btn" })[1];
    act(() => {
      fsToggleAll.props.onClick();
    });
    assert.equal(
      view.root.findByProps({ "data-testid": "viewport-zoom-readout" }).children.join(""),
      "125%",
      "Manual fullscreen zoom must be preserved when mindmap height changes",
    );

    // P1-4 regression: native dialog onClose reconciles fullscreen state cleanly
    const dlg = view.root.findByType("dialog");
    act(() => {
      dlg.props.onClose();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "viewport-world" }).length, 0);
  } finally {
    act(() => view.unmount());
  }
});

test("fullscreen gesture machine clears panning on 1->2 pinch, hands off 2->1 smoothly, and ignores Ctrl/Cmd shortcuts", () => {
  const block = {
    id: "g1",
    type: "mindmap",
    layout: "wide",
    title: "Gesture Safety Test",
    summary: "Pointer & modifier chord regression test",
    root: { label: "Root" },
    branches: [{ label: "B1", children: [{ label: "L1" }] }],
  };

  let view;
  act(() => {
    view = create(h(TeachingBlockBody, { block, sources: [] }), {
      createNodeMock: (el) => {
        if (el.props.className === "cp-tb-svg-scroll") return { clientWidth: 600 };
        if (el.type === "dialog") {
          return { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
        }
        if (el.props["data-testid"] === "viewport-fullscreen-stage") {
          return {
            clientWidth: 1000,
            clientHeight: 600,
            addEventListener() {},
            removeEventListener() {},
            setPointerCapture() {},
            hasPointerCapture: () => false,
            releasePointerCapture() {},
            getBoundingClientRect: () => ({ left: 0, top: 0, width: 1000, height: 600 }),
          };
        }
        return null;
      },
    });
  });

  try {
    act(() => {
      view.root.findByProps({ "data-testid": "mindmap-fullscreen-btn" }).props.onClick();
    });
    const stage = () => view.root.findByProps({ "data-testid": "viewport-fullscreen-stage" });

    // Start 1-finger drag -> enters panning
    act(() => {
      stage().props.onPointerDown({ pointerId: 1, pointerType: "touch", button: 0, buttons: 1, clientX: 200, clientY: 200 });
      stage().props.onPointerMove({ pointerId: 1, pointerType: "touch", button: 0, buttons: 1, clientX: 240, clientY: 220 });
    });
    assert.equal(stage().props["data-panning"], "true");

    // 2nd finger down -> enters pinch and clears data-panning
    act(() => {
      stage().props.onPointerDown({ pointerId: 2, pointerType: "touch", button: 0, buttons: 1, clientX: 400, clientY: 220 });
    });
    assert.equal(stage().props["data-panning"], "false");

    // Lift 2nd finger -> smoothly hands back to 1-finger panning on pointer 1
    act(() => {
      stage().props.onPointerUp({ pointerId: 2, pointerType: "touch", clientX: 400, clientY: 220 });
    });
    assert.equal(stage().props["data-panning"], "true");

    // Lift remaining finger -> panning ends cleanly
    act(() => {
      stage().props.onPointerUp({ pointerId: 1, pointerType: "touch", clientX: 240, clientY: 220 });
    });
    assert.equal(stage().props["data-panning"], "false");

    // Mouse move with buttons=0 after uncaptured pointer leaves never sticks panning
    act(() => {
      stage().props.onPointerDown({ pointerId: 9, pointerType: "mouse", button: 0, buttons: 1, clientX: 300, clientY: 300 });
      stage().props.onPointerMove({ pointerId: 9, pointerType: "mouse", button: 0, buttons: 0, clientX: 350, clientY: 350 });
    });
    assert.equal(stage().props["data-panning"], "false");
  } finally {
    act(() => view.unmount());
  }
});

test("teaching.css visual viewport contract: 100vw x 100dvh fullscreen, dark dot-grid, zero undefined --cp-accent", async () => {
  const [css, studyPaneCss, proseCss] = await Promise.all([
    readFile(new URL("../src/interview/teaching/teaching.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/study-pane/studyPane.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/kit/unifiedProse.css", import.meta.url), "utf8"),
  ]);
  assert.match(css, /\.cp-tb-dagre-dialog\s*\{[\s\S]{0,140}100dvh/);
  assert.match(css, /\.cp-vp-stage\s*\{[\s\S]*touch-action:\s*none/);
  assert.match(css, /\[data-interview-theme="dark"\]\s+\.cp-vp-stage/);
  assert.doesNotMatch(css, /var\(--cp-accent\)/);
  assert.doesNotMatch(studyPaneCss, /var\(--cp-accent\)/);
  // Retired legacy flexbox formula trap; table fits 100% by default unless wide
  assert.doesNotMatch(css, /\.cp-tb-formula-stage\s*\{/);
  assert.match(css, /\.cp-tb-table\s*\{[\s\S]{0,80}width:\s*100%/);
  assert.match(css, /\.cp-tb-table\[data-wide-table="true"\]\s*\{[\s\S]{0,80}width:\s*max-content/);
  assert.match(css, /\.cp-tb-code-line\s*\{[\s\S]{0,120}width:\s*max-content/);
  assert.match(css, /@container\s*\(max-width:\s*560px\)/);
  assert.match(css, /\.cp-tb-dialog-body\s*\{[\s\S]{0,120}container-type:\s*inline-size/);
  assert.match(css, /\.cp-tb-svg-scroll\[data-fit-mode="fit"\]\s*\{[\s\S]{0,120}justify-content:\s*safe center/);
  assert.match(css, /\.cp-tb-svg-scroll\[data-fit-mode="fit"\]\s*>\s*\*\s*\{[\s\S]{0,60}flex-shrink:\s*0/);
  assert.doesNotMatch(css, /word-break:\s*keep-all/);
  assert.doesNotMatch(proseCss, /word-break:\s*keep-all/);
  assert.match(studyPaneCss, /\.cp-study-reader-scroll\s*\{[\s\S]{0,120}overflow-x:\s*hidden/);
  assert.match(studyPaneCss, /@container\s*\(max-width:\s*660px\)/);
  assert.match(proseCss, /\.cp-figure-stage\s*\{[\s\S]{0,120}justify-content:\s*safe center/);
});

test("viewportMath: formatDisplayLatex stacks multi-equation lines and preserves nested delimiters", () => {
  const ragLatex =
    "\\text{BM25}(q, d) = \\sum_{t \\in q} \\ln\\left(1 + \\frac{N - df_t + 0.5}{df_t + 0.5}\\right) \\cdot \\frac{tf \\cdot (k_1 + 1)}{tf + k_1\\left(1 - b + b\\frac{dl}{\\text{avgdl}}\\right)}, \\quad S_{\\text{RRF}} = \\frac{w_b}{k + r_b^{(d)} + 0.25i} + \\frac{w_d}{k + r_d^{(d)} + 0.25i}, \\quad S_{\\text{final}} = p_{\\text{eff}} + 0.10 \\cdot \\text{rrf\\_norm}";
  const formatted = formatDisplayLatex(ragLatex);
  assert.ok(formatted.startsWith("\\begin{gathered}"));
  assert.ok(formatted.endsWith("\\end{gathered}"));
  assert.equal(formatted.split("\\\\[10pt]").length, 3);

  // Nested commas inside parentheses, half-open \left[...\right), \{...\}, and \langle...\rangle must never split
  const nested = "P(A, B) = \\frac{P(A \\cap B)}{P(B)} \\cdot \\mathbb{I}\\left[x \\in [0, 1)\\right]";
  assert.equal(formatDisplayLatex(nested), nested);
  const setBuilder = "S = \\{ x \\in \\mathbb{R} \\mid x = \\frac{1}{n}, y = \\frac{2}{n} \\}";
  assert.equal(formatDisplayLatex(setBuilder), setBuilder);
  const angleTuple = "z = \\langle a = \\frac{1}{2}, b = \\frac{3}{4} \\rangle";
  assert.equal(formatDisplayLatex(angleTuple), angleTuple);

  // \left. / \left\{ / \leftarrow / % comments / \begin {env} / trailing comma must stay safe
  const leftDot = "f(x) = \\left\\{ a = \\frac{1}{2}, b = \\frac{3}{4} \\right.";
  assert.equal(formatDisplayLatex(leftDot), leftDot);
  const leftArrow = "x \\leftarrow \\frac{1}{2}, \\quad y = \\frac{3}{4} + \\frac{5}{6}";
  assert.ok(formatDisplayLatex(leftArrow).startsWith("\\begin{gathered}") === false); // \leftarrow is not a split relation
  const commented = "a = \\frac{1}{2} % note, b = \\frac{3}{4}";
  assert.equal(formatDisplayLatex(commented), commented);
  const spacedBegin = "\\begin {cases} a = \\frac{1}{2}, b = \\frac{3}{4} \\end {cases}";
  assert.equal(formatDisplayLatex(spacedBegin), spacedBegin);
  const trailingComma = "a = \\frac{1}{2} + \\frac{1}{3} + \\frac{1}{4},";
  assert.equal(formatDisplayLatex(trailingComma), trailingComma);

  // Short parameter pair stays single-line; explicit \\ or \begin{} stays untouched
  assert.equal(formatDisplayLatex("k_1 = 1.2, b = 0.75"), "k_1 = 1.2, b = 0.75");
  const alreadyAligned = "\\begin{aligned} a &= b \\\\ c &= d \\end{aligned}";
  assert.equal(formatDisplayLatex(alreadyAligned), alreadyAligned);

  // CJK-aware visual text truncation
  assert.equal(truncateVisualText("短标题", 10), "短标题");
  assert.ok(truncateVisualText("超长中文标题在思维导图节点内不应溢出边界", 10).endsWith("…"));
});

test("FormulaBreakdownView uses VisualCanvasViewport, formats inline code chips, and avoids duplicate composer zoom button", () => {
  const formulaBlock = {
    id: "rag-formula",
    type: "formula_breakdown",
    layout: "wide",
    title: "Hybrid RAG v2 三段核心打分公式",
    summary: "BM25 + RRF + Rerank",
    latex:
      "\\text{BM25}(q, d) = \\sum_{t \\in q} \\ln\\left(1 + \\frac{N - df_t + 0.5}{df_t + 0.5}\\right) \\cdot \\frac{tf \\cdot (k_1 + 1)}{tf + k_1(1 - b + b\\frac{dl}{\\text{avgdl}})}, \\quad S_{\\text{RRF}} = \\frac{w_b}{k + r_b^{(d)} + 0.25i} + \\frac{w_d}{k + r_d^{(d)} + 0.25i}, \\quad S_{\\text{final}} = p_{\\text{eff}} + 0.10 \\cdot \\text{rrf\\_norm}",
    terms: [
      {
        symbol: "k1 = 1.2, b = 0.75",
        title: "词频饱和度与长度归一化",
        explanation: "`k1=1.2` 让同一词出现 10 次收益趋近上限，`b=0.75` 对超长子块施加惩罚。",
        tone: "accent",
      },
      {
        symbol: "p_eff + 0.10 * rrf_norm",
        title: "交叉编码器校准分与拒答门槛",
        explanation: "主排序由 `Qwen3-Reranker-4B` 主导，若 `max(p_eff) < 0.50` 直接拒答。",
        tone: "pass",
      },
    ],
    footnote: "参数出处：`server/app/ai/rag/bm25_and_hnsw.py:24-53`",
  };

  let view;
  act(() => {
    view = create(h(TeachingLayoutComposer, { messageId: 91, blocks: [formulaBlock] }), {
      createNodeMock: (el) => {
        if (el.props.className === "cp-tb-svg-scroll") return { clientWidth: 620 };
        if (el.props.className === "cp-tb-katex-box") {
          return { scrollWidth: 740, offsetWidth: 740, scrollHeight: 220, offsetHeight: 220 };
        }
        if (el.type === "dialog") {
          return { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
        }
        if (el.props["data-testid"] === "viewport-fullscreen-stage") {
          return {
            clientWidth: 1280,
            clientHeight: 720,
            addEventListener() {},
            removeEventListener() {},
            getBoundingClientRect: () => ({ left: 0, top: 0, width: 1280, height: 720 }),
          };
        }
        return null;
      },
    });
  });

  try {
    assert.ok(view.root.findByProps({ "data-testid": "formula-canvas" }));
    // Composer suppresses legacy "放大" button when built-in viewport handles fullscreen
    assert.equal(view.root.findAllByProps({ className: "cp-tb-zoom-btn" }).length, 0);

    // Inline backtick code spans rendered as <code> chips without raw backticks
    const codeChips = view.root.findAllByProps({ className: "cp-tb-inline-code" });
    assert.ok(codeChips.some((c) => c.children.join("") === "k1=1.2"));
    assert.ok(codeChips.some((c) => c.children.join("") === "Qwen3-Reranker-4B"));
    assert.ok(codeChips.some((c) => c.children.join("") === "server/app/ai/rag/bm25_and_hnsw.py:24-53"));

    // Open fullscreen -> active term detail renders in docked footer and updates on pill click
    act(() => {
      view.root.findByProps({ "data-testid": "formula-fullscreen-btn" }).props.onClick();
    });
    const collectText = (node) => {
      if (typeof node === "string" || typeof node === "number") return String(node);
      if (!node || typeof node !== "object") return "";
      if (Array.isArray(node.children)) return node.children.map(collectText).join(" ");
      return "";
    };
    const detailText = () =>
      collectText(view.root.findByProps({ className: "cp-vp-formula-detail" }));
    assert.match(detailText(), /词频饱和度与长度归一化/);
    const fsTabs = view.root
      .findByProps({ className: "cp-vp-dialog-foot" })
      .findAllByProps({ role: "tab" });
    act(() => {
      fsTabs[1].props.onClick();
    });
    assert.match(detailText(), /交叉编码器校准分与拒答门槛/);
  } finally {
    act(() => view.unmount());
  }
});

test("TableView keeps <=5-column tables fluid without data-wide-table and flags >=6-column tables wide", () => {
  const fourCol = {
    id: "tbl-4",
    type: "table",
    layout: "wide",
    title: "四列对比",
    summary: "桌面端无需左右滚动",
    columns: ["方案", "检索延迟", "召回率", "适用场景"],
    rows: [["Hybrid RAG v2", "38 ms", "94.2%", "配合 `bm25_and_hnsw.py` 双路融合"]],
    highlight_row: 0,
    verdict: "优先开启 `RRF` 融合。",
  };
  const sixCol = {
    id: "tbl-6",
    type: "table",
    layout: "wide",
    title: "六列全指标",
    summary: "超宽对比表允许横向滚动",
    columns: ["版本", "P50", "P95", "Recall@5", "MRR", "备注"],
    rows: [["v2", "32 ms", "78 ms", "0.94", "0.88", "生产默认"]],
  };

  let v4;
  let v6;
  act(() => {
    v4 = create(h(TeachingBlockBody, { block: fourCol, sources: [] }));
    v6 = create(h(TeachingBlockBody, { block: sixCol, sources: [] }));
  });
  try {
    const t4 = v4.root.findByProps({ className: "cp-tb-table" });
    assert.equal(t4.props["data-wide-table"], undefined);
    assert.equal(t4.props["data-many-cols"], "true");
    const chips4 = v4.root.findAllByProps({ className: "cp-tb-inline-code" });
    assert.ok(chips4.some((c) => c.children.join("") === "bm25_and_hnsw.py"));
    assert.ok(chips4.some((c) => c.children.join("") === "RRF"));

    const t6 = v6.root.findByProps({ className: "cp-tb-table" });
    assert.equal(t6.props["data-wide-table"], "true");
    assert.equal(t6.props["data-many-cols"], "true");
  } finally {
    act(() => {
      v4.unmount();
      v6.unmount();
    });
  }
});

test("FormulaBreakdownView and TableView handle empty/numeric LLM payloads gracefully", () => {
  const emptyFormula = {
    id: "f-empty",
    type: "formula_breakdown",
    layout: "wide",
    title: "无符号公式",
    summary: "",
    latex: "E = mc^2",
    terms: [],
  };
  const edgeTable = {
    id: "tbl-edge",
    type: "table",
    layout: "wide",
    title: "空列与数值兜底",
    summary: "",
    columns: ["指标", "数值"],
    rows: [[100, 0.94]],
  };

  let vf;
  let vt;
  act(() => {
    vf = create(h(TeachingBlockBody, { block: emptyFormula, sources: [] }));
    vt = create(h(TeachingBlockBody, { block: edgeTable, sources: [] }));
  });
  try {
    assert.ok(vf.root.findByProps({ "data-testid": "formula-canvas" }));
    assert.equal(vf.root.findAllByProps({ className: "cp-tb-term-grid" }).length, 0);
    assert.ok(vt.root.findByProps({ className: "cp-tb-table" }));
  } finally {
    act(() => {
      vf.unmount();
      vt.unmount();
    });
  }
});

test("FormulaBreakdownView renders LaTeX term symbols via inline KaTeX and preserves plain/snake_case/unsafe symbols as text", async () => {
  const reactBudgetBlock = {
    id: "react-budget-formula",
    type: "formula_breakdown",
    layout: "wide",
    title: "Bounded ReAct 预算公式",
    summary: "外层墙钟与收尾预算",
    latex:
      "T_{\\text{tool}}^{(k)} = \\min(T_{\\text{decl}}, T_{\\text{per\\_tool}}, \\max(0.001, D_{\\text{wall}} - t_{\\text{now}}))",
    terms: [
      {
        symbol: "D_{\\text{wall}} - t_{\\text{now}}",
        title: "剩余墙钟",
        explanation: "距离截止时间的剩余预算。",
        tone: "accent",
      },
      {
        symbol: "T_{\\text{decl}},\\, T_{\\text{per\\_tool}}",
        title: "声明与单次上限",
        explanation: "工具静态声明与全局单次调用阈值。",
        tone: "teal",
      },
      {
        symbol: "$W_{\\max} \\le 90\\text{s}$",
        title: "常规收尾窗口",
        explanation: "短任务按比例保留收尾预算。",
        tone: "amber",
      },
      {
        symbol: "QK^T",
        title: "内积相关性",
        explanation: "简洁上标数学表达式。",
        tone: "accent",
      },
      {
        symbol: "d_k",
        title: "单字符下标",
        explanation: "数学单字符下标应渲染为 KaTeX。",
        tone: "teal",
      },
      {
        symbol: "$$x^2 + y^2$$",
        title: "双美元定界符",
        explanation: "剥离外层双美元后渲染行内公式。",
        tone: "accent",
      },
      {
        symbol: "\\(W_q\\)",
        title: "括号定界符",
        explanation: "剥离外层 \\(...\\) 后渲染行内公式。",
        tone: "teal",
      },
      {
        symbol: "\\[\\alpha + \\beta\\]",
        title: "方括号定界符",
        explanation: "剥离外层 \\[...\\] 后渲染行内公式。",
        tone: "amber",
      },
      {
        symbol: "p_eff + 0.10 * rrf_norm",
        title: "代码标识符表达",
        explanation: "含 snake_case 标识符应保留纯文本而不拆分下标。",
        tone: "rose",
      },
      {
        symbol: "T^(k)",
        title: "ASCII 括号上标",
        explanation: "非花括号多字符上标不应被 KaTeX 拆成错误下标/基线。",
        tone: "amber",
      },
      {
        symbol: "2^10",
        title: "ASCII 多位指数",
        explanation: "2^10 不应被误渲染为 2^1 0。",
        tone: "amber",
      },
      {
        symbol: "10^-3",
        title: "ASCII 负指数",
        explanation: "10^-3 不应被误渲染为 10^- 3。",
        tone: "amber",
      },
      {
        symbol: "k1 = 1.2",
        title: "普通参数文本",
        explanation: "无 LaTeX 语法的普通文本保持原样。",
        tone: "accent",
      },
      {
        symbol: "$a$, $b$",
        title: "多段美元符号",
        explanation: "多段美元包裹不做错误剥离，安全回退纯文本。",
        tone: "accent",
      },
      {
        symbol: "\\href{javascript:alert(1)}{click}",
        title: "危险宏回退",
        explanation: "危险 LaTeX 宏必须拦截并安全回退纯文本。",
        tone: "rose",
      },
      {
        symbol: "\\frac{1",
        title: "非法语法回退",
        explanation: "畸形 LaTeX 不应出现红字错误块。",
        tone: "amber",
      },
      {
        symbol: 42,
        title: "数值载荷兜底",
        explanation: "非字符串数值载荷应安全显示而不抛异常。",
        tone: "teal",
      },
      {
        symbol: null,
        title: "空值载荷兜底",
        explanation: "null 符号应安全渲染。",
        tone: "teal",
      },
    ],
  };

  let view;
  act(() => {
    view = create(h(TeachingBlockBody, { block: reactBudgetBlock, sources: [] }));
  });
  try {
    const pills = view.root.findAllByProps({ role: "tab" });
    assert.equal(pills.length, reactBudgetBlock.terms.length);
    const cardSyms = view.root.findAll((node) => {
      const cls = String(node.props?.className ?? "");
      return node.type === "span" && cls.split(/\s+/).includes("cp-tb-term-sym");
    });
    assert.equal(cardSyms.length, reactBudgetBlock.terms.length);

    const katexHtmlOf = (container) => {
      const nodes = container.findAll(
        (n) => typeof n.props?.dangerouslySetInnerHTML?.__html === "string",
      );
      return nodes.length > 0 ? nodes[0].props.dangerouslySetInnerHTML.__html : null;
    };

    const plainTextOf = (container) => {
      const collect = (node) => {
        if (typeof node === "string" || typeof node === "number") return String(node);
        if (!node || typeof node !== "object") return "";
        if (Array.isArray(node.children)) return node.children.map(collect).join("");
        return "";
      };
      return collect(container);
    };

    // Indices 0..7: LaTeX symbols rendered via KaTeX in both pills and card badges
    for (const idx of [0, 1, 2, 3, 4, 5, 6, 7]) {
      const pillHtml = katexHtmlOf(pills[idx]);
      const cardHtml = katexHtmlOf(cardSyms[idx]);
      assert.ok(pillHtml && pillHtml.includes('class="katex"'), `pill[${idx}] should render KaTeX`);
      assert.ok(cardHtml && cardHtml.includes('class="katex"'), `card[${idx}] should render KaTeX`);
      assert.ok(!pillHtml.includes("katex-error"), `pill[${idx}] should not render KaTeX error`);
    }
    assert.ok(katexHtmlOf(pills[0]).includes("wall"));
    assert.ok(katexHtmlOf(pills[1]).includes("per_tool"));
    assert.ok(katexHtmlOf(pills[2]).includes("90"));
    assert.ok(!katexHtmlOf(pills[2]).includes("$"), "outer $ delimiters should be stripped");
    assert.ok(!katexHtmlOf(pills[5]).includes("$"), "outer $$ delimiters should be stripped");

    // Indices 8..17: snake_case, ASCII multi-char superscripts, plain text, multi-$, dangerous macro, malformed LaTeX, numeric/null stay plain text
    for (const idx of [8, 9, 10, 11, 12, 13, 14, 15, 16, 17]) {
      assert.equal(katexHtmlOf(pills[idx]), null, `pill[${idx}] must stay plain text`);
      assert.equal(katexHtmlOf(cardSyms[idx]), null, `card[${idx}] must stay plain text`);
      const expectedText =
        reactBudgetBlock.terms[idx].symbol == null ? "" : String(reactBudgetBlock.terms[idx].symbol);
      assert.equal(plainTextOf(pills[idx]), expectedText, `pill[${idx}] fallback text mismatch`);
      assert.equal(plainTextOf(cardSyms[idx]), expectedText, `card[${idx}] fallback text mismatch`);
    }

    const css = await readFile(
      new URL("../src/interview/teaching/teaching.css", import.meta.url),
      "utf8",
    );
    assert.match(css, /\.cp-tb-term-pill\s+\.katex/);
    assert.match(css, /\.cp-tb-term-sym\s+\.katex/);
    assert.match(css, /\.cp-tb-term-pill\s+\.cp-tb-term-katex/);
  } finally {
    act(() => view.unmount());
  }
});
