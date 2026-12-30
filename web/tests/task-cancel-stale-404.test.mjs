import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { setLocale } from "../src/i18n.ts";
import { ExamConfiguration } from "../src/interview/exam/ExamConfiguration.tsx";
import { TaskCenterProvider, useTaskCenter } from "../src/interview/tasks/TaskCenterContext.tsx";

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

function setupGlobals() {
  const prevLocale = "zh-CN";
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
    location: { pathname: "/exam" },
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
    innerWidth: 1280,
    innerHeight: 800,
    addEventListener: () => {},
    removeEventListener: () => {},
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
  setLocale("zh-CN");
  return () => {
    setLocale(prevLocale);
    for (const [key, desc] of Object.entries(prev)) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  };
}

function makeTask(overrides = {}) {
  return {
    id: "task_255b562a90574b53",
    source: "background_task",
    kind: "ai_live_exam",
    status: "running",
    title: "AI 实时出卷 · Agent 状态机（6 题）",
    stage: "generating",
    progress_pct: 35,
    target_count: 6,
    completed_count: 2,
    retry_round: 0,
    max_retry_rounds: 5,
    timeout_seconds: 540,
    elapsed_ms: 8000,
    model_name: "deepseek-chat",
    origin_session_id: null,
    result_exam_id: null,
    result_url: null,
    stages: [],
    thinking_log: [],
    error_detail: null,
    can_cancel: true,
    can_retry: false,
    can_fallback_bank: false,
    config: {},
    replaced_task_id: null,
    created_at: new Date().toISOString(),
    started_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    finished_at: null,
    ...overrides,
  };
}

