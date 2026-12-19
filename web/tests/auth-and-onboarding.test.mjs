import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import { evaluatePasswordStrength } from "../src/interview/auth/passwordStrength.ts";
import AccountForm from "../src/interview/auth/AccountForm.tsx";
import AuthStage from "../src/interview/auth/AuthStage.tsx";
import DeveloperPatView from "../src/interview/auth/DeveloperPatView.tsx";
import PasswordResetView from "../src/interview/auth/PasswordResetView.tsx";
import RecoveryCeremony from "../src/interview/auth/RecoveryCeremony.tsx";
import GettingStartedChecklist from "../src/interview/onboarding/GettingStartedChecklist.tsx";
import { OnboardingProvider, useOnboarding } from "../src/interview/onboarding/OnboardingContext.tsx";
import { AppQueryProvider, createAppQueryClient } from "../src/query/client.tsx";
import { queryKeys } from "../src/query/keys.ts";
import { OnboardingWizard } from "../src/interview/onboarding/OnboardingWizard.tsx";
import { LocalModelSetupPanel } from "../src/interview/settings/ModelsRegistryPanel.tsx";
import SpotlightTour from "../src/interview/onboarding/SpotlightTour.tsx";

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem(k) {
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      map.set(k, String(v));
    },
    removeItem(k) {
      map.delete(k);
    },
    clear() {
      map.clear();
    },
  };
}

