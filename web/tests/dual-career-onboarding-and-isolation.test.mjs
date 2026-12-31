import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { createElement as h } from "react";
import { createMemoryRouter, MemoryRouter, RouterProvider } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { AppStateProvider } from "../src/components/AppState.tsx";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import AccountForm from "../src/interview/auth/AccountForm.tsx";
import { AuthGate, WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import ChatWorkspace from "../src/interview/chat/ChatWorkspace.tsx";
import CommandPalette from "../src/interview/CommandPalette.tsx";
import { ExamConfiguration } from "../src/interview/exam/ExamConfiguration.tsx";
import { TimedExam } from "../src/interview/exam/TimedExam.tsx";
import InterviewSettings from "../src/interview/InterviewSettings.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import { MobileMoreSheet } from "../src/interview/layout/MobileMoreSheet.tsx";
import KnowledgeBaseWorkspace from "../src/interview/library/KnowledgeBaseWorkspace.tsx";
import Library from "../src/interview/library/Library.tsx";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";
import { OnboardingWizard } from "../src/interview/onboarding/OnboardingWizard.tsx";
import {
  AI_ENGINEERING_PACK_ID,
  CONSULTING_PACK_ID,
  resolvePackCapabilities,
} from "../src/interview/packCapabilities.ts";
import { PluginsAndEdgeCenter } from "../src/interview/settings/PluginsAndEdgeCenter.tsx";
import { TwinProfile } from "../src/interview/settings/TwinProfile.tsx";
import { AppQueryProvider, createAppQueryClient } from "../src/query/client.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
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

function setupEnv(t, pathname = "/", search = "") {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
    fetch: globalThis.fetch,
    EventSource: globalThis.EventSource,
    ResizeObserver: globalThis.ResizeObserver,
    IntersectionObserver: globalThis.IntersectionObserver,
  };
  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const activeIntervals = new Set();
  const activeTimeouts = new Set();
  const trackedSetInterval = (...args) => {
    const id = setInterval(...args);
    activeIntervals.add(id);
    return id;
  };
  const trackedClearInterval = (id) => {
    activeIntervals.delete(id);
    clearInterval(id);
  };
  const trackedSetTimeout = (...args) => {
    const id = setTimeout(...args);
    activeTimeouts.add(id);
    return id;
  };
  const trackedClearTimeout = (id) => {
    activeTimeouts.delete(id);
    clearTimeout(id);
  };
  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    innerWidth: 1440,
    innerHeight: 900,
    location: {
      origin: "http://localhost:5173",
      pathname,
      search,
      href: `http://localhost:5173${pathname}${search}`,
      assign() {},
    },
    navigator: { language: "zh-CN", languages: ["zh-CN"], clipboard: { writeText: async () => {} } },
    matchMedia: () => ({ matches: false, media: "", addEventListener() {}, removeEventListener() {} }),
    getComputedStyle: () => ({ lineHeight: "22px", paddingTop: "4px", paddingBottom: "4px", maxHeight: "200px" }),
    scrollTo() {},
    requestAnimationFrame: (cb) => trackedSetTimeout(cb, 0),
    cancelAnimationFrame: trackedClearTimeout,
    setTimeout: trackedSetTimeout,
    clearTimeout: trackedClearTimeout,
    setInterval: trackedSetInterval,
    clearInterval: trackedClearInterval,
  });
  const doc = {
    documentElement: { dataset: {}, style: { setProperty() {}, removeProperty() {} }, lang: "zh-CN" },
    body: { style: {}, dataset: {} },
    title: "",
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
    getElementById: () => null,
    createElement: () => ({
      setAttribute() {},
      click() {},
      style: {},
    }),
  };
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
  globalThis.IntersectionObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };

  t.after(() => {
    for (const id of activeIntervals) clearInterval(id);
    for (const id of activeTimeouts) clearTimeout(id);
    activeIntervals.clear();
    activeTimeouts.clear();
    for (const [k, v] of Object.entries(prev)) {
      if (v === undefined) delete globalThis[k];
      else globalThis[k] = v;
    }
  });
  return { win, localStorage };
}

async function flush(ticks = 8) {
  for (let i = 0; i < ticks; i++) {
    await Promise.resolve();
    await new Promise((r) => setTimeout(r, 0));
  }
}

function makeTrackPayload(packId, { locked = true, llmReady = true } = {}) {
  const isMc = packId === CONSULTING_PACK_ID;
  const uiCapabilities = isMc
    ? {
        code_ide: false,
        repo_scan: false,
        docker_sandbox: false,
        sandbox: false,
        case_exhibit: true,
        pptx_redaction: true,
        voice_asr: true,
        online_podcast: true,
      }
    : {
        code_ide: true,
        repo_scan: true,
        docker_sandbox: true,
        sandbox: true,
        case_exhibit: false,
        pptx_redaction: false,
        voice_asr: true,
        online_podcast: true,
      };
  const packBinding = {
    pack_id: packId,
    pack_name_zh: isMc ? "管理咨询" : "AI 工程",
    pack_name_en: isMc ? "Management Consulting" : "AI Engineering",
    locked,
    locked_at: locked ? "2026-12-19T12:00:00Z" : null,
    can_switch: !locked,
    recommended_action: locked ? "register_new_account" : null,
    message_zh: isMc
      ? "当前账号已绑定「管理咨询」方向；换方向建议新建账号。"
      : "当前账号已绑定「AI 工程」方向；换方向建议新建账号。",
    message_en: isMc
      ? "Account is bound to Management Consulting. Create a new account to switch tracks."
      : "Account is bound to AI Engineering. Create a new account to switch tracks.",
  };
  return {
    onboarding: {
      version: 5,
      total_steps: 3,
      wizard_completed_at: "2026-12-19T12:00:00Z",
      wizard_skipped_at: null,
      tour_completed_at: "2026-12-19T12:05:00Z",
      tour_skipped_at: null,
      checklist_dismissed: true,
      focus_domains: isMc ? ["MECE 盈利分析", "Market Sizing"] : ["Agent 状态机", "RAG 评测"],
      should_show_wizard: false,
      should_show_tour: false,
      show_checklist: false,
      account_registered: true,
      experience_imported: false,
      device_paired: false,
      pairing_code: null,
    },
    pack_binding: packBinding,
    ui_capabilities: uiCapabilities,
    workspace: {
      id: isMc ? 202 : 101,
      slug: isMc ? "u-mc" : "u-ai",
      name: isMc ? "咨询工作区" : "工程工作区",
      pack_id: packId,
      industry_key: isMc ? "management_consulting" : "tech_ai",
      default_practical_format: isMc ? "case_proposal" : "code",
      show_repo_connector: !isMc,
      target_role: isMc ? "战略咨询顾问 / 商业分析 BA" : "AI Agent 应用开发工程师",
      target_level: "senior_3_5",
      is_demo: false,
      has_existing_profile: true,
      pack_binding: packBinding,
      ui_capabilities: uiCapabilities,
    },
    llm: {
      configured: llmReady,
      ready: llmReady,
      source: llmReady ? "shared" : "none",
      provider: llmReady ? "deepseek" : null,
      model: llmReady ? "deepseek-chat" : null,
      presets: [],
    },
    checklist: {
      role_configured: true,
      model_ready: llmReady,
      first_practice_done: false,
      material_or_competency_checked: false,
      completed_count: 2,
      total_count: 4,
    },
  };
}

