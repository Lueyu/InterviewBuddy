import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import Competency from "../src/interview/library/Competency.tsx";
import { Materials, Projects } from "../src/interview/library/Collections.tsx";
import InterviewNotes from "../src/interview/library/InterviewNotes.tsx";
import Library from "../src/interview/library/Library.tsx";
import LongTermMemorySection from "../src/interview/library/LongTermMemorySection.tsx";
import Questions from "../src/interview/library/Questions.tsx";
import StudyPlanCalendarBoard from "../src/interview/library/StudyPlanCalendarBoard.tsx";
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
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/memory") {
      return {
        items: [
          { id: 1, mtype: "Identity", tier: "core", content: "4 年 LLM 后端工程师", status: "ACTIVE" },
          { id: 2, mtype: "CareerGoal", tier: "long_term", content: "冲刺 P6 AI Agent 岗位", status: "ACTIVE" },
          { id: 3, mtype: "WorkingFocus", tier: "short_term", content: "临时会话焦点", status: "ACTIVE" },
        ],
      };
    }
    if (reqPath === "/projects") return { items: [{ id: 1 }, { id: 2 }] };
    if (reqPath === "/bank?limit=1") return { total: 42 };
    if (reqPath === "/bank/curation/admitted") return { items: [{ trace_id: 1 }], total: 5 };
    if (reqPath === "/bank/interview-sets") return { items: [{ id: "set-1" }] };
    if (reqPath === "/study/notes") return { items: [{ id: 1, title: "RAG 复盘", updated_at: "2026-12-06T10:00:00Z" }] };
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
    if (reqPath === "/exams/history") return { total_count: 7, history: [] };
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

  const grid = view.root.findByProps({ "data-testid": "library-orthogonal-grid" });
  const cards = grid.findAll(
    (node) =>
      node.type === "a" &&
      typeof node.props?.["data-testid"] === "string" &&
      node.props["data-testid"].startsWith("library-card-"),
  );
  const cardIds = cards.map((c) => c.props["data-testid"]);
  assert.deepEqual(cardIds, [
    "library-card-memory",
    "library-card-projects",
    "library-card-questions",
    "library-card-notes",
    "library-card-materials",
    "library-card-history",
  ]);

  const homeText = collectText(view.toJSON());
  assert.match(homeText, /长期记忆/);
  assert.match(homeText, /经历与项目库/);
  assert.match(homeText, /我的题库/);
  assert.match(homeText, /面经素材库/);
  assert.match(homeText, /学习资料与播客/);
  assert.match(homeText, /评测历史/);
  assert.match(homeText, /继续通勤播客/);
  assert.match(homeText, /导入面经/);
  // Memory count excludes short_term WorkingFocus (2 durable memories, not 3)
  const memoryCard = view.root.find(
    (node) => node.type === "a" && node.props?.["data-testid"] === "library-card-memory",
  );
  assert.match(collectText(memoryCard), /2\s*条记忆/);
  assert.match(collectText(memoryCard), /1 条核心置顶/);

  // /library/podcasts route renders Materials with initialTab="podcasts"
  const podRouteView = await mountView(
    t,
    h(
      Routes,
      null,
      h(Route, { path: "/library/:section?", element: h(Library) }),
    ),
    { route: "/library/podcasts" },
  );
  const podTab = podRouteView.root.findByProps({ "data-testid": "materials-tab-podcasts" });
  assert.equal(podTab.props["aria-selected"], true);
});

