import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { knowledgeApi } from "../src/api/knowledge.ts";
import { setLocale } from "../src/i18n.ts";
import { AddContextPopover } from "../src/interview/chat/AddContextPopover.tsx";
import { Materials } from "../src/interview/library/Collections.tsx";
import { KnowledgeScopeSummaryBar } from "../src/interview/library/KnowledgeScopeSummaryBar.tsx";
import Library from "../src/interview/library/Library.tsx";
import LongTermMemorySection from "../src/interview/library/LongTermMemorySection.tsx";
import Questions from "../src/interview/library/Questions.tsx";
import ShortlistedJdsPanel from "../src/interview/library/ShortlistedJdsPanel.tsx";

const flush = () => new Promise((r) => setTimeout(r, 25));

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function setupEnv(t) {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
    fetch: globalThis.fetch,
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
    innerWidth: 1440,
    innerHeight: 900,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
  });
  globalThis.document = {
    documentElement: { dataset: {}, style: { setProperty() {}, removeProperty() {} } },
    body: { style: {} },
    addEventListener() {},
    removeEventListener() {},
    querySelector() {
      return null;
    },
  };
  setLocale("zh-CN");
  t.after(() => {
    globalThis.window = prev.window;
    globalThis.document = prev.document;
    globalThis.localStorage = prev.localStorage;
    globalThis.sessionStorage = prev.sessionStorage;
    globalThis.fetch = prev.fetch;
  });
}

async function mountInRouter(t, element, route = "/library/materials") {
  let tree;
  await act(async () => {
    tree = create(
      h(
        MemoryRouter,
        {
          initialEntries: [route],
          future: { v7_startTransition: true, v7_relativeSplatPath: true },
        },
        element,
      ),
    );
    await flush();
  });
  t.after(async () => {
    await act(async () => tree.unmount());
  });
  return tree;
}

test("KnowledgeScopeSummaryBar renders 5 human-readable asset counts with zero raw source_kind enums", async (t) => {
  setupEnv(t);
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: {
      uploaded_file: 4,
      library_note: 6,
      project_dossier: 3,
      jd_source: 2,
      library_question: 10,
      library_interview_set: 1,
    },
    total_ready: 26,
  }));

  const view = await mountInRouter(t, h(KnowledgeScopeSummaryBar));
  const fullText = collectText(view.toJSON());

  assert.match(fullText, /AI 对话可直接查证的私有资料/);
  assert.match(fullText, /共 26 份已就绪（含 1 份面经）/);
  assert.match(fullText, /参考文档.*4 篇/);
  assert.match(fullText, /复习笔记.*6 篇/);
  assert.match(fullText, /项目档案.*3 项/);
  assert.match(fullText, /收藏 JD.*2 份/);
  assert.match(fullText, /私题库.*10 题/);
  assert.doesNotMatch(fullText, /uploaded_file|library_note|project_dossier|jd_source|library_question/);
});

test("KnowledgeScopeSummaryBar surfaces error state honestly with retry and zero fabricated counts", async (t) => {
  setupEnv(t);
  let calls = 0;
  t.mock.method(knowledgeApi, "getSummary", async () => {
    calls += 1;
    if (calls === 1) throw new Error("Summary 503");
    return {
      counts_by_kind: {
        uploaded_file: 1,
        library_note: 0,
        project_dossier: 0,
        jd_source: 0,
        library_question: 0,
        library_interview_set: 0,
      },
      total_ready: 1,
    };
  });

  const view = await mountInRouter(t, h(KnowledgeScopeSummaryBar));
  assert.match(collectText(view.toJSON()), /范围统计暂不可用/);

  const retryBtn = view.root
    .findAllByType("button")
    .find((btn) => collectText(btn).trim() === "重试");
  assert.ok(retryBtn, "Retry button should appear on summary failure");

  await act(async () => {
    retryBtn.props.onClick();
    await flush();
  });
  assert.match(collectText(view.toJSON()), /共 1 份已就绪/);
});

