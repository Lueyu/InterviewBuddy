import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider } from "react-router-dom";

import { AppStateProvider } from "../src/components/AppState.tsx";
import { WorkspaceSessionContext } from "../src/interview/auth/AuthGate.tsx";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";
import { OnboardingWizard } from "../src/interview/onboarding/OnboardingWizard.tsx";

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (typeof node === "object") {
    if ("children" in node) return textContent(node.children);
    if ("props" in node && node.props && "children" in node.props) return textContent(node.props.children);
  }
  return "";
}

function createMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

function setupBrowserEnv(t, pathname = "/onboarding") {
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
    location: { origin: "http://127.0.0.1:5173", pathname, search: "" },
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
    dispatchEvent() {
      return true;
    },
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

  t.after(() => {
    for (const [k, desc] of Object.entries(prevDescriptors)) {
      if (desc) Object.defineProperty(globalThis, k, desc);
      else delete globalThis[k];
    }
  });
}

async function flushMicrotasks() {
  await Promise.resolve();
  await Promise.resolve();
  await new Promise((r) => setTimeout(r, 0));
}

function buildWizardRouter() {
  return createMemoryRouter(
    [
      {
        path: "/onboarding",
        element: h(
          AppStateProvider,
          null,
          h(
            WorkspaceSessionContext.Provider,
            {
              value: {
                canSignOut: false,
                signOut() {},
                account: null,
                isOwner: true,
                accountTier: "standard",
                isDeveloper: true,
                authMethod: "pat",
                identities: [],
                activeWorkspace: "personal",
                sessionNamespaceKey: "personal",
                switchWorkspace() {},
                refreshSession: async () => {},
                requireAccount: false,
                demoReadonly: true,
              },
            },
            h(OnboardingProvider, null, h(OnboardingWizard)),
          ),
        ),
      },
      { path: "/chat", element: h("div", { "data-testid": "chat-dest" }, "CHAT_DEST") },
      { path: "/exam", element: h("div", { "data-testid": "exam-dest" }, "EXAM_DEST") },
    ],
    { initialEntries: ["/onboarding"] },
  );
}

test("OnboardingWizard auto-skips Step 5 when device_paired is true and navigates directly to /exam", async (t) => {
  setupBrowserEnv(t, "/onboarding");

  const patchActions = [];
  let onboardingState = {
    version: 5,
    total_steps: 5,
    wizard_completed_at: null,
    wizard_skipped_at: null,
    tour_completed_at: null,
    tour_skipped_at: null,
    checklist_dismissed: false,
    focus_domains: [],
    should_show_wizard: true,
    should_show_tour: false,
    show_checklist: false,
    account_registered: false,
    experience_imported: false,
    device_paired: true,
    pairing_code: null,
  };

  const makePayload = () => ({
    onboarding: onboardingState,
    workspace: {
      slug: "personal",
      industry_key: "tech_ai",
      pack_id: "ai-engineering",
      show_repo_connector: true,
      target_role: "AI Agent 应用开发工程师",
      target_level: "senior_3_5",
    },
    llm: {
      configured: false,
      ready: false,
      source: "none",
      provider: "deepseek",
      base_url: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
      presets: [],
    },
    industries: [],
    seniority_levels: [],
    checklist: { total_count: 4, completed_count: 0, material_or_competency_checked: false, items: [] },
    demo_workspace_slug: "demo",
  });

  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    const method = (init.method || "GET").toUpperCase();
    if (raw.includes("/onboarding/state") && method === "GET") {
      return Response.json(makePayload());
    }
    if (raw.includes("/onboarding/state") && method === "PATCH") {
      const body = JSON.parse(String(init.body || "{}"));
      patchActions.push(body.action);
      if (body.action === "save_profile") {
        onboardingState = { ...onboardingState, focus_domains: body.focus_domains || [] };
      } else if (body.action === "complete_wizard") {
        onboardingState = { ...onboardingState, wizard_completed_at: "2026-12-11T00:00:00Z", should_show_wizard: false };
      }
      return Response.json(makePayload());
    }
    if (raw.includes("/onboarding/starter-pack")) {
      return Response.json({ status: "idle", generated_count: 0, items: [] });
    }
    return Response.json({});
  };

  const router = buildWizardRouter();
  let renderer;
  await act(async () => {
    renderer = create(h(RouterProvider, { router }));
    await flushMicrotasks();
  });

  // Step 1 shows 4 steps total and omits Step 5 Connect PC pill
  assert.match(textContent(renderer.toJSON()), /1 \/ 4/);
  assert.equal(
    renderer.root.findAllByType("button").some((b) => textContent(b.props.children).includes("连接电脑")),
    false,
    "Step 5 Connect PC pill must be hidden when device_paired === true",
  );

  // Step 1 -> 2 -> 3 -> 4
  for (let i = 0; i < 3; i += 1) {
    const cta = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
    await act(async () => {
      await cta.props.onClick();
      await flushMicrotasks();
    });
  }

  const step4Text = textContent(renderer.toJSON());
  assert.match(step4Text, /4 \/ 4/);
  assert.match(step4Text, /完成并开启首次诊断/);
  assert.doesNotMatch(step4Text, /下一步：可选连接电脑/);

  const cta4 = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
  await act(async () => {
    await cta4.props.onClick();
    await flushMicrotasks();
  });

  assert.equal(patchActions.includes("init_device_pair"), false);
  assert.equal(patchActions.includes("skip_device_pair"), false);
  assert.ok(patchActions.includes("complete_wizard"));
  assert.ok(renderer.root.findByProps({ "data-testid": "exam-dest" }));
  await act(async () => renderer.unmount());
});

