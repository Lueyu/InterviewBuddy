import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { knowledgeApi } from "../src/api/knowledge.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import { Materials, Projects } from "../src/interview/library/Collections.tsx";
import InterviewNotes from "../src/interview/library/InterviewNotes.tsx";
import Library from "../src/interview/library/Library.tsx";
import LongTermMemorySection from "../src/interview/library/LongTermMemorySection.tsx";
import Questions from "../src/interview/library/Questions.tsx";
import { Reference } from "../src/interview/library/ui.tsx";

const mountedByTest = new WeakMap();

function setupEnv(t) {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
  };
  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };
  globalThis.localStorage = storage;
  globalThis.sessionStorage = storage;
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: storage,
    sessionStorage: storage,
    innerHeight: 900,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
    confirm: () => {
      throw new Error("window.confirm must never be called");
    },
    prompt: () => {
      throw new Error("window.prompt must never be called");
    },
  });
  mountedByTest.set(t, []);
  t.after(async () => {
    const views = mountedByTest.get(t) ?? [];
    for (const view of views) {
      await act(async () => view.unmount());
    }
    globalThis.window = prev.window;
    globalThis.document = prev.document;
    globalThis.localStorage = prev.localStorage;
    globalThis.sessionStorage = prev.sessionStorage;
  });
}

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ").replace(/\s+/g, " ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

async function flush(turns = 4) {
  for (let i = 0; i < turns; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

async function mountView(t, element, { route = "/", session = {} } = {}) {
  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        {
          initialEntries: [route],
          future: { v7_startTransition: true, v7_relativeSplatPath: true },
        },
        h(
          WorkspaceSessionProviderForTest,
          { isOwner: false, isDeveloper: false, accountTier: "standard", ...session },
          element,
        ),
      ),
    );
    await flush();
  });
  mountedByTest.get(t)?.push(view);
  return view;
}

// ============================================================================
// 1. UnifiedProse Typography in Library Reference & Questions
// ============================================================================

test("Reference renders Markdown via UnifiedProse and wraps sanitized HTML in .cp-prose", async (t) => {
  setupEnv(t);
  const mdText = [
    "### RRF 混合检索原理",
    "",
    "> [!IMPORTANT]",
    "> 回答时务必讲清倒数排名融合的 k=60 平滑常数。",
    "",
    "```python",
    "score = 1.0 / (60 + rank)",
    "```",
  ].join("\n");

  const mdView = await mountView(t, h(Reference, { html: mdText }));
  const mdJson = JSON.stringify(mdView.toJSON());
  assert.match(mdJson, /cp-prose/);
  assert.match(mdJson, /cp-prose-callout--important/);
  assert.match(mdJson, /Python/);
  assert.match(mdJson, /倒数排名融合/);

  const htmlView = await mountView(
    t,
    h(Reference, { html: "<p>标准 <strong>HTML</strong> 讲解</p><script>alert(1)</script>" }),
  );
  const div = htmlView.root.findByProps({ className: "cp-prose ial-prose" });
  assert.match(div.props.dangerouslySetInnerHTML.__html, /标准/);
  assert.doesNotMatch(div.props.dangerouslySetInnerHTML.__html, /<script>/i);
});

