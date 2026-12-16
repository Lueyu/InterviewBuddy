import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { AppStateProvider } from "../src/components/AppState.tsx";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import { MobileBottomSheet } from "../src/interview/mobile/MobileBottomSheet.tsx";
import { CodeDiffView } from "../src/interview/exam/CodeDiffView.tsx";
import { ExamConfiguration } from "../src/interview/exam/ExamConfiguration.tsx";
import { ExamReviewPane } from "../src/interview/exam/ExamReviewPane.tsx";
import Questions from "../src/interview/library/Questions.tsx";
import { TaskCenterProvider } from "../src/interview/tasks/TaskCenterContext.tsx";
import { setLocale } from "../src/i18n.ts";

const MOBILE_CSS_PATH = new URL("../src/interview/mobile/mobile-native.css", import.meta.url);

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => {
      map.set(k, String(v));
    },
    removeItem: (k) => {
      map.delete(k);
    },
    clear: () => map.clear(),
  };
}

function setupMobileEnv({ mobile = true, fetchImpl } = {}) {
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
    (async (url) => {
      const path = new URL(String(url), "http://localhost").pathname;
      if (path.endsWith("/settings/overview")) {
        return Response.json({
          account: { display_name: "Brian", email: "brian@example.com" },
          workspace: { id: 1, name: "Personal", slug: "personal", is_demo: false },
          counts: { memory: 4 },
        });
      }
      if (path.endsWith("/study/sessions")) return Response.json({ items: [{ id: 1, title: "RAG 复盘" }] });
      if (path.endsWith("/bank/interview-sets")) return Response.json({ items: [] });
      if (path.endsWith("/bank")) {
        return Response.json({
          total: 2,
          items: [
            { id: 1, short_code: "Q-1", title: "Hybrid RAG 重排延迟权衡", topic: "RAG", difficulty: 4, qtype: "open", source_type: "curated" },
            { id: 2, short_code: "Q-2", title: "Agent 工具退避重试", topic: "Agent", difficulty: 5, qtype: "code", source_type: "curated" },
          ],
          facets: { topics: [{ name: "RAG", count: 1 }, { name: "Agent", count: 1 }] },
        });
      }
      if (path.endsWith("/learning/daily-plan/calendar")) {
        return Response.json({
          today_iso: "2026-12-09",
          deadline: "2026-12-21",
          days_remaining: 12,
          daily_minutes: 60,
          weekly_attainment_pct: 78,
          completed_count: 7,
          total_count: 9,
          overdue_count: 0,
          focus_domains: ["Agent 工具容错"],
          days: [
            { date: "2026-12-08", weekday: 0, weekday_label: "周一", is_today: false, minutes: 30, items: [{ item_key: "i1", title: "RAG 检索练习", kind: "drill", est_minutes: 30, status: "completed" }] },
            { date: "2026-12-09", weekday: 1, weekday_label: "周二", is_today: true, minutes: 45, items: [{ item_key: "i2", title: "Agent 容错复测", kind: "retest", est_minutes: 45, status: "pending" }] },
          ],
        });
      }
      return Response.json({});
    });

  return {
    viewport,
    cleanup() {
      for (const [k, desc] of Object.entries(prev)) {
        if (desc) Object.defineProperty(globalThis, k, desc);
        else delete globalThis[k];
      }
    },
  };
}

test("MobileBottomSheet supports grabber swipe-down dismiss (>76px) and Escape dismissal", async () => {
  const env = setupMobileEnv({ mobile: true });
  let closed = 0;
  try {
    let view;
    await act(async () => {
      view = create(
        h(
          MobileBottomSheet,
          { open: true, onClose: () => (closed += 1), title: "筛选与排序", testId: "test-sheet" },
          h("p", null, "Sheet content"),
        ),
      );
    });

    const handle = view.root.findByProps({ className: "cp-m-sheet-handle-zone" });
    await act(async () => {
      handle.props.onTouchStart({ touches: [{ clientY: 100 }] });
      handle.props.onTouchMove({ touches: [{ clientY: 190 }] });
    });
    await act(async () => {
      handle.props.onTouchEnd();
    });
    assert.equal(closed, 1, "Swipe down >= 76px must close sheet");

    await act(async () => {
      const esc = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
      env.viewport.dispatchEvent(esc);
    });
    assert.equal(closed, 2, "Escape must close open MobileBottomSheet");
  } finally {
    env.cleanup();
  }
});