function collectText(node) {
  if (node == null) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

async function flush() {
  for (let i = 0; i < 6; i++) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

async function withMockBrowser(fetchImpl, fn) {
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevDocument = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevLocalStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevSessionStorage = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");

  const listeners = new Map();
  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();

  const mockWindow = {
    innerWidth: 1440,
    innerHeight: 900,
    localStorage,
    sessionStorage,
    location: { pathname: "/chat", search: "", assign() {} },
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    setInterval: globalThis.setInterval.bind(globalThis),
    clearInterval: globalThis.clearInterval.bind(globalThis),
    dispatchEvent() {
      return true;
    },
    addEventListener(type, cb) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(cb);
    },
    removeEventListener(type, cb) {
      listeners.get(type)?.delete(cb);
    },
    dispatchWindowEvent(type, event) {
      for (const cb of listeners.get(type) ?? []) cb(event);
    },
  };

  const mockRect = { left: 200, top: 640, width: 640, height: 96, right: 840, bottom: 736 };
  const mockDocument = {
    documentElement: { dataset: {} },
    querySelector: () => ({
      getBoundingClientRect: () => mockRect,
      scrollIntoView() {},
    }),
  };

  Object.defineProperty(globalThis, "window", { value: mockWindow, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: mockDocument, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  if (fetchImpl) {
    Object.defineProperty(globalThis, "fetch", { value: fetchImpl, configurable: true, writable: true });
  }

  try {
    return await fn({ mockWindow, localStorage, sessionStorage });
  } finally {
    const restore = (k, d) => {
      if (d) Object.defineProperty(globalThis, k, d);
      else delete globalThis[k];
    };
    restore("window", prevWindow);
    restore("document", prevDocument);
    restore("localStorage", prevLocalStorage);
    restore("sessionStorage", prevSessionStorage);
    restore("fetch", prevFetch);
  }
}

test("registration and recovery count code points within the same bounds as the server", () => {
  assert.equal(evaluatePasswordStrength("🪁🪂🛶🗻").tier, 1);
  assert.match(evaluatePasswordStrength("🪁🪂🛶🗻").zh, /还差 4/);
  assert.equal(evaluatePasswordStrength("🪁🪂🛶🗻hello").tier, 2);
  assert.equal(evaluatePasswordStrength("aB".repeat(64)).tier, 2);
  assert.equal(evaluatePasswordStrength("aB".repeat(64) + "c").tier, 1);
  assert.equal(evaluatePasswordStrength("aA".repeat(8)).tier, 1);
  assert.equal(evaluatePasswordStrength("        ").tier, 1);
  assert.equal(evaluatePasswordStrength(" AlicesName ", "alicesname").tier, 1);
  assert.doesNotMatch(evaluatePasswordStrength("12345678").en, /NIST|certified|accepted|strong/i);
});

test("AccountForm switches to register mode, explains workspace permissions, password length guidance, and dynamic OAuth visibility", async () => {
  await withMockBrowser(async () => Response.json({}), async () => {
    const providersWithOAuth = {
      registration_enabled: true,
      has_any_account: false,
      oauth: [
        { id: "google", name: "Google", flow: "redirect", enabled: true },
        { id: "wechat", name: "微信", flow: "qr", enabled: true },
      ],
      password_rules: { min_length: 8, max_length: 128, require_mixed_classes: false },
    };

    let tree;
    act(() => {
      tree = create(
        h(AccountForm, {
          providers: providersWithOAuth,
          onAuthenticated() {},
          onOpenReset() {},
          onOpenPat() {},
          onOpenWeChatQr() {},
        }),
      );
    });

    const initialText = collectText(tree.toJSON());
    assert.match(initialText, /Google/);
    assert.match(initialText, /微信/);

    // Switch to register tab
    const registerTab = tree.root
      .findAllByType("button")
      .find((b) => b.props.role === "tab" && b.props["aria-selected"] === false);
    assert.ok(registerTab, "register tab must exist when registration_enabled is true");
    act(() => registerTab.props.onClick());

    const regText = collectText(tree.toJSON());
    assert.match(regText, /每个账号都有独立的学习档案|Your study profile is private/);
    assert.doesNotMatch(regText, /工作区|工作空间/);
    assert.doesNotMatch(regText, /首个注册将自动成为管理员|automatically claim Owner/);

    // Complete Step 1 (Role + Username) -> Step 2 (Password + meter)
    const regUserInput = tree.root.findByProps({ id: "cp-auth-username" });
    act(() => regUserInput.props.onChange({ target: { value: "lueyu" } }));
    await act(async () => {
      await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
    });

    // Check the longer passphrase feedback on step 2.
    const pwInput = tree.root.findByProps({ id: "cp-auth-password" });
    act(() => pwInput.props.onChange({ target: { value: "my-career-2026" } }));
    const meterText = collectText(tree.toJSON());
    assert.match(meterText, /14 个字符|14 characters/);

    // When no OAuth providers configured, hide OAuth buttons
    act(() => {
      tree.update(
        h(AccountForm, {
          providers: {
            registration_enabled: true,
            has_any_account: true,
            oauth: [],
            password_rules: { min_length: 8, max_length: 128, require_mixed_classes: false },
          },
          onAuthenticated() {},
          onOpenReset() {},
          onOpenPat() {},
          onOpenWeChatQr() {},
        }),
      );
    });
    const noOAuthText = collectText(tree.toJSON());
    assert.doesNotMatch(noOAuthText, /Google/);

    act(() => tree.unmount());
  });
});

test("AccountForm shows 429 rate-limit countdown banner when server throttles login", async () => {
  await withMockBrowser(
    async () =>
      new Response(JSON.stringify({ detail: "尝试次数过多，请稍后再试。" }), {
        status: 429,
        headers: { "Content-Type": "application/json", "Retry-After": "45" },
      }),
    async () => {
      let tree;
      act(() => {
        tree = create(
          h(AccountForm, {
            providers: {
              registration_enabled: true,
              has_any_account: true,
              oauth: [],
              password_rules: { min_length: 8, max_length: 128, require_mixed_classes: false },
            },
            onAuthenticated() {},
            onOpenReset() {},
            onOpenPat() {},
            onOpenWeChatQr() {},
          }),
        );
      });

      act(() => {
        tree.root.findByProps({ id: "cp-auth-username" }).props.onChange({ target: { value: "lueyu" } });
        tree.root.findByProps({ id: "cp-auth-password" }).props.onChange({ target: { value: "wrongpass" } });
      });

      await act(async () => {
        await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });

      const errText = collectText(tree.toJSON());
      assert.match(errText, /45/);
      act(() => tree.unmount());
    },
  );
});

test("RecoveryCeremony chunks 32-char recovery code and gates continuation on confirmation", async () => {
  await withMockBrowser(async () => Response.json({}), async () => {
    let continued = false;
    let tree;
    act(() => {
      tree = create(
        h(RecoveryCeremony, {
          username: "lueyu",
          recoveryCode: "ABCD1234EFGH5678IJKL9012MNOP3456",
          onContinue: () => {
            continued = true;
          },
        }),
      );
    });

    const rendered = collectText(tree.toJSON());
    assert.match(rendered, /ABCD-1234/);
    assert.match(rendered, /MNOP-3456/);

    const continueBtn = tree.root
      .findAllByType("button")
      .find((b) => String(b.props.className || "").includes("cp-auth-primary-btn"));
    assert.ok(continueBtn, "continue button must exist");
    assert.equal(continueBtn.props.disabled, true, "continue must stay disabled before confirmation");

    const checkbox = tree.root.findByType("input");
    act(() => checkbox.props.onChange({ target: { checked: true } }));

    const enabledBtn = tree.root
      .findAllByType("button")
      .find((b) => String(b.props.className || "").includes("cp-auth-primary-btn"));
    assert.equal(enabledBtn.props.disabled, false);
    act(() => enabledBtn.props.onClick());
    assert.equal(continued, true);

    act(() => tree.unmount());
  });
});

test("DeveloperPatView trims pasted token whitespace and submits to /auth/pat", async () => {
  const calls = [];
  await withMockBrowser(
    async (url, init) => {
      calls.push({ url, body: JSON.parse(init.body) });
      return Response.json({
        authenticated: true,
        auth_method: "pat",
        is_owner: true,
        account: null,
        workspace: { id: 1, slug: "personal", name: "Personal", is_demo: false },
        identities: [],
        requires_onboarding: false,
      });
    },
    async () => {
      let authedToken = null;
      let tree;
      act(() => {
        tree = create(
          h(DeveloperPatView, {
            onAuthenticated: (_resp, token) => {
              authedToken = token;
            },
            onBack() {},
          }),
        );
      });

      act(() => {
        tree.root.findByProps({ id: "cp-pat-token" }).props.onChange({ target: { value: "  pat-secret\r\n123  " } });
      });
      await act(async () => {
        await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });

      assert.equal(calls.length, 1);
      assert.equal(calls[0].body.workspace, "");
      assert.equal(calls[0].body.token, "pat-secret123");
      assert.equal(authedToken, "pat-secret123");
      act(() => tree.unmount());
    },
  );
});

test("a late initial read cannot reopen the wizard after skipping it", async () => {
  const client = createAppQueryClient();
  const key = queryKeys.onboardingState();
  const state = (open) => ({ onboarding: { should_show_wizard: open, should_show_tour: !open } });
  let release, controls, path, reads = 0;
  function Capture() {
    controls = useOnboarding();
    path = useLocation().pathname;
    return null;
  }
  await withMockBrowser(async (url, init) => {
    assert.ok(String(url).endsWith("/onboarding/state"));
    if (init.method === "PATCH") {
      assert.equal(JSON.parse(init.body).action, "skip_wizard");
      return Response.json(state(false));
    }
    if (++reads === 1) await new Promise((resolve) => { release = resolve; });
    return Response.json(state(true));
  }, async () => {
    let tree;
    try {
      await act(async () => {
        tree = create(h(AppQueryProvider, { scopeKey: "fresh", client },
          h(MemoryRouter, { initialEntries: ["/onboarding"] }, h(OnboardingProvider, null, h(Capture)))));
      });
      assert.equal(reads, 1);
      assert.equal(controls.loading, true);
      await act(async () => { await controls.skipWizard(); });
      assert.equal(path, "/chat");
      await act(async () => { release(); });
      await flush();
      assert.equal(path, "/chat");
      assert.deepEqual(client.getQueryData(key), state(false));
      assert.equal(client.isFetching({ queryKey: key }), 0);
      assert.equal(controls.tourOpen, true);
      await act(async () => { await controls.refresh(); });
      assert.equal(reads, 2);
      assert.equal(path, "/onboarding");
    } finally {
      await act(async () => tree?.unmount());
      client.clear();
    }
  });
});

test("OnboardingWizard steps through 1->2->3 with shared-LLM green-light and persists profile", async () => {
  const actions = [];
  const statePayload = {
    workspace: {
      slug: "u-alice",
      name: "Alice",
      target_role: "AI Agent 应用开发工程师",
      target_level: "P6",
      focus_domains: ["rag", "harness"],
    },
    onboarding: {
      version: 1,
      wizard_completed_at: null,
      wizard_skipped_at: null,
      tour_completed_at: null,
      tour_skipped_at: null,
      checklist_dismissed: false,
      focus_domains: ["rag", "harness"],
      should_show_wizard: true,
      should_show_tour: false,
      show_checklist: true,
    },
    llm: {
      configured: true,
      source: "shared",
      model: "deepseek-chat",
      provider: "deepseek",
      preset_id: "deepseek",
      base_url: "https://api.deepseek.com/v1",
      daily_limit_cny: "10.00",
    },
    checklist: {
      role_configured: true,
      model_ready: true,
      first_practice_done: false,
      material_or_competency_checked: false,
      completed_count: 2,
      total_count: 4,
    },
  };

  await withMockBrowser(
    async (url, init = {}) => {
      const path = String(url);
      if (path.endsWith("/onboarding/state") && (init.method || "GET") === "GET") {
        return Response.json(statePayload);
      }
      if (path.endsWith("/onboarding/state") && init.method === "PATCH") {
        const body = JSON.parse(init.body);
        actions.push(body.action);
        if (body.action === "complete_wizard") {
          return Response.json({
            ...statePayload,
            onboarding: {
              ...statePayload.onboarding,
              wizard_completed_at: "2026-12-02T00:00:00Z",
              should_show_wizard: false,
              should_show_tour: true,
            },
          });
        }
        return Response.json(statePayload);
      }
      if (path.endsWith("/onboarding/starter-pack/generate") && init.method === "POST") {
        actions.push("generate_starter_pack");
        return Response.json({
          status: "ready",
          generated_count: 2,
          items: [
            { id: 1, short_code: "SP-001", title: "Sample starter question 1", qtype: "mcq", format: "single_choice", difficulty: 3, skill_name: "RAG" },
            { id: 2, short_code: "SP-002", title: "Sample starter question 2", qtype: "case_proposal", format: "case_proposal", difficulty: 4, skill_name: "Case" },
          ],
        });
      }
      if (path.endsWith("/settings/llm/presets")) {
        return Response.json({
          presets: [
            { id: "deepseek", name: "DeepSeek", name_en: "DeepSeek", provider: "deepseek", base_url: "https://api.deepseek.com", default_model: "deepseek-chat", models: [] },
            { id: "openai", name: "OpenAI", name_en: "OpenAI", provider: "openai", base_url: "https://api.openai.com/v1", default_model: "gpt-4.1-mini", models: [] },
          ],
        });
      }
      return Response.json({});
    },
    async () => {
      let tree;
      act(() => {
        tree = create(
          h(MemoryRouter, { initialEntries: ["/onboarding"] },
            h(OnboardingProvider, null, h(OnboardingWizard)),
          ),
        );
      });
      await flush();

      // Step 1 highlights honest UNKNOWN boundary
      assert.match(collectText(tree.toJSON()), /待评估|Unassessed/i);
      assert.doesNotMatch(collectText(tree.toJSON()), /完全独立的题库|切换行业|学完自动安排|strictly isolated questions|switch industries/i);
      assert.doesNotMatch(collectText(tree.toJSON()), /\bUNKNOWN\b/);

      const steps = () => tree.root.findAllByType("button")
        .filter((b) => b.props.className?.startsWith("cp-ob-step-pill"));
      assert.equal(steps()[0].props["aria-current"], "step");
      assert.ok(steps().every((b) => b.props.disabled), "only completed steps are clickable");
      assert.equal(tree.root.findByType("main").props.tabIndex, -1);

      // Advance Step 1 -> Step 2
      const next1 = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.className || "").includes("cp-ob-cta-btn"));
      act(() => next1.props.onClick());
      assert.match(collectText(tree.toJSON()), /目标岗位|Target role/);

      assert.equal(steps()[1].props["aria-current"], "step");
      assert.equal(steps()[0].props.disabled, false);
      assert.ok(steps().slice(1).every(b => b.props.disabled));

      // Save Step 2 -> Step 3
      const next2 = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.className || "").includes("cp-ob-cta-btn"));
      await act(async () => {
        await next2.props.onClick();
      });
      assert.ok(actions.includes("save_profile"), "Step 2 must persist profile via PATCH /onboarding/state");

      // Step 3 shows green-light model status -> advance to Step 4 Starter Pack
      const step3Text = collectText(tree.toJSON());
      assert.match(step3Text, /deepseek-chat/);
      assert.match(step3Text, /服务端默认模型|Server default|本机/);

      const next3 = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.className || "").includes("cp-ob-cta-btn"));
      await act(async () => {
        next3.props.onClick();
      });
      await flush();
      assert.ok(actions.includes("generate_starter_pack"), "Step 4 must trigger live starter pack generation");
      assert.match(collectText(tree.toJSON()), /Sample starter question 1/);

      // Advance Step 4 -> Step 5 (optional device connect)
      const next4 = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.className || "").includes("cp-ob-cta-btn"));
      await act(async () => {
        await next4.props.onClick();
      });
      await flush();

      // Complete wizard on Step 5
      const finishBtn = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.className || "").includes("cp-ob-cta-btn"));
      await act(async () => {
        await finishBtn.props.onClick();
      });
      assert.ok(actions.includes("complete_wizard"), "Finish must report complete_wizard");
      act(() => tree.unmount());
    },
  );
});