test("Materials dual-tab switches cleanly and renders study note body via UnifiedProse", async (t) => {
  setupEnv(t);
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath.startsWith("/study/notes?")) {
      return { items: [{ id: 5, title: "Agent 容错设计笔记", updated_at: "2026-12-06T09:00:00Z" }] };
    }
    if (reqPath === "/study/notes/5") {
      return {
        id: 5,
        title: "Agent 容错设计笔记",
        updated_at: "2026-12-06T09:00:00Z",
        version_id: 1,
        body: "## 幂等键设计\n\n> [!WARNING]\n> 工具重试必须保证外部副作用幂等。",
      };
    }
    if (reqPath === "/podcasts") return { episodes: [], playlists: [] };
    if (reqPath.startsWith("/knowledge/documents")) return { items: [], supported_suffixes: [], max_file_bytes: 52428800 };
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

  const podTab = view.root.findByProps({ "data-testid": "materials-tab-podcasts" });
  await act(async () => {
    podTab.props.onClick();
    await flush();
  });
  assert.equal(view.root.findByProps({ "data-testid": "materials-tab-podcasts" }).props["aria-selected"], true);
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
    if (reqPath === "/memory") {
      return { items, core_budget: { used_tokens: 80, limit_tokens: 500 } };
    }
    throw new Error(`Unexpected GET ${reqPath}`);
  });
  t.mock.method(api, "post", async (reqPath, body) => {
    calls.post.push([reqPath, body]);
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
    return { deleted: true };
  });

  const view = await mountView(t, h(LongTermMemorySection), { route: "/library/memory" });
  const initialText = collectText(view.toJSON());
  assert.match(initialText, /5 年分布式与 AI Agent 架构经验/);
  assert.match(initialText, /目标拿到一线大厂 AI 应用架构师 Offer/);
  assert.doesNotMatch(initialText, /今天临时练习的一道 SQL 题/);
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
  assert.equal(calls.post[0][0], "/memory");
  assert.equal(calls.post[0][1].content, "回答系统设计题优先讲清 SLA 与故障降级边界");
  assert.match(collectText(view.toJSON()), /SLA 与故障降级边界/);

  // Toggle Core pin on item 102
  await act(async () => {
    view.root.findByProps({ "data-testid": "ltm-pin-102" }).props.onClick();
    await flush();
  });
  assert.deepEqual(calls.patch[0], ["/memory/102", { tier: "core" }]);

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
  const textarea = view.root.findByProps({ "aria-label": "编辑记忆 101" });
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

  t.mock.method(api, "get", async (reqPath) => {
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
      return { project: created, memories_updated: [{ id: 1, content: "m1", mtype: "ProjectUnderstanding" }] };
    }
    if (reqPath === "/projects/21/resync") {
      return { project: projectItems[0], memories_updated: [{ id: 2, content: "m2", mtype: "ProjectUnderstanding" }] };
    }
    throw new Error(`Unexpected POST ${reqPath}`);
  });
  t.mock.method(api, "upload", async (reqPath, form) => {
    calls.upload.push([reqPath, form]);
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

  // Zero manual creation modal
  assert.doesNotMatch(text, /新增项目/);
  // Prominent privacy badge
  const privacyBadge = view.root.findByProps({ "data-testid": "ephemeral-privacy-badge" });
  assert.match(collectText(privacyBadge), /绝不存储用户原文件/);
  // /grill CTA present
  assert.match(text, /在聊天中深挖 \(\/grill\)/);

  // URL scan
  const urlInput = view.root.findByProps({ "data-testid": "project-url-input" });
  await act(async () => {
    urlInput.props.onChange({ target: { value: "https://github.com/example/agentops" } });
  });
  await act(async () => {
    view.root.findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });
  const consentCheckbox = view.root.findByProps({ "data-testid": "project-scan-consent-checkbox" });
  assert.equal(consentCheckbox.props.checked, false);
  assert.deepEqual(calls.post[0], [
    "/projects/scan-url",
    { url: "https://github.com/example/agentops", acknowledge_source_transfer: false },
  ]);

  // Ephemeral upload now requires explicit PrivacyRedactionModal confirmation
  const fileInput = view.root.findByProps({ "data-testid": "project-ephemeral-file" });
  const fakeZip = new File(["PK"], "portfolio.zip", { type: "application/zip" });
  await act(async () => {
    fileInput.props.onChange({ target: { files: [fakeZip] } });
    await flush();
  });
  assert.equal(calls.upload.length, 0);
  assert.ok(view.root.findByProps({ "data-testid": "privacy-redaction-modal" }));
  await act(async () => {
    view.root.findByProps({ "data-testid": "privacy-redaction-confirm" }).props.onClick();
    await flush();
  });
  assert.equal(calls.upload[0][0], "/projects/scan-ephemeral-upload");
  assert.equal(calls.upload[0][1].has("redaction_map"), false);
  assert.notEqual(calls.upload[0][1].get("file")?.name, "portfolio.zip");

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

  // Old manual batch approval queue is completely gone
  assert.doesNotMatch(initialOut, /审核入库/);
  assert.doesNotMatch(initialOut, /待审核批次/);

  // AI rationale badge + matched project + UnifiedProse answer rendered
  assert.match(initialOut, /🤖 AI 入库理由/);
  assert.match(initialOut, /结合经历改写/);
  assert.match(initialOut, /94%/);
  assert.match(initialOut, /HybridRAG Engine/);
  assert.match(initialOut, /cp-prose-callout--important/);
  assert.match(initialOut, /💬 带入聊天开练/);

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

  await act(async () => {
    view.root.findByProps({ "data-testid": "curation-salvage-502" }).props.onClick();
    await flush();
  });
  assert.deepEqual(postCalls[2], ["/bank/curation/502/feedback", { action: "salvage" }]);
  assert.ok(view.root.findByProps({ "data-testid": "curation-admitted-502" }));
});

