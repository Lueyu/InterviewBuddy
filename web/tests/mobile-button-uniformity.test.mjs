import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const MOBILE_NATIVE = new URL("../src/interview/mobile/mobile-native.css", import.meta.url);
const MOBILE_CONTROLS = new URL("../src/interview/mobile/mobile-controls.css", import.meta.url);
const TERMINAL_CSS = new URL("../src/public/terminal.css", import.meta.url);
const CHAT_CSS = new URL("../src/interview/chat/chat.css", import.meta.url);

test("mobile topbar online edge capsule matches note pill 28px painted height inside 44px hit box", async () => {
  const css = await readFile(MOBILE_NATIVE, "utf8");
  const edgeRule = css.match(/\.interview-app \.ia-topbar \.ib-v5-edge-capsule\.is-online\s*\{([^}]+)\}/)?.[1] ?? "";
  assert.match(edgeRule, /height:\s*44px/);
  assert.match(edgeRule, /border:\s*0 solid transparent/);
  assert.match(edgeRule, /border-block-width:\s*8px/);
  assert.match(edgeRule, /background-clip:\s*padding-box/);
});

test("mobile composer bottom row unifies painted height to --cp-tab-height across empty, idle, and typing states with 44px vertical hit targets", async () => {
  const css = await readFile(MOBILE_NATIVE, "utf8");
  const voiceRule = css.match(
    /\.interview-app\.interview-app \.ia-composer-minimal-right :is\(\.cp-voice-trigger--bar, \.cp-voice-trigger--compact\)\s*\{([^}]+)\}/,
  )?.[1] ?? "";
  assert.match(voiceRule, /--cp-composer-trim:\s*calc\(\(var\(--cp-touch,\s*44px\) - var\(--cp-tab-height,\s*32px\)\) \/ 2\)/);
  assert.match(voiceRule, /border:\s*var\(--cp-composer-trim\) solid transparent/);

  const sendRule = css.match(
    /\.interview-app\.interview-app \.ia-chat button\.ia-chat-send:not\(\.ia-chat-send-label\)\s*\{([^}]+)\}/,
  )?.[1] ?? "";
  assert.match(sendRule, /--cp-composer-trim:\s*calc\(\(var\(--cp-touch,\s*44px\) - var\(--cp-tab-height,\s*32px\)\) \/ 2\)/);
  assert.match(sendRule, /border:\s*var\(--cp-composer-trim\) solid transparent/);

  const emptyToolbar = css.match(
    /:has\(\.ia-chat-voice-companion-cta\) button\.ia-composer-toolbar-pill:not\(\.ia-composer-thinking-pill\)\s*\{([^}]+)\}/,
  )?.[1] ?? "";
  assert.match(emptyToolbar, /width:\s*var\(--cp-tab-height,\s*32px\)/);
  assert.match(emptyToolbar, /height:\s*var\(--cp-touch,\s*44px\)/);
  assert.match(emptyToolbar, /border-block-width:\s*var\(--cp-composer-trim\)/);
  assert.match(emptyToolbar, /border-radius:\s*calc\(var\(--cp-tab-height,\s*32px\) \/ 2\) \/ calc\(var\(--cp-touch,\s*44px\) \/ 2\)/);

  const emptyVoiceCta = css.match(
    /:has\(\.ia-chat-voice-companion-cta\) \.ia-chat-voice-companion-cta\s*\{([^}]+)\}/,
  )?.[1] ?? "";
  assert.match(emptyVoiceCta, /height:\s*44px/);
  assert.match(emptyVoiceCta, /min-height:\s*44px/);
  assert.match(emptyVoiceCta, /border-block-width:\s*var\(--cp-composer-trim\)/);
  assert.match(emptyVoiceCta, /border-radius:\s*calc\(var\(--cp-tab-height,\s*32px\) \/ 2\) \/ calc\(var\(--cp-touch,\s*44px\) \/ 2\)/);
  assert.match(emptyVoiceCta, /background-clip:\s*padding-box/);

  const emptyMic = css.match(
    /:has\(\.ia-chat-voice-companion-cta\) \.ia-composer-minimal-right :is\(\.cp-voice-trigger--bar, \.cp-voice-trigger--compact\)\s*\{([^}]+)\}/,
  )?.[1] ?? "";
  assert.match(emptyMic, /height:\s*44px/);
  assert.match(emptyMic, /border-block-width:\s*var\(--cp-composer-trim\)/);
  assert.match(emptyMic, /border-inline-width:\s*var\(--cp-composer-inline-trim\)/);
});

