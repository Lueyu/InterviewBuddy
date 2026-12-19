import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h, useEffect } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, MemoryRouter, Navigate, RouterProvider, useLocation } from "react-router-dom";
import { selectWorkspace } from "../src/api/client.ts";
import { AppStateProvider } from "../src/components/AppState.tsx";
import { getLocale, setLocale } from "../src/i18n.ts";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import CommandPalette from "../src/interview/CommandPalette.tsx";
import InterviewSettings from "../src/interview/InterviewSettings.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import { useConversation } from "../src/interview/chat/useConversation.ts";
import { EdgePairingDrawer } from "../src/interview/layout/EdgeStatusCapsule.tsx";
import { MobileBottomSheet } from "../src/interview/mobile/MobileBottomSheet.tsx";
import { TaskCenterProvider, useTaskCenter } from "../src/interview/tasks/TaskCenterContext.tsx";
import { TaskCenterDrawer } from "../src/interview/tasks/TaskCenterDrawer.tsx";
import {
  ALLOWED_ROUTE_PREFIXES,
  GUARDED_ROUTES,
  LEGACY_REDIRECTS,
  SIDEBAR_NAV_DESTINATIONS,
} from "../src/interview/routes.ts";

const TOKENS_CSS_PATH = new URL("../src/interview/styles/tokens-v4.css", import.meta.url);
const LIBRARY_CSS_PATH = new URL("../src/interview/library/library.css", import.meta.url);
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
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

class FocusableNode {
  constructor(name = "node") {
    this.name = name;
    this.isConnected = true;
  }
  focus() {
    globalThis.document.activeElement = this;
  }
}

function setupBrowserEnv({ mobile = false, fetchImpl } = {}) {
  const prevLocale = getLocale();
  const prevDescriptors = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    HTMLElement: Object.getOwnPropertyDescriptor(globalThis, "HTMLElement"),
  };

  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const viewport = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    location: { origin: "http://localhost:5173", hash: "" },
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    innerWidth: mobile ? 390 : 1440,
    matchMedia: (query) => ({
      media: query,
      matches: query.includes("max-width: 768px") ? mobile : query.includes("min-width: 769px") ? !mobile : false,
      addEventListener() {},
      removeEventListener() {},
    }),
  });

  const doc = {
    title: "",
    activeElement: null,
    documentElement: { dataset: {} },
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
  };

  Object.defineProperty(globalThis, "window", { value: viewport, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "HTMLElement", { value: FocusableNode, configurable: true, writable: true });

  globalThis.fetch =
    fetchImpl ??
    (async (url) => {
      const path = new URL(String(url), "http://localhost").pathname;
      if (path.endsWith("/settings/overview")) {
        return Response.json({
          account: { display_name: "Alice", email: "alice@example.com" },
          workspace: { id: 1, name: "Personal", slug: "personal", is_demo: false },
          counts: { memory: 1 },
        });
      }
      if (path.endsWith("/settings/models")) {
        return Response.json({
          default_model_id: null,
          fast_model_id: null,
          models: [],
          browser_models: [],
          edge_models: [],
          server_models: [],
        });
      }
      if (path.endsWith("/devices")) {
        return Response.json({ total_count: 0, online_count: 0, queued_tasks_count: 0, items: [] });
      }
      if (path.endsWith("/study/sessions") || path.endsWith("/bank")) {
        return Response.json({ items: [] });
      }
      if (path.endsWith("/bank/imports/pending")) {
        return Response.json({ imports: [] });
      }
      if (path.endsWith("/tasks/unified")) {
        return Response.json({ tasks: [], concurrency: { active: 0, limit: 2 } });
      }
      return Response.json({ items: [] });
    });

  return {
    viewport,
    doc,
    localStorage,
    cleanup() {
      setLocale(prevLocale);
      for (const [key, desc] of Object.entries(prevDescriptors)) {
        if (desc) Object.defineProperty(globalThis, key, desc);
        else delete globalThis[key];
      }
    },
  };
}

function parseHexRgb(hex) {
  const clean = hex.trim().replace("#", "");
  return [
    parseInt(clean.slice(0, 2), 16),
    parseInt(clean.slice(2, 4), 16),
    parseInt(clean.slice(4, 6), 16),
  ];
}