// ============================================================================
// 1. Declarative packCapabilities module & line budget
// ============================================================================

test("packCapabilities resolves backend capabilities 1:1, falls back cleanly by pack_id, and stays <= 160L", () => {
  const source = readFileSync(path.resolve("src/interview/packCapabilities.ts"), "utf8");
  const lines = source.split(/\r?\n/).length;
  assert.ok(lines <= 160, `packCapabilities.ts must stay <= 160 lines (got ${lines})`);

  const mcPayload = makeTrackPayload(CONSULTING_PACK_ID, { locked: true });
  const mc = resolvePackCapabilities({ onboarding: mcPayload });
  assert.equal(mc.packId, CONSULTING_PACK_ID);
  assert.equal(mc.isConsulting, true);
  assert.equal(mc.isAiEngineering, false);
  assert.equal(mc.canCodeIde, false);
  assert.equal(mc.canRepoScan, false);
  assert.equal(mc.canSandbox, false);
  assert.equal(mc.canCaseExhibit, true);
  assert.equal(mc.isPackLocked, true);
  assert.equal(mc.packBinding.recommended_action, "register_new_account");

  const aiPayload = makeTrackPayload(AI_ENGINEERING_PACK_ID, { locked: true });
  const ai = resolvePackCapabilities({ onboarding: aiPayload });
  assert.equal(ai.packId, AI_ENGINEERING_PACK_ID);
  assert.equal(ai.isAiEngineering, true);
  assert.equal(ai.isConsulting, false);
  assert.equal(ai.canCodeIde, true);
  assert.equal(ai.canRepoScan, true);
  assert.equal(ai.canSandbox, true);
  assert.equal(ai.canCaseExhibit, false);
  assert.equal(ai.isPackLocked, true);

  // Hydration fallback from workspace.industry_key alone before full ui_capabilities arrives
  const hydratedMc = resolvePackCapabilities({
    onboarding: { workspace: { industry_key: "management_consulting" } },
  });
  assert.equal(hydratedMc.isConsulting, true);
  assert.equal(hydratedMc.canRepoScan, false);
  assert.equal(hydratedMc.canCodeIde, false);
  assert.equal(hydratedMc.canCaseExhibit, true);
});

// ============================================================================
// 2. AccountForm & AuthGate ?pack= & ?switch_track=1 Registration Flow
// ============================================================================

test("AccountForm supports 2-pill track selector, reads ?pack=management-consulting, and posts pack_id to /auth/register", async (t) => {
  setupEnv(t, "/register", "?pack=management-consulting&switch_track=1");
  const registerBodies = [];
  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    if (raw.includes("/auth/register") && init.method === "POST") {
      registerBodies.push(JSON.parse(String(init.body || "{}")));
      return Response.json({
        authenticated: true,
        account: { id: 9, username: "mc_user", display_name: "MC User", workspace_slug: "u-mc-9" },
      });
    }
    return Response.json({});
  };

  let authed = false;
  let tree;
  await act(async () => {
    tree = create(
      h(AccountForm, {
        initialMode: "register",
        initialSearch: "?pack=management-consulting&switch_track=1",
        providers: {
          registration_enabled: true,
          has_any_account: true,
          require_account: true,
          demo_readonly: true,
          invite_code_enabled: false,
          invite_code_required: false,
          oauth: [],
          password_rules: { min_length: 8, max_length: 64, require_mixed_classes: true },
        },
        onAuthenticated: () => {
          authed = true;
        },
      }),
    );
    await flush();
  });

  assert.ok(tree.root.findByProps({ "data-testid": "cp-register-pack-selector" }));
  const mcPill = tree.root.findByProps({ "data-testid": "register-pack-management-consulting" });
  const aiPill = tree.root.findByProps({ "data-testid": "register-pack-ai-engineering" });
  assert.equal(mcPill.props["aria-checked"], true);
  assert.equal(aiPill.props["aria-checked"], false);

  // Step 1: fill username -> continue to Step 2 -> fill password & submit
  const usernameInput = tree.root.findByProps({ id: "cp-auth-username" });
  await act(async () => {
    usernameInput.props.onChange({ target: { value: "mc_user" } });
  });
  await act(async () => {
    tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });
  const passwordInput = tree.root.findByProps({ id: "cp-auth-password" });
  const confirmInput = tree.root.findByProps({ id: "cp-auth-confirm" });
  await act(async () => {
    passwordInput.props.onChange({ target: { value: "StrongPass9!" } });
    confirmInput.props.onChange({ target: { value: "StrongPass9!" } });
  });
  await act(async () => {
    tree.root.findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });

  assert.equal(registerBodies.length, 1);
  assert.equal(registerBodies[0].pack_id, CONSULTING_PACK_ID);
  assert.equal(authed, true);
  await act(async () => tree.unmount());
});

test("AuthGate renders registration form for logged-in user navigating to /register?switch_track=1", async (t) => {
  setupEnv(t, "/register", "?switch_track=1");
  globalThis.fetch = async (url) => {
    const raw = String(url);
    if (raw.includes("/auth/providers")) {
      return Response.json({
        registration_enabled: true,
        has_any_account: true,
        require_account: true,
        demo_readonly: true,
        invite_code_enabled: false,
        invite_code_required: false,
        oauth: [],
        session_cookie_present: true,
      });
    }
    if (raw.includes("/auth/me")) {
      return Response.json({
        authenticated: true,
        auth_method: "password",
        account: { id: 1, username: "alice", display_name: "Alice", workspace_slug: "u-alice" },
      });
    }
    return Response.json({});
  };

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/register?switch_track=1"] },
        h(AuthGate, null, h("div", { "data-testid": "protected-app" }, "APP")),
      ),
    );
    await flush();
  });

  assert.ok(view.root.findByProps({ "data-testid": "cp-register-pack-selector" }));
  assert.equal(view.root.findAllByProps({ "data-testid": "protected-app" }).length, 0);
  await act(async () => view.unmount());
});

