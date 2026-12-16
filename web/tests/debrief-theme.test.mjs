import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const chat = new URL("../src/interview/chat/chat.css", import.meta.url);
const tokens = new URL("../src/interview/styles/tokens-v4.css", import.meta.url);
function block(css, selector) {
  const start = css.indexOf(`${selector} {`);
  assert.ok(start >= 0, `Missing ${selector}`);
  return css.slice(start, css.indexOf("}", start) + 1);
}
function luminance(hex) {
  const channels = hex.slice(1).match(/../g).map(x => parseInt(x, 16) / 255)
    .map(x => x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
  return channels.reduce((v, x, i) => v + x * [0.2126, 0.7152, 0.0722][i], 0);
}
function contrast(a, b) {
  const x = luminance(a), y = luminance(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

test("Debrief modal and entry controls use valid theme surfaces and readable text in both themes", async (t) => {
  const css = await readFile(chat, "utf8");
  const modal = block(css, ".cp-debrief-modal-card");
  assert.match(modal, /background:\s*var\(--cp-bg-elevated\)/);
  assert.match(modal, /color:\s*var\(--cp-text-primary\)/);
  assert.doesNotMatch(modal, /--cp-surface,|--cp-text,/);
  assert.match(css, /\.interview-app \.cp-debrief-panel button[\s\S]*?color:\s*var\(--cp-text-primary\)/);
  assert.match(css, /\.interview-app \.cp-debrief-panel \.cp-debrief-panel__tabs button\.is-active[\s\S]*?background:\s*var\(--cp-accent-tint\)/);
  const raw = await readFile(tokens, "utf8");
  for (const selector of [".interview-app", '.interview-app[data-interview-theme="dark"]']) {
    const values = new Map([...block(raw, selector).matchAll(/(--cp-[\w-]+):\s*(#[0-9a-f]{6})\s*;/gi)].map(m => [m[1], m[2]]));
    for (const [fg, bg] of [
      ["--cp-text-primary", "--cp-bg-elevated"], ["--cp-text-primary", "--cp-bg-well"],
      ["--cp-text-primary", "--cp-surface-recessed"], ["--cp-text-placeholder", "--cp-surface-recessed"],
      ["--cp-text-placeholder", "--cp-bg-well"], ["--cp-text-secondary", "--cp-bg-well"], ["--cp-text-secondary", "--cp-bg-elevated"],
      ["--cp-accent-text", "--cp-accent-tint"],
    ]) {
      const ratio = contrast(values.get(fg), values.get(bg));
      t.diagnostic(`${selector} ${fg} on ${bg}: ${ratio.toFixed(2)}:1`);
      assert.ok(ratio >= 4.5, `${selector} ${fg} on ${bg}: ${ratio.toFixed(2)}:1`);
    }
  }
});
