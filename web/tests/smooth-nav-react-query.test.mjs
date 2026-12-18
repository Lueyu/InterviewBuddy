import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import React, { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { api } from "../src/api/client.ts";
import { devicesApi } from "../src/api/devices.ts";
import { curriculumApi } from "../src/api/curriculum.ts";
import { knowledgeApi } from "../src/api/knowledge.ts";
import { runtimeApi } from "../src/api/runtime.ts";
import {
  AppQueryProvider,
  createAppQueryClient,
  invalidateTwinAndLibrary,
} from "../src/query/client.tsx";
import { queryKeys } from "../src/query/keys.ts";
import { prefetchRoute, scheduleWorkspaceWarmup } from "../src/query/prefetch.ts";
import { EdgeStatusCapsule } from "../src/interview/layout/EdgeStatusCapsule.tsx";
import { DevicesPanel } from "../src/interview/settings/DevicesPanel.tsx";
import { TwinProfile } from "../src/interview/settings/TwinProfile.tsx";
import { StorageQuotaCard } from "../src/interview/settings/StorageQuotaCard.tsx";
import { useConversation } from "../src/interview/chat/useConversation.ts";
import { PlanCard } from "../src/interview/chat/DataCards.tsx";
import Library from "../src/interview/library/Library.tsx";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

function setupBrowserEnv(t) {
  const prevWindow = globalThis.window;
  const prevDocument = globalThis.document;
  const prevLocalStorage = globalThis.localStorage;
  const prevSessionStorage = globalThis.sessionStorage;

  const listeners = new Map();
  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };

  globalThis.localStorage = storage;
  globalThis.sessionStorage = storage;
  globalThis.window = {
    location: { origin: "http://127.0.0.1:5173", protocol: "http:", port: "5173", pathname: "/", search: "" },
    innerWidth: 1440,
    matchMedia: () => ({
      matches: false,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
    }),
    addEventListener: (type, fn) => {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener: (type, fn) => listeners.get(type)?.delete(fn),
    dispatchEvent: (ev) => {
      for (const fn of listeners.get(ev.type) ?? []) fn(ev);
      return true;
    },
    setTimeout,
    clearTimeout,
  };
  globalThis.document = {
    documentElement: { lang: "zh-CN", dataset: {} },
    addEventListener: () => {},
    removeEventListener: () => {},
  };

  t.after(() => {
    globalThis.window = prevWindow;
    globalThis.document = prevDocument;
    globalThis.localStorage = prevLocalStorage;
    globalThis.sessionStorage = prevSessionStorage;
  });
  return listeners;
}

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  return (node.children ?? []).map(collectText).join(" ");
}

async function flush() {
  for (let i = 0; i < 6; i += 1) {
    await Promise.resolve();
  }
}

test("an archive receipt clears an already reopened chat and rejects a late pre-archive read", async (t) => {
  let view;
  const client = createAppQueryClient();
  t.after(async () => { await act(async () => view?.unmount()); client.clear(); });
  setupBrowserEnv(t);
  const quota = { quota_bytes: 10000, used_bytes: 246, usage_pct: 2.46, exceeded: false };
  const key = queryKeys.chatSession(17);
  const old = { id: 17, context: {}, messages: [{ id: 43, content: "raw message" }] };
  const fresh = { ...old, context: { archived_message_count: 1 }, messages: [] };
  client.setQueryData(key, old);
  client.setQueryData(queryKeys.storageQuota(), quota);

  const archive = Promise.withResolvers();
  const late = Promise.withResolvers();
  const reread = Promise.withResolvers();
  const post = t.mock.method(runtimeApi, "archiveSessions", () => archive.promise);
  let readCount = 0;
  const read = t.mock.method(api, "get", (path) => {
    assert.equal(path, "/study/sessions/17");
    return ++readCount === 1 ? late.promise : reread.promise;
  });

  let active;
  function Conversation() {
    active = useConversation(17);
    return h("p", null, active.messages[0]?.content ?? "");
  }
  const page = (child) => h(AppQueryProvider, { scopeKey: "archive", client }, child);
  await act(async () => { view = create(page(h(StorageQuotaCard))); });
  await act(async () => { view.root.findByProps({ "data-testid": "archive-older-chats" }).props.onClick(); });
  await act(async () => { view.root.findByProps({ role: "dialog" }).findAllByType("button").at(-1).props.onClick(); });
  assert.equal(post.mock.callCount(), 1);
  await act(async () => { view.update(page(h(Conversation))); });
  assert.equal(collectText(view.toJSON()), "raw message");
  assert.equal(read.mock.callCount(), 0);

  let oldRead;
  await act(async () => { oldRead = active.refresh(); });
  assert.equal(read.mock.callCount(), 1);
  await act(async () => {
    archive.resolve({ deleted_messages_count: 1, archived_sessions_count: 1, quota });
    await flush();
  });
  assert.equal(collectText(view.toJSON()), "");
  assert.equal(read.mock.callCount(), 2);
  await act(async () => { reread.resolve(fresh); await flush(); });
  assert.deepEqual(active.session, fresh);
  await act(async () => { late.resolve(old); await oldRead; });
  assert.deepEqual(active.session, fresh);
  assert.deepEqual(client.getQueryData(key), fresh);
});