test("a skipped setup can recover on Back without regenerating an existing starter pack", async () => {
  let generations = 0;
  await withMockBrowser(async (url, init = {}) => {
    if (String(url).endsWith("/onboarding/state")) {
      return Response.json({
        workspace: { id: 31, slug: "new-learner" },
        onboarding: { should_show_wizard: true, focus_domains: [] },
        llm: { configured: false },
      });
    }
    if (String(url).endsWith("/onboarding/starter-pack/generate") && init.method === "POST") {
      generations++;
      return Response.json({ status: "ready", cached: true, generated_count: 1, items: [
        { id: 7, title: "Existing question", format: "open", difficulty: 2 },
      ] });
    }
    return Response.json({});
  }, async () => {
    let tree;
    act(() => {
      tree = create(h(MemoryRouter, { initialEntries: ["/onboarding"] },
        h(OnboardingProvider, null, h(OnboardingWizard))));
    });
    const next = () => tree.root.findByProps({ className: "cp-ob-cta-btn" });
    const back = () => tree.root.findAllByProps({ className: "cp-ob-step-pill is-done" })[2];
    const press = async (button) => {
      await act(async () => { await button.props.onClick(); });
      await flush();
    };
    try {
      await flush();
      await press(next());
      await press(next());
      await press(tree.root.findAllByType("button").find(button =>
        /跳过模型设置|Skip model setup/.test(button.children.join(""))));
      assert.equal(generations, 0);
      assert.doesNotMatch(collectText(tree.toJSON()), /准备生成|Preparing starter|空题库|bank stays clean/i);
      await press(back());
      await act(async () => tree.root.findByType(LocalModelSetupPanel).props.onModelReady(true));
      await press(next());
      assert.equal(generations, 1);
      assert.match(collectText(tree.toJSON()), /Existing question/);
      assert.match(collectText(tree.toJSON()), /题库已有|already in your bank/i);
      await press(back());
      await press(next());
      assert.equal(generations, 1);
    } finally {
      act(() => tree.unmount());
    }
  });
});

