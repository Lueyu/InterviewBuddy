import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { CodeEditor } from "../src/interview/exam/CodeEditor.tsx";
import { CodeDiffView } from "../src/interview/exam/CodeDiffView.tsx";
import { RagRetrievalSection } from "../src/interview/settings/RagRetrievalSection.tsx";
import { PluginsAndEdgeCenter } from "../src/interview/settings/PluginsAndEdgeCenter.tsx";
import { HonestRadar } from "../src/interview/kit/HonestRadar.tsx";
import { AddContextPopover } from "../src/interview/chat/AddContextPopover.tsx";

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
    location: { origin: "https://interviewbuddy.example", href: "https://interviewbuddy.example/settings" },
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
  globalThis.fetch = async () => Response.json({ items: [] });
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

test("M3: Mobile CodeEditor keeps 0-CodeMirror/0-textarea rule while letting users undo last line into input & clear notes", async (t) => {
  installMobileGlobals(t);
  let latest = "# O(N) time\n# typo note";
  let view;
  await act(async () => {
    view = create(
      h(CodeEditor, {
        value: latest,
        onChange: (next) => {
          latest = next;
        },
        language: "python",
        onLanguageChange: () => {},
      }),
    );
  });
  try {
    assert.ok(view.root.findByProps({ "data-testid": "mobile-spoken-reasoning-only" }));
    assert.equal(view.root.findAllByProps({ "data-testid": "exam-code-mini-ide" }).length, 0);
    assert.equal(view.root.findAllByType("textarea").length, 0, "must preserve 0-textarea invariant on mobile");
    const undoBtn = view.root.findByProps({ "data-testid": "mobile-spoken-outline-undo" });
    await act(async () => undoBtn.props.onClick());
    assert.equal(latest, "# O(N) time");
    const input = view.root.findByType("input");
    assert.equal(input.props.value, "typo note", "undo loads last line back into input for typo fix");
    const clearBtn = view.root.findByProps({ "data-testid": "mobile-spoken-outline-clear" });
    await act(async () => clearBtn.props.onClick());
    assert.equal(latest, "");
  } finally {
    await act(async () => view.unmount());
  }

  // SQL `--` note undo + starter-code comment guard
  let sqlVal = "-- starter comment\nSELECT 1;";
  let sqlView;
  await act(async () => {
    sqlView = create(
      h(CodeEditor, {
        value: sqlVal,
        starterCode: sqlVal,
        onChange: (next) => {
          sqlVal = next;
        },
        language: "sql",
        onLanguageChange: () => {},
      }),
    );
  });
  try {
    assert.equal(sqlView.root.findAllByProps({ "data-testid": "mobile-spoken-outline-undo" }).length, 0, "starter code comments alone must not expose Undo/Clear");
    await act(async () => {
      sqlView.update(
        h(CodeEditor, {
          value: `${sqlVal}\n-- index scan`,
          starterCode: sqlVal,
          onChange: (next) => {
            sqlVal = next;
          },
          language: "sql",
          onLanguageChange: () => {},
        }),
      );
    });
    const sqlUndo = sqlView.root.findByProps({ "data-testid": "mobile-spoken-outline-undo" });
    await act(async () => sqlUndo.props.onClick());
    assert.equal(sqlVal, "-- starter comment\nSELECT 1;");
    assert.equal(sqlView.root.findByType("input").props.value, "index scan");
  } finally {
    await act(async () => sqlView.unmount());
  }
});

test("M3: CodeDiffView hides deceptive Side-by-side button on mobile viewports", async (t) => {
  installMobileGlobals(t);
  let view;
  await act(async () => {
    view = create(
      h(CodeDiffView, {
        myCode: "def f(x):\n  return x + 1",
        referenceCode: "def f(x):\n  return x + 2",
        language: "python",
      }),
    );
  });
  try {
    const buttons = view.root.findAllByType("button").map((b) => String(b.props.children));
    assert.ok(buttons.some((b) => b.includes("行级 Diff") || b.includes("Unified diff")));
    assert.ok(!buttons.some((b) => b.includes("双栏对照") || b.includes("Side-by-side")));
    assert.ok(view.root.findByProps({ className: "cp-diff-lines" }), "wraps unified diff rows in .cp-diff-lines");
  } finally {
    await act(async () => view.unmount());
  }
});

