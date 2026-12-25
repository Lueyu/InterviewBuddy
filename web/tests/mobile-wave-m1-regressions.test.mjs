import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h, useState } from "react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import Composer from "../src/interview/chat/Composer.tsx";
import { MobileBottomSheet } from "../src/interview/mobile/MobileBottomSheet.tsx";
import { HeroCalibrationArtwork } from "../src/public/EditorialArtwork.tsx";
import { TwinMemoryTab } from "../src/interview/settings/TwinMemoryTab.tsx";
import { TwinProjectsTab } from "../src/interview/settings/TwinProjectsTab.tsx";
import { HoldToTalkButton } from "../src/interview/voice/HoldToTalkButton.tsx";

const SRC = (rel) => new URL(`../src/${rel}`, import.meta.url);

function installMobileGlobals(t) {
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
    innerWidth: 390,
    innerHeight: 844,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    matchMedia: (query) => ({
      media: query,
      matches: query.includes("max-width: 768px") || query.includes("pointer: coarse"),
      addEventListener() {},
      removeEventListener() {},
    }),
  });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  globalThis.fetch = async () => Response.json({ items: [], candidates: [] });
  t.after(() => {
    if (prevFetch) Object.defineProperty(globalThis, "fetch", prevFetch);
    else delete globalThis.fetch;
    if (prevWindow) Object.defineProperty(globalThis, "window", prevWindow);
    else delete globalThis.window;
    if (prevDoc) Object.defineProperty(globalThis, "document", prevDoc);
    else delete globalThis.document;
  });
  return { win, doc };
}

test("M1-P0: Composer enables send & exits idleMobile when hasPendingQuote is true, and Stop button carries ia-chat-send-label", async (t) => {
  installMobileGlobals(t);
  let view;
  const baseProps = {
    input: "",
    put: () => {},
    role: null,
    selectRole: () => {},
    palette: false,
    togglePalette: () => {},
    start: () => {},
    open: () => {},
    send: () => {},
    disabled: false,
    running: false,
    interrupt: () => {},
    thinkingMode: "enabled",
    onChangeThinkingMode: () => {},
    hasPendingQuote: true,
    topSlot: h("div", { "data-testid": "study-composer-quote-chip" }, "quote"),
  };
  await act(async () => {
    view = create(h(Composer, baseProps));
  });
  try {
    const form = view.root.findByProps({ "data-tour-id": "composer" });
    assert.equal(form.props["data-idle-mobile"], undefined, "pending study quote must exit idleMobile");
    const sendBtn = view.root.findByProps({ type: "submit" });
    assert.equal(sendBtn.props.disabled, false, "pending study quote must enable Send button");
    assert.ok(view.root.findByProps({ "data-testid": "study-composer-quote-chip" }));

    // Streaming Stop button must carry ia-chat-send-label so mobile CSS does not crush it to 44x44
    await act(async () => {
      view.update(h(Composer, { ...baseProps, running: true }));
    });
    const stopBtn = view.root.findAllByType("button").find((b) => String(b.props.className || "").includes("ia-chat-send"));
    assert.ok(stopBtn && String(stopBtn.props.className).includes("ia-chat-send-label"));
  } finally {
    await act(async () => view.unmount());
  }
});

