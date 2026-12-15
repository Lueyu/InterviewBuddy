import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { AppStateProvider } from "../src/components/AppState.tsx";
import { setLocale, getLocale } from "../src/i18n.ts";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import InterviewSettings from "../src/interview/InterviewSettings.tsx";
import { WorkspaceSessionContext } from "../src/interview/auth/AuthGate.tsx";

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (typeof node === "object" && "children" in node) return textContent(node.children);
  return "";
}

function createMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(k, String(v)); },
    removeItem: (k) => { map.delete(k); },
    clear: () => { map.clear(); },
  };
}

function setupBrowserEnv() {
  const previousLocale = getLocale();
  const prevDescriptors = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
  };

  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const docEl = { dataset: {}, style: {}, lang: "zh-CN" };
  const win = {
    localStorage,
    sessionStorage,
    innerWidth: 1280,
    location: { origin: "http://localhost:5173", pathname: "/settings", search: "?tab=diagnostics" },
    matchMedia: () => ({
      matches: false,
      media: "",
      addEventListener() {},
      removeEventListener() {},
      addListener() {},
      removeListener() {},
    }),
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    setTimeout,
    clearTimeout,
  };
  const doc = {
    documentElement: docEl,
    body: { style: {}, dataset: {} },
    title: "",
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
    getElementById: () => null,
  };

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });

  return () => {
    setLocale(previousLocale);
    for (const [k, desc] of Object.entries(prevDescriptors)) {
      if (desc) Object.defineProperty(globalThis, k, desc);
      else delete globalThis[k];
    }
  };
}

function makeSession(overrides = {}) {
  return {
    canSignOut: true,
    signOut: () => {},
    account: { id: 1, email: "owner@example.com", display_name: "Owner", is_owner: true, account_tier: "standard" },
    isOwner: true,
    accountTier: "standard",
    isDeveloper: false,
    authMethod: "password",
    identities: [],
    activeWorkspace: "personal",
    sessionNamespaceKey: "acct:1:personal",
    switchWorkspace: () => {},
    refreshSession: async () => {},
    ...overrides,
  };
}

async function mountDiagnostics(sessionValue, tokenRequest) {
  const requestedPaths = [];
  globalThis.fetch = async (url, options) => {
    const parsed = new URL(String(url), "http://localhost:5173");
    requestedPaths.push(parsed.pathname);
    if (parsed.pathname.endsWith("/ops/health")) {
      return Response.json({
        ok: true,
        database: true,
        llm: { configured: true, model: "deepseek-v4-flash" },
        worker: { alive: true, age_seconds: 5 },
      });
    }
    if (parsed.pathname.endsWith("/observatory/traces")) {
      return Response.json({
        items: [
          {
            id: 77,
            short_code: "TR-DEV77",
            kind: "study_chat",
            title: "Developer trace",
            status: "SUCCESS",
            duration_ms: 120,
            span_count: 3,
          },
        ],
      });
    }
    if (tokenRequest && parsed.pathname.includes("/auth/developer-tokens")) {
      return tokenRequest(parsed.pathname, options.method || "GET");
    }
    if (parsed.pathname.endsWith("/auth/developer-tokens")) {
      return Response.json({ items: [] });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        path: "/settings",
        element: h(
          WorkspaceSessionContext.Provider,
          { value: sessionValue },
          h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
        ),
      },
    ],
    { initialEntries: ["/settings?tab=diagnostics"] },
  );

  let view;
  await act(async () => {
    view = create(h(RouterProvider, { router }));
  });
  return { view, requestedPaths };
}

test("password-authenticated owner can read both /ops/health and /observatory/traces on /settings", async () => {
  const cleanup = setupBrowserEnv();
  setLocale("zh-CN");
  let view;
  try {
    const mounted = await mountDiagnostics(
      makeSession({ isOwner: true, accountTier: "standard", isDeveloper: false }),
    );
    view = mounted.view;
    assert.ok(
      mounted.requestedPaths.some((p) => p.endsWith("/ops/health")),
      "Owner should probe /ops/health",
    );
    assert.ok(
      mounted.requestedPaths.some((p) => p.includes("/observatory/traces")),
      "Owner should also read /observatory/traces without artificial developer-tier 403",
    );
  } finally {
    if (view) await act(async () => { view.unmount(); });
    cleanup();
  }
});