test("paired primary and secondary mobile action bars unify painted height to --cp-field-height without breaking ghost, danger, podcast, or solo CTAs", async () => {
  const css = await readFile(MOBILE_CONTROLS, "utf8");
  const pairedIdx = css.indexOf(".ib-v5-twin-hero-actions .ib-v5-btn,");
  assert.ok(pairedIdx > 0, "expected paired action-bar rule in mobile-controls.css");
  const pairedBlock = css.slice(pairedIdx, pairedIdx + 1200);
  assert.match(pairedBlock, /\.ia-settings \.lms-btn-row :is\(\.lms-primary-btn, \.lms-secondary-btn\)/);
  assert.match(pairedBlock, /\.ia-settings \.ia-settings-actions :is\(\.cp-btn, \.lms-primary-btn, \.lms-secondary-btn\)/);
  assert.match(pairedBlock, /\.ial-page :has\(> \.ial-button\.ial-primary:not\(\.cp-pod-play-main\)\):has\(> \.ial-button:not\(\.ial-primary\)\) > \.ial-button:not\(\.cp-pod-play-main\)/);
  assert.match(pairedBlock, /--trim:\s*calc\(\(var\(--cp-touch\) - var\(--cp-field-height\)\) \/ 2\)/);
  assert.match(pairedBlock, /height:\s*auto/);
  assert.match(pairedBlock, /\.cp-btn:not\(\.cp-btn--primary\):not\(\.cp-btn--ghost\):not\(\.cp-btn--danger\)/);
  assert.match(pairedBlock, /&\.cp-btn--danger[\s\S]*--cp-status-gap-border/);

  assert.match(
    css,
    /:has\(> \.ib-v5-btn--primary:not\(\.ib-v5-btn--sm\), > \.ib-v5-btn--cinnabar:not\(\.ib-v5-btn--sm\)\):has\(> \.ib-v5-btn:not\(\.ib-v5-btn--primary\):not\(\.ib-v5-btn--cinnabar\)\) > \.ib-v5-btn/,
  );
  // Solo primary CTAs remain governed by --cp-primary-height.
  assert.match(css, /\.cp-auth-primary-btn[\s\S]*--cp-primary-height/);
});

test("mobile OS terminal tabs and copy button share uniform 30px painted height inside 44px touch targets", async () => {
  const css = await readFile(TERMINAL_CSS, "utf8");
  const mobileBlock = css.slice(css.indexOf("@media (max-width: 768px), (pointer: coarse)"));
  assert.match(mobileBlock, /border:\s*0 solid transparent/);
  assert.match(mobileBlock, /border-block-width:\s*7px/);
  assert.match(mobileBlock, /background-clip:\s*padding-box/);
  assert.match(mobileBlock, /\.ib-os-tab-btn\.is-active[\s\S]*box-shadow:\s*inset 0 0 0 1px/);
  assert.match(mobileBlock, /\.ib-os-copy-btn[\s\S]*box-shadow:\s*inset 0 0 0 1px/);
});

