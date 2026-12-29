import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const CHAT_CSS = new URL("../src/interview/chat/chat.css", import.meta.url);
const MOBILE_NATIVE = new URL("../src/interview/mobile/mobile-native.css", import.meta.url);
const CURRICULUM_AUTHOR_CSS = new URL("../src/interview/library/curriculumAuthor.css", import.meta.url);

test("mobile reply action rail trims thumbs-up/down, speaking, note, and hover states flush with --cp-tab-height inside 44px touch targets", async () => {
  const css = await readFile(CHAT_CSS, "utf8");

  // Hover must not override active thumbs-up/down semantic color/tint.
  assert.match(css, /\.ia-chat button\.ia-minimal-action-btn\.ia-msg-fb-btn\.is-up,\s*\.ia-chat button\.ia-minimal-action-btn\.ia-msg-fb-btn\.is-up:not\(:disabled\):hover/);
  assert.match(css, /\.ia-chat button\.ia-minimal-action-btn\.ia-msg-fb-btn\.is-down,\s*\.ia-chat button\.ia-minimal-action-btn\.ia-msg-fb-btn\.is-down:not\(:disabled\):hover/);

  const mobileRailStart = css.indexOf(".ia-chat .ia-minimal-reply-footer[data-mobile] :is(button.ia-minimal-action-btn");
  assert.ok(mobileRailStart > 0, "expected mobile reply action rail rule");
  const mobileBlock = css.slice(mobileRailStart, mobileRailStart + 5200);
  assert.match(mobileBlock, /--cp-action-trim:\s*calc\(\(var\(--cp-touch,\s*44px\) - var\(--cp-tab-height,\s*32px\)\) \/ 2\)/);
  assert.match(mobileBlock, /border:\s*0 solid transparent/);
  assert.match(mobileBlock, /border-block-width:\s*var\(--cp-action-trim\)/);
  assert.match(mobileBlock, /background-clip:\s*padding-box/);
  assert.match(mobileBlock, /\.ia-msg-fb-btn\.is-up[\s\S]*border-color:\s*transparent[\s\S]*background-clip:\s*padding-box[\s\S]*box-shadow:\s*inset 0 0 0 1px/);
  assert.match(mobileBlock, /\.ia-msg-fb-btn\.is-down[\s\S]*border-color:\s*transparent[\s\S]*background-clip:\s*padding-box[\s\S]*box-shadow:\s*inset 0 0 0 1px/);

  // Thumbs-down drawer chips and footer controls align inside 44px touch targets.
  assert.match(mobileBlock, /button\.ia-msg-reason-chip[\s\S]*--cp-chip-trim[\s\S]*background-clip:\s*padding-box/);
  assert.match(mobileBlock, /button\.ia-msg-reason-chip\.is-selected[\s\S]*border-color:\s*transparent[\s\S]*background-clip:\s*padding-box/);
  assert.match(mobileBlock, /\.ia-msg-feedback-drawer-foot :is\(button\.ia-msg-fb-cancel, button\.ia-msg-fb-confirm\)[\s\S]*--cp-fb-trim[\s\S]*background-clip:\s*padding-box/);
  assert.match(mobileBlock, /\.ia-msg-feedback-drawer-foot button\.cp-voice-trigger[\s\S]*border:\s*var\(--cp-fb-trim\) solid transparent[\s\S]*background-clip:\s*padding-box/);
  assert.match(mobileBlock, /\.ia-msg-feedback-drawer-foot button\.cp-voice-trigger\.is-transcribing[\s\S]*width:\s*auto[\s\S]*border-inline-width:\s*0[\s\S]*white-space:\s*nowrap/);
});

