import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import React from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { curriculumApi } from "../src/api/curriculum.ts";
import { setLocale } from "../src/i18n.ts";
import { WorkspaceSessionContext } from "../src/interview/auth/AuthGate.tsx";
import { MaterialsCurriculumPanel } from "../src/interview/library/MaterialsCurriculumPanel.tsx";
import { CurriculumAuthorModal } from "../src/interview/library/CurriculumAuthorModal.tsx";
import { StudySplitPane } from "../src/interview/study-pane/StudySplitPane.tsx";

const h = React.createElement;

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join(" ");
  if (typeof node === "object") {
    if ("children" in node && node.children != null) return textOf(node.children);
    if (node.props && "children" in node.props) return textOf(node.props.children);
  }
  return "";
}

function installDomEnv(t) {
  const prevWindow = globalThis.window;
  const prevDocument = globalThis.document;
  const prevNavigator = globalThis.navigator;
  const prevLocalStorage = globalThis.localStorage;
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async () => Response.json({ items: [] });
  const store = new Map();
  const storage = {
    getItem: (k) => store.get(String(k)) ?? null,
    setItem: (k, v) => store.set(String(k), String(v)),
    removeItem: (k) => store.delete(String(k)),
    clear: () => store.clear(),
  };
  const listeners = new Map();
  globalThis.localStorage = storage;
  globalThis.window = {
    location: { origin: "http://localhost:5173", pathname: "/library/materials", search: "?tab=notes", href: "http://localhost:5173/library/materials?tab=notes" },
    localStorage: storage,
    innerWidth: 1440,
    innerHeight: 900,
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    addEventListener(type, fn) {
      const set = listeners.get(type) ?? new Set();
      set.add(fn);
      listeners.set(type, set);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    dispatchEvent(evt) {
      for (const fn of listeners.get(evt?.type) ?? []) fn(evt);
      return true;
    },
  };
  globalThis.document = {
    documentElement: { lang: "zh-CN", setAttribute() {}, dataset: {} },
    activeElement: null,
    querySelector: () => null,
    addEventListener() {},
    removeEventListener() {},
  };
  Object.defineProperty(globalThis, "navigator", {
    value: { userAgent: "node-test", clipboard: { writeText: async () => {} } },
    configurable: true,
  });
  setLocale("zh-CN");
  t.after(() => {
    globalThis.window = prevWindow;
    globalThis.document = prevDocument;
    Object.defineProperty(globalThis, "navigator", { value: prevNavigator, configurable: true });
    globalThis.localStorage = prevLocalStorage;
    globalThis.fetch = prevFetch;
  });
}

const SAMPLE_LESSONS = [
  {
    id: 5,
    note_id: 5,
    external_key: "d2_bounded_react_loop",
    title: "第 05 讲 · ReAct 边界循环：动态工具裁剪、死循环熔断与上下文预算治理",
    domain_id: "D2",
    topic_id: "bounded_react_loop",
    order_no: 5,
    source_repo: "d:/agent-interview",
    mastery_status: "IN_PROGRESS",
    last_study_session_id: null,
    has_personal_notes: true,
    section_count: 6,
    due_cards_count: 14,
    total_cards_count: 15,
    mastered_cards_count: 4,
    version_id: 9,
    updated_at: "2026-12-26T10:00:00Z",
  },
];

const OFFLINE_RUNNERS = {
  online_wss: false,
  managed_repos: ["d:/agent-interview"],
  authorized_roots: [],
  runners: [
    {
      runner_id: "builtin",
      runner_type: "builtin",
      name: "InterviewBuddy 内置精讲引擎（本地 Edge）",
      available: false,
      requires_edge_wss: true,
      supports_modes: ["create", "update"],
      reason: "设备离线",
    },
    {
      runner_id: "cloud_concept",
      runner_type: "cloud_concept",
      name: "云端知识库模式",
      available: true,
      requires_edge_wss: false,
      supports_modes: ["concept_cloud"],
    },
    {
      runner_id: "mcp_pull",
      runner_type: "mcp_pull",
      name: "外部 IDE 协作",
      available: true,
      requires_edge_wss: false,
      supports_modes: ["create", "update", "concept_cloud"],
    },
    {
      runner_id: "task_pack",
      runner_type: "task_pack",
      name: "导出任务包与回贴",
      available: true,
      requires_edge_wss: false,
      supports_modes: ["create", "update", "concept_cloud"],
    },
  ],
};

test("MaterialsCurriculumPanel opens CurriculumAuthorModal, handles offline recovery, task-pack paste-back, and stale-memory review CTA without spec leaks", async (t) => {
  installDomEnv(t);
  t.mock.method(curriculumApi, "listLessons", async () => ({
    items: SAMPLE_LESSONS,
    total_due_cards: 419,
  }));
  t.mock.method(curriculumApi, "getProgress", async () => ({
    summary: {
      total_lessons: 33,
      mastered_lessons: 12,
      in_progress_lessons: 5,
      unstarted_lessons: 16,
      completion_rate: 0.36,
      total_cards: 502,
      active_cards: 502,
      due_cards: 419,
      mastered_cards: 83,
      weak_cards_count: 28,
    },
    lessons: [],
    weak_tags: [],
    weak_cards: [],
  }));
  t.mock.method(curriculumApi, "listAuthorRunners", async () => OFFLINE_RUNNERS);

  let createdPayload = null;
  t.mock.method(curriculumApi, "createAuthorTask", async (payload) => {
    createdPayload = payload;
    return {
      ok: true,
      task: {
        task_id: 77,
        workspace_id: 1,
        note_id: payload.note_id ?? null,
        mode: payload.mode,
        status: "QUEUED",
        runner_type: payload.runner_type,
        runner_id: payload.runner_id,
        external_key: payload.external_key || "d2_bounded_react_loop",
        topic: payload.topic || "",
        domain_id: "D2",
        topic_id: "bounded_react_loop",
        order_no: 5,
        source_repo: "d:/agent-interview",
        focus_paths: [],
        user_instructions: payload.user_instructions || "",
        stage: "queued",
        message: "任务已创建，等待执行",
        progress_pct: 5,
        logs: [],
        claimed_by: null,
        validation: null,
        stale_memory_proposals: [],
        result: null,
        error_code: null,
        error_message: null,
        created_at: "2026-12-27T01:00:00Z",
        started_at: null,
        finished_at: null,
        updated_at: "2026-12-27T01:00:00Z",
      },
      task_pack_markdown: "# Curriculum Authoring Task Pack\nTask #77",
    };
  });
  t.mock.method(curriculumApi, "submitAuthorTaskArtifact", async (taskId, body) => {
    assert.equal(taskId, 77);
    assert.equal(body.lesson.external_key, "d2_bounded_react_loop");
    return {
      ok: true,
      validation: { ok: true, errors: [], warnings: [], stats: { sections: 6, cards: 16 } },
      task: {
        task_id: 77,
        workspace_id: 1,
        note_id: 5,
        mode: "update",
        status: "COMPLETED",
        runner_type: "task_pack",
        runner_id: "task_pack",
        external_key: "d2_bounded_react_loop",
        topic: "ReAct 边界循环",
        domain_id: "D2",
        topic_id: "bounded_react_loop",
        order_no: 5,
        source_repo: "d:/agent-interview",
        focus_paths: [],
        user_instructions: "",
        stage: "completed",
        message: "精讲已通过验真并安全落库",
        progress_pct: 100,
        logs: [],
        claimed_by: "web_paste_back",
        validation: { ok: true, errors: [], warnings: [], stats: { sections: 6, cards: 16 } },
        stale_memory_proposals: [{ invocation_id: 91, memory_id: 1 }],
        result: {
          import_result: { note_id: 5, version_id: 10, section_count: 6, cards_created: 1, cards_updated: 15 },
          source_redacted: true,
        },
        error_code: null,
        error_message: null,
        created_at: "2026-12-27T01:00:00Z",
        started_at: null,
        finished_at: "2026-12-27T01:01:00Z",
        updated_at: "2026-12-27T01:01:00Z",
      },
    };
  });

  let view;
  await act(async () => {
    view = create(h(MemoryRouter, { initialEntries: ["/library/materials?tab=notes"] }, h(MaterialsCurriculumPanel)));
    await Promise.resolve();
    await Promise.resolve();
  });

  // Row update button exists & opens modal pre-filled in update mode
  const rowUpdateBtn = view.root.findByProps({ "data-testid": "update-curriculum-lesson-5" });
  await act(async () => {
    rowUpdateBtn.props.onClick();
    await Promise.resolve();
    await Promise.resolve();
  });

  const modalText = textOf(view.root.findByProps({ "data-testid": "curriculum-author-modal" }).toJSON?.() ?? view.toJSON());
  // Zero internal spec-leak enums in user-facing UI
  assert.doesNotMatch(modalText, /\b(?:cli_adapter|mcp_pull|degraded_no_llm|PENDING_APPROVAL)\b/);
  assert.match(modalText, /已自动融合个人画像/);

  // Selecting offline builtin runner shows honest recovery command & disables start
  const builtinBtn = view.root.findByProps({ "data-testid": "author-runner-builtin" });
  await act(async () => {
    builtinBtn.props.onClick();
  });
  const recovery = view.root.findByProps({ "data-testid": "author-offline-recovery" });
  assert.match(textOf(recovery), /interviewbuddy daemon start/);
  assert.equal(view.root.findByProps({ "data-testid": "author-start-btn" }).props.disabled, true);

  // Switch to task_pack via 1-click link and create task
  await act(async () => {
    view.root.findByProps({ "data-testid": "switch-to-task-pack-btn" }).props.onClick();
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "author-start-btn" }).props.onClick();
    await Promise.resolve();
  });
  assert.equal(createdPayload.mode, "update");
  assert.equal(createdPayload.note_id, 5);
  assert.equal(createdPayload.runner_type, "task_pack");

  // Paste valid lesson JSON & submit -> transitions to Completed Receipt + Stale Memory Callout
  const pasteArea = view.root.findByProps({ "data-testid": "task-pack-paste-textarea" });
  await act(async () => {
    pasteArea.props.onChange({
      target: {
        value: JSON.stringify({
          external_key: "d2_bounded_react_loop",
          title: "第 05 讲 · ReAct 边界循环",
          body_markdown: "## 1. 核心痛点 {#pain}\n正文",
          cards: [],
        }),
      },
    });
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "task-pack-submit-btn" }).props.onClick();
    await Promise.resolve();
  });

  const staleCallout = view.root.findByProps({ "data-testid": "author-stale-memory-callout" });
  assert.match(textOf(staleCallout), /检测到 1 条历史记忆与最新源码不一致/);
  const reviewLink = view.root.findByProps({ "data-testid": "author-review-stale-memory-link" });
  assert.equal(reviewLink.props.to, "/library/memory");
  await act(async () => {
    view.unmount();
  });
});