// ============================================================================
// 3. Onboarding 409 PACK_BINDING_LOCKED guard
// ============================================================================

test("OnboardingWizard surfaces friendly 409 PACK_BINDING_LOCKED guidance instead of raw error", async (t) => {
  setupEnv(t, "/onboarding");
  const unlockedPayload = makeTrackPayload(AI_ENGINEERING_PACK_ID, { locked: false });
  unlockedPayload.onboarding.should_show_wizard = true;
  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    if (raw.includes("/onboarding/state") && (init.method || "GET") === "GET") {
      return Response.json(unlockedPayload);
    }
    if (raw.includes("/onboarding/state") && init.method === "PATCH") {
      return new Response(
        JSON.stringify({
          detail: {
            code: "PACK_BINDING_LOCKED",
            message: "该账号已锁定求职方向，无法原地切换；请新建账号。",
          },
        }),
        { status: 409, headers: { "Content-Type": "application/json" } },
      );
    }
    return Response.json({});
  };

  let view;
  await act(async () => {
    view = create(
      h(MemoryRouter, { initialEntries: ["/onboarding"] }, h(OnboardingProvider, null, h(OnboardingWizard))),
    );
    await flush();
  });

  await act(async () => {
    await view.root.findByProps({ className: "cp-ob-cta-btn" }).props.onClick();
    await flush();
  });

  const alert = view.root.findByProps({ "data-testid": "cp-ob-lock-conflict" });
  assert.match(collectText(alert), /锁定|新建账号/);
  await act(async () => view.unmount());
});

// ============================================================================
// 4. Consulting Dual-Track Isolation (Settings, Plugins, MobileMore, CommandPalette, Chat, Exam, Twin, Library)
// ============================================================================

test("InterviewSettings hides devices tab & /plugins for consulting, handles ?tab=devices gracefully with 0 /devices fetches, and renders career binding card on both tracks", async (t) => {
  for (const packId of [CONSULTING_PACK_ID, AI_ENGINEERING_PACK_ID]) {
    setupEnv(t, "/settings", packId === CONSULTING_PACK_ID ? "?tab=devices" : "?tab=account");
    const fetchedUrls = [];
    const payload = makeTrackPayload(packId, { locked: true });
    globalThis.fetch = async (url) => {
      const raw = String(url);
      fetchedUrls.push(raw);
      if (raw.includes("/onboarding/state")) return Response.json(payload);
      if (raw.includes("/settings/overview")) {
        return Response.json({
          account: { display_name: "Tester", username: "tester" },
          pack_binding: payload.pack_binding,
          ui_capabilities: payload.ui_capabilities,
          workspace: payload.workspace,
          counts: {},
        });
      }
      if (raw.includes("/settings/llm/providers") || raw.includes("/settings/llm")) {
        return Response.json({ configured: true, providers: [], presets: [], routing: {} });
      }
      if (raw.includes("/settings/storage")) return Response.json({ used_bytes: 0, quota_bytes: 1000000 });
      if (raw.includes("/auth/me")) return Response.json({ authenticated: true, account: { id: 1, username: "tester" } });
      return Response.json({});
    };

    const client = createAppQueryClient();
    const initialUrl = packId === CONSULTING_PACK_ID ? "/settings?tab=devices" : "/settings?tab=account";
    let view;
    await act(async () => {
      view = create(
        h(
          AppQueryProvider,
          { client },
          h(
            WorkspaceSessionProviderForTest,
            { activeWorkspace: payload.workspace.slug },
            h(
              AppStateProvider,
              null,
              h(
                InterviewAppearance,
                null,
                h(
                  MemoryRouter,
                  { initialEntries: [initialUrl] },
                  h(OnboardingProvider, null, h(InterviewSettings)),
                ),
              ),
            ),
          ),
        ),
      );
      await flush();
    });

    if (packId === CONSULTING_PACK_ID) {
      assert.equal(view.root.findAllByProps({ "data-testid": "settings-tab-devices" }).length, 0);
      assert.equal(view.root.findAllByProps({ "data-testid": "settings-plugins-link" }).length, 0);
      assert.ok(view.root.findByProps({ "data-testid": "settings-devices-disabled-notice" }));
      assert.equal(fetchedUrls.some((u) => u.includes("/devices")), false, "Consulting must never fire /devices requests");
      assert.match(collectText(view.root.findByProps({ "data-testid": "settings-career-binding-pill" })), /管理咨询/);
      assert.equal(
        view.root.findByProps({ "data-testid": "settings-header-switch-account-link" }).props.to,
        "/register?switch_track=1&pack=ai-engineering",
      );
      // Switch to account tab to verify full career-binding SettingsCard
      await act(async () => {
        view.root.findByProps({ "data-testid": "settings-tab-account" }).props.onClick();
        await flush();
      });
      assert.ok(view.root.findByProps({ "data-testid": "settings-career-binding-card" }));
      assert.equal(view.root.findAllByProps({ "data-testid": "settings-pack-switcher" }).length, 0);
      assert.equal(
        view.root.findByProps({ "data-testid": "settings-switch-track-btn" }).props.to,
        "/register?switch_track=1&pack=ai-engineering",
      );
      assert.equal(fetchedUrls.some((u) => u.includes("/packs")), false, "Locked account Settings should not fetch /packs");
    } else {
      assert.ok(view.root.findByProps({ "data-testid": "settings-tab-devices" }));
      assert.ok(view.root.findByProps({ "data-testid": "settings-plugins-link" }));
      assert.ok(view.root.findByProps({ "data-testid": "settings-career-binding-card" }));
      assert.equal(view.root.findAllByProps({ "data-testid": "settings-pack-switcher" }).length, 0);
      assert.equal(fetchedUrls.some((u) => u.includes("/packs")), false, "Direct /settings?tab=account locked load must not fetch /packs");
      assert.match(collectText(view.root.findByProps({ "data-testid": "settings-career-binding-badge" })), /AI 工程/);
      assert.equal(
        view.root.findByProps({ "data-testid": "settings-switch-track-btn" }).props.to,
        "/register?switch_track=1&pack=management-consulting",
      );
    }

    await act(async () => view.unmount());
    client.clear();
  }
});

