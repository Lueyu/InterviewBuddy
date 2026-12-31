import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h, useState } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, MemoryRouter, RouterProvider } from "react-router-dom";
import { api, workspaceStorageKey } from "../src/api/client.ts";
import { getLocale, setLocale } from "../src/i18n.ts";
import ChatWorkspace from "../src/interview/chat/ChatWorkspace.tsx";
import Composer from "../src/interview/chat/Composer.tsx";
import { ContextInspector } from "../src/interview/chat/ContextInspector.tsx";
import MockInterviewGuide from "../src/interview/chat/MockInterviewGuide.tsx";
import { ReplyMoreMenu } from "../src/interview/chat/ReplyMoreMenu.tsx";
import { useConversation } from "../src/interview/chat/useConversation.ts";

const CHAT_CSS_PATH = new URL("../src/interview/chat/chat.css", import.meta.url);
const INSPECTOR_PATH = new URL("../src/interview/chat/ContextInspector.tsx", import.meta.url);
const COMPOSER_PATH = new URL("../src/interview/chat/Composer.tsx", import.meta.url);
const MOCK_GUIDE_PATH = new URL("../src/interview/chat/MockInterviewGuide.tsx", import.meta.url);
const WORKSPACE_PATH = new URL("../src/interview/chat/ChatWorkspace.tsx", import.meta.url);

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
    getItem(key) {
      return map.has(key) ? map.get(key) : null;
    },
    setItem(key, value) {
      map.set(key, String(value));
    },
    removeItem(key) {
      map.delete(key);
    },
    clear() {
      map.clear();
    },
    _map: map,
  };
}

class FocusableElement {
  isConnected = true;
  focused = false;
  focus() {
    this.focused = true;
    globalThis.document.activeElement = this;
  }
}

function setupEnv({ initialStorage = {}, mobileOverlay = false } = {}) {
  const previousLocale = getLocale();
  const prevDescriptors = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    HTMLElement: Object.getOwnPropertyDescriptor(globalThis, "HTMLElement"),
  };

  const localStorage = createMemoryStorage(initialStorage);
  const viewport = Object.assign(new EventTarget(), {
    localStorage,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: (query) =>
      Object.assign(new EventTarget(), {
        matches: mobileOverlay && /max-width:\s*(1120|768)px/.test(String(query)),
      }),
    getComputedStyle: () => ({ lineHeight: "22px" }),
  });

  Object.defineProperty(globalThis, "window", { value: viewport, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "HTMLElement", { value: FocusableElement, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: {
      activeElement: null,
      documentElement: { lang: "zh-CN", dataset: {} },
    },
    configurable: true,
    writable: true,
  });

  const cleanup = () => {
    setLocale(previousLocale);
    for (const [key, desc] of Object.entries(prevDescriptors)) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  };

  return { viewport, localStorage, cleanup };
}

function findButtonByText(root, pattern) {
  const regex = pattern instanceof RegExp ? pattern : new RegExp(pattern);
  return root.findAllByType("button").find((btn) => regex.test(textContent(btn)));
}

function findAllByClass(root, className) {
  return root.findAll((node) => {
    const cls = String(node.props?.className ?? "");
    return cls.split(/\s+/).includes(className);
  });
}

function makeDashboardFixture() {
  return {
    workspace: { id: 1, slug: "personal", name: "Personal", target_role: "AI Agent Engineer", target_level: "L5", is_demo: false },
    stats: { evidence_total: 6, pending_skills: 2, today_tasks: 2, pending_imports: 0 },
    gap: 1.2,
    domains: [
      { key: "rag", name: "RAG Architecture", weight_pct: 30, target_level: 4, level: 2, status: "BELOW_TARGET", confidence: 0.7, evidence_coverage: 0.6 },
    ],
    today_tasks: [
      { id: 101, title: "Review RAG chunking tradeoffs", kind: "practice", est_minutes: 15, status: "TODO" },
      { id: 102, title: "System design cache invalidation", kind: "practice", est_minutes: 20, status: "TODO" },
    ],
    pending_imports: [],
    recent_activity: [
      { id: 11, title: "Agent Tool Calling Drill", kind: "exam", score: 86 },
    ],
  };
}

// ============================================================================
// 2. Clean 80% default Chat canvas & on-demand MockInterviewGuide reveal
// ============================================================================

test("Phone replies keep accessible copy, listen and feedback controls (with note unified to topbar) and group coach actions under More", async () => {
  const env = setupEnv({ mobileOverlay: true });
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/study/sessions/9")) return Response.json({
      id: 9, status: "active", context: {}, title: "检索",
      messages: [{ id: 51, request_id: "r1", role: "assistant", agent_role: "coach",
        status: "completed", content: "建立倒排索引。", attempt: 1 }],
    });
    return Response.json(path.endsWith("/dashboard") ? makeDashboardFixture() : { items: [] });
  };
  const router = createMemoryRouter([{ path: "/chat/:sessionId", element: h(ChatWorkspace) }], {
    initialEntries: ["/chat/9"],
  });
  let view;
  try {
    setLocale("zh-CN");
    await act(async () => { view = create(h(RouterProvider, { router })); });
    const footer = view.root.findByProps({ className: "ia-minimal-reply-footer" });
    assert.equal(footer.props["data-mobile"], true);
    for (const name of ["复制", "朗读", "有帮助", "待改进", "更多操作"]) {
      assert.equal(footer.findByProps({ "aria-label": name }).type, "button");
    }
    assert.equal(footer.findAllByProps({ "data-testid": "message-retake-btn-51" }).length, 0);
    assert.equal(footer.findAllByProps({ "data-testid": "message-mute-coach-btn-51" }).length, 0);
    const trigger = footer.findByProps({ "aria-label": "更多操作" });
    await act(async () => trigger.props.onClick());
    const items = footer.findAllByProps({ role: "menuitem" });
    assert.equal(items.length, 2);
    await act(async () => items[0].props.onClick());
    assert.equal(trigger.props["aria-expanded"], false);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("ReplyMoreMenu exposes only practice/quiz actions when onSelect is provided", async () => {
  const env = setupEnv({ mobileOverlay: true });
  const calls = [];
  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(ReplyMoreMenu, { onSelect: (action) => calls.push(action) }));
    });
    const trigger = view.root.findByProps({ "aria-label": "More actions" });
    await act(async () => trigger.props.onClick());
    const items = view.root.findAllByProps({ role: "menuitem" });
    assert.equal(items.length, 2);
    await act(async () => items[1].props.onClick());
    assert.deepEqual(calls, ["quiz"]);
    assert.equal(trigger.props["aria-expanded"], false);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("Phone chat hides bottom quick-pill row, shows calm voice-companion CTA only when idle, and expands composer for a draft or skill", async () => {
  const env = setupEnv({ mobileOverlay: true });
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    return Response.json(path.endsWith("/dashboard") ? makeDashboardFixture() : { items: [] });
  };
  const router = createMemoryRouter(
    [
      { path: "/chat", element: h(ChatWorkspace) },
      { path: "/voice", element: h("div", { "data-testid": "voice-companion-route" }, "Voice") },
    ],
    { initialEntries: ["/chat"] },
  );
  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });
    const get = (id) => view.root.findByProps({ "data-testid": id });
    const compact = () => view.root.findByProps({ "data-tour-id": "composer" }).props["data-idle-mobile"];
    assert.equal(view.root.findAllByProps({ "data-testid": "empty-hero-core-skills" }).length, 0);
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-voice-companion-btn" }).length, 1);
    assert.equal(get("chat-fountain-pen-doodle").props.viewBox, "0 0 112 46");
    assert.equal(compact(), true);
    const type = async (value) => act(async () => {
      const field = { value, selectionStart: value.length };
      view.root.findByType("textarea").props.onChange({ target: field, currentTarget: field });
    });
    await type("请追问项目");
    assert.equal(compact(), undefined);
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-voice-companion-btn" }).length, 0);
    await type("");
    assert.equal(compact(), true);
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-voice-companion-btn" }).length, 1);
    await act(async () => get("composer-skills-trigger").props.onClick());
    const grillOption = view.root.findByProps({ "data-skill-id": "grill" });
    await act(async () => grillOption.props.onClick());
    assert.equal(compact(), undefined);
    assert.match(textContent(get("composer-active-skill-pill")), /项目深度追问|Grill/);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("Blank /chat hides MockInterviewGuide and bottom pill row by default, mounts /grill via Composer skill launcher, and reveals MockInterviewGuide via ?skill=mock", async () => {
  const env = setupEnv();
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/dashboard")) return Response.json(makeDashboardFixture());
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      { path: "/chat", element: h(ChatWorkspace) },
      { path: "/voice", element: h("div", { "data-testid": "voice-companion-route" }, "Voice") },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    // Blank /chat must NOT dump MockInterviewGuide intro card or bottom quick-pill row
    assert.equal(view.root.findAllByType(MockInterviewGuide).length, 0, "Blank /chat must not mount MockInterviewGuide by default");
    assert.equal(view.root.findAllByProps({ "data-testid": "minimal-chat-hero" }).length, 1, "Blank /chat should render minimal hero");
    assert.equal(view.root.findAllByProps({ "data-testid": "empty-hero-core-skills" }).length, 0, "Blank /chat must not render retired bottom quick-pill row");
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-voice-companion-btn" }).length, 1, "Idle blank /chat composer should offer calm Voice Companion CTA");
    assert.equal(view.root.findAllByType("textarea").length, 1, "Blank /chat should render exactly one textarea");

    // Mount /grill skill via [/ 技能] launcher -> mounts /grill skill pill with quick params in Composer
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-skills-trigger" }).props.onClick();
    });
    const grillBar = view.root.findByProps({ "data-skill-id": "grill" });
    assert.ok(grillBar, "Expected /grill skill option in launcher");
    await act(async () => {
      grillBar.props.onClick();
    });
    assert.match(textContent(view.root.findByProps({ "data-testid": "composer-active-skill-pill" })), /项目深度追问|Grill/);
    assert.equal(view.root.findAllByProps({ "data-testid": "skill-param-mode" }).length, 1);
    assert.equal(view.root.findAllByType("textarea").length, 1, "Mounting /grill skill must keep only one textarea");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }

  // Deep link /chat?skill=mock displays MockInterviewGuide immediately
  const skillEnv = setupEnv();
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/dashboard")) return Response.json(makeDashboardFixture());
    return Response.json({ items: [] });
  };
  const skillRouter = createMemoryRouter(
    [{ path: "/chat", element: h(ChatWorkspace) }],
    { initialEntries: ["/chat?skill=mock"] },
  );
  let skillView;
  try {
    setLocale("zh-CN");
    await act(async () => {
      skillView = create(h(RouterProvider, { router: skillRouter }));
    });
    assert.equal(skillView.root.findAllByType(MockInterviewGuide).length, 1, "?skill=mock must display MockInterviewGuide");
  } finally {
    if (skillView) await act(async () => skillView.unmount());
    skillRouter.dispose();
    skillEnv.cleanup();
  }
});