test("AppQueryProvider deduplicates simultaneous /devices requests across EdgeStatusCapsule and DevicesPanel", async (t) => {
  setupBrowserEnv(t);
  let deviceCalls = 0;
  t.mock.method(devicesApi, "listPendingApprovals", async () => ({ items: [] }));
  t.mock.method(curriculumApi, "getCloudSourcePolicy", async () => ({
    allow_cloud_source_transfer: false,
    topology_default: false,
    effective_allowed: false,
    is_demo: false,
    requires_local_cli_scope_grant: true,
    max_slice_lines: 150,
  }));
  t.mock.method(devicesApi, "list", async () => {
    deviceCalls += 1;
    return {
      items: [
        {
          id: 1,
          name: "MacBook-Pro",
          online: true,
          rtt_ms: 14,
          policy_mode: "workspace",
          plugins_count: 2,
          revoked_at: null,
        },
      ],
    };
  });

  const client = createAppQueryClient();
  let view;
  try {
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          { initialEntries: ["/plugins"] },
          h(
            AppQueryProvider,
            { scopeKey: "u1:personal", client },
            h("div", null, h(EdgeStatusCapsule), h(DevicesPanel)),
          ),
        ),
      );
      await flush();
    });
    assert.equal(deviceCalls, 1, "Shared QueryClient must deduplicate /devices into 1 call");
    assert.match(collectText(view.toJSON()), /MacBook-Pro/);
  } finally {
    if (view) await act(async () => view.unmount());
    client.clear();
  }
});

test("Hover prefetchRoute('/twin') hydrates TwinProfile synchronously on frame 1 with zero '0 项' flash", async (t) => {
  setupBrowserEnv(t);
  let profileCalls = 0;
  let memoryCalls = 0;

  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/twin/profile") {
      profileCalls += 1;
      return {
        pack_meta: { pack_id: "ai-engineering", name_zh: "AI 工程", name_en: "AI Engineering" },
        blocks: {
          target_focus: ["Agent 架构与评测"],
          project_chips: ["CareerPilot: 核心代表作"],
          combat_power: [],
          pinned_habits: [],
        },
        competency_domains: [
          { key: "rag", name: "RAG", independent_count: 2 },
          { key: "agent", name: "Agent", independent_count: 0 },
        ],
        due_retests: [
          { task_id: 1, title: "Retest 1", is_due: true },
          { task_id: 2, title: "Retest 2", is_due: true },
          { task_id: 3, title: "Retest 3", is_due: true },
        ],
        narratives: {
          project_name: "CareerPilot",
          pitch_1m: "1分钟真实口述稿",
          narrative_3m: "3分钟真实口述稿",
          deep_dive_10m: "10分钟深挖稿",
        },
      };
    }
    if (reqPath === "/memory") {
      memoryCalls += 1;
      return { items: [], active_items: [], pending_candidates: [], auto_generated_count: 0, legacy_noise_count: 0 };
    }
    throw new Error(`Unexpected GET ${reqPath}`);
  });

  const client = createAppQueryClient();
  // Simulate hovering sidebar link BEFORE clicking /twin
  prefetchRoute("/twin", { client });
  await flush();

  assert.equal(profileCalls, 1);
  assert.equal(memoryCalls, 1);

  let view;
  try {
    // Frame 1 render (no async wait needed!): must already show real data, NOT skeleton and NOT "0 项"
    act(() => {
      view = create(
        h(
          MemoryRouter,
          { initialEntries: ["/twin"] },
          h(AppQueryProvider, { scopeKey: "u1:personal", client }, h(TwinProfile)),
        ),
      );
    });
    const firstFrameText = collectText(view.toJSON());
    assert.match(firstFrameText, /AI 工程 备战档案/);
    assert.match(firstFrameText, /今日到期复测 3 项/);
    assert.doesNotMatch(firstFrameText, /今日到期复测 0 项/);
    assert.equal(profileCalls, 1, "Frame 1 cache hit must not trigger duplicate /twin/profile request");
  } finally {
    if (view) await act(async () => view.unmount());
    client.clear();
  }
});