test("tour skip waits for durable progress, deduplicates taps, and allows retry after failure", async () => {
  const actions = [];
  let finish;
  const receipt = new Promise(resolve => { finish = resolve; });
  const onboarding = { should_show_wizard: false, should_show_tour: true };
  await withMockBrowser(async (_url, init = {}) => {
    if (init.method !== "PATCH") return Response.json({ onboarding });
    actions.push(JSON.parse(init.body).action);
    if (actions.length === 1) return receipt;
    return Response.json({ onboarding: { ...onboarding, should_show_tour: false } });
  }, async ({ mockWindow }) => {
    let tree;
    act(() => {
      tree = create(h(MemoryRouter, { initialEntries: ["/chat"] }, h(OnboardingProvider, null, h(SpotlightTour))));
    });
    await flush();
    const skip = () => tree.root.findByProps({ className: "cp-auth-link-btn" });
    act(() => {
      const save = skip().props.onClick;
      save();
      save();
      mockWindow.dispatchWindowEvent("keydown", { key: "Escape", preventDefault() {} });
    });
    await flush();
    assert.deepEqual(actions, ["skip_tour"]);
    assert.equal(skip().props.disabled, true);
    assert.equal(tree.root.findByProps({ role: "dialog" }).props["aria-busy"], true);
    finish(Response.json({ detail: "test" }, { status: 409 }));
    await flush();
    assert.match(collectText(tree.toJSON()), /未能保存|未保存/);
    assert.equal(skip().props.disabled, false);
    await act(async () => { skip().props.onClick(); });
    await flush();
    assert.deepEqual(actions, ["skip_tour", "skip_tour"]);
    assert.equal(tree.root.findAllByProps({ role: "dialog" }).length, 0);
    act(() => tree.unmount());
  });
});

test("SpotlightTour advances through all 5 stops via keyboard and finishes cleanly", async () => {
  const progressActions = [];
  const tourState = {
    workspace: { slug: "personal", name: "Personal", target_role: "AI Engineer", target_level: "P6", focus_domains: [] },
    onboarding: {
      version: 1,
      wizard_completed_at: "2026-12-02T00:00:00Z",
      wizard_skipped_at: null,
      tour_completed_at: null,
      tour_skipped_at: null,
      checklist_dismissed: false,
      focus_domains: [],
      should_show_wizard: false,
      should_show_tour: true,
      show_checklist: true,
    },
    llm: {
      ready: true,
      source: "global_owner",
      model: "deepseek-chat",
      provider: "deepseek",
      has_workspace_key: false,
      shared_available: true,
      shared_remaining_calls: null,
      shared_daily_limit: 20,
    },
    checklist: {
      role_configured: true,
      model_ready: true,
      first_practice_done: false,
      material_or_competency_checked: false,
      completed_count: 2,
      total_count: 4,
    },
  };

  await withMockBrowser(
    async (url, init = {}) => {
      const path = String(url);
      if (path.endsWith("/onboarding/state") && (init.method || "GET") === "GET") {
        return Response.json(tourState);
      }
      if (path.endsWith("/onboarding/state") && init.method === "PATCH") {
        const body = JSON.parse(init.body);
        progressActions.push(body.action);
        return Response.json({
          ...tourState,
          onboarding: {
            ...tourState.onboarding,
            tour_completed_at: "2026-12-02T00:01:00Z",
            should_show_tour: false,
          },
        });
      }
      return Response.json({});
    },
    async ({ mockWindow }) => {
      let tree;
      act(() => {
        tree = create(
          h(MemoryRouter, { initialEntries: ["/chat"] },
            h(OnboardingProvider, null, h(SpotlightTour)),
          ),
        );
      });
      await flush();

      assert.match(collectText(tree.toJSON()), /1 \/ 5/);

      for (let step = 2; step <= 5; step++) {
        act(() => mockWindow.dispatchWindowEvent("keydown", { key: "ArrowRight", preventDefault() {} }));
        assert.match(collectText(tree.toJSON()), new RegExp(`${step} / 5`));
      }

      // ArrowRight on step 5 completes tour
      await act(async () => {
        mockWindow.dispatchWindowEvent("keydown", { key: "ArrowRight", preventDefault() {} });
        await Promise.resolve();
      });
      await flush();
      assert.deepEqual(progressActions, ["complete_tour"]);
      act(() => tree.unmount());
    },
  );
});