test("Generated questions keep the real topic and authored tags but render readable formats and blanks", async (t) => {
  setupEnv(t);
  const topic = "agent-mcp-memory-rag";
  const question = { id: 100, short_code: "SP-ABCD", title: "模型通过哪种协议连接工具？", qtype: "mcq",
    source_type: "GENERATED", topic, skill: "工具调用与 MCP", tags: ["ai_live", "single_choice", "MCP"], difficulty: 3 };
  t.mock.method(api, "get", async (url) => url.startsWith("/bank?") ? {
    total: 2, items: [question, { ...question, id: 101, short_code: "SP-EF", qtype: "fill_blank",
      title: "调用前需校验 {{blank_0}}，调用后校验 {{blank_1}}", tags: ["ai_live","fill_blank","trace_id"] }],
    facets: { topics: [{ name: topic, count: 2 }] },
  } : { ...question, answer_html: "协议说明" });
  const view = await mountView(t, h(Questions), { route: "/library/questions" });
  const text = collectText(view.toJSON());
  assert.match(text, /工具调用与 MCP/);
  assert.match(text, /单选/);
  assert.match(text, /填空/);
  assert.match(text, /trace_id/);
  assert.doesNotMatch(text, /L\$/);
  assert.equal(view.root.findAllByProps({ "aria-label": "难度 3 级" }).length, 2);
  assert.doesNotMatch(text, /ai_live|single_choice|mcq|agent-mcp-memory-rag|fill_blank|blank_\d/);
  const origin = { isConnected: true, focus: t.mock.fn(), scrollIntoView: t.mock.fn() };
  const oldFrame = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = (callback) => callback(0);
  t.after(() => { globalThis.requestAnimationFrame = oldFrame; });
  await act(async () => view.root.findAllByType("button").find(b => collectText(b).trim() === "参考讲解")
    .props.onClick({ currentTarget: origin }));
  const modal = view.root.findByProps({ "data-testid": "question-reference-modal" });
  assert.equal(modal.props.role, "dialog");
  assert.equal(modal.props["aria-modal"], "true");
  assert.equal(view.root.findAllByProps({ className: "ial-open" }).length, 0);
  const questionsPanel = view.root.findByProps({ className: "ial-panel ial-questions" });
  assert.equal(
    questionsPanel.findAllByProps({ "data-testid": "question-reference-modal" }).length,
    0,
    "QuestionReferenceModal must mount outside container-queried section.ial-questions so its stacking context is not trapped behind topbar/mobile-nav",
  );
  const fullscreenBtn = modal.findAllByType("button").find((b) => collectText(b).trim() === "全屏");
  assert.ok(fullscreenBtn, "expected desktop fullscreen toggle button in QuestionReferenceModal header");
  await act(async () => fullscreenBtn.props.onClick());
  assert.equal(modal.props["data-fullscreen"], "true");
  const restoreBtn = modal.findAllByType("button").find((b) => collectText(b).trim() === "还原");
  assert.ok(restoreBtn, "expected restore label after toggling fullscreen");
  await act(async () => restoreBtn.props.onClick());
  assert.equal(modal.props["data-fullscreen"], "false");
  const practice = modal.findAllByType("a").find(a => collectText(a).includes("练习这个知识点"));
  assert.equal(new URL(practice.props.href, "http://localhost").searchParams.get("topic"), question.skill);
  await act(async () => modal.findAllByType("button").find(b => collectText(b).trim() === "关闭讲解").props.onClick());
  assert.equal(view.root.findAllByProps({ "data-testid": "question-reference-modal" }).length, 0);
  assert.equal(origin.focus.mock.callCount(), 1);
  assert.equal(origin.scrollIntoView.mock.calls[0].arguments[0].block, "center");

  // Under mobile viewport, QuestionReferenceModal omits the fullscreen toggle so close button stays first focusable
  const prevMatchMedia = globalThis.window.matchMedia;
  globalThis.window.matchMedia = (query) => ({
    matches: /max-width:\s*768px/.test(query),
    media: query,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
  });
  try {
    const mobileView = await mountView(t, h(Questions), { route: "/library/questions" });
    await act(async () =>
      mobileView.root
        .findAllByType("button")
        .find((b) => collectText(b).trim() === "参考讲解")
        .props.onClick(),
    );
    const mobileModal = mobileView.root.findByProps({ "data-testid": "question-reference-modal" });
    assert.equal(mobileModal.props["data-fullscreen"], "false");
    const modalButtons = mobileModal.findAllByType("button");
    assert.equal(
      modalButtons.find((b) => collectText(b).trim() === "全屏"),
      undefined,
      "fullscreen button must be omitted from mobile DOM so useDialogFocusTrap never traps on a hidden node",
    );
    assert.equal(collectText(modalButtons[0]).trim(), "关闭讲解");
  } finally {
    globalThis.window.matchMedia = prevMatchMedia;
  }
});

test("Questions renders question answers and rubrics via UnifiedProse", async (t) => {
  setupEnv(t);
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath.startsWith("/bank?")) {
      return {
        total: 1,
        items: [
          {
            id: 10,
            short_code: "Q-RAG-10",
            title: "如何用 pgvector 和 Redis 平衡 RAG 召回与延迟？",
            topic: "rag",
            difficulty: 4,
            tags: ["RAG", "pgvector"],
          },
        ],
        facets: { topics: [{ name: "rag", count: 1 }] },
      };
    }
    if (reqPath === "/bank/Q-RAG-10") {
      return {
        id: 10,
        short_code: "Q-RAG-10",
        title: "如何用 pgvector 和 Redis 平衡 RAG 召回与延迟？",
        qtype: "open",
        topic: "rag",
        difficulty: 4,
        source_type: "USER_PRIVATE",
        answer_html: "> [!TIP]\n> 先分流热词缓存，再用 HNSW 迭代扫描保召回。",
        rubric: {
          points: [
            { title: "召回架构", detail: "讲清向量检索与 BM25 RRF 融合", weight: 40 },
            { title: "延迟治理", detail: "给出 Redis 语义缓存与超时降级方案", weight: 60 },
          ],
        },
      };
    }
    throw new Error(`Unexpected GET ${reqPath}`);
  });

  const view = await mountView(t, h(Questions), { route: "/library/questions" });
  const refBtn = view.root
    .findAllByType("button")
    .find((btn) => collectText(btn).trim() === "参考讲解");
  assert.ok(refBtn);

  await act(async () => {
    refBtn.props.onClick();
    await flush();
  });

  const out = JSON.stringify(view.toJSON());
  assert.match(out, /cp-prose-callout--tip/);
  assert.match(out, /评分要点/);
  assert.match(out, /召回架构/);
  assert.match(out, /延迟治理/);
});

