import { readFile } from "node:fs/promises";
import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { api } from "../src/api/client.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import LibraryPillarBar from "../src/interview/library/LibraryPillarBar.tsx";
import Questions from "../src/interview/library/Questions.tsx";
import QuestionsEmptyState from "../src/interview/library/QuestionsEmptyState.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ").replace(/\s+/g, " ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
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
  globalThis.fetch = async () =>
    Response.json({ items: [], total: 0, facets: { topics: [], tags: [] } });

  t.after(() => {
    if (prevWindow) Object.defineProperty(globalThis, "window", prevWindow);
    if (prevDoc) Object.defineProperty(globalThis, "document", prevDoc);
    if (prevFetch) Object.defineProperty(globalThis, "fetch", prevFetch);
  });
}

test("QuestionsEmptyState distinguishes cold-start onboarding from filtered zero-match", async () => {
  let cleared = 0;
  let cold;
  await act(async () => {
    cold = create(
      h(
        MemoryRouter,
        { future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        h(QuestionsEmptyState, {
          kind: "cold-start",
          importHref: "/library/notes?import=1",
          drawHref: "/exam?new=1",
        }),
      ),
    );
  });
  try {
    const box = cold.root.findByProps({ "data-testid": "questions-empty-state" });
    assert.equal(box.props["data-empty-kind"], "cold-start");
    const txt = collectText(cold.toJSON());
    assert.match(txt, /题库还是空的/);
    assert.match(txt, /粘贴面经自动拆题/);
    assert.match(txt, /导入题目/);
    assert.match(txt, /从题库抽题/);
    assert.doesNotMatch(txt, /去抽题/);
    const drawLink = cold.root.findByProps({ "data-testid": "questions-empty-draw-btn" });
    assert.equal(drawLink.props.to, "/exam?new=1");
    const svg = cold.root.findByType("svg");
    assert.equal(svg.props.width, "56");
    assert.equal(svg.props.height, "44");
  } finally {
    await act(async () => cold.unmount());
  }

  let filt;
  await act(async () => {
    filt = create(
      h(
        MemoryRouter,
        { future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        h(QuestionsEmptyState, {
          kind: "filtered",
          onClearFilters: () => {
            cleared += 1;
          },
        }),
      ),
    );
  });
  try {
    const box = filt.root.findByProps({ "data-testid": "questions-empty-state" });
    assert.equal(box.props["data-empty-kind"], "filtered");
    assert.match(collectText(filt.toJSON()), /没有符合条件的题目/);
    const btn = filt.root.findByProps({ "data-testid": "questions-empty-clear-btn" });
    await act(async () => btn.props.onClick());
    assert.equal(cleared, 1);
  } finally {
    await act(async () => filt.unmount());
  }
});

test("Questions mobile cold-start empty state keeps single draw CTA inside empty card without duplicate toolbar trigger", async (t) => {
  installViewport(t, { mobile: true });
  t.mock.method(api, "get", async (url) => {
    if (String(url).startsWith("/bank")) {
      return { items: [], total: 0, facets: { topics: [], tags: [] } };
    }
    return { items: [] };
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        {
          initialEntries: ["/library/questions"],
          future: { v7_startTransition: true, v7_relativeSplatPath: true },
        },
        h(
          WorkspaceSessionProviderForTest,
          { isOwner: false, isDeveloper: false, accountTier: "standard" },
          h(Questions, { initialTab: "bank" }),
        ),
      ),
    );
  });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 20));
  });
  try {
    const empty = view.root.findByProps({ "data-testid": "questions-empty-state" });
    assert.equal(empty.props["data-empty-kind"], "cold-start");
    assert.equal(
      view.root
        .findAllByProps({ "data-testid": "mobile-questions-draw-btn" })
        .filter((n) => typeof n.type === "string").length,
      0,
    );
    const drawLinks = view.root
      .findAllByType("a")
      .filter((n) => collectText(n.children).includes("从题库抽题"));
    assert.equal(drawLinks.length, 1);
    assert.equal(drawLinks[0].props["data-testid"], "questions-empty-draw-btn");
    assert.doesNotMatch(collectText(view.toJSON()), /去抽题/);
    assert.equal(
      view.root
        .findAllByProps({ "data-testid": "questions-history-link" })
        .filter((n) => typeof n.type === "string").length,
      1,
    );
    assert.equal(view.root.findAllByProps({ className: "cp-subhub-head-right" }).length, 0);
    assert.equal(view.root.findAllByProps({ className: "ial-footer" }).length, 0);
  } finally {
    await act(async () => view.unmount());
  }
});