test("M1-P0: TwinMemoryTab and TwinProjectsTab keep multi-line textarea on mobile so newlines are never stripped", async (t) => {
  installMobileGlobals(t);
  const multiline = "结论先行\n用故障案例佐证权衡";
  let memView;
  await act(async () => {
    memView = create(
      h(TwinMemoryTab, {
        memoryItems: [],
        pendingCandidates: [],
        autoNoiseCount: 0,
        fallbackFacts: [],
        explainDraft: multiline,
        onExplainDraftChange: () => {},
        onSaveExplainStyle: async () => {},
        savingExplainStyle: false,
        lastAuditId: null,
        onUndoAgentMd: async () => {},
        undoingAgentMd: false,
        examRubric: [],
        isEn: false,
        isStrictMobile: true,
        onRefreshAll: async () => {},
      }),
    );
  });
  try {
    const memTextareas = memView.root.findAllByType("textarea");
    assert.ok(memTextareas.some((ta) => ta.props.value === multiline), "TwinMemoryTab must render textarea on mobile");
  } finally {
    await act(async () => memView.unmount());
  }

  let projView;
  await act(async () => {
    projView = create(
      h(TwinProjectsTab, {
        profile: null,
        narratives: null,
        effectiveNarratives: { one_min: "", three_min: "", ten_min: "", highlights: [] },
        jdBattleground: null,
        onJdBattlegroundChange: () => {},
        onStatusMsg: () => {},
        onTriggerDirectUpload: () => {},
        uploadingDirect: false,
        onDismissHabit: async () => {},
        isEn: false,
        isStrictMobile: true,
      }),
    );
  });
  try {
    // Expand the JD composer panel inside TwinProjectsTab
    const toggleBtn = projView.root
      .findAllByType("button")
      .find((b) => /对标新岗位|Match/.test(String(b.props.children || "")));
    if (toggleBtn) {
      await act(async () => toggleBtn.props.onClick());
    }
    const projTextareas = projView.root.findAllByType("textarea");
    assert.ok(projTextareas.length >= 1, "TwinProjectsTab JD paste box must render textarea on mobile");
  } finally {
    await act(async () => projView.unmount());
  }
});

test("M1-P0: HeroCalibrationArtwork stays inside 540x296 viewBox on lower pointer moves", async () => {
  let view;
  await act(async () => {
    view = create(h(HeroCalibrationArtwork, { english: false }));
  });
  const svg = view.root.findByType("svg");
  assert.equal(svg.props.viewBox, "0 0 540 296");
  // Move pointer to very bottom-right of SVG and confirm translateY <= 88 (88 + 192 = 280 < 296)
  await act(async () => {
    svg.props.onPointerMove({
      clientX: 540,
      clientY: 296,
      currentTarget: { getBoundingClientRect: () => ({ left: 0, top: 0, width: 540, height: 296 }) },
    });
  });
  const lens = view.root.findByProps({ "data-testid": "ib-calibration-lens-frame" });
  const m = /translate\(([-\d.]+)\s+([-\d.]+)\)/.exec(lens.props.transform);
  assert.ok(m, "lens transform must contain translate(x y)");
  const ty = Number(m[2]);
  assert.ok(ty <= 88 && ty >= 16, `expected clamped y in [16, 88], got ${ty}`);
  await act(async () => view.unmount());
});

test("M1-P1: MobileBottomSheet applies live translateY transform while dragging downward", async (t) => {
  installMobileGlobals(t);
  let closed = false;
  let view;
  await act(async () => {
    view = create(
      h(
        MobileBottomSheet,
        {
          open: true,
          title: "测试抽屉",
          testId: "drag-test-sheet",
          onClose: () => {
            closed = true;
          },
        },
        h("p", null, "body"),
      ),
    );
  });
  try {
    const handle = view.root.findByProps({ className: "cp-m-sheet-handle-zone" });
    await act(async () => {
      handle.props.onTouchStart({ touches: [{ clientY: 100 }] });
    });
    await act(async () => {
      handle.props.onTouchMove({ touches: [{ clientY: 145 }] });
    });
    const sheet = view.root.findByProps({ "data-testid": "drag-test-sheet" });
    assert.equal(sheet.props.style?.transform, "translateY(45px)");
    assert.equal(closed, false);
  } finally {
    await act(async () => view.unmount());
  }
});

test("M1-P0: HoldToTalkButton supports touch pointerDown hold + slide-up cancel", async (t) => {
  installMobileGlobals(t);
  const prevNav = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const prevMR = Object.getOwnPropertyDescriptor(globalThis, "MediaRecorder");
  let stopped = 0;
  class FakeRecorder {
    constructor() {
      this.state = "inactive";
    }
    start() {
      this.state = "recording";
    }
    stop() {
      this.state = "inactive";
      stopped += 1;
      this.onstop?.();
    }
  }
  FakeRecorder.isTypeSupported = () => true;
  Object.defineProperty(globalThis, "MediaRecorder", { value: FakeRecorder, configurable: true, writable: true });
  Object.defineProperty(globalThis, "navigator", {
    value: {
      language: "zh-CN",
      mediaDevices: {
        getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }),
      },
    },
    configurable: true,
    writable: true,
  });
  t.after(() => {
    if (prevNav) Object.defineProperty(globalThis, "navigator", prevNav);
    if (prevMR) Object.defineProperty(globalThis, "MediaRecorder", prevMR);
  });

  let view;
  await act(async () => {
    view = create(h(HoldToTalkButton, { onTranscript: () => {} }));
  });
  try {
    const btn = view.root.findAllByType("button")[0];
    await act(async () => {
      btn.props.onPointerDown({ pointerType: "touch", button: 0, clientY: 300, pointerId: 1 });
    });
    await act(async () => {
      btn.props.onPointerMove({ clientY: 230 });
    });
    await act(async () => {
      btn.props.onPointerUp();
    });
    assert.equal(stopped, 1, "touch slide-up cancel must cancel active recording cleanly");
  } finally {
    await act(async () => view.unmount());
  }
});

