import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { resolveExplorableFrameUrl } from "../src/api/curriculum.ts";
import {
  normalizeJsonPayload,
  parseExplorableHtmlFile,
} from "../src/interview/library/CurriculumImportModal.tsx";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(__dirname, "..");

test("resolveExplorableFrameUrl enforces path prefix and appends theme", () => {
  const light = resolveExplorableFrameUrl("/api/v1/study/notes/12/explorable?v=3&ticket=abc.def", "light");
  assert.ok(light);
  assert.match(light, /\/api\/v1\/study\/notes\/12\/explorable\?v=3&ticket=abc\.def&theme=light$/);

  const dark = resolveExplorableFrameUrl("/api/v1/study/notes/12/explorable", "dark");
  assert.ok(dark);
  assert.match(dark, /\/api\/v1\/study\/notes\/12\/explorable\?theme=dark$/);

  assert.equal(resolveExplorableFrameUrl("https://evil.example/x.html", "light"), null);
  assert.equal(resolveExplorableFrameUrl("javascript:alert(1)", "light"), null);
  assert.equal(resolveExplorableFrameUrl("", "light"), null);
});

test("parseExplorableHtmlFile extracts title, slug key, order_no, and enforces 256 KB cap", () => {
  const sample = `<!doctype html><html><head><title>05A &middot; Prefix KV-Cache</title></head><body><h1>Heading</h1><p>Content</p></body></html>`;
  const draft = parseExplorableHtmlFile("05a-prefix-kv-cache.html", sample, false);
  assert.equal(draft.external_key, "05a-prefix-kv-cache");
  assert.equal(draft.order_no, "5");
  assert.match(draft.title, /05A/);
  assert.equal(draft.body_html, sample);

  const oversized = "<html><body>" + "x".repeat(260 * 1024) + "</body></html>";
  assert.throws(() => parseExplorableHtmlFile("huge.html", oversized, false), /256 KB/);
  assert.throws(() => parseExplorableHtmlFile("empty.html", "", true), /empty/i);
});

test("normalizeJsonPayload accepts html_explorable single lesson and batch items", () => {
  const single = normalizeJsonPayload(
    {
      external_key: "05a_kv",
      title: "05A",
      content_format: "html_explorable",
      body_html: "<!doctype html><html><body><h1>Hi</h1></body></html>",
    },
    false,
  );
  assert.equal(single.length, 1);
  assert.equal(single[0].content_format, "html_explorable");

  const batch = normalizeJsonPayload({ items: single }, true);
  assert.equal(batch.length, 1);
});

test("ExplorableHtmlFrame strictly enforces opaque sandbox, allowlisted postMessage, and stable frameReady on section jump", () => {
  const src = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/study-pane/ExplorableHtmlFrame.tsx"),
    "utf8",
  );
  const sandboxAttr = src.match(/sandbox="([^"]+)"/);
  assert.equal(sandboxAttr?.[1], "allow-scripts");
  assert.doesNotMatch(sandboxAttr?.[1] || "", /allow-same-origin|allow-top-navigation|allow-popups|allow-forms/);
  assert.match(src, /ev\.source\s*!==\s*targetWin/);
  assert.match(src, /ev\.origin\s*!==\s*"null"/);
  assert.match(src, /MAX_QUOTED_LEN\s*=\s*900/);
  assert.match(src, /referrerPolicy="no-referrer"/);
  // Regression guard for P1-6: setFrameReady(false) effect must NOT depend on activeSectionId
  const resetMatch = src.match(/useEffect\(\(\)\s*=>\s*\{\s*setFrameReady\(false\);[\s\S]*?\},\s*\[([^\]]+)\]\);/);
  assert.ok(resetMatch, "expected dedicated frameReady reset effect");
  assert.doesNotMatch(resetMatch[1], /activeSectionId|note\.sections/);
  assert.match(src, /isExplorableTicketExpiring/);
});

test("CurriculumAuthorModal exposes HTML explorable format selector and forwards content_format", () => {
  const src = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/library/CurriculumAuthorModal.tsx"),
    "utf8",
  );
  assert.match(src, /data-testid="author-format-markdown"/);
  assert.match(src, /data-testid="author-format-html"/);
  assert.match(src, /content_format:\s*contentFormat/);
});