test("composer toolbar reserves horizontal budget for model picker labels on 360px, 390px, and desktop split-pane while keeping uniform heights", async () => {
  const [mobileCss, chatCss] = await Promise.all([
    readFile(MOBILE_NATIVE, "utf8"),
    readFile(CHAT_CSS, "utf8"),
  ]);

  const basePickerWrap = mobileCss.match(
    /\.interview-app\.interview-app \.cp-model-picker-wrap\s*\{([^}]+)\}/,
  )?.[1] ?? "";
  const baseMaxW = Number(basePickerWrap.match(/max-width:\s*(\d+)px/)?.[1] ?? 0);
  assert.ok(baseMaxW >= 168, `expected mobile .cp-model-picker-wrap max-width >= 168px, got ${baseMaxW}`);

  const emptyPickerWrap = mobileCss.match(
    /:has\(\.ia-chat-voice-companion-cta\) \.cp-model-picker-wrap\s*\{([^}]+)\}/,
  )?.[1] ?? "";
  const emptyMaxW = Number(emptyPickerWrap.match(/max-width:\s*(\d+)px/)?.[1] ?? 0);
  assert.ok(emptyMaxW >= 160, `expected empty-chat .cp-model-picker-wrap max-width >= 160px, got ${emptyMaxW}`);

  assert.match(
    mobileCss,
    /@media \(min-width: 390px\)\s*\{[\s\S]{0,600}button\.ia-composer-thinking-pill/,
    "thinking pill text label must wait until >=390px so 360px active sessions do not crush the model picker",
  );
  assert.doesNotMatch(
    mobileCss,
    /@media \(min-width: 360px\)\s*\{[\s\S]{0,600}button\.ia-composer-thinking-pill/,
    "thinking pill text label must not expand at 360px",
  );

  const compactVoiceBlocks = [...mobileCss.matchAll(/@media \(max-width: 379px\)\s*\{([\s\S]*?)\n  \}/g)].map((m) => m[1]);
  assert.ok(
    compactVoiceBlocks.some((block) =>
      /:has\(\.ia-chat-voice-companion-cta\) \.ia-chat-voice-companion-cta\s*\{[\s\S]*width:\s*34px[\s\S]*height:\s*44px[\s\S]*border:\s*0 solid transparent[\s\S]*border-block-width:\s*var\(--cp-composer-trim\)/.test(block)
      && /:has\(\.ia-chat-voice-companion-cta\) \.ia-chat-voice-companion-cta > span\s*\{[\s\S]*display:\s*none/.test(block),
    ),
    "expected @media (max-width: 379px) to compact voice companion CTA to 34x44 icon circle with 32px painted height",
  );

  const split540Block = chatCss.match(
    /@container composer-bar \(max-width: 540px\)\s*\{([\s\S]*?)\n  \}\s*\n\s*@container composer-bar \(max-width: 485px\)/,
  )?.[1] ?? "";
  assert.match(split540Block, /\.cp-model-picker-btn \.cp-model-picker-badges\s*\{[\s\S]*display:\s*none/);
  assert.match(split540Block, /\.ia-chat button\.cp-model-picker-btn\s*\{[\s\S]*max-width:\s*min\(200px,\s*100%\)/);

  const split485Block = chatCss.match(
    /@container composer-bar \(max-width: 485px\)\s*\{([\s\S]*?)\n  \}\s*\n\s*@container composer-bar \(max-width: 420px\)/,
  )?.[1] ?? "";
  assert.match(split485Block, /\.ia-chat button\.cp-model-picker-btn\s*\{[\s\S]*max-width:\s*min\(180px,\s*100%\)/);

  const split420Block = chatCss.match(
    /@container composer-bar \(max-width: 420px\)\s*\{([\s\S]*?)\n  \}\s*\n\s*@container composer-bar \(max-width: 380px\)/,
  )?.[1] ?? "";
  assert.match(split420Block, /\.ia-chat button\.cp-model-picker-btn\s*\{[\s\S]*max-width:\s*min\(176px,\s*100%\)/);
});

test("workspace, auth, and dev topbars unify desktop heights and preserve 44px touch targets with painted-vs-hit trim", async () => {
  const [interviewCss, authCss, mobileAuthCss, devCss] = await Promise.all([
    readFile(new URL("../src/interview/interview.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/auth/auth.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/mobile/mobile-auth.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/dev/devTelemetry.css", import.meta.url), "utf8"),
  ]);

  // Workspace desktop .ia-cmdk-trigger aligns to 32px alongside siblings
  const cmdkRule = interviewCss.match(/\.ia-cmdk-trigger\s*\{([^}]*)\}/)?.[1] ?? "";
  assert.match(cmdkRule, /height:\s*32px;/);

  // Desktop/tablet touch topbar keeps 32px painted chrome inside 44px hit boxes (mutually exclusive with mobile shell)
  assert.match(
    interviewCss,
    /@media \(pointer: coarse\) and \(min-width: 769px\) and \(min-height: 501px\),\s*\(pointer: coarse\) and \(min-width: 1121px\)\s*\{[\s\S]*?\.interview-app \.ia-topbar :is\(\.ib-v5-edge-capsule, \.ia-cmdk-trigger, \.ia-task-center-trigger\)\s*\{[^}]*justify-content:\s*center;[\s\S]*?\.interview-app \.ia-topbar \.ib-v5-theme-pill::before\s*\{[\s\S]*?inset:\s*6px 0;[\s\S]*?\.interview-app \.ia-topbar \.ib-v5-theme-seg\s*\{[\s\S]*?justify-content:\s*center;[\s\S]*?height:\s*44px;[\s\S]*?border:\s*0 solid transparent;[\s\S]*?border-block-width:\s*9px;/,
  );
  assert.match(
    interviewCss,
    /\.interview-app \.ia-topbar \.ib-v5-edge-capsule:is\(\.is-offline, \.is-online, \.is-demo, :hover\)\s*\{[^}]*border-color:\s*transparent;/,
  );

  // Auth desktop theme pill matches 34px util button and touch laptops share painted-vs-hit trim
  const authThemeBtn = authCss.match(/\.cp-auth-theme-pill button\s*\{([^}]*)\}/)?.[1] ?? "";
  assert.match(authThemeBtn, /min-height:\s*1\.625rem;/);
  assert.match(
    mobileAuthCss,
    /@media \(max-width: 768px\), \(pointer: coarse\)\s*\{[\s\S]*?\.cp-auth-root \.cp-auth-util-btn\s*\{[\s\S]*?border:\s*0 solid transparent;[\s\S]*?\.cp-auth-root \.cp-auth-theme-pill::before\s*\{/,
  );

  // Mobile & touch DevTelemetry controls decouple compact painted height from 44px ::after touch targets
  assert.match(
    devCss,
    /@media \(max-width: 768px\), \(pointer: coarse\)[\s\S]*?\.cp-dev-shell \.cp-dev-back-btn\s*\{[^}]*position:\s*relative;[^}]*height:\s*32px;[\s\S]*?\.cp-dev-shell \.cp-dev-back-btn::after\s*\{[^}]*min-width:\s*44px;[^}]*min-height:\s*44px;[\s\S]*?\.cp-dev-shell \.cp-dev-win-btn\s*\{[^}]*position:\s*relative;[^}]*min-width:\s*36px;[\s\S]*?\.cp-dev-shell \.cp-dev-win-btn::after\s*\{[^}]*inset-inline:\s*0;[^}]*height:\s*44px;[\s\S]*?\.cp-dev-shell \.cp-dev-seg-group\.is-three-up \.cp-dev-seg-btn::after\s*\{[^}]*inset-inline:\s*0;[^}]*height:\s*44px;/,
  );
});

test("empty-chat mobile composer >=360px decouples 32px painted circles/pills from non-overlapping ::after touch targets", async () => {
  const mobileCss = await readFile(MOBILE_NATIVE, "utf8");
  const idx = mobileCss.indexOf("/* QA-A2 decoupled >=360px composer touch targets */");
  assert.ok(idx > 0, "expected >=360px decoupled composer touch-target block in mobile-native.css");
  const block = mobileCss.slice(idx, idx + 4200);
  assert.match(block, /@media \(min-width: 360px\)/);
  assert.match(block, /\.ia-composer-minimal-left\s*\{[^}]*gap:\s*5px;/);
  assert.match(block, /\.ia-composer-minimal-right\s*\{[^}]*gap:\s*5px;/);
  assert.match(block, /position:\s*relative;/);
  assert.match(block, /height:\s*var\(--cp-tab-height,\s*32px\);/);
  assert.match(block, /border:\s*0;/);
  assert.match(block, /border-radius:\s*9999px;/);
  assert.match(block, /inset-block:\s*calc\(\(var\(--cp-tab-height,\s*32px\) - var\(--cp-touch,\s*44px\)\) \/ 2\);/);
  assert.match(block, /inset-inline:\s*-2px;/);
  assert.match(block, /@media \(min-width: 360px\) and \(max-width: 379px\)/);
  assert.match(block, /\.ia-chat-voice-companion-cta::after\s*\{[^}]*inset-inline:\s*-2px;/);
});
