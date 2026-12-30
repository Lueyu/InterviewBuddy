import assert from "node:assert/strict";
import test from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createSmoothAutoScroller } from "../src/interview/chat/smoothAutoScroll.ts";
import { SmoothPacerCore, advanceGraphemes, useSmoothStreamText } from "../src/interview/chat/smoothStreamPacer.ts";
import { createStreamLiveStore, useStreamLiveSnapshot } from "../src/interview/chat/streamLiveStore.ts";
import { useConversation, mergeStreamIntoMessage } from "../src/interview/chat/useConversation.ts";
import {
  isLargeUnclosedCodeBlock,
  rehypeStreamTokenFade,
  splitMarkdownBlocks,
  stabilizeStreamingMarkdown,
} from "../src/interview/kit/streamingMarkdown.ts";
import { UnifiedProse } from "../src/interview/kit/UnifiedProse.tsx";

// ---------- 1. SmoothPacerCore tests ----------

test("SmoothPacerCore smooths bursty SSE arrivals with velocity damping and bridges 250ms silence gaps without hard stops", () => {
  const pacer = new SmoothPacerCore();
  const chunk1 = "这是一段一次性突发到达的长文本内容，用来验证二阶阻尼平滑吐字器绝不会在单帧里暴冲抽干水库。";
  const chunk2 = "第二段紧随抖动停顿之后到达，应当无缝承接余量继续丝滑流淌，全程不断流。";
  pacer.setTarget(chunk1, 0, false);

  const lengths = [];
  let maxSingleFrameJump = 0;
  for (let t = 16; t <= 272; t += 16) {
    const res = pacer.step(t);
    const prevLen = lengths.length ? lengths[lengths.length - 1] : 0;
    maxSingleFrameJump = Math.max(maxSingleFrameJump, res.text.length - prevLen);
    lengths.push(res.text.length);
  }

  // First frame releases gently (1-3 chars), never teleporting
  assert.ok(lengths[0] >= 1 && lengths[0] <= 3, `Expected gentle start, got ${lengths[0]} chars on frame 1`);
  // Velocity damping prevents single-frame burst spikes (>3 chars/frame on a 44-char chunk)
  assert.ok(maxSingleFrameJump <= 3, `Expected damped step <= 3 chars/frame, got ${maxSingleFrameJump}`);
  // Reservoir still holds cushion characters at t=272ms (did NOT drain & hard-brake before chunk2!)
  assert.ok(
    lengths[lengths.length - 1] > 8 && lengths[lengths.length - 1] < chunk1.length,
    `Expected elastic reservoir cushion at 272ms, got ${lengths[lengths.length - 1]}/${chunk1.length}`,
  );

  // Second burst arrives after a 272ms gap; continues smoothly without stalling
  pacer.setTarget(chunk1 + chunk2, 272, false);
  for (let t = 288; t <= 1200; t += 16) {
    const res = pacer.step(t);
    assert.ok(res.text.length >= lengths[lengths.length - 1], `Expected monotonic progress at ${t}ms`);
    lengths.push(res.text.length);
  }
  assert.ok(lengths[lengths.length - 1] > chunk1.length);
});

test("SmoothPacerCore drains gracefully on finish within hard cap without hanging", () => {
  const pacer = new SmoothPacerCore();
  const text = "平滑流式收尾验证，确保结束信号到达后在优雅时间窗内稳稳落定而不会无限卡死。";
  pacer.setTarget(text, 0, false);
  pacer.step(16);
  assert.ok(pacer.displayedLength < text.length);

  pacer.setTarget(text, 32, true);
  let finalRes = { text: "", done: false };
  let frames = 0;
  for (let t = 48; t <= 820; t += 16) {
    frames += 1;
    finalRes = pacer.step(t);
    if (finalRes.done) break;
  }
  assert.equal(finalRes.done, true);
  assert.equal(finalRes.text, text);
  assert.ok(frames >= 5, `Expected multi-frame graceful finish drain, finished in ${frames} frames`);
});

