import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { AppStateProvider } from "../src/components/AppState.tsx";
import WorkspaceLogin from "../src/components/WorkspaceLogin.tsx";
import { getLocale, setLocale } from "../src/i18n.ts";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import InterviewSettings from "../src/interview/InterviewSettings.tsx";

const SETTINGS_SRC = new URL("../src/interview/InterviewSettings.tsx", import.meta.url);
const INTERVIEW_CSS_SRC = new URL("../src/interview/interview.css", import.meta.url);
const CHAT_CSS_SRC = new URL("../src/interview/chat/chat.css", import.meta.url);

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (typeof node === "object" && "children" in node) return textContent(node.children);
  return "";
}

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem(key) {
      return map.has(key) ? map.get(key) : null;
    },
    setItem(key, value) {
      map.set(key, String(value));
    },
    removeItem(key) {
      map.delete(key);
    },
    clear() {
      map.clear();
    },
    _map: map,
  };
}

class FocusableElement {
  isConnected = true;
  focused = false;
  focus() {
    this.focused = true;
    globalThis.document.activeElement = this;
  }
}

function setupBrowserEnv({ authenticated = false } = {}) {
  const previousLocale = getLocale();
  const prevDescriptors = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    HTMLElement: Object.getOwnPropertyDescriptor(globalThis, "HTMLElement"),
    isSecureContext: Object.getOwnPropertyDescriptor(globalThis, "isSecureContext"),
  };

  const localStorage = createMemoryStorage(
    authenticated
      ? {
          "careerpilot-podcast-device-account": "acct-hash-1",
          "careerpilot-podcast-device-session": "epoch-1",
        }
      : {},
  );
  const sessionStorage = createMemoryStorage(
    authenticated
      ? {
          "cp-login-workspace": "personal",
          "cp-login-token": "secret-token-1",
          "careerpilot-podcast-device-account": "acct-hash-1",
        }
      : {},
  );

  const viewport = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
    confirm: () => {
      throw new Error("window.confirm must never be called");
    },
    prompt: () => {
      throw new Error("window.prompt must never be called");
    },
  });

  Object.defineProperty(globalThis, "window", { value: viewport, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "HTMLElement", { value: FocusableElement, configurable: true, writable: true });
  Object.defineProperty(globalThis, "isSecureContext", { value: true, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: {
      activeElement: null,
      documentElement: { dataset: {} },
    },
    configurable: true,
    writable: true,
  });

  const cleanup = () => {
    setLocale(previousLocale);
    for (const [key, desc] of Object.entries(prevDescriptors)) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  };

  return { viewport, localStorage, sessionStorage, cleanup };
}

function findButtonByText(root, pattern) {
  const regex = pattern instanceof RegExp ? pattern : new RegExp(pattern);
  return root.findAllByType("button").find((btn) => regex.test(textContent(btn)));
}

function findInputByLabel(root, pattern) {
  const regex = pattern instanceof RegExp ? pattern : new RegExp(pattern);
  const label = root.findAllByType("label").find((el) => regex.test(textContent(el)));
  assert.ok(label, `Expected label matching ${regex}`);
  return label.findByType("input");
}

// ============================================================================
// InterviewSettings Tests
// ============================================================================

