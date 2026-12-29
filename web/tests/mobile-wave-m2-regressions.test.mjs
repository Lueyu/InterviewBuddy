import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { resolveRouteTitle } from "../src/interview/routes.ts";
import { KnowledgeScopeSummaryBar } from "../src/interview/library/KnowledgeScopeSummaryBar.tsx";
import LibraryPillarBar from "../src/interview/library/LibraryPillarBar.tsx";
import { StudySrsPanel } from "../src/interview/study-pane/StudySrsPanel.tsx";
import { PublicNavbar } from "../src/public/PublicChrome.tsx";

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
    scrollY: 0,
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
  globalThis.fetch = async () =>
    Response.json({
      total_ready: 5,
      counts_by_kind: {
        uploaded_file: 1,
        library_note: 2,
        project_dossier: 1,
        jd_source: 1,
        library_question: 0,
      },
    });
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

test("M2: resolveRouteTitle keeps concise EN mobile titles and full ZH hub titles per W3 contract", () => {
  assert.equal(resolveRouteTitle("/twin", false, true), "备战档案");
  assert.equal(resolveRouteTitle("/library", false, true), "题库与资料");
  assert.equal(resolveRouteTitle("/twin", true, true), "Dossier");
  assert.equal(resolveRouteTitle("/settings", true, true), "Settings");
  assert.equal(resolveRouteTitle("/settings", true, false), "Settings & Devices");
});

test("M2: KnowledgeScopeSummaryBar renders mobile expand toggle while keeping tiles accessible", async (t) => {
  installMobileGlobals(t);
  let view;
  await act(async () => {
    view = create(h(MemoryRouter, null, h(KnowledgeScopeSummaryBar, { variant: "library" })));
  });
  try {
    const bar = view.root.findByProps({ "data-testid": "knowledge-scope-summary-bar" });
    assert.ok(!String(bar.props.className).includes("is-expanded"), "collapsed by default on mobile");
    const toggle = view.root.findByProps({ "data-testid": "knowledge-scope-mobile-toggle" });
    assert.equal(toggle.props["aria-expanded"], false);
    await act(async () => toggle.props.onClick());
    assert.ok(String(bar.props.className).includes("is-expanded"), "expands when toggled");
    assert.equal(toggle.props["aria-expanded"], true);
    // Tiles remain mounted in DOM for desktop & assistive tech
    assert.ok(view.root.findByProps({ "data-testid": "knowledge-scope-tile-docs" }));
  } finally {
    await act(async () => view.unmount());
  }
});

test("M2: LibraryPillarBar wraps verbose back-link suffix for compact single-row mobile display", async (t) => {
  installMobileGlobals(t);
  let view;
  await act(async () => {
    view = create(h(MemoryRouter, null, h(LibraryPillarBar, { activePillar: "materials" })));
  });
  try {
    const suffix = view.root.findByProps({ className: "cp-lib-pillar-back-suffix" });
    assert.ok(suffix, "back link suffix span exists for mobile compact collapse");
  } finally {
    await act(async () => view.unmount());
  }
});

test("M2: StudySrsPanel replaces desktop '左侧对话区' copy on mobile viewports", async (t) => {
  installMobileGlobals(t);
  let view;
  await act(async () => {
    view = create(
      h(StudySrsPanel, {
        note: {
          id: 1,
          title: "RAG Lesson",
          body_markdown: "",
          mastery_status: "IN_PROGRESS",
          due_cards_count: 1,
          personal_notes_md: "",
        },
        lessonCards: [],
        allDueCards: [],
        progress: null,
        cardsLoading: false,
        revealedAnswers: {},
        reviewingCardId: null,
        masteryGate: {
          active: true,
          status: "active",
          run_id: "r1",
          note_id: 1,
          current_round: 1,
          questions_per_gate: 3,
          missing_dimension_score_cap: 60,
          peeked: false,
          required_dimensions: [],
          turns: [],
          revision: 1,
        },
        gateBusy: false,
        onRevealCard: () => {},
        onReviewCard: () => {},
        onStartMasteryGate: () => {},
        onAbortMasteryGate: () => {},
        onJumpToLessonRead: () => {},
        onSelectCardLesson: () => {},
      }),
    );
  });
  try {
    const json = JSON.stringify(view.toJSON());
    assert.ok(!json.includes("左侧对话区"), "mobile StudySrsPanel must not tell users to look at left desktop pane");
    assert.ok(json.includes("AI 精讲对话"), "mobile StudySrsPanel directs user to AI Tutor Chat tab");
  } finally {
    await act(async () => view.unmount());
  }
});

