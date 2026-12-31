import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import React from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { getLocale, setLocale } from "../src/i18n.ts";
import { ChatWorkspaceThreadStage } from "../src/interview/chat/ChatWorkspaceThreadStage.tsx";
import ExamWorkspace from "../src/interview/exam/ExamWorkspace.tsx";
import { StudySplitPane } from "../src/interview/study-pane/StudySplitPane.tsx";

const h = React.createElement;

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (typeof node === "object" && "children" in node) return textContent(node.children);
  return "";
}

function withBrowser(fn) {
  const prevLocale = getLocale();
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevFetch = globalThis.fetch;
  globalThis.document = {
    documentElement: { lang: "zh-CN", dataset: {}, setAttribute() {} },
    addEventListener() {},
    removeEventListener() {},
    activeElement: null,
    body: { appendChild() {}, removeChild() {} },
  };
  globalThis.window = {
    location: { origin: "http://127.0.0.1:18420", pathname: "/exam/1/report", search: "" },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  };
  return Promise.resolve()
    .then(fn)
    .finally(() => {
      setLocale(prevLocale);
      globalThis.document = prevDoc;
      globalThis.window = prevWin;
      globalThis.fetch = prevFetch;
    });
}

async function flush() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 30));
  });
}

test("ExamWorkspace localizes raw lowercase 404 'exam not found' in zh-CN and en", async () => {
  await withBrowser(async () => {
    globalThis.fetch = async () =>
      new Response(JSON.stringify({ detail: "exam not found", code: "NOT_FOUND", message: "exam not found" }), {
        status: 404,
        headers: { "Content-Type": "application/json" },
      });

    setLocale("zh-CN");
    let zhView;
    await act(async () => {
      zhView = create(
        h(
          MemoryRouter,
          { initialEntries: ["/exam/1/report"] },
          h(Routes, null, h(Route, { path: "/exam/:attemptId/report", element: h(ExamWorkspace) })),
        ),
      );
    });
    await flush();
    const zhText = textContent(zhView.toJSON());
    assert.doesNotMatch(zhText, /exam not found/i);
    assert.match(zhText, /未找到这场测评/);
    await act(async () => zhView.unmount());

    setLocale("en");
    let enView;
    await act(async () => {
      enView = create(
        h(
          MemoryRouter,
          { initialEntries: ["/exam/1/report"] },
          h(Routes, null, h(Route, { path: "/exam/:attemptId/report", element: h(ExamWorkspace) })),
        ),
      );
    });
    await flush();
    const enText = textContent(enView.toJSON());
    assert.match(enText, /Exam not found\. It may have been deleted or belong to another workspace\./);
    assert.doesNotMatch(enText, /\bexam not found\b/);
    await act(async () => enView.unmount());
  });
});

test("StudySplitPane renders one single not-found card without stacked empty library state on 404", async () => {
  await withBrowser(async () => {
    globalThis.fetch = async (url) => {
      const pathname = new URL(String(url), "http://127.0.0.1:18420").pathname;
      if (pathname.endsWith("/study/curriculum")) {
        return Response.json({ items: [], total_due_cards: 0 });
      }
      if (pathname.endsWith("/study/notes/1")) {
        return new Response(
          JSON.stringify({ detail: "笔记不存在", code: "NOT_FOUND", message: "笔记不存在" }),
          { status: 404, headers: { "Content-Type": "application/json" } },
        );
      }
      return Response.json({ items: [] });
    };

    let closed = 0;
    let view;
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(StudySplitPane, {
            noteId: 1,
            tab: "read",
            onTabChange: () => {},
            onSelectLesson: () => {},
            onClose: () => {
              closed += 1;
            },
            onAsk: () => {},
            repoScanAllowed: false,
            liveDeviceOnline: false,
            cloudSourceAllowed: false,
          }),
        ),
      );
    });
    await flush();

    // Must show ONE single not-found card, NOT stacked ErrorNotice + empty-library state.
    assert.equal(view.root.findAllByProps({ "data-testid": "study-pane-not-found" }).length, 1);
    assert.equal(view.root.findAllByProps({ "data-testid": "study-pane-empty" }).length, 0);
    assert.equal(
      view.root.findAll((n) => typeof n.props?.className === "string" && n.props.className.includes("cp-error-notice")).length,
      0,
    );
    const fullText = textContent(view.toJSON());
    assert.doesNotMatch(fullText, /还没有导入精讲教材/);
    assert.match(fullText, /前往资料库/);

    const backBtn = view.root.findByProps({ "data-testid": "study-not-found-back-btn" });
    await act(async () => backBtn.props.onClick());
    assert.equal(closed, 1);
    await act(async () => view.unmount());
  });
});