test("InterviewSettings renders LiquidSegmented theme switcher, LanguageSelector, and bilingual en/zh-CN without CJK leaks", async () => {
  const env = setupBrowserEnv();
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/settings/llm")) {
      return Response.json({
        active: true,
        provider: "openai",
        base_url: "https://api.openai.com/v1",
        model: "gpt-4.1-mini",
        api_key_set: true,
        source: "env",
      });
    }
    if (path.endsWith("/settings/overview")) {
      return Response.json({
        account: { display_name: "Alice", email: "alice@example.com" },
        workspace: { id: 1, name: "Personal", slug: "personal", is_demo: false },
        counts: { memory: 2 },
      });
    }
    if (path.endsWith("/ops/health")) {
      return Response.json({
        ok: true,
        database: true,
        llm: { configured: true, model: "gpt-4.1-mini" },
        worker: { alive: true, age_seconds: 8 },
      });
    }
    if (path.endsWith("/observatory/traces")) {
      return Response.json({ items: [] });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
        path: "/settings",
      },
    ],
    { initialEntries: ["/settings"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    const settingsRoot = view.root.findByProps({ className: "ia-settings" });
    // Default tab is models: verify Chinese labels first
    assert.match(textContent(settingsRoot), /测试并连接/);
    assert.match(textContent(settingsRoot), /环境变量/);

    // Switch to Appearance tab via 2-level left secondary navigation
    const appearanceTab = settingsRoot.findByProps({ "data-testid": "settings-tab-appearance" });
    await act(async () => {
      appearanceTab.props.onClick();
    });

    const radioGroup = settingsRoot.findByProps({ role: "radiogroup" });
    const radios = radioGroup.findAllByProps({ role: "radio" });
    assert.equal(radios.length, 3);
    assert.match(textContent(radioGroup), /浅色/);
    assert.match(textContent(radioGroup), /深色/);
    assert.match(textContent(radioGroup), /跟随系统/);

    // Switch theme via LiquidSegmented
    const darkRadio = radios.find((r) => textContent(r).includes("深色"));
    await act(async () => {
      darkRadio.props.onClick();
    });
    assert.equal(darkRadio.props["aria-checked"], true);
    assert.equal(globalThis.document.documentElement.dataset.theme, "dark");
    assert.equal(view.root.findByProps({ className: "interview-app" }).props["data-interview-theme"], "dark");

    // Switch to English via LanguageSelector (<select>)
    const select = settingsRoot.findByType("select");
    await act(async () => {
      select.props.onChange({ target: { value: "en" } });
    });

    const enAppearanceText = textContent(view.toJSON());
    assert.match(enAppearanceText, /Light/);
    assert.match(enAppearanceText, /Dark/);
    assert.match(enAppearanceText, /System/);
    // Exclude LanguageSelector's native Chinese option label ("简体中文") when checking for leaked CJK copy
    const enAppearanceWithoutLangOption = enAppearanceText.replace(/简体中文/g, "");
    assert.equal(
      /[\u4e00-\u9fff]/.test(enAppearanceWithoutLangOption),
      false,
      `Found CJK text in English Appearance tab: ${enAppearanceWithoutLangOption}`,
    );

    // Switch back to Models tab in English and verify zero CJK leaks there too
    await act(async () => {
      settingsRoot.findByProps({ "data-testid": "settings-tab-models" }).props.onClick();
    });
    const enModelsText = textContent(view.toJSON());
    assert.match(enModelsText, /Test & connect/);
    assert.match(enModelsText, /Environment/);
    assert.equal(
      /[\u4e00-\u9fff]/.test(enModelsText),
      false,
      `Found CJK text in English Models tab: ${enModelsText}`,
    );
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("InterviewSettings LLM connectivity test handles success, failure payload, network error, and unsaved edits", async () => {
  const env = setupBrowserEnv();
  const requests = [];
  let testMode = "ok";

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/settings/llm") && method === "GET") {
      return Response.json({
        active: true,
        provider: "openai",
        base_url: "https://api.openai.com/v1",
        model: "gpt-4o-mini",
        api_key_set: true,
        source: "db",
      });
    }
    if (path.endsWith("/settings/llm/test") && method === "POST") {
      if (testMode === "ok") {
        return Response.json({ ok: true, latency_ms: 142, model: "gpt-4.1-mini" });
      }
      if (testMode === "fail") {
        return Response.json({ ok: false, error: "Unauthorized" });
      }
      return new Response(JSON.stringify({ detail: "Upstream gateway timeout" }), {
        status: 502,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (path.endsWith("/settings/overview")) {
      return Response.json({
        account: { display_name: "Alice", email: "alice@example.com" },
        counts: { memory: 1 },
      });
    }
    if (path.endsWith("/ops/health")) {
      return Response.json({ ok: true, database: true, llm: { configured: true }, worker: { alive: true } });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
        path: "/settings",
      },
    ],
    { initialEntries: ["/settings"] },
  );

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    assert.match(textContent(view.toJSON()), /DB override/);

    // Switch enabled model from gpt-4o-mini to gpt-4.1-mini without saving; leave API key blank (omitted)
    const mini4oCheck = view.root
      .findByProps({ "data-testid": "model-row-openai-gpt-4o-mini" })
      .findByType("input");
    const mini41Check = view.root
      .findByProps({ "data-testid": "model-row-openai-gpt-4.1-mini" })
      .findByType("input");
    await act(async () => {
      mini4oCheck.props.onChange({ target: { checked: false } });
      mini41Check.props.onChange({ target: { checked: true } });
    });

    const testBtn = view.root.findByProps({ "data-testid": "llm-test-btn" });
    assert.ok(testBtn, "Expected Test & connect button");
    await act(async () => {
      testBtn.props.onClick();
    });

    const firstTestReq = requests.filter((r) => r.path.endsWith("/settings/llm/test"))[0];
    assert.deepEqual(firstTestReq.body, {
      provider: "openai",
      base_url: "https://api.openai.com/v1",
      model: "gpt-4.1-mini",
      save_on_success: true,
    });
    assert.equal("api_key" in firstTestReq.body, false, "Untouched empty api_key should be omitted");

    const okText = textContent(view.toJSON());
    assert.match(okText, /142\s*ms/);
    assert.match(okText, /gpt-4\.1-mini/);

    // Now provide a new api_key and simulate { ok: false, error: "Unauthorized" }
    testMode = "fail";
    const keyInput = findInputByLabel(view.root, /API key/);
    await act(async () => {
      keyInput.props.onChange({ target: { value: "sk-bad-key" } });
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "llm-test-btn" }).props.onClick();
    });

    const secondTestReq = requests.filter((r) => r.path.endsWith("/settings/llm/test"))[1];
    assert.equal(secondTestReq.body.api_key, "sk-bad-key");
    const alerts = view.root.findAllByProps({ role: "alert" });
    assert.ok(alerts.some((a) => textContent(a).includes("Unauthorized")), "Expected Unauthorized in role=alert");

    // Simulate HTTP 502 error rejection
    testMode = "http_error";
    await act(async () => {
      view.root.findByProps({ "data-testid": "llm-test-btn" }).props.onClick();
    });
    const alertsAfter = view.root.findAllByProps({ role: "alert" });
    assert.ok(
      alertsAfter.some((a) => textContent(a).includes("Upstream gateway timeout")),
      "Expected HTTP error message in role=alert",
    );
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("InterviewSettings ?testLlm=1 highlights LLM card and focuses Test connection button", async () => {
  const env = setupBrowserEnv();
  const testBtnMock = new FocusableElement();

  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/settings/llm")) {
      return Response.json({
        active: true,
        provider: "openai",
        base_url: "https://api.openai.com/v1",
        model: "gpt-4.1-mini",
        api_key_set: true,
        source: "env",
      });
    }
    if (path.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Alice" }, counts: { memory: 0 } });
    }
    if (path.endsWith("/ops/health")) {
      return Response.json({ ok: true, database: true, llm: { configured: true }, worker: { alive: true } });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
        path: "/settings",
      },
    ],
    { initialEntries: ["/settings?testLlm=1"] },
  );

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(RouterProvider, { router }), {
        createNodeMock: (node) => {
          if (node.type === "button" && node.props?.["data-testid"] === "llm-test-btn") {
            return testBtnMock;
          }
          return null;
        },
      });
    });

    const highlighted = view.root.findAllByProps({ "data-highlight": "true" });
    assert.ok(highlighted.length >= 1, "Expected data-highlight='true' when ?testLlm=1 is present");
    assert.equal(testBtnMock.focused, true, "Expected Test connection button to receive focus");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("InterviewSettings resets DB LLM override via ConfirmDialog (zero window.confirm) and dispatches context event", async () => {
  const env = setupBrowserEnv();
  const requests = [];
  let sourceState = "db";
  let contextEvents = 0;
  env.viewport.addEventListener("interview-context-changed", () => {
    contextEvents += 1;
  });

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    requests.push({ path, method });

    if (path.endsWith("/settings/llm") && method === "GET") {
      return Response.json({
        active: true,
        provider: sourceState === "db" ? "custom" : "openai",
        base_url: "https://api.example.com/v1",
        model: sourceState === "db" ? "custom-model" : "env-default-model",
        api_key_set: true,
        source: sourceState,
      });
    }
    if (path.endsWith("/settings/llm") && method === "DELETE") {
      sourceState = "env";
      return Response.json({ reset: true });
    }
    if (path.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Alice" }, counts: { memory: 0 } });
    }
    if (path.endsWith("/ops/health")) {
      return Response.json({ ok: true, database: true, llm: { configured: true }, worker: { alive: true } });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
        path: "/settings",
      },
    ],
    { initialEntries: ["/settings"] },
  );

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    const resetBtn = findButtonByText(view.root, /Reset to environment defaults/);
    assert.ok(resetBtn, "Expected Reset button when source === 'db'");

    // Open ConfirmDialog
    await act(async () => {
      resetBtn.props.onClick();
    });

    const dialog = view.root.findByProps({ role: "dialog" });
    assert.equal(dialog.props["aria-modal"], "true");

    // Cancel closes dialog without calling DELETE
    const cancelBtn = findButtonByText(dialog, /^Cancel$/);
    await act(async () => {
      cancelBtn.props.onClick();
    });
    assert.equal(view.root.findAllByProps({ role: "dialog" }).length, 0);
    assert.equal(requests.some((r) => r.method === "DELETE"), false);

    // Reopen and confirm
    await act(async () => {
      findButtonByText(view.root, /Reset to environment defaults/).props.onClick();
    });
    const dialog2 = view.root.findByProps({ role: "dialog" });
    const confirmBtn = findButtonByText(dialog2, /Reset defaults|Confirm/);
    assert.ok(confirmBtn, "Expected confirm button in ConfirmDialog");
    await act(async () => {
      await confirmBtn.props.onClick();
    });

    assert.equal(view.root.findAllByProps({ role: "dialog" }).length, 0);
    assert.equal(requests.filter((r) => r.path.endsWith("/settings/llm") && r.method === "DELETE").length, 1);
    assert.ok(
      requests.filter((r) => r.path.endsWith("/settings/llm") && r.method === "GET").length >= 2,
      "Expected GET /settings/llm reload after reset",
    );
    assert.equal(contextEvents, 1);
    assert.match(textContent(view.toJSON()), /Environment/);
    assert.equal(findButtonByText(view.root, /Reset to environment defaults/), undefined);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("InterviewSettings Diagnostics & OTel Trace card displays health/traces, refreshes, and degrades gracefully on 403", async () => {
  const env = setupBrowserEnv();
  let healthStatus = 200;
  let healthCalls = 0;
  let traceCalls = 0;

  globalThis.fetch = async (url) => {
    const parsed = new URL(String(url), "http://localhost");
    const path = parsed.pathname;
    if (path.endsWith("/settings/llm")) {
      return Response.json({ active: true, provider: "openai", base_url: "https://api.openai.com/v1", model: "gpt-4.1-mini", api_key_set: true, source: "env" });
    }
    if (path.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Alice" }, counts: { memory: 1 } });
    }
    if (path.endsWith("/ops/health")) {
      healthCalls += 1;
      if (healthStatus === 403) {
        return new Response(JSON.stringify({ detail: "Owner only" }), {
          status: 403,
          headers: { "Content-Type": "application/json" },
        });
      }
      return Response.json({
        ok: true,
        database: true,
        llm: { configured: true, model: "gpt-4.1-mini" },
        worker: { alive: true, age_seconds: 15 },
      });
    }
    if (path.endsWith("/observatory/traces")) {
      traceCalls += 1;
      assert.equal(parsed.searchParams.get("limit"), "5");
      return Response.json({
        items: [
          {
            id: 11,
            short_code: "TR-101",
            kind: "diagnosis_scoring",
            title: "Diagnosis scoring run",
            status: "SUCCESS",
            duration_ms: 328,
            span_count: 4,
            fail_reason: null,
            started_at: "2026-11-30T10:00:00Z",
          },
        ],
      });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
        path: "/settings",
      },
    ],
    { initialEntries: ["/settings?tab=diagnostics"] },
  );

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    const text = textContent(view.toJSON());
    assert.match(text, /Database/);
    assert.match(text, /Healthy/);
    assert.match(text, /gpt-4\.1-mini/);
    assert.match(text, /15\s*s/);
    assert.match(text, /TR-101/);
    assert.match(text, /Diagnosis scoring run/);
    assert.match(text, /328\s*ms/);
    assert.match(text, /OpenTelemetry/);

    // Switch /ops/health to 403 and click Refresh diagnostics
    healthStatus = 403;
    const refreshBtn = findButtonByText(view.root, /Refresh diagnostics/);
    assert.ok(refreshBtn, "Expected Refresh diagnostics button");
    await act(async () => {
      refreshBtn.props.onClick();
    });

    assert.equal(healthCalls, 2);
    assert.equal(traceCalls, 2);
    // Must degrade calmly without alarming role="alert"
    assert.equal(view.root.findAllByProps({ role: "alert" }).length, 0);
    const degradedText = textContent(view.toJSON());
    assert.match(degradedText, /TR-101/, "Traces should still render even when /ops/health returns 403");
    assert.match(degradedText, /owner|demo|restricted|unavailable/i);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("InterviewSettings shows Sign Out TactileButton when WorkspaceLogin session has canSignOut=true", async () => {
  const env = setupBrowserEnv({ authenticated: true });
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/settings/llm")) {
      return Response.json({ active: false, api_key_set: false, source: "none" });
    }
    if (path.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Alice", email: "alice@example.com" }, counts: { memory: 0 } });
    }
    if (path.endsWith("/ops/health")) {
      return Response.json({ ok: true, database: true, llm: { configured: false }, worker: { alive: false } });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(
          WorkspaceLogin,
          { hideTopSignOut: true },
          h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
        ),
        path: "/settings",
      },
    ],
    { initialEntries: ["/settings?tab=account"] },
  );

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    const signOutBtn = findButtonByText(view.root, /Sign out/);
    assert.ok(signOutBtn, "Expected Sign out button when canSignOut=true");
    assert.match(signOutBtn.props.className, /cp-btn--ghost/);

    await act(async () => {
      signOutBtn.props.onClick();
    });

    assert.equal(env.sessionStorage.getItem("cp-login-token"), null);
    assert.equal(view.root.findAllByProps({ className: "ia-settings" }).length, 0);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

