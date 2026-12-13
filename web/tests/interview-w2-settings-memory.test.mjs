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
import { MemoryPanel } from "../src/interview/chat/MemoryPanel.tsx";

const SETTINGS_SRC = new URL("../src/interview/InterviewSettings.tsx", import.meta.url);
const MEMORY_SRC = new URL("../src/interview/chat/MemoryPanel.tsx", import.meta.url);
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
// MemoryPanel Tests
// ============================================================================

test("MemoryPanel removes Dreaming placeholder, supports embedded & dialog modes, provenance badges, and onPendingCountChange", async () => {
  const env = setupBrowserEnv();
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/memory")) {
      return Response.json({
        items: [
          {
            id: 1,
            mtype: "ProjectUnderstanding",
            content: "Uses FastAPI async workers",
            source: "repository_observation",
            status: "PENDING_REVIEW",
            revision: 2,
            freshness: "NEEDS_REVIEW",
          },
          {
            id: 2,
            mtype: "Preference",
            content: "Prefers concise architecture reviews",
            source: "user_statement",
            status: "ACTIVE",
            revision: 1,
            freshness: "CURRENT",
          },
          {
            id: 3,
            mtype: "LearningObservation",
            content: "Strong on RAG retrieval metrics",
            source: "independent_score",
            status: "ACTIVE",
            revision: 1,
            freshness: "CURRENT",
          },
          {
            id: 4,
            mtype: "CareerGoal",
            content: "Targets Staff AI Engineer role",
            source: "dialog_import",
            status: "CANDIDATE",
            revision: 1,
            freshness: "CURRENT",
            extract_confidence: 0.88,
          },
        ],
      });
    }
    if (path.endsWith("/memory-candidates")) {
      return Response.json({
        items: [
          {
            id: 1,
            revision: 2,
            status: "PENDING_REVIEW",
            project_id: 9,
            content: "Uses FastAPI async workers",
            freshness: "NEEDS_REVIEW",
            change_reason: "Source commit changed",
          },
          {
            id: 5,
            revision: 1,
            status: "PENDING_REVIEW",
            project_id: 9,
            content: "Extra repo candidate only in /memory-candidates",
            freshness: "CURRENT",
            change_reason: "Initial scan",
          },
        ],
      });
    }
    return Response.json({ items: [] });
  };

  let view;
  try {
    setLocale("en");
    const counts = [];
    await act(async () => {
      view = create(
        h(MemoryPanel, {
          embedded: true,
          sources: [{ kind: "bank", id: 10, label: "Q-10", text: "RAG chunking excerpt" }],
          onPendingCountChange: (c) => counts.push(c),
        }),
      );
    });

    const embeddedRoot = view.root.findByProps({ className: "ia-chat-memory-embedded" });
    assert.ok(embeddedRoot);
    assert.equal(view.root.findAllByType("dialog").length, 0, "Embedded mode must not render <dialog>");

    const rendered = textContent(view.toJSON());
    assert.equal(/Dreaming/i.test(rendered), false, "Dreaming placeholder must be completely removed");
    assert.equal(rendered.includes("晨间整理报告"), false, "Morning digest placeholder must be removed");
    assert.equal(/[\u4e00-\u9fff]/.test(rendered), false, `Found CJK in English MemoryPanel: ${rendered}`);

    // Pending items: id=1 (PENDING_REVIEW), id=4 (CANDIDATE), id=5 (appended from /memory-candidates)
    assert.equal(counts.at(-1), 3);
    assert.match(rendered, /Extra repo candidate only in \/memory-candidates/);
    assert.match(rendered, /RAG chunking excerpt/);

    // Check all 4 provenance badges exist
    for (const kind of ["repo", "user", "score", "ai"]) {
      const badges = view.root.findAllByProps({ "data-source-kind": kind });
      assert.ok(badges.length >= 1, `Expected provenance badge with data-source-kind="${kind}"`);
    }

    // Check stale freshness indicator for NEEDS_REVIEW item
    const staleNodes = view.root.findAllByProps({ "data-freshness": "stale" });
    assert.ok(staleNodes.length >= 1, "Expected stale freshness indicator for NEEDS_REVIEW candidate");

    // Unmount embedded and test dialog mode
    await act(async () => view.unmount());
    let modalShown = false;
    let closed = false;
    setLocale("zh-CN");
    await act(async () => {
      view = create(
        h(MemoryPanel, {
          sources: [],
          onClose: () => {
            closed = true;
          },
        }),
        {
          createNodeMock: (node) => {
            if (node.type === "dialog") {
              return {
                open: false,
                showModal() {
                  modalShown = true;
                  this.open = true;
                },
              };
            }
            return null;
          },
        },
      );
    });

    assert.equal(modalShown, true, "Dialog mode should call showModal()");
    const dialog = view.root.findByType("dialog");
    assert.equal(dialog.props.className, "ia-chat-memory");
    const zhRendered = textContent(view.toJSON());
    assert.match(zhRendered, /仓库观察/);
    assert.match(zhRendered, /用户自述/);
    assert.match(zhRendered, /独立评分/);
    assert.match(zhRendered, /AI 草稿/);
    assert.equal(/Dreaming/i.test(zhRendered), false);

    // Click close button
    const closeBtn = view.root.findByProps({ "aria-label": "关闭记忆" });
    await act(async () => {
      closeBtn.props.onClick();
    });
    assert.equal(closed, true);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("MemoryPanel handles general candidate approve, edit-and-approve (confirm -> correct), and reject", async () => {
  const env = setupBrowserEnv();
  const requests = [];
  let contextEvents = 0;
  env.viewport.addEventListener("interview-context-changed", () => {
    contextEvents += 1;
  });

  let items = [
    {
      id: 10,
      mtype: "CareerGoal",
      content: "Goal alpha",
      source: "dialog_import",
      status: "CANDIDATE",
      revision: 1,
      freshness: "CURRENT",
    },
    {
      id: 11,
      mtype: "Feedback",
      content: "Original feedback draft",
      source: "dialog_import",
      status: "CANDIDATE",
      revision: 1,
      freshness: "CURRENT",
    },
    {
      id: 12,
      mtype: "Preference",
      content: "Candidate to reject",
      source: "dialog_import",
      status: "CANDIDATE",
      revision: 1,
      freshness: "CURRENT",
    },
  ];

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/memory") && method === "GET") {
      return Response.json({ items });
    }
    if (path.endsWith("/memory-candidates")) {
      return new Response("Not found", { status: 404 });
    }
    if (path.endsWith("/memory/10/confirm") && method === "POST") {
      items = items.map((i) => (i.id === 10 ? { ...i, status: "ACTIVE" } : i));
      return Response.json({ id: 10, status: "ACTIVE" });
    }
    if (path.endsWith("/memory/11/confirm") && method === "POST") {
      items = items.map((i) => (i.id === 11 ? { ...i, status: "ACTIVE" } : i));
      return Response.json({ id: 11, status: "ACTIVE" });
    }
    if (path.endsWith("/memory/11/correct") && method === "POST") {
      items = items.map((i) => (i.id === 11 ? { ...i, content: body.content, status: "ACTIVE" } : i));
      return Response.json({ id: 111, superseded: 11, status: "ACTIVE" });
    }
    if (path.endsWith("/memory/12") && method === "DELETE") {
      items = items.filter((i) => i.id !== 12);
      return Response.json({ id: 12, status: "DISMISSED" });
    }
    return Response.json({ items: [] });
  };

  let view;
  const counts = [];
  try {
    setLocale("en");
    await act(async () => {
      view = create(
        h(MemoryPanel, {
          embedded: true,
          sources: [],
          onPendingCountChange: (c) => counts.push(c),
        }),
      );
    });
    assert.equal(counts.at(-1), 3);

    // 1. Approve candidate #10
    const card10 = view.root.findByProps({ "data-memory-id": 10 });
    await act(async () => {
      await findButtonByText(card10, /^Approve$/).props.onClick();
    });
    assert.ok(requests.some((r) => r.path.endsWith("/memory/10/confirm") && r.method === "POST"));
    assert.equal(contextEvents, 1);
    assert.equal(counts.at(-1), 2);

    // 2. Edit & Save & Approve candidate #11 -> confirm then correct
    const card11 = view.root.findByProps({ "data-memory-id": 11 });
    await act(async () => {
      findButtonByText(card11, /^Edit$/).props.onClick();
    });
    const textarea = view.root.findByProps({ "data-memory-id": 11 }).findByType("textarea");
    await act(async () => {
      textarea.props.onChange({ target: { value: "Refined feedback memory" } });
    });
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 11 }), /Save & approve/).props.onClick();
    });

    const confirmIdx = requests.findIndex((r) => r.path.endsWith("/memory/11/confirm"));
    const correctIdx = requests.findIndex((r) => r.path.endsWith("/memory/11/correct"));
    assert.ok(confirmIdx >= 0 && correctIdx > confirmIdx, "Expected confirm before correct");
    assert.deepEqual(requests[correctIdx].body, { content: "Refined feedback memory" });
    assert.equal(contextEvents, 2);
    assert.equal(counts.at(-1), 1);

    // 3. Reject candidate #12 -> DELETE /memory/12
    const card12 = view.root.findByProps({ "data-memory-id": 12 });
    await act(async () => {
      await findButtonByText(card12, /^Reject$/).props.onClick();
    });
    assert.ok(requests.some((r) => r.path.endsWith("/memory/12") && r.method === "DELETE"));
    assert.equal(contextEvents, 3);
    assert.equal(counts.at(-1), 0);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("MemoryPanel routes ProjectUnderstanding/ProjectIssue through /memory-candidates/review and surfaces CONFLICT", async () => {
  const env = setupBrowserEnv();
  const requests = [];
  let conflictNext = false;

  let items = [
    {
      id: 21,
      mtype: "ProjectUnderstanding",
      content: "Service uses Redis streams",
      source: "SYSTEM",
      status: "PENDING_REVIEW",
      revision: 3,
      freshness: "CURRENT",
    },
    {
      id: 22,
      mtype: "ProjectIssue",
      content: "Missing retry backoff on webhook",
      source: "SYSTEM",
      status: "PENDING_REVIEW",
      revision: 2,
      freshness: "CURRENT",
    },
    {
      id: 23,
      mtype: "ProjectUnderstanding",
      content: "Stale revision item",
      source: "SYSTEM",
      status: "PENDING_REVIEW",
      revision: 4,
      freshness: "CURRENT",
    },
  ];

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/memory") && method === "GET") {
      return Response.json({ items });
    }
    if (path.endsWith("/memory-candidates") && method === "GET") {
      return Response.json({ items: [] });
    }
    if (path.endsWith("/memory-candidates/review") && method === "POST") {
      const reqItem = body.items[0];
      if (conflictNext) {
        items = items.map((i) => (i.id === reqItem.candidate_id ? { ...i, revision: 5 } : i));
        return Response.json({
          results: [{ id: reqItem.candidate_id, status: "CONFLICT", revision: 5, error: "Revision conflict detected" }],
        });
      }
      if (reqItem.action === "confirm") {
        items = items.map((i) =>
          i.id === reqItem.candidate_id
            ? { ...i, status: "ACTIVE", content: reqItem.edited_content ?? i.content }
            : i,
        );
        return Response.json({ results: [{ id: reqItem.candidate_id, status: "CONFIRMED", revision: reqItem.expected_revision + 1 }] });
      }
      items = items.filter((i) => i.id !== reqItem.candidate_id);
      return Response.json({ results: [{ id: reqItem.candidate_id, status: "IGNORED", revision: reqItem.expected_revision + 1 }] });
    }
    return Response.json({ items: [] });
  };

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(MemoryPanel, { embedded: true, sources: [] }));
    });

    // Edit & Approve #21
    await act(async () => {
      findButtonByText(view.root.findByProps({ "data-memory-id": 21 }), /^Edit$/).props.onClick();
    });
    await act(async () => {
      view.root
        .findByProps({ "data-memory-id": 21 })
        .findByType("textarea")
        .props.onChange({ target: { value: "Service uses Redis streams with consumer groups" } });
    });
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 21 }), /Save & approve/).props.onClick();
    });

    const editReviewReq = requests.filter((r) => r.path.endsWith("/memory-candidates/review"))[0];
    assert.deepEqual(editReviewReq.body, {
      items: [
        {
          candidate_id: 21,
          expected_revision: 3,
          action: "confirm",
          edited_content: "Service uses Redis streams with consumer groups",
        },
      ],
    });

    // Reject #22
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 22 }), /^Reject$/).props.onClick();
    });
    const rejectReviewReq = requests.filter((r) => r.path.endsWith("/memory-candidates/review"))[1];
    assert.deepEqual(rejectReviewReq.body, {
      items: [{ candidate_id: 22, expected_revision: 2, action: "ignore" }],
    });

    // Trigger CONFLICT on #23
    conflictNext = true;
    const loadsBeforeConflict = requests.filter((r) => r.path.endsWith("/memory") && r.method === "GET").length;
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 23 }), /^Approve$/).props.onClick();
    });
    const alerts = view.root.findAllByProps({ role: "alert" });
    assert.ok(
      alerts.some((a) => textContent(a).includes("Revision conflict detected")),
      "Expected CONFLICT error surfaced in role=alert",
    );
    const loadsAfterConflict = requests.filter((r) => r.path.endsWith("/memory") && r.method === "GET").length;
    assert.ok(loadsAfterConflict > loadsBeforeConflict, "Expected reload after CONFLICT");
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("MemoryPanel routes LearningObservation/LearningPreference through /learning/goals/:goalId/memory-review and handles missing goalId safely", async () => {
  const env = setupBrowserEnv();
  const requests = [];

  let items = [
    {
      id: 31,
      mtype: "LearningObservation",
      content: "Needs more distributed cache drills",
      source: "independent_score",
      status: "CANDIDATE",
      revision: 2,
      freshness: "CURRENT",
      meta: { goal_id: 42 },
    },
    {
      id: 32,
      mtype: "LearningPreference",
      content: "Prefers short 15-minute review blocks",
      source: "user_statement",
      status: "CANDIDATE",
      revision: 1,
      freshness: "CURRENT",
      meta: { goal_id: 42 },
    },
    {
      id: 33,
      mtype: "LearningObservation",
      content: "Orphan learning memory without goal id",
      source: "independent_score",
      status: "CANDIDATE",
      revision: 1,
      freshness: "CURRENT",
      meta: {},
    },
  ];

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/memory") && method === "GET") {
      return Response.json({ items });
    }
    if (path.endsWith("/memory-candidates")) {
      return Response.json({ items: [] });
    }
    if (path.endsWith("/learning/goals/42/memory-review") && method === "POST") {
      const reqItem = body.items[0];
      if (reqItem.action === "confirm") {
        items = items.map((i) => (i.id === reqItem.candidate_id ? { ...i, status: "ACTIVE" } : i));
        return Response.json({ results: [{ id: reqItem.candidate_id, status: "CONFIRMED", revision: reqItem.expected_revision + 1 }] });
      }
      items = items.filter((i) => i.id !== reqItem.candidate_id);
      return Response.json({ results: [{ id: reqItem.candidate_id, status: "IGNORED", revision: reqItem.expected_revision + 1 }] });
    }
    if (path.endsWith("/memory/33") && method === "DELETE") {
      items = items.filter((i) => i.id !== 33);
      return Response.json({ id: 33, status: "DISMISSED" });
    }
    return Response.json({ items: [] });
  };

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(MemoryPanel, { embedded: true, sources: [] }));
    });

    // Approve #31 via /learning/goals/42/memory-review
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 31 }), /^Approve$/).props.onClick();
    });
    const learningApprove = requests.find((r) => r.path.endsWith("/learning/goals/42/memory-review"));
    assert.deepEqual(learningApprove.body, {
      items: [{ candidate_id: 31, expected_revision: 2, action: "confirm" }],
    });

    // Reject #32 via /learning/goals/42/memory-review
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 32 }), /^Reject$/).props.onClick();
    });
    const learningReject = requests.filter((r) => r.path.endsWith("/learning/goals/42/memory-review"))[1];
    assert.deepEqual(learningReject.body, {
      items: [{ candidate_id: 32, expected_revision: 1, action: "ignore" }],
    });

    // Attempt to approve #33 with missing goal_id -> must surface error and NOT call /memory/33/confirm
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 33 }), /^Approve$/).props.onClick();
    });
    assert.equal(requests.some((r) => r.path.endsWith("/memory/33/confirm")), false);
    assert.ok(view.root.findAllByProps({ role: "alert" }).length >= 1);

    // Reject #33 with missing goal_id -> fallback to DELETE /memory/33
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 33 }), /^Reject$/).props.onClick();
    });
    assert.ok(requests.some((r) => r.path.endsWith("/memory/33") && r.method === "DELETE"));
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("MemoryPanel edits active memory via POST /memory/:id/correct and removes via DELETE /memory/:id", async () => {
  const env = setupBrowserEnv();
  const requests = [];
  let contextEvents = 0;
  env.viewport.addEventListener("interview-context-changed", () => {
    contextEvents += 1;
  });

  let items = [
    {
      id: 41,
      mtype: "Preference",
      content: "Original active memory",
      source: "user_statement",
      status: "ACTIVE",
      revision: 3,
      freshness: "CURRENT",
    },
    {
      id: 42,
      mtype: "UserFact",
      content: "Active memory to remove",
      source: "user_statement",
      status: "ACTIVE",
      freshness: "CURRENT",
    },
  ];

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/memory") && method === "GET") {
      return Response.json({ items });
    }
    if (path.endsWith("/memory-candidates")) {
      return Response.json({ items: [] });
    }
    if (path.endsWith("/memory/41/correct") && method === "POST") {
      items = items.map((i) => (i.id === 41 ? { ...i, content: body.content, revision: 4 } : i));
      return Response.json({ id: 141, superseded: 41, status: "ACTIVE" });
    }
    if (path.endsWith("/memory/42") && method === "DELETE") {
      items = items.filter((i) => i.id !== 42);
      return Response.json({ id: 42, status: "DISMISSED" });
    }
    return Response.json({ items: [] });
  };

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(MemoryPanel, { embedded: true, sources: [] }));
    });

    // Edit active #41
    await act(async () => {
      findButtonByText(view.root.findByProps({ "data-memory-id": 41 }), /^Edit$/).props.onClick();
    });
    await act(async () => {
      view.root
        .findByProps({ "data-memory-id": 41 })
        .findByType("textarea")
        .props.onChange({ target: { value: "Corrected active memory" } });
    });
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 41 }), /^Save$/).props.onClick();
    });

    const correctReq = requests.find((r) => r.path.endsWith("/memory/41/correct"));
    assert.deepEqual(correctReq.body, { content: "Corrected active memory", expected_revision: 3 });
    assert.equal(contextEvents, 1);

    // Remove active #42
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 42 }), /^Remove$/).props.onClick();
    });
    assert.ok(requests.some((r) => r.path.endsWith("/memory/42") && r.method === "DELETE"));
    assert.equal(contextEvents, 2);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("MemoryPanel surfaces error and reloads if general candidate confirm succeeds but step-2 correct fails, and omits undefined expected_revision", async () => {
  const env = setupBrowserEnv();
  const requests = [];
  let contextEvents = 0;
  env.viewport.addEventListener("interview-context-changed", () => {
    contextEvents += 1;
  });

  let items = [
    {
      id: 51,
      mtype: "Feedback",
      content: "Original draft",
      source: "dialog_import",
      status: "CANDIDATE",
      revision: 1,
      freshness: "CURRENT",
    },
    {
      id: 52,
      mtype: "Preference",
      content: "Active without revision field",
      source: "user_statement",
      status: "ACTIVE",
      freshness: "CURRENT",
    },
  ];

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/memory") && method === "GET") {
      return Response.json({ items });
    }
    if (path.endsWith("/memory-candidates")) {
      return Response.json({ items: [] });
    }
    if (path.endsWith("/memory/51/confirm") && method === "POST") {
      items = items.map((i) => (i.id === 51 ? { ...i, status: "ACTIVE" } : i));
      return Response.json({ id: 51, status: "ACTIVE" });
    }
    if (path.endsWith("/memory/51/correct") && method === "POST") {
      return new Response(JSON.stringify({ detail: "Correction write conflict" }), {
        status: 409,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (path.endsWith("/memory/52/correct") && method === "POST") {
      items = items.map((i) => (i.id === 52 ? { ...i, content: body.content } : i));
      return Response.json({ id: 152, superseded: 52, status: "ACTIVE" });
    }
    return Response.json({ items: [] });
  };

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(MemoryPanel, { embedded: true, sources: [] }));
    });

    // Edit & approve #51 -> confirm passes, correct fails
    await act(async () => {
      findButtonByText(view.root.findByProps({ "data-memory-id": 51 }), /^Edit$/).props.onClick();
    });
    await act(async () => {
      view.root
        .findByProps({ "data-memory-id": 51 })
        .findByType("textarea")
        .props.onChange({ target: { value: "Edited draft text" } });
    });
    const loadsBefore = requests.filter((r) => r.path.endsWith("/memory") && r.method === "GET").length;
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 51 }), /Save & approve/).props.onClick();
    });

    const alerts = view.root.findAllByProps({ role: "alert" });
    assert.ok(
      alerts.some((a) => textContent(a).includes("Correction write conflict")),
      "Expected step-2 correction error in role=alert",
    );
    assert.ok(
      requests.filter((r) => r.path.endsWith("/memory") && r.method === "GET").length > loadsBefore,
      "Expected reload after partial confirm+correct failure",
    );
    assert.equal(contextEvents, 1, "Expected interview-context-changed because confirm committed");

    // Edit active #52 (revision is undefined -> expected_revision must be omitted)
    await act(async () => {
      findButtonByText(view.root.findByProps({ "data-memory-id": 52 }), /^Edit$/).props.onClick();
    });
    await act(async () => {
      view.root
        .findByProps({ "data-memory-id": 52 })
        .findByType("textarea")
        .props.onChange({ target: { value: "Updated active without revision" } });
    });
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 52 }), /^Save$/).props.onClick();
    });

    const correct52 = requests.find((r) => r.path.endsWith("/memory/52/correct"));
    assert.deepEqual(correct52.body, { content: "Updated active without revision" });
    assert.equal("expected_revision" in correct52.body, false);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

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