test("Read-only Demo mode disables authoring triggers and skips mutating runner probes", async (t) => {
  installDomEnv(t);
  let runnerCalls = 0;
  t.mock.method(curriculumApi, "listLessons", async () => ({ items: SAMPLE_LESSONS, total_due_cards: 14 }));
  t.mock.method(curriculumApi, "getProgress", async () => null);
  t.mock.method(curriculumApi, "listAuthorRunners", async () => {
    runnerCalls += 1;
    return OFFLINE_RUNNERS;
  });

  const demoCtx = {
    canSignOut: false,
    signOut: () => {},
    account: null,
    isOwner: false,
    accountTier: "standard",
    isDeveloper: false,
    authMethod: "demo",
    identities: [],
    activeWorkspace: "demo",
    sessionNamespaceKey: "demo:demo",
    switchWorkspace: () => {},
    refreshSession: async () => {},
    requireAccount: false,
    demoReadonly: true,
  };

  let view;
  await act(async () => {
    view = create(
      h(
        WorkspaceSessionContext.Provider,
        { value: demoCtx },
        h(MemoryRouter, { initialEntries: ["/library/materials?tab=notes"] }, h(MaterialsCurriculumPanel)),
      ),
    );
    await Promise.resolve();
    await Promise.resolve();
  });

  assert.ok(view.root.findByProps({ "data-testid": "curriculum-demo-banner" }));
  assert.equal(view.root.findByProps({ "data-testid": "open-curriculum-author-btn" }).props.disabled, true);
  assert.equal(view.root.findByProps({ "data-testid": "open-curriculum-import-btn" }).props.disabled, true);
  assert.equal(view.root.findByProps({ "data-testid": "update-curriculum-lesson-5" }).props.disabled, true);
  assert.equal(runnerCalls, 0);
  await act(async () => {
    view.unmount();
  });
});