test("mobile questions row toggle buttons preserve trimmed painted height and padding-box clip on pressed/expanded/hover states", async () => {
  const css = await readFile(MOBILE_NATIVE, "utf8");
  const idx = css.indexOf(".interview-app .ial-questions .ial-row .ial-button {");
  assert.ok(idx > 0, "expected mobile questions row button rule");
  const block = css.slice(idx, idx + 1300);
  assert.match(block, /--trim:\s*calc\(\(var\(--cp-touch,\s*44px\) - var\(--cp-tab-height,\s*32px\)\) \/ 2\)/);
  assert.match(block, /border:\s*0 solid transparent/);
  assert.match(block, /border-block-width:\s*var\(--trim\)/);
  assert.match(block, /\[aria-pressed="true"\][\s\S]*border-color:\s*transparent[\s\S]*background:\s*var\(--text-seal-bg\)\s+padding-box/);
  assert.match(block, /\[aria-expanded="true"\][\s\S]*border-color:\s*transparent[\s\S]*background:\s*var\(--text-accent-bg\)\s+padding-box/);
});

test("mobile chat tutor mode pills and exam review filter pills prevent active-state overflow and uneven wrap", async () => {
  const css = await readFile(MOBILE_NATIVE, "utf8");

  const tutorIdx = css.indexOf(".interview-app .ia-tutor-mode-pills {");
  assert.ok(tutorIdx > 0, "expected mobile tutor mode pills rule");
  const tutorBlock = css.slice(tutorIdx, tutorIdx + 1250);
  assert.match(tutorBlock, /isolation:\s*isolate/);
  assert.match(tutorBlock, /border-block-width:\s*var\(--tab-trim\)/);
  assert.match(tutorBlock, /ia-tutor-mode-pill\.is-active[\s\S]*border-color:\s*transparent[\s\S]*background-clip:\s*padding-box/);

  const filterIdx = css.indexOf(".interview-app .cp-review-pane .cp-report-filters button.cp-filter-pill,");
  assert.ok(filterIdx > 0, "expected mobile report filter pill rule");
  const filterBlock = css.slice(filterIdx, filterIdx + 1900);
  assert.match(filterBlock, /white-space:\s*nowrap/);
  assert.match(filterBlock, /\.cp-m-q-scope-pills button\.cp-m-preset-pill\s*\{[\s\S]*padding-inline:\s*4px[\s\S]*font-size:\s*clamp\(/);
  assert.match(filterBlock, /\.cp-filter-pill\.is-active[\s\S]*border-color:\s*transparent[\s\S]*background-clip:\s*padding-box/);
});

test("curriculum author mobile modal guards active, hover, and focus states from resetting padding-box or coloring trim borders", async () => {
  const css = await readFile(CURRICULUM_AUTHOR_CSS, "utf8");
  const mobileIdx = css.indexOf("@media (max-width: 768px)");
  assert.ok(mobileIdx > 0, "expected mobile media block in curriculumAuthor.css");
  const mobileBlock = css.slice(mobileIdx);

  assert.match(mobileBlock, /\.cp-author-close-btn:hover:not\(:disabled\)[\s\S]*border-color:\s*transparent[\s\S]*background-clip:\s*padding-box/);
  assert.match(mobileBlock, /\.cp-author-seg-btn\.is-active[\s\S]*border-color:\s*transparent[\s\S]*background-clip:\s*padding-box/);
  assert.match(mobileBlock, /\.cp-author-input:focus,\s*\.interview-app \.cp-author-select:focus[\s\S]*border-color:\s*transparent[\s\S]*background-clip:\s*padding-box/);
  assert.match(mobileBlock, /\.cp-author-foot-actions \.cp-author-btn:hover:not\(:disabled\),[\s\S]*\.cp-author-btn\.is-primary[\s\S]*border-color:\s*transparent[\s\S]*background-clip:\s*padding-box/);
  assert.match(mobileBlock, /\.cp-curr-row-update-btn:hover:not\(:disabled\)[\s\S]*border-color:\s*transparent[\s\S]*background-clip:\s*padding-box[\s\S]*box-shadow:\s*inset 0 0 0 1px var\(--cp-accent-border\)/);
});