test("Cold-start TwinProfile without cache shows skeleton instead of fake '0 项' placeholder", async (t) => {
  setupBrowserEnv(t);
  let resolveProfile;
  const pendingProfile = new Promise((r) => {
    resolveProfile = r;
  });
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/twin/profile") return pendingProfile;
    if (reqPath === "/memory") return { items: [] };
    throw new Error(`Unexpected GET ${reqPath}`);
  });

  let view;
  try {
    await act(async () => {
      view = create(h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile)));
      await flush();
    });
    const pendingText = collectText(view.toJSON());
    assert.doesNotMatch(pendingText, /今日到期复测 0 项/);
    assert.doesNotMatch(pendingText, /尚未生成口述稿/);

    await act(async () => {
      resolveProfile({
        pack_meta: { pack_id: "ai-engineering", name_zh: "AI 工程", name_en: "AI Engineering" },
        blocks: { target_focus: [], project_chips: [], combat_power: [], pinned_habits: [] },
        competency_domains: [],
        due_retests: [{ task_id: 1, title: "Retest 1", is_due: true }],
      });
      await flush();
    });
    assert.match(collectText(view.toJSON()), /今日到期复测 1 项/);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

test("LibraryHome uses single aggregated /library/summary request and write-side invalidation refreshes inactive cache", async (t) => {
  setupBrowserEnv(t);
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: { uploaded_file: 0, library_note: 2, library_question: 42, library_interview_set: 1, project_dossier: 2, jd_source: 0 },
    total_ready: 47,
  }));
  let summaryVersion = 1;
  const requestedPaths = [];

  t.mock.method(api, "get", async (reqPath) => {
    requestedPaths.push(reqPath);
    if (reqPath === "/library/summary") {
      return {
        counts: {
          memory: summaryVersion === 1 ? 2 : 5,
          core_memory: 1,
          projects: 2,
          questions: 42,
          admitted_notes: 3,
          interview_sets: 1,
          notes: 4,
          study_notes: 2,
          podcasts_previewable: 1,
          materials: 3,
          history: 4,
        },
        recent_note_titles: ["RAG 调优"],
        audio_capabilities: { tts_configured: true, asr_configured: false },
        podcasts: { episodes: [], playlists: [] },
      };
    }
    throw new Error(`Unexpected GET ${reqPath}`);
  });

  const client = createAppQueryClient();
  let view;
  try {
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          { initialEntries: ["/library"] },
          h(
            AppQueryProvider,
            { scopeKey: "u1:personal", client },
            h(Routes, null, h(Route, { path: "/library/:section?", element: h(Library) })),
          ),
        ),
      );
      await flush();
    });

    assert.deepEqual(requestedPaths, ["/library/summary"], "LibraryHome must make exactly 1 aggregated GET");
    assert.match(collectText(view.toJSON()), /42/);

    // Unmount Library (user navigated to /chat)
    await act(async () => view.unmount());
    view = null;

    // Mutation happens on another page -> write-side invalidation silently refreshes cached inactive summary
    summaryVersion = 2;
    invalidateTwinAndLibrary(client);
    await flush();

    // Re-mounting /library immediately renders the refreshed count (5) on frame 1!
    act(() => {
      view = create(
        h(
          MemoryRouter,
          { initialEntries: ["/library"] },
          h(
            AppQueryProvider,
            { scopeKey: "u1:personal", client },
            h(Routes, null, h(Route, { path: "/library/:section?", element: h(Library) })),
          ),
        ),
      );
    });
    const memCard = view.root.findByProps({ "data-testid": "bento-card-memory" });
    assert.match(collectText(memCard), /5\s*条/);
  } finally {
    if (view) await act(async () => view.unmount());
    client.clear();
  }
});

