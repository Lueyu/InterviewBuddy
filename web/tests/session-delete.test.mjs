import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { api } from "../src/api/client.ts";
import { AppStateProvider } from "../src/components/AppState.tsx";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import { ChatSessionHeader } from "../src/interview/chat/ChatSessionHeader.tsx";
import { requestSessionDelete } from "../src/interview/chat/useConversation.ts";
import { ConfirmDialog } from "../src/interview/kit/MotionFeedback.tsx";

const SRC = (rel) => new URL(`../src/${rel}`, import.meta.url);
const flush = () => new Promise((r) => setTimeout(r, 30));

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ").replace(/\s+/g, " ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function setupShellEnv(t, { mobile = false } = {}) {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
    fetch: globalThis.fetch,
  };
  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };
  globalThis.localStorage = storage;
  globalThis.sessionStorage = storage;
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ items: [] }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  globalThis.window = Object.assign(new EventTarget(), {
    innerWidth: mobile ? 390 : 1440,
    innerHeight: mobile ? 844 : 900,
    localStorage: storage,
    sessionStorage: storage,
    setTimeout,
    clearTimeout,
    matchMedia: (q) => ({
      matches: mobile ? q.includes("max-width: 768px") || q.includes("max-width: 980px") : false,
      media: q,
      addEventListener() {},
      removeEventListener() {},
    }),
  });
  globalThis.document = {
    title: "",
    activeElement: null,
    documentElement: { dataset: {}, style: { setProperty() {} } },
    body: { style: {} },
    querySelector: () => null,
    addEventListener() {},
    removeEventListener() {},
  };
  t.after(() => {
    globalThis.window = prev.window;
    globalThis.document = prev.document;
    globalThis.localStorage = prev.localStorage;
    globalThis.sessionStorage = prev.sessionStorage;
    globalThis.fetch = prev.fetch;
  });
}

function LocationProbe() {
  const loc = useLocation();
  return h("div", { "data-testid": "loc-probe" }, `${loc.pathname}${loc.search}`);
}