test("StudySplitPane preserves empty library prompt when no noteId fails", async () => {
  await withBrowser(async () => {
    globalThis.fetch = async (url) => {
      const pathname = new URL(String(url), "http://127.0.0.1:18420").pathname;
      if (pathname.endsWith("/study/curriculum")) {
        return Response.json({ items: [], total_due_cards: 0 });
      }
      return Response.json({ items: [] });
    };

    let view;
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(StudySplitPane, {
            noteId: null,
            tab: "read",
            onTabChange: () => {},
            onSelectLesson: () => {},
            onClose: () => {},
            onAsk: () => {},
            repoScanAllowed: false,
            liveDeviceOnline: false,
            cloudSourceAllowed: false,
          }),
        ),
      );
    });
    await flush();

    assert.equal(view.root.findAllByProps({ "data-testid": "study-pane-empty" }).length, 1);
    assert.equal(view.root.findAllByProps({ "data-testid": "study-pane-not-found" }).length, 0);
    await act(async () => view.unmount());
  });
});

test("StudySplitPane suppresses empty library state when listLessons returns 500", async () => {
  await withBrowser(async () => {
    globalThis.fetch = async (url) => {
      const pathname = new URL(String(url), "http://127.0.0.1:18420").pathname;
      if (pathname.endsWith("/study/curriculum")) {
        return new Response(
          JSON.stringify({ detail: "服务暂时出错", code: "INTERNAL_ERROR", message: "服务暂时出错" }),
          { status: 500, headers: { "Content-Type": "application/json" } },
        );
      }
      return Response.json({ items: [] });
    };

    let view;
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(StudySplitPane, {
            noteId: null,
            tab: "read",
            onTabChange: () => {},
            onSelectLesson: () => {},
            onClose: () => {},
            onAsk: () => {},
            repoScanAllowed: false,
            liveDeviceOnline: false,
            cloudSourceAllowed: false,
          }),
        ),
      );
    });
    await flush();

    assert.equal(view.root.findAllByProps({ "data-testid": "study-pane-empty" }).length, 0);
    assert.equal(
      view.root.findAll((n) => typeof n.props?.className === "string" && n.props.className.split(/\s+/).includes("cp-error-notice")).length,
      1,
    );
    await act(async () => view.unmount());
  });
});

function buildThreadStageProps(overrides = {}) {
  const noop = () => {};
  return {
    contentRef: { current: null },
    sessionId: 1,
    conversation: {
      session: undefined,
      messages: [],
      generating: undefined,
      liveStreamStore: { subscribe: () => noop, getSnapshot: () => undefined },
      refresh: async () => undefined,
      error: "学习会话不存在",
      errorDetail: {
        code: "NOT_FOUND",
        category: "client",
        title: "学习会话不存在",
        message: "学习会话不存在",
        hint: "",
        action: null,
        retryable: false,
        retry_after: null,
        status: 404,
        details: {},
        request_id: "req-404",
      },
    },
    engine: { perform: async () => {}, moveTo: async () => {}, start: async () => {}, sendMessage: async () => false, changeReply: async () => {} },
    stagingActions: {},
    studyPane: { isStudySplitOpen: false },
    studyActions: {},
    headerMedia: {},
    retest: {},
    taskCenter: { chatTaskBindings: {}, setTaskCompactInChat: noop, openDrawer: noop },
    activeMasteryGate: null,
    mockGuideElement: null,
    showMockIntro: false,
    mockPressureWidgetOpen: false,
    pressure: "standard",
    updatePressure: noop,
    interruptEnabled: false,
    updateInterruptEnabled: noop,
    isMinimalEmpty: false,
    heroStage: {},
    availableSkills: [],
    isMobileViewport: false,
    isConsulting: false,
    isDeveloper: false,
    canInspectPrompt: false,
    english: false,
    t: (k) => k,
    label: (zh, _en) => zh,
    busy: false,
    unavailable: true,
    invalidId: false,
    setReplaceWorkflow: noop,
    input: "",
    selectedModel: null,
    presentMessage: () => ({}),
    audioMessageId: null,
    ttsState: "idle",
    isImportParseFailure: () => false,
    commitCardOpen: false,
    setCommitCardOpen: noop,
    setStagingOverride: noop,
    sessionTasks: [],
    activeHandoffTasks: [],
    setQuestion: noop,
    setPanel: noop,
    renderPanel: () => null,
    reports: [],
    setHiddenReports: noop,
    params: new URLSearchParams(),
    promptNeedsModel: false,
    error: null,
    activeRef: { current: true },
    composerTextareaRef: { current: null },
    openInspector: noop,
    open: noop,
    pickQuestion: noop,
    handleSelectSkill: noop,
    setInput: noop,
    put: noop,
    removeQuery: noop,
    navigate: noop,
    ...overrides,
  };
}