// ============================================================================
// 6. Competency AI Pre-Generated Target JD + Study Plan Calendar Board
// ============================================================================

test("Competency renders AI pre-generated Target JD card, pre-fills JobForm without blank state, and embeds StudyPlanCalendarBoard", async (t) => {
  setupEnv(t);
  const calendarFixture = {
    deadline: "2026-12-28",
    days_remaining: 21,
    weekly_attainment_pct: 60,
    completed_count: 3,
    total_count: 5,
    today_iso: "2026-12-08",
    daily_minutes: 60,
    overdue_count: 1,
    focus_domains: ["rag", "agent"],
    days: [
      {
        date: "2026-12-07",
        weekday: 0,
        weekday_label: "周一",
        is_today: false,
        minutes: 30,
        capacity_minutes: 60,
        items: [
          {
            item_key: "rag:review",
            title: "RAG RRF 复盘",
            kind: "review",
            est_minutes: 30,
            status: "completed",
            action_url: "/chat?skill=feynman&item=rag:review",
            completed_on: "2026-12-07",
          },
        ],
      },
      {
        date: "2026-12-08",
        weekday: 1,
        weekday_label: "周二",
        is_today: true,
        minutes: 45,
        capacity_minutes: 60,
        items: [
          {
            item_key: "agent:practice",
            title: "Agent 工具编排实战",
            kind: "practice",
            est_minutes: 45,
            status: "pending",
            action_url: "/chat?skill=drill&item=agent:practice",
            completed_on: null,
          },
        ],
      },
      {
        date: "2026-12-09",
        weekday: 2,
        weekday_label: "周三",
        is_today: false,
        minutes: 30,
        capacity_minutes: 60,
        items: [
          {
            item_key: "eval:mock",
            title: "评测基准模拟面试",
            kind: "mock",
            est_minutes: 30,
            status: "pending",
            action_url: "/chat?skill=mock&item=eval:mock",
            completed_on: null,
          },
        ],
      },
    ],
  };
  const postCalls = [];

  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/benchmark") {
      return {
        standard: { role: "AI Agent 应用开发工程师", level: "P6", version: "v1", jd_sample_count: 0, is_seed: true },
        rows: [
          {
            skill: { key: "rag", name: "RAG 检索增强" },
            weight_pct: 40,
            target_level: 4,
            current_level: 3.1,
            status: "BELOW_TARGET",
            evidence_coverage: 2,
            confidence: 0.7,
            next_step: "补强混合召回与重排评估",
          },
        ],
        target_jd: {
          id: null,
          origin: "rule_baseline",
          generation_mode: "degraded_no_llm",
          title: "AI Agent 应用开发工程师（P6）· 默认岗位基线 JD",
          role: "AI Agent 应用开发工程师",
          level: "P6",
          summary: "面向 AI Agent P6 的初始能力基线，结合 FastAPI 与 pgvector 项目背景定制。",
          requirements: [
            "负责多智能体编排与混合 RAG 系统设计",
            "建立自动化 Agent 评测与回归基线",
          ],
          keywords: ["FastAPI", "pgvector", "LangGraph"],
          skill_hits: ["RAG 检索增强"],
          text: "【目标岗位】AI Agent 应用开发工程师 · P6\n负责多智能体编排、RAG 混合检索与评测体系建设，要求熟悉 FastAPI 与 pgvector。",
        },
      };
    }
    if (reqPath === "/benchmark/jds") return { items: [], target_jd: null };
    if (reqPath === "/exams/history") return { total_count: 0, history: [] };
    if (reqPath === "/learning/daily-plan/calendar") return calendarFixture;
    throw new Error(`Unexpected GET ${reqPath}`);
  });
  t.mock.method(api, "post", async (reqPath, body) => {
    postCalls.push([reqPath, body]);
    if (reqPath === "/learning/daily-plan/reschedule") return { ok: true };
    if (reqPath === "/learning/daily-plan/natural") {
      return {
        ...calendarFixture,
        days_remaining: 14,
        daily_minutes: 90,
        weekly_attainment_pct: 75,
        applied: { daily_minutes: 90, instruction: body.instruction },
      };
    }
    throw new Error(`Unexpected POST ${reqPath}`);
  });

  const view = await mountView(t, h(Competency), { route: "/competency" });
  const text = collectText(view.toJSON());

  // Honest rule-baseline Target JD badge & details
  const aiBadge = view.root.findByProps({ "data-testid": "ai-synthesized-jd-badge" });
  assert.match(collectText(aiBadge), /默认对标基线（未调用模型）/);
  assert.match(text, /AI Agent 应用开发工程师（P6）· 默认岗位基线 JD/);
  assert.match(text, /💬 用 \/jd 校准/);
  assert.match(text, /FastAPI/);

  // Clicking "✎ 微调 / 粘贴真实 JD" pre-fills JobForm instead of showing blank fields!
  await act(async () => {
    view.root.findByProps({ "data-testid": "edit-target-jd-btn" }).props.onClick();
    await flush();
  });
  const jdTextarea = view.root.findByProps({ "aria-label": "岗位描述" });
  assert.match(jdTextarea.props.value, /多智能体编排/);
  const jdTitleInput = view.root.findByProps({ "aria-label": "JD 标题" });
  assert.match(jdTitleInput.props.value, /默认岗位基线 JD/);

  // StudyPlanCalendarBoard KPI, cards, view toggle, reschedule, and /plan natural prompt
  assert.match(collectText(view.root.findByProps({ "data-testid": "plan-countdown" })), /距目标一面 21 天/);
  assert.match(collectText(view.root.findByProps({ "data-testid": "plan-weekly-attainment" })), /本周达成率 60%/);
  assert.match(text, /✓ 自动核销/);
  assert.match(text, /▶ 今日待完成/);
  assert.match(text, /立即开练 →/);

  await act(async () => {
    view.root.findByProps({ "data-testid": "plan-view-month" }).props.onClick();
  });
  assert.equal(view.root.findByProps({ "data-testid": "plan-view-month" }).props["aria-pressed"], true);

  await act(async () => {
    view.root.findByProps({ "data-testid": "plan-reschedule-btn" }).props.onClick();
    await flush();
  });
  assert.equal(postCalls[0][0], "/learning/daily-plan/reschedule");

  await act(async () => {
    view.root.findByProps({ "data-testid": "plan-natural-toggle" }).props.onClick();
    await flush();
  });
  await act(async () => {
    view.root
      .findByProps({ "data-testid": "plan-natural-input" })
      .props.onChange({ target: { value: "2周后冲刺面试，每天90分钟" } });
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "plan-natural-form" }).props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.deepEqual(postCalls[1], [
    "/learning/daily-plan/natural",
    { instruction: "2周后冲刺面试，每天90分钟" },
  ]);
  assert.match(collectText(view.root.findByProps({ "data-testid": "plan-countdown" })), /距目标一面 14 天/);
});

// ============================================================================
// 7. Dual-Theme CSS Token Parity & Safety Guardrails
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
    "src/interview/library/InterviewNotes.tsx",
    "src/interview/library/Competency.tsx",
    "src/interview/library/StudyPlanCalendarBoard.tsx",
  ]) {
    const src = readFileSync(path.resolve(rel), "utf8");
    assert.doesNotMatch(src, /window\.(confirm|prompt)/, `${rel} must not call window.confirm/prompt`);
  }
});