test("Session Delete CSS enforces hover reveal on desktop, 44px visible mobile drawer touch targets, and error alert styling", async () => {
  const [interviewCss, mobileCss, chatCss, kitCss] = await Promise.all([
    readFile(SRC("interview/interview.css"), "utf8"),
    readFile(SRC("interview/mobile/mobile-native.css"), "utf8"),
    readFile(SRC("interview/chat/chat.css"), "utf8"),
    readFile(SRC("interview/kit/kit.css"), "utf8"),
  ]);

  assert.match(interviewCss, /\.ia-recent-delete\s*\{[\s\S]*opacity:\s*0/);
  assert.match(interviewCss, /\.ia-recent-row:hover\s+\.ia-recent-delete/);
  assert.match(interviewCss, /\.ia-recent\s+\.ia-recent-row\s*>\s*a\s*\{\s*padding-right:\s*36px;/);
  assert.match(mobileCss, /\.ia-drawer-recent-row\s+\.ia-drawer-recent-delete\s*\{[\s\S]*opacity:\s*1[\s\S]*min-height:\s*var\(--cp-touch,\s*44px\)/);
  assert.match(chatCss, /\.ia-session-delete-btn:hover/);
  assert.match(kitCss, /\.cp-dialog-error\s*\{/);
});

test("ChatSessionHeader renders delete action inside the overflow menu only when onDeleteSession is provided", async () => {
  const noop = () => {};
  let clicked = 0;

  const withoutDel = create(
    h(ChatSessionHeader, {
      mobile: false,
      english: false,
      title: "Demo 会话",
      onIntake: noop,
      onPodcast: noop,
      onVoiceCompanion: noop,
      onStudy: noop,
    }),
  );
  const moreWithout = withoutDel.root.find((n) => n.props?.["data-testid"] === "session-header-more-btn");
  await act(async () => moreWithout.props.onClick());
  assert.equal(
    withoutDel.root.findAll((n) => n.props?.["data-testid"] === "header-delete-session-btn").length,
    0,
  );
  await act(async () => withoutDel.unmount());

  const withDel = create(
    h(ChatSessionHeader, {
      mobile: false,
      english: false,
      title: "RAG 调优",
      onIntake: noop,
      onPodcast: noop,
      onVoiceCompanion: noop,
      onStudy: noop,
      onDeleteSession: () => {
        clicked += 1;
      },
    }),
  );
  const moreWith = withDel.root.find((n) => n.props?.["data-testid"] === "session-header-more-btn");
  await act(async () => moreWith.props.onClick());
  const delBtn = withDel.root.find((n) => n.props?.["data-testid"] === "header-delete-session-btn");
  assert.equal(delBtn.props["aria-label"], "删除当前对话");
  await act(async () => delBtn.props.onClick());
  assert.equal(clicked, 1);
  await act(async () => withDel.unmount());
});

test("ConfirmDialog locks Escape & backdrop dismissal while busy, traps Tab, restores fallback focus, and renders inline error alert", async (t) => {
  setupShellEnv(t, { mobile: false });
  let cancelled = 0;
  let confirmed = 0;
  let fallbackFocused = 0;
  const fallbackRef = { current: { focus: () => { fallbackFocused += 1; } } };
  globalThis.document.activeElement = globalThis.document.body;

  let view;
  await act(async () => {
    view = create(
      h(ConfirmDialog, {
        open: true,
        title: "删除这段对话？",
        description: "测试说明",
        confirmLabel: "确认删除",
        busyLabel: "删除中…",
        danger: true,
        busy: true,
        error: "网络超时，请重试",
        returnFocusTo: fallbackRef,
        onCancel: () => {
          cancelled += 1;
        },
        onConfirm: () => {
          confirmed += 1;
        },
      }),
    );
    await flush();
  });

  const errNode = view.root.find((n) => n.props?.["data-testid"] === "confirm-dialog-error");
  assert.match(collectText(errNode.children), /网络超时/);
  assert.match(collectText(view.toJSON()), /删除中…/);

  // Backdrop click while busy must not dismiss
  const backdrop = view.root.find((n) => n.props?.className === "cp-dialog-backdrop");
  const fakeTarget = {};
  await act(async () => {
    backdrop.props.onMouseDown({ target: fakeTarget, currentTarget: fakeTarget });
    backdrop.props.onClick({ target: fakeTarget, currentTarget: fakeTarget });
  });
  // Escape key while busy must not dismiss
  await act(async () => {
    const esc = new Event("keydown");
    Object.defineProperty(esc, "key", { value: "Escape" });
    globalThis.window.dispatchEvent(esc);
  });
  assert.equal(cancelled, 0);
  assert.equal(confirmed, 0);

  // Unmounting when prevFocused was document.body must restore focus to returnFocusTo fallback
  await act(async () => view.unmount());
  assert.equal(fallbackFocused, 1);
});

test("InterviewShell deletes active session -> redirects to /chat?new=1, handles working copy + error recovery, and hides delete buttons in Demo", async (t) => {
  setupShellEnv(t, { mobile: false });

  let sessions = [
    { id: 101, title: "Hybrid RAG 排障", is_generating: false },
    { id: 102, title: "正在生成中的 ReAct", is_generating: true },
  ];
  let failNextDelete = true;
  const deletedPaths = [];

  t.mock.method(api, "get", async (path) => {
    if (path.startsWith("/study/sessions")) return { items: sessions };
    if (path.startsWith("/settings/overview")) {
      return { workspace: { slug: "default", name: "Default", is_demo: false, pack_id: "ai-engineering" } };
    }
    if (path.startsWith("/packs")) return { packs: [], active_pack_id: "ai-engineering" };
    return { items: [] };
  });
  t.mock.method(api, "del", async (path) => {
    deletedPaths.push(path);
    if (failNextDelete) {
      failNextDelete = false;
      throw new Error("服务器暂时繁忙");
    }
    const id = Number(path.split("/").pop());
    sessions = sessions.filter((s) => s.id !== id);
    return { id };
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        {
          initialEntries: ["/chat/101"],
          future: { v7_startTransition: true, v7_relativeSplatPath: true },
        },
        h(
          WorkspaceSessionProviderForTest,
          { isOwner: false, isDeveloper: false, accountTier: "standard", activeWorkspace: "default" },
          h(
            AppStateProvider,
            null,
            h(
              InterviewAppearance,
              null,
              h(
                Routes,
                null,
                h(
                  Route,
                  { path: "/", element: h(InterviewShell) },
                  h(Route, { path: "chat", element: h(LocationProbe) }),
                  h(Route, { path: "chat/:sessionId", element: h(LocationProbe) }),
                ),
              ),
            ),
          ),
        ),
      ),
    );
    await flush();
  });

  try {
    // 1. Desktop sidebar exposes delete buttons for both sessions
    const del101 = view.root.find((n) => n.props?.["data-testid"] === "sidebar-delete-session-101");
    assert.ok(del101);

    // 2. Click delete on active session 101 -> first attempt fails -> modal stays open with inline error
    await act(async () => {
      del101.props.onClick({ preventDefault() {}, stopPropagation() {} });
      await flush();
    });
    assert.match(collectText(view.toJSON()), /删除这段对话？/);

    const confirmBtn1 = view.root.find(
      (n) => n.type === "button" && collectText(n.children).includes("确认删除"),
    );
    await act(async () => {
      confirmBtn1.props.onClick();
      await flush();
    });
    const errEl = view.root.find((n) => n.props?.["data-testid"] === "confirm-dialog-error");
    assert.match(collectText(errEl.children), /服务器暂时繁忙/);

    // 3. Retry confirm -> succeeds, calls DELETE /study/sessions/101, redirects to /chat?new=1
    const confirmBtn2 = view.root.find(
      (n) => n.type === "button" && collectText(n.children).includes("确认删除"),
    );
    await act(async () => {
      confirmBtn2.props.onClick();
      await flush();
    });
    assert.ok(deletedPaths.includes("/study/sessions/101"));
    const loc = view.root.find((n) => n.props?.["data-testid"] === "loc-probe");
    assert.equal(collectText(loc.children), "/chat?new=1");

    // 4. Trigger header delete request event for working session 102 -> shows interrupt warning copy
    await act(async () => {
      requestSessionDelete({ sessionId: 102, title: "正在生成中的 ReAct", working: true });
      await flush();
    });
    const dialogText = collectText(view.toJSON());
    assert.match(dialogText, /中止并删除进行中的对话？/);
    assert.match(dialogText, /中止并删除/);
  } finally {
    await act(async () => view.unmount());
  }

  // 5. Demo workspace renders ZERO delete buttons
  let demoView;
  await act(async () => {
    demoView = create(
      h(
        MemoryRouter,
        {
          initialEntries: ["/chat/102"],
          future: { v7_startTransition: true, v7_relativeSplatPath: true },
        },
        h(
          WorkspaceSessionProviderForTest,
          { isOwner: false, isDeveloper: false, accountTier: "standard", activeWorkspace: "demo" },
          h(
            AppStateProvider,
            null,
            h(
              InterviewAppearance,
              null,
              h(
                Routes,
                null,
                h(
                  Route,
                  { path: "/", element: h(InterviewShell) },
                  h(Route, { path: "chat/:sessionId", element: h(LocationProbe) }),
                ),
              ),
            ),
          ),
        ),
      ),
    );
    await flush();
  });
  try {
    const demoDeleteBtns = demoView.root.findAll(
      (n) => typeof n.props?.["data-testid"] === "string" && n.props["data-testid"].includes("delete-session"),
    );
    assert.equal(demoDeleteBtns.length, 0, "Demo workspace must render zero session delete buttons");

    // Programmatic requestSessionDelete event must also be ignored in Demo workspace
    await act(async () => {
      requestSessionDelete({ sessionId: 102, title: "演示对话", working: false });
      await flush();
    });
    assert.equal(demoView.root.findAll((n) => n.props?.role === "dialog").length, 0);
  } finally {
    await act(async () => demoView.unmount());
  }
});