test("CareerTrackCard delays unlocked switcher and /packs fetch until pack capabilities hydrate on cold /settings?tab=account load", async (t) => {
  setupEnv(t, "/settings", "?tab=account");
  const fetchedUrls = [];
  const lockedPayload = makeTrackPayload(AI_ENGINEERING_PACK_ID, { locked: true });
  let resolveHydration;
  const pendingHydration = new Promise((resolve) => {
    resolveHydration = resolve;
  });

  globalThis.fetch = async (url) => {
    const raw = String(url);
    fetchedUrls.push(raw);
    if (raw.includes("/onboarding/state")) {
      await pendingHydration;
      return Response.json(lockedPayload);
    }
    if (raw.includes("/settings/overview")) {
      await pendingHydration;
      return Response.json({
        account: { display_name: "Locked", username: "locked" },
        pack_binding: lockedPayload.pack_binding,
        ui_capabilities: lockedPayload.ui_capabilities,
        workspace: lockedPayload.workspace,
        counts: {},
      });
    }
    if (raw.includes("/settings/storage")) return Response.json({ used_bytes: 0, quota_bytes: 1000000 });
    if (raw.includes("/auth/me")) return Response.json({ authenticated: true, account: { id: 1, username: "locked" } });
    return Response.json({});
  };

  const client = createAppQueryClient();
  let view;
  await act(async () => {
    view = create(
      h(
        AppQueryProvider,
        { client },
        h(
          WorkspaceSessionProviderForTest,
          { activeWorkspace: lockedPayload.workspace.slug },
          h(
            AppStateProvider,
            null,
            h(
              InterviewAppearance,
              null,
              h(
                MemoryRouter,
                { initialEntries: ["/settings?tab=account"] },
                h(OnboardingProvider, null, h(InterviewSettings)),
              ),
            ),
          ),
        ),
      ),
    );
    await flush();
  });

  assert.equal(view.root.findAllByProps({ "data-testid": "settings-pack-switcher" }).length, 0, "Pre-hydration must not flash unlocked pack switcher");
  assert.equal(fetchedUrls.some((u) => u.includes("/packs")), false, "Pre-hydration must not fetch /packs");

  await act(async () => {
    resolveHydration();
    await flush();
  });

  assert.equal(view.root.findAllByProps({ "data-testid": "settings-pack-switcher" }).length, 0, "Post-hydration locked account must hide switcher");
  assert.equal(fetchedUrls.some((u) => u.includes("/packs")), false, "Locked account must never fetch /packs");
  await act(async () => view.unmount());
  client.clear();
});

test("InterviewSettings converges unlocked career-track switching into Account tab with PATCH sync and honest error recovery", async (t) => {
  setupEnv(t, "/settings", "?tab=account");
  let currentPackId = AI_ENGINEERING_PACK_ID;
  let failNextPatch = false;
  const patchBodies = [];
  const packChangedEvents = [];
  const onPackChanged = (ev) => packChangedEvents.push(ev.detail?.packId);
  window.addEventListener("interview-pack-changed", onPackChanged);
  t.after(() => window.removeEventListener("interview-pack-changed", onPackChanged));

  globalThis.fetch = async (url, init) => {
    const raw = String(url);
    const method = (init?.method || "GET").toUpperCase();
    if (raw.includes("/packs")) {
      return Response.json({
        active_pack_id: currentPackId,
        packs: [
          {
            id: AI_ENGINEERING_PACK_ID,
            name: "AI Engineering",
            zh_name: "互联网技术 / AI 工程",
            en_name: "Tech & AI Engineering",
            industry_key: "ai_engineering",
            ui_capabilities: makeTrackPayload(AI_ENGINEERING_PACK_ID, { locked: false }).ui_capabilities,
            tracks: [{ id: "ai-agent", name: "AI Agent", zh_name: "AI Agent 工程师", focus_directions: ["Agent", "RAG"] }],
          },
          {
            id: CONSULTING_PACK_ID,
            name: "Management Consulting",
            zh_name: "管理咨询",
            en_name: "Management Consulting",
            industry_key: "management_consulting",
            ui_capabilities: makeTrackPayload(CONSULTING_PACK_ID, { locked: false }).ui_capabilities,
            tracks: [{ id: "mbb-case", name: "Case", zh_name: "MBB 咨询顾问", focus_directions: ["Profitability", "Market Sizing"] }],
          },
        ],
      });
    }
    if (raw.includes("/onboarding/state") && method === "PATCH") {
      const body = JSON.parse(String(init?.body || "{}"));
      patchBodies.push(body);
      if (failNextPatch) {
        return new Response(
          JSON.stringify({ detail: { code: "PACK_BINDING_LOCKED", message: "当前账号已锁定求职方向" } }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        );
      }
      currentPackId = body.pack_id || currentPackId;
      return Response.json(makeTrackPayload(currentPackId, { locked: false }));
    }
    const payload = makeTrackPayload(currentPackId, { locked: false });
    if (raw.includes("/onboarding/state")) return Response.json(payload);
    if (raw.includes("/settings/overview")) {
      return Response.json({
        account: { display_name: "Starter", username: "starter" },
        pack_binding: payload.pack_binding,
        ui_capabilities: payload.ui_capabilities,
        workspace: payload.workspace,
        counts: {},
      });
    }
    if (raw.includes("/settings/storage")) return Response.json({ used_bytes: 0, quota_bytes: 1000000 });
    if (raw.includes("/auth/me")) return Response.json({ authenticated: true, account: { id: 1, username: "starter" } });
    return Response.json({});
  };

  const client = createAppQueryClient();
  let view;
  await act(async () => {
    view = create(
      h(
        AppQueryProvider,
        { client },
        h(
          WorkspaceSessionProviderForTest,
          { activeWorkspace: "u-starter" },
          h(
            AppStateProvider,
            null,
            h(
              InterviewAppearance,
              null,
              h(
                MemoryRouter,
                { initialEntries: ["/settings?tab=account"] },
                h(OnboardingProvider, null, h(InterviewSettings)),
              ),
            ),
          ),
        ),
      ),
    );
    await flush();
  });

  assert.ok(view.root.findByProps({ "data-testid": "settings-pack-switcher" }));
  const aiOption = view.root.findByProps({ "data-testid": "settings-pack-option-ai-engineering" });
  const mcOption = view.root.findByProps({ "data-testid": "settings-pack-option-management-consulting" });
  assert.equal(aiOption.props["aria-checked"], true);
  assert.equal(mcOption.props["aria-checked"], false);

  // Switch track in-place to management consulting
  await act(async () => {
    mcOption.props.onClick();
    await flush();
  });

  assert.equal(patchBodies.length, 1);
  assert.equal(patchBodies[0].action, "save_profile");
  assert.equal(patchBodies[0].pack_id, CONSULTING_PACK_ID);
  assert.equal(patchBodies[0].industry_key, "management_consulting");
  assert.deepEqual(packChangedEvents, [CONSULTING_PACK_ID]);
  assert.equal(
    view.root.findByProps({ "data-testid": "settings-pack-option-management-consulting" }).props["aria-checked"],
    true,
  );

  // Verify failed switch surfaces honest error notice instead of silently swallowing
  failNextPatch = true;
  await act(async () => {
    view.root.findByProps({ "data-testid": "settings-pack-option-ai-engineering" }).props.onClick();
    await flush();
  });
  assert.match(collectText(view.root.findByProps({ "data-testid": "settings-career-binding-card" })), /锁定|409|PACK_BINDING_LOCKED/);

  await act(async () => view.unmount());
  client.clear();
});

test("PluginsAndEdgeCenter shows clean consulting guard and fires zero /devices fetches when !canRepoScan", async (t) => {
  setupEnv(t, "/plugins");
  const fetched = [];
  const mcPayload = makeTrackPayload(CONSULTING_PACK_ID, { locked: true });
  globalThis.fetch = async (url) => {
    fetched.push(String(url));
    if (String(url).includes("/onboarding/state")) return Response.json(mcPayload);
    return Response.json({});
  };

  let view;
  await act(async () => {
    view = create(
      h(
        WorkspaceSessionProviderForTest,
        { activeWorkspace: "u-mc" },
        h(
          MemoryRouter,
          { initialEntries: ["/plugins"] },
          h(OnboardingProvider, null, h(PluginsAndEdgeCenter)),
        ),
      ),
    );
    await flush();
  });

  assert.ok(view.root.findByProps({ "data-testid": "plugins-consulting-unavailable" }));
  assert.equal(fetched.some((u) => u.includes("/devices")), false);
  await act(async () => view.unmount());
});

test("MobileMoreSheet and CommandPalette isolate consulting from devices/plugins/CLI and surface Case/PEI actions", async (t) => {
  setupEnv(t, "/chat");
  const mcPayload = makeTrackPayload(CONSULTING_PACK_ID, { locked: true });
  globalThis.fetch = async (url) => {
    if (String(url).includes("/onboarding/state")) return Response.json(mcPayload);
    return Response.json({ items: [] });
  };

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/chat"] },
        h(
          OnboardingProvider,
          null,
          h(MobileMoreSheet, {
            open: true,
            onClose() {},
            onOpenSearch() {},
            onNavigate() {},
            onOpenFeedback() {},
            displayName: "MC User",
            isOwner: false,
            canRepoScan: false,
            dark: false,
            english: false,
            setPreference() {},
            label: (zh) => zh,
          }),
          h(CommandPalette, {
            open: true,
            onClose() {},
            onOpenMemory() {},
            onToggleTheme() {},
          }),
        ),
      ),
    );
    await flush();
  });

  const text = collectText(view.toJSON());
  assert.equal(view.root.findAllByProps({ "data-testid": "mobile-more-edge" }).length, 0);
  assert.doesNotMatch(text, /桌面同步|连接电脑|本地设备与命令行|插件与边缘/);
  assert.match(text, /Case 案例演练/);
  assert.match(text, /PEI 行为面/);
  assert.match(text, /资料库与案例库/);
  await act(async () => view.unmount());
});

