import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import renderer, { act } from "react-test-renderer";
import { setLocale } from "../src/i18n.ts";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import InterviewSettings from "../src/interview/InterviewSettings.tsx";
import { AppStateProvider } from "../src/components/AppState.tsx";

const h = React.createElement;
const { create } = renderer;

function makeStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

function setupDom(search = "?tab=agent") {
  const prevWindow = globalThis.window;
  const prevLocal = globalThis.localStorage;
  const prevSession = globalThis.sessionStorage;
  const prevFetch = globalThis.fetch;
  const prevDoc = globalThis.document;
  const localStorage = makeStorage();
  const sessionStorage = makeStorage();
  const listeners = new Map();
  globalThis.localStorage = localStorage;
  globalThis.sessionStorage = sessionStorage;
  globalThis.window = {
    localStorage,
    sessionStorage,
    location: { origin: "http://localhost", pathname: "/settings", search, hash: "" },
    innerWidth: 1440,
    innerHeight: 900,
    matchMedia: () => ({
      matches: false,
      addEventListener() {},
      removeEventListener() {},
      addListener() {},
      removeListener() {},
    }),
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    dispatchEvent(evt) {
      for (const fn of listeners.get(evt?.type) || []) fn(evt);
      return true;
    },
  };
  globalThis.document = {
    activeElement: null,
    documentElement: { dataset: {}, setAttribute() {}, removeAttribute() {}, getAttribute: () => null },
    querySelector: () => null,
    addEventListener() {},
    removeEventListener() {},
  };
  return () => {
    globalThis.window = prevWindow;
    globalThis.localStorage = prevLocal;
    globalThis.sessionStorage = prevSession;
    globalThis.fetch = prevFetch;
    globalThis.document = prevDoc;
  };
}

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join("");
  return (node.children || []).map(textContent).join("");
}

function buildFetchMock(initialWebSearch, patchCalls = []) {
  let state = { ...initialWebSearch };
  return async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = (options.method || "GET").toUpperCase();
    if (path.endsWith("/settings/overview")) {
      return Response.json({
        account: { display_name: "Lueyu", email: "lueyu@example.com" },
        workspace: { id: 1, name: "Personal", slug: "personal", is_demo: state.is_demo, pack_id: "ai-engineering" },
        counts: { memory: 2 },
      });
    }
    if (path.endsWith("/settings/web-search") && method === "GET") {
      return Response.json(state);
    }
    if (path.endsWith("/settings/web-search") && method === "PATCH") {
      const body = JSON.parse(String(options.body));
      patchCalls.push(body);
      state = {
        ...state,
        enabled: Boolean(body.enabled),
        effective_enabled: Boolean(body.enabled) && state.provider_configured && !state.is_demo && !state.spend_fuse_tripped,
      };
      return Response.json(state);
    }
    if (path.endsWith("/settings/agent-md")) {
      return Response.json({
        path: "agent.md",
        exists: true,
        content: "## 对内讲解风格\n- 先讲直觉",
        version: 1,
        char_count: 18,
        max_chars: 600,
        explain_style: [],
        exam_rubric: [],
        default_template: "## 对内讲解风格\n- 默认",
        readonly: state.is_demo,
      });
    }
    if (path.endsWith("/settings/authored-skills")) {
      return Response.json({ readonly: state.is_demo, items: [] });
    }
    return Response.json({});
  };
}