test("Materials elevates Reference Docs and Shortlisted JDs to 4 flat tabs and decouples docs from notes", async (t) => {
  setupEnv(t);
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: {
      uploaded_file: 2,
      library_note: 1,
      project_dossier: 1,
      jd_source: 1,
      library_question: 5,
      library_interview_set: 0,
    },
    total_ready: 10,
  }));
  t.mock.method(knowledgeApi, "listDocuments", async () => ({
    items: [
      {
        id: 11,
        title: "RAG v3 消融报告",
        file_name: "rag_v3.pdf",
        file_suffix: ".pdf",
        format_label: "PDF",
        file_size_bytes: 204800,
        page_count: 12,
        status: "READY",
        progress_pct: 100,
        error_message: null,
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T00:00:00Z",
      },
    ],
    supported_suffixes: [".pdf", ".md"],
    max_file_bytes: 52428800,
  }));
  t.mock.method(knowledgeApi, "listJds", async () => ({
    target_jd: null,
    items: [
      {
        id: 42,
        title: "Seed AI Agent 工程师",
        company: "字节跳动",
        role: "AI Agent 工程师",
        level: "senior_3_5",
        status: "APPLIED",
        collection_state: "SHORTLISTED",
        created_at: "2026-12-17T09:00:00Z",
        skill_hits: ["RAG 混合检索", "Multi-Agent"],
      },
    ],
  }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath.startsWith("/study/notes?")) {
      return { items: [{ id: 7, title: "状态机复习笔记", updated_at: "2026-12-17T08:00:00Z" }] };
    }
    if (reqPath === "/podcasts") return { episodes: [], playlists: [] };
    throw new Error(`Unexpected GET ${reqPath}`);
  });

  const view = await mountInRouter(t, h(Materials), "/library/materials?tab=docs");

  // 4 flat Materials tabs exist (Docs | Projects | JDs | Notes)
  const docsTab = view.root.findByProps({ "data-testid": "materials-tab-docs" });
  const projectsTab = view.root.findByProps({ "data-testid": "materials-tab-projects" });
  const jdsTab = view.root.findByProps({ "data-testid": "materials-tab-jds" });
  const notesTab = view.root.findByProps({ "data-testid": "materials-tab-notes" });
  assert.equal(docsTab.props["aria-selected"], true);
  assert.equal(projectsTab.props["aria-selected"], false);
  assert.equal(jdsTab.props["aria-selected"], false);
  assert.equal(notesTab.props["aria-selected"], false);

  // Docs tab renders KnowledgeBaseWorkspace, not notes list
  assert.match(collectText(view.toJSON()), /RAG v3 消融报告/);
  assert.doesNotMatch(collectText(view.toJSON()), /状态机复习笔记/);

  // Switch to notes tab -> pure notes without KnowledgeBaseWorkspace dropzone
  await act(async () => {
    notesTab.props.onClick();
    await flush();
  });
  const notesText = collectText(view.toJSON());
  assert.match(notesText, /状态机复习笔记/);
  assert.doesNotMatch(notesText, /拖拽文件到此处/);

  // Switch to JDs tab via scope summary tile
  const jdTile = view.root.findByProps({ "data-testid": "knowledge-scope-tile-jds" });
  await act(async () => {
    jdTile.props.onClick();
    await flush();
  });
  const jdText = collectText(view.toJSON());
  assert.match(jdText, /字节跳动 · Seed AI Agent 工程师/);
  assert.match(jdText, /社招 3-5 年/);
  assert.doesNotMatch(jdText, /senior_3_5|SHORTLISTED|ARCHIVED|PRIMARY/);
});