test("ChatWorkspace renders consulting-native empty hero and placeholder without retired starter pills or coding jargon", async (t) => {
  setupEnv(t, "/chat");
  const mcPayload = makeTrackPayload(CONSULTING_PACK_ID, { locked: true });
  globalThis.fetch = async (url) => {
    const raw = String(url);
    if (raw.includes("/onboarding/state")) return Response.json(mcPayload);
    if (raw.includes("/knowledge/summary")) {
      return Response.json({ counts_by_kind: { uploaded_file: 0, library_note: 0, library_question: 0, library_interview_set: 0, project_dossier: 0, jd_source: 0 }, total_ready: 0 });
    }
    if (raw.includes("/study/sessions")) return Response.json({ items: [] });
    if (raw.includes("/study/skills")) return Response.json({ items: [] });
    if (raw.includes("/projects")) return Response.json({ items: [] });
    return Response.json({});
  };

  let view;
  await act(async () => {
    view = create(
      h(
        WorkspaceSessionProviderForTest,
        { activeWorkspace: "u-mc" },
        h(
          AppStateProvider,
          null,
          h(
            MemoryRouter,
            { initialEntries: ["/chat"] },
            h(OnboardingProvider, null, h(ChatWorkspace)),
          ),
        ),
      ),
    );
    await flush();
  });

  const text = collectText(view.toJSON());
  assert.match(text, /商业案例或 PEI 追问/);
  assert.equal(
    view.root.findAllByProps({ "data-testid": "consulting-starter-cards" }).length,
    0,
    "Blank consulting /chat must not render retired bottom quick-pill row",
  );
  assert.doesNotMatch(text, /MECE 盈利能力案例模拟|Market Sizing 市场规模估算|PEI 领导力深度追问|商业复盘与金字塔表达/);
  assert.doesNotMatch(text, /Python|RAG|Agent 状态机|代码仓库|挂载简历或代码/);

  const textarea = view.root.findByProps({ className: "ia-composer-input" });
  assert.doesNotMatch(String(textarea.props.placeholder || ""), /代码|Python|RAG|Agent/);
  await act(async () => view.unmount());
});

