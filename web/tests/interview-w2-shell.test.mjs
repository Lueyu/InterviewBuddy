import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h, useEffect, useLayoutEffect, useState } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider, useLocation } from "react-router-dom";
import { AppStateProvider, useAppState } from "../src/components/AppState.tsx";
import WorkspaceLogin from "../src/components/WorkspaceLogin.tsx";
import { getLocale, setLocale } from "../src/i18n.ts";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import Questions from "../src/interview/library/Questions.tsx";

const INTERVIEW_CSS_PATH = new URL("../src/interview/interview.css", import.meta.url);

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (typeof node === "object" && "children" in node) return textContent(node.children);
  return "";
}

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem(key) {
      return map.has(key) ? map.get(key) : null;
    },
    setItem(key, value) {
      map.set(key, String(value));
    },
    removeItem(key) {
      map.delete(key);
    },
    clear() {
      map.clear();
    },
    _map: map,
  };
}

class FocusableElement {
  isConnected = true;
  focus() {
    globalThis.document.activeElement = this;
  }
}

function setupShellEnv({
  initialStorage = {},
  navLink = null,
  initialSessionStorage = {},
  isDemo = false,
  memoryCount = 3,
  recentSessions = [
    { id: 101, title: "RAG 架构追问复盘" },
    { id: 102, title: "Agent 工具调用稳定性" },
  ],
  bankItems = [
    { id: 201, short_code: "Q-201", title: "Transformer KV Cache 优化", topic: "llm", difficulty: 4, qtype: "open", source_type: "curated" },
    { id: 202, short_code: "Q-202", title: "RAG 召回重排评测指标", topic: "rag", difficulty: 3, qtype: "open", source_type: "curated" },
  ],
  pendingImports = [
    {
      id: 77,
      short_code: "IMP-77",
      status: "REVIEW",
      meta: { company: "ByteDance", level: "L6" },
      items: [
        { id: 1, title: "多 Agent 编排死循环如何熔断", status: "DRAFT", extract_confidence: 0.9, suggested_skill_key: "agent" },
      ],
    },
  ],
  failBank = false,
  authenticated = false,
  initialEntries = ["/chat"],
  routeExtra = [],
  chatChild = null,
} = {}) {
  const previousLocale = getLocale();
  const prevDescriptors = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    HTMLElement: Object.getOwnPropertyDescriptor(globalThis, "HTMLElement"),
    isSecureContext: Object.getOwnPropertyDescriptor(globalThis, "isSecureContext"),
  };

  const localStorage = createMemoryStorage(
    authenticated
      ? {
          "careerpilot-podcast-device-account": "acct-hash-1",
          "careerpilot-podcast-device-session": "epoch-1",
          ...initialStorage,
        }
      : initialStorage,
  );
  const sessionStorage = createMemoryStorage(
    authenticated
      ? {
          "cp-login-workspace": "personal",
          "cp-login-token": "secret-token-1",
          "careerpilot-podcast-device-account": "acct-hash-1",
          ...initialSessionStorage,
        }
      : initialSessionStorage,
  );

  const trigger = new FocusableElement();
  const input = new FocusableElement();
  const cmdCloseBtn = new FocusableElement();
  const drawerCloseBtn = new FocusableElement();
  const drawerLastBtn = new FocusableElement();
  const mobileMenuBtn = new FocusableElement();

  const cmdDialogNode = Object.assign(new FocusableElement(), {
    querySelectorAll: () => [input, cmdCloseBtn],
    contains: (el) => el === input || el === cmdCloseBtn,
  });
  const drawerNode = Object.assign(new FocusableElement(), {
    querySelectorAll: () => [drawerCloseBtn, drawerLastBtn],
    contains: (el) => el === drawerCloseBtn || el === drawerLastBtn,
  });

  const mediaListeners = new Set();
  const narrowListeners = new Set();
  let narrow = false;
  const matchMediaState = { matches: false };
  const viewport = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: (query) => {
      const isNarrow = query.includes("(max-width: 980px)");
      const mql = {
        media: query,
        get matches() {
          return isNarrow ? narrow : query.includes("(max-width: 768px)") && !matchMediaState.matches;
        },
        addEventListener(type, fn) {
          if (type === "change" && query.includes("(max-width: 768px)")) mediaListeners.add(fn);
          if (type === "change" && isNarrow) narrowListeners.add(fn);
        },
        removeEventListener(type, fn) {
          if (type === "change") {
            mediaListeners.delete(fn);
            narrowListeners.delete(fn);
          }
        },
      };
      return mql;
    },
  });

  const openNativeDialogs = { count: 0 };
  const activeModalSelectors = new Set();
  Object.defineProperty(globalThis, "window", { value: viewport, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "HTMLElement", { value: FocusableElement, configurable: true, writable: true });
  Object.defineProperty(globalThis, "isSecureContext", { value: true, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: {
      activeElement: trigger,
      documentElement: { dataset: {} },
      querySelector: (selector) => {
        const tokens = String(selector)
          .split(",")
          .map((part) => part.trim());
        if (openNativeDialogs.count > 0 && tokens.includes("dialog[open]")) return {};
        const hit = tokens.find((token) => activeModalSelectors.has(token));
        return hit ? { selector: hit } : null;
      },
    },
    configurable: true,
    writable: true,
  });

  const requests = [];
  globalThis.fetch = async (url, options = {}) => {
    const parsed = new URL(String(url), "http://localhost");
    const path = parsed.pathname;
    const query = parsed.search;
    requests.push({ path, query, searchParams: parsed.searchParams, method: options.method ?? "GET" });

    if (authenticated && path.endsWith("/auth/me")) {
      return Response.json({
        authenticated: true, auth_method: "pat", account: null, is_owner: true,
        workspace: { slug: "personal" },
      });
    }
    if (path.endsWith("/settings/overview")) {
      return Response.json({
        account: { display_name: "Alice", email: "alice@example.com" },
        workspace: { id: 1, name: "Personal", slug: "personal", is_demo: isDemo },
        counts: { memory: memoryCount },
      });
    }
    if (path.endsWith("/study/sessions")) {
      const q = (parsed.searchParams.get("q") ?? "").trim().toLowerCase();
      const filtered = q
        ? recentSessions.filter((s) => s.title.toLowerCase().includes(q))
        : recentSessions;
      return Response.json({ items: filtered });
    }
    if (path.endsWith("/bank/imports/pending")) {
      return Response.json({ imports: pendingImports });
    }
    if (path.endsWith("/bank")) {
      if (failBank) {
        return new Response(JSON.stringify({ detail: "Bank unavailable" }), {
          status: 500,
          headers: { "Content-Type": "application/json" },
        });
      }
      const q = (parsed.searchParams.get("q") ?? "").trim().toLowerCase();
      const filtered = q
        ? bankItems.filter((item) => item.title.toLowerCase().includes(q))
        : bankItems;
      return Response.json({
        total: filtered.length,
        items: filtered,
        facets: { topics: [] },
      });
    }
    return Response.json({ items: [] });
  };

  const stage = { scrollTop: 0 };
  let currentLocation = { pathname: "", search: "" };
  let latestAppState = null;

  function Observer() {
    const loc = useLocation();
    currentLocation = { pathname: loc.pathname, search: loc.search };
    latestAppState = useAppState();
    return h(
      "div",
      { "data-testid": "route-outlet" },
      `${loc.pathname}${loc.search}`,
      typeof chatChild === "function" ? chatChild({ viewport, activeModalSelectors }) : null,
    );
  }

  const childrenRoutes = [
    { path: "/chat", element: h(Observer) },
    { path: "/chat/:sessionId", element: h(Observer) },
    { path: "/library", element: h(Observer) },
    { path: "/library/:section", element: h(Observer) },
    { path: "/twin", element: h(Observer) },
    { path: "/settings", element: h(Observer) },
    ...routeExtra,
  ];

  const shellTree = h(
    AppStateProvider,
    null,
    h(InterviewAppearance, null, h(InterviewShell)),
  );
  const rootElement = authenticated
    ? h(WorkspaceLogin, { hideTopSignOut: true }, shellTree)
    : shellTree;

  const router = createMemoryRouter(
    [{ element: rootElement, children: childrenRoutes }],
    { initialEntries },
  );

  let view;
  const mount = async () => {
    await act(async () => {
      view = create(h(RouterProvider, { router }), {
        createNodeMock: (node) => {
          if (node.props?.id === "ia-main-content") return stage;
          if (node.type === "input") return input;
          if (node.props?.["data-testid"] === "hub-nav-library") return navLink;
          if (node.props?.className === "cp-cmdk-dialog") return cmdDialogNode;
          if (node.props?.className === "cp-cmdk-close") return cmdCloseBtn;
          if (node.props?.className === "ia-drawer") return drawerNode;
          if (node.props?.className === "ia-drawer-close") return drawerCloseBtn;
          if (node.props?.className === "ia-mobile-menu-btn") return mobileMenuBtn;
          return null;
        },
      });
    });
    // Flush microtasks for initial effects
    await act(async () => {
      await Promise.resolve();
    });
    return view;
  };

  const cleanup = async () => {
    if (view) {
      await act(async () => {
        view.unmount();
      });
      view = undefined;
    }
    router.dispose();
    setLocale(previousLocale);
    for (const [key, desc] of Object.entries(prevDescriptors)) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  };

  return {
    mount,
    cleanup,
    stage,
    router,
    viewport,
    localStorage,
    sessionStorage,
    requests,
    trigger,
    input,
    cmdCloseBtn,
    drawerCloseBtn,
    drawerLastBtn,
    mobileMenuBtn,
    openNativeDialogs,
    activeModalSelectors,
    setNarrow: (matches) => {
      narrow = matches;
      for (const fn of [...narrowListeners]) fn({ matches });
    },
    setDesktopViewport: (matches) => {
      matchMediaState.matches = matches;
      for (const fn of [...mediaListeners]) fn({ matches: !matches });
    },
    getView: () => view,
    getLocation: () => `${currentLocation.pathname}${currentLocation.search}`,
    getAppState: () => latestAppState,
  };
}