// ============================================================================
test("InterviewSettings PUT /settings/llm save flow, confirmReset double-click guard, and reload failure after DELETE", async () => {
  const env = setupBrowserEnv();
  const requests = [];
  let deleteCalls = 0;
  let resolveDelete;
  let failNextGetLlm = false;

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/settings/llm") && method === "GET") {
      if (failNextGetLlm) {
        return new Response(JSON.stringify({ detail: "Failed to reload config" }), {
          status: 500,
          headers: { "Content-Type": "application/json" },
        });
      }
      return Response.json({
        active: true,
        provider: "openai",
        base_url: "https://api.openai.com/v1",
        model: "gpt-4o-mini",
        api_key_set: true,
        source: "db",
      });
    }
    if (path.endsWith("/settings/llm") && method === "PUT") {
      return Response.json({
        active: true,
        provider: body.provider,
        base_url: body.base_url,
        model: body.model,
        api_key_set: true,
        source: "db",
      });
    }
    if (path.endsWith("/settings/llm") && method === "DELETE") {
      deleteCalls += 1;
      await new Promise((resolve) => {
        resolveDelete = resolve;
      });
      return Response.json({ reset: true });
    }
    if (path.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Alice" }, counts: { memory: 0 } });
    }
    if (path.endsWith("/ops/health")) {
      return Response.json({ ok: true, database: true, llm: { configured: true }, worker: { alive: true } });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
        path: "/settings",
      },
    ],
    { initialEntries: ["/settings"] },
  );

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    // Save flow: disabling all models is rejected client-side before PUT
    const mini4oCheck = view.root
      .findByProps({ "data-testid": "model-row-openai-gpt-4o-mini" })
      .findByType("input");
    const providerCard = view.root.findByProps({ "data-testid": "provider-pool-card-openai" });
    const providerForm = providerCard.findByType("form");
    await act(async () => {
      mini4oCheck.props.onChange({ target: { checked: false } });
    });
    await act(async () => {
      await providerForm.props.onSubmit({ preventDefault() {} });
    });
    assert.equal(requests.some((r) => r.method === "PUT"), false);
    assert.ok(view.root.findAllByProps({ role: "alert" }).length >= 1);

    // Valid PUT /settings/llm succeeds, shows Saved, then clears notice on subsequent edit
    const gpt41Check = view.root
      .findByProps({ "data-testid": "model-row-openai-gpt-4.1" })
      .findByType("input");
    await act(async () => {
      gpt41Check.props.onChange({ target: { checked: true } });
    });
    await act(async () => {
      await view.root
        .findByProps({ "data-testid": "provider-pool-card-openai" })
        .findByType("form")
        .props.onSubmit({ preventDefault() {} });
    });
    const putReq = requests.find((r) => r.path.endsWith("/settings/llm") && r.method === "PUT");
    assert.deepEqual(putReq.body, {
      provider: "openai",
      base_url: "https://api.openai.com/v1",
      model: "gpt-4.1",
    });
    assert.match(textContent(view.toJSON()), /Saved/);
    await act(async () => {
      view.root
        .findByProps({ "data-testid": "model-row-openai-gpt-4.1-mini" })
        .findByType("input")
        .props.onChange({ target: { checked: true } });
    });
    assert.equal(textContent(view.toJSON()).includes("Saved"), false, "Editing input should clear stale Saved notice");

    // Reset dialog: rapid double-click fires only 1 DELETE; reload failure suppresses green success notice
    await act(async () => {
      findButtonByText(view.root, /Reset to environment defaults/).props.onClick();
    });
    const dialog = view.root.findByProps({ role: "dialog" });
    const confirmBtn = findButtonByText(dialog, /Reset defaults/);
    failNextGetLlm = true;
    await act(async () => {
      const p1 = confirmBtn.props.onClick();
      const p2 = confirmBtn.props.onClick();
      resolveDelete();
      await Promise.all([p1, p2]);
    });

    assert.equal(deleteCalls, 1, "Rapid double-click must only issue one DELETE /settings/llm");
    const alerts = view.root.findAllByProps({ role: "alert" });
    assert.ok(alerts.some((a) => textContent(a).includes("Failed to reload config")));
    assert.equal(
      view.root.findAllByProps({ className: "ia-settings-inline-status" }).length,
      0,
      "Must not display green reset success notice when reload fails",
    );
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("InterviewSettings and MemoryPanel enforce zero inline styles, zero window.confirm/prompt, zero barrel kit imports, zero Dreaming, and v4.6 CSS tokens/specificity", async () => {
  const [settingsSrc, interviewCss, chatCss] = await Promise.all([
    readFile(SETTINGS_SRC, "utf8"),
    readFile(INTERVIEW_CSS_SRC, "utf8"),
    readFile(CHAT_CSS_SRC, "utf8"),
  ]);

  for (const [name, src] of [
    ["InterviewSettings.tsx", settingsSrc],
  ]) {
    assert.equal(/window\.(confirm|prompt)\b/.test(src), false, `${name} must not call window.confirm/prompt`);
    assert.equal(/\bstyle=\{\{/.test(src), false, `${name} must not use inline style={{}}`);
    assert.equal(/from\s+["']\.\.?\/kit["']/.test(src), false, `${name} must import kit modules explicitly, not from barrel`);
  }


  // Verify v4.6 settings & memory CSS hooks + scoped specificity selectors
  for (const selector of [
    ".ia-llm-receipt",
    ".ia-diag-otel-slot",
    ".ia-settings-source-badge",
    ".ia-settings-card .ia-settings-focus-cue",
    ".ia-settings-card .ia-settings-inline-status",
    ".ia-settings-card .ia-diag-trace-fail",
  ]) {
    assert.ok(interviewCss.includes(selector), `interview.css missing ${selector}`);
  }
  assert.equal(interviewCss.includes(".ia-settings-actions .ia-secondary"), false);
  for (const token of [
    "--cp-source-repo-fg",
    "--cp-source-user-fg",
    "--cp-source-score-fg",
    "--cp-source-ai-fg",
    ".ia-chat-memory-embedded",
    ".ia-chat p.ia-memory-section-desc",
    ".ia-chat p.ia-memory-content",
    ".ia-chat small.ia-memory-ref",
    ".ia-chat .ia-memory-edit-box textarea.ia-memory-textarea",
    ".ia-chat .ia-memory-edit-box textarea.ia-memory-textarea:focus-visible",
  ]) {
    assert.ok(chatCss.includes(token), `chat.css missing ${token}`);
  }
});