test("SmoothPacerCore steps ASCII words atomically and holds partial trailing words briefly before releasing", () => {
  const pacer = new SmoothPacerCore();
  // Complete words followed by space should step whole words atomically (no single-letter partial flash)
  pacer.setTarget("hello world ", 0, false);
  const snapshots = [];
  for (let t = 16; t <= 320; t += 16) {
    const res = pacer.step(t);
    if (res.text && snapshots[snapshots.length - 1] !== res.text) {
      snapshots.push(res.text);
    }
  }
  assert.ok(snapshots[0] === "hello", `Expected whole first word 'hello', got '${snapshots[0]}'`);
  assert.ok(snapshots.includes("hello world") || snapshots.includes("hello world "));
  // Never emitted half-word "he" or "wor"
  assert.equal(
    snapshots.some((s) => s === "he" || s === "hel" || s === "hello wo" || s === "hello wor"),
    false,
  );

  // Split ASCII word at live tail is held briefly (<90ms) and released atomically once complete
  const splitPacer = new SmoothPacerCore();
  splitPacer.setTarget("stream", 0, false);
  assert.equal(splitPacer.step(16).text, "");
  splitPacer.setTarget("streaming ", 32, false);
  const completedWord = splitPacer.step(48).text;
  assert.ok(completedWord === "streaming" || completedWord === "streaming ");

  // If upstream stalls mid-word (>90ms), the held fragment releases cleanly without hanging
  const stalledPacer = new SmoothPacerCore();
  stalledPacer.setTarget("stream", 0, false);
  let released = "";
  for (let t = 16; t <= 160; t += 16) {
    released = stalledPacer.step(t).text;
    if (released) break;
  }
  assert.equal(released, "stream");
});

test("SmoothPacerCore handles non-prefix scrubber replacement cleanly via LCP", () => {
  const pacer = new SmoothPacerCore();
  pacer.setTarget("API key is sk-secret123", 0, false);
  for (let t = 16; t <= 640; t += 16) pacer.step(t);

  pacer.setTarget("API key is [REDACTED] done", 656, true);
  const res = pacer.step(1500);
  assert.equal(res.text, "API key is [REDACTED] done");
  assert.equal(res.done, true);
});

test("advanceGraphemes never splits UTF-16 surrogate pairs or ZWJ emoji clusters", () => {
  const sample = "A🚀B👨‍👩‍👧‍👦C";
  let idx = 0;
  const pieces = [];
  while (idx < sample.length) {
    const next = advanceGraphemes(sample, idx, 1);
    assert.ok(next > idx);
    pieces.push(sample.slice(idx, next));
    idx = next;
  }
  assert.deepEqual(pieces, ["A", "🚀", "B", "👨‍👩‍👧‍👦", "C"]);
});

// ---------- 2. Streaming Markdown block splitter & inline stabilizer ----------

test("splitMarkdownBlocks splits top-level blocks while preserving fences, math, tables, callouts, and lists", () => {
  const md = [
    "## 标题",
    "",
    "第一段正文。",
    "",
    "```python",
    "def f():",
    "",
    "    return 1",
    "```",
    "",
    "$$",
    "a + b = c",
    "",
    "d = e",
    "$$",
    "",
    "| A | B |",
    "| - | - |",
    "| 1 | 2 |",
    "",
    "> [!TIP]",
    "> 保持上下文稳定",
    ">",
    "> 第二行提示",
    "",
    "1. 第一步",
    "",
    "2. 第二步",
    "",
    "收尾段落。",
  ].join("\n");

  const blocks = splitMarkdownBlocks(md);
  assert.equal(blocks.length, 8);
  assert.equal(blocks[0], "## 标题");
  assert.equal(blocks[1], "第一段正文。");
  assert.ok(blocks[2].startsWith("```python") && blocks[2].endsWith("```"));
  assert.ok(blocks[3].startsWith("$$") && blocks[3].endsWith("$$"));
  assert.ok(blocks[4].includes("| 1 | 2 |"));
  assert.ok(blocks[5].includes("[!TIP]") && blocks[5].includes("第二行提示"));
  assert.ok(blocks[6].includes("1. 第一步") && blocks[6].includes("2. 第二步"));
  assert.equal(blocks[7], "收尾段落。");
});