test("InterviewShell opens mobile contextual More sheet and exposes Search, Theme & Workspace", async () => {
  setLocale("zh-CN");
  const env = setupMobileEnv({ mobile: true });
  try {
    const router = createMemoryRouter(
      [{ path: "/", element: h(InterviewShell), children: [{ path: "chat", element: h("div", null, "Chat") }] }],
      { initialEntries: ["/chat"] },
    );
    let view;
    await act(async () => {
      view = create(h(AppStateProvider, null, h(InterviewAppearance, null, h(RouterProvider, { router }))));
      await Promise.resolve();
    });

    const moreBtn = view.root.findByProps({ "data-testid": "mobile-topbar-more-trigger" });
    assert.ok(view.root.findByProps({ "data-testid": "mobile-topbar-new-chat" }), "Chat topbar exposes New Chat icon");

    await act(async () => {
      moreBtn.props.onClick();
    });
    const sheet = view.root.findByProps({ "data-testid": "mobile-topbar-more-sheet" });
    assert.ok(sheet, "Mobile More BottomSheet must open");
    assert.ok(view.root.findByProps({ "data-testid": "mobile-more-search" }));
    const home = view.root.findByProps({ "data-testid": "mobile-more-fullscreen" });
    assert.equal(home.props["aria-expanded"], false);
    await act(async () => home.props.onClick());
    assert.equal(home.props["aria-expanded"], true);
    assert.match(JSON.stringify(view.toJSON()), /作为网页 App 打开/);
    assert.ok(view.root.findByProps({ "data-testid": "mobile-more-theme" }));
    assert.equal(view.root.findAllByProps({ "data-testid": "mobile-more-workspace" }).length, 0);
    assert.ok(view.root.findByProps({ "data-testid": "mobile-more-settings" }));
    await act(async () => view.unmount());
  } finally {
    env.cleanup();
  }
});

test("Mobile fullscreen follows the page, system exits, rejection and standalone mode", async () => {
  const { MobileFullscreenAction } = await import("../src/interview/mobile/MobileFullscreenAction.tsx");
  setLocale("zh-CN");
  const env = setupMobileEnv();
  const root = document.documentElement;
  let view, closed = 0;
  const change = (element) => {
    document.fullscreenElement = element;
    document.dispatchEvent(new Event("fullscreenchange"));
  };
  const action = () => view.root.findByProps({ "data-testid": "mobile-more-fullscreen" });
  const render = () => act(async () => {
    view = create(h(MobileFullscreenAction, { onClose: () => closed++ }));
  });
  try {
    document.fullscreenEnabled = true;
    let blocked = false;
    root.requestFullscreen = async () => {
      if (blocked) throw new Error("denied");
      change(root);
    };
    document.exitFullscreen = async () => change(null);
    await render();
    assert.match(JSON.stringify(view.toJSON()), /进入全屏/);
    await act(async () => action().props.onClick());
    assert.equal(closed, 1);
    assert.match(JSON.stringify(view.toJSON()), /退出全屏/);
    await act(async () => change(null));
    assert.match(JSON.stringify(view.toJSON()), /进入全屏/);
    await act(async () => change(root));
    await act(async () => action().props.onClick());
    assert.equal(document.fullscreenElement, null);
    assert.equal(closed, 2);
    blocked = true;
    await act(async () => action().props.onClick());
    assert.equal(closed, 2);
    assert.match(JSON.stringify(view.toJSON()), /未能进入全屏/);
    assert.match(JSON.stringify(view.toJSON()), /添加到主屏幕/);
    await act(async () => change({ nodeName: "VIDEO" }));
    assert.equal(view.toJSON(), null);
    await act(async () => view.unmount());
    document.fullscreenElement = null;
    document.fullscreenEnabled = false;
    await render();
    assert.equal(action().props["aria-expanded"], false);
    await act(async () => view.unmount());
    env.viewport.navigator.standalone = true;
    await render();
    assert.equal(view.toJSON(), null);
  } finally {
    await act(async () => view?.unmount());
    env.cleanup();
  }
});