test("GettingStartedChecklist renders progress and dismisses", async () => {
  const actions = [];
  const state = {
    workspace: { slug: "personal", name: "Personal", target_role: "AI Engineer", target_level: "senior_3_5", focus_domains: [] },
    onboarding: {
      version: 1,
      wizard_completed_at: "2026-12-02T00:00:00Z",
      wizard_skipped_at: null,
      tour_completed_at: "2026-12-02T00:01:00Z",
      tour_skipped_at: null,
      checklist_dismissed: false,
      focus_domains: [],
      should_show_wizard: false,
      should_show_tour: false,
      show_checklist: true,
    },
    llm: {
      ready: true,
      source: "global_owner",
      model: "deepseek-chat",
      provider: "deepseek",
      has_workspace_key: false,
      shared_available: true,
      shared_remaining_calls: null,
      shared_daily_limit: 20,
    },
    checklist: {
      role_configured: true,
      model_ready: false,
      first_practice_done: true,
      material_or_competency_checked: false,
      completed_count: 2,
      total_count: 4,
    },
  };

  await withMockBrowser(
    async (url, init = {}) => {
      const path = String(url);
      if (path.endsWith("/onboarding/state") && (init.method || "GET") === "GET") {
        return Response.json(state);
      }
      if (path.endsWith("/onboarding/state") && init.method === "PATCH") {
        const body = JSON.parse(init.body);
        actions.push(body.action);
        return Response.json({
          ...state,
          onboarding: { ...state.onboarding, checklist_dismissed: true, show_checklist: false },
        });
      }
      return Response.json({});
    },
    async () => {
      let tree;
      act(() => {
        tree = create(
          h(MemoryRouter, { initialEntries: ["/chat"] },
            h(OnboardingProvider, null,
              h("div", null,
                h(GettingStartedChecklist),
              ),
            ),
          ),
        );
      });
      await flush();

      const text = collectText(tree.toJSON());
      assert.match(text, /2 \/ 4/);
      assert.match(text, /设定目标岗位 · 社招 3-5 年/);
      assert.match(text, /配置 AI 模型/);
      assert.doesNotMatch(text, /senior_3_5|AI 模型已就绪/);

      const dismissBtn = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.className || "").includes("cp-checklist-dismiss"));
      await act(async () => {
        await dismissBtn.props.onClick();
      });
      assert.deepEqual(actions, ["dismiss_checklist"]);
      act(() => tree.unmount());
    },
  );
});

test("AccountForm defaults rememberMe to false, blocks empty login client-side, and delays error styling until blur/submit", async () => {
  let fetchCalls = 0;
  await withMockBrowser(
    async () => {
      fetchCalls += 1;
      return Response.json({});
    },
    async () => {
      let tree;
      act(() => {
        tree = create(
          h(AccountForm, {
            providers: {
              registration_enabled: true,
              has_any_account: true,
              oauth: [],
              password_rules: { min_length: 8, max_length: 128, require_mixed_classes: false },
            },
            onAuthenticated() {},
            onOpenReset() {},
            onOpenPat() {},
            onOpenWeChatQr() {},
          }),
        );
      });

      // Default remember-me must be unchecked for privacy on shared machines (#22)
      const rememberCheckbox = tree.root.findByProps({ role: "checkbox" });
      assert.equal(rememberCheckbox.props["aria-checked"], false);

      // Confirm-password input must not mount in login mode (keeps login form strictly 2 inputs)
      assert.equal(tree.root.findAllByProps({ id: "cp-auth-confirm" }).length, 0);

      // Eye toggle exposes aria-pressed (#18)
      const eyeBtn = tree.root.findByProps({ className: "cp-auth-eye-btn" });
      assert.equal(eyeBtn.props["aria-pressed"], false);
      act(() => eyeBtn.props.onClick());
      assert.equal(tree.root.findByProps({ className: "cp-auth-eye-btn" }).props["aria-pressed"], true);

      // Empty login submission is intercepted client-side without firing fetch (#17)
      await act(async () => {
        await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });
      assert.equal(fetchCalls, 0);
      assert.ok(tree.root.findByProps({ role: "alert" }), "Empty submit should show inline alert");

      // Switch to register mode
      const registerTab = tree.root
        .findAllByType("button")
        .find((b) => b.props.role === "tab" && b.props["aria-selected"] === false);
      act(() => registerTab.props.onClick());

      // Typing short username before blur must not show error hint yet
      const userInput = tree.root.findByProps({ id: "cp-auth-username" });
      act(() => userInput.props.onChange({ target: { value: "ab" } }));
      assert.equal(
        tree.root.findAll((n) => String(n.props?.className || "").includes("is-error")).length,
        0,
        "Short username should not show red error while typing before blur",
      );
      act(() => userInput.props.onBlur());
      assert.equal(
        tree.root.findAll((n) => String(n.props?.className || "").includes("is-error")).length,
        1,
        "Short username should show error after blur",
      );

      // Advance Step 1 -> Step 2 once username is valid
      act(() => userInput.props.onChange({ target: { value: "lueyu" } }));
      await act(async () => {
        await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });
      assert.ok(tree.root.findByProps({ "data-testid": "cp-register-step-2" }), "Valid step 1 should advance to step 2");

      // Typing short password before blur uses neutral .is-pending instead of red .is-weak
      const pwInput = tree.root.findByProps({ id: "cp-auth-password" });
      act(() => pwInput.props.onChange({ target: { value: "abc" } }));
      assert.equal(
        tree.root.findAll((n) => String(n.props?.className || "").includes("cp-auth-strength-seg is-weak")).length,
        0,
        "Short password should stay neutral before blur",
      );
      assert.ok(
        tree.root.findAll((n) => String(n.props?.className || "").includes("is-pending")).length > 0,
        "Short password before blur should render .is-pending",
      );
      act(() => pwInput.props.onBlur());
      assert.ok(
        tree.root.findAll((n) => String(n.props?.className || "").includes("is-weak")).length > 0,
        "Short password after blur should switch to .is-weak",
      );

      // Confirm password mismatch shows on blur and clears once matched
      act(() => pwInput.props.onChange({ target: { value: "long-passphrase" } }));
      const confirmInput = tree.root.findByProps({ id: "cp-auth-confirm" });
      act(() => confirmInput.props.onChange({ target: { value: "mismatch" } }));
      act(() => confirmInput.props.onBlur());
      assert.match(collectText(tree.toJSON()), /不一致|do not match/);
      act(() => confirmInput.props.onChange({ target: { value: "long-passphrase" } }));
      assert.doesNotMatch(collectText(tree.toJSON()), /两次输入的密码不一致|Passwords do not match/);

      act(() => tree.unmount());
    },
  );
});