test("Questions desktop cold-start empty state keeps single draw CTA inside empty card and retains header trigger when non-empty", async (t) => {
  installViewport(t, { mobile: false });
  let mode = "empty";
  t.mock.method(api, "get", async (url) => {
    if (String(url).startsWith("/bank")) {
      if (mode === "empty") {
        return { items: [], total: 0, facets: { topics: [], tags: [] } };
      }
      return {
        items: [
          {
            id: 2,
            short_code: "Q-2",
            title: "Agent ReAct 循环何时终止",
            qtype: "short_answer",
            topic: "agent",
            difficulty: 3,
            source_type: "MANUAL",
            tags: [],
          },
        ],
        total: 1,
        facets: { topics: [{ name: "agent", count: 1 }], tags: [] },
      };
    }
    return { items: [] };
  });

  const renderDesktop = async (entry) => {
    let view;
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          {
            initialEntries: [entry],
            future: { v7_startTransition: true, v7_relativeSplatPath: true },
          },
          h(
            WorkspaceSessionProviderForTest,
            { isOwner: false, isDeveloper: false, accountTier: "standard" },
            h(Questions, { initialTab: "bank" }),
          ),
        ),
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    return view;
  };

  const coldView = await renderDesktop("/library/questions");
  try {
    const headRight = coldView.root.findByProps({ className: "cp-subhub-head-right" });
    assert.equal(
      headRight.findAllByType("a").filter((n) => collectText(n.children).includes("从题库抽题")).length,
      0,
    );
    const drawLinks = coldView.root
      .findAllByType("a")
      .filter((n) => collectText(n.children).includes("从题库抽题"));
    assert.equal(drawLinks.length, 1);
    assert.equal(drawLinks[0].props["data-testid"], "questions-empty-draw-btn");
    assert.doesNotMatch(collectText(coldView.toJSON()), /去抽题/);
  } finally {
    await act(async () => coldView.unmount());
  }

  const filteredView = await renderDesktop("/library/questions?q=missing");
  try {
    const empty = filteredView.root.findByProps({ "data-testid": "questions-empty-state" });
    assert.equal(empty.props["data-empty-kind"], "filtered");
    const headRight = filteredView.root.findByProps({ className: "cp-subhub-head-right" });
    assert.equal(
      headRight.findAllByType("a").filter((n) => collectText(n.children).includes("从题库抽题")).length,
      1,
    );
  } finally {
    await act(async () => filteredView.unmount());
  }

  mode = "nonempty";
  const nonEmptyView = await renderDesktop("/library/questions");
  try {
    const headRight = nonEmptyView.root.findByProps({ className: "cp-subhub-head-right" });
    assert.equal(
      headRight.findAllByType("a").filter((n) => collectText(n.children).includes("从题库抽题")).length,
      1,
    );
    assert.equal(
      nonEmptyView.root.findAllByProps({ "data-testid": "questions-empty-draw-btn" }).length,
      0,
    );
  } finally {
    await act(async () => nonEmptyView.unmount());
  }
});

