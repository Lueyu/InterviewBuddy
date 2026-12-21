import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { createMemoryRouter, RouterProvider, useLocation } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { getLocale, setLocale } from "../src/i18n.ts";
import InterviewNotes from "../src/interview/library/InterviewNotes.tsx";
import { TaskCenterProvider, useTaskCenter } from "../src/interview/tasks/TaskCenterContext.tsx";
import { TaskCenterDrawer } from "../src/interview/tasks/TaskCenterDrawer.tsx";

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (typeof node === "object" && "children" in node) return textContent(node.children);
  return "";
}

function setupEnv() {
  const prevLocale = getLocale();
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
  };
  const mem = () => {
    const m = new Map();
    return {
      getItem: (k) => (m.has(k) ? m.get(k) : null),
      setItem: (k, v) => m.set(k, String(v)),
      removeItem: (k) => m.delete(k),
      clear: () => m.clear(),
    };
  };
  const localStorage = mem();
  const sessionStorage = mem();
  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    location: { pathname: "/library/notes", protocol: "http:", host: "127.0.0.1:5173", port: "5173", origin: "http://127.0.0.1:5173" },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    setInterval: (fn, ms) => {
      const id = globalThis.setInterval(fn, ms);
      id.unref?.();
      return id;
    },
    clearInterval: globalThis.clearInterval.bind(globalThis),
  });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: {
      activeElement: null,
      documentElement: { lang: "zh-CN", dataset: {} },
      querySelector: () => null,
      addEventListener() {},
      removeEventListener() {},
    },
    configurable: true,
    writable: true,
  });
  return {
    cleanup() {
      setLocale(prevLocale);
      for (const [k, d] of Object.entries(prev)) {
        if (d) Object.defineProperty(globalThis, k, d);
        else delete globalThis[k];
      }
    },
  };
}

function makeTask(overrides) {
  const now = new Date().toISOString();
  return {
    id: "task_default",
    source: "background_task",
    kind: "ai_live_exam",
    status: "completed",
    title: "AI 实时出卷",
    stage: "completed",
    progress_pct: 100,
    target_count: 5,
    completed_count: 5,
    retry_round: 0,
    max_retry_rounds: 3,
    timeout_seconds: 300,
    elapsed_ms: 12000,
    model_name: "deepseek-chat",
    origin_session_id: null,
    result_exam_id: null,
    result_url: null,
    stages: [],
    thinking_log: [],
    error_detail: null,
    can_cancel: false,
    can_retry: false,
    can_fallback_bank: false,
    config: {},
    created_at: now,
    started_at: now,
    updated_at: now,
    finished_at: now,
    ...overrides,
  };
}