test("StudySplitPane renders compact 更新本讲 header action and opens modal in update mode", async (t) => {
  installDomEnv(t);
  t.mock.method(curriculumApi, "listLessons", async () => ({ items: SAMPLE_LESSONS, total_due_cards: 14 }));
  t.mock.method(curriculumApi, "getNoteDetail", async () => ({
    id: 5,
    note_id: 5,
    version_id: 9,
    title: "第 05 讲 · ReAct 边界循环",
    body: "## 1. 核心痛点 {#pain}\n正文",
    kind: "curriculum",
    external_key: "d2_bounded_react_loop",
    source_repo: "d:/agent-interview",
    personal_notes_md: "",
    personal_notes_updated_at: null,
    sections: [{ section_id: "pain", title: "1. 核心痛点", level: 2, start_line: 1, end_line: 2, char_count: 20 }],
    due_cards_count: 14,
    total_cards_count: 15,
    updated_at: "2026-12-26T10:00:00Z",
  }));
  t.mock.method(curriculumApi, "listAuthorRunners", async () => OFFLINE_RUNNERS);

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/chat"] },
        h(StudySplitPane, {
          noteId: 5,
          tab: "read",
          onTabChange: () => {},
          onSelectLesson: () => {},
          onClose: () => {},
          onAsk: () => {},
          repoScanAllowed: true,
          liveDeviceOnline: true,
          cloudSourceAllowed: false,
        }),
      ),
    );
    await Promise.resolve();
    await Promise.resolve();
  });

  const updateBtn = view.root.findByProps({ "data-testid": "study-author-update-btn" });
  assert.match(textOf(updateBtn), /更新本讲/);
  await act(async () => {
    updateBtn.props.onClick();
    await Promise.resolve();
  });
  const modal = view.root.findByProps({ "data-testid": "curriculum-author-modal" });
  assert.ok(modal);
  assert.equal(view.root.findByProps({ "data-testid": "author-mode-update" }).props["aria-selected"], true);
  await act(async () => {
    view.unmount();
  });
});