test("M1-P1: HoldToTalkButton pointercancel during mic permission request does NOT abort getUserMedia", async (t) => {
  installMobileGlobals(t);
  const prevNav = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const prevMR = Object.getOwnPropertyDescriptor(globalThis, "MediaRecorder");
  let trackStopped = 0;
  let started = 0;
  const permission = Promise.withResolvers();
  class FakeRecorder {
    constructor() {
      this.state = "inactive";
    }
    start() {
      this.state = "recording";
      started += 1;
    }
    stop() {
      this.state = "inactive";
      this.onstop?.();
    }
  }
  FakeRecorder.isTypeSupported = () => true;
  Object.defineProperty(globalThis, "MediaRecorder", { value: FakeRecorder, configurable: true, writable: true });
  Object.defineProperty(globalThis, "navigator", {
    value: {
      language: "zh-CN",
      mediaDevices: {
        getUserMedia: () => permission.promise,
      },
    },
    configurable: true,
    writable: true,
  });
  t.after(() => {
    if (prevNav) Object.defineProperty(globalThis, "navigator", prevNav);
    if (prevMR) Object.defineProperty(globalThis, "MediaRecorder", prevMR);
  });

  let view;
  await act(async () => {
    view = create(h(HoldToTalkButton, { onTranscript: () => {} }));
  });
  try {
    const btn = view.root.findAllByType("button")[0];
    await act(async () => {
      btn.props.onPointerDown({ pointerType: "touch", button: 0, clientY: 300, pointerId: 2 });
    });
    // OS permission sheet steals touch and emits pointercancel while phase === "requesting"
    await act(async () => {
      btn.props.onPointerCancel();
    });
    await act(async () => {
      permission.resolve({ getTracks: () => [{ stop() { trackStopped += 1; } }] });
    });
    assert.equal(started, 1, "recording must start once permission resolves after pointercancel");
    assert.equal(trackStopped, 0, "tracks must not be aborted by permission-sheet pointercancel");
  } finally {
    await act(async () => view.unmount());
  }
});