test("desktop rail collapse toggles data-rail-collapsed, persists to localStorage, and restores on remount", async () => {
  setLocale("zh-CN");
  const env1 = setupShellEnv();
  try {
    const view = await env1.mount();
    const shell = () => view.root.findByProps({ className: "ia-shell" });
    const toggle = () => view.root.findByProps({ className: "ia-rail-toggle" });

    assert.equal(shell().props["data-rail-collapsed"], "false");
    assert.equal(toggle().props["aria-expanded"], true);
    assert.ok(view.root.findAllByProps({ "data-testid": "cp-brand-emblem" }).length >= 1);
    assert.equal(view.root.findAllByProps({ className: "ia-recent" }).length, 1);
    const account = view.root.findByProps({ "data-testid": "cp-account-profile-trigger" });
    assert.match(textContent(account), /Alice/);
    assert.equal(
      view.root.findAllByProps({ "data-testid": "shell-pack-switcher" }).length,
      0,
      "Career track switcher must live in Settings, not the sidebar rail",
    );
    const docsLink = view.root.findByProps({ "data-testid": "rail-docs-link" });
    const welcomeLink = view.root.findByProps({ "data-testid": "rail-welcome-link" });
    assert.equal(docsLink.props.target, "_blank");
    assert.equal(docsLink.props.rel, "noopener noreferrer");
    assert.equal(welcomeLink.props.target, "_blank");
    assert.equal(welcomeLink.props.rel, "noopener noreferrer");
    assert.ok(
      env1.requests.some((r) => r.path.endsWith("/study/sessions") && r.searchParams.get("limit") === "20"),
      "Expected rail recent chats request with limit=20",
    );

    // Collapse rail
    await act(async () => {
      toggle().props.onClick();
    });

    assert.equal(shell().props["data-rail-collapsed"], "true");
    assert.equal(toggle().props["aria-expanded"], false);
    assert.equal(env1.localStorage.getItem("cp-rail-collapsed"), "true");
    assert.equal(
      view.root.findAllByProps({ className: "ia-recent" }).length,
      0,
      "Collapsed rail should hide recent chats section",
    );
    // Keep BrandEmblem and 4 primary nav links accessible in collapsed rail; Settings lives in bottom-left account card
    assert.ok(view.root.findAllByProps({ "data-testid": "cp-brand-emblem" }).length >= 1);
    const railNavLinks = view.root.findByProps({ className: "ia-nav" }).findAllByType("a");
    assert.equal(railNavLinks.length, 4);
    assert.equal(view.root.findByProps({ "data-testid": "cp-account-profile-trigger" }).props.type, "button");
    const feedback = view.root.findByProps({ className: "ia-rail" })
      .findByProps({ "data-testid": "shell-global-feedback-trigger" });
    assert.ok(feedback.props["aria-label"]);
    assert.equal(feedback.props.title, feedback.props["aria-label"]);
    assert.equal(feedback.props["aria-haspopup"], "dialog");
    for (const link of railNavLinks) {
      assert.ok(link.props.title, "Collapsed nav link must retain tooltip title");
      assert.ok(link.props["aria-label"], "Collapsed nav link must retain aria-label");
    }
  } finally {
    await env1.cleanup();
  }

  // Remount with persisted collapsed state
  const env2 = setupShellEnv({ initialStorage: { "cp-rail-collapsed": "true" } });
  try {
    const view = await env2.mount();
    const shell = () => view.root.findByProps({ className: "ia-shell" });
    const toggle = () => view.root.findByProps({ className: "ia-rail-toggle" });

    assert.equal(shell().props["data-rail-collapsed"], "true");
    assert.equal(toggle().props["aria-expanded"], false);

    // Expand rail again
    await act(async () => {
      toggle().props.onClick();
    });
    assert.equal(shell().props["data-rail-collapsed"], "false");
    assert.equal(toggle().props["aria-expanded"], true);
    assert.equal(env2.localStorage.getItem("cp-rail-collapsed"), "false");
  } finally {
    await env2.cleanup();
  }
});