// ============================================================================
// 3. Composer v5 [+ Add Context] & [/ 技能] 11-Skill Bar Launcher + Exam Toggle
// ============================================================================

test("Composer v5 separates [+ Add Context] and [/ 技能] 11-Skill bar launcher with zero clutter row, mounts /exam quick params, and toggles inline Exam config", async () => {
  const env = setupEnv();
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/dashboard")) return Response.json(makeDashboardFixture());
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        path: "/chat",
        element: h(ChatWorkspace, {
          renderExamConfig: () => h("div", { "data-testid": "inline-exam-capsule" }, "Mock Exam Builder"),
        }),
      },
      { path: "/settings", element: h("div", null, "Settings") },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    // Click [+ 添加上下文] -> opens Add Context popover with multimodal status bar
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-plus-trigger" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-add-context-popover" }).length, 1);
    assert.equal(view.root.findAllByProps({ "data-testid": "add-context-multimodal-bar" }).length, 1);

    // Click [/ 技能] -> swaps to Core 5 (+ pack skills if loaded) single-column horizontal bar popover with ZERO .ia-minimal-secondary-row
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-skills-trigger" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-add-context-popover" }).length, 0);
    const skillPopover = view.root.findByProps({ "data-testid": "composer-trigger-popover" });
    assert.equal(
      skillPopover.findAll((n) => Boolean(n.props?.["data-skill-id"])).length,
      8,
      "Skill launcher must display Core 5 + /learn + /writing-skills + /pack built-in skills",
    );
    assert.equal(
      skillPopover.findAllByProps({ "data-testid": "composer-tool-study" }).length,
      1,
      "Skill launcher must offer zero-latency /study workbench summon",
    );
    assert.equal(findAllByClass(skillPopover, "ia-minimal-secondary-row").length, 0, "Zero bottom secondary clutter row");

    // Pick /exam -> mounts active skill pill + quick params, and exam form button toggles inline Exam Config
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-capsule" }).length, 0);
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-tool-exam" }).props.onClick();
    });
    assert.match(textContent(view.root.findByProps({ "data-testid": "composer-active-skill-pill" })), /AI 实时出卷/);
    assert.equal(view.root.findAllByProps({ "data-testid": "skill-param-count" }).length, 1);

    await act(async () => {
      view.root.findByProps({ "data-testid": "skill-open-exam-panel" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-capsule" }).length, 1);
    await act(async () => {
      view.root.findByProps({ "data-testid": "skill-open-exam-panel" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "inline-exam-capsule" }).length, 0);

    // Multi-skill popover stays open after picking /exam; Done closes it, trigger reopens, Escape dismisses
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-trigger-popover" }).length, 1);
    await act(async () => {
      view.root.findByProps({ "data-testid": "skill-popover-done" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-trigger-popover" }).length, 0);
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-skills-trigger" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-trigger-popover" }).length, 1);
    await act(async () => {
      env.viewport.dispatchEvent(Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" }));
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-trigger-popover" }).length, 0, "Escape must close skill popover");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

// ============================================================================
// 4. ContextInspector: Pure 2-Tab (Prompt Assembly + Trace), Evict, Escape, Focus Restore
// ============================================================================

test("ContextInspector renders pure 2-tab Prompt Assembly & Execution Trace, evicts memory via DELETE /memory/{id}, guards drag-out backdrop, handles Escape, and restores overlay focus", async () => {
  const env = setupEnv({ mobileOverlay: true });
  const triggerBtn = new FocusableElement();
  globalThis.document.activeElement = triggerBtn;

  const deletedMemoryPaths = [];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.includes("/memory/") && (options.method || "GET").toUpperCase() === "DELETE") {
      deletedMemoryPaths.push(path);
      return Response.json({ ok: true });
    }
    return Response.json({ items: [] });
  };

  let currentTab = "prompt";
  let isOpen = true;
  let closeCalls = 0;

  const sampleMessage = {
    id: 42,
    role: "assistant",
    agent_role: "coach",
    request_id: "req-42",
    content: "## Retrieval Tradeoffs\n\nHybrid search improves recall.",
    status: "completed",
    attempt: 1,
    action: "explain",
    model: "gpt-4.1-mini",
    sources: [{ kind: "repo", id: 1, label: "retriever.py", text: "BM25 + dense vector fusion" }],
    trace: {
      stage: "completed",
      model: "gpt-4.1-mini",
      totalMs: 1420,
      prefix_cache: { prompt_tokens: 1800, cached_tokens: 1200, cache_hit_rate: 0.67 },
      prompt_assembly_snapshot: {
        total_tokens: 1850,
        prefix_cache_tokens: 1200,
        prefix_sha256: "abcdef1234567890",
        turn_profile: "single_question_conceptual",
        layer0_blocks: [
          { kind: "base_system_prompt", label: "核心系统角色与安全契约", tokens: 900, cache_stable: true },
          { kind: "core_identity_rules", label: "核心身份与常驻规则", tokens: 300, cache_stable: true },
        ],
        layer1_injected: [
          { kind: "semantic_memory", label: "相关记忆 · UserFact: Targeting Staff AI Engineer", tokens: 120, score: 0.88, source_id: "10", tier: "long_term", mtype: "UserFact" },
        ],
        layer2_available_tools: ["get_study_plan_status", "get_project_dossier"],
        layer2_tool_pulls: [],
        skipped_blocks: [
          { kind: "study_plan", label: "每日学习计划", reason: "single_question_turn_gated", saved_tokens: 460, source_id: "study_plan" },
        ],
      },
      steps: [
        { label: "Retrieve context", stage: "retrieving", durationMs: 320 },
        { label: "Draft answer", stage: "generating", durationMs: 1100 },
      ],
    },
  };

  const renderInspector = () =>
    h(
      MemoryRouter,
      null,
      h(ContextInspector, {
        open: isOpen,
        tab: currentTab,
        onTabChange: (next) => {
          currentTab = next;
          view.update(renderInspector());
        },
        onClose: () => {
          closeCalls += 1;
          isOpen = false;
          view.update(renderInspector());
        },
        inspectedMessage: sampleMessage,
      }),
    );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(renderInspector());
    });

    // Pure 2 tabs ONLY: Prompt Assembly & Execution Trace
    const radios = view.root.findAllByProps({ role: "radio" });
    assert.equal(radios.length, 2, "ContextInspector must render strictly 2 tabs (Prompt + Trace)");
    assert.match(textContent(radios[0]), /Prompt 拼装明细/);
    assert.match(textContent(radios[1]), /执行轨迹/);

    // Prompt Assembly tab displays Layer 0 cache, Layer 1 memory + Evict button, and skipped Study Plan
    const promptText = textContent(view.toJSON());
    assert.match(promptText, /1850 tok/);
    assert.match(promptText, /Targeting Staff AI Engineer/);
    assert.match(promptText, /按意图智能跳过项/);
    assert.match(promptText, /每日学习计划/);

    // One-click Evict invokes DELETE /memory/10
    const evictBtn = view.root.findByProps({ "data-testid": "evict-memory-10" });
    await act(async () => {
      await evictBtn.props.onClick();
    });
    assert.equal(deletedMemoryPaths.length, 1);
    assert.ok(deletedMemoryPaths[0].endsWith("/memory/10"));

    // Switch to Execution Trace tab
    await act(async () => {
      radios[1].props.onClick();
    });
    const traceText = textContent(view.toJSON());
    assert.match(traceText, /#42/);
    assert.match(traceText, /gpt-4\.1-mini/);
    assert.match(traceText, /Retrieve context/);
    assert.match(traceText, /1\.42s|1420/);
    const settingsLink = view.root.findAllByType("a").find((a) => String(a.props.href ?? "") === "/settings?tab=diagnostics");
    assert.ok(settingsLink, "Trace tab must link to /settings?tab=diagnostics Runtime Diagnostics & OTel Trace");

    // Bilingual en mode has zero CJK
    await act(async () => {
      setLocale("en");
    });
    const enInspector = textContent(view.toJSON());
    assert.match(enInspector, /Prompt Assembly/);
    assert.match(enInspector, /Execution Trace/);
    assert.equal(/[\u4e00-\u9fff]/.test(enInspector), false, `Found CJK in English ContextInspector: ${enInspector}`);

    // Drag-out on backdrop must NOT close
    const backdrop = view.root.findByProps({ className: "ia-inspector-backdrop" });
    const fakeBackdrop = {};
    const fakeInner = {};
    await act(async () => {
      backdrop.props.onMouseDown({ target: fakeInner, currentTarget: fakeBackdrop });
      backdrop.props.onClick({ target: fakeBackdrop, currentTarget: fakeBackdrop });
    });
    assert.equal(closeCalls, 0, "Drag-out onto backdrop must not close ContextInspector");

    // Ignored Escape (isComposing / defaultPrevented) must NOT close
    await act(async () => {
      env.viewport.dispatchEvent(Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape", isComposing: true }));
    });
    assert.equal(closeCalls, 0);

    // Real Escape closes ContextInspector and restores focus to triggerBtn in mobile overlay
    await act(async () => {
      env.viewport.dispatchEvent(Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" }));
    });
    assert.equal(closeCalls, 1);
    assert.equal(view.toJSON(), null);
    assert.equal(triggerBtn.focused, true, "Closing mobile/tablet overlay inspector must restore previous focus");
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

// ============================================================================
// 5. Assistant trust layer & AIThinkingOrb + SSE trace accumulation
// ============================================================================

test("Assistant reply renders collapsed trust bar opening inspector tabs and AIThinkingOrb while generating", async () => {
  const env = setupEnv();
  const sseChunks = [
    'data: {"id":52,"status":"generating","content":"Thinking...","model":"gpt-4.1","attempt":1,"error":null,"stage":"检索知识库","reasoning":"Inspecting RAG notes"}\n\n',
  ];

  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/study/sessions/9/messages/52/stream")) {
      let sent = false;
      const stream = new ReadableStream({
        pull(controller) {
          if (!sent) {
            sent = true;
            controller.enqueue(new TextEncoder().encode(sseChunks[0]));
          }
          // keep open until aborted
        },
      });
      return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }
    if (path.endsWith("/study/sessions/9")) {
      return Response.json({
        id: 9,
        title: "RAG Discussion",
        status: "active",
        context: {},
        messages: [
          { id: 50, request_id: "r1", role: "user", content: "Explain hybrid search", status: "completed", attempt: 1 },
          {
            id: 51,
            request_id: "r1",
            role: "assistant",
            agent_role: "coach",
            content: "Hybrid search blends BM25 and vector retrieval.",
            status: "completed",
            attempt: 1,
            model: "gpt-4.1-mini",
            sources: [{ kind: "note", id: 3, label: "RAG Notes", text: "RRF fusion" }],
            trace: {
              duration_ms: 850,
              steps: [{ label: "Retrieve notes", durationMs: 250 }],
            },
          },
          {
            id: 52,
            request_id: "r2",
            role: "assistant",
            agent_role: "coach",
            content: "",
            status: "generating",
            attempt: 1,
          },
        ],
      });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [{ path: "/chat/:sessionId", element: h(ChatWorkspace) }],
    { initialEntries: ["/chat/9"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 30));
    });

    // ProcessTimeline displays live streaming stage from SSE
    const liveTimelines = view.root.findAllByProps({ "data-testid": "process-timeline-live" });
    assert.equal(liveTimelines.length, 1, "Generating message must render live ProcessTimeline");
    assert.match(textContent(liveTimelines[0]), /检索知识库/);

    // Completed message #51 renders model/duration meta with "查看当轮 Prompt ↗"
    const replyMeta = view.root.findByProps({ className: "ia-minimal-reply-meta cp-tabular" });
    assert.match(textContent(replyMeta), /gpt-4\.1-mini/);
    assert.match(textContent(replyMeta), /查看当轮 Prompt ↗/);

    // "更多 ···" menu contains Practice/Quiz ONLY — ZERO "完整解析" or "执行轨迹"
    const moreBtn = view.root.findByProps({ "aria-label": "更多操作" });
    await act(async () => {
      moreBtn.props.onClick();
    });
    const moreMenu = view.root.findByProps({ role: "menu" });
    assert.equal(moreBtn.props["aria-controls"], moreMenu.props.id);
    assert.equal(moreBtn.props["aria-expanded"], true);
    assert.equal(moreMenu.findAllByProps({ role: "menuitem" }).length, 2);
    assert.equal(/完整解析|执行轨迹/.test(textContent(moreMenu)), false, "More menu must NOT contain Full reference or Execution trace");
    await act(async () => {
      moreBtn.parent.props.onKeyDown({ key: "Escape", stopPropagation() {}, preventDefault() {} });
    });
    assert.equal(moreBtn.props["aria-expanded"], false);
    assert.equal(view.root.findAllByProps({ role: "menu" }).length, 0);

    // Clicking reply metadata footer opens ContextInspector on Prompt Assembly tab pinned to message #51
    await act(async () => {
      replyMeta.props.onClick();
    });
    assert.equal(view.root.findByProps({ className: "ia-inspector" }).props["data-inspector-tab"], "prompt");
    assert.match(textContent(view.root.findByProps({ className: "ia-inspector" })), /#51/);

    // Switching to Trace tab shows message #51 execution trace
    const traceRadio = view.root.findAllByProps({ role: "radio" }).find((r) => /执行轨迹/.test(textContent(r)));
    await act(async () => {
      traceRadio.props.onClick();
    });
    assert.equal(view.root.findByProps({ className: "ia-inspector" }).props["data-inspector-tab"], "trace");
    assert.match(textContent(view.root.findByProps({ className: "ia-inspector" })), /Retrieve notes/);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

// ============================================================================
// 6. Unified Composer `/` keyboard nav + single-input Mock Interview answer mode
// ============================================================================

test("Composer slash menu supports ArrowDown/ArrowUp/Enter/Escape keyboard navigation", async () => {
  const env = setupEnv();
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/dashboard")) return Response.json(makeDashboardFixture());
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [{ path: "/chat", element: h(ChatWorkspace) }],
    { initialEntries: ["/chat"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    const inputEl = () => view.root.findByProps({ "aria-label": "聊天输入" });

    // Type "/" to open slash menu
    await act(async () => {
      inputEl().props.onChange({ target: { value: "/" } });
    });
    const entries = () => view.root.findAll((n) => n.type === "button" && n.props["aria-selected"] !== undefined);
    assert.ok(entries().length >= 5, "Slash palette should render keyboard-navigable entries with aria-selected");
    assert.equal(entries()[0].props["aria-selected"], true);

    // ArrowDown moves selection to second entry, ArrowUp returns to first
    await act(async () => {
      inputEl().props.onKeyDown({ key: "ArrowDown", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(entries()[0].props["aria-selected"], false);
    assert.equal(entries()[1].props["aria-selected"], true);

    await act(async () => {
      inputEl().props.onKeyDown({ key: "ArrowUp", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(entries()[0].props["aria-selected"], true);

    // Filter to "/grill" -> Enter mounts highlighted /grill skill pill with quick params and clears slash text
    await act(async () => {
      inputEl().props.onChange({ target: { value: "/grill" } });
    });
    await act(async () => {
      inputEl().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(inputEl().props.value, "");
    assert.equal(findAllByClass(view.root, "ia-chat-palette").length, 0);
    assert.match(textContent(view.root.findByProps({ "data-testid": "composer-active-skill-pill" })), /项目深度追问/);

    // Reopen with "/" and close with Escape
    await act(async () => {
      inputEl().props.onChange({ target: { value: "/" } });
    });
    assert.equal(findAllByClass(view.root, "ia-chat-palette").length, 1);
    await act(async () => {
      inputEl().props.onKeyDown({ key: "Escape", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(findAllByClass(view.root, "ia-chat-palette").length, 0);
    assert.equal(inputEl().props.value, "");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

function waitingMockSession() {
  const mockRun = {
    id: "mock",
    run_id: "run-99",
    revision: 2,
    step_revision: 1,
    current: 0,
    status: "running",
    steps: ["准备", "自我介绍", "技术", "系统设计", "行为", "复盘"],
    skipped: [],
    completed_steps: [],
    boundary_message_id: 10,
  };
  return {
    id: 15,
    title: "完整模拟面试",
    status: "active",
    context: { interview_workflow: mockRun },
    messages: [
      {
        id: 12,
        role: "assistant",
        agent_role: "interviewer",
        request_id: "q-1",
        content: "请介绍你的目标岗位和练习方向。",
        status: "completed",
        attempt: 1,
        workflow: { run_id: "run-99", step: 0, step_revision: 1, purpose: "mock_question" },
      },
    ],
  };
}

for (const action of ["grant", "revoke"]) {
  for (const outcome of ["ok", "unconfirmed", "offline", "other-session"]) {
    test("Folder " + action + " during mock draft change: " + outcome, async () => {
      const env = setupEnv();
      const first = waitingMockSession();
      const meta = { folder_name: "one", file_count: 1, sample_paths: ["main.py"] };
      if (action === "revoke") first.context.authorized_folder = meta;
      const pending = Promise.withResolvers();
      let started = false;
      globalThis.fetch = async (url, options = {}) => {
        const path = new URL(String(url), "http://localhost").pathname;
        if (path.endsWith("/runtime/capabilities")) return Response.json({ topology: "self_hosted" });
        if (path.endsWith("/study/sessions/15/authorized-folder")) {
          started = true;
          return pending.promise;
        }
        if (path.endsWith("/study/sessions/15/interview-workflow")) {
          const run = first.context.interview_workflow;
          run.status = JSON.parse(options.body).operation === "pause" ? "paused" : "running";
          run.revision++;
          return Response.json(run);
        }
        if (path.endsWith("/study/sessions/15")) return Response.json(first);
        if (path.endsWith("/study/sessions/16")) return Response.json({ id: 16, status: "active", context: {}, messages: [] });
        return Response.json({ items: [] });
      };
      const router = createMemoryRouter(
        [{ path: "/chat/:sessionId", element: h(ChatWorkspace) }], { initialEntries: ["/chat/15"] },
      );
      let view;
      const find = (id) => view.root.findByProps({ "data-testid": id });
      const hasChip = () => !!view.root.findAllByProps({ "data-testid": "composer-authorized-folder-chip" }).length;
      const field = () => view.root.findByType("textarea");
      try {
        setLocale("zh-CN");
        await act(async () => { view = create(h(RouterProvider, { router })); });
        assert.ok(findButtonByText(view.root, "暂停面试"));
        await act(async () => {
          if (action === "grant") {
            const file = new File(["pass"], "main.py");
            Object.defineProperty(file, "webkitRelativePath", { value: "one/main.py" });
            find("composer-folder-input").props.onChange({ target: { files: [file], value: "" } });
          } else {
            find("composer-revoke-folder-btn").props.onClick();
          }
        });
        assert.ok(started && field().props.disabled);
        if (outcome === "other-session") {
          await act(async () => router.navigate("/chat/16"));
        } else {
          await act(async () => { findButtonByText(view.root, "暂停面试").props.onClick(); });
          assert.ok(findButtonByText(view.root, "继续面试"));
        }
        await act(async () => {
          if (outcome === "offline") {
            pending.reject(new TypeError("Failed to fetch"));
            return;
          }
          const confirmed = outcome !== "unconfirmed";
          if (confirmed && action === "grant") first.context.authorized_folder = meta;
          if (confirmed && action === "revoke") delete first.context.authorized_folder;
          pending.resolve(Response.json({ session_id: 15, revoked: confirmed, authorized_folder: confirmed ? meta : null }));
        });
        assert.equal(field().props.disabled, false, "a late receipt must release its own pending state");
        const visible = outcome !== "other-session" && !!first.context.authorized_folder;
        assert.equal(hasChip(), visible);
        if (outcome === "other-session") return;
        if (outcome === "unconfirmed") assert.match(textContent(view.root), /未确认/);
        if (outcome === "offline") {
          assert.match(textContent(view.root), /无法连接到/);
          assert.doesNotMatch(textContent(view.root), /Failed to fetch/);
        }
        await act(async () => { findButtonByText(view.root, "继续面试").props.onClick(); });
        assert.ok(findButtonByText(view.root, "暂停面试"));
        assert.equal(field().props.disabled, false);
        assert.equal(hasChip(), visible);
      } finally {
        if (view) await act(async () => view.unmount());
        router.dispose();
        env.cleanup();
      }
    });
  }
}

test("Mock Interview answer phase renders EXACTLY ONE textarea across ChatWorkspace, persists step draft, and submits strict mock_answer JSON", async () => {
  const env = setupEnv({
    initialStorage: {
      [workspaceStorageKey("cp-interviewer-pressure")]: "stress",
      [workspaceStorageKey("cp-interviewer-interrupt")]: "1",
    },
  });

  const postedPayloads = [];
  let shouldFailOnce = true;

  const sessionFixture = waitingMockSession();

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/study/sessions/15/messages") && options.method === "POST") {
      postedPayloads.push(JSON.parse(String(options.body)));
      if (shouldFailOnce) {
        shouldFailOnce = false;
        return Response.json({ detail: "Temporary error" }, { status: 500 });
      }
      return Response.json({ status: "completed", assistant_message_id: 14 });
    }
    if (path.endsWith("/study/sessions/15")) {
      return Response.json(sessionFixture);
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [{ path: "/chat/:sessionId", element: h(ChatWorkspace) }],
    { initialEntries: ["/chat/15"] },
  );

  let view;
  const expectedDraftKey = workspaceStorageKey("mock-draft:15:run-99:0:1");
  const ALLOWED_MESSAGE_KEYS = new Set([
    "content",
    "agent_role",
    "action",
    "mode",
    "project_id",
    "agent_question_id",
    "purpose",
    "workflow_run_id",
    "workflow_step",
    "workflow_revision",
    "request_id",
  ]);

  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    // ZERO competing textareas: EXACTLY ONE textarea in entire ChatWorkspace!
    const allTextareas = view.root.findAllByType("textarea");
    assert.equal(allTextareas.length, 1, "Mock Interview answer phase must have EXACTLY ONE textarea in the entire DOM");
    const mockGuide = view.root.findByType(MockInterviewGuide);
    assert.equal(mockGuide.findAllByType("textarea").length, 0, "MockInterviewGuide must render ZERO textareas");

    // Composer displays unified mock stage banner and "提交回答" button
    const composerBox = view.root.findByProps({ className: "ia-chat-composer-box is-mock-answer" });
    assert.match(textContent(composerBox), /模拟面试作答/);
    assert.match(textContent(composerBox), /提交回答/);

    // Typing persists to per-step mock-draft key
    const answerText = "目标岗位是 AI Agent 工程师，重点练习系统设计。";
    await act(async () => {
      allTextareas[0].props.onChange({ target: { value: answerText } });
    });
    assert.equal(env.localStorage.getItem(expectedDraftKey), answerText);

    // Failed submit preserves step draft
    await act(async () => {
      await composerBox.props.onSubmit({ preventDefault() {} });
    });
    assert.equal(postedPayloads.length, 1);
    assert.equal(env.localStorage.getItem(expectedDraftKey), answerText, "Failed submit must preserve step draft");

    // Retry submit succeeds, clears step draft, and sends strict schema keys only
    await act(async () => {
      await composerBox.props.onSubmit({ preventDefault() {} });
    });
    assert.equal(postedPayloads.length, 2);
    assert.equal(env.localStorage.getItem(expectedDraftKey), null, "Successful submit must clear step draft");

    const payload = postedPayloads[1];
    assert.equal(payload.purpose, "mock_answer");
    assert.equal(payload.content, answerText, "User mock_answer text must never be mutated with pressure directive");
    assert.equal(payload.workflow_run_id, "run-99");
    assert.equal(payload.workflow_step, 0);
    assert.equal(payload.workflow_revision, 2);
    assert.equal(payload.request_id, postedPayloads[0].request_id, "Retry must reuse request_id");
    for (const key of Object.keys(payload)) {
      assert.ok(ALLOWED_MESSAGE_KEYS.has(key), `Unexpected extra JSON field in POST /messages: ${key}`);
    }

    // Dispatching topbar "interview-prompt-inspector-toggle" opens ContextInspector on prompt tab
    await act(async () => {
      env.viewport.dispatchEvent(new CustomEvent("interview-prompt-inspector-toggle"));
    });
    assert.equal(view.root.findByProps({ className: "ia-inspector" }).props["data-inspector-tab"], "prompt");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("System-generated mock_question includes persisted pressure & interrupt directive with strict message schema", async () => {
  const env = setupEnv({
    initialStorage: {
      [workspaceStorageKey("cp-interviewer-pressure")]: "stress",
      [workspaceStorageKey("cp-interviewer-interrupt")]: "1",
    },
  });
  const posted = [];
  const ALLOWED_KEYS = new Set([
    "content",
    "agent_role",
    "action",
    "mode",
    "project_id",
    "agent_question_id",
    "purpose",
    "workflow_run_id",
    "workflow_step",
    "workflow_revision",
    "request_id",
  ]);
  const run = {
    id: "mock",
    run_id: "run-100",
    revision: 1,
    step_revision: 1,
    current: 0,
    status: "running",
    steps: ["准备", "自我介绍", "技术", "系统设计", "行为", "复盘"],
    skipped: [],
    completed_steps: [],
    boundary_message_id: 1,
  };
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/study/sessions") && options.method === "POST") {
      return Response.json({ id: 20, title: "完整模拟面试", status: "active", context: {}, messages: [] });
    }
    if (path.endsWith("/study/sessions/20/interview-workflow") && options.method === "PATCH") {
      return Response.json(run);
    }
    if (path.endsWith("/study/sessions/20/messages") && options.method === "POST") {
      posted.push(JSON.parse(String(options.body)));
      return Response.json({ status: "completed", assistant_message_id: 2 });
    }
    if (path.endsWith("/study/sessions/20")) {
      return Response.json({ id: 20, title: "完整模拟面试", status: "active", context: { interview_workflow: run }, messages: [] });
    }
    if (path.endsWith("/dashboard")) return Response.json(makeDashboardFixture());
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      { path: "/chat", element: h(ChatWorkspace) },
      { path: "/chat/:sessionId", element: h(ChatWorkspace) },
    ],
    { initialEntries: ["/chat?skill=mock"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });
    const startBtn = findButtonByText(view.root, /开始面试准备/);
    assert.ok(startBtn, "Expected Start interview preparation button");
    await act(async () => {
      startBtn.props.onClick();
    });
    assert.equal(posted.length, 1);
    assert.equal(posted[0].purpose, "mock_question");
    assert.match(posted[0].content, /压力追问/);
    assert.match(posted[0].content, /允许打断追问/);
    for (const key of Object.keys(posted[0])) {
      assert.ok(ALLOWED_KEYS.has(key), `Unexpected extra JSON field in mock_question POST: ${key}`);
    }
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

// ============================================================================
// 7. chat.css & v4.6 hygiene audit
// ============================================================================

test("chat.css enforces 3-tier breakpoints (1120px/768px only), --cp-* tokens, zero legacy hex, and .study-code pre isolation", async () => {
  const [rawCss, inspectorSrc, composerSrc, mockGuideSrc, workspaceSrc] = await Promise.all([
    readFile(CHAT_CSS_PATH, "utf8"),
    readFile(INSPECTOR_PATH, "utf8"),
    readFile(COMPOSER_PATH, "utf8"),
    readFile(MOCK_GUIDE_PATH, "utf8"),
    readFile(WORKSPACE_PATH, "utf8"),
  ]);

  const css = rawCss.replace(/\r\n/g, "\n").replace(/\/\*[\s\S]*?\*\//g, "");

  // Strictly ONLY 1120px and 768px max-width breakpoints
  const maxWidths = [...css.matchAll(/@media[^{]+/gi)].flatMap(([query]) =>
    [...query.matchAll(/max-width\s*:\s*([^)\s]+)/gi)].map((match) => match[1]),
  );
  assert.deepEqual(
    [...new Set(maxWidths)].sort(),
    ["1120px", "768px"],
    `Expected ONLY 1120px and 768px max-width breakpoints in chat.css, found: ${JSON.stringify(maxWidths)}`,
  );
  for (const legacyBp of ["980px", "780px", "700px", "600px"]) {
    assert.equal(maxWidths.includes(legacyBp), false, `Legacy ${legacyBp} breakpoint must be removed from chat.css`);
  }

  // Zero hardcoded legacy hex colors
  for (const hex of ["#5545b6", "#795bea", "#27877b", "#4737a1"]) {
    assert.equal(css.toLowerCase().includes(hex), false, `chat.css must not contain legacy hex ${hex}`);
  }

  // Preserves .study-code pre isolation
  assert.match(css, /\.ia-chat-prose\s+pre:not\(\.study-code\s+pre\)/, "chat.css must exclude .study-code pre from .ia-chat-prose pre overrides");
  assert.equal(/^\.ia-chat-prose\s+pre\s*\{/m.test(css), false, "Bare .ia-chat-prose pre rule must not override .study-code pre");

  // Preserves split-canvas & inspector mobile bottom-sheet CSS hooks + z-index hierarchy (62/63)
  for (const hook of [
    '.ia-chat-workspace[data-inspector-open="true"]',
    "432px",
    ".ia-inspector-backdrop",
    ".ia-inspector",
    "22px 22px 0 0",
    "82dvh",
    "--cp-bg-surface",
    "--cp-bg-glass",
    "--cp-glass-blur",
    "--cp-accent-solid",
    "--cp-border-default",
    ":where(.ia-chat)",
    '.ia-chat .ia-trace-error[role="alert"]',
    ".ia-chat a.ia-inspector-link",
    ".ia-mock-bar.is-sticky",
    "scroll-margin-top: 96px",
    '.ia-chat-workspace[data-inspector-open="true"] .ia-mock-rail',
    ".ia-chat .ia-chat-starters button:not(:disabled):hover",
    ".ia-chat button.ia-trust-link:not(:disabled):hover",
    ".ia-chat button.ia-summon-pill:not(:disabled):hover",
    ".ia-chat button.ia-podcast-popover-close:not(:disabled):hover",
    ".ia-chat button.ia-inspector-close:not(:disabled):hover",
  ]) {
    assert.ok(css.includes(hook), `chat.css missing expected v4.6 hook: ${hook}`);
  }

  // Zero barrel kit imports across all W2 Task 4 TSX files
  for (const [name, src] of [
    ["ContextInspector.tsx", inspectorSrc],
    ["Composer.tsx", composerSrc],
    ["MockInterviewGuide.tsx", mockGuideSrc],
    ["ChatWorkspace.tsx", workspaceSrc],
  ]) {
    assert.equal(
      /from\s+["']\.\.?\/kit["']/.test(src),
      false,
      `${name} must import kit primitives explicitly, never from directory barrel`,
    );
  }
});

// ============================================================================
// 8. Quality review regressions: Escape stacking, overlay focus trap,
//    attempt-scoped trace cache, mode switching, listbox ARIA, MemoryPanel refreshTrigger
// ============================================================================

test("ContextInspector and Composer respect desktop docked Escape stacking (higher modal -> podcast -> palette -> docked inspector)", async (t) => {
  t.mock.method(api, "get", async (path) => {
    if (path === "/settings/models") return { models: [], default_model_id: null };
    throw new Error("Unexpected composer request");
  });
  const env = setupEnv({ mobileOverlay: false });
  const activeSelectors = new Set();
  globalThis.document.querySelector = (selector) => {
    const tokens = String(selector)
      .split(",")
      .map((s) => s.trim());
    const hit = tokens.find((token) => activeSelectors.has(token));
    return hit ? { selector: hit } : null;
  };

  let inspectorCloses = 0;
  let lastPaletteOpen = true;

  function DesktopStackHarness() {
    const [paletteOpen, setPaletteOpen] = useState(true);
    lastPaletteOpen = paletteOpen;
    return h(
      MemoryRouter,
      null,
      h("div", null, [
        h(Composer, {
          key: "composer",
          input: "",
          put() {},
          role: null,
          selectRole() {},
          palette: paletteOpen,
          togglePalette: setPaletteOpen,
          start() {},
          open() {},
          send() {},
          disabled: false,
          running: false,
          interrupt() {},
        }),
        h(ContextInspector, {
          key: "inspector",
          open: true,
          tab: "reference",
          onTabChange() {},
          onClose: () => {
            inspectorCloses += 1;
          },
          sources: [],
          memoryRefreshKey: 0,
          pendingMemoryCount: 0,
          onPendingCountChange() {},
          pressure: "realistic",
          onPressureChange() {},
          interruptEnabled: false,
          onInterruptEnabledChange() {},
        }),
      ]),
    );
  }

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(DesktopStackHarness));
    });

    // Docked inspector must NOT expose aria-modal="true"
    const aside = view.root.findByProps({ className: "ia-inspector" });
    assert.equal(aside.props["aria-modal"], undefined);

    // Higher modal (.cp-cmdk-dialog / .ia-drawer) active -> Escape yields across inspector and palette
    for (const blocker of [".cp-cmdk-dialog", ".ia-drawer"]) {
      activeSelectors.clear();
      activeSelectors.add(blocker);
      activeSelectors.add(".ia-chat-palette");
      const esc = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
      await act(async () => {
        env.viewport.dispatchEvent(esc);
      });
      assert.equal(inspectorCloses, 0, `Docked ContextInspector must yield Escape when ${blocker} is open`);
      assert.equal(lastPaletteOpen, true, `Composer slash palette must yield Escape when ${blocker} is open`);
      assert.equal(esc.defaultPrevented, false, `Lower layers must not call preventDefault when ${blocker} is open`);
    }

    // 1st Escape: Slash palette (z-index 25) closes first; docked inspector yields
    activeSelectors.clear();
    activeSelectors.add(".ia-chat-palette");
    await act(async () => {
      env.viewport.dispatchEvent(Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" }));
    });
    assert.equal(lastPaletteOpen, false, "Slash palette closes first on Escape");
    assert.equal(inspectorCloses, 0, "Docked ContextInspector yields Escape while slash palette is open");

    // 2nd Escape: No blocking popovers -> docked ContextInspector closes on Escape
    activeSelectors.clear();
    await act(async () => {
      env.viewport.dispatchEvent(Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" }));
    });
    assert.equal(inspectorCloses, 1, "Docked ContextInspector closes on Escape once top popovers are dismissed");
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("ContextInspector overlay (<=1120px) keeps Tab trap & Escape priority above occluded popovers while yielding to higher modals", async (t) => {
  t.mock.method(api, "get", async (path) => {
    if (path === "/settings/models") return { models: [], default_model_id: null };
    throw new Error("Unexpected composer request");
  });
  const env = setupEnv({ mobileOverlay: true });
  const activeSelectors = new Set();
  globalThis.document.querySelector = (selector) => {
    const tokens = String(selector)
      .split(",")
      .map((s) => s.trim());
    const hit = tokens.find((token) => activeSelectors.has(token));
    return hit ? { selector: hit } : null;
  };

  let textareaFocusCount = 0;
  const textareaNode = Object.assign(new FocusableElement(), {
    style: {},
    scrollHeight: 24,
    focus() {
      textareaFocusCount += 1;
      globalThis.document.activeElement = this;
    },
  });
  const closeBtn = new FocusableElement();
  const tabBtn = new FocusableElement();
  const linkEl = new FocusableElement();
  const triggerBtn = new FocusableElement();
  globalThis.document.activeElement = triggerBtn;

  let inspectorOpenRef = true;
  let lastPaletteOpen = true;
  let inspectorCloses = 0;

  function OverlayStackHarness() {
    const [paletteOpen, setPaletteOpen] = useState(true);
    const [inspectorOpen, setInspectorOpen] = useState(true);
    lastPaletteOpen = paletteOpen;
    inspectorOpenRef = inspectorOpen;
    return h(
      MemoryRouter,
      null,
      h("div", null, [
        h(Composer, {
          key: "composer",
          input: "",
          put() {},
          role: null,
          selectRole() {},
          palette: paletteOpen,
          togglePalette: setPaletteOpen,
          start() {},
          open() {},
          send() {},
          disabled: false,
          running: false,
          interrupt() {},
        }),
        h(ContextInspector, {
          key: "inspector",
          open: inspectorOpen,
          tab: "reference",
          onTabChange() {},
          onClose: () => {
            inspectorCloses += 1;
            setInspectorOpen(false);
          },
          sources: [],
          memoryRefreshKey: 0,
          pendingMemoryCount: 0,
          onPendingCountChange() {},
          pressure: "realistic",
          onPressureChange() {},
          interruptEnabled: false,
          onInterruptEnabledChange() {},
        }),
      ]),
    );
  }

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(OverlayStackHarness), {
        createNodeMock(element) {
          if (element.type === "textarea") return textareaNode;
          if (element.type === "aside" && element.props?.className === "ia-inspector") {
            return {
              focus() {},
              contains(node) {
                return node === closeBtn || node === tabBtn || node === linkEl;
              },
              querySelectorAll() {
                return [closeBtn, tabBtn, linkEl];
              },
            };
          }
          if (element.type === "button" && element.props?.className === "ia-inspector-close") {
            return closeBtn;
          }
          return null;
        },
      });
    });

    assert.equal(view.root.findByProps({ className: "ia-inspector" }).props["aria-modal"], "true");

    // Reset textarea focus counter after mount
    textareaFocusCount = 0;

    // 1. Higher modal (.ia-drawer / .cp-cmdk-dialog) active -> BOTH overlay inspector and occluded palette yield
    for (const blocker of [".ia-drawer", ".cp-cmdk-dialog"]) {
      activeSelectors.clear();
      activeSelectors.add(blocker);
      activeSelectors.add('.ia-inspector[aria-modal="true"]');
      activeSelectors.add(".ia-chat-palette");

      const esc = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
      const tab = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab", shiftKey: true });
      await act(async () => {
        env.viewport.dispatchEvent(esc);
        env.viewport.dispatchEvent(tab);
      });
      assert.equal(inspectorCloses, 0, `Overlay ContextInspector must yield Escape to ${blocker}`);
      assert.equal(esc.defaultPrevented, false, `Escape must not be intercepted when ${blocker} is open`);
      assert.equal(tab.defaultPrevented, false, `Tab trap must yield when ${blocker} is open`);
      assert.equal(lastPaletteOpen, true);
      assert.equal(textareaFocusCount, 0);
    }

    // 2. No higher modal; overlay inspector sits ABOVE occluded .ia-chat-palette
    activeSelectors.clear();
    activeSelectors.add('.ia-inspector[aria-modal="true"]');
    activeSelectors.add(".ia-chat-palette");

    // Tab focus trap inside overlay inspector MUST keep working even while occluded popovers exist
    assert.equal(globalThis.document.activeElement, closeBtn);
    const shiftTab = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab", shiftKey: true });
    await act(async () => {
      env.viewport.dispatchEvent(shiftTab);
    });
    assert.equal(shiftTab.defaultPrevented, true, "Overlay inspector Tab trap must stay active above occluded popovers");
    assert.equal(globalThis.document.activeElement, linkEl);

    // 1st Escape: overlay inspector closes FIRST; Composer MUST NOT close occluded palette or focus textarea
    const esc1 = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
    await act(async () => {
      env.viewport.dispatchEvent(esc1);
    });
    assert.equal(esc1.defaultPrevented, true);
    assert.equal(inspectorCloses, 1, "Overlay inspector (z-index 63) must close before occluded popovers");
    assert.equal(inspectorOpenRef, false);
    assert.equal(lastPaletteOpen, true, "Occluded slash palette must stay open when overlay inspector consumes Escape");
    assert.equal(textareaFocusCount, 0, "Composer must NOT steal focus into textarea while overlay inspector was open");

    // 3. Overlay inspector is now closed -> revealed palette dismisses on next Escape
    activeSelectors.delete('.ia-inspector[aria-modal="true"]');
    await act(async () => {
      env.viewport.dispatchEvent(Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" }));
    });
    assert.equal(lastPaletteOpen, false, "Revealed slash palette closes next");
    assert.equal(textareaFocusCount, 1, "Closing revealed slash palette restores focus to textarea");
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("ContextInspector sets role=dialog & aria-modal=true in overlay viewport and traps Tab/Shift+Tab focus", async () => {
  const env = setupEnv({ mobileOverlay: true });
  const focusLog = [];
  const makeFocusTarget = (id) => ({
    id,
    isConnected: true,
    focus() {
      focusLog.push(id);
      globalThis.document.activeElement = this;
    },
  });
  const closeBtn = makeFocusTarget("close");
  const tabBtn = makeFocusTarget("tab");
  const linkEl = makeFocusTarget("settings-link");
  const outsideBtn = makeFocusTarget("outside");
  globalThis.document.activeElement = outsideBtn;

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(ContextInspector, {
            open: true,
            tab: "trace",
            onTabChange() {},
            onClose() {},
            sources: [],
            memoryRefreshKey: 0,
            pendingMemoryCount: 0,
            onPendingCountChange() {},
            pressure: "realistic",
            onPressureChange() {},
            interruptEnabled: false,
            onInterruptEnabledChange() {},
          }),
        ),
        {
          createNodeMock(element) {
            if (element.type === "aside" && element.props?.className === "ia-inspector") {
              return {
                focus() {
                  focusLog.push("panel");
                },
                contains(node) {
                  return node === closeBtn || node === tabBtn || node === linkEl;
                },
                querySelectorAll() {
                  return [closeBtn, tabBtn, linkEl];
                },
              };
            }
            if (element.type === "button" && element.props?.className === "ia-inspector-close") {
              return closeBtn;
            }
            return null;
          },
        },
      );
    });

    const aside = view.root.findByProps({ className: "ia-inspector" });
    assert.equal(aside.props.role, "dialog");
    assert.equal(aside.props["aria-modal"], "true");
    assert.equal(globalThis.document.activeElement, closeBtn);

    // Shift+Tab from first wraps to last
    const shiftTab = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab", shiftKey: true });
    await act(async () => {
      env.viewport.dispatchEvent(shiftTab);
    });
    assert.equal(shiftTab.defaultPrevented, true);
    assert.equal(globalThis.document.activeElement, linkEl);

    // Tab from last wraps to first
    const forwardTab = Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab", shiftKey: false });
    await act(async () => {
      env.viewport.dispatchEvent(forwardTab);
    });
    assert.equal(forwardTab.defaultPrevented, true);
    assert.equal(globalThis.document.activeElement, closeBtn);

    // Outside focus is pulled back into overlay dialog
    globalThis.document.activeElement = outsideBtn;
    await act(async () => {
      env.viewport.dispatchEvent(Object.assign(new Event("keydown", { cancelable: true }), { key: "Tab", shiftKey: false }));
    });
    assert.equal(globalThis.document.activeElement, closeBtn);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("useConversation scopes cached stream traces to exact attempt so retries never inherit attempt 1 trace/model", async () => {
  const env = setupEnv();
  let phase = "attempt1-generating";

  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/study/sessions/30/messages/90/stream")) {
      const payload =
        phase === "attempt1-generating"
          ? 'data: {"id":90,"status":"completed","content":"v1","model":"model-v1","attempt":1,"error":null,"stage":"step-v1"}\n\n'
          : 'data: {"id":90,"status":"generating","content":"v2...","model":null,"attempt":2,"error":null,"stage":"step-v2"}\n\n';
      let sent = false;
      const stream = new ReadableStream({
        pull(controller) {
          if (!sent) {
            sent = true;
            controller.enqueue(new TextEncoder().encode(payload));
            if (phase === "attempt1-generating") controller.close();
          }
        },
      });
      return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }
    if (path.endsWith("/study/sessions/30")) {
      if (phase === "attempt1-generating") {
        return Response.json({
          id: 30,
          title: "Retry Trace Test",
          status: "active",
          context: {},
          messages: [{ id: 90, request_id: "req-90", role: "assistant", content: "", status: "generating", attempt: 1 }],
        });
      }
      if (phase === "attempt1-completed") {
        return Response.json({
          id: 30,
          title: "Retry Trace Test",
          status: "active",
          context: {},
          messages: [{ id: 90, request_id: "req-90", role: "assistant", content: "v1", status: "completed", attempt: 1 }],
        });
      }
      if (phase === "attempt2-generating") {
        return Response.json({
          id: 30,
          title: "Retry Trace Test",
          status: "active",
          context: {},
          messages: [{ id: 90, request_id: "req-90", role: "assistant", content: "", status: "generating", attempt: 2 }],
        });
      }
      return Response.json({
        id: 30,
        title: "Retry Trace Test",
        status: "active",
        context: {},
        messages: [{ id: 90, request_id: "req-90", role: "assistant", content: "v2", status: "completed", attempt: 2 }],
      });
    }
    return Response.json({ items: [] });
  };

  let latestState;
  function Harness() {
    latestState = useConversation(30);
    return null;
  }

  let view;
  try {
    await act(async () => {
      view = create(h(Harness));
      await new Promise((r) => setTimeout(r, 30));
    });

    // Attempt 1 completed keeps its attempt-1 cached trace & model
    phase = "attempt1-completed";
    await act(async () => {
      await latestState.refresh();
    });
    assert.equal(latestState.messages[0].model, "model-v1");
    assert.equal(latestState.messages[0].trace?.stage, "step-v1");

    // Attempt 2 starts generating -> stale attempt-1 cache is evicted
    phase = "attempt2-generating";
    await act(async () => {
      await latestState.refresh();
      await new Promise((r) => setTimeout(r, 20));
    });

    // Attempt 2 finishes without server trace -> attempt 1's model/trace MUST NOT leak
    phase = "attempt2-completed";
    await act(async () => {
      await latestState.refresh();
    });
    assert.equal(latestState.messages[0].attempt, 2);
    assert.equal(latestState.messages[0].model, undefined, "Attempt 2 must not inherit attempt 1 model");
    assert.equal(latestState.messages[0].trace, undefined, "Attempt 2 must not inherit attempt 1 trace");
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("ChatWorkspace allows switching Composer mode back to chat after completed mock run or active exam panel", async () => {
  const env = setupEnv();
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/study/sessions/40")) {
      return Response.json({
        id: 40,
        title: "Completed Mock",
        status: "active",
        context: {
          interview_workflow: {
            id: "mock",
            run_id: "done-run",
            revision: 7,
            step_revision: 6,
            current: 5,
            status: "completed",
            steps: ["准备", "自我介绍", "技术", "系统设计", "行为", "复盘"],
            skipped: [],
            completed_steps: [0, 1, 2, 3, 4, 5],
            boundary_message_id: 1,
          },
        },
        messages: [],
      });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        path: "/chat/:sessionId",
        element: h(ChatWorkspace, {
          renderExamConfig: () => h("div", { "data-testid": "exam-cap" }, "Exam Cap"),
        }),
      },
    ],
    { initialEntries: ["/chat/40"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    // Completed mock run keeps composer unlocked in standard chat mode (no mock-answer trap)
    assert.equal(findAllByClass(view.root, "ia-composer-mock-strip").length, 0, "Completed mock run must not trap Composer in mock answer mode");

    // Open exam builder via / Skills popover -> mount /exam -> expand inline exam pod
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-skills-trigger" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-tool-exam" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "skill-open-exam-panel" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "exam-cap" }).length, 1);

    // Toggle exam builder again -> dismisses exam panel cleanly
    await act(async () => {
      view.root.findByProps({ "data-testid": "skill-open-exam-panel" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "exam-cap" }).length, 0, "Toggling exam form again must dismiss exam panel");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("Composer places all role=option items inside role=listbox, disables shortcuts when busy, and ignores IME keyCode 229", async (t) => {
  t.mock.method(api, "get", async (path) => {
    if (path === "/settings/models") return { models: [], default_model_id: null };
    throw new Error("Unexpected composer request");
  });
  const env = setupEnv();
  let paletteOpen = true;
  let sendCount = 0;

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(Composer, {
            input: "/",
            put() {},
            role: null,
            selectRole() {},
            palette: paletteOpen,
            togglePalette: (open) => {
              paletteOpen = open;
            },
            start() {},
            open() {},
            send: () => {
              sendCount += 1;
            },
            disabled: false,
            running: true,
            interrupt() {},
          }),
        ),
      );
    });

    const listbox = view.root.findByProps({ role: "listbox" });
    const allOptions = view.root.findAllByProps({ role: "option" });
    const containedOptions = listbox.findAllByProps({ role: "option" });
    assert.equal(containedOptions.length, allOptions.length, "Every role=option button must be inside role=listbox");
    assert.ok(allOptions.every((opt) => opt.props.disabled === true), "All slash palette options including shortcuts must disable while running");

    // IME keyCode === 229 on textarea keydown is ignored
    const textarea = view.root.findByType("textarea");
    await act(async () => {
      textarea.props.onKeyDown({ key: "Escape", keyCode: 229, nativeEvent: {}, preventDefault() {} });
      textarea.props.onKeyDown({ key: "Enter", keyCode: 229, nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(paletteOpen, true, "IME keyCode 229 Escape must not close slash palette");
    assert.equal(sendCount, 0, "IME keyCode 229 Enter must not send");
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("Composer supports Ctrl+Enter newline at caret, selection, while running, and respects maxLength/IME/Enter-to-send", async (t) => {
  t.mock.method(api, "get", async (path) => {
    if (path === "/settings/models") return { models: [], default_model_id: null };
    throw new Error("Unexpected composer request");
  });
  const env = setupEnv();
  let sendCount = 0;
  let studyPaneCalls = 0;
  let setHarnessState;

  function Harness() {
    const [input, setInput] = useState("hello world");
    const [running, setRunning] = useState(false);
    const [disabled, setDisabled] = useState(false);
    const [palette, setPalette] = useState(false);
    setHarnessState = { setInput, setRunning, setDisabled, setPalette };
    return h(
      MemoryRouter,
      null,
      h(Composer, {
        input,
        put: setInput,
        role: null,
        selectRole() {},
        palette,
        togglePalette: setPalette,
        start() {},
        open() {},
        send: () => {
          sendCount += 1;
        },
        onOpenStudyPane: () => {
          studyPaneCalls += 1;
        },
        disabled,
        running,
        interrupt() {},
      }),
    );
  }

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(Harness));
    });

    const textarea = () => view.root.findByType("textarea");
    const makeTarget = (selectionStart, selectionEnd = selectionStart) => {
      const target = {
        selectionStart,
        selectionEnd,
        setSelectionRange(s, e) {
          target.selectionStart = s;
          target.selectionEnd = e;
        },
      };
      return target;
    };

    // 1. Ctrl+Enter in the middle inserts "\n" and places caret right after it without sending
    let prevented = 0;
    const midTarget = makeTarget(5, 5);
    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        ctrlKey: true,
        shiftKey: false,
        altKey: false,
        metaKey: false,
        currentTarget: midTarget,
        nativeEvent: {},
        preventDefault: () => {
          prevented += 1;
        },
      });
    });
    assert.equal(prevented, 1);
    assert.equal(textarea().props.value, "hello\n world");
    assert.equal(midTarget.selectionStart, 6);
    assert.equal(midTarget.selectionEnd, 6);
    assert.equal(sendCount, 0);

    // 2. Ctrl+Enter replaces selected range with "\n" and collapses caret
    const selTarget = makeTarget(5, 7);
    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        ctrlKey: true,
        currentTarget: selTarget,
        nativeEvent: {},
        preventDefault() {},
      });
    });
    assert.equal(textarea().props.value, "hello\nworld");
    assert.equal(selTarget.selectionStart, 6);
    assert.equal(selTarget.selectionEnd, 6);
    assert.equal(sendCount, 0);

    // 3. Ctrl+Shift+Enter also inserts "\n" (native textarea ignores Enter when ctrlKey is held)
    const endTarget = makeTarget(11, 11);
    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        ctrlKey: true,
        shiftKey: true,
        currentTarget: endTarget,
        nativeEvent: {},
        preventDefault() {},
      });
    });
    assert.equal(textarea().props.value, "hello\nworld\n");
    assert.equal(endTarget.selectionStart, 12);
    assert.equal(sendCount, 0);

    // 4. Works while running === true so user can draft multi-line follow-ups
    await act(async () => {
      setHarnessState.setRunning(true);
    });
    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        ctrlKey: true,
        currentTarget: makeTarget(12, 12),
        nativeEvent: {},
        preventDefault() {},
      });
    });
    assert.equal(textarea().props.value, "hello\nworld\n\n");
    assert.equal(sendCount, 0);

    // 5. Blocked when disabled === true
    await act(async () => {
      setHarnessState.setRunning(false);
      setHarnessState.setDisabled(true);
    });
    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        ctrlKey: true,
        currentTarget: makeTarget(13, 13),
        nativeEvent: {},
        preventDefault() {},
      });
    });
    assert.equal(textarea().props.value, "hello\nworld\n\n");

    // 6. Respects maxLength (8000): does not truncate tail when full, allows replacing selected char
    await act(async () => {
      setHarnessState.setDisabled(false);
      setHarnessState.setInput("a".repeat(8000));
    });
    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        ctrlKey: true,
        currentTarget: makeTarget(10, 10),
        nativeEvent: {},
        preventDefault() {},
      });
    });
    assert.equal(textarea().props.value.length, 8000);
    assert.equal(textarea().props.value[10], "a");

    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        ctrlKey: true,
        currentTarget: makeTarget(10, 11),
        nativeEvent: {},
        preventDefault() {},
      });
    });
    assert.equal(textarea().props.value.length, 8000);
    assert.equal(textarea().props.value[10], "\n");

    // 7. Ctrl+Enter on /study inserts newline instead of launching study pane or sending
    await act(async () => {
      setHarnessState.setInput("/study");
    });
    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        ctrlKey: true,
        currentTarget: makeTarget(6, 6),
        nativeEvent: {},
        preventDefault() {},
      });
    });
    assert.equal(textarea().props.value, "/study\n");
    assert.equal(studyPaneCalls, 0);
    assert.equal(sendCount, 0);

    // 8. IME composition + Ctrl+Enter does not insert newline or preventDefault
    let imePrevented = 0;
    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        ctrlKey: true,
        nativeEvent: { isComposing: true },
        preventDefault: () => {
          imePrevented += 1;
        },
      });
    });
    assert.equal(imePrevented, 0);
    assert.equal(textarea().props.value, "/study\n");

    // 9. Shift+Enter preserves native browser newline (no preventDefault, no send); bare Enter sends
    await act(async () => {
      setHarnessState.setInput("final line");
    });
    let shiftPrevented = 0;
    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        shiftKey: true,
        ctrlKey: false,
        nativeEvent: {},
        preventDefault: () => {
          shiftPrevented += 1;
        },
      });
    });
    assert.equal(shiftPrevented, 0);
    assert.equal(sendCount, 0);

    await act(async () => {
      textarea().props.onKeyDown({
        key: "Enter",
        shiftKey: false,
        ctrlKey: false,
        nativeEvent: {},
        preventDefault() {},
      });
    });
    assert.equal(sendCount, 1);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

