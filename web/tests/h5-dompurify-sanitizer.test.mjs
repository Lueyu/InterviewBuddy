import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { chromium } from "playwright-core";
import { sanitizeMermaidSvg, sanitizeReviewAnswer } from "../src/lib/sanitizeReviewAnswer.ts";
import { findChromiumExecutable } from "./e2e/chromium.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(__dirname, "..");

test("H5 source contract: sanitizeReviewAnswer uses DOMPurify (no hand-written template walker) and MermaidCanvas sanitizes SVG", () => {
  const sanitizerSource = fs.readFileSync(
    path.join(WEB_ROOT, "src", "lib", "sanitizeReviewAnswer.ts"),
    "utf8",
  );
  assert.match(sanitizerSource, /import\s+DOMPurify\s+from\s+["']dompurify["']/);
  assert.doesNotMatch(
    sanitizerSource,
    /document\.createElement\(\s*["']template["']\s*\)/,
    "hand-written template DOM walker must be removed in favor of DOMPurify",
  );
  assert.match(sanitizerSource, /export\s+function\s+sanitizeReviewAnswer\b/);
  assert.match(sanitizerSource, /export\s+function\s+sanitizeMermaidSvg\b/);

  const mermaidSource = fs.readFileSync(
    path.join(WEB_ROOT, "src", "interview", "study-pane", "MermaidCanvas.tsx"),
    "utf8",
  );
  assert.match(mermaidSource, /import\s*\{[^}]*\bsanitizeMermaidSvg\b[^}]*\}\s*from/);
  assert.match(mermaidSource, /setSvgHtml\(\s*sanitizeMermaidSvg\(\s*svg\s*\)\s*\)/);
});

test("H5 SSR/Node fallback escapes HTML characters when window is undefined", () => {
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  try {
    if ("window" in globalThis) {
      delete globalThis.window;
    }

    assert.equal(sanitizeReviewAnswer(""), "");
    assert.equal(sanitizeMermaidSvg(""), "");

    const payload = `<script>alert("xss" & '1')</script><img src=x onerror=alert(1)>`;
    const escaped = sanitizeReviewAnswer(payload);
    assert.equal(
      escaped,
      "&lt;script&gt;alert(&quot;xss&quot; &amp; &#39;1&#39;)&lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;",
    );
    assert.doesNotMatch(escaped, /<script|<img/i);

    const svgPayload = `<svg onload="alert('x')"><script>1</script></svg>`;
    const escapedSvg = sanitizeMermaidSvg(svgPayload);
    assert.equal(
      escapedSvg,
      "&lt;svg onload=&quot;alert(&#39;x&#39;)&quot;&gt;&lt;script&gt;1&lt;/script&gt;&lt;/svg&gt;",
    );
  } finally {
    if (prevWindow) {
      Object.defineProperty(globalThis, "window", prevWindow);
    } else {
      delete globalThis.window;
    }
  }
});

test("H5 fails closed to HTML escaping when window exists without a supported DOM (DOMPurify.isSupported === false)", () => {
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  try {
    Object.defineProperty(globalThis, "window", {
      value: { document: { nodeType: 0 } },
      configurable: true,
      writable: true,
    });

    const dirty = `<script>alert(1)</script><a href="javascript:alert(1)">click</a>`;
    const reviewOut = sanitizeReviewAnswer(dirty);
    assert.doesNotMatch(reviewOut, /<script|<a\b/i);
    assert.match(reviewOut, /&lt;script&gt;/);

    const svgOut = sanitizeMermaidSvg(`<svg onload=alert(1)></svg>`);
    assert.doesNotMatch(svgOut, /<svg/i);
    assert.match(svgOut, /&lt;svg/);
  } finally {
    if (prevWindow) {
      Object.defineProperty(globalThis, "window", prevWindow);
    } else {
      delete globalThis.window;
    }
  }
});

test("H5 real DOMPurify execution in Chromium blocks XSS payloads and enforces strict review + Mermaid policies", async (t) => {
  const executablePath = findChromiumExecutable();
  if (!executablePath) {
    t.skip("No Chromium binary available in this environment for in-browser DOMPurify test");
    return;
  }

  const tsSource = fs.readFileSync(
    path.join(WEB_ROOT, "src", "lib", "sanitizeReviewAnswer.ts"),
    "utf8",
  );
  const transpiled = ts
    .transpileModule(tsSource, {
      compilerOptions: {
        module: ts.ModuleKind.ESNext,
        target: ts.ScriptTarget.ES2022,
      },
      fileName: "sanitizeReviewAnswer.ts",
    })
    .outputText.replace(/from\s+["']dompurify["']/g, 'from "/dompurify.mjs"');

  const dompurifySource = fs.readFileSync(
    path.join(WEB_ROOT, "node_modules", "dompurify", "dist", "purify.es.mjs"),
    "utf8",
  );

  const server = http.createServer((req, res) => {
    const urlPath = (req.url || "/").split("?")[0];
    if (urlPath === "/") {
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
      res.end("<!doctype html><html><head><meta charset='utf-8'></head><body><div id='mount'></div></body></html>");
      return;
    }
    if (urlPath === "/dompurify.mjs") {
      res.writeHead(200, { "Content-Type": "application/javascript; charset=utf-8" });
      res.end(dompurifySource);
      return;
    }
    if (urlPath === "/sanitizeReviewAnswer.mjs") {
      res.writeHead(200, { "Content-Type": "application/javascript; charset=utf-8" });
      res.end(transpiled);
      return;
    }
    res.writeHead(404);
    res.end("Not Found");
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  const baseUrl = `http://127.0.0.1:${port}`;
  let browser;

  try {
    browser = await chromium.launch({
      executablePath,
      headless: true,
      args: process.platform === "linux" ? ["--no-sandbox", "--disable-dev-shm-usage"] : [],
    });
    const page = await browser.newPage();
    const pageErrors = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });

    const results = await page.evaluate(async () => {
      const modulePath = "/sanitizeReviewAnswer.mjs";
      const mod = await import(modulePath);
      const { sanitizeReviewAnswer: cleanAnswer, sanitizeMermaidSvg: cleanSvg } = mod;

      window.__xssTriggered = [];

      const reviewCases = {
        scriptTag: cleanAnswer(`<p class="ans-tldr evil">Safe</p><script>window.__xssTriggered.push("script")</script>`),
        imgOnerror: cleanAnswer(`<img src="x" onerror="window.__xssTriggered.push('img')"><strong>Keep</strong>`),
        jsHref: cleanAnswer(`<a href="javascript:alert(1)" onclick="window.__xssTriggered.push('js')">BadLink</a>`),
        mailtoAndRelative: cleanAnswer(`<a href="mailto:test@example.com">Mail</a><a href="/internal">Rel</a>`),
        validHttps: cleanAnswer(`<a href="https://example.com/guide?a=1" class="tag evil-cls" data-track="1" aria-label="secret">Docs</a>`),
        svgOnload: cleanAnswer(`<svg onload="window.__xssTriggered.push('svg')"><circle r="5"/></svg><span>Text</span>`),
        iframeTag: cleanAnswer(`<iframe src="https://evil.example"></iframe><p>After</p>`),
        disallowedClassAndData: cleanAnswer(`<div class="evil-only" data-x="1" aria-hidden="true" href="https://example.com">Clean</div>`),
        detailsOpen: cleanAnswer(`<details><summary>Summary</summary><p>Detail</p></details>`),
        tableSpans: cleanAnswer(`<table><tbody><tr><td colspan="2" rowspan="12">Cell</td><th colspan="9999" rowspan="bad">Head</th></tr></tbody></table><p colspan="2">NotCell</p>`),
        olStart: cleanAnswer(`<ol start="5"><li>Five</li></ol><ol start="1000"><li>Overflow</li></ol><ul start="2"><li>UL</li></ul>`),
      };

      const mermaidDirty = [
        `<svg id="mmd-1" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 80" onload="window.__xssTriggered.push('svg-onload')" data-evil="1">`,
        `<style>#mmd-1 .node rect { fill: #fffefa; }</style>`,
        `<script>window.__xssTriggered.push("svg-script")</script>`,
        `<iframe src="https://evil.example"></iframe>`,
        `<g class="node" onclick="window.__xssTriggered.push('svg-click')">`,
        `<rect width="120" height="40" rx="6"></rect>`,
        `<foreignObject width="120" height="40"><div xmlns="http://www.w3.org/1999/xhtml"><span class="nodeLabel">Agent Loop</span><img src="x" onerror="window.__xssTriggered.push('fo-img')"></div></foreignObject>`,
        `<a href="javascript:alert(1)"><text x="10" y="20">Link</text></a>`,
        `</g>`,
        `</svg>`,
      ].join("");

      const mermaidClean = cleanSvg(mermaidDirty);

      const mount = document.getElementById("mount");
      mount.innerHTML = Object.values(reviewCases).join("\n") + "\n" + mermaidClean;

      // Allow any accidental microtask/img error handler to fire
      await new Promise((resolve) => setTimeout(resolve, 60));

      return {
        reviewCases,
        mermaidClean,
        xssTriggered: window.__xssTriggered,
        hasScriptEl: Boolean(mount.querySelector("script")),
        hasIframeEl: Boolean(mount.querySelector("iframe")),
        hasImgEl: Boolean(mount.querySelector("img")),
        mountedDetailsOpen: mount.querySelector("details")?.hasAttribute("open") ?? false,
        mermaidNodeLabel: mount.querySelector("svg foreignObject .nodeLabel")?.textContent ?? "",
      };
    });

    assert.deepEqual(pageErrors, [], `Expected 0 page errors, got: ${pageErrors.join("; ")}`);
    assert.deepEqual(results.xssTriggered, [], `No injected script/handler may execute: ${JSON.stringify(results.xssTriggered)}`);
    assert.equal(results.hasScriptEl, false);
    assert.equal(results.hasIframeEl, false);

    // 1. <script> removed + class allowlist applied
    assert.doesNotMatch(results.reviewCases.scriptTag, /<script|__xssTriggered/i);
    assert.match(results.reviewCases.scriptTag, /<p class="ans-tldr">Safe<\/p>/);

    // 2. <img onerror> removed
    assert.doesNotMatch(results.reviewCases.imgOnerror, /<img|onerror/i);
    assert.match(results.reviewCases.imgOnerror, /<strong>Keep<\/strong>/);

    // 3. javascript: href stripped
    assert.doesNotMatch(results.reviewCases.jsHref, /javascript:|href=|onclick/i);
    assert.match(results.reviewCases.jsHref, /<a>BadLink<\/a>/);

    // 4. non-http(s) href stripped
    assert.doesNotMatch(results.reviewCases.mailtoAndRelative, /href=|mailto:|\/internal/i);

    // 5. valid https link gets target="_blank" rel="noopener noreferrer", allowed class kept, data/aria stripped
    assert.match(results.reviewCases.validHttps, /href="https:\/\/example\.com\/guide\?a=1"/);
    assert.match(results.reviewCases.validHttps, /target="_blank"/);
    assert.match(results.reviewCases.validHttps, /rel="noopener noreferrer"/);
    assert.match(results.reviewCases.validHttps, /class="tag"/);
    assert.doesNotMatch(results.reviewCases.validHttps, /evil-cls|data-track|aria-label/);

    // 6. <svg onload> removed in review answers
    assert.doesNotMatch(results.reviewCases.svgOnload, /<svg|onload|<circle/i);
    assert.match(results.reviewCases.svgOnload, /<span>Text<\/span>/);

    // 7. <iframe> removed
    assert.doesNotMatch(results.reviewCases.iframeTag, /<iframe|evil\.example/i);
    assert.match(results.reviewCases.iframeTag, /<p>After<\/p>/);

    // 8. disallowed class, data-*, aria-*, and non-<a> href removed
    assert.equal(results.reviewCases.disallowedClassAndData, "<div>Clean</div>");

    // 9. <details> gets open attribute
    assert.match(results.reviewCases.detailsOpen, /<details open="">/);
    assert.equal(results.mountedDetailsOpen, true);

    // 10. colspan/rowspan validated on td/th only with 1-3 digits
    assert.match(results.reviewCases.tableSpans, /<td[^>]*colspan="2"[^>]*rowspan="12"|<td[^>]*rowspan="12"[^>]*colspan="2"/);
    assert.doesNotMatch(results.reviewCases.tableSpans, /colspan="9999"|rowspan="bad"/);
    assert.match(results.reviewCases.tableSpans, /<p>NotCell<\/p>/);

    // 11. start validated on ol only with 1-3 digits
    assert.match(results.reviewCases.olStart, /<ol start="5">/);
    assert.doesNotMatch(results.reviewCases.olStart, /start="1000"|start="2"/);

    // 12. Mermaid SVG sanitization: dangerous tags/attrs stripped, foreignObject HTML label preserved
    assert.doesNotMatch(results.mermaidClean, /<script|<iframe|onload=|onclick=|onerror=|data-evil=|javascript:/i);
    assert.match(results.mermaidClean, /<svg\b/i);
    assert.match(results.mermaidClean, /<rect\b/i);
    assert.equal(results.mermaidNodeLabel, "Agent Loop");
  } finally {
    await browser?.close();
    await new Promise((resolve) => server.close(resolve));
  }
});
