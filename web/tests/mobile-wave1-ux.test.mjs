import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider, useLocation } from "react-router-dom";
import { AppStateProvider } from "../src/components/AppState.tsx";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import AuthGate, { useWorkspaceSession } from "../src/interview/auth/AuthGate.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import { EdgeStatusCapsule } from "../src/interview/layout/EdgeStatusCapsule.tsx";
import { SwipeCardDeck } from "../src/interview/mobile/SwipeCardDeck.tsx";
import { clearLocalSession, localWorkspace } from "../src/api/localTransport.ts";
import { setLocale } from "../src/i18n.ts";

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

function setupEnv({ mobile = true, fetchImpl } = {}) {
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
  };

  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const docEl = { dataset: {} };
  const viewport = Object.assign(new EventTarget(), {
    innerWidth: mobile ? 390 : 1280,
    innerHeight: mobile ? 844 : 900,
    localStorage,
    sessionStorage,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    matchMedia: (query) => ({
      media: query,
      matches: query.includes("max-width: 768px") ? mobile : query.includes("min-width: 769px") ? !mobile : false,
      addEventListener() {},
      removeEventListener() {},
    }),
  });

  Object.defineProperty(globalThis, "window", { value: viewport, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: Object.assign(new EventTarget(), {
      activeElement: null,
      documentElement: docEl,
      querySelector: () => null,
    }),
    configurable: true,
    writable: true,
  });

  globalThis.fetch =
    fetchImpl ??
    (async () => Response.json({}));

  return {
    viewport,
    localStorage,
    sessionStorage,
    cleanup() {
      try {
        clearLocalSession();
      } catch {
        /* ignore */
      }
      for (const [k, desc] of Object.entries(prev)) {
        if (desc) Object.defineProperty(globalThis, k, desc);
        else delete globalThis[k];
      }
    },
  };
}

test("EdgeStatusCapsule on <=768px hides offline pill and only renders compact pill when desktop is online", async () => {
  setLocale("zh-CN");
  const env = setupEnv({ mobile: true });
  try {
    let view;
    await act(async () => {
      view = create(
        h(EdgeStatusCapsule, {
          isDemo: false,
          initialDevicesState: { total_count: 0, online_count: 0, queued_tasks_count: 0, items: [] },
          initialApprovals: [],
        }),
      );
    });
    assert.equal(
      view.root.findAllByProps({ "data-testid": "edge-status-capsule" }).length,
      0,
      "Mobile topbar must NOT show alarming offline Local Computer pill",
    );

    const refresh = (transport) => act(async () => {
      view.update(
        h(EdgeStatusCapsule, {
          isDemo: false,
          initialDevicesState: {
            total_count: 1,
            online_count: 1,
            queued_tasks_count: 0,
            items: [
              {
                id: 7,
                name: "Lueyu-PC",
                platform: "win32",
                online: true,
                transport,
                rtt_ms: 14,
                plugins_count: 3,
                policy_mode: "workspace",
                revoked_at: null,
              },
            ],
          },
          initialApprovals: [],
        }),
      );
    });
    // A heartbeat alone is not a working connection, even if an old server marked it online.
    await refresh("offline");
    assert.equal(view.root.findAllByProps({ "data-testid": "edge-status-capsule" }).length, 0);
    await refresh("wss");
    const pill = view.root.findByProps({ "data-testid": "edge-status-capsule" });
    assert.equal(pill.props["data-status"], "online");
  } finally {
    env.cleanup();
  }
});

test("SwipeCardDeck renders mono counter and updates active index when clicking dots", async () => {
  const env = setupEnv({ mobile: true });
  let selected = -1;
  try {
    let view;
    await act(async () => {
      view = create(
        h(
          SwipeCardDeck,
          {
            count: 3,
            heading: "滑动挑一套开刷",
            ariaLabel: "速测滑卡",
            testId: "test-deck",
            onIndexChange: (i) => (selected = i),
          },
          h("div", { key: 1 }, "Card 1"),
          h("div", { key: 2 }, "Card 2"),
          h("div", { key: 3 }, "Card 3"),
        ),
      );
    });

    const counter = view.root.findByProps({ "data-testid": "test-deck-counter" });
    assert.equal(counter.children.join(""), "01 / 03");

    const dots = view.root.findAllByProps({ role: "tab" });
    assert.equal(dots.length, 3);
    await act(async () => {
      dots[2].props.onClick();
    });
    assert.equal(selected, 2);
    assert.equal(view.root.findByProps({ "data-testid": "test-deck-counter" }).children.join(""), "03 / 03");
  } finally {
    env.cleanup();
  }
});

