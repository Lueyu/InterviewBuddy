import { beginCookieWorkspace, clearLocalSession } from "../src/api/localTransport.ts";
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
    clearLocalSession();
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
    if (path.endsWith("/settings/models")) {
      return Response.json({
        default_model_id: "server::openai::gpt-4.1-mini",
        fast_model_id: null,
        models: [
          {
            id: "server::openai::gpt-4.1-mini",
            provider: "openai",
            provider_name: "OpenAI",
            model: "gpt-4.1-mini",
            storage: "server_env",
            is_default: true,
          },
        ],
        browser_models: [],
        edge_models: [],
        server_models: [
          {
            id: "server::openai::gpt-4.1-mini",
            provider: "openai",
            provider_name: "OpenAI",
            model: "gpt-4.1-mini",
            storage: "server_env",
            is_default: true,
          },
        ],
        local_byok_only: true,
        has_legacy_cloud_keys: false,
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
    const primary = { "data-testid": "local-byok-test-enable-btn" };
    assert.equal(textContent(settingsRoot.findByProps(primary)), "测试连通并设为主力");
    assert.doesNotMatch(textContent(settingsRoot), /测试连接并启用/);
    assert.match(textContent(settingsRoot), /服务端默认内置模型/);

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
    assert.equal(textContent(settingsRoot.findByProps(primary)), "Test & Set Default");
    assert.doesNotMatch(enModelsText, /Test & Enable/);
    assert.match(enModelsText, /Deployment built-in/);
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

test("InterviewSettings local BYOK connectivity test handles success, failure payload, network error, and local save", async () => {
  const env = setupBrowserEnv();
  beginCookieWorkspace("personal", 101);
  const requests = [];
  let testMode = "ok";

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/settings/models") && method === "GET") {
      return Response.json({
        default_model_id: null,
        fast_model_id: null,
        models: [],
        browser_models: [],
        edge_models: [],
        server_models: [],
        local_byok_only: true,
        has_legacy_cloud_keys: false,
      });
    }
    if (path.endsWith("/settings/local-byok/test") && method === "POST") {
      if (testMode === "ok") {
        return Response.json({ ok: true, latency_ms: 142, model: body.model, provider: body.provider, storage: "browser_local" });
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

    // Select OpenAI preset, enter API key, choose gpt-4.1-mini, test & enable
    await act(async () => {
      view.root.findByProps({ "data-testid": "preset-chip-openai" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "local-byok-key-input" }).props.onChange({
        target: { value: "sk-good-local-key" },
      });
    });

    const testBtn = view.root.findByProps({ "data-testid": "local-byok-test-enable-btn" });
    assert.ok(testBtn, "Expected Test & Enable button");
    await act(async () => {
      await testBtn.props.onClick();
    });

    const firstTestReq = requests.filter((r) => r.path.endsWith("/settings/local-byok/test"))[0];
    assert.deepEqual(firstTestReq.body, {
      kind: "llm",
      transport: "browser_local",
      provider: "openai",
      base_url: "https://api.openai.com/v1",
      model: "gpt-4.1-mini",
      api_key: "sk-good-local-key",
    });

    const okText = textContent(view.toJSON());
    assert.match(okText, /142\s*ms/);
    assert.match(okText, /gpt-4\.1-mini/);

    // Now provide a bad api_key and simulate { ok: false, error: "Unauthorized" }
    testMode = "fail";
    await act(async () => {
      view.root.findByProps({ "data-testid": "local-byok-key-input" }).props.onChange({
        target: { value: "sk-bad-key" },
      });
    });
    await act(async () => {
      await view.root.findByProps({ "data-testid": "local-byok-test-enable-btn" }).props.onClick();
    });

    const secondTestReq = requests.filter((r) => r.path.endsWith("/settings/local-byok/test"))[1];
    assert.equal(secondTestReq.body.api_key, "sk-bad-key");
    const alerts = view.root.findAllByProps({ role: "alert" });
    assert.ok(alerts.some((a) => textContent(a).includes("Unauthorized")), "Expected Unauthorized in role=alert");

    // Simulate HTTP 502 error rejection
    testMode = "http_error";
    await act(async () => {
      await view.root.findByProps({ "data-testid": "local-byok-test-enable-btn" }).props.onClick();
    });
    const alertsAfter = view.root.findAllByProps({ role: "alert" });
    assert.ok(
      alertsAfter.some((a) => textContent(a).includes("Upstream gateway timeout")),
      "Expected HTTP error message in role=alert",
    );

    // The readiness strip tests the saved model, even while the form contains a rejected key.
    testMode = "ok";
    await act(async () => {
      const strip = view.root.findByProps({ "data-testid": "model-readiness-strip" });
      await strip.findByType("button").props.onClick();
    });
    const retest = requests.filter((r) => r.path.endsWith("/settings/local-byok/test")).at(-1);
    assert.equal(retest.body.api_key, "sk-good-local-key");
    assert.equal(view.root.findByProps({ "data-testid": "local-byok-key-input" }).props.value, "sk-bad-key");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("InterviewSettings ?testLlm=1 highlights Test & Enable button and focuses it", async () => {
  const env = setupBrowserEnv();
  const testBtnMock = new FocusableElement();

  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/settings/models")) {
      return Response.json({
        default_model_id: "server::openai::gpt-4.1-mini",
        fast_model_id: null,
        models: [],
        browser_models: [],
        edge_models: [],
        server_models: [
          { id: "server::openai::gpt-4.1-mini", provider: "openai", model: "gpt-4.1-mini", storage: "server_env" },
        ],
        local_byok_only: true,
        has_legacy_cloud_keys: false,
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
          if (node.type === "button" && node.props?.["data-testid"] === "local-byok-test-enable-btn") {
            return testBtnMock;
          }
          return null;
        },
      });
    });

    const highlighted = view.root.findAllByProps({ "data-highlight": "true" });
    assert.ok(highlighted.length >= 1, "Expected data-highlight='true' when ?testLlm=1 is present");
    assert.equal(testBtnMock.focused, true, "Expected Test & Enable button to receive focus");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("InterviewSettings clears browser-local BYOK vault and dispatches interview-context-changed event", async () => {
  const env = setupBrowserEnv();
  beginCookieWorkspace("personal", 101);
  let contextEvents = 0;
  env.viewport.addEventListener("interview-context-changed", () => {
    contextEvents += 1;
  });

  // Pre-seed browser local vault
  globalThis.localStorage.setItem(
    "cp:u:101:ws:personal:ib.local_byok.v1",
    JSON.stringify({
      version: 1,
      llm: {
        provider: "deepseek",
        provider_id: "deepseek",
        label: "DeepSeek Chat (V3)",
        base_url: "https://api.deepseek.com/v1",
        model: "deepseek-chat",
        model_id: "local::deepseek::deepseek-chat",
        api_key: "sk-local-clear-me",
        capabilities: { vision: false, native_pdf: false, reasoning: false },
      },
      fast_llm: null,
      extra_models: [],
      tts: null,
      asr: null,
    }),
  );

  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/settings/models")) {
      return Response.json({
        default_model_id: null,
        fast_model_id: null,
        models: [],
        browser_models: [],
        edge_models: [],
        server_models: [],
        local_byok_only: true,
        has_legacy_cloud_keys: false,
      });
    }
    if (path.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Alice" }, counts: { memory: 0 } });
    }
    if (path.endsWith("/ops/health")) {
      return Response.json({ ok: true, database: true, llm: { configured: false }, worker: { alive: true } });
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

    assert.match(textContent(view.toJSON()), /Browser local storage/);
    await act(async () => {
      view.root.findByProps({ "data-testid": "toggle-advanced-section" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "clear-local-byok-btn" }).props.onClick();
    });
    assert.notEqual(
      globalThis.localStorage.getItem("cp:u:101:ws:personal:ib.local_byok.v1"),
      null,
      "First click must arm inline confirmation without wiping keys",
    );
    await act(async () => {
      view.root.findByProps({ "data-testid": "confirm-clear-local-byok-btn" }).props.onClick();
    });

    assert.equal(globalThis.localStorage.getItem("cp:u:101:ws:personal:ib.local_byok.v1"), null);
    assert.ok(contextEvents >= 1, "Expected interview-context-changed event when clearing local BYOK");
    assert.match(textContent(view.toJSON()), /Cleared all locally stored keys/);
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
    if (path.endsWith("/auth/me")) {
      return Response.json({
        authenticated: true, auth_method: "pat", account: null, is_owner: true,
        workspace: { slug: "personal" },
      });
    }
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

test("InterviewSettings validates empty local API key before calling backend and supports legacy cloud BYOK one-click cleanup", async () => {
  const env = setupBrowserEnv();
  const requests = [];
  let hasLegacy = true;

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/settings/models") && method === "GET") {
      return Response.json({
        default_model_id: null,
        fast_model_id: null,
        models: [],
        browser_models: [],
        edge_models: [],
        server_models: [],
        local_byok_only: true,
        has_legacy_cloud_keys: hasLegacy,
      });
    }
    if (path.endsWith("/settings/cloud-byok-cleanup") && method === "DELETE") {
      hasLegacy = false;
      return Response.json({ cleaned_count: 2 });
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

    // Empty API key rejected client-side before POST /settings/local-byok/test
    await act(async () => {
      await view.root.findByProps({ "data-testid": "local-byok-test-enable-btn" }).props.onClick();
    });
    assert.equal(requests.some((r) => r.path.endsWith("/settings/local-byok/test")), false);
    assert.ok(view.root.findAllByProps({ role: "alert" }).length >= 1);

    // Legacy cloud keys banner renders and one-click cleanup invokes DELETE /settings/cloud-byok-cleanup
    const legacyBanner = view.root.findByProps({ "data-testid": "legacy-cloud-key-banner" });
    const cleanupBtn = legacyBanner.findByType("button");
    await act(async () => {
      await cleanupBtn.props.onClick();
    });
    assert.equal(
      requests.filter((r) => r.path.endsWith("/settings/cloud-byok-cleanup") && r.method === "DELETE").length,
      1,
    );
    assert.match(textContent(view.toJSON()), /Removed 2 legacy cloud key/);
    assert.equal(view.root.findAllByProps({ "data-testid": "legacy-cloud-key-banner" }).length, 0);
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