test("ChatWorkspaceThreadStage shows '新建对话' / 'New chat' recovery CTA to /chat?new=1 on 404 readError only", async () => {
  await withBrowser(async () => {
    setLocale("zh-CN");
    let view;
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          { initialEntries: ["/chat/1"] },
          h(ChatWorkspaceThreadStage, buildThreadStageProps()),
        ),
      );
    });
    const cta = view.root.find((n) => n.type === "a" && n.props["data-testid"] === "chat-notfound-new-btn");
    assert.equal(cta.props.href, "/chat?new=1");
    assert.match(textContent(view.toJSON()), /新建对话/);
    assert.match(textContent(view.toJSON()), /查看详情/);
    await act(async () => view.unmount());

    setLocale("en");
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          { initialEntries: ["/chat/1"] },
          h(ChatWorkspaceThreadStage, buildThreadStageProps({ english: true, label: (_zh, en) => en })),
        ),
      );
    });
    const enCta = view.root.find((n) => n.type === "a" && n.props["data-testid"] === "chat-notfound-new-btn");
    assert.equal(enCta.props.href, "/chat?new=1");
    assert.match(textContent(view.toJSON()), /New chat/);
    await act(async () => view.unmount());

    // Non-404 transient error should keep retry flow and not render chat-notfound-new-btn.
    setLocale("zh-CN");
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          { initialEntries: ["/chat/1"] },
          h(
            ChatWorkspaceThreadStage,
            buildThreadStageProps({
              conversation: {
                ...buildThreadStageProps().conversation,
                error: "服务暂时不可用",
                errorDetail: {
                  ...buildThreadStageProps().conversation.errorDetail,
                  code: "INTERNAL_ERROR",
                  status: 500,
                  retryable: true,
                  message: "服务暂时不可用",
                },
              },
            }),
          ),
        ),
      );
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "chat-notfound-new-btn" }).length, 0);
    await act(async () => view.unmount());
  });
});

test("mobile error-recovery and StudySplitPane/ExamWorkspace buttons share ::after 44px vertical hit-area primitive without hardcoded 44px painted height", async () => {
  const [mobileControls, mobileNative, examCss] = await Promise.all([
    readFile(new URL("../src/interview/mobile/mobile-controls.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/mobile/mobile-native.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/exam/exam.css", import.meta.url), "utf8"),
  ]);
  const touchRule = mobileControls.match(
    /\.interview-app :is\(([^)]*\.cp-study-empty-cta[^)]*\.cp-study-empty-secondary[^)]*\.ia-exam-button[^)]*\.cp-error-notice-action[^)]*)\)::after\s*\{([^}]+)\}/,
  );
  assert.ok(touchRule, "expected shared ::after 44px touch-target rule in mobile-controls.css");
  const afterBody = touchRule[2];
  assert.match(afterBody, /content:\s*""/);
  assert.match(afterBody, /position:\s*absolute/);
  assert.match(afterBody, /left:\s*0/);
  assert.match(afterBody, /right:\s*0/);
  assert.match(afterBody, /height:\s*max\(100%,\s*var\(--cp-touch,\s*44px\)\)/);

  const posRule = mobileControls.match(
    /\.interview-app :is\([^)]*\.cp-study-empty-cta[^)]*\.cp-study-empty-secondary[^)]*\.ia-exam-button[^)]*\.cp-error-notice-action[^)]*\)\s*\{([^}]+)\}/,
  );
  assert.ok(posRule, "expected shared position: relative; overflow: visible rule in mobile-controls.css");
  assert.match(posRule[1], /position:\s*relative/);
  assert.match(posRule[1], /overflow:\s*visible/);
  assert.doesNotMatch(posRule[1], /min-height:\s*44px/);

  const errorActionMobile = mobileNative.match(/\.interview-app \.cp-error-notice-action\s*\{([^}]+)\}/)?.[1] ?? "";
  assert.match(errorActionMobile, /min-height:\s*36px/);

  const examBtnRule = examCss.match(/\.interview-app \.ia-exam-button\s*\{([^}]+)\}/)?.[1] ?? "";
  assert.match(examBtnRule, /box-sizing:\s*border-box/);
  assert.match(examBtnRule, /line-height:\s*1\.4/);
});