// ============================================================================
// 2. Library 6-Module Orthogonal Architecture & Dual-Tab Materials / Podcasts
// ============================================================================

test("Library home displays 6 orthogonal modules (2x3), keeps mini podcast bar, and routes /library/podcasts to Materials podcast tab", async (t) => {
  setupEnv(t);
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: { uploaded_file: 1, library_note: 1, library_question: 42, library_interview_set: 1, project_dossier: 2, jd_source: 0 },
    total_ready: 47,
  }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/library/summary") {
      return {
        counts: {
          memory: 2,
          core_memory: 1,
          projects: 2,
          questions: 42,
          admitted_notes: 5,
          interview_sets: 1,
          notes: 6,
          study_notes: 1,
          podcasts_previewable: 1,
          materials: 2,
          history: 7,
        },
        recent_note_titles: ["RAG 复盘"],
        audio_capabilities: { tts_configured: true, asr_configured: false },
        podcasts: {
          episodes: [
            {
              id: 9,
              question_id: 10,
              title: "RAG 召回与重排通勤讲解",
              topic: "RAG",
              status: "ready",
              duration_seconds: 240,
              position_seconds: 65,
            },
          ],
          playlists: [],
        },
      };
    }
    if (reqPath === "/podcasts") {
      return {
        episodes: [
          {
            id: 9,
            question_id: 10,
            title: "RAG 召回与重排通勤讲解",
            topic: "RAG",
            status: "ready",
            duration_seconds: 240,
            position_seconds: 65,
          },
        ],
        playlists: [],
      };
    }
    if (reqPath.startsWith("/study/notes?")) return { items: [] };
    if (reqPath === "/knowledge/documents" || reqPath.startsWith("/knowledge/documents?")) {
      return { items: [], supported_suffixes: [], max_file_bytes: 52428800 };
    }
    throw new Error(`Unexpected GET ${reqPath}`);
  });

  const view = await mountView(
    t,
    h(
      Routes,
      null,
      h(Route, { path: "/library/:section?", element: h(Library) }),
    ),
    { route: "/library" },
  );

  const home = view.root.findByProps({ "data-testid": "library-bento-home" });
  assert.ok(home.findByProps({ "data-testid": "bento-card-materials" }));
  assert.ok(home.findByProps({ "data-testid": "bento-card-questions" }));
  assert.ok(home.findByProps({ "data-testid": "bento-card-memory" }));
  assert.ok(home.findByProps({ "data-testid": "bento-card-podcasts" }));
  assert.ok(home.findByProps({ "data-testid": "bento-asset-docs" }));
  assert.ok(home.findByProps({ "data-testid": "bento-asset-projects" }));
  assert.ok(home.findByProps({ "data-testid": "bento-asset-jds" }));
  assert.ok(home.findByProps({ "data-testid": "bento-asset-notes" }));
  assert.ok(home.findByProps({ "data-testid": "bento-row-wrong" }));
  assert.ok(home.findByProps({ "data-testid": "bento-row-dreaming" }));

  const homeText = collectText(view.toJSON());
  assert.match(homeText, /资料库/);
  assert.match(homeText, /参考文档/);
  assert.match(homeText, /项目档案/);
  assert.match(homeText, /收藏 JD/);
  assert.match(homeText, /复习笔记/);
  assert.match(homeText, /我的题库/);
  assert.match(homeText, /错题本/);
  assert.match(homeText, /面经拆题/);
  assert.match(homeText, /长期记忆/);
  assert.match(homeText, /夜间整理/);
  assert.match(homeText, /播客/);
  assert.doesNotMatch(homeText, /1 分钟复测|今日待复测|零落盘|四态/);

  // Memory card shows durable count (2) and pinned core count (1)
  const memoryCard = view.root.findByProps({ "data-testid": "bento-card-memory" });
  assert.match(collectText(memoryCard), /2\s*条/);
  assert.match(collectText(memoryCard), /1 条核心置顶/);

  // /library/podcasts route renders dedicated Podcasts pillar workspace + pillar switcher
  const podRouteView = await mountView(
    t,
    h(
      Routes,
      null,
      h(Route, { path: "/library/:section?", element: h(Library) }),
    ),
    { route: "/library/podcasts" },
  );
  assert.ok(podRouteView.root.findByProps({ "data-testid": "podcasts-pillar-workspace" }));
  const podSwitch = podRouteView.root.findByProps({ "data-testid": "library-pillar-switch-podcasts" });
  assert.equal(podSwitch.props["aria-current"], "page");
});