test("AppQueryProvider isolates cache across account/workspace scopeKey changes", async (t) => {
  setupBrowserEnv(t);
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: { uploaded_file: 0, library_note: 0, library_question: 0, library_interview_set: 0, project_dossier: 0, jd_source: 0 },
    total_ready: 0,
  }));
  let activeScope = "userA:personal";
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/library/summary") {
      return {
        counts: {
          memory: activeScope === "userA:personal" ? 11 : 22,
          core_memory: 0,
          projects: 0,
          questions: 0,
          admitted_notes: 0,
          interview_sets: 0,
          notes: 0,
          study_notes: 0,
          podcasts_previewable: 0,
          materials: 0,
          history: 0,
        },
        recent_note_titles: [],
        audio_capabilities: { tts_configured: false, asr_configured: false },
        podcasts: { episodes: [], playlists: [] },
      };
    }
    throw new Error(`Unexpected GET ${reqPath}`);
  });

  function Harness({ scopeKey }) {
    return h(
      MemoryRouter,
      { initialEntries: ["/library"] },
      h(
        AppQueryProvider,
        { scopeKey },
        h(Routes, null, h(Route, { path: "/library/:section?", element: h(Library) })),
      ),
    );
  }

  let view;
  try {
    await act(async () => {
      view = create(h(Harness, { scopeKey: "userA:personal" }));
      await flush();
    });
    assert.match(collectText(view.root.findByProps({ "data-testid": "bento-card-memory" })), /11/);

    activeScope = "userB:personal";
    await act(async () => {
      view.update(h(Harness, { scopeKey: "userB:personal" }));
      await flush();
    });
    assert.match(collectText(view.root.findByProps({ "data-testid": "bento-card-memory" })), /22/);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

test("workspace warmup releases its listeners and skips scheduled reads when the document leaves", (t) => {
  const listeners = setupBrowserEnv(t);
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const client = createAppQueryClient();
  const reads = t.mock.method(client, "prefetchQuery", async () => {});

  for (const event of ["beforeunload", "pagehide"]) {
    const stop = scheduleWorkspaceWarmup({ client });
    t.mock.timers.tick(350);
    window.dispatchEvent({ type: event });
    t.mock.timers.tick(500);
    assert.equal(reads.mock.callCount(), 0, event);
    stop();
  }

  const stop = scheduleWorkspaceWarmup({ client });
  t.mock.timers.tick(350);
  t.mock.timers.tick(450);
  assert.deepEqual(reads.mock.calls.map(c => c.arguments[0].queryKey), [
    queryKeys.packsList(), queryKeys.onboardingState(), queryKeys.settingsModels(),
    queryKeys.twinProfile(), queryKeys.librarySummary(), queryKeys.examsList(),
  ]);
  for (const event of ["beforeunload", "pagehide"]) {
    assert.equal(listeners.get(event)?.size, 0);
  }
  stop();
  client.clear();
});

test("workspace departure cancels pending idle callbacks before loading route chunks", (t) => {
  setupBrowserEnv(t);
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let queued;
  window.requestIdleCallback = cb => { queued = cb; return 7; };
  window.cancelIdleCallback = t.mock.fn();
  const client = createAppQueryClient();
  const reads = t.mock.method(client, "prefetchQuery", async () => {});
  const stop = scheduleWorkspaceWarmup({ client });
  window.dispatchEvent({ type: "pagehide" });
  assert.deepEqual(window.cancelIdleCallback.mock.calls.map(c => c.arguments[0]), [7]);
  queued();
  t.mock.timers.tick(500);
  assert.equal(reads.mock.callCount(), 0);
  stop();
  client.clear();
});

test("prefetchRoute enforces standard vs owner isolation and InterviewShell keeps Suspense inside Outlet", async (t) => {
  setupBrowserEnv(t);
  const paths = [];
  t.mock.method(api, "get", async (reqPath) => {
    paths.push(reqPath);
    return {};
  });
  t.mock.method(runtimeApi, "storageQuota", async () => {
    paths.push("/runtime/storage-quota");
    return { used_bytes: 0, quota_bytes: 100, usage_pct: 0, breakdown: {} };
  });

  const client = createAppQueryClient();
  prefetchRoute("/settings", { client, isOwner: false });
  prefetchRoute("/dev/telemetry", { client, isOwner: false });
  await flush();

  assert.equal(paths.some((p) => p.includes("/ops/") || p.includes("/observatory/")), false);
  assert.ok(client.getQueryState(queryKeys.settingsOverview()) !== undefined);
  client.clear();

  const shellSrc = await readFile(new URL("../src/interview/InterviewShell.tsx", import.meta.url), "utf8");
  assert.match(
    shellSrc,
    /<main[\s\S]*?<Suspense[\s\S]*?<Outlet\s*\/>[\s\S]*?<\/Suspense>[\s\S]*?<\/main>/,
    "InterviewShell must wrap <Outlet /> in local <Suspense> so lazy routes never hide sidebar/topbar",
  );
  assert.doesNotMatch(
    shellSrc,
    /\[workspace,\s*location\.pathname\]/,
    "InterviewShell must not refetch /study/sessions on every location.pathname transition",
  );
});

test("today's plan distinguishes saved tasks from course suggestions, goals and sprint blocks", async (t) => {
  const client = createAppQueryClient();
  let tree;
  t.after(async () => { await act(async () => tree?.unmount()); client.clear(); });
  setupBrowserEnv(t);
  const practice = [];
  const today = "2026-10-03";
  const item = (key, source, task_id = null, status = "scheduled") =>
    ({ key, title: key, source, task_id, status, minutes: 20, criteria: "" });
  let items = [item("第一课", "curriculum")];
  t.mock.method(api, "get", async () => ({
    today, days: [{ date: today, items }, { date: "2026-10-04", items: [item("明日复测", "retest", 4)] }],
  }));
  await act(async () => {
    tree = create(h(MemoryRouter, null, h(AppQueryProvider, { scopeKey: "learner", client },
      h(PlanCard, { practice: (title) => practice.push(title) }))));
  });
  const rendered = async () => {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    return collectText(tree.toJSON());
  };
  const initial = await rendered();
  assert.match(initial, /已保存任务 0 项/);
  assert.match(initial, /推荐课程/);
  assert.doesNotMatch(initial, /明日复测|共 1 项安排/);
  await act(async () => tree.root.findByType("button").props.onClick());
  assert.deepEqual(practice, ["第一课"]);

  items = [...items, item("来自任务", "goal", 2), item("独立目标", "goal"),
    item("笔试", "retest", 3, "completed"), item("模拟冲刺", "sprint")];
  await act(async () => { window.dispatchEvent(new Event("interview-context-changed")); });
  const mixed = await rendered();
  assert.match(mixed, /已保存任务 2 项/);
  assert.match(mixed, /来自任务.*已保存任务.*独立目标.*学习目标.*笔试.*复测.*已完成.*模拟冲刺.*冲刺计划/);
  assert.equal(tree.root.findAllByType("button").length, 4);

  items = [];
  await act(async () => { window.dispatchEvent(new Event("interview-context-changed")); });
  const empty = await rendered();
  assert.match(empty, /下次安排在 2026-10-04/);
  assert.doesNotMatch(empty, /推荐课程|已保存任务|明日复测/);
});

test("visible plan cards share a request and refresh after an approved change or undo", async (t) => {
  setupBrowserEnv(t);
  const client = createAppQueryClient();
  let count = 0;
  let name = "批准前";
  t.mock.method(api, "get", async (path) => {
    assert.equal(path, "/learning/daily-plan");
    count++;
    const task = { key: "sample", title: name, minutes: 25, status: "planned", criteria: name, study_session_id: 42 };
    return { today: "2026-10-03", days: [{ date: "2026-10-03", items: [task] }] };
  });
  let tree;
  await act(async () => {
    tree = create(h(MemoryRouter, null,
      h(AppQueryProvider, { scopeKey: "u2:personal", client },
        h(PlanCard, { practice() {}, sessionId: 42 }), h(PlanCard, { practice() {}, sessionId: 17 }))));
  });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  assert.equal(count, 1);
  assert.equal(collectText(tree.toJSON()).split(name).length, 3);
  assert.deepEqual(tree.root.findAllByType("a").map(a => a.props.href), ["/chat/42"]);
  assert.match(collectText(tree.toJSON()), /当前对话/);
  for (const next of ["批准后", "撤销后"]) {
    const previous = name;
    name = next;
    await act(async () => { window.dispatchEvent(new Event("interview-context-changed")); });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    const text = collectText(tree.toJSON());
    assert.equal(text.split(next).length, 3);
    assert.ok(!text.includes(previous));
  }
  assert.equal(count, 3);
  await act(async () => tree.unmount());
  client.clear();
});
