import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { api } from "../src/api/client.ts";
import { knowledgeApi } from "../src/api/knowledge.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import KnowledgeBaseWorkspace from "../src/interview/library/KnowledgeBaseWorkspace.tsx";
import { Materials } from "../src/interview/library/MaterialsHub.tsx";

const KNOWLEDGE_CSS = new URL("../src/interview/library/knowledge.css", import.meta.url);

function setupDom(t) {
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevRo = Object.getOwnPropertyDescriptor(globalThis, "ResizeObserver");
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");

  globalThis.fetch = async () =>
    new Response(JSON.stringify({ items: [] }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });

  const win = Object.assign(new EventTarget(), {
    innerWidth: 360,
    innerHeight: 680,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    matchMedia: (q) => ({
      matches: q.includes("max-width: 768px") || q.includes("pointer: coarse"),
      media: q,
      addEventListener() {},
      removeEventListener() {},
    }),
  });

  const doc = {
    documentElement: { dataset: {} },
    querySelector: () => null,
    addEventListener() {},
    removeEventListener() {},
  };

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "ResizeObserver", {
    value: class FakeResizeObserver {
      observe() {}
      disconnect() {}
    },
    configurable: true,
    writable: true,
  });

  t.after(() => {
    if (prevWin) Object.defineProperty(globalThis, "window", prevWin);
    if (prevDoc) Object.defineProperty(globalThis, "document", prevDoc);
    if (prevRo) Object.defineProperty(globalThis, "ResizeObserver", prevRo);
    if (prevFetch) Object.defineProperty(globalThis, "fetch", prevFetch);
  });
}

function classList(node) {
  return typeof node?.props?.className === "string"
    ? node.props.className.split(/\s+/).filter(Boolean)
    : [];
}

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (typeof node === "object" && "children" in node) return textOf(node.children);
  return "";
}

test("KnowledgeBaseWorkspace wraps mobile size limit in non-breaking span", async (t) => {
  setupDom(t);
  t.mock.method(knowledgeApi, "listDocuments", async () => ({ items: [] }));

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/library/materials?tab=docs"], future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        h(WorkspaceSessionProviderForTest, { isOwner: false, isDeveloper: false, accountTier: "standard" }, h(KnowledgeBaseWorkspace)),
      ),
    );
    await new Promise((r) => setTimeout(r, 20));
  });

  try {
    const mobileSub = view.root.find((n) => n.type === "p" && classList(n).includes("cp-kb-dropzone-mobile-sub"));
    const limitSpan = mobileSub.find((n) => n.type === "span" && classList(n).includes("cp-kb-dropzone-limit"));
    assert.equal(textOf(limitSpan.toJSON ? limitSpan.toJSON() : limitSpan.props.children), "（≤50\u00a0MB）");
    assert.equal(mobileSub.findAllByType("wbr").length, 1);
  } finally {
    await act(async () => view.unmount());
  }
});

test("MaterialsHub toggles horizontal scroll-fade classes on sub-tabs based on overflow and scroll position", async (t) => {
  setupDom(t);
  t.mock.method(api, "get", async () => ({ items: [] }));
  t.mock.method(knowledgeApi, "listDocuments", async () => ({ items: [] }));

  const tabNodeMock = {
    scrollWidth: 420,
    clientWidth: 340,
    scrollLeft: 0,
  };

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/library/materials?tab=docs"], future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        h(WorkspaceSessionProviderForTest, { isOwner: false, isDeveloper: false, accountTier: "standard" }, h(Materials, { initialTab: "docs" })),
      ),
      {
        createNodeMock(el) {
          if (el.type === "div" && typeof el.props.className === "string" && el.props.className.includes("cp-materials-tabs")) {
            return tabNodeMock;
          }
          return null;
        },
      },
    );
    await new Promise((r) => setTimeout(r, 20));
  });

  try {
    const getTabs = () =>
      view.root.find((n) => n.type === "div" && classList(n).includes("cp-materials-tabs"));

    assert.ok(classList(getTabs()).includes("has-scroll-right"), "Overflowing right edge must show right fade");
    assert.ok(!classList(getTabs()).includes("has-scroll-left"), "scrollLeft=0 must not show left fade");

    // Scroll to middle
    tabNodeMock.scrollLeft = 40;
    await act(async () => {
      getTabs().props.onScroll();
    });
    assert.ok(classList(getTabs()).includes("has-scroll-left"));
    assert.ok(classList(getTabs()).includes("has-scroll-right"));

    // Scroll to right end
    tabNodeMock.scrollLeft = 80;
    await act(async () => {
      getTabs().props.onScroll();
    });
    assert.ok(classList(getTabs()).includes("has-scroll-left"));
    assert.ok(!classList(getTabs()).includes("has-scroll-right"), "At scroll end right fade must turn off");

    // Non-overflowing (desktop / wider mobile)
    tabNodeMock.scrollWidth = 340;
    tabNodeMock.scrollLeft = 0;
    await act(async () => {
      window.dispatchEvent(new Event("resize"));
    });
    assert.ok(!classList(getTabs()).includes("has-scroll-left"));
    assert.ok(!classList(getTabs()).includes("has-scroll-right"));
  } finally {
    await act(async () => view.unmount());
  }
});

test("knowledge.css enforces de-boxed kb panel, non-breaking size limit, and mask-image scroll fade on sub-tabs", async () => {
  const css = await readFile(KNOWLEDGE_CSS, "utf8");

  assert.match(
    css,
    /\.interview-app\s+\.ial-page\s+\.ial-panel\.cp-kb-panel\s*\{[^}]*padding:\s*0;[^}]*border:\s*0;[^}]*border-radius:\s*0;[^}]*background:\s*transparent;[^}]*box-shadow:\s*none;/,
  );
  assert.match(css, /\.cp-kb-dropzone-limit\s*\{\s*white-space:\s*nowrap;/);
  assert.match(
    css,
    /\.cp-subhub-head-left\s*>\s*\.cp-materials-tabs\.has-scroll-right\s*\{[^}]*-webkit-mask-image:\s*linear-gradient\([^}]*mask-image:\s*linear-gradient\(/,
  );
  assert.match(
    css,
    /\.cp-subhub-head-left\s*>\s*\.cp-materials-tabs\.has-scroll-left\s*\{[^}]*-webkit-mask-image:\s*linear-gradient\([^}]*mask-image:\s*linear-gradient\(/,
  );
  assert.match(
    css,
    /\.cp-subhub-head-left\s*>\s*\.cp-materials-tabs\.has-scroll-left\.has-scroll-right\s*\{[^}]*-webkit-mask-image:\s*linear-gradient\([^}]*mask-image:\s*linear-gradient\(/,
  );
});
