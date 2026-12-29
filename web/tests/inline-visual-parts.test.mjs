import assert from "node:assert/strict";
import test from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { ChatMessageThread } from "../src/interview/chat/ChatMessageThread.tsx";
import { POST_PROSE_BLOCK_TYPES } from "../src/interview/chat/chatWorkspaceHelpers.ts";
import { InlineReferenceCard } from "../src/interview/chat/InlineReferenceCard.tsx";
import { formatReplySegment } from "../src/interview/chat/replyPresentation.ts";
import {
  buildMessageRenderPlan,
  createStreamAccumulator,
  holdBackPartialVisualAnchor,
  reduceStreamWireFrame,
  stripInlineVisualAnchors,
} from "../src/interview/chat/streamPartsReducer.ts";
import { setLocale } from "../src/i18n.ts";

const LAYERED_BLOCK = {
  id: "b1",
  type: "diagram",
  tool: "render_visual",
  layout: "wide",
  kind: "layered_architecture",
  basis: "teaching",
  title: "4-Zone 上下文分层",
  summary: "按变更频率从低到高排四层。",
  layers: [
    {
      level: "1",
      label: "Zone1 全局静态",
      tone: "accent",
      nodes: [{ label: "系统指令与人设", detail: "字节级冻结" }],
    },
    {
      level: "2",
      label: "Zone2 租户静态",
      tone: "teal",
      nodes: [{ label: "租户知识与规范", detail: "带租户隔离键" }],
    },
  ],
  edges: [],
  sources: [],
};