test("ShortlistedJdsPanel supports two-state archive/restore, error rollback, and inline paste import", async (t) => {
  setupEnv(t);
  let db = [
    {
      id: 1,
      title: "Seed AI Agent 工程师",
      company: "字节跳动",
      role: "Seed AI Agent 工程师",
      level: "senior_3_5",
      status: "APPLIED",
      collection_state: "SHORTLISTED",
      created_at: "2026-12-17T08:00:00Z",
      skill_hits: ["RAG", "Tool Calling"],
    },
    {
      id: 2,
      title: "全栈工程师",
      company: "某创业公司",
      role: "全栈工程师",
      level: "mid",
      status: "APPLIED",
      collection_state: "ARCHIVED",
      created_at: "2026-12-01T08:00:00Z",
      skill_hits: ["React"],
    },
  ];
  const patchCalls = [];
  let failNextPatch = false;

  t.mock.method(knowledgeApi, "listJds", async () => ({
    target_jd: null,
    items: db.map((x) => ({ ...x })),
  }));
  t.mock.method(knowledgeApi, "updateJdCollectionState", async (id, state) => {
    patchCalls.push({ id, state });
    if (failNextPatch) {
      failNextPatch = false;
      throw new Error("模拟网络故障");
    }
    db = db.map((x) => (x.id === id ? { ...x, collection_state: state } : x));
    const hit = db.find((x) => x.id === id);
    return { id, title: hit.title, status: hit.status, collection_state: state };
  });
  t.mock.method(knowledgeApi, "importJd", async (payload) => {
    const created = {
      id: 3,
      title: payload.role || "大模型应用工程师",
      company: payload.company || "小红书",
      role: payload.role || "大模型应用工程师",
      level: payload.level || "高级",
      status: "APPLIED",
      collection_state: "SHORTLISTED",
      created_at: "2026-12-18T01:00:00Z",
      skill_hits: ["Hybrid Search", "Rerank"],
    };
    db = [created, ...db];
    return { id: 3, title: created.title, status: "APPLIED", collection_state: "SHORTLISTED", parsed: {}, applied: true };
  });

  const view = await mountInRouter(t, h(ShortlistedJdsPanel), "/library/materials?tab=jds");

  // 1. Archive failure rolls back cleanly
  failNextPatch = true;
  await act(async () => {
    view.root.findByProps({ "data-testid": "jd-archive-btn-1" }).props.onClick();
    await flush();
  });
  assert.match(collectText(view.toJSON()), /模拟网络故障/);
  assert.ok(view.root.findByProps({ "data-testid": "jd-card-1" }), "Card 1 must stay in shortlisted after rollback");

  // 2. Archive succeeds and moves card to archived
  await act(async () => {
    view.root.findByProps({ "data-testid": "jd-archive-btn-1" }).props.onClick();
    await flush();
  });
  assert.deepEqual(patchCalls.at(-1), { id: 1, state: "ARCHIVED" });
  assert.match(collectText(view.toJSON()), /已归档「字节跳动 · Seed AI Agent 工程师」/);

  // 3. Switch to Archived tab and restore item 2
  await act(async () => {
    view.root.findByProps({ "data-testid": "jd-filter-archived" }).props.onClick();
    await flush();
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "jd-restore-btn-2" }).props.onClick();
    await flush();
  });
  assert.deepEqual(patchCalls.at(-1), { id: 2, state: "SHORTLISTED" });

  // 4. Inline paste-import JD works end-to-end
  await act(async () => {
    view.root.findByProps({ "data-testid": "jd-toggle-import-btn" }).props.onClick();
    await flush();
  });
  const form = view.root.findByProps({ "data-testid": "jd-import-form" });
  const inputs = form.findAllByType("input");
  const textarea = form.findByType("textarea");
  await act(async () => {
    inputs[0].props.onChange({ target: { value: "小红书" } });
    inputs[1].props.onChange({ target: { value: "大模型应用工程师" } });
    textarea.props.onChange({
      target: {
        value: "负责大模型 Agent 与 RAG 混合检索架构设计与落地，具备丰富的 Hybrid Search、Rerank 与离线评测经验。",
      },
    });
    await flush();
  });
  await act(async () => {
    await form.props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.match(collectText(view.toJSON()), /小红书 · 大模型应用工程师/);
  assert.doesNotMatch(collectText(view.toJSON()), /PRIMARY|SHORTLISTED|ARCHIVED/);
});

