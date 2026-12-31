import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { api } from "../src/api/client.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import InterviewNotes from "../src/interview/library/InterviewNotes.tsx";
import { TaskCenterProvider } from "../src/interview/tasks/TaskCenterContext.tsx";

const BENTO_CSS = new URL("../src/interview/library/library-v3-bento.css", import.meta.url);

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ").replace(/\s+/g, " ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function hasClass(node, className) {
  return typeof node?.props?.className === "string" && node.props.className.split(/\s+/).includes(className);
}

function installViewport(t, { mobile }) {
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  const docEl = { dataset: {} };
  const doc = Object.assign(new EventTarget(), {
    documentElement: docEl,
    activeElement: null,
    visibilityState: "visible",
    querySelector: () => null,
    addEventListener: EventTarget.prototype.addEventListener,
    removeEventListener: EventTarget.prototype.removeEventListener,
  });
  const win = Object.assign(new EventTarget(), {
    innerWidth: mobile ? 360 : 1440,
    innerHeight: mobile ? 680 : 900,
    scrollY: 0,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    matchMedia: (query) => ({
      media: query,
      matches:
        mobile && (query.includes("max-width: 768px") || query.includes("pointer: coarse")),
      addEventListener() {},
      removeEventListener() {},
    }),
  });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  globalThis.fetch = async () => Response.json({ items: [] });

  t.after(() => {
    if (prevWindow) Object.defineProperty(globalThis, "window", prevWindow);
    if (prevDoc) Object.defineProperty(globalThis, "document", prevDoc);
    if (prevFetch) Object.defineProperty(globalThis, "fetch", prevFetch);
  });
}

async function flush() {
  await new Promise((r) => setTimeout(r, 20));
}

async function mountNotes(t, { mobile, embedded = true, admitted = [], filtered = [] }) {
  installViewport(t, { mobile });
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/bank/curation/admitted") return { items: admitted, total: admitted.length };
    if (reqPath === "/bank/curation/filtered") return { items: filtered, total: filtered.length, window_days: 30 };
    if (reqPath === "/bank/interview-sets") return { items: [] };
    return { items: [] };
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        {
          initialEntries: ["/library/notes"],
          future: { v7_startTransition: true, v7_relativeSplatPath: true },
        },
        h(
          WorkspaceSessionProviderForTest,
          { isOwner: false, isDeveloper: false, accountTier: "standard" },
          h(TaskCenterProvider, null, h(InterviewNotes, { embedded })),
        ),
      ),
    );
  });
  await act(flush);
  t.after(async () => {
    await act(async () => view.unmount());
  });
  return view;
}

test("InterviewNotes mobile embedded moves single high-contrast import CTA into toolbar, wraps select consistently, and tightens filter-pool copy", async (t) => {
  const view = await mountNotes(t, { mobile: true, embedded: true });

  // No stranded embedded header row above the card on mobile.
  assert.equal(
    view.root.findAll((n) => typeof n.type === "string" && hasClass(n, "cp-embedded-section-head")).length,
    0,
  );

  const importBtns = view.root.findAll(
    (n) => typeof n.type === "string" && n.props["data-testid"] === "open-async-import",
  );
  assert.equal(importBtns.length, 1);
  assert.ok(hasClass(importBtns[0], "cp-notes-import-btn"));

  const toolbar = view.root.find((n) => typeof n.type === "string" && hasClass(n, "cp-curation-toolbar"));
  assert.equal(
    toolbar.findAll((n) => typeof n.type === "string" && n.props["data-testid"] === "open-async-import").length,
    1,
    "import CTA must live inside .cp-curation-toolbar on mobile",
  );

  const selectWrap = toolbar.find((n) => typeof n.type === "string" && hasClass(n, "cp-curation-select-wrap"));
  const select = selectWrap.findByType("select");
  assert.ok(hasClass(select, "cp-curation-select"));
  assert.equal(select.props["aria-label"], "AI 入库方式筛选");
  const chevron = selectWrap.findByType("svg");
  assert.equal(chevron.props["aria-hidden"], "true");

  const count = toolbar.find((n) => typeof n.type === "string" && hasClass(n, "cp-curation-count"));
  assert.match(collectText(count), /已入库\s*0\s*题/);

  const toggle = view.root.findByProps({ "data-testid": "curation-filtered-toggle" });
  const toggleText = collectText(toggle);
  assert.match(toggleText, /AI 自动过滤池（近 30 天）/);
  assert.match(toggleText, /未收录或手动移除的题目，可按需找回/);
  assert.doesNotMatch(toggleText, /查看未收录或手动移除的题目，按需找回。/);
});