function relativeLuminance([r8, g8, b8]) {
  const [r, g, b] = [r8, g8, b8].map((v) => {
    const s = v / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrastRatio(hexA, hexB) {
  const l1 = relativeLuminance(parseHexRgb(hexA));
  const l2 = relativeLuminance(parseHexRgb(hexB));
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

function extractThemeBlock(css, selector) {
  const idx = css.indexOf(`${selector} {`);
  assert.notEqual(idx, -1, `Missing CSS block ${selector}`);
  const start = css.indexOf("{", idx) + 1;
  let depth = 1;
  let i = start;
  while (i < css.length && depth > 0) {
    if (css[i] === "{") depth += 1;
    else if (css[i] === "}") depth -= 1;
    i += 1;
  }
  return css.slice(start, i - 1);
}

function extractCssVar(block, name) {
  const m = block.match(new RegExp(`${name}\\s*:\\s*(#[0-9a-fA-F]{6})`));
  assert.ok(m, `Missing hex value for ${name}`);
  return m[1].toLowerCase();
}

/* -------------------------------------------------------------------------- */
/* 1. IB-31 & B-01: Legacy redirects, Settings devices tab & ?voice=1         */
/* -------------------------------------------------------------------------- */

test("IB-31: legacy compat redirects route cleanly and /settings?tab=devices renders DevicesPanel", async () => {
  setLocale("zh-CN");
  const env = setupBrowserEnv();

  let observedLocation = "";
  function LocationProbe({ label }) {
    const loc = useLocation();
    observedLocation = `${loc.pathname}${loc.search}`;
    return h("div", { "data-testid": "probe" }, `${label}:${observedLocation}`);
  }

  async function mountAt(initialPath) {
    const router = createMemoryRouter(
      [
        { path: "/twin", element: h(LocationProbe, { label: "twin" }) },
        {
          path: "/settings",
          element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
        },
        { path: "/plugins", element: h(LocationProbe, { label: "plugins" }) },
        { path: "/settings/twin", element: h(Navigate, { replace: true, to: "/twin" }) },
        { path: "/settings/devices", element: h(Navigate, { replace: true, to: "/settings?tab=devices" }) },
        { path: "/competency", element: h(Navigate, { replace: true, to: "/twin" }) },
      ],
      { initialEntries: [initialPath] },
    );
    let view;
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await Promise.resolve();
      await Promise.resolve();
    });
    return { router, view };
  }

  try {
    // /settings/twin -> /twin
    const r1 = await mountAt("/settings/twin");
    assert.equal(r1.router.state.location.pathname, "/twin");
    assert.equal(observedLocation, "/twin");
    await act(async () => r1.view.unmount());
    r1.router.dispose();

    // /competency -> /twin
    const r2 = await mountAt("/competency");
    assert.equal(r2.router.state.location.pathname, "/twin");
    await act(async () => r2.view.unmount());
    r2.router.dispose();

    // /settings/devices -> /settings?tab=devices -> renders DevicesPanel + /plugins link
    const r3 = await mountAt("/settings/devices");
    assert.equal(r3.router.state.location.pathname, "/settings");
    assert.equal(r3.router.state.location.search, "?tab=devices");
    assert.ok(r3.view.root.findByProps({ "data-testid": "settings-panel-devices" }));
    assert.ok(r3.view.root.findByProps({ "data-testid": "settings-devices-panel-stack" }));
    const pluginsLink = r3.view.root.findByProps({ "data-testid": "settings-devices-plugins-link" });
    assert.equal(pluginsLink.props.to, "/plugins");
    await act(async () => r3.view.unmount());
    r3.router.dispose();

    // /settings?tab=models&voice=1 & /settings?voice=1 auto-open voice model section
    for (const voiceUrl of ["/settings?tab=models&voice=1", "/settings?voice=1", "/settings?tab=models&focus=voice"]) {
      const rv = await mountAt(voiceUrl);
      assert.ok(rv.view.root.findByProps({ "data-testid": "settings-panel-models" }));
      assert.equal(
        rv.view.root.findByProps({ "data-testid": "toggle-voice-section" }).props["aria-expanded"],
        true,
        `Expected toggle-voice-section aria-expanded=true for ${voiceUrl}`,
      );
      assert.ok(
        rv.view.root.findByProps({ "data-testid": "voice-local-byok-section" }),
        `Expected voice-local-byok-section expanded for ${voiceUrl}`,
      );
      await act(async () => rv.view.unmount());
      rv.router.dispose();
    }
  } finally {
    env.cleanup();
  }
});

/* -------------------------------------------------------------------------- */
/* 2. IB-32: 5-item sidebar, mobile topbar Settings, titles & zero EN CJK     */
/* -------------------------------------------------------------------------- */

test("IB-32: 5-item sidebar, /plugins active match, mobile /twin title != podcasts, permanent Settings btn, document.title & EN zero-CJK", async () => {
  setLocale("zh-CN");
  const env = setupBrowserEnv({ mobile: true });

  const router = createMemoryRouter(
    [
      {
        path: "/",
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewShell))),
        children: [
          { path: "chat", element: h("div", null, "ChatView") },
          { path: "exam", element: h("div", null, "ExamView") },
          { path: "twin", element: h("div", null, "TwinView") },
          { path: "library", element: h("div", null, "LibraryView") },
          { path: "plugins", element: h("div", null, "PluginsView") },
          { path: "settings", element: h("div", null, "SettingsView") },
        ],
      },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await Promise.resolve();
    });

    // Desktop sidebar has strictly 5 approved W1/W3 items
    const railLinks = view.root.findByProps({ className: "ia-nav" }).findAllByType("a");
    assert.equal(railLinks.length, 5);
    assert.deepEqual(
      railLinks.map((a) => a.props["data-testid"]),
      ["hub-nav-chat", "hub-nav-exam", "hub-nav-twin", "hub-nav-library", "hub-nav-settings"],
    );
    assert.deepEqual(
      railLinks.map((a) => a.props["aria-label"]),
      ["伴学对话", "严肃测评", "备战档案", "题库与资料", "设置与设备"],
    );

    // Skip-to-main link is first anchor inside .ia-shell pointing to #ia-main-content
    const skipLink = view.root.findByProps({ "data-testid": "skip-to-main-link" });
    assert.equal(skipLink.props.href, "#ia-main-content");
    const mainEl = view.root.findByProps({ id: "ia-main-content" });
    assert.equal(mainEl.props.tabIndex, -1);

    // Permanent mobile Settings button in topbar
    const mobileSettingsBtn = view.root.findByProps({ "data-testid": "mobile-topbar-settings-btn" });
    assert.equal(mobileSettingsBtn.props.to, "/settings");
    assert.equal(mobileSettingsBtn.props["aria-label"], "设置");

    // Mobile bottom bar has 4 items, /twin -> 备战档案 (never podcasts!)
    const mobileNavLinks = view.root.findByProps({ "data-testid": "mobile-tab-bar" }).findAllByType("a");
    assert.equal(mobileNavLinks.length, 4);
    assert.deepEqual(
      mobileNavLinks.map((a) => a.props["data-testid"]),
      ["mobile-hub-nav-chat", "mobile-hub-nav-exam", "mobile-hub-nav-twin", "mobile-hub-nav-library"],
    );

    assert.equal(env.doc.title, "伴学对话 · InterviewBuddy");

    // Navigate to /twin -> accurate title, NOT podcasts
    await act(async () => {
      await router.navigate("/twin");
    });
    assert.equal(env.doc.title, "备战档案 · InterviewBuddy");
    const topbarTitleTwin = textContent(view.root.findByProps({ className: "ia-location" }));
    assert.ok(topbarTitleTwin.includes("备战档案"));
    assert.equal(/播客|Podcast/i.test(topbarTitleTwin), false);

    // Navigate to /plugins -> highlights Settings & Devices (index 4) and sets accurate title
    await act(async () => {
      await router.navigate("/plugins");
    });
    assert.equal(env.doc.title, "插件与本地设备 · InterviewBuddy");
    const navAfterPlugins = view.root.findByProps({ className: "ia-nav" }).findAllByType("a");
    assert.equal(navAfterPlugins[4].props.className, "active");

    // Switch to English -> verify titles, mobile settings aria-label, and zero leaked CJK
    await act(async () => {
      setLocale("en");
      await router.navigate("/twin");
    });
    assert.equal(env.doc.title, "Prep Dossier · InterviewBuddy");
    assert.equal(textContent(view.root.findByProps({ className: "ia-location" })).trim(), "Dossier");
    await act(async () => { await router.navigate("/settings"); });
    assert.equal(env.doc.title, "Settings & Devices · InterviewBuddy");
    assert.equal(textContent(view.root.findByProps({ className: "ia-location" })).trim(), "Settings");
    await act(async () => { await router.navigate("/twin"); });
    assert.equal(
      view.root.findByProps({ "data-testid": "mobile-topbar-settings-btn" }).props["aria-label"],
      "Settings",
    );
    const renderedEnText = textContent(view.toJSON());
    assert.equal(
      /[\u4e00-\u9fff]/.test(renderedEnText),
      false,
      `English InterviewShell leaked CJK text: ${renderedEnText}`,
    );
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

/* -------------------------------------------------------------------------- */
/* 3. IB-33 & B-04: Focus Trap / Restore across overlays & CommandPalette     */
/* -------------------------------------------------------------------------- */

test("IB-33: MobileBottomSheet, EdgePairingDrawer & TaskCenterDrawer trap Tab/Shift+Tab and restore focus on Escape", async () => {
  setLocale("en");
  const env = setupBrowserEnv({ mobile: false });

  try {
    // (a) MobileBottomSheet focus trap & restore
    const opener1 = new FocusableNode("opener-sheet");
    const sheetClose = new FocusableNode("sheet-close");
    const sheetAction = new FocusableNode("sheet-action");
    const sheetNode = Object.assign(new FocusableNode("sheet-panel"), {
      querySelectorAll: () => [sheetClose, sheetAction],
      contains: (n) => n === sheetClose || n === sheetAction,
    });
    env.doc.activeElement = opener1;

    let sheetOpen = true;
    const renderSheet = () =>
      h(
        MobileBottomSheet,
        {
          open: sheetOpen,
          onClose: () => {
            sheetOpen = false;
          },
          title: "Quick Tools",
          testId: "test-sheet",
        },
        h("button", { type: "button", className: "sheet-action" }, "Action"),
      );

    let sheetView;
    await act(async () => {
      sheetView = create(renderSheet(), {
        createNodeMock: (el) => {
          if (el.props?.["data-testid"] === "test-sheet") return sheetNode;
          if (el.props?.className === "cp-m-sheet-close") return sheetClose;
          if (el.props?.className === "sheet-action") return sheetAction;
          return null;
        },
      });
    });
    assert.equal(env.doc.activeElement, sheetClose, "MobileBottomSheet must focus close button on open");
    // Default English close label must NOT be hardcoded Chinese
    assert.equal(
      sheetView.root.findByProps({ className: "cp-m-sheet-close" }).props["aria-label"],
      "Close panel",
    );

    const shiftTabSheet = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab", shiftKey: true });
    await act(async () => env.viewport.dispatchEvent(shiftTabSheet));
    assert.equal(shiftTabSheet.defaultPrevented, true);
    assert.equal(env.doc.activeElement, sheetAction, "Shift+Tab from first wraps to last");

    const tabSheet = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab" });
    await act(async () => env.viewport.dispatchEvent(tabSheet));
    assert.equal(tabSheet.defaultPrevented, true);
    assert.equal(env.doc.activeElement, sheetClose, "Tab from last wraps to first");

    const escSheet = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
    await act(async () => {
      env.viewport.dispatchEvent(escSheet);
    });
    assert.equal(sheetOpen, false);
    await act(async () => {
      sheetView.update(renderSheet());
    });
    assert.equal(env.doc.activeElement, opener1, "MobileBottomSheet close must restore focus");
    await act(async () => sheetView.unmount());

    // (b) EdgePairingDrawer (desktop) focus trap & restore
    const opener2 = new FocusableNode("opener-edge");
    const edgeClose = new FocusableNode("edge-close");
    const edgeLast = new FocusableNode("edge-last");
    const edgePanel = Object.assign(new FocusableNode("edge-panel"), {
      querySelectorAll: () => [edgeClose, edgeLast],
      contains: (n) => n === edgeClose || n === edgeLast,
    });
    env.doc.activeElement = opener2;

    let edgeOpen = true;
    const edgeRouter = createMemoryRouter([{ path: "/", element: h("div") }], { initialEntries: ["/"] });
    const renderEdge = () =>
      h(RouterProvider, {
        router: createMemoryRouter(
          [
            {
              path: "/",
              element: h(EdgePairingDrawer, {
                open: edgeOpen,
                onClose: () => {
                  edgeOpen = false;
                },
                devices: [],
              }),
            },
          ],
          { initialEntries: ["/"] },
        ),
      });
    edgeRouter.dispose();

    let edgeView;
    const persistentRouter = createMemoryRouter(
      [
        {
          path: "/",
          element: h("div", null, "root"),
        },
      ],
      { initialEntries: ["/"] },
    );
    function EdgeHarness({ open, onClose }) {
      return h(EdgePairingDrawer, { open, onClose, devices: [] });
    }
    const edgeHostRouter = createMemoryRouter(
      [
        {
          path: "/",
          element: h(EdgeHarness, {
            open: true,
            onClose: () => {
              edgeOpen = false;
            },
          }),
        },
      ],
      { initialEntries: ["/"] },
    );
    persistentRouter.dispose();

    // Render EdgePairingDrawer inside a minimal MemoryRouter via re-updatable wrapper
    let setEdgeOpenRef;
    const { useState } = await import("react");
    function EdgeStateWrapper() {
      const [open, setOpen] = useState(true);
      setEdgeOpenRef = setOpen;
      return h(EdgePairingDrawer, {
        open,
        onClose: () => setOpen(false),
        devices: [],
      });
    }
    edgeHostRouter.dispose();
    const edgeMemRouter = createMemoryRouter([{ path: "/", element: h(EdgeStateWrapper) }], {
      initialEntries: ["/"],
    });
    await act(async () => {
      edgeView = create(h(RouterProvider, { router: edgeMemRouter }), {
        createNodeMock: (el) => {
          if (el.props?.["data-testid"] === "edge-pairing-drawer") return edgePanel;
          if (el.props?.["data-testid"] === "edge-pairing-drawer-close") return edgeClose;
          return null;
        },
      });
    });
    assert.equal(env.doc.activeElement, edgeClose, "EdgePairingDrawer must focus close button on open");
    const edgeTextEn = textContent(edgeView.toJSON());
    assert.equal(/[\u4e00-\u9fff]/.test(edgeTextEn), false, "EdgePairingDrawer EN must have zero CJK leaks");

    const shiftTabEdge = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab", shiftKey: true });
    await act(async () => env.viewport.dispatchEvent(shiftTabEdge));
    assert.equal(env.doc.activeElement, edgeLast);

    const tabEdge = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab" });
    await act(async () => env.viewport.dispatchEvent(tabEdge));
    assert.equal(env.doc.activeElement, edgeClose);

    const escEdge = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
    await act(async () => env.viewport.dispatchEvent(escEdge));
    assert.equal(edgeView.root.findAllByProps({ "data-testid": "edge-pairing-drawer" }).length, 0);
    assert.equal(env.doc.activeElement, opener2, "EdgePairingDrawer close must restore focus to opener");
    void setEdgeOpenRef;
    await act(async () => edgeView.unmount());
    edgeMemRouter.dispose();

    // (c) TaskCenterDrawer focus trap & restore
    const opener3 = new FocusableNode("topbar-tc-btn");
    const tcClose = new FocusableNode("tc-close");
    const tcLast = new FocusableNode("tc-last");
    const tcPanel = Object.assign(new FocusableNode("tc-panel"), {
      querySelectorAll: () => [tcClose, tcLast],
      contains: (n) => n === tcClose || n === tcLast,
    });
    env.doc.activeElement = opener3;

    let openDrawerFn;
    function TcHarness() {
      const { openDrawer } = useTaskCenter();
      openDrawerFn = openDrawer;
      return h(TaskCenterDrawer);
    }
    const tcRouter = createMemoryRouter(
      [{ path: "/", element: h(TaskCenterProvider, null, h(TcHarness)) }],
      { initialEntries: ["/"] },
    );
    let tcView;
    await act(async () => {
      tcView = create(h(RouterProvider, { router: tcRouter }), {
        createNodeMock: (el) => {
          if (el.props?.["data-testid"] === "task-center-drawer") return tcPanel;
          if (el.props?.["aria-label"] === "Close task center") return tcClose;
          return null;
        },
      });
    });

    await act(async () => {
      openDrawerFn("all");
      await Promise.resolve();
    });
    assert.equal(env.doc.activeElement, tcClose, "TaskCenterDrawer must focus close button on open");
    const tcTextEn = textContent(tcView.toJSON());
    assert.equal(/[\u4e00-\u9fff]/.test(tcTextEn), false, "TaskCenterDrawer EN must have zero CJK leaks");

    const shiftTabTc = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab", shiftKey: true });
    await act(async () => env.viewport.dispatchEvent(shiftTabTc));
    assert.equal(env.doc.activeElement, tcLast);

    const tabTc = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab" });
    await act(async () => env.viewport.dispatchEvent(tabTc));
    assert.equal(env.doc.activeElement, tcClose);

    const escTc = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
    await act(async () => env.viewport.dispatchEvent(escTc));
    assert.equal(tcView.root.findAllByProps({ "data-testid": "task-center-drawer" }).length, 0);
    assert.equal(env.doc.activeElement, opener3, "TaskCenterDrawer close must restore focus to topbar trigger");
    await act(async () => tcView.unmount());
    tcRouter.dispose();
  } finally {
    env.cleanup();
  }
});

test("task list cancels superseded reads, workspace switches and sign-out without restoring stale data", async () => {
  const pending = [];
  const env = setupBrowserEnv({
    fetchImpl: (url, init) => {
      assert.match(String(url), /\/tasks\?limit=40$/);
      return new Promise((resolve) => pending.push({ signal: init.signal, resolve }));
    },
  });
  let center;
  let view;
  function Probe() {
    center = useTaskCenter();
    return null;
  }
  const tree = () => h(MemoryRouter, null, h(TaskCenterProvider, null, h(Probe)));
  try {
    await act(async () => { view = create(tree()); });
    assert.equal(pending[0].signal?.aborted, false);
    await act(async () => { void center.refresh(); });
    assert.equal(pending[0].signal.aborted, true);
    assert.equal(pending[1].signal.aborted, false);
    selectWorkspace("other-workspace");
    await act(async () => { view.update(tree()); });
    assert.equal(pending[1].signal.aborted, true);
    assert.equal(pending[2].signal.aborted, false);
    await act(async () => {
      pending[1].resolve(Response.json({ tasks: [{ id: "previous" }] }));
      pending[0].resolve(Response.json({ tasks: [{ id: "superseded" }] }));
    });
    assert.deepEqual(center.tasks, []);
    assert.equal(center.loading, true);
    await act(async () => view.unmount());
    assert.equal(pending[2].signal.aborted, true);
    await center.refresh();
    assert.equal(pending.length, 3);
  } finally {
    await act(async () => {
      view?.unmount();
      for (const call of pending) call.resolve(Response.json({ tasks: [] }));
    });
    env.cleanup();
  }
});

test("B-04: CommandPalette empty results + Enter is a strict no-op, ArrowDown/Up navigates, Escape restores focus", async () => {
  setLocale("en");
  const env = setupBrowserEnv({
    fetchImpl: async (url) => {
      const parsed = new URL(String(url), "http://localhost");
      const q = (parsed.searchParams.get("q") ?? "").trim().toLowerCase();
      if (parsed.pathname.endsWith("/study/sessions")) {
        const items = [{ id: 101, title: "System Design Review" }].filter((s) =>
          !q || s.title.toLowerCase().includes(q),
        );
        return Response.json({ items });
      }
      if (parsed.pathname.endsWith("/bank")) {
        return Response.json({ items: [] });
      }
      if (parsed.pathname.endsWith("/bank/imports/pending")) {
        return Response.json({ imports: [] });
      }
      return Response.json({ items: [] });
    },
  });

  const opener = new FocusableNode("cmdk-opener");
  const inputNode = new FocusableNode("cmdk-input");
  const closeNode = new FocusableNode("cmdk-close");
  const dialogNode = Object.assign(new FocusableNode("cmdk-dialog"), {
    querySelectorAll: () => [inputNode, closeNode],
    contains: (n) => n === inputNode || n === closeNode,
  });
  env.doc.activeElement = opener;

  let closeCount = 0;
  const { useState } = await import("react");
  function PaletteHost() {
    const [open, setOpen] = useState(true);
    return h(CommandPalette, {
      open,
      onClose: () => {
        closeCount += 1;
        setOpen(false);
      },
      onOpenMemory: () => {},
      onToggleTheme: () => {},
      dark: false,
    });
  }

  const router = createMemoryRouter(
    [
      { path: "/chat", element: h(PaletteHost) },
      { path: "/chat/:sessionId", element: h("div", null, "session") },
      { path: "/exam", element: h("div", null, "exam") },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }), {
        createNodeMock: (el) => {
          if (el.props?.className === "cp-cmdk-dialog") return dialogNode;
          if (el.props?.className === "cp-cmdk-input") return inputNode;
          if (el.props?.className === "cp-cmdk-close") return closeNode;
          return null;
        },
      });
      await Promise.resolve();
      await Promise.resolve();
    });

    // Zero CJK leaks in English CommandPalette
    const enPaletteText = textContent(view.toJSON());
    assert.equal(/[\u4e00-\u9fff]/.test(enPaletteText), false, `EN CommandPalette leaked CJK: ${enPaletteText}`);

    // ArrowDown / ArrowUp moves active descendant
    const combobox = () => view.root.findByProps({ role: "combobox" });
    const initialActive = combobox().props["aria-activedescendant"];
    await act(async () => {
      combobox().props.onKeyDown({ key: "ArrowDown", nativeEvent: {}, preventDefault() {} });
    });
    const afterDown = combobox().props["aria-activedescendant"];
    assert.notEqual(afterDown, initialActive, "ArrowDown must advance selection");
    await act(async () => {
      combobox().props.onKeyDown({ key: "ArrowUp", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(combobox().props["aria-activedescendant"], initialActive, "ArrowUp must return to previous item");

    // Type query matching ZERO commands or remote items -> pressing Enter does NOTHING (even immediately!)
    await act(async () => {
      combobox().props.onChange({ target: { value: "zzzz_nonexistent_command_999" } });
    });
    assert.equal(view.root.findAllByProps({ role: "option" }).length, 0);
    await act(async () => {
      combobox().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
      await Promise.resolve();
      await Promise.resolve();
    });
    assert.equal(closeCount, 0, "Enter on empty search results must NOT close or execute");
    assert.equal(router.state.location.pathname, "/chat", "Enter on empty search results must NOT navigate");

    // After fetch finishes with empty results, pressing Enter still does NOTHING
    assert.ok(view.root.findByProps({ className: "cp-cmdk-empty" }));
    await act(async () => {
      combobox().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(closeCount, 0);
    assert.equal(router.state.location.pathname, "/chat");

    // Escape closes and restores focus to opener
    const esc = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
    await act(async () => env.viewport.dispatchEvent(esc));
    assert.equal(closeCount, 1);
    assert.equal(env.doc.activeElement, opener);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

/* -------------------------------------------------------------------------- */
/* 4. IB-34: Control Border Contrast >= 3:1 (Light & Dark) + CSS checks       */
/* -------------------------------------------------------------------------- */

test("library back link keeps its full touch target above the following heading", async () => {
  const css = await readFile(LIBRARY_CSS_PATH, "utf8");
  const touch = extractThemeBlock(css, "@media (pointer: coarse), (max-width: 768px)");
  const back = extractThemeBlock(touch, ".interview-app .ial-page .ial-back");
  assert.match(back, /position:\s*relative\s*;/);
  assert.match(touch, /:is\(\.ial-back,[^{]+\{[^}]*min-height:\s*44px\s*;/);
});

test("IB-34: tokens-v4.css --cp-border-control meets >= 3.0 WCAG contrast in Light & Dark and library search input has focus ring", async () => {
  const [tokensCss, libraryCss, interviewCss] = await Promise.all([
    readFile(TOKENS_CSS_PATH, "utf8"),
    readFile(LIBRARY_CSS_PATH, "utf8"),
    readFile(INTERVIEW_CSS_PATH, "utf8"),
  ]);

  const lightBlock = extractThemeBlock(tokensCss, ".interview-app");
  const darkBlock = extractThemeBlock(tokensCss, '.interview-app[data-interview-theme="dark"]');

  const lightBorder = extractCssVar(lightBlock, "--cp-border-control");
  const lightElevated = extractCssVar(lightBlock, "--cp-bg-elevated");
  const lightCanvas = extractCssVar(lightBlock, "--cp-bg-canvas");

  const darkBorder = extractCssVar(darkBlock, "--cp-border-control");
  const darkElevated = extractCssVar(darkBlock, "--cp-bg-elevated");
  const darkSurface = extractCssVar(darkBlock, "--cp-bg-surface");

  assert.equal(lightBorder, "#8b816f");
  assert.equal(darkBorder, "#7a7265");

  const lightVsElevated = contrastRatio(lightBorder, lightElevated);
  const lightVsCanvas = contrastRatio(lightBorder, lightCanvas);
  const darkVsElevated = contrastRatio(darkBorder, darkElevated);
  const darkVsSurface = contrastRatio(darkBorder, darkSurface);

  assert.ok(lightVsElevated >= 3.0, `Light border vs elevated ${lightVsElevated.toFixed(2)} < 3.0`);
  assert.ok(lightVsCanvas >= 3.0, `Light border vs canvas ${lightVsCanvas.toFixed(2)} < 3.0`);
  assert.ok(darkVsElevated >= 3.0, `Dark border vs elevated ${darkVsElevated.toFixed(2)} < 3.0`);
  assert.ok(darkVsSurface >= 3.0, `Dark border vs surface ${darkVsSurface.toFixed(2)} < 3.0`);

  assert.match(libraryCss, /\.cp-kb-search-input[\s\S]*border:\s*1px\s+solid\s+var\(--cp-border-control\)/);
  assert.match(libraryCss, /\.cp-kb-search-input:focus-visible[\s\S]*var\(--cp-focus-ring\)/);
  assert.match(interviewCss, /\.ia-skip-link:focus-visible/);
  assert.match(interviewCss, /\.cp-m-topbar-settings-btn/);
});

/* -------------------------------------------------------------------------- */
/* 5. IB-37: Honest SSE reconciliation & disconnected-only bounded backoff    */
/* -------------------------------------------------------------------------- */

function makeSseFrame(payload) {
  return `data: ${JSON.stringify(payload)}\n\n`;
}

function makeSessionPayload(id, status, content = "reply") {
  return {
    id,
    title: `Session ${id}`,
    context: {},
    messages: [
      { id: 10, role: "user", status: "completed", content: "hi", attempt: 1 },
      { id: 11, role: "assistant", status, content, attempt: 1 },
    ],
  };
}

test("IB-37: useConversation reconciles ONCE after clean SSE terminal event with ZERO extra 2s polls", async () => {
  const scheduled = [];
  const cleared = [];
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  let nextTimerId = 1;

  globalThis.setTimeout = (fn, ms) => {
    const id = nextTimerId++;
    scheduled.push({ id, fn, ms });
    return id;
  };
  globalThis.clearTimeout = (id) => {
    cleared.push(id);
  };

  let sessionGetCount = 0;
  const encoder = new TextEncoder();
  const env = setupBrowserEnv({
    fetchImpl: async (url) => {
      const path = new URL(String(url), "http://localhost").pathname;
      if (path.endsWith("/study/sessions/1/messages/11/stream")) {
        return new Response(
          new ReadableStream({
            start(controller) {
              controller.enqueue(
                encoder.encode(
                  makeSseFrame({ id: 11, status: "generating", content: "part1", attempt: 1, error: null }) +
                    makeSseFrame({ id: 11, status: "completed", content: "final answer", attempt: 1, error: null }),
                ),
              );
              controller.close();
            },
          }),
        );
      }
      if (path.endsWith("/study/sessions/1")) {
        sessionGetCount += 1;
        // 1st GET: generating -> triggers stream; 2nd GET (post-terminal reconciliation): completed
        const status = sessionGetCount === 1 ? "generating" : "completed";
        return Response.json(makeSessionPayload(1, status, "final answer"));
      }
      return Response.json({});
    },
  });

  let latest;
  function Probe({ sid }) {
    latest = useConversation(sid);
    return h("div", null, latest.messages.length);
  }

  let view;
  try {
    await act(async () => {
      view = create(h(Probe, { sid: 1 }));
      for (let i = 0; i < 8; i += 1) await Promise.resolve();
    });

    assert.equal(sessionGetCount, 2, "Expected initial GET + exactly ONE post-terminal reconciliation refresh");
    assert.equal(scheduled.length, 0, "Clean SSE completion must NEVER schedule a 2s polling timer");
    assert.equal(latest.messages[1].status, "completed");
  } finally {
    if (view) await act(async () => view.unmount());
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
    env.cleanup();
  }
});

test("route manifest keeps sidebar destinations allowed and isolates guarded developer routes", () => {
  for (const dest of SIDEBAR_NAV_DESTINATIONS) {
    assert.ok(
      ALLOWED_ROUTE_PREFIXES.some((prefix) => dest.to === prefix || dest.to.startsWith(`${prefix}/`)),
      `Sidebar destination ${dest.to} must match ALLOWED_ROUTE_PREFIXES`,
    );
    assert.equal(
      GUARDED_ROUTES.includes(dest.to),
      false,
      `Guarded route ${dest.to} must never appear in standard sidebar destinations`,
    );
  }
  for (const target of Object.values(LEGACY_REDIRECTS)) {
    const cleanTarget = target.split("?")[0];
    assert.ok(
      ALLOWED_ROUTE_PREFIXES.some((prefix) => cleanTarget === prefix || cleanTarget.startsWith(`${prefix}/`)),
      `Legacy redirect target ${target} must resolve to an allowed route prefix`,
    );
  }
});

test("IB-37: useConversation uses bounded exponential backoff ONLY when stream disconnects while still generating, and stops on completion or unmount", async () => {
  const scheduled = [];
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  let nextTimerId = 1;
  const activeTimers = new Map();

  globalThis.setTimeout = (fn, ms) => {
    const id = nextTimerId++;
    scheduled.push({ id, ms });
    activeTimers.set(id, fn);
    return id;
  };
  globalThis.clearTimeout = (id) => {
    activeTimers.delete(id);
  };

  let sessionGetCount = 0;
  let serverStatus = "generating";
  const encoder = new TextEncoder();
  const env = setupBrowserEnv({
    fetchImpl: async (url) => {
      const path = new URL(String(url), "http://localhost").pathname;
      if (path.endsWith("/study/sessions/2/messages/11/stream")) {
        // Unexpected EOF without terminal event
        return new Response(
          new ReadableStream({
            start(controller) {
              controller.enqueue(
                encoder.encode(
                  makeSseFrame({ id: 11, status: "generating", content: "partial", attempt: 1, error: null }),
                ),
              );
              controller.close();
            },
          }),
        );
      }
      if (path.endsWith("/study/sessions/2")) {
        sessionGetCount += 1;
        return Response.json(makeSessionPayload(2, serverStatus, "partial"));
      }
      if (path.endsWith("/study/sessions/3")) {
        return Response.json(makeSessionPayload(3, "completed", "other session"));
      }
      return Response.json({});
    },
  });

  function Probe({ sid }) {
    const conv = useConversation(sid);
    useEffect(() => {}, [conv.session]);
    return h("div", null, sid);
  }

  let view;
  try {
    await act(async () => {
      view = create(h(Probe, { sid: 2 }));
      for (let i = 0; i < 8; i += 1) await Promise.resolve();
    });

    // Disconnect triggered immediate reconciliation + scheduled 2000ms backoff
    assert.deepEqual(scheduled.map((t) => t.ms), [2000]);

    // Fire 2000ms -> schedules 4000ms
    await act(async () => {
      const fn = activeTimers.get(scheduled[0].id);
      activeTimers.delete(scheduled[0].id);
      fn();
      for (let i = 0; i < 6; i += 1) await Promise.resolve();
    });
    assert.deepEqual(scheduled.map((t) => t.ms), [2000, 4000]);

    // Fire 4000ms -> schedules 8000ms
    await act(async () => {
      const fn = activeTimers.get(scheduled[1].id);
      activeTimers.delete(scheduled[1].id);
      fn();
      for (let i = 0; i < 6; i += 1) await Promise.resolve();
    });
    assert.deepEqual(scheduled.map((t) => t.ms), [2000, 4000, 8000]);

    // Fire 8000ms -> schedules capped 10000ms
    await act(async () => {
      const fn = activeTimers.get(scheduled[2].id);
      activeTimers.delete(scheduled[2].id);
      fn();
      for (let i = 0; i < 6; i += 1) await Promise.resolve();
    });
    assert.deepEqual(scheduled.map((t) => t.ms), [2000, 4000, 8000, 10000]);

    // Fire 10000ms -> still capped at 10000ms
    await act(async () => {
      const fn = activeTimers.get(scheduled[3].id);
      activeTimers.delete(scheduled[3].id);
      fn();
      for (let i = 0; i < 6; i += 1) await Promise.resolve();
    });
    assert.deepEqual(scheduled.map((t) => t.ms), [2000, 4000, 8000, 10000, 10000]);

    // Server transitions to completed -> firing pending timer reconciles and schedules ZERO new timers
    serverStatus = "completed";
    await act(async () => {
      const fn = activeTimers.get(scheduled[4].id);
      activeTimers.delete(scheduled[4].id);
      fn();
      for (let i = 0; i < 6; i += 1) await Promise.resolve();
    });
    assert.equal(scheduled.length, 5, "No further backoff timers once message leaves generating status");
    assert.equal(activeTimers.size, 0);

    // Switch session while generating -> pending timers cleared immediately on cleanup
    serverStatus = "generating";
    await act(async () => {
      view.update(h(Probe, { sid: 3 }));
      for (let i = 0; i < 6; i += 1) await Promise.resolve();
    });
    assert.equal(activeTimers.size, 0, "Session switch must clear all timers and emit zero polls");
    assert.ok(sessionGetCount >= 6);
  } finally {
    if (view) await act(async () => view.unmount());
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
    env.cleanup();
  }
});

test("route manifest keeps sidebar destinations allowed and isolates guarded developer routes", () => {
  for (const dest of SIDEBAR_NAV_DESTINATIONS) {
    assert.ok(
      ALLOWED_ROUTE_PREFIXES.some((prefix) => dest.to === prefix || dest.to.startsWith(`${prefix}/`)),
      `Sidebar destination ${dest.to} must match ALLOWED_ROUTE_PREFIXES`,
    );
    assert.equal(
      GUARDED_ROUTES.includes(dest.to),
      false,
      `Guarded route ${dest.to} must never appear in standard sidebar destinations`,
    );
  }
  for (const target of Object.values(LEGACY_REDIRECTS)) {
    const cleanTarget = target.split("?")[0];
    assert.ok(
      ALLOWED_ROUTE_PREFIXES.some((prefix) => cleanTarget === prefix || cleanTarget.startsWith(`${prefix}/`)),
      `Legacy redirect target ${target} must resolve to an allowed route prefix`,
    );
  }
});