test("stabilizeStreamingMarkdown closes unclosed fences, math, bold, italic, inline code, strike, and partial links", () => {
  assert.equal(stabilizeStreamingMarkdown("这是 **加粗中的文字"), "这是 **加粗中的文字**");
  assert.equal(stabilizeStreamingMarkdown("这是 **"), "这是 ");
  assert.equal(stabilizeStreamingMarkdown("行内 `code_snippet"), "行内 `code_snippet`");
  assert.equal(stabilizeStreamingMarkdown("行内 `"), "行内 ");
  assert.equal(stabilizeStreamingMarkdown("删除 ~~旧方案"), "删除 ~~旧方案~~");
  assert.equal(stabilizeStreamingMarkdown("斜体 *重点"), "斜体 *重点*");
  // Must NOT treat bullet list prefix or arithmetic `a * b` as unclosed italic
  assert.equal(stabilizeStreamingMarkdown("* 列表第一项"), "* 列表第一项");
  assert.equal(stabilizeStreamingMarkdown("计算 2 * 3 等于 6"), "计算 2 * 3 等于 6");
  // Incomplete trailing markdown link should not flash raw URL soup
  assert.equal(stabilizeStreamingMarkdown("详见 [架构文档](https://example.com/do"), "详见 架构文档");
  // Fenced tilde code block
  assert.equal(stabilizeStreamingMarkdown("~~~ts\nconst x = 1;"), "~~~ts\nconst x = 1;\n~~~");
});

test("isLargeUnclosedCodeBlock defers highlight only for long unclosed fences and re-enables once closed", () => {
  const body = Array.from({ length: 45 }, (_, i) => `const line${i} = ${i};`).join("\n");
  assert.equal(isLargeUnclosedCodeBlock(`\`\`\`ts\n${body}`), true);
  assert.equal(isLargeUnclosedCodeBlock(`\`\`\`ts\n${body}\n\`\`\``), false);
  assert.equal(isLargeUnclosedCodeBlock("```ts\nconst x = 1;"), false);
});

test("rehypeStreamTokenFade wraps prose tokens and skips pre/code/katex/whitespace", () => {
  const tree = {
    type: "root",
    children: [
      {
        type: "element",
        tagName: "p",
        properties: {},
        children: [{ type: "text", value: "你好世界 hello world" }],
      },
      {
        type: "element",
        tagName: "pre",
        properties: {},
        children: [
          {
            type: "element",
            tagName: "code",
            properties: {},
            children: [{ type: "text", value: "const raw = 1;" }],
          },
        ],
      },
      {
        type: "element",
        tagName: "span",
        properties: { className: ["katex"] },
        children: [{ type: "text", value: "x^2" }],
      },
    ],
  };

  rehypeStreamTokenFade()(tree);

  const pChildren = tree.children[0].children;
  const spans = pChildren.filter((n) => n.tagName === "span" && n.properties?.className?.[0] === "cp-stream-tok");
  // Every CJK character gets its own span (4 CJK chars + 2 English words = 6 spans)
  assert.deepEqual(
    spans.map((n) => n.children[0].value),
    ["你", "好", "世", "界", "hello", "world"],
  );
  // Code & KaTeX untouched
  assert.equal(tree.children[1].children[0].children[0].type, "text");
  assert.equal(tree.children[1].children[0].children[0].value, "const raw = 1;");
  assert.equal(tree.children[2].children[0].type, "text");
  assert.equal(tree.children[2].children[0].value, "x^2");
});