test("library-v3-bento.css collapses mobile questions toolbar to single column when draw CTA is omitted", async () => {
  const css = await readFile(
    new URL("../src/interview/library/library-v3-bento.css", import.meta.url),
    "utf8",
  );
  assert.match(
    css,
    /\.interview-app\s+\.ial-page\s+\.ial-questions\s*>\s*\.ial-toolbar:not\(:has\(>\s*\.cp-q-draw-btn\)\)\s*\{\s*grid-template-columns:\s*minmax\(0,\s*1fr\);/,
  );
});

test("Questions mobile renders filtered empty state when search yields no matches and clears filter cleanly", async (t) => {
  installViewport(t, { mobile: true });
  t.mock.method(api, "get", async (url) => {
    const s = String(url);
    if (s.startsWith("/bank") && s.includes("q=missing")) {
      return { items: [], total: 0, facets: { topics: [], tags: [] } };
    }
    if (s.startsWith("/bank")) {
      return {
        items: [
          {
            id: 1,
            short_code: "Q-1",
            title: "Hybrid RAG RRF 常数 k 的作用",
            qtype: "mcq",
            topic: "rag",
            difficulty: 2,
            source_type: "MANUAL",
            tags: ["hybrid"],
          },
        ],
        total: 1,
        facets: { topics: [{ name: "rag", count: 1 }], tags: [] },
      };
    }
    return { items: [] };
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        {
          initialEntries: ["/library/questions?q=missing"],
          future: { v7_startTransition: true, v7_relativeSplatPath: true },
        },
        h(
          WorkspaceSessionProviderForTest,
          { isOwner: false, isDeveloper: false, accountTier: "standard" },
          h(Questions, { initialTab: "bank" }),
        ),
      ),
    );
  });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 20));
  });
  try {
    const empty = view.root.findByProps({ "data-testid": "questions-empty-state" });
    assert.equal(empty.props["data-empty-kind"], "filtered");
    assert.equal(
      view.root
        .findAllByProps({ "data-testid": "mobile-questions-draw-btn" })
        .filter((n) => typeof n.type === "string").length,
      1,
    );
    const clearBtn = view.root.findByProps({ "data-testid": "questions-empty-clear-btn" });
    await act(async () => clearBtn.props.onClick());
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(
      view.root.findAllByProps({ "data-testid": "questions-empty-state" }).length,
      0,
    );
    assert.equal(
      view.root
        .findAllByProps({ "data-testid": "mobile-questions-draw-btn" })
        .filter((n) => typeof n.type === "string").length,
      1,
    );
    assert.match(collectText(view.toJSON()), /Hybrid RAG RRF/);
  } finally {
    await act(async () => view.unmount());
  }
});

test("LibraryPillarBar keeps back link distinguishable from return-to-chat link for mobile hiding", async (t) => {
  installViewport(t, { mobile: true });
  let hub;
  await act(async () => {
    hub = create(
      h(
        MemoryRouter,
        {
          initialEntries: ["/library/questions"],
          future: { v7_startTransition: true, v7_relativeSplatPath: true },
        },
        h(LibraryPillarBar, { activePillar: "questions" }),
      ),
    );
  });
  try {
    const back = hub.root.findByProps({ className: "ial-back cp-lib-pillar-back" });
    assert.equal(back.props.to, "/library");
    assert.equal(
      hub.root.findAllByProps({ "data-testid": "library-return-to-chat" }).length,
      0,
    );
  } finally {
    await act(async () => hub.unmount());
  }

  let fromChat;
  await act(async () => {
    fromChat = create(
      h(
        MemoryRouter,
        {
          initialEntries: ["/library/questions?from=/chat/42"],
          future: { v7_startTransition: true, v7_relativeSplatPath: true },
        },
        h(LibraryPillarBar, { activePillar: "questions" }),
      ),
    );
  });
  try {
    const ret = fromChat.root.findByProps({ "data-testid": "library-return-to-chat" });
    assert.match(String(ret.props.className), /is-return-chat/);
  } finally {
    await act(async () => fromChat.unmount());
  }
});