test("AccountForm 2-step registration validates step 1, preserves state across back/next, submits full payload, and bounces 409 username errors to step 1", async () => {
  const calls = [];
  let failConflict = true;
  await withMockBrowser(
    async (url, init) => {
      const body = JSON.parse(init.body);
      calls.push({ url, body });
      if (failConflict) {
        return new Response(JSON.stringify({ detail: "用户名已被占用", code: "USERNAME_EXISTS" }), {
          status: 409,
          headers: { "Content-Type": "application/json" },
        });
      }
      return Response.json({
        authenticated: true,
        auth_method: "password",
        is_owner: false,
        account_tier: body.account_tier,
        is_developer: body.account_tier === "developer",
        account: { id: 9, username: body.username, is_owner: false, account_tier: body.account_tier },
        workspace: { id: 9, slug: `u-${body.username}`, name: body.username, is_demo: false },
        identities: [],
        requires_onboarding: true,
        recovery_code: "ABCD1234EFGH5678IJKL9012MNOP3456",
      });
    },
    async () => {
      let authedResp = null;
      let tree;
      act(() => {
        tree = create(
          h(AccountForm, {
            initialMode: "register",
            providers: {
              registration_enabled: true,
              has_any_account: true,
              oauth: [],
              password_rules: { min_length: 8, max_length: 128, require_mixed_classes: false },
            },
            onAuthenticated(resp) {
              authedResp = resp;
            },
            onOpenReset() {},
            onOpenPat() {},
            onOpenWeChatQr() {},
          }),
        );
      });

      // Step 1 renders role + username without password/confirm inputs
      assert.ok(tree.root.findByProps({ "data-testid": "cp-register-step-1" }));
      assert.equal(tree.root.findAllByProps({ id: "cp-auth-password" }).length, 0);
      assert.equal(tree.root.findAllByProps({ id: "cp-auth-confirm" }).length, 0);

      // Select developer role without token -> blocks advancing to Step 2
      act(() => tree.root.findByProps({ "data-testid": "role-card-developer" }).props.onClick());
      act(() => tree.root.findByProps({ id: "cp-auth-username" }).props.onChange({ target: { value: "dev_alice" } }));
      await act(async () => {
        await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });
      assert.equal(tree.root.findAllByProps({ "data-testid": "cp-register-step-1" }).length, 1);
      assert.equal(calls.length, 0);

      // Fill developer token -> advances cleanly to Step 2
      act(() =>
        tree.root
          .findByProps({ id: "cp-auth-dev-token" })
          .props.onChange({ target: { value: "cp_dev_live_test_token_1234" } }),
      );
      await act(async () => {
        await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });
      assert.ok(tree.root.findByProps({ "data-testid": "cp-register-step-2" }));
      assert.match(collectText(tree.toJSON()), /dev_alice/);

      // Clicking Back preserves role, username, and developer token
      act(() => tree.root.findByProps({ "data-testid": "cp-register-prev-btn" }).props.onClick());
      assert.ok(tree.root.findByProps({ "data-testid": "cp-register-step-1" }));
      assert.equal(tree.root.findByProps({ id: "cp-auth-username" }).props.value, "dev_alice");
      assert.equal(tree.root.findByProps({ id: "cp-auth-dev-token" }).props.value, "cp_dev_live_test_token_1234");

      // Advance again to Step 2 and submit -> 409 USERNAME_EXISTS bounces back to Step 1 with alert
      await act(async () => {
        await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });
      act(() => {
        tree.root.findByProps({ id: "cp-auth-password" }).props.onChange({ target: { value: "safe-pass-2026" } });
        tree.root.findByProps({ id: "cp-auth-confirm" }).props.onChange({ target: { value: "safe-pass-2026" } });
      });
      await act(async () => {
        await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });
      assert.equal(calls.length, 1);
      assert.ok(tree.root.findByProps({ "data-testid": "cp-register-step-1" }), "409 username error should bounce to step 1");
      assert.match(collectText(tree.toJSON()), /用户名已被占用/);

      // Rename user, advance, and succeed
      failConflict = false;
      act(() => tree.root.findByProps({ id: "cp-auth-username" }).props.onChange({ target: { value: "dev_alice_2" } }));
      await act(async () => {
        await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });
      await act(async () => {
        await tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });
      assert.equal(calls.length, 2);
      assert.equal(calls[1].body.username, "dev_alice_2");
      assert.equal(calls[1].body.account_tier, "developer");
      assert.equal(calls[1].body.developer_token, "cp_dev_live_test_token_1234");
      assert.ok(authedResp?.authenticated);
      act(() => tree.unmount());
    },
  );
});

test("AccountForm locks tab switches and shows aria-busy spinner while request is in-flight", async () => {
  let resolveFetch;
  await withMockBrowser(
    () =>
      new Promise((resolve) => {
        resolveFetch = resolve;
      }),
    async () => {
      let tree;
      act(() => {
        tree = create(
          h(AccountForm, {
            providers: {
              registration_enabled: true,
              has_any_account: true,
              oauth: [],
              password_rules: { min_length: 8, max_length: 128, require_mixed_classes: false },
            },
            onAuthenticated() {},
            onOpenReset() {},
            onOpenPat() {},
            onOpenWeChatQr() {},
          }),
        );
      });

      act(() => {
        tree.root.findByProps({ id: "cp-auth-username" }).props.onChange({ target: { value: "lueyu" } });
        tree.root.findByProps({ id: "cp-auth-password" }).props.onChange({ target: { value: "valid-pass-123" } });
      });

      let submitPromise;
      act(() => {
        submitPromise = tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });

      const primaryBtn = tree.root.findByProps({ type: "submit" });
      assert.equal(primaryBtn.props.disabled, true);
      assert.equal(primaryBtn.props["aria-busy"], true);
      assert.ok(tree.root.findByProps({ className: "cp-auth-spinner" }), "Spinner must show while submitting");

      const tabs = tree.root.findAll((n) => n.type === "button" && n.props.role === "tab");
      assert.ok(tabs.every((tab) => tab.props.disabled === true), "Tabs must lock while submitting");

      await act(async () => {
        resolveFetch(
          new Response(JSON.stringify({ detail: "invalid credentials" }), {
            status: 401,
            headers: { "Content-Type": "application/json" },
          }),
        );
        await submitPromise;
      });
      act(() => tree.unmount());
    },
  );
});