test("Cmd+K CommandPalette opens via topbar button and keyboard shortcut, searches all 4 groups, executes via keyboard, and restores focus on Escape", async () => {
  setLocale("zh-CN");
  const env = setupShellEnv();
  try {
    const view = await env.mount();
    const pressWindowKey = async (key, mods = {}) => {
      const ev = Object.assign(new Event("keydown", { cancelable: true }), { key, ...mods });
      await act(async () => {
        env.viewport.dispatchEvent(ev);
        await Promise.resolve();
      });
      return ev;
    };

    // Initially closed
    assert.equal(view.root.findAllByProps({ role: "dialog" }).length, 0);

    // Open via topbar button
    const cmdkTrigger = view.root.findByProps({ className: "ia-cmdk-trigger" });
    await act(async () => {
      cmdkTrigger.props.onClick();
      await Promise.resolve();
    });

    const dialog = view.root.findByProps({ role: "dialog" });
    assert.equal(dialog.props["aria-modal"], "true");
    const combobox = dialog.findByProps({ role: "combobox" });
    assert.equal(globalThis.document.activeElement, env.input);

    // Verify all 3 backend endpoints queried on open
    assert.ok(env.requests.some((r) => r.path.endsWith("/study/sessions") && r.searchParams.get("limit") === "6"));
    assert.ok(env.requests.some((r) => r.path.endsWith("/bank") && r.searchParams.get("limit") === "6"));
    assert.ok(env.requests.some((r) => r.path.endsWith("/bank/imports/pending")));

    // Verify all 4 groups rendered
    const groups = dialog.findAllByProps({ role: "group" });
    assert.equal(groups.length, 4);

    // Escape closes and restores focus to previous active element
    const escEv = await pressWindowKey("Escape");
    assert.equal(escEv.defaultPrevented, true);
    assert.equal(view.root.findAllByProps({ role: "dialog" }).length, 0);
    assert.equal(globalThis.document.activeElement, env.trigger);

    // Open via Ctrl+K shortcut
    const ctrlK = await pressWindowKey("k", { ctrlKey: true });
    assert.equal(ctrlK.defaultPrevented, true);
    assert.equal(view.root.findAllByProps({ role: "dialog" }).length, 1);
    assert.equal(globalThis.document.activeElement, env.input);

    const searchInput = () => view.root.findByProps({ role: "combobox" });
    const options = () => view.root.findAllByProps({ role: "option" });

    // A narrow screen can omit the route hint without losing path search.
    const path = "/settings?tab=devices";
    await act(async () => {
      searchInput().props.onChange({ target: { value: path } });
      await Promise.resolve();
    });
    const devices = options().find((option) => textContent(option).includes("打开本地设备与配对"));
    assert.ok(devices);
    assert.match(textContent(devices.findByProps({ className: "cp-cmdk-path" })), /\/settings\?tab=devices/);
    assert.match(textContent(devices), /设置与设备/);

    // Search for "ByteDance" -> filters pending notes client-side
    await act(async () => {
      searchInput().props.onChange({ target: { value: "ByteDance" } });
      await Promise.resolve();
    });
    assert.ok(
      env.requests.some((r) => r.path.endsWith("/study/sessions") && r.searchParams.get("q") === "ByteDance"),
      "Expected live query param on /study/sessions",
    );
    assert.ok(
      env.requests.some((r) => r.path.endsWith("/bank") && r.searchParams.get("q") === "ByteDance"),
      "Expected live query param on /bank",
    );
    assert.equal(options().length, 1);
    assert.equal(options()[0].props["aria-selected"], true);

    // Execute via Enter -> navigates to /library/notes?batch=77
    await act(async () => {
      searchInput().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(env.getLocation(), "/library/notes?batch=77");
    assert.equal(view.root.findAllByProps({ role: "dialog" }).length, 0);

    // Reopen via Meta+K, search "RAG" -> matches recent chat 101 AND bank question 202
    const metaK = await pressWindowKey("k", { metaKey: true });
    assert.equal(metaK.defaultPrevented, true);
    await act(async () => {
      searchInput().props.onChange({ target: { value: "RAG" } });
      await Promise.resolve();
    });
    assert.equal(options().length, 2);
    assert.equal(options()[0].props["aria-selected"], true);

    // ArrowDown moves selection to second item (Bank Question -> /library/questions?q=...)
    await act(async () => {
      searchInput().props.onKeyDown({ key: "ArrowDown", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(options()[1].props["aria-selected"], true);
    assert.equal(searchInput().props["aria-activedescendant"], options()[1].props.id);

    await act(async () => {
      searchInput().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(
      env.getLocation(),
      `/library/questions?q=${encodeURIComponent("RAG 召回重排评测指标")}`,
    );

    // Reopen and test quick commands (LLM test, theme toggle, language switch, memory review, mock interview)
    await pressWindowKey("k", { ctrlKey: true });
    await act(async () => {
      searchInput().props.onChange({ target: { value: "LLM" } });
      await Promise.resolve();
    });
    await act(async () => {
      searchInput().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(env.getLocation(), "/settings?testLlm=1");

    // Empty result ignores Enter and stays open
    await pressWindowKey("k", { ctrlKey: true });
    await act(async () => {
      searchInput().props.onChange({ target: { value: "zzz-no-such-match-999" } });
      await Promise.resolve();
    });
    assert.equal(options().length, 0);
    assert.equal(searchInput().props["aria-activedescendant"], undefined);
    await act(async () => {
      searchInput().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(view.root.findAllByProps({ role: "dialog" }).length, 1);
    assert.equal(env.getLocation(), "/settings?testLlm=1");

    // Quick command: toggle theme
    const appDiv = () => view.root.findByProps({ className: "interview-app" });
    assert.equal(appDiv().props["data-interview-theme"], "light");
    await act(async () => {
      searchInput().props.onChange({ target: { value: "theme" } });
      await Promise.resolve();
    });
    await act(async () => {
      searchInput().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(appDiv().props["data-interview-theme"], "dark");

    // Quick command: switch language
    await pressWindowKey("k", { ctrlKey: true });
    await act(async () => {
      searchInput().props.onChange({ target: { value: "language" } });
      await Promise.resolve();
    });
    await act(async () => {
      searchInput().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(getLocale(), "en");
  } finally {
    await env.cleanup();
  }
});

test("CommandPalette gracefully degrades when one search API fails", async () => {
  setLocale("en");
  const env = setupShellEnv({ failBank: true });
  try {
    const view = await env.mount();
    await act(async () => {
      view.root.findByProps({ className: "ia-cmdk-trigger" }).props.onClick();
      await Promise.resolve();
    });

    const dialog = view.root.findByProps({ role: "dialog" });
    const text = textContent(dialog);
    assert.ok(text.includes("New chat"), "Quick commands should still render when /bank fails");
    assert.ok(text.includes("RAG 架构追问复盘"), "Recent chats should still render when /bank fails");
    assert.ok(text.includes("ByteDance"), "Pending notes should still render when /bank fails");
  } finally {
    await env.cleanup();
  }
});

test("CommandPalette supports ArrowUp wraparound, quick commands (new chat, mock interview, memory review), and aborts/discards stale async search responses", async () => {
  setLocale("zh-CN");
  let resolveSlowSessions;
  let slowSessionsCalls = 0;
  let slowSignal;
  const env = setupShellEnv();
  const baseFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const parsed = new URL(String(url), "http://localhost");
    if (parsed.pathname.endsWith("/study/sessions") && parsed.searchParams.get("q") === "slow") {
      slowSessionsCalls += 1;
      slowSignal = options.signal;
      return new Promise((resolve) => {
        resolveSlowSessions = () =>
          resolve(Response.json({ items: [{ id: 999, title: "STALE SLOW SESSION" }] }));
      });
    }
    return baseFetch(url, options);
  };

  try {
    const view = await env.mount();
    const memoryEvents = [];
    env.viewport.addEventListener("interview-memory-open", () => memoryEvents.push(true));

    // Open palette, test ArrowUp wraps from first to last option
    await act(async () => {
      view.root.findByProps({ className: "ia-cmdk-trigger" }).props.onClick();
      await Promise.resolve();
    });
    const searchInput = () => view.root.findByProps({ role: "combobox" });
    const options = () => view.root.findAllByProps({ role: "option" });
    assert.ok(options().length > 2);
    assert.equal(options()[0].props["aria-selected"], true);

    await act(async () => {
      searchInput().props.onKeyDown({ key: "ArrowUp", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(options().at(-1).props["aria-selected"], true);

    // Quick command: Open memory review dispatches event on /chat
    await act(async () => {
      searchInput().props.onChange({ target: { value: "记忆审核" } });
      await Promise.resolve();
    });
    await act(async () => {
      searchInput().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(memoryEvents.length, 1);

    // Quick command: Start mock interview -> /chat?skill=mock
    await act(async () => {
      view.root.findByProps({ className: "ia-cmdk-trigger" }).props.onClick();
      await Promise.resolve();
    });
    await act(async () => {
      searchInput().props.onChange({ target: { value: "mock" } });
      await Promise.resolve();
    });
    await act(async () => {
      searchInput().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(env.getLocation(), "/chat?skill=mock");

    // Quick command: New chat -> /chat?new=1
    await act(async () => {
      view.root.findByProps({ className: "ia-cmdk-trigger" }).props.onClick();
      await Promise.resolve();
    });
    await act(async () => {
      searchInput().props.onChange({ target: { value: "新建对话" } });
      await Promise.resolve();
    });
    await act(async () => {
      searchInput().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(env.getLocation(), "/chat?new=1");

    // Stale async response guard: start slow query, supersede with "RAG", then resolve slow query
    await act(async () => {
      view.root.findByProps({ className: "ia-cmdk-trigger" }).props.onClick();
      await Promise.resolve();
    });
    await act(async () => {
      searchInput().props.onChange({ target: { value: "slow" } });
      await Promise.resolve();
    });
    assert.equal(slowSessionsCalls, 1);
    await act(async () => {
      searchInput().props.onChange({ target: { value: "RAG" } });
      await Promise.resolve();
    });
    assert.equal(slowSignal?.aborted, true, "Superseded search request must be aborted via AbortController");
    await act(async () => {
      resolveSlowSessions?.();
      await Promise.resolve();
    });
    const dialogText = textContent(view.root.findByProps({ role: "dialog" }));
    assert.equal(dialogText.includes("STALE SLOW SESSION"), false, "Stale response must be ignored");
    assert.ok(dialogText.includes("RAG 架构追问复盘"), "Latest response must stay rendered");
  } finally {
    await env.cleanup();
  }
});

test("mobile slide-out drawer exposes New Chat, recent chats, profile and Sign Out without demo or workspace picker, and closes on Escape", async () => {
  setLocale("zh-CN");
  const env = setupShellEnv({ isDemo: true, authenticated: true });
  try {
    const view = await env.mount();
    const menuBtn = () => view.root.findByProps({ className: "ia-mobile-menu-btn" });
    assert.equal(menuBtn().props["aria-expanded"], false);

    // Open mobile drawer
    await act(async () => {
      menuBtn().props.onClick();
    });
    assert.equal(menuBtn().props["aria-expanded"], true);

    const drawer = view.root.findByProps({ className: "ia-drawer" });
    assert.equal(drawer.props.role, "dialog");
    assert.equal(drawer.props["aria-modal"], "true");

    const drawerJson = textContent(drawer);
    assert.ok(drawerJson.includes("新对话"), "Drawer must include New Chat");
    assert.ok(drawerJson.includes("RAG 架构追问复盘"), "Drawer must include recent chat history");
    assert.ok(!drawerJson.includes("演示数据"), "Demo badge must never render after demo mode removal");
    assert.ok(drawerJson.includes("退出登录"), "Drawer must include Sign Out when authenticated");

    // Account profile trigger closes drawer and navigates cleanly without opening Workspace Switcher
    const accountBtn = drawer.findByProps({ className: "ia-account-switch" });
    await act(async () => {
      accountBtn.props.onClick();
    });
    assert.equal(env.getAppState().wsOpen, false);
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 0);

    // Reopen drawer and close with Escape
    await act(async () => {
      menuBtn().props.onClick();
    });
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 1);
    const esc = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
    await act(async () => {
      env.viewport.dispatchEvent(esc);
    });
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 0);

    // Reopen drawer and close via close button
    await act(async () => {
      menuBtn().props.onClick();
    });
    const closeBtn = view.root.findByProps({ className: "ia-drawer-close" });
    await act(async () => {
      closeBtn.props.onClick();
    });
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 0);

    // Reopen drawer and close via backdrop click (and guard against drag-out)
    await act(async () => {
      menuBtn().props.onClick();
    });
    const backdrop = view.root.findByProps({ className: "ia-drawer-backdrop" });
    const fakeBackdrop = {};
    const fakeInner = {};
    // Drag starting inside drawer and ending on backdrop must NOT close drawer
    await act(async () => {
      backdrop.props.onMouseDown({ target: fakeInner, currentTarget: fakeBackdrop });
      backdrop.props.onClick({ target: fakeBackdrop, currentTarget: fakeBackdrop });
    });
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 1);
    // Clean mousedown + click on backdrop closes drawer
    await act(async () => {
      backdrop.props.onMouseDown({ target: fakeBackdrop, currentTarget: fakeBackdrop });
      backdrop.props.onClick({ target: fakeBackdrop, currentTarget: fakeBackdrop });
    });
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 0);

    // Reopen drawer and close on pathname navigation
    await act(async () => {
      menuBtn().props.onClick();
    });
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 1);
    await act(async () => {
      await env.router.navigate("/library");
    });
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 0);

    // Reopen drawer and close on query-param navigation within the same pathname
    await act(async () => {
      menuBtn().props.onClick();
    });
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 1);
    await act(async () => {
      await env.router.navigate("/library?view=recent");
    });
    assert.equal(
      view.root.findAllByProps({ className: "ia-drawer" }).length,
      0,
      "Mobile drawer must auto-close on query-param navigation",
    );

    // Reopen drawer and click Sign Out -> clears local session and returns to login form
    await act(async () => {
      menuBtn().props.onClick();
    });
    const drawerSignOut = view.root.findByProps({ className: "ia-drawer" }).findByProps({ className: "ia-signout" });
    await act(async () => {
      drawerSignOut.props.onClick();
    });
    assert.equal(env.sessionStorage.getItem("cp-login-token"), null);
    assert.ok(
      view.root.findAllByType("form").length >= 1,
      "Signing out from drawer must return WorkspaceLogin to login form",
    );
  } finally {
    await env.cleanup();
  }
});

test("Sign Out buttons are omitted when WorkspaceSession.canSignOut is false", async () => {
  setLocale("zh-CN");
  const env = setupShellEnv({ authenticated: false });
  try {
    const view = await env.mount();
    assert.equal(view.root.findAllByProps({ className: "ia-signout" }).length, 0);
    assert.equal(view.root.findAllByProps({ className: "ia-top-signout" }).length, 0);
  } finally {
    await env.cleanup();
  }
});

test("Questions initializes filter query from ?q= URL search param, clears ?q on Clear Filter, and reapplies repeat ?q= navigation", async () => {
  const previousLocale = getLocale();
  const prevFetch = globalThis.fetch;
  const prevStorage = globalThis.localStorage;
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  setLocale("zh-CN");
  const storage = createMemoryStorage();
  globalThis.localStorage = storage;
  Object.defineProperty(globalThis, "window", {
    value: Object.assign(new EventTarget(), {
      localStorage: storage,
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    }),
    configurable: true,
    writable: true,
  });
  const requestedUrls = [];
  globalThis.fetch = async (url) => {
    const parsed = new URL(String(url), "http://localhost");
    requestedUrls.push(parsed.pathname + parsed.search);
    if (parsed.pathname.endsWith("/bank/Q-201")) {
      return Response.json({ answer_html: "<p>Ref</p>" });
    }
    return Response.json({
      total: 1,
      items: [
        {
          id: 201,
          short_code: "Q-201",
          title: "Transformer KV Cache 优化",
          topic: "llm",
          difficulty: 4,
          qtype: "open",
          source_type: "curated",
          tags: [],
        },
      ],
      facets: { topics: [{ name: "llm", count: 1 }] },
    });
  };

  const router = createMemoryRouter(
    [{ path: "/library/questions", element: h(Questions) }],
    { initialEntries: ["/library/questions?q=Transformer"] },
  );
  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await Promise.resolve();
    });
    const searchInput = () => view.root.findByProps({ type: "search" });
    assert.equal(searchInput().props.value, "Transformer");
    assert.ok(
      requestedUrls.some((u) => u.includes("/bank?") && u.includes("q=Transformer")),
      `Expected /bank request pre-filtered with q=Transformer, got: ${JSON.stringify(requestedUrls)}`,
    );

    // Expand reference panel, then manually type a different query
    const refBtn = view.root.findAllByType("button").find((b) => textContent(b).includes("参考讲解"));
    assert.ok(refBtn, "Expected reference toggle button");
    await act(async () => {
      refBtn.props.onClick();
      await Promise.resolve();
    });
    assert.equal(refBtn.props["aria-expanded"], true);

    await act(async () => {
      searchInput().props.onChange({ target: { value: "KV Cache" } });
      await Promise.resolve();
    });
    assert.equal(searchInput().props.value, "KV Cache");

    // Repeat navigation to the SAME ?q=Transformer reapplies URL filter and resets expanded panel
    await act(async () => {
      await router.navigate("/library/questions?q=Transformer");
      await Promise.resolve();
    });
    assert.equal(searchInput().props.value, "Transformer");
    const refBtnAfterRepeat = view.root
      .findAllByType("button")
      .find((b) => textContent(b).includes("参考讲解"));
    assert.equal(refBtnAfterRepeat.props["aria-expanded"], false);

    // Clicking "清除筛选" clears both local query and ?q= in the URL
    const clearBtn = view.root.findAllByType("button").find((b) => textContent(b).includes("清除筛选"));
    assert.ok(clearBtn, "Expected Clear Filter button");
    await act(async () => {
      clearBtn.props.onClick();
      await Promise.resolve();
    });
    assert.equal(searchInput().props.value, "");
    assert.equal(router.state.location.search, "", "Clear Filter must remove ?q= from URL");

    // Navigating to a new ?q= updates the search input
    await act(async () => {
      await router.navigate("/library/questions?q=Agent");
      await Promise.resolve();
    });
    assert.equal(searchInput().props.value, "Agent");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    globalThis.fetch = prevFetch;
    globalThis.localStorage = prevStorage;
    if (prevWindow) Object.defineProperty(globalThis, "window", prevWindow);
    else delete globalThis.window;
    setLocale(previousLocale);
  }
});

test("CommandPalette and mobile drawer trap Tab/Shift+Tab focus, guard Cmd+K/Escape/Home/End, and expose accessible memory/mobile labels", async () => {
  setLocale("zh-CN");
  const env = setupShellEnv({ memoryCount: 3 });
  try {
    const view = await env.mount();

    // Accessible name on Task & Message Center trigger in minimal topbar
    const tcBtnZh = view.root.findByProps({ "data-testid": "task-center-trigger" });
    assert.equal(tcBtnZh.props["aria-label"], "任务与消息中心");
    assert.equal(tcBtnZh.props.title, "任务与消息中心");

    // Mobile 4-Tab companion dock separates /twin ("备战档案") from /library and excludes /plugins
    const mobileNavLinks = view.root.findByProps({ className: "ia-mobile-nav" }).findAllByType("a");
    assert.equal(mobileNavLinks.length, 4);
    assert.equal(mobileNavLinks[0].props["aria-label"], "伴学对话");
    assert.equal(mobileNavLinks[2].props["aria-label"], "备战档案");

    // Shift+Ctrl+K and Alt+Ctrl+K must NOT open CommandPalette
    for (const mods of [
      { ctrlKey: true, shiftKey: true },
      { ctrlKey: true, altKey: true },
    ]) {
      const ev = Object.assign(new Event("keydown", { cancelable: true }), { key: "k", ...mods });
      await act(async () => env.viewport.dispatchEvent(ev));
      assert.equal(ev.defaultPrevented, false);
      assert.equal(view.root.findAllByProps({ className: "cp-cmdk-dialog" }).length, 0);
    }

    // Cmd+K must NOT open while WorkspaceSwitcher (wsOpen) is open
    await act(async () => {
      env.getAppState().setWsOpen(true);
    });
    const evWhileWs = Object.assign(new Event("keydown", { cancelable: true }), { key: "k", ctrlKey: true });
    await act(async () => env.viewport.dispatchEvent(evWhileWs));
    assert.equal(evWhileWs.defaultPrevented, false);
    assert.equal(view.root.findAllByProps({ className: "cp-cmdk-dialog" }).length, 0);
    await act(async () => {
      env.getAppState().setWsOpen(false);
    });

    // Cmd+K must NOT open while a native <dialog open>, ConfirmDialog (.cp-dialog-panel), or .modal-mask is open
    env.openNativeDialogs.count = 1;
    const evWhileDialog = Object.assign(new Event("keydown", { cancelable: true }), { key: "k", ctrlKey: true });
    await act(async () => env.viewport.dispatchEvent(evWhileDialog));
    assert.equal(evWhileDialog.defaultPrevented, false);
    assert.equal(view.root.findAllByProps({ className: "cp-cmdk-dialog" }).length, 0);
    env.openNativeDialogs.count = 0;

    for (const blocker of [".cp-dialog-panel", ".modal-mask"]) {
      env.activeModalSelectors.add(blocker);
      const evWhileBlocker = Object.assign(new Event("keydown", { cancelable: true }), {
        key: "k",
        ctrlKey: true,
      });
      await act(async () => env.viewport.dispatchEvent(evWhileBlocker));
      assert.equal(evWhileBlocker.defaultPrevented, false, `Cmd+K must yield when ${blocker} is open`);
      assert.equal(
        view.root.findAllByProps({ className: "cp-cmdk-dialog" }).length,
        0,
        `CommandPalette must not open over ${blocker}`,
      );
      env.activeModalSelectors.delete(blocker);
    }

    // Open CommandPalette -> Tab / Shift+Tab focus trap cycles input <-> close button
    await act(async () => {
      view.root.findByProps({ className: "ia-cmdk-trigger" }).props.onClick();
      await Promise.resolve();
    });
    assert.equal(globalThis.document.activeElement, env.input);

    // Home / End inside combobox input must NOT be prevented so text-caret navigation works
    for (const key of ["Home", "End"]) {
      let prevented = false;
      await act(async () => {
        view.root.findByProps({ role: "combobox" }).props.onKeyDown({
          key,
          nativeEvent: {},
          preventDefault() {
            prevented = true;
          },
        });
      });
      assert.equal(prevented, false, `${key} should not be intercepted on combobox input`);
    }

    // Shift+Tab from first focusable (input) wraps to last (cmdCloseBtn)
    const shiftTabCmd = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab", shiftKey: true });
    await act(async () => env.viewport.dispatchEvent(shiftTabCmd));
    assert.equal(shiftTabCmd.defaultPrevented, true);
    assert.equal(globalThis.document.activeElement, env.cmdCloseBtn);

    // Tab from last focusable (cmdCloseBtn) wraps back to first (input)
    const tabCmd = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab" });
    await act(async () => env.viewport.dispatchEvent(tabCmd));
    assert.equal(tabCmd.defaultPrevented, true);
    assert.equal(globalThis.document.activeElement, env.input);

    // Already-prevented Escape on window does not double-trigger close
    const prePreventedEsc = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
    prePreventedEsc.preventDefault();
    await act(async () => env.viewport.dispatchEvent(prePreventedEsc));
    assert.equal(view.root.findAllByProps({ className: "cp-cmdk-dialog" }).length, 1);

    // Backdrop drag-out must NOT close CommandPalette
    const cmdBackdrop = view.root.findByProps({ className: "cp-cmdk-backdrop" });
    const fakeCmdBackdrop = {};
    const fakeCmdInner = {};
    await act(async () => {
      cmdBackdrop.props.onMouseDown({ target: fakeCmdInner, currentTarget: fakeCmdBackdrop });
      cmdBackdrop.props.onClick({ target: fakeCmdBackdrop, currentTarget: fakeCmdBackdrop });
    });
    assert.equal(view.root.findAllByProps({ className: "cp-cmdk-dialog" }).length, 1);

    // Close CommandPalette via Escape -> restores focus to trigger
    const realEsc = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
    await act(async () => env.viewport.dispatchEvent(realEsc));
    assert.equal(view.root.findAllByProps({ className: "cp-cmdk-dialog" }).length, 0);
    assert.equal(globalThis.document.activeElement, env.trigger);

    // Mobile drawer focus move, Tab/Shift+Tab trap, focus restore fallback, and >=769px auto-close
    const detachedOpener = new FocusableElement();
    detachedOpener.isConnected = false;
    globalThis.document.activeElement = detachedOpener;
    await act(async () => {
      view.root.findByProps({ className: "ia-mobile-menu-btn" }).props.onClick();
    });
    assert.equal(globalThis.document.activeElement, env.drawerCloseBtn, "Drawer open must move focus into drawer");

    // Shift+Tab from first (drawerCloseBtn) wraps to last (drawerLastBtn)
    const shiftTabDrawer = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab", shiftKey: true });
    await act(async () => env.viewport.dispatchEvent(shiftTabDrawer));
    assert.equal(shiftTabDrawer.defaultPrevented, true);
    assert.equal(globalThis.document.activeElement, env.drawerLastBtn);

    // Tab from last (drawerLastBtn) wraps to first (drawerCloseBtn)
    const tabDrawer = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab" });
    await act(async () => env.viewport.dispatchEvent(tabDrawer));
    assert.equal(tabDrawer.defaultPrevented, true);
    assert.equal(globalThis.document.activeElement, env.drawerCloseBtn);

    // Viewport resize >=769px auto-closes drawer and restores focus to mobile menu button fallback
    await act(async () => {
      env.setDesktopViewport(true);
    });
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 0);
    assert.equal(
      globalThis.document.activeElement,
      env.mobileMenuBtn,
      "Drawer close must fall back to mobile menu button when previous focus is detached",
    );

    // Regression: pressing Ctrl+K while mobile drawer is open must close drawer AND keep focus on CommandPalette input
    env.setDesktopViewport(false);
    globalThis.document.activeElement = env.trigger;
    await act(async () => {
      view.root.findByProps({ className: "ia-mobile-menu-btn" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 1);
    assert.equal(globalThis.document.activeElement, env.drawerCloseBtn);

    const ctrlKFromDrawer = Object.assign(new Event("keydown", { cancelable: true }), {
      key: "k",
      ctrlKey: true,
    });
    await act(async () => {
      env.viewport.dispatchEvent(ctrlKFromDrawer);
      await Promise.resolve();
    });
    assert.equal(ctrlKFromDrawer.defaultPrevented, true);
    assert.equal(view.root.findAllByProps({ className: "ia-drawer" }).length, 0);
    assert.equal(view.root.findAllByProps({ className: "cp-cmdk-dialog" }).length, 1);
    assert.equal(
      globalThis.document.activeElement,
      env.input,
      "Drawer close layout effect must not steal focus away from CommandPalette input",
    );
  } finally {
    await env.cleanup();
  }
});

test("CommandPalette skips restoring previous focus when an executed command opens another aria-modal dialog", async () => {
  setLocale("zh-CN");
  const modalCloseBtn = new FocusableElement();

  function OverlayMemoryDialog({ viewport, activeModalSelectors }) {
    const [open, setOpen] = useState(false);

    useEffect(() => {
      const onOpen = () => {
        activeModalSelectors.add('[role="dialog"][aria-modal="true"]');
        setOpen(true);
      };
      viewport.addEventListener("interview-memory-open", onOpen);
      return () => {
        viewport.removeEventListener("interview-memory-open", onOpen);
        activeModalSelectors.delete('[role="dialog"][aria-modal="true"]');
      };
    }, [viewport, activeModalSelectors]);

    useLayoutEffect(() => {
      if (!open) return;
      modalCloseBtn.focus();
    }, [open]);

    if (!open) return null;
    return h(
      "aside",
      { className: "ia-inspector", role: "dialog", "aria-modal": "true" },
      h("button", { type: "button", className: "ia-inspector-close" }, "Close"),
    );
  }

  const env = setupShellEnv({
    chatChild: (ctx) => h(OverlayMemoryDialog, ctx),
  });

  try {
    const view = await env.mount();
    globalThis.document.activeElement = env.trigger;

    // Open CommandPalette
    await act(async () => {
      view.root.findByProps({ className: "ia-cmdk-trigger" }).props.onClick();
      await Promise.resolve();
    });
    assert.equal(view.root.findAllByProps({ className: "cp-cmdk-dialog" }).length, 1);
    assert.equal(globalThis.document.activeElement, env.input);

    // Execute "打开记忆审核" -> opens overlay role="dialog" aria-modal="true" while CommandPalette closes
    const memoryOpt = view.root
      .findAllByProps({ role: "option" })
      .find((opt) => textContent(opt).includes("打开记忆审核"));
    assert.ok(memoryOpt, "Expected '打开记忆审核' option in CommandPalette");

    await act(async () => {
      memoryOpt.props.onClick();
      await Promise.resolve();
    });

    assert.equal(view.root.findAllByProps({ className: "cp-cmdk-dialog" }).length, 0);
    assert.equal(view.root.findAllByProps({ className: "ia-inspector" }).length, 1);
    assert.equal(
      globalThis.document.activeElement,
      modalCloseBtn,
      "CommandPalette close must NOT steal focus back to previous trigger when another aria-modal dialog opened",
    );
  } finally {
    await env.cleanup();
  }
});

test("shell rail, topbar, drawer, and command palette support full zh-CN / en bilingual rendering with minimal 3-control topbar", async () => {
  setLocale("zh-CN");
  const env = setupShellEnv({ isDemo: true });
  try {
    const view = await env.mount();

    // Unified topbar: Cmd+K, Task Center trigger, and single Xuan-Paper/Pine-Soot theme pill (no duplicate legacy .ia-theme)
    const topTools = view.root.findByProps({ className: "ia-top-tools" });
    assert.equal(topTools.findAllByProps({ className: "ia-cmdk-trigger" }).length, 1);
    assert.equal(topTools.findAllByProps({ "data-testid": "task-center-trigger" }).length, 1);
    assert.equal(topTools.findAllByProps({ "data-testid": "workspace-theme-pill" }).length, 1);
    assert.equal(topTools.findAllByProps({ className: "ia-theme" }).length, 0);

    let out = JSON.stringify(view.toJSON());
    assert.ok(out.includes("伴学对话"));
    assert.ok(out.includes("新对话"));
    assert.ok(out.includes("最近对话"));

    // Switch to English
    await act(async () => {
      setLocale("en");
    });
    out = JSON.stringify(view.toJSON());
    assert.ok(out.includes("Companion"));
    assert.ok(out.includes("New conversation"));
    assert.ok(out.includes("Recent conversations"));

    // Open mobile drawer in EN
    await act(async () => {
      view.root.findByProps({ className: "ia-mobile-menu-btn" }).props.onClick();
    });
    const drawerEn = textContent(view.root.findByProps({ className: "ia-drawer" }));
    assert.ok(drawerEn.includes("New conversation"));
    assert.ok(!drawerEn.includes("Demo workspace"), "Demo workspace label must never appear");

    // Open CommandPalette in EN
    await act(async () => {
      view.root.findByProps({ className: "ia-cmdk-trigger" }).props.onClick();
      await Promise.resolve();
    });
    const cmdkEn = textContent(view.root.findByProps({ role: "dialog" }));
    assert.ok(cmdkEn.includes("Quick commands"));
    assert.ok(cmdkEn.includes("Start mock interview"));
    assert.ok(cmdkEn.includes("Test LLM connection"));
  } finally {
    await env.cleanup();
  }
});

test("command results fit both grid tracks and mobile search keeps full-sized touch targets", async () => {
  const base = await readFile(INTERVIEW_CSS_PATH, "utf8");
  const touch = await readFile(new URL("../src/interview/mobile/mobile-controls.css", import.meta.url), "utf8");
  for (const track of ["listbox", "group"]) {
    assert.match(base, new RegExp("\\.cp-cmdk-" + track + "\\s*\\{[^}]*grid-template-columns:\\s*minmax\\(0, 1fr\\)"));
  }
  for (const target of ["input", "close", "option"]) {
    assert.match(touch, new RegExp("\\.cp-cmdk-" + target + "\\s*\\{[^}]*min-height:\\s*var\\(--cp-touch\\)"));
  }
  assert.match(touch, /\.cp-cmdk-path[^{]*\{[^}]*display:\s*none/);
  assert.match(touch, /\.cp-cmdk-option-title\s*\{[^}]*white-space:\s*normal/);
});

test("interview.css uses strictly 3-tier breakpoints (1120px & 768px only), consumes --cp-* glass tokens, respects reduced motion, and has zero global leaks", async () => {
  const raw = await readFile(INTERVIEW_CSS_PATH, "utf8");
  const css = raw.replace(/\r\n/g, "\n").replace(/\/\*[\s\S]*?\*\//g, "");

  // Zero external CDN URLs or @import
  assert.equal(/https?:\/\//i.test(css), false, "interview.css must not contain external URLs");
  assert.equal(/@import\b/i.test(css), false, "interview.css must not use @import");

  // Zero global :root / html / body selectors
  assert.equal(/(^|[\s,}])(:root|html|body)\b/m.test(css), false, "interview.css must not leak global selectors");

  // Strictly 3 tiers: only max-width: 1120px and max-width: 768px (zero 780px or 365px)
  const maxWidths = [...css.matchAll(/@media[^{]+/gi)].flatMap(([query]) =>
    [...query.matchAll(/max-width\s*:\s*([^)\s]+)/gi)].map((match) => match[1]),
  );
  assert.ok(maxWidths.includes("1120px"), "interview.css must include tablet breakpoint @media (max-width: 1120px)");
  assert.ok(maxWidths.includes("768px"), "interview.css must include mobile breakpoint @media (max-width: 768px)");
  assert.equal(maxWidths.includes("780px"), false, "Legacy 780px breakpoint must be removed");
  assert.equal(maxWidths.includes("365px"), false, "Legacy 365px breakpoint must be removed");
  assert.deepEqual(
    [...new Set(maxWidths)].sort(),
    ["1120px", "768px"],
    `Expected ONLY 1120px and 768px max-width breakpoints, found: ${JSON.stringify(maxWidths)}`,
  );

  // Consumes v4.6 --cp-* optical tokens
  for (const token of [
    "--cp-bg-rail",
    "--cp-bg-glass",
    "--cp-bg-surface",
    "--cp-glass-blur",
    "--cp-border-subtle",
    "--cp-border-default",
    "--cp-spring",
    "--cp-accent-tint",
    "--cp-text-primary",
  ]) {
    assert.ok(css.includes(`var(${token})`), `interview.css must consume ${token}`);
  }

  // Required shell, drawer, and command palette selectors
  for (const selector of [
    ".ia-shell",
    '[data-rail-collapsed="true"]',
    ".ia-rail",
    ".ia-topbar",
    ".ia-drawer",
    ".ia-drawer-backdrop",
    ".cp-cmdk-backdrop",
    ".cp-cmdk-dialog",
    ".ia-mobile-nav",
  ]) {
    assert.ok(css.includes(selector), `interview.css missing styles for ${selector}`);
  }

  // Collapsed-rail descendant rules must stay strictly scoped under .ia-rail so .ia-drawer stays full-width
  for (const descendant of [".ia-new", ".ia-nav a", ".ia-account-switch", ".ia-signout"]) {
    const scopedSelector = `.ia-shell[data-rail-collapsed="true"] .ia-rail ${descendant}`;
    assert.ok(
      css.includes(scopedSelector),
      `Expected collapsed-rail style to be scoped strictly under .ia-rail: ${scopedSelector}`,
    );
  }
  const collapsedDescendantSelectors = [
    ...css.matchAll(/\.ia-shell\[data-rail-collapsed="true"\]\s+([^{,]+)/g),
  ].map((m) => m[1].trim());
  assert.ok(collapsedDescendantSelectors.length >= 5, "Expected collapsed-rail descendant rules");
  for (const tail of collapsedDescendantSelectors) {
    assert.ok(
      tail === ".ia-rail" || tail.startsWith(".ia-rail ") || tail.startsWith(".ia-rail>") || tail.startsWith(".ia-rail:"),
      `Collapsed-rail descendant selector must be scoped to .ia-rail, found: ".ia-shell[data-rail-collapsed=\\"true\\"] ${tail}"`,
    );
  }

  // Stacking z-index above podcast-mini (55) and ConfirmDialog (60), overscroll containment, and mobile hygiene
  const drawerBackdropZ = css.match(/\.ia-drawer-backdrop\s*\{[^}]*z-index\s*:\s*(\d+)/);
  const cmdkBackdropZ = css.match(/\.cp-cmdk-backdrop\s*\{[^}]*z-index\s*:\s*(\d+)/);
  assert.ok(drawerBackdropZ && Number(drawerBackdropZ[1]) >= 70, "Drawer backdrop z-index must be >= 70");
  assert.ok(cmdkBackdropZ && Number(cmdkBackdropZ[1]) >= 80, "CommandPalette backdrop z-index must be >= 80");
  assert.ok(css.includes("overscroll-behavior: contain"), "Scroll containers must set overscroll-behavior: contain");
  assert.ok(css.includes(".ia-brand:focus-visible"), "Brand link must define focus-visible ring");
  assert.match(css, /\.ia-shell\s*\{[^}]*grid-template-columns:\s*(?:var\(--ia-rail-width,\s*)?224px\)?\s+minmax\(0,\s*1fr\);/, "Match the fully expanded workspace rail in Figma 111:75");
  assert.match(css, /\.ia-shell\s*\{[^}]*--ia-topbar-height:\s*52px;/);
  assert.match(css, /\.ia-topbar\s*\{[^}]*min-height:\s*var\(--ia-topbar-height\);/);
  assert.match(css, /\.ia-stage\[data-page="chat"\]\s*\{[^}]*height:\s*calc\(100dvh - var\(--ia-topbar-height\)/);
  assert.match(css, /\.ia-brand\s*\{[^}]*font-size:\s*15\.5px;/, "Sidebar brand wordmark must size cleanly at 15.5px without ellipsis");
  assert.match(css, /\.cp-cmdk-input\s*\{[^}]*font-size:\s*16px;/, "Mobile command palette input must use 16px font-size");
  assert.match(
    css,
    /\.ia-cmdk-trigger\s+\.cp-keycap\s*\{[^}]*display:\s*none;/,
    "Mobile command palette trigger must hide desktop keycap",
  );

  // Respects prefers-reduced-motion
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
  assert.ok(css.includes(".ia-nav-hover-pill"), "interview.css must define .ia-nav-hover-pill");
  assert.ok(css.includes(".ia-nav-active-bar"), "interview.css must define .ia-nav-active-bar");
});

test("Sidebar nav renders sliding hover pill and vertical active indicator across routes and hover states", async () => {
  const env = setupShellEnv({ initialRoute: "/chat" });
  try {
    const view = await env.mount();
    const nav = view.root.find((n) => n.type === "nav" && n.props.className === "ia-nav");
    const hoverPill = () => nav.findByProps({ className: "ia-nav-hover-pill" });
    const activeBar = () => nav.findByProps({ className: "ia-nav-active-bar" });
    const links = nav.findAllByType("a");

    assert.equal(activeBar().props["data-visible"], "true");
    assert.equal(activeBar().props["data-active-index"], 0);
    assert.equal(hoverPill().props["data-visible"], "false");

    // Hovering an inactive nav item reveals sliding hover pill
    act(() => {
      links[1].props.onMouseEnter({ currentTarget: { offsetLeft: 0, offsetTop: 44, offsetWidth: 212, offsetHeight: 40 } });
    });
    assert.equal(hoverPill().props["data-visible"], "true");
    assert.match(String(hoverPill().props.style.transform), /translate3d\(0px, 44px, 0\)/);

    // Leaving nav hides hover pill cleanly
    act(() => {
      nav.props.onMouseLeave();
    });
    assert.equal(hoverPill().props["data-visible"], "false");

    // Hovering already-active item keeps hover pill hidden
    act(() => {
      links[0].props.onMouseEnter({ currentTarget: { offsetLeft: 0, offsetTop: 0, offsetWidth: 212, offsetHeight: 40 } });
    });
    assert.equal(hoverPill().props["data-visible"], "false");
  } finally {
    await env.cleanup();
  }
});

test("mobile stage resets on a new page or settings tab without moving inline filters or deep links", async () => {
  const env = setupShellEnv({ initialEntries: ["/library/projects"] });
  try {
    await env.mount();
    env.stage.scrollTop = 660;
    await act(async () => { await env.router.navigate("/library/projects?q=rag"); });
    assert.equal(env.stage.scrollTop, 660);
    await act(async () => { await env.router.navigate("/settings?tab=devices"); });
    assert.equal(env.stage.scrollTop, 0);
    env.stage.scrollTop = 320;
    await act(async () => { await env.router.navigate("/settings?tab=account"); });
    assert.equal(env.stage.scrollTop, 0);
    env.stage.scrollTop = 320;
    await act(async () => { await env.router.navigate("/settings?tab=models#tts"); });
    assert.equal(env.stage.scrollTop, 320);
  } finally {
    await env.cleanup();
  }
});

test("a narrow desktop rail responds to resizing without storing defaults or overriding explicit choices", async () => {
  for (const saved of [null, "false", "true"]) {
    const key = "cp-rail-collapsed";
    const env = setupShellEnv({ initialStorage: saved == null ? {} : { [key]: saved } });
    try {
      env.setDesktopViewport(true);
      env.setNarrow(true);
      const view = await env.mount();
      const collapsed = () => view.root.findByProps({ className: "ia-shell" }).props["data-rail-collapsed"];
      assert.equal(collapsed(), saved ?? "true");
      await act(async () => env.setNarrow(false));
      assert.equal(collapsed(), saved ?? "false");
      await act(async () => env.setNarrow(true));
      assert.equal(collapsed(), saved ?? "true");
      assert.equal(env.localStorage.getItem(key), saved);

      await act(async () => view.root.findByProps({ className: "ia-rail-toggle" }).props.onClick());
      const explicit = saved === "false" ? "true" : "false";
      assert.equal(collapsed(), explicit);
      assert.equal(env.localStorage.getItem(key), explicit);
      await act(async () => env.setNarrow(false));
      assert.equal(collapsed(), explicit);
      await act(async () => env.setNarrow(true));
      assert.equal(collapsed(), explicit);
    } finally {
      await env.cleanup();
    }
  }
});

test("the active sidebar mark follows final row dimensions after a width transition", async (t) => {
  const navLink = { offsetTop: 478, offsetHeight: 44, parentElement: {} };
  const env = setupShellEnv({ initialEntries: ["/library"], navLink });
  const old = globalThis.ResizeObserver;
  const listeners = new Map();
  globalThis.ResizeObserver = class {
    constructor(fn) { this.fn = fn; }
    observe(target) { listeners.set(target, this.fn); }
    disconnect() {
      for (const [target, fn] of listeners) if (fn === this.fn) listeners.delete(target);
    }
  };
  t.after(() => {
    if (old) globalThis.ResizeObserver = old;
    else delete globalThis.ResizeObserver;
  });
  try {
    env.setDesktopViewport(true);
    const view = await env.mount();
    const nav = view.root.findByProps({ className: "ia-nav" });
    const mark = () => nav.findByProps({ className: "ia-nav-active-bar" }).props.style;
    assert.equal(mark().transform, "translate3d(0, 489px, 0)");
    navLink.offsetTop = 192;
    act(() => listeners.get(navLink.parentElement)?.());
    assert.equal(mark().transform, "translate3d(0, 203px, 0)");
    assert.equal(mark().height, "22px");
  } finally {
    await env.cleanup();
  }
  assert.equal(listeners.size, 0);
});