test("ExamConfiguration & TimedExam hide coding format, CodeEditor, and sandbox probe for consulting while preserving AI Engineering coding", async (t) => {
  setupEnv(t, "/exam");
  const mcPayload = makeTrackPayload(CONSULTING_PACK_ID, { locked: true });
  const fetched = [];
  globalThis.fetch = async (url) => {
    const raw = String(url);
    fetched.push(raw);
    if (raw.includes("/onboarding/state")) return Response.json(mcPayload);
    if (raw.includes("/exams/10")) {
      return Response.json({
        id: 10,
        status: "in_progress",
        duration_minutes: 30,
        started_at: "2026-12-19T12:00:00Z",
        questions: [
          {
            order_no: 1,
            short_code: "CASE-10",
            title: "某连锁咖啡品牌利润下滑诊断",
            qtype: "case_proposal",
            answer_format: "case_proposal",
            difficulty: 3,
            skill: "MECE 商业拆解",
          },
        ],
      });
    }
    return Response.json({ items: [] });
  };

  let view;
  t.after(async () => {
    if (view) {
      await act(async () => view.unmount());
      view = undefined;
    }
  });
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/exam"] },
        h(
          OnboardingProvider,
          null,
          h(ExamConfiguration, {
            initialSkill: "",
            onStarted() {},
            recent: [],
            skills: [{ id: 1, name: "MECE 商业拆解", level: 2 }],
            onQuickStart() {},
          }),
          h(TimedExam, {
            attempt: {
              id: 10,
              status: "in_progress",
              duration_minutes: 30,
              remaining_seconds: 1800,
              started_at: "2026-12-19T12:00:00Z",
              questions: [
                {
                  order_no: 1,
                  short_code: "CASE-10",
                  title: "某连锁咖啡品牌利润下滑诊断",
                  qtype: "case_proposal",
                  answer_format: "case_proposal",
                  options: null,
                  difficulty: 3,
                  skill: "MECE 商业拆解",
                  code_snippet: null,
                  answer: null,
                },
              ],
            },
            receivedAt: Date.now(),
            refresh: async () => undefined,
          }),
        ),
      ),
    );
    await flush();
  });

  const text = collectText(view.toJSON());
  assert.equal(view.root.findAllByProps({ "data-format": "code" }).length, 0);
  assert.equal(view.root.findAllByProps({ "data-format": "spot_bug" }).length, 0);
  assert.ok(view.root.findByProps({ "data-format": "case_proposal" }));
  assert.doesNotMatch(text, /代码实操|Python 3|Go 1\.22|本地沙箱|排错/);
  assert.equal(fetched.some((u) => u.includes("/sandbox/status")), false, "Consulting TimedExam must not probe /sandbox/status");
});

test("TwinProfile labels Projects as 商业案例与项目经历 and hides code/GitHub sync for consulting", async (t) => {
  setupEnv(t, "/twin", "?tab=projects");
  const mcPayload = makeTrackPayload(CONSULTING_PACK_ID, { locked: true });
  globalThis.fetch = async (url) => {
    const raw = String(url);
    if (raw.includes("/onboarding/state")) return Response.json(mcPayload);
    if (raw.includes("/twin/overview")) {
      return Response.json({
        workspace: mcPayload.workspace,
        counts: { projects: 1, questions: 4, exams: 0, jds: 1 },
        skills: [],
        recent_exams: [],
      });
    }
    if (raw.includes("/projects")) return Response.json({ items: [] });
    if (raw.includes("/jd")) return Response.json({ items: [] });
    return Response.json({});
  };

  const client = createAppQueryClient();
  let view;
  await act(async () => {
    view = create(
      h(
        AppQueryProvider,
        { client },
        h(
          WorkspaceSessionProviderForTest,
          { activeWorkspace: "u-mc" },
          h(
            MemoryRouter,
            { initialEntries: ["/twin?tab=projects"] },
            h(OnboardingProvider, null, h(TwinProfile)),
          ),
        ),
      ),
    );
    await flush();
  });

  const text = collectText(view.toJSON());
  assert.match(text, /简历与案例/);
  assert.doesNotMatch(text, /GitHub 仓库|本地代码同步|配对本地设备/);
  await act(async () => view.unmount());
  client.clear();
});

test("Library and KnowledgeBaseWorkspace use consulting-natural copy without coding jargon", async (t) => {
  setupEnv(t, "/library");
  const mcPayload = makeTrackPayload(CONSULTING_PACK_ID, { locked: true });
  globalThis.fetch = async (url) => {
    const raw = String(url);
    if (raw.includes("/onboarding/state")) return Response.json(mcPayload);
    if (raw.includes("/library/summary")) {
      return Response.json({
        counts: { projects: 1, questions: 3, wrong_questions: 1, notes: 2, memory: 2, core_memory: 1, dream_pending: 0 },
        podcasts: { episodes: [] },
        audio_capabilities: { tts_configured: false },
      });
    }
    if (raw.includes("/knowledge/summary")) {
      return Response.json({
        counts_by_kind: { uploaded_file: 2, library_note: 1, library_question: 3, library_interview_set: 0, project_dossier: 1, jd_source: 1 },
        total_ready: 8,
      });
    }
    if (raw.includes("/knowledge/documents")) return Response.json({ items: [] });
    return Response.json({});
  };

  const client = createAppQueryClient();
  let view;
  await act(async () => {
    view = create(
      h(
        AppQueryProvider,
        { client },
        h(
          WorkspaceSessionProviderForTest,
          { activeWorkspace: "u-mc" },
          h(
            MemoryRouter,
            { initialEntries: ["/library"] },
            h(
              OnboardingProvider,
              null,
              h(Library),
              h(KnowledgeBaseWorkspace),
            ),
          ),
        ),
      ),
    );
    await flush();
  });

  const text = collectText(view.toJSON());
  assert.match(text, /案例库与资料/);
  assert.match(text, /商业资料/);
  assert.match(text, /案例题库/);
  assert.match(text, /错题复盘/);
  assert.match(text, /商业参考资料库/);
  assert.doesNotMatch(text, /源码文件|EPUB \/ Notebook|私有源码|Dreaming/);
  await act(async () => view.unmount());
  client.clear();
});