test("M3: RagRetrievalSection renders clear mobile notice when deep-linked with focused=true, null otherwise", async (t) => {
  installMobileGlobals(t);
  let focusedView;
  await act(async () => {
    focusedView = create(h(RagRetrievalSection, { focused: true }));
  });
  try {
    const notice = focusedView.root.findByProps({ "data-testid": "rag-mobile-cloud-notice" });
    assert.equal(notice.props.className, "rag-section");
    assert.equal(notice.props["data-focused"], "true");
    assert.ok(focusedView.root.findByProps({ className: "lms-status-strip is-ready rag-cloud-strip" }));
  } finally {
    await act(async () => focusedView.unmount());
  }

  let unfocusedView;
  await act(async () => {
    unfocusedView = create(h(RagRetrievalSection, { focused: false }));
  });
  try {
    assert.equal(unfocusedView.toJSON(), null);
  } finally {
    await act(async () => unfocusedView.unmount());
  }
});

test("M3: Mobile /plugins card provides direct return link to /settings?tab=devices", async (t) => {
  installMobileGlobals(t);
  let view;
  await act(async () => {
    view = create(
      h(MemoryRouter, null, h(PluginsAndEdgeCenter, { initialDevices: [], initialPlugins: [] })),
    );
  });
  try {
    const backSettings = view.root.findByProps({ "data-testid": "mobile-plugins-back-settings-link" });
    assert.equal(backSettings.props.to, "/settings?tab=devices");
  } finally {
    await act(async () => view.unmount());
  }
});

test("M3: HonestRadar preserves 380x256 viewBox with tighter radius/9-char axis labels and AddContextPopover hides local folder on touch mobile without File System API", async (t) => {
  installMobileGlobals(t);
  let radarView;
  await act(async () => {
    radarView = create(
      h(HonestRadar, {
        domains: [
          { key: "a", name: "分布式架构与高并发设计", current: 3, target: 4 },
          { key: "b", name: "大模型推理与显存优化", current: 4, target: 5 },
          { key: "c", name: "Agent 编排与工具调用", current: 3, target: 4 },
        ],
      }),
    );
  });
  try {
    const svg = radarView.root.findByType("svg");
    assert.equal(svg.props.viewBox, "0 0 380 256");
    const radarSource = await readFile(SRC("interview/kit/HonestRadar.tsx"), "utf8");
    assert.match(radarSource, /RADAR_RADIUS\s*=\s*72/, "Tighter radar radius gives extra horizontal room for CJK axis labels");
  } finally {
    await act(async () => radarView.unmount());
  }

  let popView;
  await act(async () => {
    popView = create(
      h(
        MemoryRouter,
        null,
        h(AddContextPopover, {
          open: true,
          onClose: () => {},
          repoScanEnabled: true,
          onPickDocFiles: () => {},
          onPickImageFiles: () => {},
          onPickFolder: () => {},
          onAddContext: () => {},
        }),
      ),
    );
  });
  try {
    assert.equal(popView.root.findAllByProps({ "data-testid": "ctx-pick-folder" }).length, 0);
  } finally {
    await act(async () => popView.unmount());
  }
});

