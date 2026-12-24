import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { api } from "../src/api/client.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import LongTermMemorySection from "../src/interview/library/LongTermMemorySection.tsx";

const SRC = (rel) => new URL(`../src/${rel}`, import.meta.url);

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ").replace(/\s+/g, " ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

test("Library mobile CSS enforces editorial underline sub-tabs, 1-line upload bar, scrollable memory filters, and Xuan-Paper podcast tokens", async () => {
  const [bentoCss, knowledgeCss, libraryCss, podcastsCss] = await Promise.all([
    readFile(SRC("interview/library/library-v3-bento.css"), "utf8"),
    readFile(SRC("interview/library/knowledge.css"), "utf8"),
    readFile(SRC("interview/library/library.css"), "utf8"),
    readFile(SRC("podcasts/podcasts.css"), "utf8"),
  ]);

  // 1. Bento mobile pairs Memory + Podcast side-by-side above 360px and keeps history/report links 44px tap-safe
  assert.match(bentoCss, /\.cp-bento-row-5-7\s*\{[\s\S]*repeat\(2,\s*minmax\(0,\s*1fr\)\)/);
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

  // 4. Podcasts are fully aligned to Xuan-Paper / Pine-Soot tokens inside .interview-app with dark-safe hero surface
  assert.match(podcastsCss, /\.interview-app\s+\.podcasts\s*\{[\s\S]*--podlib-hero:\s*#1c1a17;/);
  assert.match(podcastsCss, /\.interview-app\[data-interview-theme="dark"\]\s+\.podcasts\s*\{[\s\S]*--podlib-hero:\s*#20282c;/);
  assert.match(podcastsCss, /\.interview-app\s+\.podcasts\s+\.podlib-tint[\s\S]*var\(--cp-accent-tint/);
});

test("LongTermMemorySection renders SVG Pin icon instead of raw pushpin emoji and direction-agnostic empty copy", async (t) => {
  const prevWin = globalThis.window;
  const prevDoc = globalThis.document;
  globalThis.window = Object.assign(new EventTarget(), {
    innerWidth: 390,
    innerHeight: 844,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout,
    clearTimeout,
    matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }),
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
  });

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
  t.after(async () => {
    await act(async () => view.unmount());
  });

  const text = collectText(view.toJSON());
  assert.doesNotMatch(text, /📌/, "Must not render raw pushpin system emoji");
  assert.match(text, /核心置顶/);
  assert.doesNotMatch(text, /右上角/);
});