test("curriculumAuthor.css enforces responsive hygiene (no 360px single-col trap, atomic 44px touch targets)", async () => {
  const css = await readFile(new URL("../src/interview/library/curriculumAuthor.css", import.meta.url), "utf8");
  assert.doesNotMatch(css, /@media\s*\(\s*max-width\s*:\s*360px\s*\)/, "Never use max-width: 360px fallback");
  assert.match(css, /border:\s*0 solid transparent/, "Mobile controls must use atomic border-block touch targets");
  assert.match(css, /prefers-reduced-motion:\s*reduce/, "Must respect reduced motion");
});


test("LongTermMemorySection renders pending stale-memory proposals from /tool-invocations and supports approve/reject", async (t) => {
  installDomEnv(t);
  const { api } = await import("../src/api/client.ts");
  const LongTermMemorySection = (await import("../src/interview/library/LongTermMemorySection.tsx")).default;

  let approvedUrl = "";
  t.mock.method(api, "get", async (path) => {
    if (path.startsWith("/memory")) {
      return {
        items: [
          {
            id: 1,
            mtype: "ProjectDecision",
            content: "旧记忆：RAG 采用固定 0.5/0.5 加权",
            tier: "long_term",
            status: "ACTIVE",
          },
        ],
      };
    }
    if (path.startsWith("/tool-invocations")) {
      return {
        items: [
          {
            invocation_id: 91,
            tool_name: "propose_resource_change",
            status: "PENDING_APPROVAL",
            title: "更新过时记忆：Hybrid RAG 改用 RRF 融合",
            summary: "检测到最新源码已改用 RRF 融合",
            arguments: { kind: "memory", op: "update", memory_id: 1, content: "RAG 采用 BM25 + Dense + RRF 融合" },
            revision: 1,
          },
        ],
      };
    }
    return { items: [] };
  });
  t.mock.method(api, "post", async (path) => {
    approvedUrl = path;
    return { ok: true };
  });

  let view;
  await act(async () => {
    view = create(h(MemoryRouter, { initialEntries: ["/library/memory"] }, h(LongTermMemorySection)));
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });

  const panel = view.root.findByProps({ "data-testid": "ltm-pending-proposals" });
  assert.match(textOf(panel), /更新过时记忆/);
  const approveBtn = view.root.findByProps({ "data-testid": "ltm-proposal-approve-91" });
  await act(async () => {
    approveBtn.props.onClick();
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(approvedUrl, "/tool-invocations/91/approve");
  await act(async () => {
    view.unmount();
  });
});