test("rehypeStreamTokenFade scopes fade spans to only the active trailing <li> and <tr>", () => {
  const tree = {
    type: "root",
    children: [
      {
        type: "element",
        tagName: "ul",
        properties: {},
        children: [
          { type: "element", tagName: "li", properties: {}, children: [{ type: "text", value: "第一项已完成" }] },
          { type: "element", tagName: "li", properties: {}, children: [{ type: "text", value: "第二项正在输出" }] },
        ],
      },
      {
        type: "element",
        tagName: "table",
        properties: {},
        children: [
          {
            type: "element",
            tagName: "tbody",
            properties: {},
            children: [
              { type: "element", tagName: "tr", properties: {}, children: [{ type: "element", tagName: "td", properties: {}, children: [{ type: "text", value: "旧行" }] }] },
              { type: "element", tagName: "tr", properties: {}, children: [{ type: "element", tagName: "td", properties: {}, children: [{ type: "text", value: "新行" }] }] },
            ],
          },
        ],
      },
    ],
  };

  rehypeStreamTokenFade()(tree);
  // First <li> and first <tr> remain untouched raw text
  assert.equal(tree.children[0].children[0].children[0].type, "text");
  assert.equal(tree.children[1].children[0].children[0].children[0].children[0].type, "text");
  // Trailing <li> and trailing <tr> receive per-char fade spans
  assert.equal(tree.children[0].children[1].children.length, 7);
  assert.equal(tree.children[1].children[0].children[1].children[0].children.length, 2);
});

test("createSmoothAutoScroller glides small line-wraps smoothly, snaps large jumps, and cancels on unpin", () => {
  const origWin = globalThis.window;
  const rafQueue = new Map();
  let nextId = 1;
  globalThis.window = {
    requestAnimationFrame(cb) {
      const id = nextId++;
      rafQueue.set(id, cb);
      return id;
    },
    cancelAnimationFrame(id) {
      rafQueue.delete(id);
    },
    matchMedia: () => ({ matches: false }),
  };

  try {
    let pinned = true;
    const el = { scrollTop: 100, scrollHeight: 540, clientHeight: 400 }; // maxTop = 140, gap = 40px
    const scroller = createSmoothAutoScroller({
      getElement: () => el,
      isPinned: () => pinned,
    });

    scroller.follow();
    const positions = [];
    let ts = 0;
    for (let i = 0; i < 30 && rafQueue.size > 0; i++) {
      ts += 16;
      const batch = [...rafQueue.entries()];
      rafQueue.clear();
      for (const [, cb] of batch) cb(ts);
      positions.push(el.scrollTop);
    }

    assert.ok(positions.length >= 3, `Expected multi-frame smooth glide, got ${positions.length} frames`);
    assert.ok(positions[0] > 100 && positions[0] < 140, `First frame must interpolate, got ${positions[0]}`);
    assert.equal(el.scrollTop, 140);

    // Large >160px jump snaps immediately
    el.scrollHeight = 900; // maxTop = 500, gap = 360px
    scroller.follow();
    const batch = [...rafQueue.entries()];
    rafQueue.clear();
    for (const [, cb] of batch) cb(ts + 16);
    assert.equal(el.scrollTop, 500);

    // Cancels immediately when user scrolls upward
    el.scrollHeight = 940;
    scroller.follow();
    assert.equal(rafQueue.size, 1);
    pinned = false;
    scroller.cancel();
    assert.equal(rafQueue.size, 0);
  } finally {
    globalThis.window = origWin;
  }
});