test("Materials dual-tab switches cleanly and renders study note body via UnifiedProse", async (t) => {
  setupEnv(t);
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: { uploaded_file: 0, library_note: 1, library_question: 0, library_interview_set: 0, project_dossier: 0, jd_source: 0 },
    total_ready: 1,
  }));
  t.mock.method(knowledgeApi, "listDocuments", async () => ({
    items: [], supported_suffixes: [], max_file_bytes: 52428800,
  }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath.startsWith("/study/notes?")) {
      return { items: [{ id: 5, title: "Agent 容错设计笔记", updated_at: "2026-12-06T09:00:00Z" }] };
    }
    if (reqPath === "/study/notes/5") {
      return {
        id: 5,
        title: "Agent 容错设计笔记",
        updated_at: "2026-12-06T09:00:00Z",
        version_id: 6325,
        versions: [{id: 6325}, {id: 5155}, {id: 3299}],
        sources: [{message_id: 8227, quote: "保证外部副作用幂等。"}, {message_id: 8431, quote: "工具重试"}],
        body: "## 幂等键设计\n\n> [!WARNING]\n> 工具重试必须保证外部副作用幂等。 [消息 8227] [Message 8431]\n\n用户自己的 [消息 10]",
      };
    }
    if (reqPath === "/podcasts") return { episodes: [], playlists: [] };
    throw new Error(`Unexpected GET ${reqPath}`);
  });

  const view = await mountView(t, h(Materials), { route: "/library/materials" });
  const openBtn = view.root
    .findAllByType("button")
    .find((btn) => collectText(btn).trim() === "打开笔记");
  assert.ok(openBtn);

  await act(async () => {
    openBtn.props.onClick();
    await flush();
  });
  assert.match(JSON.stringify(view.toJSON()), /cp-prose-callout--warning/);

  assert.doesNotMatch(collectText(view.root), /8227|8431|5155|3299/);
  assert.match(collectText(view.root), /来源 1/);
  assert.match(collectText(view.root), /来源 2/);
  assert.match(collectText(view.root), /消息 10/);
  const versions = view.root.findAllByType("option").filter((n) => typeof n.props.value === "number");
  assert.deepEqual(versions.map((n) => [n.props.value, collectText(n).trim()]), [[5155, "版本 2"], [3299, "版本 1"]]);
  await act(async () => {
    view.root.findAllByType("button").find((item) => collectText(item) === "编辑笔记").props.onClick();
    await flush();
  });
  assert.doesNotMatch(view.root.findByType("textarea").props.value, /8227|8431/);

  const docsTab = view.root.findByProps({ "data-testid": "materials-tab-docs" });
  await act(async () => {
    docsTab.props.onClick();
    await flush();
  });
  assert.equal(view.root.findByProps({ "data-testid": "materials-tab-docs" }).props["aria-selected"], true);
});

// ============================================================================
// 3. LongTermMemorySection Direct CRUD & Core Pin Toggle
// ============================================================================