test("DeveloperPatView omits workspace selector completely and PasswordResetView guards empty submit", async () => {
  let fetchCalls = 0;
  await withMockBrowser(
    async () => {
      fetchCalls += 1;
      return Response.json({});
    },
    async () => {
      let patTree;
      act(() => {
        patTree = create(h(DeveloperPatView, { onAuthenticated() {}, onBack() {} }));
      });
      const danglingLabels = patTree.root
        .findAllByType("label")
        .filter((l) => l.props.htmlFor === "cp-pat-ws");
      assert.equal(danglingLabels.length, 0, "Workspace slug input/label must not exist in single-space PAT login");
      assert.equal(patTree.root.findAllByProps({ id: "cp-pat-ws" }).length, 0);
      act(() => patTree.unmount());

      // PasswordResetView guards empty fields client-side
      let resetTree;
      act(() => {
        resetTree = create(h(PasswordResetView, { onRecovered() {}, onBack() {} }));
      });
      await act(async () => {
        await resetTree.root.findByType("form").props.onSubmit({ preventDefault() {} });
      });
      assert.equal(fetchCalls, 0);
      assert.ok(resetTree.root.findByProps({ role: "alert" }));
      act(() => resetTree.unmount());
    },
  );
});

test("RecoveryCeremony shows fallback message when clipboard fails and renders warning badge", async () => {
  await withMockBrowser(async () => Response.json({}), async () => {
    const prevNav = Object.getOwnPropertyDescriptor(globalThis, "navigator");
    Object.defineProperty(globalThis, "navigator", {
      value: {
        clipboard: {
          writeText: async () => {
            throw new Error("clipboard denied");
          },
        },
      },
      configurable: true,
      writable: true,
    });
    try {
      let tree;
      act(() => {
        tree = create(
          h(RecoveryCeremony, {
            username: "lueyu",
            recoveryCode: "ABCD1234EFGH5678IJKL9012MNOP3456",
            onContinue() {},
          }),
        );
      });
      assert.ok(tree.root.findByProps({ className: "cp-auth-warning-badge" }));
      const copyBtn = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.className || "").includes("cp-auth-secondary-btn"));
      assert.ok(copyBtn, "Copy button must exist");
      await act(async () => {
        await copyBtn.props.onClick();
      });
      assert.match(collectText(tree.toJSON()), /手动|下载|clipboard/i);
      act(() => tree.unmount());
    } finally {
      if (prevNav) Object.defineProperty(globalThis, "navigator", prevNav);
      else delete globalThis.navigator;
    }
  });
});

