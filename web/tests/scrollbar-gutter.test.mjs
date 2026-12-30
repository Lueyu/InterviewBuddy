import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement as h, useRef } from "react";
import { act, create } from "react-test-renderer";
import { applyScrollbarGutter } from "../src/lib/scrollbarGutter.ts";
import { useScrollbarGutter } from "../src/lib/useScrollbarGutter.ts";

function fakeShell() {
  const values = new Map();
  let setCount = 0;
  return {
    values,
    get setCount() {
      return setCount;
    },
    style: {
      getPropertyValue: (key) => values.get(key) ?? "",
      setProperty: (key, value) => {
        setCount += 1;
        values.set(key, value);
      },
      removeProperty: (key) => values.delete(key),
    },
  };
}

test("applyScrollbarGutter measures a space-taking scrollbar and skips redundant writes", () => {
  const shell = fakeShell();
  const area = { offsetWidth: 960, clientWidth: 945 };
  assert.equal(applyScrollbarGutter(shell, area), 15);
  assert.equal(shell.values.get("--cp-scrollbar-gutter"), "15px");
  assert.equal(shell.setCount, 1);

  assert.equal(applyScrollbarGutter(shell, area), 15);
  assert.equal(shell.setCount, 1);

  assert.equal(applyScrollbarGutter(shell, { offsetWidth: 960, clientWidth: 943 }), 17);
  assert.equal(shell.values.get("--cp-scrollbar-gutter"), "17px");
  assert.equal(shell.setCount, 2);
});

test("applyScrollbarGutter publishes 0px for overlay scrollbars and clamps negative rounding", () => {
  const shell = fakeShell();
  assert.equal(applyScrollbarGutter(shell, { offsetWidth: 820, clientWidth: 820 }), 0);
  assert.equal(shell.values.get("--cp-scrollbar-gutter"), "0px");
  assert.equal(applyScrollbarGutter(shell, { offsetWidth: 819, clientWidth: 820 }), 0);
  assert.equal(shell.values.get("--cp-scrollbar-gutter"), "0px");
});

test("applyScrollbarGutter is a no-op when either ref is missing", () => {
  const shell = fakeShell();
  assert.equal(applyScrollbarGutter(null, { offsetWidth: 960, clientWidth: 945 }), 0);
  assert.equal(applyScrollbarGutter(shell, null), 0);
  assert.equal(shell.values.size, 0);
});

test("useScrollbarGutter observes scroll area + content child, updates on resize, and cleans up", (t) => {
  const prev = {
    ResizeObserver: globalThis.ResizeObserver,
    window: globalThis.window,
    requestAnimationFrame: globalThis.requestAnimationFrame,
    cancelAnimationFrame: globalThis.cancelAnimationFrame,
  };

  let observerCallback = null;
  const observed = [];
  let disconnected = false;
  globalThis.ResizeObserver = class {
    constructor(cb) {
      observerCallback = cb;
    }
    observe(target) {
      observed.push(target);
    }
    disconnect() {
      disconnected = true;
    }
  };

  const listeners = new Map();
  globalThis.window = {
    addEventListener(type, fn) {
      listeners.set(type, fn);
    },
    removeEventListener(type, fn) {
      if (listeners.get(type) === fn) listeners.delete(type);
    },
  };

  const pendingFrames = [];
  globalThis.requestAnimationFrame = (cb) => {
    pendingFrames.push(cb);
    return pendingFrames.length;
  };
  globalThis.cancelAnimationFrame = () => {};

  const shellNode = fakeShell();
  const contentNode = { id: "content" };
  const areaNode = { offsetWidth: 960, clientWidth: 960, firstElementChild: contentNode };

  function Harness() {
    const shell = useRef(null);
    const area = useRef(null);
    useScrollbarGutter(shell, area);
    return h(
      "div",
      { ref: shell, "data-role": "shell" },
      h("div", { ref: area, "data-role": "area" }),
    );
  }

  let view;
  t.after(() => {
    if (view) act(() => view.unmount());
    Object.assign(globalThis, prev);
  });

  act(() => {
    view = create(h(Harness), {
      createNodeMock: (el) => {
        if (el.props["data-role"] === "shell") return shellNode;
        if (el.props["data-role"] === "area") return areaNode;
        return null;
      },
    });
  });

  assert.equal(shellNode.values.get("--cp-scrollbar-gutter"), "0px");
  assert.deepEqual(observed, [areaNode, contentNode]);
  assert.equal(listeners.has("resize"), true);

  // Simulate content growing past the fold and creating a 15px classic scrollbar.
  areaNode.clientWidth = 945;
  observerCallback();
  assert.equal(pendingFrames.length, 1);
  pendingFrames.shift()();
  assert.equal(shellNode.values.get("--cp-scrollbar-gutter"), "15px");

  // Simulate window zoom changing scrollbar width to 12px.
  areaNode.clientWidth = 948;
  listeners.get("resize")();
  pendingFrames.shift()();
  assert.equal(shellNode.values.get("--cp-scrollbar-gutter"), "12px");

  act(() => view.unmount());
  view = null;
  assert.equal(disconnected, true);
  assert.equal(listeners.has("resize"), false);
  assert.equal(shellNode.values.has("--cp-scrollbar-gutter"), false);
});