test("Settings ?tab=agent&focus=web_search toggles ON -> OFF cleanly without routine badges", async () => {
  const teardown = setupDom("?tab=agent&focus=web_search");
  setLocale("zh-CN");
  const patchCalls = [];
  globalThis.fetch = buildFetchMock(
    {
      enabled: true,
      provider_configured: true,
      active_provider: "bocha",
      spend_fuse_tripped: false,
      effective_enabled: true,
      is_demo: false,
      limits: { max_calls_per_turn: 2, per_minute: 5, daily: 30, max_snippet_chars: 650 },
    },
    patchCalls,
  );

  const router = createMemoryRouter(
    [
      {
        path: "/settings",
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
      },
    ],
    { initialEntries: ["/settings?tab=agent&focus=web_search"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 40));
    });

    const card = view.root.findByProps({ "data-testid": "settings-web-search-card" });
    assert.equal(card.props["data-highlight"], "true");
    // Alert-only badges: zero routine badge when healthy ON
    assert.equal(view.root.findAllByProps({ "data-testid": "web-search-status-badge" }).length, 0);

    const toggle = view.root.findByProps({ "data-testid": "settings-web-search-toggle" });
    assert.equal(toggle.props["aria-checked"], true);
    assert.equal(toggle.props.disabled, false);

    const fullText = textContent(card.toJSON ? card.toJSON() : view.toJSON());
    assert.match(fullText, /博查搜索/);
    assert.match(fullText, /摘要 650 字/);
    assert.match(fullText, /立即对当前与新对话生效/);
    assert.doesNotMatch(fullText, /BOCHA_API_KEY/);

    // Click switch -> PATCH { enabled: false }
    await act(async () => {
      toggle.props.onClick();
      await new Promise((r) => setTimeout(r, 40));
    });

    assert.deepEqual(patchCalls, [{ enabled: false }]);
    const toggleAfter = view.root.findByProps({ "data-testid": "settings-web-search-toggle" });
    assert.equal(toggleAfter.props["aria-checked"], false);
    assert.equal(view.root.findAllByProps({ "data-testid": "web-search-status-badge" }).length, 0);
    const metaAfter = textContent(view.root.findByProps({ "data-testid": "web-search-meta-line" }));
    assert.match(metaAfter, /已暂停外部联网检索/);
  } finally {
    if (view) await act(async () => view.unmount());
    teardown();
  }
});

test("WebSearchSettingsCard renders alert badges and disabled toggles for unconfigured, spend_fuse, and demo states", async () => {
  const cases = [
    {
      name: "unconfigured",
      payload: {
        enabled: true,
        provider_configured: false,
        active_provider: null,
        spend_fuse_tripped: false,
        effective_enabled: false,
        is_demo: false,
        limits: { max_calls_per_turn: 2, per_minute: 5, daily: 30, max_snippet_chars: 650 },
      },
      expectBadge: /未接入搜索引擎/,
      expectMeta: /尚未接入全网搜索服务/,
    },
    {
      name: "spend_fuse",
      payload: {
        enabled: true,
        provider_configured: true,
        active_provider: "bocha",
        spend_fuse_tripped: true,
        effective_enabled: false,
        is_demo: false,
        limits: { max_calls_per_turn: 2, per_minute: 5, daily: 30, max_snippet_chars: 650 },
      },
      expectBadge: /今日额度已熔断/,
      expectMeta: /全站日消费上限/,
    },
    {
      name: "demo",
      payload: {
        enabled: false,
        provider_configured: true,
        active_provider: "bocha",
        spend_fuse_tripped: false,
        effective_enabled: false,
        is_demo: true,
        limits: { max_calls_per_turn: 2, per_minute: 5, daily: 30, max_snippet_chars: 650 },
      },
      expectBadge: /演示只读/,
      expectMeta: /演示工作区为只读模式/,
    },
  ];

  for (const tc of cases) {
    const teardown = setupDom("?tab=agent");
    setLocale("zh-CN");
    globalThis.fetch = buildFetchMock(tc.payload);
    const router = createMemoryRouter(
      [
        {
          path: "/settings",
          element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
        },
      ],
      { initialEntries: ["/settings?tab=agent"] },
    );

    let view;
    try {
      await act(async () => {
        view = create(h(RouterProvider, { router }));
        await new Promise((r) => setTimeout(r, 40));
      });
      const badge = view.root.findByProps({ "data-testid": "web-search-status-badge" });
      assert.match(textContent(badge), tc.expectBadge, `badge mismatch in ${tc.name}`);
      const toggle = view.root.findByProps({ "data-testid": "settings-web-search-toggle" });
      assert.equal(toggle.props.disabled, true, `toggle must be disabled in ${tc.name}`);
      const meta = view.root.findByProps({ "data-testid": "web-search-meta-line" });
      assert.match(textContent(meta), tc.expectMeta, `meta mismatch in ${tc.name}`);
      assert.doesNotMatch(textContent(view.toJSON()), /BOCHA_API_KEY|TAVILY_API_KEY/);
    } finally {
      if (view) await act(async () => view.unmount());
      teardown();
    }
  }
});