test("AddContextPopover embeds opaque AI Auto-Search Scope strip and closes on navigation", async (t) => {
  setupEnv(t);
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: {
      uploaded_file: 3,
      library_note: 4,
      project_dossier: 2,
      jd_source: 1,
      library_question: 8,
      library_interview_set: 0,
    },
    total_ready: 18,
  }));
  globalThis.fetch = async () => Response.json({ items: [] });

  let closed = 0;
  const view = await mountInRouter(
    t,
    h(AddContextPopover, {
      open: true,
      selectedModel: null,
      repoScanEnabled: true,
      pptxRedactionEnabled: false,
      caseExhibitEnabled: false,
      onPickDocFiles() {},
      onPickFolder() {},
      onPickImageFiles() {},
      onClose: () => {
        closed += 1;
      },
      onAddContext() {},
    }),
    "/chat",
  );

  const scopeBar = view.root.findByProps({ "data-testid": "chat-knowledge-scope-bar" });
  const barText = collectText(scopeBar);
  assert.match(barText, /AI 自动查证范围/);
  assert.match(barText, /共 18 份/);
  assert.match(barText, /参考文档.*3/);
  assert.match(barText, /收藏 JD.*1/);

  const manageLink = view.root.findByProps({ "data-testid": "chat-scope-manage-link" });
  await act(async () => {
    manageLink.props.onClick({ button: 0, preventDefault() {}, defaultPrevented: false });
  });
  assert.equal(closed, 1);
});

test("Wave B v3: Questions hub integrates WrongBookPanel (?tab=wrong) with real scope=wrong API, history bridge, and zero raw enums", async (t) => {
  setupEnv(t);
  const requested = [];
  t.mock.method(api, "get", async (reqPath) => {
    requested.push(reqPath);
    if (reqPath.includes("scope=wrong") && reqPath.includes("wrong_status=resolved")) {
      return {
        total: 1,
        wrong_counts: { unresolved: 2, resolved: 1, all: 3 },
        items: [
          {
            id: 303,
            short_code: "WB-303",
            title: "Prefix KV-Cache 如何避免多轮失效？",
            qtype: "open",
            topic: "ctx",
            skill: "Context 工程",
            skill_key: "memory",
            difficulty: 3,
            mistake: {
              verdict: "WRONG",
              resolution_status: "resolved",
              gap_summary: "原答未区分静态前缀与动态尾注。",
              exam_id: 19,
              exam_title: "专项复测 #19",
              exam_kind: "focused",
              attempted_at: "2026-12-16T09:00:00Z",
              wrong_attempts: 1,
            },
          },
        ],
        facets: { skills: [{ key: "memory", name: "Context 工程", count: 1 }] },
      };
    }
    if (reqPath.includes("scope=wrong")) {
      return {
        total: 2,
        wrong_counts: { unresolved: 2, resolved: 1, all: 3 },
        items: [
          {
            id: 301,
            short_code: "WB-301",
            title: "为什么弱 Embedding 混搜会拉低 BM25？",
            qtype: "open",
            topic: "rag",
            skill: "RAG 检索架构",
            skill_key: "rag",
            difficulty: 4,
            mistake: {
              verdict: "WRONG",
              resolution_status: "unresolved",
              gap_summary: "漏讲离线消融与加权 RRF 标定依据。",
              exam_id: 21,
              exam_title: "独立诊断 #21",
              exam_kind: "diagnosis",
              attempted_at: "2026-12-17T08:00:00Z",
              wrong_attempts: 2,
            },
          },
          {
            id: 302,
            short_code: "WB-302",
            title: "多代理共享总预算如何防饥饿？",
            qtype: "open",
            topic: "harness",
            skill: "Agent 编排",
            skill_key: "agent",
            difficulty: 4,
            mistake: {
              verdict: "PARTIAL",
              resolution_status: "unresolved",
              gap_summary: "缺少主代理 20% 终局综合预算硬预留说明。",
              exam_id: 22,
              exam_title: "专项考试 #22",
              exam_kind: "focused",
              attempted_at: "2026-12-17T11:00:00Z",
              wrong_attempts: 1,
            },
          },
        ],
        facets: {
          skills: [
            { key: "rag", name: "RAG 检索架构", count: 1 },
            { key: "agent", name: "Agent 编排", count: 1 },
          ],
        },
      };
    }
    if (reqPath.startsWith("/bank?")) {
      return { total: 10, items: [], facets: { topics: [] } };
    }
    return { items: [] };
  });

  const view = await mountInRouter(t, h(Questions), "/library/questions?tab=wrong");
  const text = collectText(view.toJSON());
  assert.match(text, /为什么弱 Embedding 混搜会拉低 BM25/);
  assert.match(text, /评委缺口：漏讲离线消融与加权 RRF 标定依据/);
  assert.match(text, /未通过/);
  assert.match(text, /部分得分/);
  assert.match(text, /查看全部测评历史/);
  assert.doesNotMatch(text, /\bWRONG\b|\bPARTIAL\b|\bCORRECT\b|unresolved|resolved/);
  assert.equal(view.root.findByProps({ "data-testid": "questions-history-link" }).props.to, "/library/history");
  assert.equal(view.root.findByProps({ "data-testid": "wrong-book-report-21" }).props.to, "/exam/21/report");

  await act(async () => {
    view.root.findByProps({ "data-testid": "wrong-book-filter-resolved" }).props.onClick();
    await flush();
  });
  const resolvedText = collectText(view.toJSON());
  assert.match(resolvedText, /Prefix KV-Cache 如何避免多轮失效/);
  assert.match(resolvedText, /复测已通过/);
  assert.ok(requested.some((p) => p.includes("scope=wrong") && p.includes("wrong_status=resolved")));
});