test("UnifiedProse puts fade tokens ONLY on active streaming block and leaves settled DOM clean", async () => {
  const md = "第一段已闭合。\n\n第二段正在流式输出中";
  let streamView;
  let settledView;
  try {
    await act(async () => {
      streamView = create(h(UnifiedProse, { text: md, streaming: true, fadeTokens: true }));
    });
    const streamToks = streamView.root.findAllByProps({ className: "cp-stream-tok" });
    assert.ok(streamToks.length > 0, "Expected fade-in token spans on active streaming block");
    // First settled paragraph must NOT have cp-stream-tok spans
    const paragraphs = streamView.root.findAllByType("p");
    assert.equal(paragraphs.length, 2);
    assert.equal(paragraphs[0].findAllByProps({ className: "cp-stream-tok" }).length, 0);
    assert.ok(paragraphs[1].findAllByProps({ className: "cp-stream-tok" }).length > 0);

    await act(async () => {
      settledView = create(h(UnifiedProse, { text: md, streaming: false }));
    });
    assert.equal(
      settledView.root.findAllByProps({ className: "cp-stream-tok" }).length,
      0,
      "Settled UnifiedProse must have ZERO .cp-stream-tok spans in DOM",
    );
  } finally {
    if (streamView) await act(async () => streamView.unmount());
    if (settledView) await act(async () => settledView.unmount());
  }
});

// ---------- 3. StreamLiveStore & useConversation render isolation ----------

test("useConversation isolates high-frequency SSE deltas in liveStreamStore with ZERO parent re-renders", async () => {
  const origWindow = globalThis.window;
  const origFetch = globalThis.fetch;
  const activityEvents = [];
  const listeners = new Map();

  globalThis.window = {
    location: { origin: "http://localhost", pathname: "/chat/88", search: "" },
    addEventListener(type, fn) {
      const set = listeners.get(type) ?? new Set();
      set.add(fn);
      listeners.set(type, set);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    dispatchEvent(evt) {
      if (evt?.type === "study-session-activity") {
        activityEvents.push(evt.detail);
      }
      return true;
    },
  };

  let pushChunk;
  const encoder = new TextEncoder();
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/study/sessions/88")) {
      return Response.json({
        id: 88,
        title: "Isolation Test",
        status: "active",
        context: {},
        messages: [
          { id: 1, request_id: "r1", role: "user", content: "hi", status: "completed", attempt: 1 },
          { id: 2, request_id: "r1", role: "assistant", content: "", status: "generating", attempt: 1 },
        ],
      });
    }
    if (path.endsWith("/study/sessions/88/messages/2/stream")) {
      const stream = new ReadableStream({
        start(controller) {
          pushChunk = (obj) => {
            controller.enqueue(encoder.encode(`data: ${JSON.stringify(obj)}\n\n`));
          };
        },
      });
      return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }
    return Response.json({});
  };

  let parentRenders = 0;
  let childRenders = 0;
  let latestChildText = "";

  function LiveChild({ msg, store }) {
    childRenders += 1;
    const live = useStreamLiveSnapshot(store);
    const merged = mergeStreamIntoMessage(msg, live);
    latestChildText = merged.content;
    return h("span", null, merged.content);
  }

  function Parent() {
    parentRenders += 1;
    const conv = useConversation(88);
    const gen = conv.messages.find((m) => m.status === "generating");
    return gen ? h(LiveChild, { msg: gen, store: conv.liveStreamStore }) : null;
  }

  let view;
  try {
    await act(async () => {
      view = create(h(Parent));
      await new Promise((r) => setTimeout(r, 30));
    });

    assert.equal(typeof pushChunk, "function");
    const rendersBeforeDeltas = parentRenders;
    const childBeforeDeltas = childRenders;
    const activitiesBeforeDeltas = activityEvents.length;

    await act(async () => {
      pushChunk({
        type: "part_start",
        id: 2,
        attempt: 1,
        seq: 1,
        part: { id: "text:r0", kind: "text", round: 0, status: "streaming", text: "Hello" },
      });
      for (let i = 2; i <= 25; i++) {
        pushChunk({
          type: "part_delta",
          id: 2,
          attempt: 1,
          seq: i,
          part_id: "text:r0",
          delta: `_${i}`,
        });
      }
      await new Promise((r) => setTimeout(r, 40));
    });

    assert.equal(
      parentRenders,
      rendersBeforeDeltas,
      `Parent ChatWorkspace must NOT re-render on SSE deltas (before=${rendersBeforeDeltas}, after=${parentRenders})`,
    );
    assert.ok(childRenders > childBeforeDeltas, "Subscribed active message child must receive live deltas");
    assert.ok(latestChildText.startsWith("Hello_2") && latestChildText.endsWith("_25"));
    // Same generating stage across 25 deltas must emit at most 1 activity event
    assert.ok(
      activityEvents.length - activitiesBeforeDeltas <= 1,
      `Expected deduplicated activity events, got ${activityEvents.length - activitiesBeforeDeltas}`,
    );
  } finally {
    if (view) await act(async () => view.unmount());
    globalThis.window = origWindow;
    globalThis.fetch = origFetch;
  }
});