test("WebSearchSettingsCard preserves state and surfaces inline alert on PATCH failure, and recovers via Retry on GET failure", async () => {
  // 1. PATCH failure keeps switch unflipped and renders alert
  const teardown1 = setupDom("?tab=agent");
  setLocale("zh-CN");
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = (options.method || "GET").toUpperCase();
    if (path.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Lueyu" }, workspace: { id: 1, slug: "p", is_demo: false, pack_id: "ai-engineering" }, counts: {} });
    }
    if (path.endsWith("/settings/web-search") && method === "GET") {
      return Response.json({
        enabled: true, provider_configured: true, active_provider: "bocha",
        spend_fuse_tripped: false, effective_enabled: true, is_demo: false,
        limits: { max_calls_per_turn: 2, per_minute: 5, daily: 30, max_snippet_chars: 650 },
      });
    }
    if (path.endsWith("/settings/web-search") && method === "PATCH") {
      return Response.json({ detail: { message: "服务暂时不可用" } }, { status: 503 });
    }
    if (path.endsWith("/settings/agent-md")) {
      return Response.json({ path: "agent.md", exists: true, content: "x", version: 1, char_count: 1, max_chars: 600, explain_style: [], exam_rubric: [], default_template: "x", readonly: false });
    }
    if (path.endsWith("/settings/authored-skills")) {
      return Response.json({ readonly: false, items: [] });
    }
    return Response.json({});
  };

  let view1;
  try {
    const router1 = createMemoryRouter(
      [{ path: "/settings", element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))) }],
      { initialEntries: ["/settings?tab=agent"] },
    );
    await act(async () => {
      view1 = create(h(RouterProvider, { router: router1 }));
      await new Promise((r) => setTimeout(r, 40));
    });
    const toggle = view1.root.findByProps({ "data-testid": "settings-web-search-toggle" });
    assert.equal(toggle.props["aria-checked"], true);
    await act(async () => {
      toggle.props.onClick();
      await new Promise((r) => setTimeout(r, 40));
    });
    // Switch remains ON (never fakes success) and alert renders
    assert.equal(view1.root.findByProps({ "data-testid": "settings-web-search-toggle" }).props["aria-checked"], true);
    const errBox = view1.root.findByProps({ "data-testid": "web-search-toggle-error" });
    assert.match(textContent(errBox), /服务暂时不可用|更新联网搜索设置失败/);
  } finally {
    if (view1) await act(async () => view1.unmount());
    teardown1();
  }

  // 2. GET load failure shows error + Retry recovers
  const teardown2 = setupDom("?tab=agent");
  setLocale("zh-CN");
  let getCount = 0;
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Lueyu" }, workspace: { id: 1, slug: "p", is_demo: false, pack_id: "ai-engineering" }, counts: {} });
    }
    if (path.endsWith("/settings/web-search")) {
      getCount += 1;
      if (getCount === 1) return Response.json({ detail: "boom" }, { status: 500 });
      return Response.json({
        enabled: true, provider_configured: true, active_provider: "bocha",
        spend_fuse_tripped: false, effective_enabled: true, is_demo: false,
        limits: { max_calls_per_turn: 2, per_minute: 5, daily: 30, max_snippet_chars: 650 },
      });
    }
    if (path.endsWith("/settings/agent-md")) {
      return Response.json({ path: "agent.md", exists: true, content: "x", version: 1, char_count: 1, max_chars: 600, explain_style: [], exam_rubric: [], default_template: "x", readonly: false });
    }
    if (path.endsWith("/settings/authored-skills")) {
      return Response.json({ readonly: false, items: [] });
    }
    return Response.json({});
  };

  let view2;
  try {
    const router2 = createMemoryRouter(
      [{ path: "/settings", element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))) }],
      { initialEntries: ["/settings?tab=agent"] },
    );
    await act(async () => {
      view2 = create(h(RouterProvider, { router: router2 }));
      await new Promise((r) => setTimeout(r, 40));
    });
    const loadErr = view2.root.findByProps({ "data-testid": "web-search-load-error" });
    assert.match(textContent(loadErr), /暂时无法读取联网搜索配置状态/);
    const retryBtn = loadErr.findByType("button");
    await act(async () => {
      retryBtn.props.onClick();
      await new Promise((r) => setTimeout(r, 40));
    });
    assert.equal(view2.root.findByProps({ "data-testid": "settings-web-search-toggle" }).props["aria-checked"], true);
  } finally {
    if (view2) await act(async () => view2.unmount());
    teardown2();
  }
});