test("M3 static CSS invariants: Voice specificity & keyboard, Exam flex cockpit & diff full-width, SwipeDeck peek, Settings 5-tab, Kit & Dev 100dvh", async () => {
  const [voiceCss, examCss, mobileNative, interviewCss, lmsCss, editorialV5, chatCss, proseCss, kitCss, devCss] =
    await Promise.all([
      readFile(SRC("interview/voice/voice.css"), "utf8"),
      readFile(SRC("interview/exam/exam.css"), "utf8"),
      readFile(SRC("interview/mobile/mobile-native.css"), "utf8"),
      readFile(SRC("interview/interview.css"), "utf8"),
      readFile(SRC("interview/settings/local-model-setup.css"), "utf8"),
      readFile(SRC("interview/styles/editorial-v5.css"), "utf8"),
      readFile(SRC("interview/chat/chat.css"), "utf8"),
      readFile(SRC("interview/kit/unifiedProse.css"), "utf8"),
      readFile(SRC("interview/kit/kit.css"), "utf8"),
      readFile(SRC("interview/dev/devTelemetry.css"), "utf8"),
    ]);

  assert.match(voiceCss, /\.cp-voice-pod :is\(\.vp-head, \.vp-setup-stage, \.vp-actions, \.vp-question:where\(:not\(\.vp-question--report\)\)\) button/, "VoiceCallPod keeps exact (0,2,1) specificity over chat.css without overriding primary CTA or flattening VoiceBattleReportView");
  assert.match(voiceCss, /html\[data-cp-mobile-keyboard="open"\] \.cp-voice-pod/, "VoiceCallPod adapts cleanly when mobile soft keyboard opens");
  assert.match(examCss, /\.cp-diff-lines\s*\{[\s\S]{0,80}width: max-content/, "CodeDiffView .cp-diff-lines wrapper spans full scroll width uniformly for short and long rows");
  assert.match(mobileNative, /\.cp-exam-cockpit[\s\S]{0,120}min-height: 100dvh/, "Exam cockpit uses flex-column 100dvh instead of fragile calc(100dvh - 74px)");
  assert.match(mobileNative, /border-block: 7px solid transparent/, "Exam filter pills do not waste 14px horizontal transparent borders");
  assert.match(mobileNative, /\.cp-m-exam-deck-card[\s\S]{0,80}flex-basis: 88%/, "SwipeCardDeck preserves next-card peek at <=559px");
  assert.match(mobileNative, /\.ia-settings \.ia-settings-tablist[\s\S]{0,180}flex-direction: row[\s\S]{0,180}background: var\(--cp-bg-subtle\)/, "Settings 5-tab bar lays out horizontally with direct pill track background and scrolls cleanly");
  assert.match(mobileNative, /\.ia-settings-tablist > button\.ia-settings-nav-btn\s*\{[\s\S]{0,80}width: auto/, "Settings tab buttons reset desktop width:100% so all tabs sit side-by-side");
  assert.match(interviewCss, /\.cp-sec-dev-grid[\s\S]{0,120}align-items: end/, "Desktop and mobile API token grid aligns labeled days field cleanly");
  assert.match(interviewCss, /\.cp-sec-token-row \.cp-auth-secondary-btn[\s\S]{0,80}min-height: 44px/, "Token revoke button meets 44px touch height");
  assert.match(interviewCss, /\.ia-diag-otel-slot[\s\S]{0,60}flex-wrap: wrap/, "OTel diagnostics slot wraps on mobile");
  assert.match(lmsCss, /\.ia-settings a\.lms-secondary-btn/, "ModelsRegistryPanel secondary links meet 44px touch height");
  assert.match(lmsCss, /\.rag-strip-meta[\s\S]{0,60}white-space: normal/, "RAG cloud notice meta text wraps cleanly on mobile");
  assert.match(editorialV5, /\.ib-v32-narrative-top[\s\S]{0,60}padding-right: 0/, "Removes stale 48px right padding on mobile narrative header");
  assert.match(editorialV5, /\.ib-v5-twin-hero-left\s*\{[\s\S]{0,120}clip-path: inset\(50%\)/, "Hides empty twin hero-left wrapper cleanly on mobile without flex gap");
  assert.match(editorialV5, /@container twin \(max-width: 40rem\)[\s\S]{0,240}grid-template-columns: minmax\(0, 1fr\) auto auto auto/, "Twin mobile domain row allocates 4th track for disclosure chevron");
  assert.doesNotMatch(mobileNative, /\.cp-debrief-panel/, "Retired DebriefPanel CSS is cleanly removed from mobile-native.css");
  assert.match(mobileNative, /\.ia-composer-minimal-right :is\(\.cp-voice-wrap--bar, \.cp-voice-wrap--compact\):not\(\.cp-voice-live-bar\)[\s\S]{0,80}flex: 0 0 44px/, "Active mobile composer locks non-shrinking 44px slot on compact mic wrapper while yielding to full-width live recording bar");
  assert.match(mobileNative, /:has\(\.ia-chat-voice-companion-cta\) \.ia-composer-minimal-right :is\(\.cp-voice-wrap--bar, \.cp-voice-wrap--compact\):not\(\.cp-voice-live-bar\)[\s\S]{0,80}flex: 0 0 34px/, "Empty mobile composer locks non-shrinking 34px slot on compact mic wrapper while yielding to full-width live recording bar");
  assert.match(mobileNative, /\.ia-chat-composer:not\(\[data-voice-recording="true"\]\) \.ia-chat-composer-box:has\(\.ia-chat-voice-companion-cta\) \.ia-composer-minimal-right/, "Empty mobile composer right flex container yields to full-width live recording bar when recording");
  assert.match(mobileNative, /:has\(\.ia-chat-voice-companion-cta\) \.cp-model-picker-wrap[\s\S]{0,80}min-width: 0/, "Empty mobile composer confines horizontal shrinking solely to the model picker wrapper");
  assert.match(chatCss, /\.cp-model-vision-warn[\s\S]{0,120}position: fixed/, "Vision model warning escapes Composer overflow on mobile");
  assert.match(proseCss, /max-height: 90dvh/, "Figure lightbox uses 90dvh");
  assert.match(kitCss, /max-height: min\(82dvh, 680px\)/, "Error modal uses 82dvh");
  assert.match(devCss, /min-height: 100dvh/, "DevTelemetry shell uses 100dvh");
  assert.match(devCss, /\.cp-dev-toast\s*\{[\s\S]{0,80}max-width: none/, "DevTelemetry mobile toast clears desktop max-width constraint");
});