test("ExamConfiguration on <=768px renders Role-Adapted Commute Quick-Test (Voice Mock + 3-Card Retest, zero code builder)", async () => {
  setLocale("zh-CN");
  let postedExamBody = null;
  const submitted = [];
  const env = setupMobileEnv({
    mobile: true,
    fetchImpl: async (url, init) => {
      const path = new URL(String(url), "http://localhost").pathname;
      if (path.endsWith("/exams") && init?.method === "POST") {
        postedExamBody = JSON.parse(String(init.body || "{}"));
        submitted.push(postedExamBody.idempotency_key);
        if (submitted.length === 1) return Response.json({ detail: "Reply uncertain" }, { status: 503 });
        return Response.json({ id: 99, status: "ACTIVE" });
      }
      return Response.json({});
    },
  });
  let voiceOpened = 0;
  try {
    const router = createMemoryRouter(
      [
        {
          path: "/exam",
          element: h(
            TaskCenterProvider,
            null,
            h(ExamConfiguration, { onOpenVoiceMock: () => (voiceOpened += 1) }),
          ),
        },
        { path: "/exam/:examId", element: h("div", null, "Active Exam") },
      ],
      { initialEntries: ["/exam"] },
    );
    let view;
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await Promise.resolve();
    });

    const stage = view.root.findByProps({ "data-testid": "mobile-commute-exam-stage" });
    assert.ok(stage, "Mobile ExamConfiguration must render commute quick-test stage");
    const meta = stage.findAllByProps({ className: "cp-m-card-mono cp-tabular" })[0].children.join("");
    const voiceBtn = view.root.findByProps({ "data-testid": "mobile-start-voice-mock-btn" });
    await act(async () => {
      voiceBtn.props.onClick();
    });
    assert.equal(voiceOpened, 1, "Tapping voice mock CTA opens full-screen blind voice mock");

    const flashBtn = view.root.findByProps({ "data-testid": "mobile-start-flashcard-exam-btn" });
    await act(async () => {
      await flashBtn.props.onClick();
    });
    assert.ok(postedExamBody, "Tapping 3-card quick retest posts an exam");
    assert.ok(submitted[0]);
    assert.equal(submitted.length, 1);
    await act(async () => { await flashBtn.props.onClick(); });
    assert.deepEqual(submitted, [submitted[0], submitted[0]], "retrying a lost response resumes one paper");
    assert.equal(postedExamBody.question_count, 3);
    assert.equal(meta, `3 题 · ${postedExamBody.duration_minutes} 分钟`);
    assert.equal(postedExamBody.duration_minutes, postedExamBody.interview_agent.duration_minutes);
    assert.equal(postedExamBody.interview_agent.question_types.includes("code"), false, "Mobile flashcard retest must exclude code format");
  } finally {
    env.cleanup();
  }
});