test("InterviewShell preserves EdgeStatusCapsule and devices nav for AI Engineering", async (t) => {
  setupEnv(t, "/chat");
  const aiPayload = makeTrackPayload(AI_ENGINEERING_PACK_ID, { locked: true });
  globalThis.fetch = async (url) => {
    const raw = String(url);
    if (raw.includes("/onboarding/state")) return Response.json(aiPayload);
    if (raw.includes("/settings/overview")) {
      return Response.json({
        account: { display_name: "Dev" },
        pack_binding: aiPayload.pack_binding,
        ui_capabilities: aiPayload.ui_capabilities,
        workspace: aiPayload.workspace,
        counts: {},
      });
    }
    if (raw.includes("/study/sessions")) return Response.json({ items: [] });
    if (raw.includes("/tasks")) return Response.json({ items: [], active_count: 0, unread_error_count: 0 });
    if (raw.includes("/devices")) return Response.json({ devices: [] });
    return Response.json({});
  };

  const router = createMemoryRouter(
    [
      {
        path: "/",
        element: h(OnboardingProvider, null, h(InterviewShell)),
        children: [{ path: "chat", element: h("div", null, "CHAT") }],
      },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  await act(async () => {
    view = create(
      h(
        WorkspaceSessionProviderForTest,
        { activeWorkspace: "u-ai" },
        h(
          AppStateProvider,
          null,
          h(InterviewAppearance, null, h(RouterProvider, { router })),
        ),
      ),
    );
    await flush();
  });

  assert.equal(view.root.findAllByProps({ "data-testid": "shell-pack-switcher" }).length, 0);
  assert.equal(view.root.findAllByProps({ "data-testid": "shell-pack-menu" }).length, 0);
  assert.ok(view.root.findByProps({ "data-testid": "edge-status-capsule" }));
  assert.match(collectText(view.root.findByProps({ "data-testid": "cp-account-profile-trigger" })), /设置与设备/);
  assert.match(collectText(view.root.findByProps({ "data-testid": "rail-docs-link" })), /架构文档/);
  await act(async () => view.unmount());
});

// ============================================================================
// 5. P0/P1 Regression Guards (Pre-Hydration Isolation, Exam Contract, Account Switch Sync)
// ============================================================================

test("P0-2: Consulting InterviewShell fires ZERO /devices calls before and after delayed hydration", async (t) => {
  setupEnv(t, "/chat");
  const fetched = [];
  const mcPayload = makeTrackPayload(CONSULTING_PACK_ID, { locked: true });
  let resolveOnboarding;
  const delayedOnboarding = new Promise((resolve) => {
    resolveOnboarding = resolve;
  });

  globalThis.fetch = async (url) => {
    const raw = String(url);
    fetched.push(raw);
    if (raw.includes("/onboarding/state")) {
      await delayedOnboarding;
      return Response.json(mcPayload);
    }
    if (raw.includes("/settings/overview")) {
      await delayedOnboarding;
      return Response.json({
        account: { display_name: "Claire" },
        pack_binding: mcPayload.pack_binding,
        ui_capabilities: mcPayload.ui_capabilities,
        workspace: mcPayload.workspace,
        counts: {},
      });
    }
    if (raw.includes("/packs")) {
      return Response.json({
        default_pack_id: "ai-engineering",
        active_pack_id: "ai-engineering",
        packs: [],
      });
    }
    if (raw.includes("/study/sessions")) return Response.json({ items: [] });
    if (raw.includes("/tasks")) return Response.json({ items: [], active_count: 0, unread_error_count: 0 });
    return Response.json({});
  };

  const router = createMemoryRouter(
    [
      {
        path: "/",
        element: h(OnboardingProvider, null, h(InterviewShell)),
        children: [{ path: "chat", element: h("div", null, "CHAT") }],
      },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  t.after(async () => {
    if (view) await act(async () => view.unmount());
  });
  await act(async () => {
    view = create(
      h(
        WorkspaceSessionProviderForTest,
        { activeWorkspace: "u-mc" },
        h(AppStateProvider, null, h(InterviewAppearance, null, h(RouterProvider, { router }))),
      ),
    );
    await flush();
  });

  // Before onboarding/overview resolve, EdgeStatusCapsule must stay unmounted and 0 /devices requests fired
  assert.equal(view.root.findAllByProps({ "data-testid": "edge-status-capsule" }).length, 0);
  assert.equal(fetched.some((u) => u.includes("/devices")), false, "Pre-hydration must NOT fetch /devices");

  resolveOnboarding();
  await act(async () => {
    await flush();
  });

  assert.equal(view.root.findAllByProps({ "data-testid": "edge-status-capsule" }).length, 0);
  assert.equal(fetched.some((u) => u.includes("/devices")), false, "Post-hydration consulting must NOT fetch /devices");
});

test("P0-2: Consulting ChatWorkspace fires ZERO /devices calls even when /packs resolves before /onboarding/state", async (t) => {
  setupEnv(t, "/chat");
  const fetched = [];
  const mcPayload = makeTrackPayload(CONSULTING_PACK_ID, { locked: true });
  let releaseOnboarding;
  const pendingOnboarding = new Promise((resolve) => {
    releaseOnboarding = resolve;
  });

  globalThis.fetch = async (url) => {
    const raw = String(url);
    fetched.push(raw);
    if (raw.includes("/packs")) {
      return Response.json({
        default_pack_id: "ai-engineering",
        active_pack_id: "ai-engineering",
        packs: [
          {
            id: "ai-engineering",
            name: "AI Engineering",
            industry_key: "tech_ai",
            legacy_industry_aliases: ["general"],
            tracks: [],
            skills: [],
            workflows: [],
            pack_skills: [],
            ui_capabilities: { code_ide: true, repo_scan: true, docker_sandbox: true, sandbox: true, case_exhibit: false, pptx_redaction: false, voice_asr: true, online_podcast: true },
          },
        ],
      });
    }
    if (raw.includes("/onboarding/state")) {
      await pendingOnboarding;
      return Response.json(mcPayload);
    }
    if (raw.includes("/knowledge/summary")) {
      return Response.json({ counts_by_kind: { uploaded_file: 0, library_note: 0, library_question: 0, library_interview_set: 0, project_dossier: 0, jd_source: 0 }, total_ready: 0 });
    }
    if (raw.includes("/study/sessions") || raw.includes("/study/skills") || raw.includes("/projects")) {
      return Response.json({ items: [] });
    }
    return Response.json({});
  };

  let view;
  t.after(async () => {
    if (view) await act(async () => view.unmount());
  });
  await act(async () => {
    view = create(
      h(
        WorkspaceSessionProviderForTest,
        { activeWorkspace: "u-mc" },
        h(
          AppStateProvider,
          null,
          h(MemoryRouter, { initialEntries: ["/chat"] }, h(OnboardingProvider, null, h(ChatWorkspace))),
        ),
      ),
    );
    await flush();
  });

  assert.equal(
    fetched.some((u) => u.includes("/devices")),
    false,
    `Global /packs must not trigger /devices before workspace hydrates (fetched: ${fetched.join(", ")})`,
  );
  releaseOnboarding();
  await act(async () => {
    await flush();
  });
  assert.equal(fetched.some((u) => u.includes("/devices")), false, "Consulting ChatWorkspace must never fetch /devices");
});

test("P0-1: Consulting ExamConfiguration (desktop + all 3 mobile decks) never submits code/spot_bug and always sends practical_format=case_proposal", async (t) => {
  const postedBodies = [];
  const mcPayload = makeTrackPayload(CONSULTING_PACK_ID, { locked: true });

  // 1) Desktop live/bank submit
  setupEnv(t, "/exam");
  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    if (raw.includes("/onboarding/state")) return Response.json(mcPayload);
    if ((raw.includes("/exams") || raw.includes("/tasks/live-exam")) && init.method === "POST") {
      postedBodies.push(JSON.parse(String(init.body || "{}")));
      return Response.json({
        id: 99,
        task_id: 99,
        kind: "live_exam",
        status: "ACTIVE",
        title: "商业案例模拟考",
        progress: 0,
        questions: [],
      });
    }
    return Response.json({ items: [] });
  };

  let desktopView;
  await act(async () => {
    desktopView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/exam"] },
        h(
          OnboardingProvider,
          null,
          h(ExamConfiguration, {
            initialSkill: "",
            onStarted() {},
            recent: [],
            skills: [{ id: 1, name: "MECE 商业拆解", level: 2 }],
            onQuickStart() {},
          }),
        ),
      ),
    );
    await flush();
  });

  // Switch to Audited Bank so POST /exams executes directly without requiring TaskCenterProvider
  const bankBtn = desktopView.root
    .findAllByType("button")
    .find((b) => collectText(b).includes("已审核题库"));
  await act(async () => {
    bankBtn.props.onClick();
  });
  const form = desktopView.root.findByType("form");
  await act(async () => {
    await form.props.onSubmit({ preventDefault() {} });
    await flush();
  });
  await act(async () => desktopView.unmount());

  assert.ok(postedBodies.length >= 1, "Desktop exam submit must POST exam payload");
  const deskAgent = postedBodies[0].interview_agent;
  assert.equal(deskAgent.practical_format, "case_proposal");
  assert.equal(deskAgent.question_types.includes("code"), false);
  assert.equal(deskAgent.question_types.includes("spot_bug"), false);
  assert.equal(Object.prototype.hasOwnProperty.call(deskAgent.question_mix || {}, "code"), false);
  assert.equal(Object.prototype.hasOwnProperty.call(deskAgent.question_mix || {}, "spot_bug"), false);

  // 2) Mobile quick decks (all 3 exam decks)
  const { win } = setupEnv(t, "/exam");
  win.innerWidth = 390;
  win.innerHeight = 844;
  win.matchMedia = (q) => ({
    matches: /max-width:\s*768px/.test(q),
    media: q,
    addEventListener() {},
    removeEventListener() {},
  });
  const mobileBodies = [];
  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    if (raw.includes("/onboarding/state")) return Response.json(mcPayload);
    if (raw.includes("/exams") && init.method === "POST") {
      mobileBodies.push(JSON.parse(String(init.body || "{}")));
      return Response.json({ id: 100 + mobileBodies.length, status: "ACTIVE", questions: [] });
    }
    return Response.json({ items: [] });
  };

  let mobileView;
  await act(async () => {
    mobileView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/exam"] },
        h(
          OnboardingProvider,
          null,
          h(ExamConfiguration, {
            initialSkill: "",
            onStarted() {},
            recent: [],
            skills: [{ id: 1, name: "MECE 商业拆解", level: 2 }],
            onQuickStart() {},
          }),
        ),
      ),
    );
    await flush();
  });

  const mobileText = collectText(mobileView.toJSON());
  assert.doesNotMatch(mobileText, /排错/);
  for (const testId of ["mobile-start-flashcard-exam-btn", "mobile-start-debug-deck-btn", "mobile-start-sprint-deck-btn"]) {
    const btn = mobileView.root.findByProps({ "data-testid": testId });
    await act(async () => {
      await btn.props.onClick();
      await flush();
    });
  }
  await act(async () => mobileView.unmount());

  assert.equal(mobileBodies.length, 3);
  for (const body of mobileBodies) {
    assert.equal(body.interview_agent.practical_format, "case_proposal");
    assert.equal(body.interview_agent.question_types.includes("code"), false);
    assert.equal(body.interview_agent.question_types.includes("spot_bug"), false);
  }
});