test("InterviewNotes desktop embedded keeps single import CTA in section head and filters admitted count interactively", async (t) => {
  const view = await mountNotes(t, {
    mobile: false,
    embedded: true,
    admitted: [
      { id: 1, trace_id: 11, title: "如何设计 RAG 重排管线？", ai_action: "ADAPT", decision_source: "llm" },
      { id: 2, trace_id: 12, title: "解释 Agent 工具幂等设计", ai_action: "ADMIT", decision_source: "llm" },
    ],
  });

  const heads = view.root.findAll((n) => typeof n.type === "string" && hasClass(n, "cp-embedded-section-head"));
  assert.equal(heads.length, 1);
  assert.equal(
    heads[0].findAll((n) => typeof n.type === "string" && n.props["data-testid"] === "open-async-import").length,
    1,
  );
  assert.ok(hasClass(heads[0].findByProps({ "data-testid": "open-async-import" }), "cp-notes-import-btn"));

  const toolbar = view.root.find((n) => typeof n.type === "string" && hasClass(n, "cp-curation-toolbar"));
  assert.equal(
    toolbar.findAll((n) => typeof n.type === "string" && n.props["data-testid"] === "open-async-import").length,
    0,
  );
  assert.match(collectText(toolbar.find((n) => typeof n.type === "string" && hasClass(n, "cp-curation-count"))), /已入库\s*2\s*题/);

  await act(async () => {
    toolbar.findByType("select").props.onChange({ target: { value: "ADAPT" } });
    await flush();
  });
  assert.match(collectText(toolbar.find((n) => typeof n.type === "string" && hasClass(n, "cp-curation-count"))), /已入库\s*1\s*题/);
});

test("InterviewNotes standalone keeps high-contrast import CTA in PageTitle header", async (t) => {
  const view = await mountNotes(t, { mobile: true, embedded: false });
  const btn = view.root.findByProps({ "data-testid": "open-async-import" });
  assert.ok(hasClass(btn, "cp-notes-import-btn"));
  assert.equal(
    view.root.findAll((n) => typeof n.type === "string" && hasClass(n, "cp-curation-toolbar")).length,
    1,
  );
});

test("library-v3-bento.css aligns InterviewNotes CTA tokens, uniform 34px/8px controls, and ::after 44px hit targets", async () => {
  const css = await readFile(BENTO_CSS, "utf8");
  assert.match(css, /\.cp-notes-import-btn[\s\S]*--bg-cta-primary/);
  assert.match(css, /\.cp-notes-import-btn[\s\S]*--text-on-primary/);
  assert.match(css, /\.cp-curation-toolbar\s+\.ial-search::before\s*\{\s*content:\s*none;/);
  assert.match(css, /\.cp-curation-toolbar\s+select\.cp-curation-select[\s\S]*appearance:\s*none/);
  assert.match(css, /\.cp-curation-select-wrap::after[\s\S]*inset-block:\s*-5px/);
  assert.match(css, /\.cp-notes-import-btn::after[\s\S]*inset-block:\s*-5px/);
  assert.match(css, /\.cp-filtered-toggle-title\s+small[\s\S]*text-wrap:\s*pretty/);
});