test("LongTermMemorySection filters out short_term memories and supports direct create, inline edit, Core pin toggle, and delete", async (t) => {
  setupEnv(t);
  let items = [
    {
      id: 101,
      mtype: "Identity",
      tier: "core",
      content: "5 年分布式与 AI Agent 架构经验",
      source: "USER",
      status: "ACTIVE",
      revision: 1,
    },
    {
      id: 102,
      mtype: "CareerGoal",
      tier: "long_term",
      content: "目标拿到一线大厂 AI 应用架构师 Offer",
      source: "AI_AUTO",
      status: "ACTIVE",
      revision: 1,
    },
    {
      id: 204,
      mtype: "ProjectUnderstanding",
      tier: "long_term",
      content: "项目只记录本人贡献",
      source: "RULE_EXTRACT",
      status: "ACTIVE",
    },
    {
      id: 205,
      mtype: "FuturePrivateKind",
      tier: "long_term",
      content: "不识别的分类仍保留内容",
      source: "UNKNOWN_FUTURE_SOURCE",
      status: "ACTIVE",
    },
    {
      id: 103,
      mtype: "WorkingFocus",
      tier: "short_term",
      content: "今天临时练习的一道 SQL 题（不应出现在长期记忆库）",
      source: "SYSTEM",
      status: "ACTIVE",
      revision: 1,
    },
  ];
  const calls = { post: [], patch: [], del: [] };

  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/memory/dream-reports/latest") return { report: null };
    if (reqPath === "/memory") {
      return { items, core_budget: { used_tokens: 80, limit_tokens: 500 } };
    }
    throw new Error(`Unexpected GET ${reqPath}`);
  });
  t.mock.method(api, "post", async (reqPath, body) => {
    calls.post.push([reqPath, body]);
    if (calls.post.length === 1) return { action: "rejected" };
    const created = { id: 104, status: "ACTIVE", revision: 1, source: "USER", ...body };
    items = [created, ...items];
    return { item: created, action: "added" };
  });
  t.mock.method(api, "patch", async (reqPath, body) => {
    calls.patch.push([reqPath, body]);
    const id = Number(reqPath.split("/").pop());
    items = items.map((it) => (it.id === id ? { ...it, ...body, revision: (it.revision ?? 1) + 1 } : it));
    return { item: items.find((it) => it.id === id), action: "updated" };
  });
  t.mock.method(api, "del", async (reqPath) => {
    calls.del.push(reqPath);
    const id = Number(reqPath.split("/").pop());
    items = items.filter((it) => it.id !== id);
    return { id, status: "DISMISSED" };
  });

  const view = await mountView(t, h(LongTermMemorySection), { route: "/library/memory" });
  const initialText = collectText(view.toJSON());
  assert.match(initialText, /5 年分布式与 AI Agent 架构经验/);
  assert.match(initialText, /目标拿到一线大厂 AI 应用架构师 Offer/);
  assert.doesNotMatch(initialText, /今天临时练习的一道 SQL 题/);
  assert.match(initialText, /规则提取/);
  assert.match(initialText, /不识别的分类仍保留内容/);
  assert.doesNotMatch(initialText, /RULE_EXTRACT|FuturePrivateKind|UNKNOWN_FUTURE_SOURCE/);
  // Standard user must NOT see Prompt Inspector link or copy
  assert.doesNotMatch(initialText, /Prompt 透视/);

  // Owner / Developer still sees Prompt Inspector link
  const ownerView = await mountView(t, h(LongTermMemorySection), {
    route: "/library/memory",
    session: { isOwner: true },
  });
  assert.match(collectText(ownerView.toJSON()), /Prompt 透视/);

  // Category filter pill: 求职目标
  await act(async () => {
    view.root.findByProps({ "data-testid": "ltm-filter-career" }).props.onClick();
    await flush();
  });
  assert.equal(view.root.findAllByProps({ "data-testid": "ltm-card-101" }).length, 0);
  assert.equal(view.root.findAllByProps({ "data-testid": "ltm-card-102" }).length, 1);

  await act(async () => {
    view.root.findByProps({ "data-testid": "ltm-filter-all" }).props.onClick();
    await flush();
  });

  // Create new memory (+ 新增记忆)
  await act(async () => {
    view.root.findByProps({ "data-testid": "ltm-add-toggle" }).props.onClick();
    await flush();
  });
  await act(async () => {
    view.root
      .findByProps({ "aria-label": "记忆内容" })
      .props.onChange({ target: { value: "回答系统设计题优先讲清 SLA 与故障降级边界" } });
  });
  await act(async () => {
    view.root.findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.match(collectText(view.toJSON()), /未确认记忆已保存/);
  assert.equal(view.root.findByProps({ "aria-label": "记忆内容" }).props.value, "回答系统设计题优先讲清 SLA 与故障降级边界");
  await act(async () => {
    view.root.findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.equal(calls.post[0][0], "/memory");
  assert.equal(calls.post[0][1].content, "回答系统设计题优先讲清 SLA 与故障降级边界");
  assert.match(collectText(view.toJSON()), /SLA 与故障降级边界/);

  // Toggle Core pin on item 102
  await act(async () => {
    view.root.findByProps({ "data-testid": "ltm-pin-102" }).props.onClick();
    await flush();
  });
  assert.deepEqual(calls.patch[0], ["/memory/102", { tier: "core", expected_revision: 1 }]);

  // Inline edit on item 101
  const card101 = view.root.findByProps({ "data-testid": "ltm-card-101" });
  const editBtn = card101
    .findAllByType("button")
    .find((btn) => collectText(btn).trim() === "编辑");
  assert.ok(editBtn);
  await act(async () => {
    editBtn.props.onClick();
    await flush();
  });
  const textarea = view.root.findByProps({ "aria-label": "编辑记忆内容" });
  await act(async () => {
    textarea.props.onChange({ target: { value: "6 年高并发与多智能体架构经验" } });
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "ltm-card-101" }).findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.equal(calls.patch[1][0], "/memory/101");
  assert.equal(calls.patch[1][1].content, "6 年高并发与多智能体架构经验");

  // Delete item 102
  await act(async () => {
    view.root.findByProps({ "data-testid": "ltm-delete-102" }).props.onClick();
    await flush();
  });
  assert.deepEqual(calls.del, []);
  const dialog = () => view.root.findByProps({ role: "dialog" });
  await act(async () => {
    dialog().findAllByType("button").find((n) => collectText(n).trim() === "取消").props.onClick({});
    await flush();
  });
  assert.deepEqual(calls.del, []);
  await act(async () => {
    view.root.findByProps({ "data-testid": "ltm-delete-102" }).props.onClick();
    await flush();
  });
  await act(async () => {
    dialog().findAllByType("button").find((n) => collectText(n).trim() === "删除记忆").props.onClick({});
    await flush();
  });
  assert.deepEqual(calls.del, ["/memory/102"]);
  assert.equal(view.root.findAllByProps({ "data-testid": "ltm-card-102" }).length, 0);
});

// ============================================================================
// 4. Zero-Manual-Form Ephemeral Project Scan UI
// ============================================================================

test("Projects removes manual ProjectForm modal and supports URL scan, ephemeral zero-persistence upload, resync, and lightweight inline edit", async (t) => {
  setupEnv(t);
  let projectItems = [
    {
      id: 21,
      name: "HybridRAG Engine",
      kind: "github",
      repo_url: "https://github.com/example/hybrid-rag",
      description: "基于 pgvector 与 Redis 的多路混合检索引擎",
      meta: {
        stack: ["FastAPI", "pgvector", "Redis"],
        key_highlights: ["Top-5 召回率提升 28%"],
        interview_probes: ["如何平衡 HNSW 召回与 P95 延迟？"],
        raw_file_persisted: false,
      },
    },
  ];
  const calls = { post: [], upload: [], patch: [] };
  let topology = "cloud";
  let receipt = true;

  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/runtime/capabilities") {
      if (topology === "offline") throw new Error("unreachable");
      return { topology };
    }
    if (reqPath === "/projects") return { items: projectItems };
    throw new Error(`Unexpected GET ${reqPath}`);
  });
  t.mock.method(api, "post", async (reqPath, body) => {
    calls.post.push([reqPath, body]);
    if (reqPath === "/projects/scan-url") {
      const created = {
        id: 22,
        name: "AgentOps Gateway",
        kind: "github",
        repo_url: body.url,
        description: "多智能体工具调用网关",
        meta: { stack: ["Python", "LangGraph"], raw_file_persisted: false },
      };
      projectItems = [created, ...projectItems];
      return { imported: true, project: created, memories_updated: [{ id: 1, content: "m1", mtype: "ProjectUnderstanding" }] };
    }
    if (reqPath === "/projects/21/resync") {
      return { project: projectItems.find((item) => item.id === 21), fetch_status: "live_edge", memories_updated: [{ id: 2, content: "m2", mtype: "ProjectUnderstanding" }] };
    }
    throw new Error(`Unexpected POST ${reqPath}`);
  });
  t.mock.method(api, "upload", async (reqPath, form) => {
    calls.upload.push([reqPath, form]);
    if (!receipt) return { imported: true };
    const created = {
      id: 23,
      name: "Resume Portfolio",
      kind: "ephemeral_upload",
      repo_url: "",
      description: "零落盘瞬时解析生成的项目档案",
      meta: { stack: ["TypeScript", "React"], raw_file_persisted: false },
    };
    projectItems = [created, ...projectItems];
    return {
      imported: true,
      project: created,
      memories_updated: [{ id: 3, content: "m3", mtype: "ProjectUnderstanding" }],
      raw_file_persisted: false,
    };
  });
  t.mock.method(api, "patch", async (reqPath, body) => {
    calls.patch.push([reqPath, body]);
    return { id: 21, name: "HybridRAG Engine", profile: body.profile };
  });

  const view = await mountView(t, h(Projects), { route: "/library/projects" });
  const text = collectText(view.toJSON());
  const search = view.root.findByProps({ "aria-label": "搜索项目名、技术栈或摘要" });
  assert.equal(search.props.placeholder, "搜项目或技术栈");

  // Zero manual creation modal
  assert.doesNotMatch(text, /新增项目/);
  // Prominent privacy badge
  const privacyBadge = view.root.findByProps({ "data-testid": "ephemeral-privacy-badge" });
  assert.match(collectText(privacyBadge), /不长期保存原文件/);
  // /grill CTA present (humanized label without raw slash command)
  assert.match(text, /在聊天中深挖/);

  // URL scan
  const urlInput = view.root.findByProps({ "data-testid": "project-url-input" });
  await act(async () => {
    urlInput.props.onChange({ target: { value: "https://github.com/example/agentops" } });
  });
  await act(async () => {
    view.root.findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.equal(view.root.findAllByProps({ "data-testid": "project-scan-consent-checkbox" }).length, 0);
  assert.match(text, /配对的在线设备/);
  assert.deepEqual(calls.post[0], [
    "/projects/scan-url",
    { url: "https://github.com/example/agentops", acknowledge_source_transfer: false },
  ]);

  // Check deployment before sending ZIP bytes. Plain documents still upload directly.
  const fileInput = view.root.findByProps({ "data-testid": "project-ephemeral-file" });
  for (topology of ["cloud", "unknown", "offline"]) {
    await act(async () => {
      fileInput.props.onChange({ target: { files: [new File(["PK"], "repo.ZIP")] } });
      await flush();
    });
    assert.equal(calls.upload.length, 0);
    assert.match(collectText(view.toJSON()), /文件未上传/);
  }
  topology = "self_hosted";
  const fakeZip = new File(["PK"], "portfolio.zip", { type: "application/zip" });
  await act(async () => {
    fileInput.props.onChange({ target: { files: [fakeZip] } });
    await flush();
  });
  assert.equal(view.root.findAllByProps({ "data-testid": "privacy-redaction-modal" }).length, 0);
  assert.equal(calls.upload.length, 1);
  assert.equal(calls.upload[0][0], "/projects/scan-ephemeral-upload");
  assert.equal(calls.upload[0][1].has("redaction_map"), false);
  assert.equal(calls.upload[0][1].get("file")?.name, "portfolio.zip");

  topology = "cloud";
  receipt = false;
  await act(async () => {
    fileInput.props.onChange({ target: { files: [new File(["text"], "resume.txt")] } });
    await flush();
  });
  assert.equal(calls.upload.length, 2);
  assert.match(collectText(view.toJSON()), /未返回已保存资料的回执/);
  assert.doesNotMatch(collectText(view.toJSON()), /已解析「项目档案」/);

  // Resync button on URL-backed project
  await act(async () => {
    view.root.findByProps({ "data-testid": "project-resync-21" }).props.onClick();
    await flush();
  });
  assert.equal(calls.post[1][0], "/projects/21/resync");

  // Lightweight inline text edit
  const card21 = view.root.findByProps({ "data-testid": "project-card-21" });
  const editSummaryBtn = card21
    .findAllByType("button")
    .find((btn) => collectText(btn).trim() === "编辑摘要");
  assert.ok(editSummaryBtn);
  await act(async () => {
    editSummaryBtn.props.onClick();
    await flush();
  });
  await act(async () => {
    view.root
      .findByProps({ "aria-label": "编辑 HybridRAG Engine 摘要" })
      .props.onChange({ target: { value: "主导 RRF 混合检索与 Semantic Cache 优化" } });
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "project-card-21" }).findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.equal(calls.patch[0][0], "/projects/21/profile");
  assert.equal(calls.patch[0][1].profile.background, "主导 RRF 混合检索与 Semantic Cache 优化");
});

// ============================================================================
// 5. Async Non-Blocking Interview Notes + AI Rationale + RL Feedback Loop
// ============================================================================

test("InterviewNotes supports non-blocking async import, renders AI rationale + UnifiedProse, RL -1 dismiss, and 30-day RL +1 salvage drawer", async (t) => {
  setupEnv(t);
  let admitted = [
    {
      id: 301,
      question_id: 301,
      short_code: "Q-CUR-301",
      title: "结合 HybridRAG Engine，如何设计多路召回的降级与限流策略？",
      topic: "rag",
      difficulty: 4,
      company: "字节跳动",
      trace_id: 501,
      decision_source: "llm",
      skill: "检索增强生成",
      original_title: "向量检索怎样降级？",
      ai_action: "ADAPT",
      confidence: 0.94,
      ai_rationale: "高匹配你的 HybridRAG Engine 项目栈，已改写为项目深挖视角。",
      matched_project: "HybridRAG Engine",
      answer_markdown: "> [!IMPORTANT]\n> 先定义 P99 超时阈值，超时后平滑降级至 BM25 + 热门缓存。",
    },
  ];
  let filtered = [
    {
      trace_id: 502,
      source_kind: "text",
      title: "什么是 RAG 中的 RRF 融合算法？",
      ai_action: "SKIP",
      confidence: 0.89,
      ai_rationale: "与现有题库 Q-EX-1 语义高度重复，自动跳过。",
      created_at: "2026-12-06T08:00:00Z",
    },
  ];
  const postCalls = [];

  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/bank/curation/admitted") return { items: admitted, total: admitted.length };
    if (reqPath === "/bank/curation/filtered") return { items: filtered, total: filtered.length, window_days: 30 };
    if (reqPath === "/bank/interview-sets") return { items: [] };
    throw new Error(`Unexpected GET ${reqPath}`);
  });
  t.mock.method(api, "post", async (reqPath, body) => {
    postCalls.push([reqPath, body]);
    if (reqPath === "/tasks/import-interview-notes") {
      return { id: "task-import-99", kind: "import_interview_notes", status: "queued" };
    }
    if (reqPath === "/bank/curation/501/feedback") {
      admitted = admitted.filter((item) => item.trace_id !== 501);
      return { trace_id: 501, action: "dismiss", explicit_reward: -1, archived: true };
    }
    if (reqPath === "/bank/curation/502/feedback") {
      const salvaged = filtered.find((item) => item.trace_id === 502);
      filtered = filtered.filter((item) => item.trace_id !== 502);
      if (salvaged) {
        admitted = [
          {
            id: 302,
            title: salvaged.title,
            trace_id: 502,
            ai_action: "ADMIT",
            confidence: 0.9,
            ai_rationale: "用户从过滤池手动捞回入库。",
            answer_markdown: "### RRF 公式与实现要点",
          },
          ...admitted,
        ];
      }
      return { trace_id: 502, action: "salvage", explicit_reward: 1, admitted_question_id: 302 };
    }
    throw new Error(`Unexpected POST ${reqPath}`);
  });

  const view = await mountView(t, h(InterviewNotes), { route: "/library/notes" });
  const initialOut = JSON.stringify(view.toJSON());
  const search = view.root.findByProps({ "aria-label": "搜索真题、公司、关联项目或 AI 理由" });
  assert.equal(search.props.placeholder, "搜题目、公司或项目");

  // Old manual batch approval queue is completely gone
  assert.doesNotMatch(initialOut, /审核入库/);
  assert.doesNotMatch(initialOut, /待审核批次/);

  // AI rationale badge + matched project + UnifiedProse answer rendered
  assert.match(initialOut, /AI 入库理由/);
  assert.match(collectText(view.root), /向量检索怎样降级/);
  assert.match(collectText(view.root), /检索增强生成/);
  assert.match(initialOut, /结合经历改写/);
  assert.match(initialOut, /94%/);
  assert.match(initialOut, /HybridRAG Engine/);
  assert.match(initialOut, /cp-prose-callout--important/);
  assert.match(initialOut, /带入聊天开练/);

  // Async import modal: submit -> POST /tasks/import-interview-notes -> closes immediately with toast
  await act(async () => {
    view.root.findByProps({ "data-testid": "open-async-import" }).props.onClick();
    await flush();
  });
  assert.ok(view.root.findByProps({ "data-testid": "async-import-modal" }));
  await act(async () => {
    view.root
      .findByProps({ "data-testid": "import-notes-text" })
      .props.onChange({ target: { value: "1. 如何评测多智能体系统的工具调用准确率？" } });
  });
  await act(async () => {
    view.root
      .findByProps({ "data-testid": "async-import-modal" })
      .findByType("form")
      .props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.equal(postCalls[0][0], "/tasks/import-interview-notes");
  assert.equal(view.root.findAllByProps({ "data-testid": "async-import-modal" }).length, 0);
  assert.match(
    collectText(view.root.findByProps({ "data-testid": "curation-toast" })),
    /已加入后台异步解析 · 进度实时同步至右上角任务与消息中心/,
  );

  // 1-click RL -1 dismiss
  await act(async () => {
    view.root.findByProps({ "data-testid": "curation-dismiss-501" }).props.onClick();
    await flush();
  });
  assert.deepEqual(postCalls[1], ["/bank/curation/501/feedback", { action: "dismiss" }]);
  assert.equal(view.root.findAllByProps({ "data-testid": "curation-admitted-501" }).length, 0);

  // Open 30-day AI Auto-Filter Pool drawer and salvage (RL +1)
  await act(async () => {
    view.root.findByProps({ "data-testid": "curation-filtered-toggle" }).props.onClick();
    await flush();
  });
  const drawerText = collectText(view.root.findByProps({ "data-testid": "curation-filtered-list" }));
  assert.match(drawerText, /什么是 RAG 中的 RRF 融合算法/);
  assert.match(drawerText, /语义高度重复/);
  assert.doesNotMatch(drawerText, /来源 text|置信度/);
  assert.match(drawerText, /粘贴文本/);

  await act(async () => {
    view.root.findByProps({ "data-testid": "curation-salvage-502" }).props.onClick();
    await flush();
  });
  assert.deepEqual(postCalls[2], ["/bank/curation/502/feedback", { action: "salvage" }]);
  assert.ok(view.root.findByProps({ "data-testid": "curation-admitted-502" }));
});

// ============================================================================
test("library.css references only defined --cp-* tokens and library components avoid window.confirm/prompt", () => {
  const libraryCss = readFileSync(path.resolve("src/interview/library/library.css"), "utf8");
  const tokensCss = readFileSync(path.resolve("src/interview/styles/tokens-v4.css"), "utf8");
  const definedTokens = new Set(
    [...tokensCss.matchAll(/(--cp-[a-z0-9-]+)\s*:/gi)].map((m) => m[1]),
  );
  const referencedTokens = [
    ...new Set([...libraryCss.matchAll(/var\((--cp-[a-z0-9-]+)/gi)].map((m) => m[1])),
  ];
  const missingTokens = referencedTokens.filter((tok) => !definedTokens.has(tok));
  assert.deepEqual(
    missingTokens,
    [],
    `undefined --cp-* tokens in library.css: ${missingTokens.join(", ")}`,
  );

  for (const rel of [
    "src/interview/library/Library.tsx",
    "src/interview/library/LongTermMemorySection.tsx",
    "src/interview/library/Collections.tsx",
    "src/interview/library/MaterialsHub.tsx",
    "src/interview/library/ProjectsPanel.tsx",
    "src/interview/library/ProjectIngestPanel.tsx",
    "src/interview/library/ExamHistoryPanel.tsx",
    "src/interview/library/StudyNotesPanel.tsx",
    "src/interview/library/InterviewNotes.tsx",
  ]) {
    const src = readFileSync(path.resolve(rel), "utf8");
    assert.doesNotMatch(src, /window\.(confirm|prompt)/, `${rel} must not call window.confirm/prompt`);
  }
});