test("OnboardingWizard preserves 5 steps when device_paired is false", async (t) => {
  setupBrowserEnv(t, "/onboarding");

  const patchActions = [];
  let onboardingState = {
    version: 5,
    total_steps: 5,
    wizard_completed_at: null,
    wizard_skipped_at: null,
    tour_completed_at: null,
    tour_skipped_at: null,
    checklist_dismissed: false,
    focus_domains: [],
    should_show_wizard: true,
    should_show_tour: false,
    show_checklist: false,
    account_registered: false,
    experience_imported: false,
    device_paired: false,
    pairing_code: null,
  };

  const makePayload = () => ({
    onboarding: onboardingState,
    workspace: {
      slug: "personal",
      industry_key: "tech_ai",
      pack_id: "ai-engineering",
      show_repo_connector: true,
      target_role: "AI Agent 应用开发工程师",
      target_level: "senior_3_5",
    },
    llm: { configured: false, ready: false, source: "none", presets: [] },
    industries: [],
    seniority_levels: [],
    checklist: { total_count: 4, completed_count: 0, material_or_competency_checked: false, items: [] },
    demo_workspace_slug: "demo",
  });

  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    const method = (init.method || "GET").toUpperCase();
    if (raw.includes("/onboarding/state") && method === "GET") {
      return Response.json(makePayload());
    }
    if (raw.includes("/onboarding/state") && method === "PATCH") {
      const body = JSON.parse(String(init.body || "{}"));
      patchActions.push(body.action);
      if (body.action === "init_device_pair") {
        onboardingState = { ...onboardingState, pairing_code: "123456" };
      }
      return Response.json(makePayload());
    }
    return Response.json({});
  };

  const router = buildWizardRouter();
  let renderer;
  await act(async () => {
    renderer = create(h(RouterProvider, { router }));
    await flushMicrotasks();
  });

  assert.match(textContent(renderer.toJSON()), /1 \/ 5/);
  assert.equal(
    renderer.root.findAllByType("button").some((b) => textContent(b.props.children).includes("连接电脑")),
    true,
  );

  for (let i = 0; i < 4; i += 1) {
    const cta = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
    await act(async () => {
      await cta.props.onClick();
      await flushMicrotasks();
    });
  }

  assert.match(textContent(renderer.toJSON()), /5 \/ 5/);
  assert.ok(patchActions.includes("init_device_pair"));
  await act(async () => renderer.unmount());
});