test("AuthGate ignores ?demo=1 and keeps authenticated user on personal workspace with zero Demo banner", async () => {
  setLocale("zh-CN");
  let meHeaders = [];
  const env = setupEnv({
    mobile: true,
    fetchImpl: async (url, init) => {
      const path = new URL(String(url), "http://localhost").pathname;
      const ws = init?.headers?.["X-Workspace"] || init?.headers?.get?.("X-Workspace") || localWorkspace();
      if (path.endsWith("/auth/me")) {
        meHeaders.push(ws);
        return Response.json({
          authenticated: true,
          account: { id: 1, display_name: "Lueyu", email: "lueyu@example.com" },
          workspace: { id: 1, slug: "personal", name: "Personal", is_demo: false, kind: "personal" },
          demo_readonly: false,
        });
      }
      if (path.endsWith("/auth/providers")) {
        return Response.json({ session_cookie_present: true, providers: [] });
      }
      return Response.json({});
    },
  });

  function Probe() {
    const loc = useLocation();
    const { activeWorkspace, demoReadonly } = useWorkspaceSession();
    return h("div", {
      "data-testid": "auth-probe",
      "data-ws": activeWorkspace,
      "data-demo": String(Boolean(demoReadonly)),
      "data-search": loc.search,
    });
  }

  try {
    const router = createMemoryRouter(
      [{ path: "/chat", element: h(AuthGate, { hideTopSignOut: true }, h(Probe)) }],
      { initialEntries: ["/chat?demo=1"] },
    );

    let view;
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 30));
    });

    const probe = view.root.findByProps({ "data-testid": "auth-probe" });
    assert.equal(probe.props["data-ws"], "personal", "Must stay on personal workspace even with ?demo=1");
    assert.equal(probe.props["data-demo"], "false", "demoReadonly must always be false");
    assert.equal(view.root.findAllByProps({ "data-testid": "demo-return-personal-btn" }).length, 0);
    assert.equal(localWorkspace(), "personal", "localWorkspace must stay personal");
    assert.ok(meHeaders.includes("personal"), "Must fetch /auth/me under personal workspace");
  } finally {
    env.cleanup();
  }
});

test("InterviewShell mobile Quick Tools sheet omits workspace switcher/demo and exposes audio setup, edge sync, and FeedbackDialog", async () => {
  setLocale("zh-CN");
  const env = setupEnv({
    mobile: true,
    fetchImpl: async (url) => {
      const path = new URL(String(url), "http://localhost").pathname;
      if (path.endsWith("/settings/overview")) {
        return Response.json({
          account: { display_name: "Lueyu", email: "lueyu@example.com" },
          workspace: { id: 1, name: "Personal", slug: "personal", is_demo: false },
          counts: { memory: 2 },
        });
      }
      if (path.endsWith("/study/sessions")) return Response.json({ items: [] });
      if (path.endsWith("/devices")) return Response.json({ total_count: 0, online_count: 0, queued_tasks_count: 0, items: [] });
      return Response.json({});
    },
  });
  try {
    const router = createMemoryRouter(
      [{ path: "/", element: h(InterviewShell), children: [{ path: "chat", element: h("div", null, "Chat") }] }],
      { initialEntries: ["/chat"] },
    );
    let view;
    let focused = false;
    await act(async () => {
      view = create(h(AppStateProvider, null, h(InterviewAppearance, null, h(RouterProvider, { router }))), {
        createNodeMock: el => el.props["data-testid"] === "mobile-topbar-more-trigger"
          ? { focus() { focused = true; } } : null,
      });
      await new Promise((r) => setTimeout(r, 20));
    });

    const moreBtn = view.root.findByProps({ "data-testid": "mobile-topbar-more-trigger" });
    await act(async () => {
      moreBtn.props.onClick();
    });
    assert.ok(focused, "Remember the launcher even if the browser does not focus a tapped button");

    assert.equal(view.root.findAllByProps({ "data-testid": "mobile-more-workspace-card" }).length, 0);
    assert.equal(view.root.findAllByProps({ "data-testid": "mobile-quick-switch-demo" }).length, 0);
    assert.ok(view.root.findByProps({ "data-testid": "mobile-more-tts" }));
    assert.ok(view.root.findByProps({ "data-testid": "mobile-more-settings" }));
    const edgeEntry = view.root.findByProps({ "data-testid": "mobile-more-edge" });
    assert.equal(edgeEntry.findAllByProps({ className: "cp-m-more-tag" }).length, 0,
      "The shortcut has no sync receipt. Only show device state in the live status sheet.");
    assert.doesNotMatch(JSON.stringify(view.toJSON()), /云端已同步|Cloud synced/i);
    assert.ok(view.root.findByProps({ "data-testid": "mobile-more-feedback" }));
  } finally {
    env.cleanup();
  }
});