test("M2: PublicNavbar mobile drawer renders backdrop scrim, closes on backdrop click, and includes Home link on /docs", async (t) => {
  installMobileGlobals(t);
  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/docs"] },
        h(PublicNavbar, { activeSection: "docs", onOpenDocSearch: () => {} }),
      ),
    );
  });
  try {
    const menuBtn = view.root.findByProps({ "data-testid": "ib-mobile-menu-btn" });
    await act(async () => menuBtn.props.onClick());
    const backdrop = view.root.findByProps({ className: "ib-ed-mobile-drawer-backdrop" });
    assert.ok(backdrop, "open mobile drawer renders backdrop scrim");
    const drawer = view.root.findByProps({ className: "ib-ed-mobile-drawer is-open" });
    const homeLink = drawer.findAllByType("a").find((a) => String(a.props.children).includes("回到官网"));
    assert.ok(homeLink, "/docs mobile drawer includes link back to Product Home");
    await act(async () => backdrop.props.onClick());
    assert.equal(view.root.findAllByProps({ className: "ib-ed-mobile-drawer-backdrop" }).length, 0);
  } finally {
    await act(async () => view.unmount());
  }
});

test("M2 static CSS invariants: topbar <=430px, StudyPane compact header, Mermaid top-left + dvh dialog, Podcasts wrap, Public/Auth/Tour polish", async () => {
  const [
    mobileNative,
    bento,
    knowledge,
    library,
    studyPane,
    teaching,
    podcasts,
    publicCss,
    authCss,
    onboardingCss,
    interviewCss,
    mermaidTsx,
    viewportTsx,
    studySplitTsx,
    tourTsx,
  ] = await Promise.all([
    readFile(SRC("interview/mobile/mobile-native.css"), "utf8"),
    readFile(SRC("interview/library/library-v3-bento.css"), "utf8"),
    readFile(SRC("interview/library/knowledge.css"), "utf8"),
    readFile(SRC("interview/library/library.css"), "utf8"),
    readFile(SRC("interview/study-pane/studyPane.css"), "utf8"),
    readFile(SRC("interview/teaching/teaching.css"), "utf8"),
    readFile(SRC("podcasts/podcasts.css"), "utf8"),
    readFile(SRC("public/public.css"), "utf8"),
    readFile(SRC("interview/auth/auth.css"), "utf8"),
    readFile(SRC("interview/onboarding/onboarding.css"), "utf8"),
    readFile(SRC("interview/interview.css"), "utf8"),
    readFile(SRC("interview/study-pane/MermaidCanvas.tsx"), "utf8"),
    readFile(SRC("interview/teaching/VisualCanvasViewport.tsx"), "utf8"),
    readFile(SRC("interview/study-pane/StudySplitPane.tsx"), "utf8"),
    readFile(SRC("interview/onboarding/SpotlightTour.tsx"), "utf8"),
  ]);

  assert.match(mobileNative, /@media \(max-width: 430px\)/, "hide new-chat button up to 430px when device online");
  assert.match(mobileNative, /\.ib-v33-mob-hero-pills button\.is-active > span/, "preserve Study pill active highlight on mobile");
  assert.match(mobileNative, /\.cp-tc-backdrop[\s\S]{0,120}rgba\(20, 18, 15, 0\.44\)/, "TaskCenterDrawer uses translucent backdrop scrim");

  assert.match(bento, /\.cp-bento-asset-title-line[\s\S]{0,120}justify-content: space-between/, "Bento 2x2 sub-cards align title and count on a clean single row on mobile");
  assert.match(bento, /\.cp-lib-pillar-back-suffix[\s\S]{0,40}display: none/, "LibraryPillarBar compresses to single row on mobile");
  assert.match(knowledge, /\.cp-subhub-head-left > \.cp-materials-tabs/, "Materials tabs selector matches Wave B subhub header");
  assert.match(knowledge, /\.cp-kb-scope-bar:not\(\.is-expanded\) \.cp-kb-scope-grid/, "KB scope grid collapses on mobile by default");
  assert.match(library, /\.ial-search input:focus-visible[\s\S]{0,160}box-shadow: none/, "No double focus ring on library search");

  assert.match(studyPane, /\.cp-ac-line[\s\S]{0,120}width: max-content/, "AnnotatedCodeBlock highlight lines span full scroll width");
  assert.match(studyPane, /\.cp-study-icon-btn span[\s\S]{0,40}display: none/, "StudySplitPane head compresses to 2 rows on mobile");
  assert.match(mermaidTsx, /<VisualCanvasViewport\b/, "MermaidCanvas delegates scaling & fullscreen to unified VisualCanvasViewport");
  assert.match(viewportTsx, /transformOrigin:\s*"top left"/, "Unified viewport zoom anchors top-left to prevent left-edge clipping");
  assert.match(studySplitTsx, /pointerdown/, "StudySplitPane switcher uses pointerdown for touch dismissal");
  assert.match(teaching, /\.cp-tb-dagre-dialog[\s\S]{0,140}100dvh/, "Dagre/Mermaid fullscreen dialog uses 100dvh");

  assert.match(podcasts, /\.podlib-episode \.podlib-regenerate-btn[\s\S]{0,60}order: 3/, "Expired podcast episode wraps regenerate CTA cleanly without pushing more menu left");
  assert.match(interviewCss, /\.cp-cur-modal-card[\s\S]{0,120}100dvh/, "CurriculumImportModal supports 100dvh mobile layout");

  assert.match(publicCss, /\.ib-ed-navbar[\s\S]{0,160}env\(safe-area-inset-top/, "Public navbar respects top safe area");
  assert.match(publicCss, /@media \(min-width: 769px\) and \(max-width: 980px\) and \(min-height: 501px\)/, "No duplicate search button at 769-980px while preserving landscape phone search");
  assert.match(publicCss, /\.ib-airy-deck,\s*\.ib-ed-deck-stage/, "Landing deck mobile clamp targets actual .ib-airy-deck after desktop rules");
  const docsTsx = await readFile(SRC("public/DocsCenterPage.tsx"), "utf8");
  assert.match(docsTsx, /useMobileKeyboardOpen\(/, "DocsCenterPage wires --cp-visual-height for mobile search modal");
  assert.match(authCss, /\.cp-auth-qr-modal[\s\S]{0,160}100dvh/, "WeChatQrModal scrolls cleanly on landscape phones");
  assert.match(authCss, /\.cp-auth-oauth-grid:has\(> :only-child\)/, "Single OAuth button spans full width on mobile");
  assert.match(tourTsx, /window\.visualViewport/, "SpotlightTour tracks visualViewport on mobile");
  assert.ok(!onboardingCss.includes("98, 93, 232"), "Legacy purple glow removed from SpotlightTour");
});

test("A5 mobile StudySplitPane compacts chrome, keeps mastery CTA inline, and raises Mermaid fullscreen target to 44px", async () => {
  const [studyPane, teaching] = await Promise.all([
    readFile(SRC("interview/study-pane/studyPane.css"), "utf8"),
    readFile(SRC("interview/teaching/teaching.css"), "utf8"),
  ]);

  assert.match(
    studyPane,
    /\.cp-study-mobile-tab\s*\{[^}]*height:\s*44px[^}]*border:\s*0 solid transparent[^}]*border-block-width:/s,
    "mobile study mode tabs use 44px atomic border-block hit boxes without horizontal border bleed",
  );
  assert.match(
    studyPane,
    /\.cp-study-tabs::before\s*\{[^}]*inset:\s*4px 0/s,
    "mobile study sub-tabs paint an inset track behind 44px hit-box tabs",
  );
  assert.match(
    studyPane,
    /\.cp-study-pane-head\s*\{[^}]*padding:\s*0 10px;[^}]*gap:\s*0 6px;/s,
    "mobile StudySplitPane head drops vertical outer padding and row gap",
  );
  assert.match(
    studyPane,
    /\.cp-study-mastery-bar\s*\{[^}]*padding:\s*0 10px;[^}]*flex-wrap:\s*nowrap;/s,
    "mobile mastery bar stays on a single inline row for untested pre-test CTA",
  );
  assert.match(
    studyPane,
    /\.cp-study-mastery-btn\s*\{[^}]*min-height:\s*var\(--cp-touch,\s*44px\)[^}]*border:\s*0 solid transparent[^}]*border-block-width:/s,
    "mobile mastery CTA expands hit box to 44px via atomic transparent border-block",
  );
  assert.match(
    teaching,
    /:is\(\.cp-tb-dagre-shell,\s*\.cp-mmd-shell\)\s+button\.cp-tb-dagre-btn\s*\{[^}]*min-height:\s*44px[^}]*border:\s*0 solid transparent[^}]*border-block-width:/s,
    "Mermaid .cp-mmd-shell shares mobile 44px atomic touch-target styling with .cp-tb-dagre-shell",
  );
  assert.match(
    teaching,
    /:is\(\.cp-tb-dagre-shell,\s*\.cp-mmd-shell\)\s+button\.cp-vp-expand-btn\s*\{/,
    "Mermaid fullscreen button shares mobile painted accent surface with .cp-tb-dagre-shell",
  );
});