test("M1 static CSS & layout invariants: study split flex, dark contrast tokens, z-index ladder, 16px anti-zoom, CommuteSourceSynthesizer", async () => {
  const [
    mobileNative,
    mobileControls,
    studyPane,
    onboarding,
    auth,
    bento,
    libraryCss,
    podcastsCss,
    knowledge,
    composerPopovers,
    publicCss,
    tasks,
    kit,
    base,
    editorial,
    interview,
    spanTree,
    unifiedProse,
  ] = await Promise.all([
    readFile(SRC("interview/mobile/mobile-native.css"), "utf8"),
    readFile(SRC("interview/mobile/mobile-controls.css"), "utf8"),
    readFile(SRC("interview/study-pane/studyPane.css"), "utf8"),
    readFile(SRC("interview/onboarding/onboarding.css"), "utf8"),
    readFile(SRC("interview/auth/auth.css"), "utf8"),
    readFile(SRC("interview/library/library-v3-bento.css"), "utf8"),
    readFile(SRC("interview/library/library.css"), "utf8"),
    readFile(SRC("podcasts/podcasts.css"), "utf8"),
    readFile(SRC("interview/library/knowledge.css"), "utf8"),
    readFile(SRC("interview/chat/composerPopovers.css"), "utf8"),
    readFile(SRC("public/public.css"), "utf8"),
    readFile(SRC("interview/tasks/tasks.css"), "utf8"),
    readFile(SRC("interview/kit/kit.css"), "utf8"),
    readFile(SRC("styles/base.css"), "utf8"),
    readFile(SRC("interview/styles/editorial-v5.css"), "utf8"),
    readFile(SRC("interview/interview.css"), "utf8"),
    readFile(SRC("components/observability/genaiSpanTree.css"), "utf8"),
    readFile(SRC("interview/kit/unifiedProse.css"), "utf8"),
  ]);

  assert.match(mobileNative, /:root\s*\{\s*--ia-mobile-nav-height:/);
  assert.match(mobileNative, /html\[data-podcast-mini="open"\]:not\(\[data-cp-mobile-keyboard="open"\]\):not\(\[data-cp-mobile-recording="true"\]\)\s+\.interview-app\s+\.ia-stage\[data-page="chat"\]/);
  assert.match(mobileNative, /\.ia-chat:has\(>\s*:is\(\.ia-split-mobile-tabs,\s*\.cp-study-mobile-tabs\)\)/);
  assert.match(mobileNative, /\.ia-chat-workspace:is\(\[data-split-exam="true"\],\s*\[data-split-study="true"\]\)/);
  assert.match(mobileNative, /\.cp-m-matrix-tile\.is-current[\s\S]{0,120}var\(--cp-text-on-accent/);
  assert.match(mobileNative, /\.ia-chat-composer-box\[data-idle-mobile\]\s+button\.ia-composer-thinking-pill/);
  assert.match(mobileNative, /\.ia-chat\s+\.cp-model-picker-backdrop\s*\{[\s\S]{0,120}z-index:\s*87/);
  assert.doesNotMatch(
    mobileNative,
    /\.ia-chat-composer-box\[data-idle-mobile\]\s+(?:\.cp-model-picker-wrap|\.ia-composer-thinking-pill)[^}]*display:\s*none/,
  );
  assert.match(mobileNative, /\.ia-chat button\.ia-chat-send\.ia-chat-send-label/);
  assert.match(mobileNative, /textarea\.cp-exam-textarea/);
  assert.match(mobileNative, /\.ia-inspector-backdrop\s*\{\s*z-index:\s*85/);
  assert.match(mobileNative, /\.ib-v5-ask-stack\s*\{[\s\S]{0,160}--ia-mobile-nav-height/);

  assert.match(mobileControls, /\.ial-button\.ial-primary:not\(\.cp-pod-play-main\)/);
  assert.doesNotMatch(mobileControls, /\.cp-bento-btn-ghost/, "mobile-controls.css must not paint inset border on ghost bento link");
  assert.doesNotMatch(bento, /@media\s*\(max-width:\s*360px\)/, "library-v3-bento.css must reserve ultra-narrow fallback for <=340px, never <=360px");
  assert.doesNotMatch(composerPopovers, /@media\s*\(max-width:\s*360px\)/, "composerPopovers.css must reserve ultra-narrow fallback for <=340px, never <=360px");
  assert.doesNotMatch(bento, /border-block:\s*\d+px\s+solid\s+transparent/, "transparent touch border must zero border-inline via border: 0 solid transparent + border-block-width");
  assert.doesNotMatch(libraryCss, /border-block:\s*\d+px\s+solid\s+transparent/, "library.css transparent touch border must zero border-inline");
  assert.doesNotMatch(podcastsCss, /border-block:\s*\d+px\s+solid\s+transparent/, "podcasts.css transparent touch border must zero border-inline");
  assert.match(libraryCss, /\.cp-notes-kind-pill:hover\s*\{[\s\S]{0,120}border-color:\s*transparent/, "mobile hover on .cp-notes-kind-pill must preserve transparent touch border");
  assert.match(studyPane, /@media\s*\(max-width:\s*768px\),\s*\(pointer:\s*coarse\)\s*and\s*\(max-width:\s*1120px\)\s*and\s*\(max-height:\s*500px\)/);
  assert.match(studyPane, /\.cp-study-antipeek-veil[\s\S]{0,220}overflow-y:\s*auto/);
  assert.match(studyPane, /\.cp-study-notes-editor[\s\S]{0,60}font-size:\s*16px/);

  assert.match(onboarding, /\.cp-ob-domain-card\.is-selected\s+\.cp-ob-domain-check[\s\S]{0,120}var\(--cp-text-on-accent/);
  assert.match(onboarding, /\.cp-ob-page[\s\S]{0,180}overflow-x:\s*clip/);

  assert.doesNotMatch(auth, /var\(--cp-accent,/);
  assert.match(auth, /\[data-interview-theme="dark"\]\s+\.cp-auth-role-badge\.is-dev/);

  assert.match(bento, /\.cp-lib-source-list\s*\{/);
  assert.match(bento, /\.cp-lib-source-item\.is-selected\s*\{/);
  assert.match(bento, /\.cp-lib-source-item:not\(\.is-selected\)/);
  assert.match(bento, /\.cp-wb-skill-select[\s\S]{0,80}font-size:\s*16px/);
  assert.match(bento, /\[data-interview-theme="dark"\]\s+\.cp-lib-pillar-pill\.is-active[\s\S]{0,120}--cp-bg-elevated/);

  assert.match(composerPopovers, /\.cp-pop-shell\s*\{[\s\S]{0,260}bottom:\s*calc\(100%\s*\+\s*10px\)/);
  assert.match(composerPopovers, /@media\s*\(max-width:\s*768px\),\s*\(pointer:\s*coarse\)\s*and\s*\(max-width:\s*1120px\)\s*and\s*\(max-height:\s*500px\)[\s\S]{0,520}\.cp-pop-shell/);
  assert.match(knowledge, /\.cp-jd-textarea[\s\S]{0,60}font-size:\s*16px/);

  assert.match(publicCss, /\.ib-ed-theme-btn\s*\{[\s\S]{0,120}justify-content:\s*center/);
  assert.match(tasks, /\.cp-tc-backdrop\s*\{[\s\S]{0,80}z-index:\s*110/);
  assert.match(kit, /\.cp-dialog-backdrop\s*\{[\s\S]{0,80}z-index:\s*140/);
  assert.match(base, /\.import-monitor[\s\S]{0,400}--ia-mobile-nav-height/);
  assert.match(editorial, /\.cp-add-context-popover/);
  assert.doesNotMatch(editorial, /\.cp-add-ctx-popover/);
  assert.match(interview, /\.cp-cmdk-backdrop\s*\{[\s\S]{0,60}z-index:\s*100/);
  assert.match(interview, /\.ia-mobile-nav\s*\{[\s\S]{0,80}z-index:\s*40/);
  assert.match(interview, /\.interview-app\s+\.cp-device-item\s*\{/);
  assert.match(interview, /\.interview-app\s+\.cp-policy-switch\s*\{[\s\S]{0,60}min-height:\s*44px/);
  assert.match(spanTree, /\.cp-otel-span-row\s*\{[\s\S]{0,60}flex-wrap:\s*wrap/);
  assert.match(unifiedProse, /\.cp-prose\s+\.cp-prose-table\s*\{\s*width:\s*max-content;\s*min-width:\s*100%/);
});

test("Mobile idle Composer keeps Thinking Depth toggle and Model Picker bottom sheet interactive", async (t) => {
  installMobileGlobals(t);
  const models = [
    {
      id: "deepseek::deepseek-chat",
      provider: "deepseek",
      provider_name: "DeepSeek",
      model: "deepseek-chat",
      label: "DeepSeek V3",
      has_key: true,
      capabilities: { vision: false, native_pdf: false, reasoning: true },
    },
    {
      id: "deepseek::deepseek-reasoner",
      provider: "deepseek",
      provider_name: "DeepSeek",
      model: "deepseek-reasoner",
      label: "DeepSeek R1",
      has_key: true,
      capabilities: { vision: false, native_pdf: false, reasoning: true },
    },
  ];
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/settings/models")) {
      return Response.json({ models, default_model_id: models[0].id });
    }
    return Response.json({ items: [], candidates: [] });
  };

  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const thinkingChanges = [];
  const selectedModels = [];

  function ControlledComposer() {
    const [selectedModel, setSelectedModel] = useState(models[0]);
    const [thinkingMode, setThinkingMode] = useState("enabled");
    return h(
      QueryClientProvider,
      { client: qc },
      h(Composer, {
        input: "",
        put: () => {},
        role: null,
        selectRole: () => {},
        palette: false,
        togglePalette: () => {},
        start: () => {},
        open: () => {},
        send: () => {},
        disabled: false,
        running: false,
        interrupt: () => {},
        selectedModel,
        onSelectModel: (model) => {
          selectedModels.push(model?.id ?? null);
          setSelectedModel(model);
        },
        thinkingMode,
        onChangeThinkingMode: (next) => {
          thinkingChanges.push(next);
          setThinkingMode(next);
        },
      }),
    );
  }

  const router = createMemoryRouter([{ path: "/", element: h(ControlledComposer) }], { initialEntries: ["/"] });
  let view;
  await act(async () => {
    view = create(h(RouterProvider, { router }));
  });
  // Flush microtasks for /settings/models query
  await act(async () => {
    await new Promise((r) => setTimeout(r, 20));
  });

  try {
    const form = view.root.findByProps({ "data-tour-id": "composer" });
    assert.equal(form.props["data-idle-mobile"], true, "empty mobile composer stays in idle-mobile voice-primary state");

    const thinkingBtn = view.root.findByProps({ "data-testid": "composer-thinking-toggle" });
    assert.equal(thinkingBtn.props.disabled, false);
    assert.equal(thinkingBtn.props["data-thinking-mode"], "enabled");
    await act(async () => thinkingBtn.props.onClick());
    assert.deepEqual(thinkingChanges, ["disabled"]);
    assert.equal(view.root.findByProps({ "data-testid": "composer-thinking-toggle" }).props["data-thinking-mode"], "disabled");

    const modelBtn = view.root.findByProps({ "data-testid": "composer-model-picker" });
    assert.equal(modelBtn.props.disabled, false);
    assert.equal(modelBtn.props["aria-expanded"], false);

    await act(async () => modelBtn.props.onClick());
    assert.equal(view.root.findByProps({ "data-testid": "composer-model-picker" }).props["aria-expanded"], true);
    assert.ok(view.root.findByProps({ "data-testid": "composer-model-picker-backdrop" }));
    assert.ok(view.root.findByProps({ "data-testid": "composer-model-picker-menu" }));

    const r1Option = view.root.findByProps({ "data-testid": "model-option-deepseek::deepseek-reasoner" });
    await act(async () => r1Option.props.onClick());
    assert.ok(selectedModels.includes("deepseek::deepseek-reasoner"));
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-model-picker-menu" }).length, 0);
    assert.match(String(view.root.findByProps({ "data-testid": "composer-model-picker" }).props.title || ""), /deepseek-reasoner/);

    // Reopen and verify backdrop click closes the bottom sheet cleanly
    await act(async () => view.root.findByProps({ "data-testid": "composer-model-picker" }).props.onClick());
    const backdrop = view.root.findByProps({ "data-testid": "composer-model-picker-backdrop" });
    await act(async () => backdrop.props.onClick());
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-model-picker-menu" }).length, 0);

    // Reopen and verify Escape closes the bottom sheet cleanly
    await act(async () => view.root.findByProps({ "data-testid": "composer-model-picker" }).props.onClick());
    assert.ok(view.root.findByProps({ "data-testid": "composer-model-picker-menu" }));
    await act(async () => {
      const esc = new Event("keydown");
      Object.defineProperty(esc, "key", { value: "Escape" });
      window.dispatchEvent(esc);
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-model-picker-menu" }).length, 0);

    // Verify desktop viewport (mobile=false) never renders mobile backdrop scrim
    window.innerWidth = 1440;
    window.innerHeight = 900;
    window.matchMedia = (query) => ({ media: query, matches: false, addEventListener() {}, removeEventListener() {} });
    const desktopRouter = createMemoryRouter([{ path: "/", element: h(ControlledComposer) }], { initialEntries: ["/"] });
    let desktopView;
    await act(async () => {
      desktopView = create(h(RouterProvider, { router: desktopRouter }));
    });
    try {
      await act(async () => desktopView.root.findByProps({ "data-testid": "composer-model-picker" }).props.onClick());
      assert.ok(desktopView.root.findByProps({ "data-testid": "composer-model-picker-menu" }));
      assert.equal(desktopView.root.findAllByProps({ "data-testid": "composer-model-picker-backdrop" }).length, 0);
    } finally {
      await act(async () => desktopView.unmount());
      desktopRouter.dispose();
    }
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    qc.clear();
  }
});