test("Submitting interview notes immediately shows active task in Task Center without refresh-abort race", async () => {
  const env = setupEnv();
  setLocale("zh-CN");
  let taskCenterApi = null;
  let initialListReturned = false;
  let pendingPostRefreshAbortCount = 0;

  globalThis.fetch = async (url, init = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (init.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/bank/curation/admitted")) return Response.json({ items: [], total: 0 });
    if (u.pathname.endsWith("/bank/curation/filtered")) return Response.json({ items: [], total: 0, window_days: 30 });
    if (u.pathname.endsWith("/bank/interview-sets")) return Response.json({ items: [] });
    if (u.pathname.endsWith("/tasks") && method === "GET") {
      if (!initialListReturned) {
        initialListReturned = true;
        return Response.json({ concurrency: { active: 0, limit: 3 }, tasks: [] });
      }
      // Simulate slow/aborted refresh right after submit
      return await new Promise((_resolve, reject) => {
        init.signal?.addEventListener("abort", () => {
          pendingPostRefreshAbortCount += 1;
          const err = new Error("Aborted");
          err.name = "AbortError";
          reject(err);
        });
      });
    }
    if (u.pathname.endsWith("/tasks/import-interview-notes") && method === "POST") {
      return Response.json(
        makeTask({
          id: "task_import_live_1",
          kind: "import_interview_notes",
          status: "queued",
          title: "面经智能导入与筛选",
          stage: "queued",
          progress_pct: 5,
          target_count: 0,
          completed_count: 0,
          can_cancel: true,
          finished_at: null,
        }),
        { status: 202 },
      );
    }
    if (u.pathname.includes("/stream")) {
      return new Response(
        new ReadableStream({
          start(controller) {
            init.signal?.addEventListener("abort", () => {
              try {
                controller.close();
              } catch {
                /* already closed */
              }
            });
          },
        }),
        {
          status: 200,
          headers: { "content-type": "text/event-stream" },
        },
      );
    }
    return Response.json({ items: [] });
  };

  function Harness() {
    taskCenterApi = useTaskCenter();
    return h(InterviewNotes);
  }

  const router = createMemoryRouter(
    [
      {
        path: "/library/notes",
        element: h(TaskCenterProvider, null, h(Harness), h(TaskCenterDrawer)),
      },
    ],
    { initialEntries: ["/library/notes?import=1"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await Promise.resolve();
      await Promise.resolve();
    });

    act(() => {
      view.root.findByProps({ "data-testid": "import-notes-text" }).props.onChange({
        target: { value: "1. 讲讲 RAG 混合检索与重排怎么做？" },
      });
    });

    await act(async () => {
      view.root.findByType("form").props.onSubmit({ preventDefault() {} });
      await Promise.resolve();
      await Promise.resolve();
    });

    // Immediately after submit (even while GET /tasks has NOT returned yet), activeCount must already be 1!
    assert.equal(taskCenterApi.activeCount, 1, "Queued interview-note import must appear active immediately");

    // Clicking openDrawer("active") immediately must display the running task card, NOT empty state
    act(() => {
      taskCenterApi.openDrawer("active");
    });
    const drawer = view.root.findByProps({ "data-testid": "task-center-drawer" });
    const card = drawer.findByProps({ "data-testid": "task-center-card-task_import_live_1" });
    assert.ok(card, "Active import task card must render in Task Center drawer immediately");
    assert.doesNotMatch(textContent(drawer), /当前没有运行中的后台任务/);
    assert.ok(pendingPostRefreshAbortCount >= 1, "Test confirms refresh race occurred and was handled");
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});

test("TaskCenterDrawer routes completed import_interview_notes to /library/notes and never mislabels non-exam tasks as Open Paper", async () => {
  const env = setupEnv();
  setLocale("zh-CN");
  let taskCenterApi = null;
  let currentPath = "/chat";

  const mockTasks = [
    makeTask({
      id: "task_import_done",
      kind: "import_interview_notes",
      title: "面经智能导入与筛选",
      status: "completed",
      result_exam_id: null,
      result_url: "/library/notes",
    }),
    makeTask({
      id: "task_scan_done",
      kind: "edge_deep_scan",
      title: "本机深度扫描 · demo",
      status: "completed",
      result_exam_id: null,
      result_url: "/chat/42",
    }),
    makeTask({
      id: "task_exam_old",
      kind: "ai_live_exam",
      title: "AI 实时出卷 · 旧卷",
      status: "completed",
      result_exam_id: 99,
      result_url: "/exam/99",
    }),
  ];

  globalThis.fetch = async (url, init = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (init.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/tasks") && method === "GET") {
      return Response.json({ concurrency: { active: 0, limit: 3 }, tasks: mockTasks });
    }
    return Response.json({ items: [] });
  };

  function Shell() {
    taskCenterApi = useTaskCenter();
    const loc = useLocation();
    currentPath = loc.pathname;
    return h("div", { "data-testid": "route-indicator" }, loc.pathname);
  }

  const router = createMemoryRouter(
    [
      {
        path: "*",
        element: h(TaskCenterProvider, null, h(Shell), h(TaskCenterDrawer)),
      },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await Promise.resolve();
      await Promise.resolve();
    });

    act(() => {
      taskCenterApi.openDrawer("all");
    });

    const importCard = view.root.findByProps({ "data-testid": "task-center-card-task_import_done" });
    const importButtons = importCard.findAllByType("button").map((b) => textContent(b).trim());
    assert.ok(importButtons.some((t) => t.includes("查看面经")), `Expected 查看面经 button, got ${JSON.stringify(importButtons)}`);
    assert.ok(!importButtons.some((t) => t.includes("打开试卷")), `Must NOT label import task as 打开试卷: ${JSON.stringify(importButtons)}`);

    const scanCard = view.root.findByProps({ "data-testid": "task-center-card-task_scan_done" });
    const scanButtons = scanCard.findAllByType("button").map((b) => textContent(b).trim());
    assert.ok(scanButtons.some((t) => t.includes("查看扫描结果")), `Expected 查看扫描结果 button, got ${JSON.stringify(scanButtons)}`);
    assert.ok(!scanButtons.some((t) => t.includes("打开试卷")), `Must NOT label scan task as 打开试卷: ${JSON.stringify(scanButtons)}`);

    // Clicking the completed import task link navigates to /library/notes (NOT /exam/99)
    const viewNotesBtn = importCard.findAllByType("button").find((b) => textContent(b).includes("查看面经"));
    act(() => {
      viewNotesBtn.props.onClick();
    });
    assert.equal(currentPath, "/library/notes");

    // Inspecting import task detail must NOT duplicate an "打开试卷" button alongside "查看面经"
    act(() => {
      taskCenterApi.openDrawer("all", "task_import_done");
    });
    const detail = view.root.findByProps({ "data-testid": "task-center-detail" });
    const detailFooterTexts = detail.findByType("footer").findAllByType("button").map((b) => textContent(b).trim());
    assert.equal(
      detailFooterTexts.filter((t) => t.includes("打开试卷")).length,
      0,
      `Import detail footer must never show 打开试卷: ${JSON.stringify(detailFooterTexts)}`,
    );
    assert.equal(
      detailFooterTexts.filter((t) => t.includes("查看面经")).length,
      1,
      `Import detail footer must show exactly one 查看面经 CTA: ${JSON.stringify(detailFooterTexts)}`,
    );
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});