test("P1-1: AuthGate syncs Account B workspace/storage immediately BEFORE showing RecoveryCeremony on /register?switch_track=1", async (t) => {
  const { localStorage } = setupEnv(t, "/register", "?switch_track=1&pack=management-consulting");
  localStorage.setItem("cp-cookie-account", "101");
  localStorage.setItem("cp-workspace", "ws-ai-old");

  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    if (raw.includes("/auth/providers")) {
      return Response.json({
        registration_enabled: true,
        has_any_account: true,
        require_account: true,
        demo_readonly: false,
        invite_code_enabled: false,
        invite_code_required: false,
        oauth: [],
        session_cookie_present: true,
      });
    }
    if (raw.includes("/auth/me")) {
      return Response.json({
        authenticated: true,
        auth_method: "password",
        account: { id: 101, username: "alice_ai", display_name: "Alice", workspace_slug: "ws-ai-old" },
        workspace: { id: 11, slug: "ws-ai-old", name: "Old AI" },
      });
    }
    if (raw.includes("/auth/register") && init.method === "POST") {
      return Response.json({
        authenticated: true,
        requires_onboarding: true,
        recovery_code: "RECOVER-MC-9999",
        account: { id: 202, username: "bob_mc", display_name: "Bob", workspace_slug: "ws-mc-new" },
        workspace: { id: 22, slug: "ws-mc-new", name: "New MC" },
      });
    }
    return Response.json({});
  };

  let view;
  t.after(async () => {
    if (view) await act(async () => view.unmount());
  });
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/register?switch_track=1&pack=management-consulting"] },
        h(AuthGate, null, h("div", { "data-testid": "protected-app" }, "APP")),
      ),
    );
    await flush();
  });

  // Pre-selected opposite pack should be management-consulting
  assert.equal(view.root.findByProps({ "data-testid": "register-pack-management-consulting" }).props["aria-checked"], true);

  // Step 1 -> Step 2 -> Register
  await act(async () => {
    view.root.findByProps({ id: "cp-auth-username" }).props.onChange({ target: { value: "bob_mc" } });
  });
  await act(async () => {
    view.root.findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });
  await act(async () => {
    view.root.findByProps({ id: "cp-auth-password" }).props.onChange({ target: { value: "StrongPass9!" } });
    view.root.findByProps({ id: "cp-auth-confirm" }).props.onChange({ target: { value: "StrongPass9!" } });
  });
  await act(async () => {
    view.root.findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });

  // RecoveryCeremony is now shown AND storage has ALREADY switched from Account A (101 / ws-ai-old) to Account B (202 / ws-mc-new)
  assert.match(collectText(view.toJSON()), /RECO-VERM|账号已创建/);
  assert.equal(localStorage.getItem("cp-cookie-account"), "202");
  assert.equal(localStorage.getItem("cp-workspace"), "ws-mc-new");
});
