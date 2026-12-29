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
import LongTermMemorySection from "../src/interview/library/LongTermMemorySection.tsx";
import { Projects } from "../src/interview/library/Collections.tsx";

const SRC = (rel) => new URL(`../src/${rel}`, import.meta.url);

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ").replace(/\s+/g, " ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function setupMobileWindow(t) {
  const prevWin = globalThis.window;
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ items: [] }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  globalThis.window = Object.assign(new EventTarget(), {
    innerWidth: 390,
    innerHeight: 844,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout,
    clearTimeout,
    matchMedia: (q) => ({
      matches: q.includes("max-width: 768px") || q.includes("pointer: coarse"),
      media: q,
      addEventListener() {},
      removeEventListener() {},
    }),
  });
  globalThis.document = {
    documentElement: { dataset: {} },
    querySelector: () => null,
    addEventListener() {},
    removeEventListener() {},
  };
  t.after(() => {
    globalThis.window = prevWin;
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  });
}

test("Library mobile CSS enforces editorial underline sub-tabs, 1-line upload bar, accessible H1, scoped row-sub, and Xuan-Paper podcast tokens", async () => {
  const [bentoCss, knowledgeCss, libraryCss, podcastsCss] = await Promise.all([
    readFile(SRC("interview/library/library-v3-bento.css"), "utf8"),
    readFile(SRC("interview/library/knowledge.css"), "utf8"),
    readFile(SRC("interview/library/library.css"), "utf8"),
    readFile(SRC("podcasts/podcasts.css"), "utf8"),
  ]);

  // 1. Bento mobile pairs Memory + Podcast side-by-side above 360px, preserves H1 via sr-only, keeps podcast preview visible, and avoids broken line-clamp override
  assert.match(bentoCss, /\.cp-bento-row-5-7\s*\{[\s\S]*repeat\(2,\s*minmax\(0,\s*1fr\)\)/);
  assert.match(bentoCss, /\.cp-bento-head-left\s*\{[\s\S]*clip-path:\s*inset\(50%\)/);
  assert.match(bentoCss, /\.cp-bento-row-link\s+\.cp-bento-row-sub\s*\{\s*display:\s*none;/);
  const titleClampBlock = bentoCss.match(/\.cp-bento-podcast-title\s*\{[^}]*-webkit-line-clamp:\s*2;[^}]*\}/);
  assert.ok(titleClampBlock, "Expected 2-line clamp on .cp-bento-podcast-title");
  assert.doesNotMatch(titleClampBlock[0], /display:\s*inline-flex/, "display: inline-flex must not override -webkit-box clamp");
  assert.match(bentoCss, /\.cp-subhub-history-link\s*\{[\s\S]*min-height:\s*44px/);
  assert.match(bentoCss, /\.cp-wb-report-link\s*\{[\s\S]*min-height:\s*44px/);

  // 2. Editorial underline sub-tabs replace heavy double-stacked pill containers on mobile
  assert.match(knowledgeCss, /\.cp-subhub-head-left\s*>\s*\.cp-materials-tabs[\s\S]*border-bottom:\s*1px solid/);
  assert.match(knowledgeCss, /\.cp-kb-dropzone-cta\s*\{[\s\S]*display:\s*inline-flex/);
  assert.match(knowledgeCss, /\.cp-kb-scope-bar:not\(\.is-expanded\)\s+\.cp-kb-scope-manage-link\s*\{\s*display:\s*none;/);

  // 3. Memory mobile uses single-row horizontal scroll filter strip and 44px tap-safe inline actions
  assert.match(libraryCss, /\.cp-ltm-filters\s*\{[\s\S]*flex-wrap:\s*nowrap;[\s\S]*overflow-x:\s*auto/);
  assert.match(libraryCss, /\.cp-ltm-card-actions\s+\.ial-button\s*\{[\s\S]*min-height:\s*44px;[\s\S]*min-width:\s*44px;/);
  assert.match(libraryCss, /\.cp-notes-kind-pills/);

  // 4. Podcasts are fully aligned to Xuan-Paper / Pine-Soot tokens inside .interview-app with dark-safe hero & active step
  assert.match(podcastsCss, /\.interview-app\s+\.podcasts\s*\{[\s\S]*--podlib-hero:\s*#1c1a17;/);
  assert.match(podcastsCss, /\.interview-app\[data-interview-theme="dark"\]\s+\.podcasts\s*\{[\s\S]*--podlib-hero:\s*#20282c;/);
  assert.match(podcastsCss, /\.podlib-steps\s+li\[aria-current\]/);
  assert.match(podcastsCss, /\.podlib-choice\)\s+\.podlib-icon\s+img/);
  assert.match(podcastsCss, /\.interview-app\s+\.podcasts\s+\.podlib-tint[\s\S]*var\(--cp-accent-tint/);

  // 5. B3 Bento anti-truncation: full-width mobile curriculum subtitle, concise mobile memory pill, tightened asset tile chrome, no <=360px collapse
  assert.match(bentoCss, /\.cp-bento-curriculum-strip\s*\{[\s\S]*grid-template-areas:[\s\S]*"title actions"[\s\S]*"sub sub"/);
  assert.match(bentoCss, /\.cp-bento-memory-pill-mobile\s*\{\s*display:\s*none;/);
  assert.match(bentoCss, /\.cp-bento-memory-pill-desktop\s*\{\s*display:\s*none;/);
  assert.match(bentoCss, /\.cp-bento-asset-tile\s*\{[\s\S]*padding:\s*14px 12px;[\s\S]*gap:\s*6px;/);
  assert.doesNotMatch(bentoCss, /@media\s*\(\s*max-width:\s*360px\s*\)/);
});

test("LongTermMemorySection renders SVG Pin icon instead of raw pushpin emoji and direction-agnostic empty copy", async (t) => {
  setupMobileWindow(t);

  t.mock.method(api, "get", async () => ({
    items: [
      { id: 1, mtype: "LearningPreference", tier: "core", content: "先给工程结论与量化权衡", source: "user", status: "ACTIVE" },
    ],
    core_budget: { used_tokens: 40, limit_tokens: 500 },
  }));

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/library/memory"], future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        h(WorkspaceSessionProviderForTest, { isOwner: false, isDeveloper: false, accountTier: "standard" }, h(LongTermMemorySection)),
      ),
    );
    await new Promise((r) => setTimeout(r, 25));
  });

  try {
    const text = collectText(view.toJSON());
    assert.doesNotMatch(text, /📌/, "Must not render raw pushpin system emoji");
    assert.match(text, /核心置顶/);
    assert.doesNotMatch(text, /右上角/);
  } finally {
    await act(async () => view.unmount());
  }
});

test("KnowledgeBaseWorkspace upload dropzone exposes accessible aria-label on mobile", async (t) => {
  setupMobileWindow(t);
  t.mock.method(knowledgeApi, "listDocuments", async () => ({ items: [] }));

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/library/materials"], future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        h(WorkspaceSessionProviderForTest, { isOwner: false, isDeveloper: false, accountTier: "standard" }, h(KnowledgeBaseWorkspace)),
      ),
    );
    await new Promise((r) => setTimeout(r, 25));
  });

  try {
    const dropzone = view.root.find((n) => n.props?.className?.includes("cp-kb-dropzone") && n.props?.role === "button");
    assert.ok(typeof dropzone.props["aria-label"] === "string" && dropzone.props["aria-label"].length > 0);
  } finally {
    await act(async () => view.unmount());
  }
});

test("Projects on mobile collapses ingest when items exist, renders toggle standalone, and keeps feedback outside collapsed panel", async (t) => {
  setupMobileWindow(t);
  t.mock.method(api, "get", async () => ({
    items: [
      {
        id: 7,
        name: "AgentRuntime",
        status: "SUCCESS",
        summary: "ReAct 编排与混合检索",
        source_kind: "paste",
        tech_stack: ["Python", "PostgreSQL"],
        highlights: [],
        updated_at: "2026-12-25T00:00:00Z",
      },
    ],
  }));

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/library/materials?tab=projects"], future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        h(WorkspaceSessionProviderForTest, { isOwner: false, isDeveloper: false, accountTier: "standard" }, h(Projects, { embedded: false })),
      ),
    );
    await new Promise((r) => setTimeout(r, 30));
  });

  try {
    const toggleBtn = view.root.find((n) => n.props?.["data-testid"] === "project-toggle-ingest-btn");
    assert.equal(toggleBtn.props["aria-expanded"], false);
    const ingestPanels = view.root.findAll((n) => n.props?.className?.includes("cp-proj-ingest-panel"));
    assert.equal(ingestPanels.length, 0, "Ingest panel should start collapsed on mobile when projects exist");
    const feedbackContainer = view.root.findAll((n) => n.props?.className === "cp-proj-feedback");
    assert.equal(feedbackContainer.length, 1, "Feedback container must remain mounted when ingest panel is collapsed");
  } finally {
    await act(async () => view.unmount());
  }
});