test("Wave B v3: LongTermMemorySection cleanly splits 长期记忆 and 夜间整理 · Dreaming tabs", async (t) => {
  setupEnv(t);
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/memory") {
      return {
        items: [
          { id: 1, mtype: "CareerGoal", tier: "long_term", content: "目标上海 AI Agent 社招", status: "ACTIVE" },
        ],
        core_budget: { used_tokens: 40, limit_tokens: 800 },
      };
    }
    if (reqPath === "/memory/dream-reports/latest") {
      return { status: "empty", report: null, config: { enabled: false, nightly_token_budget: 100000 } };
    }
    return { items: [] };
  });

  const view = await mountInRouter(t, h(LongTermMemorySection), "/library/memory");
  assert.equal(view.root.findByProps({ "data-testid": "memory-tab-list" }).props["aria-selected"], true);
  assert.equal(view.root.findAllByProps({ "data-testid": "memory-dreaming-pane" }).length, 0);
  assert.match(collectText(view.toJSON()), /目标上海 AI Agent 社招/);

  await act(async () => {
    view.root.findByProps({ "data-testid": "memory-tab-dreaming" }).props.onClick();
    await flush();
  });
  assert.equal(view.root.findByProps({ "data-testid": "memory-tab-dreaming" }).props["aria-selected"], true);
  assert.equal(view.root.findAllByProps({ "data-testid": "memory-dreaming-pane" }).length, 1);
});

test("Wave B v3: Library sub-routes mount LibraryPillarBar with accurate active pillar highlighting", async (t) => {
  setupEnv(t);
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: { uploaded_file: 1, library_note: 1, library_question: 0, library_interview_set: 0, project_dossier: 1, jd_source: 1 },
    total_ready: 4,
  }));
  t.mock.method(knowledgeApi, "listDocuments", async () => ({
    items: [], supported_suffixes: [".md"], max_file_bytes: 52428800,
  }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath.startsWith("/projects")) return { items: [] };
    if (reqPath === "/packs") return { packs: [], active_pack_id: null };
    if (reqPath === "/onboarding/state") return { workspace: {} };
    return { items: [] };
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/library/projects"], future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        h(Routes, null, h(Route, { path: "/library/:section?", element: h(Library) })),
      ),
    );
    await flush();
  });
  assert.equal(
    view.root.findByProps({ "data-testid": "materials-tab-projects" }).props["aria-selected"],
    true,
  );
  await act(async () => view.unmount());
});