function sseKeepOpenResponse() {
  const stream = new ReadableStream({
    start() {
      /* keep stream open until aborted */
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

test("Stale 404 on cancel evicts task, refreshes list, clears /exam zombie fallback card, and keeps 404 visible in errors", async () => {
  const cleanup = setupGlobals();
  const taskId = "task_255b562a90574b53";
  let serverTasks = [];
  let cancelCalls = 0;
  let listCallsAfterCancel = 0;
  let cancelledOnce = false;
  let streamAborted = false;

  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/tasks/live-exam") && method === "POST") {
      const created = makeTask({ id: taskId, status: "queued" });
      serverTasks = [created];
      return new Response(JSON.stringify(created), {
        status: 202,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (u.pathname.endsWith(`/tasks/${taskId}/stream`) && method === "GET") {
      options.signal?.addEventListener("abort", () => {
        streamAborted = true;
      });
      return sseKeepOpenResponse();
    }
    if (u.pathname.endsWith(`/tasks/${taskId}/cancel`) && method === "POST") {
      cancelCalls += 1;
      cancelledOnce = true;
      serverTasks = [];
      return new Response(
        JSON.stringify({
          error: {
            code: "NOT_FOUND",
            title: "记录不存在",
            message: "Background task not found",
            hint: "该记录可能已被删除或属于其他工作空间，请刷新列表。",
            status: 404,
            request_id: `req-cancel-404-${cancelCalls}`,
          },
        }),
        { status: 404, headers: { "Content-Type": "application/json" } },
      );
    }
    if (u.pathname.endsWith("/tasks") && method === "GET") {
      if (cancelledOnce) listCallsAfterCancel += 1;
      return Response.json({ concurrency: { active: serverTasks.length, limit: 3 }, tasks: [...serverTasks] });
    }
    if (u.pathname.endsWith("/tasks/errors/report") && method === "POST") {
      return Response.json({ ok: true, recorded: 1, deduplicated: 0 }, { status: 202 });
    }
    return Response.json({ items: [] });
  };

  let tc;
  function Probe() {
    tc = useTaskCenter();
    return null;
  }

  const router = createMemoryRouter(
    [{ path: "/exam", element: h(TaskCenterProvider, null, h(Probe), h(ExamConfiguration)) }],
    { initialEntries: ["/exam"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });

    const form = view.root.findByType("form");
    await act(async () => {
      await form.props.onSubmit({ preventDefault() {} });
      await new Promise((r) => setTimeout(r, 20));
    });

    const runningCard = view.root.findByProps({ "data-testid": "inline-exam-task-running" });
    const cancelBtn = runningCard.findAllByType("button").find((b) => textContent(b).trim() === "取消");
    assert.ok(cancelBtn, "Expected Cancel button on launched exam card");

    // Simulate rapid triple-click before React re-renders disabled button
    await act(async () => {
      cancelBtn.props.onClick();
      cancelBtn.props.onClick();
      cancelBtn.props.onClick();
      await new Promise((r) => setTimeout(r, 30));
    });

    assert.equal(cancelCalls, 1, "Rapid triple-click must deduplicate into 1 cancel HTTP POST");
    assert.ok(listCallsAfterCancel >= 1, "404 on cancel must trigger task list reconciliation refresh()");
    assert.equal(tc.tasks.some((t) => t.id === taskId), false, "404 task must be evicted from TaskCenter tasks");
    assert.equal(
      view.root.findAllByProps({ "data-testid": "inline-exam-task-running" }).length,
      0,
      "ExamConfiguration must not resurrect evicted task from launchedFallbackTask",
    );
    assert.equal(streamAborted, true, "Active SSE stream for evicted 404 task must be aborted");
    assert.ok(
      tc.errors.some((e) => e.error.code === "NOT_FOUND" && e.path === `/tasks/${taskId}/cancel`),
      "First genuine 404 must remain visible in Message Center (no silent swallow)",
    );
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    cleanup();
  }
});

test("Concurrent cancelTaskById deduplicates in-flight POST and preserves non-404 failed task", async () => {
  const cleanup = setupGlobals();
  const taskId = "task_err_500";
  let cancelCalls = 0;
  let resolveCancel;
  const cancelGate = new Promise((r) => {
    resolveCancel = r;
  });

  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/tasks") && method === "GET") {
      return Response.json({ concurrency: { active: 1, limit: 3 }, tasks: [makeTask({ id: taskId })] });
    }
    if (u.pathname.endsWith(`/tasks/${taskId}/stream`) && method === "GET") {
      return sseKeepOpenResponse();
    }
    if (u.pathname.endsWith(`/tasks/${taskId}/cancel`) && method === "POST") {
      cancelCalls += 1;
      await cancelGate;
      return new Response(JSON.stringify({ error: { code: "INTERNAL_ERROR", message: "db busy", status: 500 } }), {
        status: 500,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (u.pathname.endsWith("/tasks/errors/report") && method === "POST") {
      return Response.json({ ok: true, recorded: 1, deduplicated: 0 }, { status: 202 });
    }
    return Response.json({ items: [] });
  };

  let tc;
  function Probe() {
    tc = useTaskCenter();
    return null;
  }
  const router = createMemoryRouter([{ path: "/", element: h(TaskCenterProvider, null, h(Probe)) }], {
    initialEntries: ["/"],
  });

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(tc.tasks.length, 1);

    let results;
    await act(async () => {
      const p1 = tc.cancelTaskById(taskId);
      const p2 = tc.cancelTaskById(taskId);
      const p3 = tc.cancelTaskById(taskId);
      resolveCancel();
      results = await Promise.all([p1, p2, p3]);
    });

    assert.equal(cancelCalls, 1, "Concurrent cancelTaskById must share a single in-flight request");
    assert.deepEqual(results, [null, null, null]);
    assert.equal(tc.tasks.some((t) => t.id === taskId), true, "500 error must keep task so user can retry cancel");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    cleanup();
  }
});

test("Cross-tab task deletion on refresh removes /exam card, and stale pre-launch refresh does not drop new task", async () => {
  const cleanup = setupGlobals();
  const taskId = "task_cross_tab_1";
  let serverTasks = [];
  let staleRefreshResolve;
  let listCount = 0;

  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/tasks") && method === "GET") {
      listCount += 1;
      if (listCount === 2) {
        return await new Promise((resolve) => {
          staleRefreshResolve = () => resolve(Response.json({ concurrency: { active: 0, limit: 3 }, tasks: [] }));
        });
      }
      return Response.json({ concurrency: { active: serverTasks.length, limit: 3 }, tasks: [...serverTasks] });
    }
    if (u.pathname.endsWith("/tasks/live-exam") && method === "POST") {
      const created = makeTask({ id: taskId, status: "queued" });
      serverTasks = [created];
      return new Response(JSON.stringify(created), {
        status: 202,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (u.pathname.endsWith(`/tasks/${taskId}/stream`) && method === "GET") {
      return sseKeepOpenResponse();
    }
    return Response.json({ items: [] });
  };

  let tc;
  function Probe() {
    tc = useTaskCenter();
    return null;
  }
  const router = createMemoryRouter(
    [{ path: "/exam", element: h(TaskCenterProvider, null, h(Probe), h(ExamConfiguration)) }],
    { initialEntries: ["/exam"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });

    // Start an in-flight refresh that returns [] before live-exam finishes
    let inflightRefresh;
    act(() => {
      inflightRefresh = tc.refresh();
    });

    const form = view.root.findByType("form");
    await act(async () => {
      await form.props.onSubmit({ preventDefault() {} });
      staleRefreshResolve?.();
      await inflightRefresh;
      await new Promise((r) => setTimeout(r, 20));
    });

    assert.equal(tc.tasks.some((t) => t.id === taskId), true, "Stale pre-launch refresh must not drop new task");
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-task-running" }).length, 1);

    // Now simulate task deleted in another tab -> refresh returns []
    serverTasks = [];
    await act(async () => {
      await tc.refresh();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(
      view.root.findAllByProps({ "data-testid": "inline-exam-task-running" }).length,
      0,
      "Task deleted in another tab must disappear from /exam instead of falling back to launchedFallbackTask",
    );
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    cleanup();
  }
});

test("Valid 200 cancel updates task to cancelled state without evicting it", async () => {
  const cleanup = setupGlobals();
  const taskId = "task_cancel_ok";
  let current = makeTask({ id: taskId, status: "running", can_cancel: true });

  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/tasks") && method === "GET") {
      return Response.json({ concurrency: { active: current.status === "running" ? 1 : 0, limit: 3 }, tasks: [current] });
    }
    if (u.pathname.endsWith(`/tasks/${taskId}/stream`) && method === "GET") {
      return sseKeepOpenResponse();
    }
    if (u.pathname.endsWith(`/tasks/${taskId}/cancel`) && method === "POST") {
      current = makeTask({ id: taskId, status: "cancelled", stage: "cancelled", can_cancel: false, can_retry: true });
      return Response.json(current);
    }
    return Response.json({ items: [] });
  };

  let tc;
  function Probe() {
    tc = useTaskCenter();
    return null;
  }
  const router = createMemoryRouter([{ path: "/", element: h(TaskCenterProvider, null, h(Probe)) }], {
    initialEntries: ["/"],
  });

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });
    let res;
    await act(async () => {
      res = await tc.cancelTaskById(taskId);
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(res?.status, "cancelled");
    assert.equal(tc.tasks.find((t) => t.id === taskId)?.status, "cancelled");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    cleanup();
  }
});