test("ExamReviewPane on <=768px drills into full-height Mobile Question Detail and dispatches rubric follow-up (Q9 C + Q14 A)", async () => {
  setLocale("zh-CN");
  const env = setupMobileEnv({ mobile: true });
  const asked = [];
  const report = {
    id: 42,
    title: "Agent 系统架构诊断考",
    status: "COMPLETED",
    kind: "official",
    questions: [
      {
        order_no: 1,
        short_code: "Q-42-1",
        title: "实现带 Jitter 的指数退避异步重试装饰器",
        answer_format: "code",
        code_language: "python",
        skill: "Agent 工具容错",
        reference_answer: "except TransientError:\n    await sleep(delay + jitter)",
        answer: {
          verdict: "WRONG",
          points: 4,
          max_points: 10,
          submitted_answer: "except Exception:\n    await sleep(2 ** attempt)",
          feedback: {
            advice: "需区分可重试错误并增加 Jitter",
            missed_points: ["错误分类短路", "Jitter 抖动"],
            criterion_scores: [
              { criterion_id: "c1", title: "错误分类与短路", score: 0, max_score: 5, reasoning_summary: "捕获了顶层 Exception" },
            ],
          },
        },
      },
    ],
  };

  try {
    const router = createMemoryRouter(
      [
        {
          path: "/exam/42/report",
          element: h(ExamReviewPane, {
            examId: 42,
            initialReport: report,
            onAskQuestion: (payload) => asked.push(payload),
          }),
        },
      ],
      { initialEntries: ["/exam/42/report"] },
    );
    let view;
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await Promise.resolve();
    });

    // Click question card -> opens dedicated Mobile Question Detail sheet (Q9 C), NOT inline accordion
    const cardHead = view.root.findByProps({ "data-testid": "review-question-card-1" }).findByProps({ role: "button" });
    await act(async () => {
      cardHead.props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "review-question-accordion-1" }).length, 0);
    const detailSheet = view.root.findByProps({ "data-testid": "mobile-question-detail-1" });
    assert.ok(detailSheet, "Mobile tapping question card must open dedicated Question Detail sheet");

    // Click per-rubric follow-up -> dispatches rubric payload & closes detail sheet (Q14 A)
    const rubricBtn = view.root.findByProps({ "data-testid": "mobile-ask-rubric-1-c1" });
    await act(async () => {
      rubricBtn.props.onClick();
    });
    assert.equal(asked.length, 1);
    assert.equal(asked[0].rubricCriterion, "错误分类与短路");
    assert.equal(view.root.findAllByProps({ "data-testid": "mobile-question-detail-1" }).length, 0);
  } finally {
    env.cleanup();
  }
});

test("Code review separates a prose reference and preserves entire long submissions", async () => {
  setLocale("zh-CN");
  const env = setupMobileEnv({ mobile: true });
  const reference = "<p>使用 OrderedDict 实现。<br>当 capacity &lt;= 0 时拒绝写入。</p>";
  const prose = "使用 OrderedDict 实现。\n当 capacity <= 0 时拒绝写入。";
  const prefix = Array.from({ length: 250 }, (_, i) => "print(" + i + ")").join("\n");
  try {
    for (const [mine, ref, text] of [
      ["class LRUCache:\n\n    pass", reference, prose],
      [prefix + "\nreturn 1", prefix + "\nreturn 2", prefix + "\nreturn 2"],
      ["let value: Set<T>;", "<p>let result: Set&lt;T&gt;;</p>", "let result: Set<T>;"],
    ]) {
      let view;
      await act(async () => { view = create(h(CodeDiffView, { myCode: mine, referenceCode: ref })); });
      const panes = view.root.findAllByType("pre");
      assert.deepEqual(panes.map(p => p.findByType("code").children.join("")), [mine, text]);
      assert.equal(view.root.findAllByProps({ className: "cp-code-diff-stat cp-tabular" }).length, 0);
      assert.equal(view.root.findAllByProps({ className: "cp-code-diff-unified" }).length, 0);
      assert.ok(!JSON.stringify(view.toJSON()).includes("与参考实现无行级差异"));
      await act(async () => view.unmount());
    }
  } finally {
    env.cleanup();
  }
});