test("AuthStage enables EvidenceGauge legend, renders mobile tagline, and auth.css + index.html satisfy static a11y/FOUC/CLS invariants", async () => {
  await withMockBrowser(async () => Response.json({}), async () => {
    let tree;
    act(() => {
      tree = create(
        h(InterviewAppearance, null, h(AuthStage, null, h("div", { className: "cp-auth-card" }, "body"))),
      );
    });
    assert.ok(tree.root.findByProps({ className: "cp-gauge-legend" }), "AuthStage must enable EvidenceGauge legend");
    assert.ok(tree.root.findByProps({ className: "cp-auth-mobile-tagline" }), "AuthStage must render mobile tagline");
    const stageText = collectText(tree.toJSON());
    assert.equal(stageText.includes("全行业"), false, "AuthStage must not mention 全行业");
    assert.match(stageText, /真正懂你背景的/);
    assert.match(stageText, /个性化面试官/);
    assert.match(stageText, /真实作答诊断/);
    assert.match(stageText, /按失分项精学/);
    assert.match(stageText, /同域新题复测/);
    const icpLink = tree.root.findByProps({ className: "cp-auth-icp-link" });
    assert.equal(icpLink.props.href, "https://beian.miit.gov.cn/");
    assert.equal(collectText(icpLink.props.children), "沪ICP备2026066742号-1");
    const themeGroup = tree.root.findByProps({ className: "cp-auth-theme-pill" });
    assert.ok(themeGroup.findByProps({ className: "cp-auth-theme-thumb" }), "Theme pill must render sliding thumb");
    const themeBtns = themeGroup.findAllByType("button");
    assert.equal(themeBtns.length, 2);
    assert.ok(
      themeBtns.every((b) => typeof b.props["aria-label"] === "string" && b.props["aria-label"].length > 0),
      "Theme pill buttons must keep explicit aria-label when text hides on narrow mobile",
    );
    act(() => tree.unmount());
  });

  const authCss = await readFile(new URL("../src/interview/auth/auth.css", import.meta.url), "utf8");
  assert.equal(/transition:\s*all\b/i.test(authCss), false, "auth.css must not use transition: all");
  assert.match(authCss, /scrollbar-gutter:\s*stable;/);
  assert.match(authCss, /\.cp-auth-primary-btn:focus-visible/);
  assert.match(authCss, /\.cp-auth-alert-slot\s*\{/);
  assert.match(authCss, /\.cp-auth-collapse\s*\{[\s\S]*grid-template-rows:\s*0fr;/);
  assert.match(authCss, /\.cp-auth-seg-thumb\s*\{/);
  assert.match(authCss, /\.cp-auth-theme-thumb\s*\{/);
  assert.match(authCss, /@keyframes\s+cp-auth-icon-pop/);
  for (const rule of authCss.matchAll(/\.cp-auth-step-(?:stage|pane)\s*\{([^}]*)\}/g)) {
    assert.doesNotMatch(rule[1], /\bheight:\s*\d/, "form height must follow the visible inputs");
  }
  assert.match(authCss, /\.cp-auth-step-stage\s*\{\s*height:\s*auto;/);
  assert.match(authCss, /html:has\(\.cp-auth-root\)[\s\S]*overflow:\s*hidden;/);
  assert.equal(/\.cp-auth-form--account\s*\{[\s\S]*min-height:/m.test(authCss), false, "Login form must not force dead whitespace min-height");

  const indexHtml = await readFile(new URL("../index.html", import.meta.url), "utf8");
  assert.match(indexHtml, /cp-theme/);
  assert.match(indexHtml, /prefers-color-scheme:\s*dark/);
});


test("a cancelled session check does not clear another tab's login or start a second provider request", async () => {
  const { default: AuthGate } = await import("../src/interview/auth/AuthGate.tsx");
  const { beginCookieWorkspace, clearLocalSession } = await import("../src/api/localTransport.ts");
  const calls = [];
  await withMockBrowser(async (url) => {
    const path = new URL(String(url)).pathname;
    calls.push(path);
    if (path.endsWith("/auth/providers")) return Response.json({ session_cookie_present: true });
    throw new TypeError("Load request cancelled");
  }, async () => {
    let view;
    try {
      beginCookieWorkspace("mine", 56);
      await act(async () => {
        view = create(h(MemoryRouter, { initialEntries: ["/chat"] },
          h(AuthGate, null, h("p", null, "protected page"))));
      });
      await flush();
      assert.equal(calls.filter(p => p.endsWith("/auth/providers")).length, 1);
      assert.equal(calls.filter(p => p.endsWith("/auth/me")).length, 1);
      assert.equal(localStorage.getItem("ib-has-session-v3"), "1");
      assert.doesNotMatch(collectText(view.toJSON()), /protected page/);
      assert.match(collectText(view.toJSON()), /无法验证登录状态|Could not verify/);
    } finally {
      if (view) await act(async () => view.unmount());
      clearLocalSession();
    }
  });
});

test("an unverified stored access token must not mount protected pages", async () => {
  const { default: AuthGate } = await import("../src/interview/auth/AuthGate.tsx");
  const { beginLocalSession, clearLocalSession } = await import("../src/api/localTransport.ts");
  let mounted = false;
  const requests = [];
  function Protected() { mounted = true; return null; }
  await withMockBrowser(async (url) => {
    const path = new URL(String(url)).pathname;
    requests.push(path);
    return path.endsWith("/auth/me")
      ? Response.json({ detail: "expired" }, { status: 401 })
      : Response.json({ session_cookie_present: false });
  }, async () => {
    let view;
    try {
      beginLocalSession("mine", "expired-pat");
      await act(async () => {
        view = create(h(MemoryRouter, { initialEntries: ["/chat"] }, h(AuthGate, null, h(Protected))));
      });
      await flush();
      assert.equal(mounted, false);
      assert.equal(requests.filter(p => p.endsWith("/auth/providers")).length, 1);
      assert.equal(sessionStorage.getItem("cp-login-token"), null);
    } finally {
      if (view) await act(async () => view.unmount());
      clearLocalSession();
    }
  });
});

test("an incomplete session response cannot unlock the workspace", async () => {
  const { authApi } = await import("../src/api/auth.ts");
  for (const payload of [{}, { authenticated: false }, { authenticated: true, workspace: {} }]) {
    await withMockBrowser(async () => Response.json(payload), async () => {
      await assert.rejects(authApi.me(), /session response/i);
    });
  }
});

test("unauthenticated demo links require login before showing protected tabs", async () => {
  const { default: AuthGate } = await import("../src/interview/auth/AuthGate.tsx");
  const { clearLocalSession, localWorkspace } = await import("../src/api/localTransport.ts");
  const calls = [];
  let go;
  function Tabs() {
    go = useNavigate();
    return h("p", null, "demo-content");
  }
  await withMockBrowser(async (url) => {
    const path = new URL(String(url)).pathname;
    calls.push(path);
    if (path.endsWith("/auth/providers")) return Response.json({ session_cookie_present: false });
    if (path.endsWith("/auth/me")) return Response.json({
      authenticated: false, demo_readonly: true,
      workspace: { slug: "demo", is_demo: true, kind: "demo", name: "Demo" },
    });
    return Response.json({});
  }, async () => {
    let renderer;
    try {
      clearLocalSession();
      await act(async () => {
        renderer = create(h(MemoryRouter, { initialEntries: ["/chat?demo=1"] },
          h(AuthGate, null, h(Tabs))));
      });
      await flush();
      assert.doesNotMatch(collectText(renderer.toJSON()), /demo-content/, "Unauthenticated ?demo=1 must be gated by login (demo mode removed)");
      assert.notEqual(localWorkspace(), "demo");
      assert.match(collectText(renderer.toJSON()), /登录账号|欢迎回来/);
    } finally {
      if (renderer) await act(async () => renderer.unmount());
      clearLocalSession();
    }
  });
});

test("phone tour docks opposite its target on short landscape touch screens", async () => {
  const tour = await readFile(new URL("../src/interview/onboarding/SpotlightTour.tsx", import.meta.url), "utf8");
  const style = await readFile(new URL("../src/interview/onboarding/onboarding.css", import.meta.url), "utf8");
  assert.match(tour, /useIsMobile\(\)/);
  assert.match(tour, /data-dock=\{dockTop \? 'top' : 'bottom'\}/);
  assert.match(tour, /useDialogFocusTrap\(/);
  assert.match(style, /pointer: coarse\) and \(max-width: 1120px\) and \(max-height: 500px/);
  assert.match(style, /\.cp-tour-popover\[data-dock="top"\][^}]*bottom: auto/);
});

test("only the automatic competency visit survives a hard navigation", async () => {
  const { authApi } = await import("../src/api/auth.ts");
  const sent = [];
  await withMockBrowser(async (url, init) => {
    assert.ok(String(url).endsWith("/onboarding/state"));
    assert.equal(init.method, "PATCH");
    sent.push([JSON.parse(init.body).action, Boolean(init.keepalive)]);
    return Response.json({ checklist: { material_or_competency_checked: true } });
  }, async () => {
    await authApi.patchOnboarding({ action: "mark_competency_visited" });
    await authApi.patchOnboarding({ action: "save_profile", target_role: "Engineer" });
    await authApi.patchOnboarding({ action: "init_device_pair" });
    assert.deepEqual(sent, [["mark_competency_visited", true], ["save_profile", false], ["init_device_pair", false]]);
  });
});