test("createStreamLiveStore ignores identical reference publishes and unsubscribes cleanly", () => {
  const store = createStreamLiveStore();
  let calls = 0;
  const unsub = store.subscribe(() => {
    calls += 1;
  });
  const snap = { content: "a" };
  store.publish(snap);
  store.publish(snap);
  assert.equal(calls, 1);
  assert.equal(store.getSnapshot(), snap);
  unsub();
  store.publish({ content: "b" });
  assert.equal(calls, 1);
});

// ---------- 4. Independent review P1 regression guards ----------

test("useSmoothStreamText syncs immediately when targetText shrinks while streaming=true (no stale freeze)", async () => {
  const origWin = globalThis.window;
  const rafQueue = new Map();
  let nextRafId = 1;
  let nowTs = 0;
  globalThis.window = {
    requestAnimationFrame(cb) {
      const id = nextRafId++;
      rafQueue.set(id, cb);
      return id;
    },
    cancelAnimationFrame(id) {
      rafQueue.delete(id);
    },
    matchMedia: () => ({ matches: false }),
  };

  let latest;
  function Probe({ text, streaming }) {
    latest = useSmoothStreamText(text, streaming, "shrink-test-msg");
    return h("span", null, latest.text);
  }

  let view;
  try {
    await act(async () => {
      view = create(h(Probe, { text: "Hello secret-key", streaming: true }));
    });
    // Advance frames until full text is displayed
    for (let i = 0; i < 40 && rafQueue.size > 0; i++) {
      nowTs += 16;
      const batch = [...rafQueue.entries()];
      rafQueue.clear();
      await act(async () => {
        for (const [, cb] of batch) cb(nowTs);
      });
    }
    assert.equal(latest.text, "Hello secret-key");

    // Now targetText shrinks while streaming remains true (e.g. partial anchor/secret holdback)
    await act(async () => {
      view.update(h(Probe, { text: "Hello", streaming: true }));
    });
    assert.equal(latest.text, "Hello", "Shrinking targetText mid-stream must update displayed text immediately");
  } finally {
    if (view) await act(async () => view.unmount());
    globalThis.window = origWin;
  }
});

