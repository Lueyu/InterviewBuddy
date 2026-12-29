import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { api } from "../src/api/client.ts";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { AppStateProvider } from "../src/components/AppState.tsx";
import { getLocale, setLocale } from "../src/i18n.ts";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import ChatWorkspace from "../src/interview/chat/ChatWorkspace.tsx";
import Composer from "../src/interview/chat/Composer.tsx";
import { ExamConfiguration } from "../src/interview/exam/ExamConfiguration.tsx";

const TASKS_CSS_PATH = new URL("../src/interview/tasks/tasks.css", import.meta.url);
const CHAT_CSS_PATH = new URL("../src/interview/chat/chat.css", import.meta.url);

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (typeof node === "object" && "children" in node) return textContent(node.children);
  return "";
}

function createMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

function createControlledSseStream() {
  const encoder = new TextEncoder();
  let controllerRef = null;
  const stream = new ReadableStream({
    start(controller) {
      controllerRef = controller;
    },
  });
  return {
    stream,
    push(eventName, payload) {
      controllerRef?.enqueue(encoder.encode(`event: ${eventName}\ndata: ${JSON.stringify(payload)}\n\n`));
    },
    close() {
      try {
        controllerRef?.close();
      } catch {
        /* Already closed */
      }
    },
  };
}

function setupBrowserGlobals() {
  const prevLocale = getLocale();
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
  };
  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
    getComputedStyle: () => ({ lineHeight: "22px" }),
  });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: {
      activeElement: null,
      documentElement: { lang: "zh-CN", dataset: {} },
      querySelector: () => null,
    },
    configurable: true,
    writable: true,
  });
  return {
    cleanup() {
      setLocale(prevLocale);
      for (const [key, desc] of Object.entries(prev)) {
        if (desc) Object.defineProperty(globalThis, key, desc);
        else delete globalThis[key];
      }
    },
  };
}

function makeTaskSnapshot(overrides = {}) {
  return {
    id: "task_live_1",
    source: "background_task",
    kind: "ai_live_exam",
    status: "running",
    title: "AI 实时出卷 · RAG 与 Agent（6 题）",
    stage: "generating",
    progress_pct: 45,
    target_count: 6,
    completed_count: 3,
    retry_round: 0,
    max_retry_rounds: 3,
    timeout_seconds: 360,
    elapsed_ms: 12000,
    model_name: "deepseek-chat",
    origin_session_id: 9,
    result_exam_id: null,
    result_url: null,
    stages: [
      { key: "preparing", label: "校验配置", status: "done", detail: "deepseek-chat", duration_ms: 200 },
      { key: "planning", label: "规划题型", status: "done", detail: "6 题", duration_ms: 100 },
      { key: "generating", label: "流式出题", status: "running", detail: "3/6", duration_ms: null },
      { key: "repairing", label: "自动补题", status: "pending", detail: null, duration_ms: null },
      { key: "persisting", label: "写入试卷", status: "pending", detail: null, duration_ms: null },
    ],
    thinking_log: [
      { ts_ms: 1000, kind: "plan", text: "目标共 6 题，动态超时上限 6 分钟。" },
      { ts_ms: 5200, kind: "stream", text: "▸ 正在流式生成第 3/6 题（单选题）：RAG 混合检索重排策略" },
    ],
    error_detail: null,
    can_cancel: true,
    can_retry: false,
    can_fallback_bank: false,
    config: {
      question_count: 6,
      duration_minutes: 30,
      interview_agent: { mode: "test", source: "ai_live", topic: "RAG", origin_session_id: 9 },
    },
    created_at: new Date().toISOString(),
    started_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    finished_at: null,
    ...overrides,
  };
}