test("Wave B v3 regression: /library/notes (initialTab=extract) switches extract -> wrong -> bank cleanly and resets skill filter on status toggle", async (t) => {
  setupEnv(t);
  const requested = [];
  t.mock.method(api, "get", async (reqPath) => {
    requested.push(reqPath);
    if (reqPath.startsWith("/bank?scope=wrong")) {
      const isResolved = reqPath.includes("wrong_status=resolved");
      return {
        total: 1,
        wrong_counts: { unresolved: 1, resolved: 1, all: 2 },
        items: isResolved
          ? [
              {
                id: 401,
                short_code: "WB-401",
                title: "已攻克的上下文压缩题",
                qtype: "open",
                topic: "ctx",
                skill: null,
                skill_key: null,
                difficulty: 3,
                mistake: {
                  verdict: "WRONG",
                  resolution_status: "resolved",
                  gap_summary: "已补齐分层摘要策略。",
                  exam_id: 31,
                  exam_kind: "bank_exam",
                  attempted_at: "2026-12-18T08:00:00Z",
                  wrong_attempts: 1,
                },
              },
            ]
          : [
              {
                id: 402,
                short_code: "WB-402",
                title: "未攻克的 Agent 编排题",
                qtype: "open",
                topic: "harness",
                skill: null,
                skill_key: null,
                difficulty: 4,
                mistake: {
                  verdict: "WRONG",
                  resolution_status: "unresolved",
                  gap_summary: "缺少并发工具背压边界。",
                  exam_id: 32,
                  exam_kind: "voice_mock",
                  attempted_at: "2026-12-18T09:00:00Z",
                  wrong_attempts: 1,
                },
              },
            ],
        facets: {
          skills: isResolved
            ? [{ key: "ctx", name: "上下文工程", count: 1 }]
            : [{ key: "agent", name: "Agent 编排", count: 1 }],
        },
      };
    }
    if (reqPath.startsWith("/bank?")) {
      return { total: 0, items: [], facets: { topics: [] } };
    }
    if (reqPath === "/interview-notes" || reqPath.startsWith("/interview-notes")) {
      return { items: [] };
    }
    return { items: [] };
  });

  const view = await mountInRouter(t, h(Questions, { initialTab: "extract" }), "/library/notes");
  assert.equal(view.root.findByProps({ "data-testid": "questions-tab-extract" }).props["aria-selected"], true);

  // Switch extract -> wrong
  await act(async () => {
    view.root.findByProps({ "data-testid": "questions-tab-wrong" }).props.onClick();
    await flush();
  });
  assert.equal(view.root.findByProps({ "data-testid": "questions-tab-wrong" }).props["aria-selected"], true);
  const wrongText = collectText(view.toJSON());
  assert.match(wrongText, /Agent 编排/);
  assert.match(wrongText, /语音模拟/);
  assert.doesNotMatch(wrongText, /\bharness\b|\bvoice_mock\b/);

  // Pick skill filter then toggle to resolved — skillKey must reset to ""
  const skillSelect = view.root.findByProps({ "aria-label": "按能力域筛选错题" });
  await act(async () => {
    skillSelect.props.onChange({ target: { value: "agent" } });
    await flush();
  });
  assert.ok(requested.some((p) => p.includes("skill=agent")));

  await act(async () => {
    view.root.findByProps({ "data-testid": "wrong-book-filter-resolved" }).props.onClick();
    await flush();
  });
  const latestWrongReq = [...requested].reverse().find((p) => p.startsWith("/bank?scope=wrong"));
  assert.ok(latestWrongReq && latestWrongReq.includes("wrong_status=resolved"));
  assert.ok(!latestWrongReq.includes("skill="));
  const resolvedText = collectText(view.toJSON());
  assert.match(resolvedText, /上下文工程/);
  assert.match(resolvedText, /题库练习/);
  assert.doesNotMatch(resolvedText, /\bctx\b|\bbank_exam\b/);

  // Switch wrong -> bank on /library/notes — must NOT snap back to extract!
  await act(async () => {
    view.root.findByProps({ "data-testid": "questions-tab-bank" }).props.onClick();
    await flush();
  });
  assert.equal(view.root.findByProps({ "data-testid": "questions-tab-bank" }).props["aria-selected"], true);
  assert.equal(view.root.findByProps({ "data-testid": "questions-tab-extract" }).props["aria-selected"], false);
});
