import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const MOBILE_NATIVE = new URL("../src/interview/mobile/mobile-native.css", import.meta.url);
const MOBILE_CONTROLS = new URL("../src/interview/mobile/mobile-controls.css", import.meta.url);
const TERMINAL_CSS = new URL("../src/public/terminal.css", import.meta.url);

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

  const emptyVoiceCta = css.match(
    /:has\(\.ia-chat-voice-companion-cta\) \.ia-chat-voice-companion-cta\s*\{([^}]+)\}/,
  )?.[1] ?? "";
  assert.match(emptyVoiceCta, /height:\s*44px/);
  assert.match(emptyVoiceCta, /min-height:\s*44px/);
  assert.match(emptyVoiceCta, /border-block-width:\s*var\(--cp-composer-trim\)/);
  assert.match(emptyVoiceCta, /background-clip:\s*padding-box/);

  const emptyMic = css.match(
    /:has\(\.ia-chat-voice-companion-cta\) \.ia-composer-minimal-right :is\(\.cp-voice-trigger--bar, \.cp-voice-trigger--compact\)\s*\{([^}]+)\}/,
  )?.[1] ?? "";
  assert.match(emptyMic, /height:\s*44px/);
  assert.match(emptyMic, /border-block-width:\s*var\(--cp-composer-trim\)/);
  assert.match(emptyMic, /border-inline-width:\s*var\(--cp-composer-inline-trim\)/);
});

test("paired primary and secondary mobile action bars unify painted height to --cp-field-height without breaking solo primary CTAs", async () => {
  const css = await readFile(MOBILE_CONTROLS, "utf8");
  assert.match(css, /\.ib-v5-twin-hero-actions \.ib-v5-btn/);
  assert.match(css, /\.ia-settings \.lms-btn-row :is\(\.lms-primary-btn, \.lms-secondary-btn\)/);
  assert.match(css, /\.ia-settings \.ia-settings-actions :is\(\.cp-btn--primary, \.cp-btn, \.lms-primary-btn, \.lms-secondary-btn\)/);
  assert.match(css, /:has\(> \.ib-v5-btn--primary, > \.ib-v5-btn--cinnabar\):has\(> \.ib-v5-btn:not\(\.ib-v5-btn--primary\):not\(\.ib-v5-btn--cinnabar\)\) > \.ib-v5-btn/);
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