test("CodeDiffView toggles Changes-only unified diff cleanly", async () => {
  setLocale("zh-CN");
  const env = setupMobileEnv({ mobile: true });
  try {
    let view;
    await act(async () => {
      view = create(
        h(CodeDiffView, {
          myCode: "line1\noldLine\nline3",
          referenceCode: "line1\nnewLine\nline3",
          language: "python",
        }),
      );
    });
    const allRowsBefore = view.root.findAll((n) => typeof n.props?.className === "string" && n.props.className.startsWith("cp-diff-row"));
    assert.equal(allRowsBefore.length, 4);

    const toggle = view.root.findByProps({ "data-testid": "diff-only-changes-toggle" });
    await act(async () => {
      toggle.props.onClick();
    });
    const rowsAfter = view.root.findAll((n) => typeof n.props?.className === "string" && n.props.className.startsWith("cp-diff-row"));
    assert.equal(rowsAfter.length, 2, "Changes-only toggle must hide unchanged context lines");
  } finally {
    env.cleanup();
  }
});

test("Questions opens Mobile Multi-Dim Filter Sheet on <=768px", async () => {
  const env = setupMobileEnv({ mobile: true });
  try {
    const router = createMemoryRouter([{ path: "/library/questions", element: h(Questions) }], {
      initialEntries: ["/library/questions"],
    });
    let view;
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });

    const trigger = view.root.findByProps({ "data-testid": "mobile-questions-filter-trigger" });
    await act(async () => {
      trigger.props.onClick();
    });
    const sheet = view.root.findByProps({ "data-testid": "mobile-questions-filter-sheet" });
    assert.ok(sheet);
    const option = (label) => sheet.findAllByType("button").find(b => b.children.join("") === label);
    assert.equal(option("L4").props["aria-pressed"], false);
    await act(async () => option("L4").props.onClick());
    assert.equal(option("L4").props["aria-pressed"], true);
    await act(async () => option("重置").props.onClick());
    assert.equal(option("L4").props["aria-pressed"], false);
  } finally {
    env.cleanup();
  }
});

test("history drawer fits compact button faces inside separate touch targets, including landscape", async () => {
  const css = await readFile(MOBILE_CSS_PATH, "utf8");
  const drawer = css.slice(css.indexOf(".interview-app .ia-drawer {"));
  const buttons = drawer.match(/\.ia-drawer :is\(\.ia-drawer-close, \.ia-new, \.cp-m-drawer-quick-btn, \.ia-signout\) \{([^]+?)\n  \}/)?.[1] ?? "";
  assert.match(buttons, /min-width:\s*var\(--cp-touch\)/);
  assert.match(buttons, /min-height:\s*var\(--cp-touch\)/);
  assert.match(buttons, /border-block-width:\s*var\(--trim\)/);
  assert.match(buttons, /background-clip:\s*padding-box/);
  assert.match(buttons, /&:hover\s*\{[^}]*border-color:\s*transparent/);
  assert.match(drawer, /\.ia-drawer-close\s*\{[^}]*--visible:\s*var\(--cp-tab-height\)[^}]*border-width:\s*var\(--trim\)/);
  assert.match(drawer, /\.ia-new\s*\{[^}]*--visible:\s*var\(--cp-primary-height\)/);
  assert.match(drawer, /@media \(max-height:\s*500px\)\s*\{\s*\.interview-app \.ia-drawer\s*\{[^}]*safe-area-inset-bottom/);
});

test("voice and written resume cards give the title a column and keep the shared phone hit area", async () => {
  const css = await readFile(MOBILE_CSS_PATH, "utf8");
  const controls = await readFile(new URL("../src/interview/mobile/mobile-controls.css", import.meta.url), "utf8");
  const card = css.split(".interview-app .cp-active-frozen-exam-card {")[1]?.split("\n  }")[0] ?? "";
  assert.match(card, /grid-template-columns:\s*minmax\(0, 1fr\) fit-content\(45%\)/);
  assert.match(card, /\.ib-v5-hub-toolbar\s*\{[^}]*grid-area:\s*1 \/ 2 \/ 3 \/ 3/);
  assert.match(card, /\.ib-v5-section-sub\s*\{[^}]*grid-column:\s*1 \/ -1/);
  assert.match(card, /\.ib-v5-btn\s*\{[^}]*white-space:\s*normal/);
  assert.match(card, /\.ib-v5-btn\s*\{[^}]*text-wrap:\s*balance/, "avoid a line with only the arrow");
  const button = controls.split(".cp-active-frozen-exam-card .ib-v5-btn")[1]?.split("}")[0] ?? "";
  assert.match(button, /--cp-primary-height/);
  assert.match(button, /min-height:\s*var\(--cp-touch\)/);
  assert.match(button, /background-clip:\s*padding-box/);
});