test("standard non-owner user never fetches /ops/health or /observatory/traces on /settings", async () => {
  const cleanup = setupBrowserEnv();
  setLocale("en");
  let view;
  try {
    const mounted = await mountDiagnostics(
      makeSession({
        account: { id: 2, email: "user@example.com", display_name: "User", is_owner: false, account_tier: "standard" },
        isOwner: false,
        accountTier: "standard",
        isDeveloper: false,
      }),
    );
    view = mounted.view;
    assert.ok(
      !mounted.requestedPaths.some((p) => p.includes("/observatory/traces")),
      `Should not request /observatory/traces for standard user, got: ${mounted.requestedPaths.join(", ")}`,
    );
    assert.ok(
      !mounted.requestedPaths.some((p) => p.includes("/ops/health")),
      `Should not request /ops/health for non-owner user, got: ${mounted.requestedPaths.join(", ")}`,
    );
  } finally {
    if (view) await act(async () => { view.unmount(); });
    cleanup();
  }
});

test("developer-tier account fetches /observatory/traces normally on /settings", async () => {
  const cleanup = setupBrowserEnv();
  setLocale("en");
  let view;
  try {
    const mounted = await mountDiagnostics(
      makeSession({
        account: { id: 3, email: "dev@example.com", display_name: "Dev", is_owner: false, account_tier: "developer" },
        isOwner: false,
        accountTier: "developer",
        isDeveloper: true,
        authMethod: "developer_token",
      }),
    );
    view = mounted.view;
    assert.ok(
      mounted.requestedPaths.some((p) => p.endsWith("/observatory/traces")),
      "Developer-tier user should fetch /observatory/traces",
    );
    const text = textContent(view.toJSON());
    assert.match(text, /TR-DEV77/);
    assert.doesNotMatch(text, /OpenTelemetry|or developer accounts/);
    assert.ok(!mounted.requestedPaths.some((path) => path.includes("/ops/")));
    assert.equal(view.root.findAllByProps({ "data-testid": "cp-developer-tokens-card" }).length, 0);
  } finally {
    if (view) await act(async () => { view.unmount(); });
    cleanup();
  }
});

test("owner token errors are actionable and revocation removes the one-time secret", async () => {
  const cleanup = setupBrowserEnv();
  setLocale("zh-CN");
  let view;
  let fail = true;
  try {
    ({ view } = await mountDiagnostics(makeSession({}), (path, method) => {
      if (method === "GET") return Response.json({ items: [] });
      if (fail) return Response.json({ detail: "private detail" }, { status: 503 });
      if (path.endsWith("/revoke")) return Response.json({ id: 21, status: "REVOKED" });
      return Response.json({ id: 21, token_prefix: "issued", token: "shown-once", status: "ACTIVE" });
    }));
    const card = view.root.findByProps({ "data-testid": "cp-developer-tokens-card" });
    const submit = () => card.findByType("form").props.onSubmit({ preventDefault() {} });
    const content = () => textContent(view.toJSON());
    await act(submit);
    assert.match(content(), /未能确认签发/);
    assert.doesNotMatch(content(), /private detail/);
    fail = false;
    await act(submit);
    assert.match(content(), /shown-once/);
    assert.doesNotMatch(content(), /ACTIVE|未能确认签发/);
    const revoke = () => card.findAllByType("button").find((b) => textContent(b) === "吊销").props.onClick();
    fail = true;
    await act(revoke);
    assert.match(content(), /未能确认吊销/);
    fail = false;
    await act(revoke);
    assert.match(content(), /已吊销/);
    assert.doesNotMatch(content(), /shown-once|REVOKED|未能确认吊销/);
  } finally {
    if (view) await act(async () => view.unmount());
    cleanup();
  }
});