test("chat.css aligns .ia-chat-content and .ia-chat-composer via --cp-scrollbar-gutter on .ia-chat-main", async () => {
  const css = await readFile(new URL("../src/interview/chat/chat.css", import.meta.url), "utf8");
  assert.match(
    css,
    /\.ia-chat-main\s*\{[^}]*--cp-scrollbar-gutter:\s*0px;[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);[^}]*padding-inline-end:\s*var\(--cp-scrollbar-gutter\);/s,
  );
  assert.match(
    css,
    /\.ia-chat-scroll\s*\{[^}]*margin-inline-end:\s*calc\(-1\s*\*\s*var\(--cp-scrollbar-gutter\)\);/s,
  );
});

async function collectCssFiles(dir) {
  const entries = await readdir(dir, { withFileTypes: true });
  const files = [];
  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      files.push(...(await collectCssFiles(fullPath)));
    } else if (entry.isFile() && entry.name.endsWith(".css")) {
      files.push(fullPath);
    }
  }
  return files;
}

function stripFirefoxScrollbarSupports(css) {
  const withoutComments = css.replace(/\/\*[\s\S]*?\*\//g, "");
  let result = "";
  let i = 0;
  const marker = "@supports not selector(::-webkit-scrollbar)";
  while (i < withoutComments.length) {
    const idx = withoutComments.indexOf(marker, i);
    if (idx === -1) {
      result += withoutComments.slice(i);
      break;
    }
    result += withoutComments.slice(i, idx);
    const openBrace = withoutComments.indexOf("{", idx + marker.length);
    if (openBrace === -1) break;
    let depth = 1;
    let cursor = openBrace + 1;
    while (cursor < withoutComments.length && depth > 0) {
      if (withoutComments[cursor] === "{") depth += 1;
      else if (withoutComments[cursor] === "}") depth -= 1;
      cursor += 1;
    }
    i = cursor;
  }
  return result;
}

function extractRuleBlock(css, marker) {
  const start = css.indexOf(marker);
  if (start === -1) return "";
  const openBrace = css.indexOf("{", start + marker.length);
  if (openBrace === -1) return "";
  let depth = 1;
  let cursor = openBrace + 1;
  while (cursor < css.length && depth > 0) {
    if (css[cursor] === "{") depth += 1;
    else if (css[cursor] === "}") depth -= 1;
    cursor += 1;
  }
  return css.slice(start, cursor);
}

test("global editorial scrollbar keeps Chromium ::-webkit-scrollbar active, hides Win32 arrows, and docks /login & /chat scrollbars to viewport edge", async () => {
  const srcRoot = fileURLToPath(new URL("../src", import.meta.url));
  const [tokensCss, baseCss, authCss, allCssFiles] = await Promise.all([
    readFile(new URL("../src/styles/tokens.css", import.meta.url), "utf8"),
    readFile(new URL("../src/styles/base.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/auth/auth.css", import.meta.url), "utf8"),
    collectCssFiles(srcRoot),
  ]);

  // Day & Night scrollbar tokens on :root AND isolated non-:root theme containers
  assert.match(tokensCss, /--sb-track:\s*#F6F3EC;/i);
  assert.match(tokensCss, /--sb-track:\s*#141311;/i);
  assert.match(tokensCss, /--sb-thumb:\s*rgba\(/);
  assert.match(
    tokensCss,
    /\[data-interview-theme="dark"\][\s\S]*\.ib-ed-root\[data-ib-theme="night"\][\s\S]*\.cp-auth-root\[data-ib-theme="night"\][\s\S]*\.cp-dev-shell\[data-dev-theme="dark"\][\s\S]*--sb-track:\s*#141311;/i,
  );
  assert.match(
    tokensCss,
    /\.interview-app\[data-interview-theme="light"\][\s\S]*\.ib-ed-root\[data-ib-theme="day"\][\s\S]*\.cp-auth-root\[data-ib-theme="day"\][\s\S]*\.cp-dev-shell\[data-dev-theme="light"\][\s\S]*--sb-track:\s*#F6F3EC;/i,
  );

  // Unified Chromium/WebKit editorial scrollbar: zero arrow buttons, Firefox guarded by @supports, mobile & touch-landscape hidden
  assert.match(baseCss, /html::-webkit-scrollbar,\s*body::-webkit-scrollbar\s*\{[^}]*width:\s*10px;/);
  assert.match(baseCss, /\*::-webkit-scrollbar-button,\s*html::-webkit-scrollbar-button,\s*body::-webkit-scrollbar-button\s*\{[^}]*display:\s*none;/);
  assert.match(baseCss, /@supports not selector\(::-webkit-scrollbar\)\s*\{[\s\S]*scrollbar-width:\s*thin;/);
  assert.match(
    baseCss,
    /@media\s*\(max-width:\s*768px\),\s*\(pointer:\s*coarse\)\s+and\s+\(max-width:\s*1120px\)\s+and\s+\(max-height:\s*500px\)\s*\{/,
  );

  // /chat locks outer document scrollbar gutter so .ia-chat-scroll sits flush at viewport right edge
  assert.match(baseCss, /html:has\(\.ia-stage\[data-page="chat"\]\),\s*body:has\(\.ia-stage\[data-page="chat"\]\)\s*\{[^}]*overflow:\s*hidden;[^}]*scrollbar-gutter:\s*auto;/);

  // /login keeps base .cp-auth-root clean (overflow-x: clip, no base gutter) and scopes scrolling + ::-webkit-scrollbar strictly to desktop
  const authBaseBlock = extractRuleBlock(authCss, ".cp-auth-root {");
  assert.match(authBaseBlock, /overflow-x:\s*clip;/);
  assert.doesNotMatch(authBaseBlock, /scrollbar-gutter:\s*stable;/);

  const authDesktopMedia = extractRuleBlock(authCss, "@media (min-width: 1121px) and (min-height: 600px)");
  assert.match(
    authDesktopMedia,
    /\.cp-auth-root\s*\{[^}]*overflow-y:\s*auto;[^}]*scrollbar-gutter:\s*stable;/,
  );
  assert.match(authDesktopMedia, /\.cp-auth-root::-webkit-scrollbar\s*\{[^}]*width:\s*10px;/);
  assert.match(authDesktopMedia, /\.cp-auth-split\s*\{[^}]*flex:\s*1 0 auto;[^}]*overflow:\s*visible;/);
  assert.doesNotMatch(authDesktopMedia, /\.cp-auth-split\s*\{[^}]*overflow-y:\s*auto;/);

  const authOutsideDesktopMedia = authCss.replace(authDesktopMedia, "");
  assert.doesNotMatch(authOutsideDesktopMedia, /\.cp-auth-root::-webkit-scrollbar/);
  assert.doesNotMatch(authOutsideDesktopMedia, /scrollbar-gutter:\s*stable;/);

  // Zero bare Chromium-121-disabling scrollbar-width: thin or scrollbar-color anywhere in web/src/**/*.css
  const violations = [];
  for (const cssPath of allCssFiles) {
    const content = stripFirefoxScrollbarSupports(await readFile(cssPath, "utf8"));
    if (/scrollbar-width:\s*thin\b|scrollbar-color\s*:/i.test(content)) {
      violations.push(path.relative(srcRoot, cssPath));
    }
  }
  assert.deepEqual(
    violations,
    [],
    `Bare scrollbar-width: thin / scrollbar-color disables Chromium ::-webkit-scrollbar: ${violations.join(", ")}`,
  );
});