test("both mobile preference sheets keep compact tabs inside independent touch targets", async () => {
  const css = await readFile(MOBILE_CSS_PATH, "utf8");
  const shared = css.split(":is(.ib-v33-mob-seg, .cp-m-more-pref-seg) button {")[1]?.split("\n  }")[0] ?? "";
  assert.match(shared, /min-width:\s*var\(--cp-touch\)/);
  assert.match(shared, /min-height:\s*var\(--cp-touch\)/);
  assert.match(shared, /&\.is-active::before\s*\{[^}]*pointer-events:\s*none/);
  assert.match(shared, /inset:\s*calc\(\(var\(--cp-touch\) - var\(--cp-tab-height\)\) \/ 2\) 0/);
});

test("multiline controls reserve whole text rows inside their scrollable viewport", async () => {
  const css = await readFile(new URL("../src/interview/mobile/mobile-controls.css", import.meta.url), "utf8");
  // The later .ia-chat :is(input:not(...):not(...), select, textarea) has specificity 0,3,1.
  assert.match(css, /\.interview-app :is\(\s*\.ia-chat \.cp-debrief-modal-card \.cp-debrief-panel,/);
  const rule = css.match(/\.cp-ob-section\) textarea\s*\{([^{}]+)/)?.[1] ?? "";
  assert.match(rule, /box-sizing:\s*border-box/);
  assert.match(rule, /padding:\s*0;/);
  assert.match(rule, /border:\s*var\(--cp-transcript-inset\) solid transparent/);
  const line = Number(rule.match(/line-height:\s*([\d.]+);/)?.[1]) * 16;
  assert.equal(line, 22);
  const rows = [...css.matchAll(/:root\s*\{([^{}]+)\}/g)].flatMap(([, vars]) => {
    const height = Number(vars.match(/--cp-transcript-height:\s*(\d+)px/)?.[1]);
    if (!height) return [];
    const inset = Number(vars.match(/--cp-transcript-inset:\s*(\d+)px/)?.[1]);
    return [[height, (height - 2 * inset) / line]];
  });
  assert.deepEqual(rows.sort(([a], [b]) => a - b), [[80, 3], [96, 4], [112, 4]]);
});

test("chat practice actions keep the phone touch area around short button faces", async () => {
  const css = await readFile(new URL("../src/interview/mobile/mobile-controls.css", import.meta.url), "utf8");
  const rules = css.slice(css.indexOf(".ia-chat-content :is(.ib-v5-btn, .ib-v5-quiet-link)"));
  assert.match(rules, /min-height:\s*var\(--cp-touch,\s*44px\)/);
  assert.match(rules, /min-width:\s*var\(--cp-touch,\s*44px\)/);
  assert.match(rules, /--cp-tab-height/);
  assert.match(rules, /--cp-primary-height/);
  assert.match(rules, /background-clip:\s*padding-box/);
  assert.match(rules, /:hover\s*\{\s*border-color:\s*transparent/);
});

test("onboarding gives one industry the whole row and uses the shared phone control sizes", async () => {
  const [mobile, wizard, sizes] = await Promise.all([
    readFile(MOBILE_CSS_PATH, "utf8"),
    readFile(new URL("../src/interview/onboarding/onboarding.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/mobile/mobile-controls.css", import.meta.url), "utf8"),
  ]);
  assert.doesNotMatch(mobile, /\.cp-ob-industry-grid\s*\{/);
  assert.match(wizard, /\.cp-ob-industry-card:only-child\s*\{[^}]*grid-column:\s*1\s*\/\s*-1/);
  assert.match(wizard, /@media \(max-width: 768px\)[\s\S]*\.cp-ob-pillar-card\s*\{[^}]*padding: 14px/);
  assert.match(sizes, /\.cp-ob-section input\.cp-auth-input[^{}]*\{[^}]*var\(--cp-field-height\)/);
  assert.match(sizes, /\.cp-ob-page \.cp-ob-chip[^{}]*\{[^}]*var\(--cp-tab-height\)/);
  assert.match(sizes, /\.cp-ob-section\) textarea\s*\{[^}]*var\(--cp-transcript-height\)/);
});

test("mobile-native.css enforces anti-zoom 16px inputs, >=44px touch targets, 56px docked podcast bar, keyboard hiding, and zero duplicate drawer nav", async () => {
  const css = await readFile(MOBILE_CSS_PATH, "utf8");
  assert.match(css, /font-size:\s*16px;/, "Inputs must use 16px on mobile to prevent iOS Safari zoom");
  assert.match(css, /min-height:\s*44px;/, "Mobile touch targets must be >= 44px");
  assert.match(css, /overflow-x:\s*clip;/, "Must clip accidental horizontal overflow");
  assert.match(css, /\.ia-drawer-nav\s*\{\s*display:\s*none;/, "Must eliminate redundant 4-tab nav inside mobile drawer");
  assert.match(css, /data-cp-mobile-keyboard="open"/, "Must auto-hide bottom tab bar and mini podcast bar when soft keyboard opens");
  assert.match(css, /\.podcast-mini\s*\{[^}]*height:\s*56px;/, "Must dock global mini podcast bar at 56px above bottom tab bar");
});

test("wide chat tables scroll locally with an opaque, bounded row heading", async () => {
  const css = await readFile(MOBILE_CSS_PATH, "utf8");
  const prose = await readFile(new URL("../src/interview/kit/unifiedProse.css", import.meta.url), "utf8");
  assert.match(prose, /\.cp-prose-table-wrap\s*\{[^}]*overflow-x:\s*auto/);
  const heading = css.match(/\.cp-prose-table [^{]*:first-child:nth-last-child\(n\+3\)\s*\{([^}]+)\}/)?.[1] ?? "";
  assert.match(heading, /position:\s*sticky/);
  assert.match(heading, /inset-inline-start:\s*0/);
  assert.match(heading, /max-width:\s*min\([^)]*vw\)/);
  assert.match(heading, /background:\s*var\(--bg-canvas\)/);
  assert.match(css, /\.cp-prose-table [^{]*code\s*\{[^}]*font-size:\s*\.92em/);
});

test("mobile deck and public carousel keep their tiny visual dots inside stable touch targets", async () => {
  const css = await readFile(new URL("../src/interview/mobile/mobile-native.css", import.meta.url), "utf8");
  const home = await readFile(new URL("../src/public/public.css", import.meta.url), "utf8");
  const kit = await readFile(new URL("../src/interview/kit/kit.css", import.meta.url), "utf8");
  for (const [source, selector] of [[css, ".cp-m-swipe-dot"], [home, ".ib-tw-dot"]]) {
    const rule = source.split(selector + " {")[1].split("}")[0];
    assert.match(rule, /width:\s*44px/);
    assert.match(rule, /height:\s*44px/);
    assert.ok(source.includes(selector + "::before"));
  }
  assert.match(home, /\.ib-tw-measure\s*\{[^}]*visibility:\s*hidden/);
  assert.match(kit, /\.cp-dialog-panel\s*\{[^}]*max-height:[^}]*overflow-y:\s*auto/);
  assert.match(css, /\.cp-dialog-actions [^{]+\{[^}]*min-height:\s*44px/);
});