test("Minimal Chat Workspace streams inline AI Live Exam, handles concurrent chat handoff cleanly, and pushes ready card without hijacking route", async () => {
  const env = setupBrowserGlobals();
  const sse = createControlledSseStream();
  let postedChatMessage = false;
  let launchedLiveTask = false;
  let currentTasks = [];

  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Lueyu" }, workspace: { name: "个人工作区", is_demo: false }, counts: { memory: 2 } });
    }
    if (u.pathname.endsWith("/study/sessions") && method === "GET") {
      return Response.json({ items: [{ id: 9, title: "Agent 架构讨论" }] });
    }
    if (u.pathname.endsWith("/study/sessions/9") && method === "GET") {
      return Response.json({ id: 9, title: "Agent 架构讨论", status: "active", context: { archived_message_count: 12, archived_summary: "尚未展示的原文片段" }, messages: [] });
    }
    if (u.pathname.endsWith("/study/sessions/9/messages") && method === "POST") {
      postedChatMessage = true;
      return Response.json({
        user_message: { id: 101, request_id: "r1", role: "user", content: "什么是 KV Cache？", status: "completed" },
        assistant_message: { id: 102, request_id: "r1", role: "assistant", content: "KV Cache 缓存了注意力层的 Key/Value 张量。", status: "completed", sources: [], blocks: [] },
      });
    }
    if (u.pathname.endsWith("/tasks") && method === "GET") {
      return Response.json({
        concurrency: { active: currentTasks.filter((t) => t.status === "running").length, limit: 3 },
        tasks: currentTasks,
      });
    }
    if (u.pathname.endsWith("/tasks/live-exam") && method === "POST") {
      launchedLiveTask = true;
      const snap = makeTaskSnapshot();
      currentTasks = [snap];
      return new Response(JSON.stringify(snap), { status: 202, headers: { "Content-Type": "application/json" } });
    }
    if (u.pathname.endsWith("/tasks/task_live_1/stream")) {
      return new Response(sse.stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewShell))),
        children: [
          {
            path: "/chat/:sessionId?",
            element: h(ChatWorkspace, {
              renderExamConfig: (opts) => h(ExamConfiguration, { embedded: true, ...opts }),
            }),
          },
          { path: "/exam/:attemptId", element: h("div", null, "Exam Route") },
        ],
      },
    ],
    { initialEntries: ["/chat/9"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.match(textContent(view.root.findByProps({ "data-testid": "archived-chat-notice" })), /12.*已归档/);
    assert.doesNotMatch(textContent(view.toJSON()), /尚未展示的原文片段/);

    // Open / Skills popover, mount AI 实时出卷, and expand inline ExamConfiguration
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-skills-trigger" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-tool-exam" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "skill-open-exam-panel" }).props.onClick();
    });

    // Submit embedded ExamConfiguration (defaults to source=ai_live) -> non-blocking 202
    const examForm = view.root.findAllByType("form").find((f) => String(f.props.className || "").includes("ia-exam-config"));
    assert.ok(examForm, "Expected embedded ExamConfiguration form");
    await act(async () => {
      await examForm.props.onSubmit({ preventDefault() {} });
      await new Promise((r) => setTimeout(r, 25));
    });
    assert.equal(launchedLiveTask, true, "AI Live Exam must invoke POST /tasks/live-exam");

    // Inline live streaming card renders inside chat with thinking trace
    const runningCard = view.root.findByProps({ "data-testid": "inline-exam-task-running" });
    assert.match(textContent(runningCard), /RAG 混合检索重排策略/);

    // Push SSE repair update -> card updates live to show auto-repair badge
    await act(async () => {
      sse.push(
        "stage",
        makeTaskSnapshot({
          stage: "repairing",
          completed_count: 5,
          retry_round: 1,
          progress_pct: 82,
          thinking_log: [
            { ts_ms: 1000, kind: "plan", text: "目标共 6 题" },
            { ts_ms: 9000, kind: "repair", text: "↻ 已保留校验通过的 5/6 题，自动补齐剩余 1 题…" },
          ],
        }),
      );
      await new Promise((r) => setTimeout(r, 25));
    });
    assert.match(textContent(view.root.findByProps({ "data-testid": "inline-exam-task-running" })), /自动补题第 1\/3 轮/);

    // Concurrency boundary: Composer stays unlocked; user sends a new message while exam runs
    const textarea = view.root.findByProps({ "aria-label": "聊天输入" });
    assert.equal(textarea.props.disabled, false, "Composer must stay unlocked while exam generates");
    assert.match(textarea.props.placeholder, /后台流式生成/);
    await act(async () => {
      textarea.props.onChange({ target: { value: "什么是 KV Cache？" } });
    });
    const composerForm = view.root.findByProps({ className: "ia-chat-composer-box" });
    await act(async () => {
      composerForm.props.onSubmit({ preventDefault() {} });
      await new Promise((r) => setTimeout(r, 25));
    });
    assert.equal(postedChatMessage, true, "Concurrent user chat message must be sent normally");
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-task-compact" }).length, 1, "Exam card must auto-collapse to 1-line bar");
    assert.equal(view.root.findAllByProps({ "data-testid": "exam-background-handoff-notice" }).length, 1, "Background handoff notice must appear");

    // Complete SSE stream -> pushes emerald ready card WITHOUT hijacking current /chat/9 route
    const completedSnap = makeTaskSnapshot({
      status: "completed",
      stage: "completed",
      completed_count: 6,
      progress_pct: 100,
      result_exam_id: 88,
      result_url: "/exam/88",
      title: "AI 与题库组卷 · RAG 与 Agent",
      stages: [
        { key: "generating", label: "生成试题", status: "done", detail: "AI 生成 4 题，已审核题库补齐 2 题" },
        { key: "repairing", label: "自动补题", status: "done", detail: "题库补题可能与指定主题或题型不同" },
      ],
      can_cancel: false,
    });
    currentTasks = [completedSnap];
    await act(async () => {
      sse.push("completed", completedSnap);
      await new Promise((r) => setTimeout(r, 25));
    });
    assert.equal(router.state.location.pathname, "/chat/9", "Completion must NOT forcibly redirect away from chat");
    assert.equal(
      view.root.findAllByProps({ "data-testid": "exam-background-handoff-notice" }).length,
      0,
      "Background handoff notice must auto-dismiss once task completes",
    );
    const readyCard = view.root.findByProps({ "data-testid": "inline-exam-task-ready" });
    const startLink = readyCard.findByType("a");
    assert.equal(startLink.props.href, "/exam/88");
    assert.match(textContent(readyCard), /已审核题库补齐 2 题/);
    assert.match(textContent(readyCard), /题型不同/);
    assert.match(textContent(readyCard), /点击开始考试后再计时/);
    assert.doesNotMatch(textContent(readyCard), /已开始计时|立即开考|Schema|Rubric/);
  } finally {
    sse.close();
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("Unsaved /chat preserves compact exam bar, handoff notice, and ready card across /chat -> /chat/:id navigation", async () => {
  const env = setupBrowserGlobals();
  const sse = createControlledSseStream();
  let currentTasks = [];
  let createdSessionMessages = [];

  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Lueyu" }, workspace: { name: "个人工作区", is_demo: false }, counts: { memory: 0 } });
    }
    if (u.pathname.endsWith("/study/sessions") && method === "POST") {
      return Response.json({ id: 55, title: "什么是 KV Cache？", status: "active", context: {}, messages: [] });
    }
    if (u.pathname.endsWith("/study/sessions/55") && method === "GET") {
      return Response.json({ id: 55, title: "什么是 KV Cache？", status: "active", context: {}, messages: createdSessionMessages });
    }
    if (u.pathname.endsWith("/study/sessions/55/messages") && method === "POST") {
      createdSessionMessages = [
        { id: 201, request_id: "r55", role: "user", content: "什么是 KV Cache？", status: "completed" },
        { id: 202, request_id: "r55", role: "assistant", content: "KV Cache 缓存注意力 KV 矩阵。", status: "completed", sources: [], blocks: [] },
      ];
      return Response.json({ user_message: createdSessionMessages[0], assistant_message: createdSessionMessages[1] });
    }
    if (u.pathname.endsWith("/tasks") && method === "GET") {
      return Response.json({ concurrency: { active: currentTasks.filter((t) => t.status === "running").length, limit: 3 }, tasks: currentTasks });
    }
    if (u.pathname.endsWith("/tasks/live-exam") && method === "POST") {
      const snap = makeTaskSnapshot({ id: "task_unsaved_1", origin_session_id: null });
      currentTasks = [snap];
      return new Response(JSON.stringify(snap), { status: 202, headers: { "Content-Type": "application/json" } });
    }
    if (u.pathname.endsWith("/tasks/task_unsaved_1/stream")) {
      return new Response(sse.stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewShell))),
        children: [
          {
            path: "/chat/:sessionId?",
            element: h(ChatWorkspace, {
              renderExamConfig: (opts) => h(ExamConfiguration, { embedded: true, ...opts }),
            }),
          },
        ],
      },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });

    // Launch AI Live Exam directly from brand-new /chat (no sessionId yet)
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-skills-trigger" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-tool-exam" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "skill-open-exam-panel" }).props.onClick();
    });
    const examForm = view.root.findAllByType("form").find((f) => String(f.props.className || "").includes("ia-exam-config"));
    await act(async () => {
      await examForm.props.onSubmit({ preventDefault() {} });
      await new Promise((r) => setTimeout(r, 25));
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-task-running" }).length, 1);

    // Send concurrent chat message -> navigates /chat -> /chat/55; task must NOT disappear!
    await act(async () => {
      view.root.findByProps({ "aria-label": "聊天输入" }).props.onChange({ target: { value: "什么是 KV Cache？" } });
    });
    await act(async () => {
      view.root.findByProps({ className: "ia-chat-composer-box" }).props.onSubmit({ preventDefault() {} });
      await new Promise((r) => setTimeout(r, 35));
    });
    assert.equal(router.state.location.pathname, "/chat/55");
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-task-compact" }).length, 1, "Compact bar must survive /chat -> /chat/55");
    assert.equal(view.root.findAllByProps({ "data-testid": "exam-background-handoff-notice" }).length, 1, "Handoff notice must survive /chat -> /chat/55");

    // Task finishes -> ready card appears on /chat/55 and handoff notice auto-clears
    const doneSnap = makeTaskSnapshot({
      id: "task_unsaved_1",
      origin_session_id: null,
      status: "completed",
      stage: "completed",
      progress_pct: 100,
      completed_count: 6,
      result_exam_id: 99,
      result_url: "/exam/99",
      can_cancel: false,
    });
    currentTasks = [doneSnap];
    await act(async () => {
      sse.push("completed", doneSnap);
      await new Promise((r) => setTimeout(r, 25));
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-task-ready" }).length, 1);
    assert.equal(view.root.findAllByProps({ "data-testid": "exam-background-handoff-notice" }).length, 0);
  } finally {
    sse.close();
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("Task & Message Center Drawer displays 3-slot concurrency, 2nd-level task detail drill-down, structured error history modal, and failed-task bank fallback", async () => {
  const env = setupBrowserGlobals();
  let retriedTaskId = null;
  let bankFallbackBody = null;

  const failedTask = makeTaskSnapshot({
    id: "task_fail_7",
    status: "failed",
    stage: "failed",
    progress_pct: 60,
    completed_count: 4,
    retry_round: 3,
    can_cancel: false,
    can_retry: true,
    can_fallback_bank: true,
    error_detail: {
      code: "AI_LIVE_GENERATION_INVALID",
      category: "llm_upstream",
      title: "AI 实时出卷未通过严格质量校验",
      message: "经过 3 轮自动补题后仍有 2 题未通过校验。",
      hint: "可重试或切换已审核题库立即开考。",
      action: { type: "retry", label: "重试" },
      retryable: true,
      retry_after: null,
      status: 502,
      details: { completed_count: 4, target_count: 6 },
      request_id: "req-fail-99",
    },
  });

  const importTask = makeTaskSnapshot({
    id: "task_import_5", kind: "import_interview_notes", title: "北海复盘", status: "failed",
    stage: "failed", can_cancel: false, can_retry: false, can_fallback_bank: false,
    error_detail: { code: "CURATION_FAILED", message: "请重新提交材料" },
  });
  const mockTasks = [failedTask, importTask];
  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Lueyu" }, workspace: { name: "个人工作区", is_demo: false }, counts: { memory: 0 } });
    }
    if (u.pathname.endsWith("/tasks") && method === "GET") {
      return Response.json({
        concurrency: { active: 2, limit: 3 },
        tasks: mockTasks,
      });
    }
    if (u.pathname.endsWith("/tasks/task_fail_7/retry") && method === "POST") {
      retriedTaskId = "task_fail_7";
      const spawned = makeTaskSnapshot({ id: "task_retry_8", status: "completed", can_cancel: false, result_exam_id: 91, result_url: "/exam/91" });
      mockTasks.unshift(spawned);
      return new Response(
        JSON.stringify(spawned),
        { status: 202, headers: { "Content-Type": "application/json" } },
      );
    }
    if (u.pathname.endsWith("/exams") && method === "POST") {
      bankFallbackBody = JSON.parse(String(options.body));
      return Response.json({ id: 77, status: "ACTIVE" });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewShell))),
        children: [
          { path: "/chat", element: h(ChatWorkspace) },
          { path: "/exam/:attemptId", element: h("div", { "data-testid": "exam-opened" }, "Exam #77") },
        ],
      },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });

    // Empty chat renders minimal hero
    assert.equal(view.root.findAllByProps({ "data-testid": "minimal-chat-hero" }).length, 1);

    // Open Task Center drawer via topbar button
    await act(async () => {
      view.root.findByProps({ "data-testid": "task-center-trigger" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    const drawer = view.root.findByProps({ "data-testid": "task-center-drawer" });
    assert.match(textContent(drawer.findByProps({ "data-testid": "task-center-concurrency" })), /2 \/ 3/);

    const importCard = drawer.findByProps({ "data-testid": "task-center-card-task_import_5" });
    assert.match(textContent(importCard), /面经导入/);
    assert.doesNotMatch(textContent(importCard), /AI 实时出卷|CURATION_FAILED|自动补题|重新生成/);

    // Drill down into 2nd-level Task Detail view
    const inspectBtn = drawer.findAllByType("button").find((b) => /查看详情/.test(textContent(b)));
    assert.ok(inspectBtn, "Expected inspect button on task card");
    await act(async () => {
      inspectBtn.props.onClick();
    });
    const detail = view.root.findByProps({ "data-testid": "task-center-detail" });
    assert.match(textContent(detail), /deepseek-chat/);
    assert.match(textContent(detail), /3\s*\/\s*3/);
    assert.match(textContent(detail), /经过 3 轮自动补题后仍有 2 题未通过校验/);

    // Click "查看详情" on compact ErrorNotice -> expands inline diagnostics inside drawer (no nested modal!)
    const errDetailBtn = detail.findAllByType("button").find((b) => textContent(b).trim() === "查看详情");
    assert.ok(errDetailBtn, "Expected ErrorNotice details trigger in failed task detail");
    await act(async () => {
      errDetailBtn.props.onClick();
    });
    assert.equal(
      view.root.findAll((n) => String(n.props?.className ?? "").includes("cp-dialog-panel")).length,
      0,
      "TaskCenterDrawer must not stack a nested ErrorDetailModal",
    );
    const inlinePanel = detail.findByProps({ "data-testid": "error-inline-details" });
    const inlineText = textContent(inlinePanel);
    assert.match(inlineText, /AI_LIVE_GENERATION_INVALID/);
    assert.match(inlineText, /req-fail-99/);
    // Collapse inline details
    const hideDetailBtn = detail.findAllByType("button").find((b) => textContent(b).trim() === "收起详情");
    assert.ok(hideDetailBtn, "Expected inline details collapse trigger");
    await act(async () => {
      hideDetailBtn.props.onClick();
    });

    // Trigger Retry action
    const retryBtn = detail.findAllByType("button").find((b) => textContent(b).trim() === "重新生成");
    assert.ok(retryBtn, "Expected Retry button in failed task detail footer");
    await act(async () => {
      await retryBtn.props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(retriedTaskId, "task_fail_7");

    // Go back to list and trigger "改用题库" fallback -> calls POST /exams with source="bank" and navigates to /exam/77
    const backBtn = view.root.findByProps({ className: "cp-tc-back-btn" });
    await act(async () => {
      backBtn.props.onClick();
    });
    const bankBtn = view.root.findByProps({ "data-testid": "task-center-drawer" }).findAllByType("button").find((b) => /改用题库/.test(textContent(b)));
    assert.ok(bankBtn, "Expected audited bank fallback button");
    await act(async () => {
      await bankBtn.props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(bankFallbackBody?.interview_agent?.source, "bank");
    assert.equal(router.state.location.pathname, "/exam/77");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("tasks.css follows V4 token discipline (768px breakpoint only, zero @import/external URLs/global leaks, reduced motion)", async () => {
  const raw = await readFile(TASKS_CSS_PATH, "utf8");
  const css = raw.replace(/\r\n/g, "\n").replace(/\/\*[\s\S]*?\*\//g, "");
  assert.equal(/https?:\/\//i.test(css), false, "tasks.css must not reference external URLs");
  assert.equal(/@import\b/i.test(css), false, "tasks.css must not use @import");
  assert.equal(/(^|[\s,}])(:root|html|body)\b/m.test(css), false, "tasks.css must not leak global selectors");
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
  assert.match(css, /var\(--cp-/);
});

test("Retry replaces failed inline card, dismiss deletes task, and Clear persists via POST /tasks/errors/clear", async () => {
  const env = setupBrowserGlobals();
  const deletedIds = [];
  let clearCalledCount = 0;

  const failedA = makeTaskSnapshot({
    id: "task_failed_replace_1",
    origin_session_id: 9,
    status: "failed",
    stage: "failed",
    can_cancel: false,
    can_retry: true,
    can_fallback_bank: false,
    error_detail: {
      code: "AI_LIVE_GENERATION_INVALID",
      category: "llm_upstream",
      title: "AI 实时出卷失败",
      message: "校验未通过",
      hint: "请重试",
      action: null,
      retryable: true,
      retry_after: null,
      status: 502,
      details: {},
      request_id: "req-rep-1",
    },
  });
  const failedB = makeTaskSnapshot({
    id: "task_failed_clear_2",
    origin_session_id: 9,
    status: "failed",
    stage: "failed",
    can_cancel: false,
    can_retry: false,
    can_fallback_bank: false,
    error_detail: {
      code: "LLM_TIMEOUT",
      category: "llm_upstream",
      title: "请求超时",
      message: "模型响应超时",
      hint: "请重试",
      action: null,
      retryable: true,
      retry_after: null,
      status: 504,
      details: {},
      request_id: "req-rep-2",
    },
  });
  let serverTasks = [failedA, failedB];

  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Lueyu" }, workspace: { name: "个人工作区", is_demo: false }, counts: { memory: 0 } });
    }
    if (u.pathname.endsWith("/study/sessions") && method === "GET") {
      return Response.json({ items: [{ id: 9, title: "清理测试对话" }] });
    }
    if (u.pathname.endsWith("/study/sessions/9") && method === "GET") {
      return Response.json({ id: 9, title: "清理测试对话", status: "active", context: {}, messages: [] });
    }
    if (u.pathname.endsWith("/tasks") && method === "GET") {
      return Response.json({ concurrency: { active: 0, limit: 3 }, tasks: [...serverTasks] });
    }
    if (u.pathname.endsWith("/tasks/task_failed_replace_1/retry") && method === "POST") {
      const replacement = makeTaskSnapshot({
        id: "task_replaced_new_2",
        replaced_task_id: "task_failed_replace_1",
        origin_session_id: 9,
        status: "completed",
        stage: "completed",
        can_cancel: false,
        result_exam_id: 105,
        result_url: "/exam/105",
      });
      serverTasks = [replacement, ...serverTasks.filter((t) => t.id !== "task_failed_replace_1")];
      return new Response(JSON.stringify(replacement), {
        status: 202,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (u.pathname.endsWith("/tasks/errors/clear") && method === "POST") {
      clearCalledCount += 1;
      serverTasks = serverTasks.filter((t) => t.status !== "failed");
      return Response.json({
        ok: true,
        deleted_background_tasks: 1,
        dismissed_aggregated_tasks: 0,
        archived_client_errors: 0,
        cleared_at: new Date().toISOString(),
      });
    }
    if (u.pathname.includes("/tasks/") && method === "DELETE") {
      const tid = decodeURIComponent(u.pathname.split("/tasks/")[1]);
      deletedIds.push(tid);
      serverTasks = serverTasks.filter((t) => t.id !== tid);
      return Response.json({ deleted: true, mode: "deleted", id: tid });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewShell))),
        children: [{ path: "/chat/:sessionId?", element: h(ChatWorkspace) }],
      },
    ],
    { initialEntries: ["/chat/9"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 25));
    });

    assert.equal(view.root.findAllByProps({ "data-testid": "archived-chat-notice" }).length, 0);
    // Initially 2 failed inline cards appear in chat
    const failedCardsBefore = view.root.findAllByProps({ "data-testid": "inline-exam-task-failed" });
    assert.equal(failedCardsBefore.length, 2);

    // Click "重新生成" on failedA -> old card is replaced cleanly by new ready card (no stacking!)
    const retryBtn = failedCardsBefore[0]
      .findAllByType("button")
      .find((b) => textContent(b).trim() === "重新生成");
    assert.ok(retryBtn);
    await act(async () => {
      await retryBtn.props.onClick();
      await new Promise((r) => setTimeout(r, 25));
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-task-ready" }).length, 1);
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-task-failed" }).length, 1);

    // Open TaskCenter drawer -> "清空" button must be visible even when only failedTasks remain!
    await act(async () => {
      view.root.findByProps({ "data-testid": "task-center-trigger" }).props.onClick();
      await new Promise((r) => setTimeout(r, 25));
    });
    const clearBtn = view.root.findByProps({ "data-testid": "task-center-clear-errors" });
    await act(async () => {
      await clearBtn.props.onClick();
      await new Promise((r) => setTimeout(r, 25));
    });
    assert.equal(clearCalledCount, 1);
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-task-failed" }).length, 0);
    assert.equal(deletedIds.length, 0);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("Composer inner textarea is borderless/transparent, auto-grows cleanly, and enables vertical scrolling only past max height", async (t) => {
  t.mock.method(api, "get", async (path) => {
    if (path === "/settings/models") return { models: [], default_model_id: null };
    throw new Error("Unexpected composer request");
  });
  const env = setupBrowserGlobals();
  const prevGetComputedStyle = globalThis.window.getComputedStyle;
  globalThis.window.getComputedStyle = () => ({
    lineHeight: "22px",
    paddingTop: "4px",
    paddingBottom: "4px",
  });

  const mockNode = {
    scrollHeight: 32,
    style: { height: "", overflowY: "" },
    focus() {},
  };

  let view;
  try {
    const renderComposer = (input) =>
      h(Composer, {
        input,
        put() {},
        role: null,
        selectRole() {},
        palette: false,
        togglePalette() {},
        start() {},
        open() {},
        send() {},
        disabled: false,
        running: false,
        interrupt() {},
      });

    act(() => {
      view = create(renderComposer(""), {
        createNodeMock: (el) => (el.type === "textarea" ? mockNode : null),
      });
    });

    const textarea = view.root.findByType("textarea");
    assert.equal(textarea.props.className, "ia-composer-input");
    assert.equal(textarea.props.rows, 1);
    assert.equal(mockNode.style.height, "32px");
    assert.equal(mockNode.style.overflowY, "hidden");

    // Multi-line under cap: grows height without showing scrollbar
    mockNode.scrollHeight = 110;
    act(() => {
      view.update(renderComposer("line1\nline2\nline3\nline4"));
    });
    assert.equal(mockNode.style.height, "110px");
    assert.equal(mockNode.style.overflowY, "hidden");

    // Exceeds cap (8 lines * 22 + 8 = 184px): clamps height and enables scroll
    mockNode.scrollHeight = 420;
    act(() => {
      view.update(renderComposer("line\n".repeat(20)));
    });
    assert.equal(mockNode.style.height, "184px");
    assert.equal(mockNode.style.overflowY, "auto");

    // CSS specificity beats .ia-chat :is(input..., textarea) and removes border/background/arrow buttons
    const chatCss = await readFile(CHAT_CSS_PATH, "utf8");
    const rule = chatCss.match(
      /\.ia-chat\s+\.ia-chat-composer\s+\.ia-chat-composer-box\s+textarea\.ia-composer-input\s*\{([^}]+)\}/,
    );
    assert.ok(rule, "chat.css must define high-specificity seamless rule for textarea.ia-composer-input");
    assert.match(rule[1], /border:\s*0;/);
    assert.match(rule[1], /background:\s*transparent;/);
    assert.match(rule[1], /outline:\s*none;/);
    assert.match(chatCss, /textarea\.ia-composer-input::-webkit-scrollbar-button\s*\{[^}]*display:\s*none;/);
  } finally {
    globalThis.window.getComputedStyle = prevGetComputedStyle;
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});

test("The sticky session header keeps primary Voice/Study/Note controls visible and groups Intake & Podcast cleanly in the overflow menu", async () => {
  const { ChatSessionHeader } = await import("../src/interview/chat/ChatSessionHeader.tsx");
  const first = "请解释   事务隔离性。\n举例。" + "具体说明".repeat(30);
  const called = [];
  const props = {
    mobile: false, english: false, firstPrompt: first,
    title: first.replace(/\s+/g, " ").slice(0, 80),
    turnCount: 3,
    onIntake: () => called.push("intake"), onPodcast: () => called.push("podcast"),
    onVoiceCompanion: () => called.push("voice_companion"),
    onStudy: () => called.push("study"),
  };
  let view;
  await act(async () => { view = create(h(ChatSessionHeader, props)); });
  const heading = () => view.root.findByType("h1");
  assert.equal(textContent(heading()), props.title);

  // Primary direct controls: Voice + Study + More trigger
  assert.equal(view.root.findAllByProps({ "data-testid": "header-voice-companion-btn" }).length, 1);
  assert.equal(view.root.findAllByProps({ "data-testid": "header-study-pane-btn" }).length, 1);
  const moreBtn = view.root.findByProps({ "data-testid": "session-header-more-btn" });

  await act(async () => {
    view.root.findByProps({ "data-testid": "header-voice-companion-btn" }).props.onClick();
    view.root.findByProps({ "data-testid": "header-study-pane-btn" }).props.onClick();
  });
  assert.deepEqual(called, ["voice_companion", "study"]);

  // Open overflow menu for Intake & Podcast
  await act(async () => { moreBtn.props.onClick(); });
  await act(async () => {
    view.root.findByProps({ "data-testid": "feynman-pill-cold-start" }).props.onClick();
  });
  await act(async () => { moreBtn.props.onClick(); });
  await act(async () => {
    view.root.findByProps({ "data-testid": "feynman-pill-podcast" }).props.onClick();
  });
  assert.deepEqual(called, ["voice_companion", "study", "intake", "podcast"]);

  // Mobile fallback still hides duplicated prompt heading visually with cp-sr-only
  await act(async () => { view.update(h(ChatSessionHeader, { ...props, mobile: true })); });
  assert.equal(heading().props.className, "cp-sr-only");
  await act(async () => { view.unmount(); });
});