test("MemoryPanel protects provenance on unchanged edit, isolates concurrent edit B while saving A, reloads on 409, and clears actionError on Retry", async () => {
  const env = setupBrowserEnv();
  const requests = [];
  let resolveSaveA;
  let failInitialLoad = false;
  let failActive409 = true;

  let items = [
    {
      id: 61,
      mtype: "ProjectUnderstanding",
      content: "Unchanged repo insight",
      source: "repository_observation",
      status: "PENDING_REVIEW",
      revision: 2,
      freshness: "CURRENT",
    },
    {
      id: 62,
      mtype: "Preference",
      content: "Active memory A",
      source: "user_statement",
      status: "ACTIVE",
      revision: 1,
      freshness: "CURRENT",
    },
    {
      id: 63,
      mtype: "Preference",
      content: "Active memory B",
      source: "user_statement",
      status: "ACTIVE",
      revision: 1,
      freshness: "CURRENT",
    },
  ];

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/memory") && method === "GET") {
      if (failInitialLoad) {
        return new Response(JSON.stringify({ detail: "Temporary load outage" }), {
          status: 503,
          headers: { "Content-Type": "application/json" },
        });
      }
      return Response.json({ items });
    }
    if (path.endsWith("/memory-candidates")) {
      return Response.json({ items: [] });
    }
    if (path.endsWith("/memory-candidates/review") && method === "POST") {
      const reqItem = body.items[0];
      items = items.map((i) => (i.id === reqItem.candidate_id ? { ...i, status: "ACTIVE" } : i));
      return Response.json({
        results: [{ id: reqItem.candidate_id, status: "CONFIRMED", revision: reqItem.expected_revision + 1 }],
      });
    }
    if (path.endsWith("/memory/62/correct") && method === "POST") {
      await new Promise((resolve) => {
        resolveSaveA = resolve;
      });
      items = items.map((i) => (i.id === 62 ? { ...i, content: body.content, revision: 2 } : i));
      return Response.json({ id: 162, superseded: 62, status: "ACTIVE" });
    }
    if (path.endsWith("/memory/63/correct") && method === "POST") {
      if (failActive409) {
        items = items.map((i) => (i.id === 63 ? { ...i, revision: 4 } : i));
        return new Response(JSON.stringify({ detail: "Stale study memory revision" }), {
          status: 409,
          headers: { "Content-Type": "application/json" },
        });
      }
      return Response.json({ id: 163, superseded: 63, status: "ACTIVE" });
    }
    return Response.json({ items: [] });
  };

  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(h(MemoryPanel, { embedded: true, sources: [] }));
    });

    // Embedded root must be a semantic <section> landmark (not <div>)
    const embeddedSection = view.root.findByProps({ className: "ia-chat-memory-embedded" });
    assert.equal(embeddedSection.type, "section");

    // 1. Open Edit on #61 without changing text -> Save & approve must omit edited_content
    await act(async () => {
      findButtonByText(view.root.findByProps({ "data-memory-id": 61 }), /^Edit$/).props.onClick();
    });
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 61 }), /Save & approve/).props.onClick();
    });
    const unchangedReview = requests.find((r) => r.path.endsWith("/memory-candidates/review"));
    assert.deepEqual(unchangedReview.body, {
      items: [{ candidate_id: 61, expected_revision: 2, action: "confirm" }],
    });
    assert.equal("edited_content" in unchangedReview.body.items[0], false);

    // 2. Concurrent edit: start saving A (#62), switch to editing B (#63) while A is in flight
    await act(async () => {
      findButtonByText(view.root.findByProps({ "data-memory-id": 62 }), /^Edit$/).props.onClick();
    });
    await act(async () => {
      view.root
        .findByProps({ "data-memory-id": 62 })
        .findByType("textarea")
        .props.onChange({ target: { value: "Updated memory A" } });
    });

    let saveAPromise;
    await act(async () => {
      saveAPromise = findButtonByText(view.root.findByProps({ "data-memory-id": 62 }), /^Save$/).props.onClick();
    });

    // While A is in flight, start editing B and type a draft
    await act(async () => {
      findButtonByText(view.root.findByProps({ "data-memory-id": 63 }), /^Edit$/).props.onClick();
    });
    await act(async () => {
      view.root
        .findByProps({ "data-memory-id": 63 })
        .findByType("textarea")
        .props.onChange({ target: { value: "In-progress draft for B" } });
    });

    // Now finish A's save + reload -> B's editor and draft must stay intact!
    await act(async () => {
      resolveSaveA();
      await saveAPromise;
    });
    const textareaB = view.root.findByProps({ "data-memory-id": 63 }).findByType("textarea");
    assert.equal(textareaB.props.value, "In-progress draft for B");

    // 3. Active memory 409 on #63 preserves alert AND triggers reload to fetch revision=4
    const loadsBefore409 = requests.filter((r) => r.path.endsWith("/memory") && r.method === "GET").length;
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 63 }), /^Save$/).props.onClick();
    });
    assert.ok(
      view.root.findAllByProps({ role: "alert" }).some((a) => textContent(a).includes("Stale study memory revision")),
      "Expected 409 error in role=alert",
    );
    assert.ok(
      requests.filter((r) => r.path.endsWith("/memory") && r.method === "GET").length > loadsBefore409,
      "Expected reload after 409 on active correction",
    );

    // 4. Trigger load error -> Retry clears stale actionError and recovers cleanly
    failInitialLoad = true;
    await act(async () => {
      await findButtonByText(view.root.findByProps({ "data-memory-id": 63 }), /^Save$/).props.onClick();
    });
    failInitialLoad = false;
    const retryBtn = findButtonByText(view.root, /^Retry$/);
    assert.ok(retryBtn, "Expected Retry button on load failure");
    await act(async () => {
      await retryBtn.props.onClick();
    });
    assert.equal(view.root.findAllByProps({ role: "alert" }).length, 0, "Retry must clear stale actionError");
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("MemoryPanel standalone dialog guards drag-out backdrop clicks, closes cleanly on unmount, and restores focus", async () => {
  const env = setupBrowserEnv();
  const triggerBtn = new FocusableElement();
  globalThis.document.activeElement = triggerBtn;

  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/memory")) return Response.json({ items: [] });
    return Response.json({ items: [] });
  };

  let closeCount = 0;
  let dialogNode;
  let capturedDialogOnClose;
  let view;
  try {
    setLocale("en");
    await act(async () => {
      view = create(
        h(MemoryPanel, {
          sources: [],
          onClose: () => {
            closeCount += 1;
          },
        }),
        {
          createNodeMock: (node) => {
            if (node.type === "dialog") {
              dialogNode = {
                open: false,
                closedByCleanup: false,
                showModal() {
                  this.open = true;
                },
                close() {
                  this.open = false;
                  this.closedByCleanup = true;
                  // Simulate native <dialog> firing its onClose handler synchronously during close()
                  capturedDialogOnClose?.();
                },
              };
              return dialogNode;
            }
            return null;
          },
        },
      );
    });

    const dialogEl = view.root.findByType("dialog");
    capturedDialogOnClose = dialogEl.props.onClose;
    const fakeBackdrop = { id: "backdrop" };
    const fakeInner = { id: "inner" };

    // Drag-out selection (mousedown inside, click/release on backdrop) must NOT close
    await act(async () => {
      dialogEl.props.onMouseDown({ target: fakeInner, currentTarget: fakeBackdrop });
      dialogEl.props.onClick({ target: fakeBackdrop, currentTarget: fakeBackdrop });
    });
    assert.equal(closeCount, 0, "Drag-out release on backdrop must not close dialog");

    // Direct backdrop click (mousedown + click on backdrop) closes dialog
    await act(async () => {
      dialogEl.props.onMouseDown({ target: fakeBackdrop, currentTarget: fakeBackdrop });
      dialogEl.props.onClick({ target: fakeBackdrop, currentTarget: fakeBackdrop });
    });
    assert.equal(closeCount, 1);

    // Unmount closes native dialog without spuriously calling onClose again, and restores focus
    triggerBtn.focused = false;
    globalThis.document.activeElement = null;
    await act(async () => view.unmount());
    view = null;
    assert.equal(dialogNode.closedByCleanup, true);
    assert.equal(closeCount, 1, "Cleanup dialog.close() must not spuriously invoke onClose");
    assert.equal(triggerBtn.focused, true, "Unmounting standalone dialog must restore previous focus");
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("InterviewSettings and MemoryPanel enforce zero inline styles, zero window.confirm/prompt, zero barrel kit imports, zero Dreaming, and v4.6 CSS tokens/specificity", async () => {
  const [settingsSrc, memorySrc, interviewCss, chatCss] = await Promise.all([
    readFile(SETTINGS_SRC, "utf8"),
    readFile(MEMORY_SRC, "utf8"),
    readFile(INTERVIEW_CSS_SRC, "utf8"),
    readFile(CHAT_CSS_SRC, "utf8"),
  ]);

  for (const [name, src] of [
    ["InterviewSettings.tsx", settingsSrc],
    ["MemoryPanel.tsx", memorySrc],
  ]) {
    assert.equal(/window\.(confirm|prompt)\b/.test(src), false, `${name} must not call window.confirm/prompt`);
    assert.equal(/\bstyle=\{\{/.test(src), false, `${name} must not use inline style={{}}`);
    assert.equal(/from\s+["']\.\.?\/kit["']/.test(src), false, `${name} must import kit modules explicitly, not from barrel`);
  }

  assert.equal(/Dreaming/i.test(memorySrc), false, "MemoryPanel.tsx must not contain Dreaming");
  assert.equal(memorySrc.includes("晨间整理报告"), false, "MemoryPanel.tsx must not contain 晨间整理报告");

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