const FUSE_DIAGRAM_BLOCK = {
  id: "b1",
  type: "diagram",
  tool: "render_visual",
  layout: "wide",
  kind: "architecture",
  basis: "teaching",
  title: "五道物理闸 → 统一收口出口",
  summary: "五道闸各自守护独立物理量并汇入统一收口。",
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

const TABLE_BLOCK = {
  id: "b2",
  type: "table",
  tool: "render_visual",
  layout: "compact",
  title: "三类缓存语义对比",
  summary: "对比三类缓存语义。",
  columns: ["类型", "读取折扣"],
  rows: [
    ["A 显式断点", "0.1x"],
    ["B 隐式前缀", "0.5x"],
  ],
};

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function makeThreadProps(messages) {
  return {
    messages,
    sessionId: 19,
    session: { id: 19, title: "模拟考试复盘", status: "active", active_mode: "free", context: {}, messages },
    english: false,
    isMobileViewport: false,
    isDeveloper: false,
    canInspectPrompt: false,
    busy: false,
    unavailable: false,
    generating: messages.find((m) => m.status === "generating"),
    selectedModel: null,
    presentMessage: (msg) => ({
      citations: msg.sources ?? [],
      text: formatReplySegment(stripInlineVisualAnchors(msg.content || "", msg.status === "generating"), msg, msg.sources, false),
    }),
    pressure: "medium",
    updatePressure: () => {},
    interruptEnabled: false,
    updateInterruptEnabled: () => {},
    copiedMessageId: null,
    copyFailedMessageId: null,
    audioMessageId: null,
    speakingMessageId: null,
    ttsState: { playing: false, degradedToBrowser: false, failure: null },
    isImportParseFailure: () => false,
    open: () => {},
    renderPanel: () => null,
    pickQuestion: () => {},
    sendMessage: async () => true,
    changeReply: async () => {},
    copyReplyText: async () => {},
    handleToggleMessageTts: () => {},
    handleStartBattlegroundMock: () => {},
    dispatchChatClientEffects: () => {},
    openInspector: () => {},
    navigate: () => {},
    refresh: async () => {},
  };
}

test("reduceStreamWireFrame streams inline visual parts immediately and resolves sliced content refs on done", () => {
  const seg1 = "收到。第 1 题复盘完成。\n\n第 2 题我用一张分层图立住骨架：";
  const seg2 = "接着第2题讲。上面分层图是骨架，正文补齐三块机制。";
  const fullContent = `${seg1}\n\n${seg2}`;

  let acc = createStreamAccumulator({ id: 501, attempt: 1, status: "generating" });
  ({ next: acc } = reduceStreamWireFrame(acc, {
    type: "part_start",
    seq: 1,
    id: 501,
    attempt: 1,
    part: { id: "text:r3", kind: "text", round: 3, status: "streaming", text: seg1 },
  }));
  const visStep = reduceStreamWireFrame(acc, {
    type: "part_start",
    seq: 2,
    id: 501,
    attempt: 1,
    part: {
      id: "visual:b1",
      kind: "visual",
      round: 3,
      status: "done",
      block_id: "b1",
      block_type: "diagram",
      block: LAYERED_BLOCK,
    },
  });
  acc = visStep.next;
  assert.equal(visStep.event.blocks?.length, 1);
  assert.equal(visStep.event.blocks?.[0].id, "b1");

  const tailStep = reduceStreamWireFrame(acc, {
    type: "part_start",
    seq: 3,
    id: 501,
    attempt: 1,
    part: { id: "text:r4", kind: "text", round: 4, status: "streaming", text: seg2 },
  });
  acc = tailStep.next;
  assert.equal(tailStep.event.content, fullContent);

  const doneStep = reduceStreamWireFrame(acc, {
    type: "done",
    seq: 4,
    id: 501,
    attempt: 1,
    status: "completed",
    content: fullContent,
    blocks: [LAYERED_BLOCK],
    parts: [
      { id: "text:r3", kind: "text", round: 3, status: "done", ref: "content", start: 0, end: seg1.length },
      { id: "visual:b1", kind: "visual", round: 3, status: "done", block_id: "b1", block_type: "diagram" },
      { id: "text:r4", kind: "text", round: 4, status: "done", ref: "content", start: seg1.length + 2, end: fullContent.length },
    ],
  });
  assert.equal(doneStep.event.blocks?.length, 1);
  const textParts = (doneStep.event.parts ?? []).filter((p) => p.kind === "text");
  assert.equal(textParts[0].text, seg1);
  assert.equal(textParts[1].text, seg2);
});

test("ChatMessageThread renders layered diagram inline between Q2 intro and Q2 continuation both while streaming and after reload", async () => {
  setLocale("zh-CN");
  const seg1 = "收到。我先核对了考试记录。\n\n第 2 题：这题的标准方案我用一张分层图立住骨架：";
  const seg2 = "接着第2题讲。上面分层图是骨架，正文补齐三块机制。";
  const fullContent = `${seg1}\n\n${seg2}`;

  const streamingMsg = {
    id: 801,
    role: "assistant",
    agent_role: "coach",
    request_id: "req-801",
    status: "generating",
    attempt: 1,
    content: fullContent,
    blocks: [LAYERED_BLOCK],
    parts: [
      { id: "text:r3", kind: "text", round: 3, status: "done", text: seg1 },
      { id: "visual:b1", kind: "visual", round: 3, status: "done", block_id: "b1", block_type: "diagram", block: LAYERED_BLOCK },
      { id: "text:r4", kind: "text", round: 4, status: "streaming", text: seg2 },
    ],
    sources: [],
  };

  const persistedMsg = {
    ...streamingMsg,
    status: "completed",
    parts: [
      { id: "text:r3", kind: "text", round: 3, status: "done", ref: "content", start: 0, end: seg1.length },
      { id: "visual:b1", kind: "visual", round: 3, status: "done", block_id: "b1", block_type: "diagram" },
      { id: "text:r4", kind: "text", round: 4, status: "done", ref: "content", start: seg1.length + 2, end: fullContent.length },
    ],
  };

  for (const [label, msg] of [
    ["streaming", streamingMsg],
    ["persisted", persistedMsg],
  ]) {
    let view;
    try {
      await act(async () => {
        view = create(h(ChatMessageThread, makeThreadProps([msg])));
      });
      const renderedText = collectText(view.toJSON());
      const introIdx = renderedText.indexOf("这题的标准方案我用一张分层图立住骨架：");
      const diagramIdx = renderedText.indexOf("4-Zone 上下文分层");
      const contIdx = renderedText.indexOf("接着第2题讲。上面分层图是骨架");
      assert.ok(introIdx >= 0 && diagramIdx >= 0 && contIdx >= 0, `${label}: all three sections must render`);
      assert.ok(
        introIdx < diagramIdx && diagramIdx < contIdx,
        `${label}: layered diagram must render inline between intro (${introIdx}) and continuation (${contIdx}), got diagram at ${diagramIdx}`,
      );
    } finally {
      if (view) await act(async () => view.unmount());
    }
  }
});

test("Scheme B silent-tool-round visual part + [[visual:b1]] anchor places diagram at exact paragraph instead of pinning at top", async () => {
  setLocale("zh-CN");
  const fullContent =
    "五道闸各量一个互不相关的物理量，最后汇入同一个收口出口：\n\n" +
    "[[visual:b1]]\n\n" +
    "结合上图，把三条因果链讲透——这正是第 3 题评分细则里你缺的三块。";

  const streamingMsg = {
    id: 901,
    role: "assistant",
    agent_role: "coach",
    request_id: "req-901",
    status: "generating",
    attempt: 1,
    content: fullContent,
    blocks: [FUSE_DIAGRAM_BLOCK],
    parts: [
      // Reasoning model emitted visual in silent round 2 BEFORE round 4 wrote prose!
      { id: "thought:r1", kind: "thought", round: 1, status: "done", title: "分析", text: "先画图再讲透因果链" },
      { id: "visual:b1", kind: "visual", round: 2, status: "done", block_id: "b1", block_type: "diagram", block: FUSE_DIAGRAM_BLOCK },
      { id: "text:r4", kind: "text", round: 4, status: "streaming", text: fullContent },
    ],
    sources: [],
  };

  const persistedMsg = {
    ...streamingMsg,
    status: "completed",
    parts: [
      { id: "thought:r1", kind: "thought", round: 1, status: "done", title: "分析", text: "先画图再讲透因果链" },
      { id: "visual:b1", kind: "visual", round: 2, status: "done", block_id: "b1", block_type: "diagram" },
      { id: "text:r4", kind: "text", round: 4, status: "done", ref: "content" },
    ],
  };

  for (const [label, msg] of [
    ["streaming-anchored", streamingMsg],
    ["persisted-anchored", persistedMsg],
  ]) {
    let view;
    try {
      await act(async () => {
        view = create(h(ChatMessageThread, makeThreadProps([msg])));
      });
      const renderedText = collectText(view.toJSON());
      const leadIdx = renderedText.indexOf("最后汇入同一个收口出口：");
      const diagramIdx = renderedText.indexOf("五道物理闸 → 统一收口出口");
      const afterIdx = renderedText.indexOf("结合上图，把三条因果链讲透");
      assert.ok(leadIdx >= 0 && diagramIdx >= 0 && afterIdx >= 0, `${label}: lead, diagram, and follow-up must render`);
      assert.ok(
        leadIdx < diagramIdx && diagramIdx < afterIdx,
        `${label}: diagram must splice at [[visual:b1]] (${leadIdx} < ${diagramIdx} < ${afterIdx})`,
      );
      assert.equal(renderedText.includes("[[visual:b1]]"), false, `${label}: raw anchor token must never leak to UI`);
    } finally {
      if (view) await act(async () => view.unmount());
    }
  }
});

test("buildMessageRenderPlan handles duplicate/dangling anchors, fenced code preservation, partial streaming tail, and legacy fallback", () => {
  // 1. Streaming partial anchor tail holdback
  assert.equal(holdBackPartialVisualAnchor("最后汇入收口：\n\n[[visual:b1"), "最后汇入收口：\n\n");
  assert.equal(holdBackPartialVisualAnchor("最后汇入收口：\n\n[[vis"), "最后汇入收口：\n\n");
  assert.equal(holdBackPartialVisualAnchor("普通文本 [0] 正常"), "普通文本 [0] 正常");

  // 2. Duplicate, unknown, and fenced-code literal [[visual:...]] handling
  const fencedContent = [
    "先看机制：",
    "",
    "[[visual:b1]]",
    "",
    "重复锚点应静默剥离：",
    "[[visual:b1]]",
    "",
    "不存在的锚点也应剥离：",
    "[[visual:b99]]",
    "",
    "```markdown",
    "[[visual:b1]]",
    "[[visual:b99]]",
    "```",
    "",
    "结论收口。",
  ].join("\n");

  const fencedPlan = buildMessageRenderPlan(
    {
      status: "completed",
      content: fencedContent,
      blocks: [LAYERED_BLOCK],
      parts: [{ id: "text:final", kind: "text", round: 0, status: "done", ref: "content" }],
    },
    (s) => s,
    POST_PROSE_BLOCK_TYPES,
  );
  assert.equal(fencedPlan.inlineAnchored, true);
  assert.equal(fencedPlan.preProseBlocks.length, 0);
  const visualSegs = fencedPlan.segments.filter((s) => s.kind === "visual");
  assert.equal(visualSegs.length, 1, "duplicate [[visual:b1]] must render diagram only once");
  assert.equal(visualSegs[0].blocks[0].id, "b1");
  const joinedProse = fencedPlan.segments
    .filter((s) => s.kind === "prose")
    .map((s) => s.text)
    .join("\n\n");
  assert.ok(joinedProse.includes("```markdown\n[[visual:b1]]\n[[visual:b99]]\n```"), "fenced code literal must survive untouched");
  const proseBeforeFence = joinedProse.split("```markdown")[0];
  assert.equal(proseBeforeFence.includes("[[visual:"), false, "no raw anchor outside code fences");

  // 3. Multi-visual emission order preserved (table then diagram)
  const seg1 = "第 2 题先看对比表：";
  const seg2 = "第 3 题再看分层架构图：";
  const seg3 = "总结完毕。";
  const full = `${seg1}\n\n${seg2}\n\n${seg3}`;
  const inlinePlan = buildMessageRenderPlan(
    {
      status: "completed",
      content: full,
      blocks: [TABLE_BLOCK, LAYERED_BLOCK],
      parts: [
        { id: "text:r1", kind: "text", round: 1, status: "done", ref: "content", start: 0, end: seg1.length },
        { id: "visual:b2", kind: "visual", round: 1, status: "done", block_id: "b2", block_type: "table" },
        { id: "text:r2", kind: "text", round: 2, status: "done", ref: "content", start: seg1.length + 2, end: seg1.length + 2 + seg2.length },
        { id: "visual:b1", kind: "visual", round: 2, status: "done", block_id: "b1", block_type: "diagram" },
        { id: "text:r3", kind: "text", round: 3, status: "done", ref: "content", start: full.length - seg3.length, end: full.length },
      ],
    },
    (s) => s,
    POST_PROSE_BLOCK_TYPES,
  );
  assert.equal(inlinePlan.inlineAnchored, true);
  assert.deepEqual(
    inlinePlan.segments.map((s) => (s.kind === "prose" ? `prose:${s.text}` : `visual:${s.blocks.map((b) => b.id).join(",")}`)),
    [`prose:${seg1}`, "visual:b2", `prose:${seg2}`, "visual:b1", `prose:${seg3}`],
  );

  // 4. Legacy fallback keeps preProseBlocks / postProseBlocks and strips stray dangling anchors
  const legacyPlan = buildMessageRenderPlan(
    {
      status: "completed",
      content: "历史旧消息正文。\n\n[[visual:b404]]",
      blocks: [
        LAYERED_BLOCK,
        { id: "b-check", type: "micro_check", title: "快检", summary: "检验", kind: "single_choice", prompt: "Q?", options: ["A", "B"], answer_index: 0, explanation: "A" },
      ],
      parts: [{ id: "text:final", kind: "text", round: 0, status: "done", ref: "content" }],
    },
    (s) => s,
    POST_PROSE_BLOCK_TYPES,
  );
  assert.equal(legacyPlan.inlineAnchored, false);
  assert.deepEqual(legacyPlan.preProseBlocks.map((b) => b.id), ["b1"]);
  assert.deepEqual(legacyPlan.postProseBlocks.map((b) => b.id), ["b-check"]);
  assert.deepEqual(legacyPlan.segments, [{ kind: "prose", key: "prose:full", text: "历史旧消息正文。" }]);
});

test("Review P0/P1 regressions: UTF-16 emoji slices, bold/case anchors, suppressed block clear on done/repairing, and InlineReferenceCard scrubbing", async () => {
  setLocale("zh-CN");
  // 1. P0 UTF-16 offsets with non-BMP emojis slice cleanly without truncation
  const seg1 = "🎯💡📌 第2题分层图如下：";
  const seg2 = "🚀 结论收尾。";
  const emojiFull = `${seg1}\n\n${seg2}`;
  const emojiDone = reduceStreamWireFrame(createStreamAccumulator({ id: 701, attempt: 1 }), {
    type: "done",
    seq: 2,
    id: 701,
    attempt: 1,
    status: "completed",
    content: emojiFull,
    blocks: [LAYERED_BLOCK],
    parts: [
      { id: "text:r1", kind: "text", round: 1, status: "done", ref: "content", start: 0, end: seg1.length },
      { id: "visual:b1", kind: "visual", round: 1, status: "done", block_id: "b1", block_type: "diagram" },
      { id: "text:r2", kind: "text", round: 2, status: "done", ref: "content", start: seg1.length + 2, end: emojiFull.length },
    ],
  });
  const resolvedTexts = (emojiDone.event.parts ?? []).filter((p) => p.kind === "text");
  assert.equal(resolvedTexts[0].text, seg1);
  assert.equal(resolvedTexts[1].text, seg2);

  // 2. P1 bold/italic-wrapped & mixed-case/whitespace anchors + P2 `[[` holdback + empty textPart fallback
  assert.equal(holdBackPartialVisualAnchor("最后汇入收口：\n\n[["), "最后汇入收口：\n\n");
  assert.equal(holdBackPartialVisualAnchor("最后汇入收口：\n\n**[[Visual: b1"), "最后汇入收口：\n\n");
  assert.equal(stripInlineVisualAnchors("前言\n\n**[[Visual: b1]]**\n\n__[[visual:b99]]__\n\n后文"), "前言\n\n后文");

  const styledPlan = buildMessageRenderPlan(
    {
      status: "completed",
      content: "前言：\n\n**[[Visual: b1]]**\n\n后文展开。",
      blocks: [LAYERED_BLOCK],
      parts: [
        { id: "text:empty", kind: "text", round: 1, status: "done", text: "   " },
        { id: "visual:b1", kind: "visual", round: 1, status: "done", block_id: "b1", block_type: "diagram" },
      ],
    },
    (s) => s,
    POST_PROSE_BLOCK_TYPES,
  );
  assert.equal(styledPlan.inlineAnchored, true);
  assert.deepEqual(
    styledPlan.segments.map((s) => (s.kind === "prose" ? `prose:${s.text}` : `visual:${s.blocks[0].id}`)),
    ["prose:前言：", "visual:b1", "prose:后文展开。"],
  );

  // 3. P1 suppressed/reset visual blocks clear cleanly on `repairing` and `done` frames
  let acc = createStreamAccumulator({ id: 702, attempt: 1, status: "generating" });
  ({ next: acc } = reduceStreamWireFrame(acc, {
    type: "part_start",
    seq: 1,
    id: 702,
    attempt: 1,
    part: { id: "visual:b1", kind: "visual", round: 1, status: "done", block_id: "b1", block_type: "diagram", block: LAYERED_BLOCK },
  }));
  assert.equal(acc.blocks?.length, 1);

  const repaired = reduceStreamWireFrame(acc, {
    type: "snapshot",
    seq: 2,
    id: 702,
    attempt: 1,
    status: "generating",
    stage: "repairing",
    content: "",
    parts: [],
  });
  assert.deepEqual(repaired.event.blocks, []);

  ({ next: acc } = reduceStreamWireFrame(repaired.next, {
    type: "part_start",
    seq: 3,
    id: 702,
    attempt: 1,
    part: { id: "visual:b1", kind: "visual", round: 1, status: "done", block_id: "b1", block_type: "diagram", block: LAYERED_BLOCK },
  }));
  const doneCleared = reduceStreamWireFrame(acc, {
    type: "done",
    seq: 4,
    id: 702,
    attempt: 1,
    status: "completed",
    content: "最终纯文本回答",
    parts: [{ id: "text:final", kind: "text", round: 1, status: "done", ref: "content" }],
    blocks: [],
  });
  assert.deepEqual(doneCleared.event.blocks, []);

  // 4. P1 InlineReferenceCard must strip [[visual:b1]] before rendering prose
  let refView;
  try {
    await act(async () => {
      refView = create(
        h(InlineReferenceCard, {
          defaultOpen: true,
          message: {
            id: 703,
            role: "assistant",
            agent_role: "coach",
            request_id: "req-703",
            status: "completed",
            content: "核心解析如下：\n\n**[[Visual: b1]]**\n\n结论收尾。",
            sources: [{ id: "s1", kind: "rubric", label: "评分细则", text: "要点一" }],
          },
        }),
      );
    });
    const refText = collectText(refView.toJSON());
    assert.ok(refText.includes("核心解析如下：") && refText.includes("结论收尾。"));
    assert.equal(refText.includes("[[Visual"), false);
    assert.equal(refText.includes("[[visual"), false);
    assert.equal(refText.includes("****"), false);
  } finally {
    if (refView) await act(async () => refView.unmount());
  }
});