test("UnifiedProse preserves GFM Callout <aside> rendering while streaming with fadeTokens=true", async () => {
  let view;
  try {
    await act(async () => {
      view = create(
        h(UnifiedProse, {
          text: "> [!TIP]\n> 保持上下文稳定",
          streaming: true,
          fadeTokens: true,
        }),
      );
    });
    const asides = view.root.findAllByType("aside");
    const blockquotes = view.root.findAllByType("blockquote");
    assert.equal(asides.length, 1, "GFM Callout must render as <aside> even during streaming fade");
    assert.equal(blockquotes.length, 0);
    assert.ok(asides[0].findAllByProps({ className: "cp-stream-tok" }).length > 0);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

test("streamingMarkdown handles CommonMark edge cases: multiline bold/code, inline triple backticks, inline $$, link with code, indented list fence", () => {
  // Multi-line bold & multi-line inline code must NOT lose valid closing delimiters
  assert.equal(stabilizeStreamingMarkdown("这是 **跨行的\n加粗内容**"), "这是 **跨行的\n加粗内容**");
  assert.equal(stabilizeStreamingMarkdown("行内 `code\nmore`"), "行内 `code\nmore`");

  // CommonMark §4.5: ```foo``` on one line is an inline code span, NOT a fence opener
  const tripleSpan = "```foo``` is a code span\n\nSecond paragraph.";
  assert.deepEqual(splitMarkdownBlocks(tripleSpan), ["```foo``` is a code span", "Second paragraph."]);
  assert.equal(stabilizeStreamingMarkdown(tripleSpan), tripleSpan);

  // Inline code containing $$ must NOT trigger display math block state
  const bashPid = "在 Bash 中 `$$` 表示 PID。\n\n第二段。\n\n第三段。";
  assert.equal(splitMarkdownBlocks(bashPid).length, 3);
  const pgDollar = "Use `` $$ `` in Postgres";
  assert.equal(stabilizeStreamingMarkdown(pgDollar), pgDollar);

  // Incomplete trailing link whose label contains inline code still hides raw URL fragment
  assert.equal(stabilizeStreamingMarkdown("详见 [`foo`](https://example.com/do"), "详见 `foo`");

  // Indented fenced code block inside a list must NOT split on internal blank lines
  const listFence = "1. First\n\n    ```python\n    def f():\n\n        return 1\n    ```";
  assert.equal(splitMarkdownBlocks(listFence).length, 1);

  // Unclosed indented fenced code block inside a loose list closes cleanly with matching indent
  const unclosedListFence = "1. First\n\n    ```python\n    def f(**kwargs):";
  assert.equal(
    stabilizeStreamingMarkdown(unclosedListFence),
    "1. First\n\n    ```python\n    def f(**kwargs):\n    ```",
  );
});

test("SmoothPacerCore non-prefix emoji swap never slices inside UTF-16 surrogate pair", () => {
  const pacer = new SmoothPacerCore("Hi 🚀", 5);
  pacer.setTarget("Hi 🎉", 16, false);
  assert.equal(pacer.displayedLength, 3, "LCP must stop before surrogate pair boundary, not at index 4");
  const res = pacer.step(300);
  assert.equal(res.text.includes("\uFFFD"), false);
});

test("SmoothPacerCore and rehypeStreamTokenFade keep multi-codepoint graphemes intact (⚠️ ❤️ 1️⃣ 👨‍👩‍👧‍👦 🇨🇳 👍🏽 café)", () => {
  // Pacer never splits keycap emoji "1️⃣" or NFD "cafe\u0301" across frames
  const pacer = new SmoothPacerCore();
  const sample = "1️⃣ cafe\u0301 ⚠️ ";
  pacer.setTarget(sample, 0, false);
  const steps = [];
  for (let t = 16; t <= 500; t += 16) {
    const r = pacer.step(t);
    if (r.text && steps[steps.length - 1] !== r.text) steps.push(r.text);
  }
  assert.equal(steps.includes("1"), false, "Must never emit bare '1' split from '1️⃣'");
  assert.equal(steps.includes("1️⃣ cafe"), false, "Must never split NFD combining acute from 'cafe\u0301'");
  assert.ok(steps[0].startsWith("1️⃣"));

  // Fade plugin keeps every complex grapheme cluster inside a single .cp-stream-tok span
  const tree = {
    type: "root",
    children: [
      {
        type: "element",
        tagName: "p",
        properties: {},
        children: [{ type: "text", value: "你好 ⚠️ ❤️ 1️⃣ 👨‍👩‍👧‍👦 🇨🇳 👍🏽 cafe\u0301 world" }],
      },
    ],
  };
  rehypeStreamTokenFade()(tree);
  const spanValues = tree.children[0].children
    .filter((n) => n.tagName === "span" && n.properties?.className?.[0] === "cp-stream-tok")
    .map((n) => n.children[0].value);
  assert.deepEqual(spanValues, ["你", "好", "⚠️", "❤️", "1️⃣", "👨‍👩‍👧‍👦", "🇨🇳", "👍🏽", "cafe\u0301", "world"]);
});

test("SmoothPacerCore clamps constructor/reset indices safely and smoothAutoScroll syncs even after height shrink", () => {
  // P2-2: constructor & reset never slice inside UTF-16 surrogate pair
  const safePacer = new SmoothPacerCore("Hi 🚀 done", 4);
  assert.equal(safePacer.displayedLength, 3);
  safePacer.reset("Hi 🚀 done", 4, false);
  assert.equal(safePacer.displayedLength, 3);

  // P1-1: smoothAutoScroll calls onSync even when dist <= 0 after shrink (prevents stale heightShrank)
  const origWin = globalThis.window;
  const rafQueue = new Map();
  let nextId = 1;
  globalThis.window = {
    requestAnimationFrame(cb) {
      const id = nextId++;
      rafQueue.set(id, cb);
      return id;
    },
    cancelAnimationFrame(id) {
      rafQueue.delete(id);
    },
    matchMedia: () => ({ matches: false }),
  };
  try {
    const el = { scrollTop: 560, scrollHeight: 960, clientHeight: 400 }; // maxTop = 560, dist = 0 after shrink from 1000
    let syncedHeight = 1000;
    const scroller = createSmoothAutoScroller({
      getElement: () => el,
      isPinned: () => true,
      onSync: (node) => {
        syncedHeight = node.scrollHeight;
      },
    });
    scroller.follow();
    for (const [, cb] of [...rafQueue.entries()]) cb(16);
    assert.equal(syncedHeight, 960, "onSync must fire when dist <= 0 so ChatWorkspace updates lastScrollHeightRef");
  } finally {
    globalThis.window = origWin;
  }
});

test("useSmoothStreamText expires stale recentCursorByKey after TTL so returning to completed history never replays", async () => {
  const origWin = globalThis.window;
  const origNow = Date.now;
  let fakeNow = 100_000;
  Date.now = () => fakeNow;
  const rafQueue = new Map();
  let nextId = 1;
  globalThis.window = {
    requestAnimationFrame(cb) {
      const id = nextId++;
      rafQueue.set(id, cb);
      return id;
    },
    cancelAnimationFrame(id) {
      rafQueue.delete(id);
    },
    matchMedia: () => ({ matches: false }),
  };

  let latest;
  function Probe({ text, streaming }) {
    latest = useSmoothStreamText(text, streaming, "ttl-revisit-msg");
    return h("span", null, latest.text);
  }

  let view;
  try {
    await act(async () => {
      view = create(h(Probe, { text: "正在流式输出的开头部分", streaming: true }));
    });
    // Advance 1 frame then unmount (user navigates away while streaming)
    const batch = [...rafQueue.entries()];
    rafQueue.clear();
    await act(async () => {
      for (const [, cb] of batch) cb(16);
    });
    await act(async () => view.unmount());
    view = null;

    // 10 seconds later, user returns to the now-completed message
    fakeNow += 10_000;
    const completedText = "这是一条已经彻底完成并且很长的历史消息，切回来应当立刻完整显示，不应重新播放淡入。";
    await act(async () => {
      view = create(h(Probe, { text: completedText, streaming: false }));
    });
    assert.equal(latest.text, completedText);
    assert.equal(latest.isAnimating, false);
  } finally {
    if (view) await act(async () => view.unmount());
    Date.now = origNow;
    globalThis.window = origWin;
  }
});
