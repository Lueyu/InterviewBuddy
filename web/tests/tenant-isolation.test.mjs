import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h, useEffect } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { AppStateProvider, useAppState } from "../src/components/AppState.tsx";
import { WorkspaceSwitcher } from "../src/interview/WorkspaceSwitcherModal.tsx";
import WorkspaceLogin from "../src/components/WorkspaceLogin.tsx";
import {
  getSessionNamespaceKey,
  getWorkspace,
  switchWorkspace,
  workspaceStorageKey,
} from "../src/api/client.ts";
import {
  beginCookieWorkspace,
  beginLocalSession,
  clearLocalSession,
  localAccountScope,
  localFetch,
  localWorkspace,
} from "../src/api/localTransport.ts";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";
import AccountSecuritySection from "../src/interview/settings/AccountSecuritySection.tsx";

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
    dispatchEvent(event) {
      const type = event?.type;
      if (type) {
        for (const cb of listeners.get(type) ?? []) cb(event);
      }
      return true;
    },
    addEventListener(type, cb) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(cb);
    },
    removeEventListener(type, cb) {
      listeners.get(type)?.delete(cb);
    },
  };

  const mockDocument = {
    documentElement: { dataset: {} },
    activeElement: null,
    querySelector: () => null,
    querySelectorAll: () => [],
  };

  Object.defineProperty(globalThis, "window", { value: mockWindow, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: mockDocument, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  if (fetchImpl) {
    Object.defineProperty(globalThis, "fetch", { value: fetchImpl, configurable: true, writable: true });
  }

  try {
    clearLocalSession();
    return await fn({ mockWindow, localStorage, sessionStorage });
  } finally {
    clearLocalSession();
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

test("clearLocalSession wipes localStorage cp-workspace, sessionStorage cp-login-token, and cp-login-account", async () => {
  await withMockBrowser(null, async ({ localStorage, sessionStorage }) => {
    beginLocalSession("personal", "stale-pat-token");
    assert.equal(localStorage.getItem("cp-workspace"), "personal");
    assert.equal(sessionStorage.getItem("cp-login-token"), "stale-pat-token");
    assert.equal(sessionStorage.getItem("cp-login-account"), "pat");

    clearLocalSession();

    assert.equal(localStorage.getItem("cp-workspace"), null);
    assert.equal(sessionStorage.getItem("cp-login-token"), null);
    assert.equal(sessionStorage.getItem("cp-login-workspace"), null);
    assert.equal(sessionStorage.getItem("cp-login-account"), null);
    assert.equal(localAccountScope(), "");
  });
});

test("beginCookieWorkspace wipes stale PAT so localFetch omits X-Api-Token and scopes workspaceStorageKey per account", async () => {
  const seenHeaders = [];
  await withMockBrowser(
    async (_url, init = {}) => {
      seenHeaders.push(init.headers || {});
      return Response.json({ ok: true });
    },
    async ({ sessionStorage }) => {
      // Legacy PAT session keeps backward-compatible storage keys
      beginLocalSession("personal", "pat-dev-token");
      assert.equal(workspaceStorageKey("draft"), "draft");
      switchWorkspace("demo");
      assert.equal(workspaceStorageKey("draft"), "draft:demo");

      // Cookie login for account 101 immediately wipes stale PAT token
      sessionStorage.setItem("cp-login-token", "leftover-pat-secret");
      beginCookieWorkspace("u-alice", 101);
      assert.equal(sessionStorage.getItem("cp-login-token"), null);
      assert.equal(localAccountScope(), "101");
      assert.equal(localWorkspace(), "u-alice");

      await localFetch("/settings/overview", {});
      assert.equal("X-Api-Token" in seenHeaders.at(-1), false);
      assert.equal(seenHeaders.at(-1)["X-Workspace"], "u-alice");

      // Even if a rogue script writes cp-login-token while cookie account is active, X-Api-Token is not sent
      sessionStorage.setItem("cp-login-token", "rogue-pat");
      await localFetch("/settings/overview", {});
      assert.equal("X-Api-Token" in seenHeaders.at(-1), false);

      // Account 101 vs Account 202 never share storage keys even on the same "demo" workspace
      switchWorkspace("demo");
      assert.equal(getWorkspace(), "demo");
      assert.equal(workspaceStorageKey("draft"), "cp:u:101:ws:demo:draft");
      assert.equal(getSessionNamespaceKey(), "101:demo");

      beginCookieWorkspace("u-bob", 202);
      switchWorkspace("demo");
      assert.equal(workspaceStorageKey("draft"), "cp:u:202:ws:demo:draft");
      assert.equal(getSessionNamespaceKey(), "202:demo");
      assert.notEqual("cp:u:101:ws:demo:draft", workspaceStorageKey("draft"));
    },
  );
});

test("WorkspaceSwitcher renders 2 / 3 quota, shared LLM pool bar, creates 3rd workspace via SPA switch, and locks at 3 / 3", async () => {
  let workspacesState = [
    { id: 11, name: "腾讯 · AI 产品经理", slug: "u-alice", is_demo: false, target_role: "AI 产品经理", target_level: "P6" },
    { id: 12, name: "阿里 · 商业化策略", slug: "ws-ali", is_demo: false, target_role: "策略产品", target_level: "P6" },
    { id: 2, name: "官方演示空间", slug: "demo", is_demo: true, read_only: true, target_role: "AI Agent 工程师" },
  ];
  let quotaState = {
    max_workspaces: 3,
    used_workspaces: 2,
    shared_llm: {
      enabled: true,
      daily_limit_cny: "10.00",
      used_today_cny: "3.50",
    },
  };
  const apiCalls = [];
  let assignedUrl = null;

  await withMockBrowser(
    async (url, init = {}) => {
      const path = new URL(url).pathname;
      const method = init.method || "GET";
      apiCalls.push({ method, path, body: init.body ? JSON.parse(init.body) : null });

      if (path.endsWith("/auth/me")) {
        return Response.json({
          authenticated: true,
          auth_method: "password",
          is_owner: false,
          account: {
            id: 101,
            username: "alice",
            display_name: "Alice",
            is_owner: false,
            account_tier: "standard",
            has_password: true,
            workspace_id: 11,
            workspace_slug: "u-alice",
            workspace_name: "腾讯 · AI 产品经理",
          },
          workspace: { id: 11, slug: "u-alice", name: "腾讯 · AI 产品经理", is_demo: false },
          identities: [],
        });
      }

      if (path.endsWith("/settings/workspaces") && method === "GET") {
        return Response.json({
          workspaces: workspacesState,
          default_slug: "u-alice",
          quota: quotaState,
        });
      }

      if (path.endsWith("/settings/workspaces") && method === "POST") {
        const body = JSON.parse(init.body);
        const created = {
          id: 13,
          name: body.name,
          slug: "ws-bytedance",
          is_demo: false,
          target_role: body.target_role || null,
          target_level: body.target_level || null,
        };
        workspacesState = [
          workspacesState[0],
          workspacesState[1],
          created,
          workspacesState[2],
        ];
        quotaState = { ...quotaState, used_workspaces: 3 };
        return Response.json({ workspace: created });
      }

      if (path.includes("/settings/workspaces/") && method === "DELETE") {
        const id = Number(path.split("/").pop());
        workspacesState = workspacesState.filter((w) => w.id !== id);
        quotaState = { ...quotaState, used_workspaces: workspacesState.filter((w) => !w.is_demo).length };
        return Response.json({ deleted: "ws-ali" });
      }

      return Response.json({});
    },
    async ({ mockWindow }) => {
      mockWindow.location.assign = (to) => {
        assignedUrl = to;
      };

      let appStateApi = null;
      function OpenHelper() {
        const st = useAppState();
        appStateApi = st;
        useEffect(() => {
          st.setWsOpen(true);
        }, []);
        return h(WorkspaceSwitcher);
      }

      let tree;
      act(() => {
        tree = create(
          h(
            MemoryRouter,
            { initialEntries: ["/chat"] },
            h(WorkspaceLogin, { hideTopSignOut: true }, h(AppStateProvider, null, h(OpenHelper))),
          ),
        );
      });
      await flush();

      const text1 = collectText(tree.toJSON());
      // Quota badge 2 / 3
      assert.match(text1, /已创建\s*2\s*\/\s*3\s*个空间|2\s*\/\s*3\s*workspaces/);
      // Shared LLM account pool bar
      assert.match(text1, /¥3\.50\s*\/\s*¥10\.00/);
      assert.match(text1, /跨子空间汇总计算，绑定私有 BYOK 不占共享池/);
      // Demo workspace READ-ONLY pill
      assert.match(text1, /READ-ONLY|只读演示/);

      // Fill & submit inline create form to create 3rd workspace
      const createForm = tree.root.findByProps({ "data-testid": "cp-create-workspace-form" });
      assert.ok(createForm);
      const nameInput = tree.root.findByProps({ "data-testid": "cp-new-ws-name" });
      const roleInput = tree.root.findByProps({ "data-testid": "cp-new-ws-role" });
      act(() => {
        nameInput.props.onChange({ target: { value: "字节跳动 · 商业化产品经理" } });
        roleInput.props.onChange({ target: { value: "商业化产品经理" } });
      });

      const createBtn = tree.root.findByProps({ "data-testid": "cp-create-workspace-submit" });
      assert.equal(createBtn.props.disabled, false);
      await act(async () => {
        await createBtn.props.onClick();
      });
      await flush();

      // Switched cleanly via SPA without window.location.assign hard reload!
      assert.equal(assignedUrl, null);
      assert.equal(localWorkspace(), "ws-bytedance");
      assert.ok(
        apiCalls.some(
          (c) =>
            c.method === "POST" &&
            c.path.endsWith("/settings/workspaces") &&
            c.body?.name === "字节跳动 · 商业化产品经理" &&
            c.body?.target_role === "商业化产品经理",
        ),
      );

      // Re-open switcher at 3 / 3 and verify creation is disabled
      await act(async () => {
        appStateApi.setWsOpen(true);
      });
      await flush();

      const text2 = collectText(tree.toJSON());
      assert.match(text2, /已创建\s*3\s*\/\s*3\s*个空间|3\s*\/\s*3\s*workspaces/);
      const lockedBtn = tree.root.findByProps({ "data-testid": "cp-create-workspace-submit" });
      assert.equal(lockedBtn.props.disabled, true);

      // Delete ws-ali and verify DELETE /settings/workspaces/12 is called
      const deleteAliBtn = tree.root.findByProps({ "data-testid": "cp-delete-workspace-ws-ali" });
      await act(async () => {
        await deleteAliBtn.props.onClick();
      });
      await flush();
      assert.ok(apiCalls.some((c) => c.method === "DELETE" && c.path.endsWith("/settings/workspaces/12")));

      act(() => tree.unmount());
    },
  );
});

test("AccountSecuritySection renders tier badge and explicit API_TOKEN Owner claim gate for non-owner accounts", async () => {
  let claimed = false;
  const claimBodies = [];

  await withMockBrowser(
    async (url, init = {}) => {
      const path = new URL(url).pathname;
      const method = init.method || "GET";

      if (path.endsWith("/auth/me")) {
        return Response.json({
          authenticated: true,
          auth_method: "password",
          is_owner: claimed,
          account: {
            id: 101,
            username: "alice",
            display_name: "Alice",
            is_owner: claimed,
            account_tier: "developer",
            has_password: true,
            workspace_id: claimed ? 1 : 11,
            workspace_slug: claimed ? "personal" : "u-alice",
            workspace_name: claimed ? "个人工作区" : "Alice 的工作区",
          },
          workspace: {
            id: claimed ? 1 : 11,
            slug: claimed ? "personal" : "u-alice",
            name: claimed ? "个人工作区" : "Alice 的工作区",
            is_demo: false,
          },
          identities: [],
        });
      }

      if (path.endsWith("/auth/claim-owner") && method === "POST") {
        claimBodies.push(JSON.parse(init.body));
        claimed = true;
        return Response.json({
          authenticated: true,
          auth_method: "password",
          is_owner: true,
          account: {
            id: 101,
            username: "alice",
            display_name: "Alice",
            is_owner: true,
            account_tier: "developer",
            has_password: true,
            workspace_id: 1,
            workspace_slug: "personal",
            workspace_name: "个人工作区",
          },
          workspace: { id: 1, slug: "personal", name: "个人工作区", is_demo: false },
          identities: [],
        });
      }

      if (path.endsWith("/auth/identities")) {
        return Response.json({ linked: [], providers: [] });
      }
      if (path.endsWith("/settings/workspace-llm")) {
        return Response.json({
          active: false,
          source: "none",
          has_byok: false,
          provider: "deepseek",
          base_url: "https://api.deepseek.com/v1",
          model: "deepseek-chat",
          api_key_set: false,
          preset_id: "deepseek",
          presets: [],
          sharing_enabled: false,
          daily_limit_cny: "0.00",
        });
      }
      if (path.endsWith("/settings/llm-sharing")) {
        return Response.json({ enabled: false, per_workspace_daily_limit_cny: "5.00" });
      }
      if (path.endsWith("/onboarding/state")) {
        return Response.json({
          onboarding: {
            version: 1,
            wizard_completed_at: "2026-12-01T00:00:00Z",
            wizard_skipped_at: null,
            tour_completed_at: "2026-12-01T00:00:00Z",
            tour_skipped_at: null,
            checklist_dismissed: true,
            focus_domains: [],
            should_show_wizard: false,
            should_show_tour: false,
            show_checklist: false,
          },
          workspace: {
            id: 11,
            slug: "u-alice",
            name: "Alice 的工作区",
            target_role: "PM",
            target_level: "P6",
            is_demo: false,
            has_existing_profile: true,
          },
          llm: { configured: false, source: "none", provider: null, base_url: null, model: null, preset_id: "deepseek", presets: [] },
          checklist: {
            role_configured: true,
            model_ready: false,
            first_practice_done: false,
            material_or_competency_checked: false,
            completed_count: 1,
            total_count: 4,
          },
        });
      }
      return Response.json({});
    },
    async () => {
      let tree;
      act(() => {
        tree = create(
          h(
            MemoryRouter,
            { initialEntries: ["/settings"] },
            h(
              WorkspaceLogin,
              { hideTopSignOut: true },
              h(OnboardingProvider, null, h(AccountSecuritySection)),
            ),
          ),
        );
      });
      await flush();

      const beforeText = collectText(tree.toJSON());
      assert.match(beforeText, /开发者 Developer|Developer/);
      const summary = tree.root.findByProps({ "data-testid": "cp-tenant-isolation-summary" });
      assert.match(summary.props.children, /u-alice/);
      assert.match(summary.props.children, /非管理员账号最多可拥有 3|non-admin accounts can own up to 3/i);
      assert.doesNotMatch(beforeText, /物理隔离|physical tenant isolation/i);
      assert.match(beforeText, /实例管理员（Owner）显式认领门禁|Explicit Instance Owner Claim Gate/);

      const tokenInput = tree.root.findByProps({ "data-testid": "cp-claim-owner-input" });
      const claimBtn = tree.root.findByProps({ "data-testid": "cp-claim-owner-btn" });
      act(() => {
        tokenInput.props.onChange({ target: { value: "  srv-master-token-999  " } });
      });
      await act(async () => {
        await claimBtn.props.onClick({ preventDefault() {} });
      });
      await flush();

      assert.deepEqual(claimBodies, [{ api_token: "srv-master-token-999" }]);
      assert.equal(localWorkspace(), "personal");
      assert.equal(localAccountScope(), "101");

      const afterText = collectText(tree.toJSON());
      assert.match(afterText, /实例管理员 Owner|Instance Owner/);
      assert.match(afterText, /已成功认领|claimed Owner/i);

      act(() => tree.unmount());
    },
  );
});

test("InterviewShell exposes cp-workspace-switcher-trigger with current workspace name for non-owner users", async () => {
  await withMockBrowser(
    async (url) => {
      const path = new URL(url).pathname;
      if (path.endsWith("/auth/me")) {
        return Response.json({
          authenticated: true,
          auth_method: "password",
          is_owner: false,
          account: {
            id: 101,
            username: "alice",
            display_name: "Alice",
            is_owner: false,
            account_tier: "standard",
            has_password: true,
            workspace_id: 11,
            workspace_slug: "u-alice",
            workspace_name: "字节跳动 · 商业化PM",
          },
          workspace: { id: 11, slug: "u-alice", name: "字节跳动 · 商业化PM", is_demo: false },
          identities: [],
        });
      }
      if (path.endsWith("/settings/overview")) {
        return Response.json({
          account: { display_name: "Alice" },
          workspace: { id: 11, slug: "u-alice", name: "字节跳动 · 商业化PM", is_demo: false },
          counts: {},
        });
      }
      if (path.endsWith("/study/sessions")) {
        return Response.json({ items: [] });
      }
      if (path.endsWith("/tasks")) {
        return Response.json({ items: [], active_count: 0, unread_error_count: 0 });
      }
      if (path.endsWith("/onboarding/state")) {
        return Response.json({
          onboarding: {
            version: 1,
            wizard_completed_at: "2026-12-01T00:00:00Z",
            wizard_skipped_at: null,
            tour_completed_at: "2026-12-01T00:00:00Z",
            tour_skipped_at: null,
            checklist_dismissed: true,
            focus_domains: [],
            should_show_wizard: false,
            should_show_tour: false,
            show_checklist: false,
          },
          workspace: { id: 11, slug: "u-alice", name: "字节跳动 · 商业化PM", target_role: "PM", target_level: "P6", is_demo: false, has_existing_profile: true },
          llm: { configured: true, source: "shared", provider: "deepseek", base_url: "", model: "deepseek-chat", preset_id: "deepseek", presets: [] },
          checklist: { role_configured: true, model_ready: true, first_practice_done: true, material_or_competency_checked: true, completed_count: 4, total_count: 4 },
        });
      }
      return Response.json({});
    },
    async () => {
      let stateRef = null;
      function CaptureState({ children }) {
        stateRef = useAppState();
        return children;
      }

      let tree;
      act(() => {
        tree = create(
          h(
            MemoryRouter,
            { initialEntries: ["/chat"] },
            h(
              WorkspaceLogin,
              { hideTopSignOut: true },
              h(
                InterviewAppearance,
                null,
                h(
                  AppStateProvider,
                  null,
                  h(CaptureState, null, h(OnboardingProvider, null, h(InterviewShell))),
                ),
              ),
            ),
          ),
        );
      });
      await flush();

      const trigger = tree.root.findByProps({ "data-testid": "cp-workspace-switcher-trigger" });
      assert.match(collectText(trigger), /字节跳动 · 商业化PM/);
      act(() => trigger.props.onClick());
      assert.equal(stateRef.wsOpen, true);

      act(() => tree.unmount());
    },
  );
});

test("WorkspaceLogin + sessionNamespaceKey hard-resets React subtree state across workspace and account switches", async () => {
  await withMockBrowser(
    async (url) => {
      const path = new URL(url).pathname;
      if (path.endsWith("/auth/me")) {
        return Response.json({
          authenticated: true,
          auth_method: "password",
          is_owner: false,
          account: {
            id: 101,
            username: "alice",
            display_name: "Alice",
            is_owner: false,
            account_tier: "standard",
            has_password: true,
            workspace_id: 11,
            workspace_slug: "u-alice",
            workspace_name: "Alice Space",
          },
          workspace: { id: 11, slug: "u-alice", name: "Alice Space", is_demo: false },
          identities: [],
        });
      }
      return Response.json({});
    },
    async () => {
      const { useWorkspaceSession } = await import("../src/components/WorkspaceLogin.tsx");
      let mounts = 0;
      let unmounts = 0;
      let latestSession = null;

      function StatefulChild() {
        useEffect(() => {
          mounts += 1;
          return () => {
            unmounts += 1;
          };
        }, []);
        return h("div", null, "mounted");
      }

      function KeyedProbe() {
        const sess = useWorkspaceSession();
        latestSession = sess;
        return h("div", { key: sess.sessionNamespaceKey }, h(StatefulChild));
      }

      let tree;
      act(() => {
        tree = create(
          h(
            MemoryRouter,
            { initialEntries: ["/chat"] },
            h(WorkspaceLogin, { hideTopSignOut: true }, h(KeyedProbe)),
          ),
        );
      });
      await flush();

      assert.equal(mounts, 1);
      assert.equal(unmounts, 0);
      assert.equal(latestSession.activeWorkspace, "u-alice");
      assert.equal(latestSession.accountTier, "standard");

      act(() => {
        latestSession.switchWorkspace("ws-ali");
      });
      await flush();

      assert.equal(latestSession.activeWorkspace, "ws-ali");
      assert.equal(mounts, 2);
      assert.equal(unmounts, 1);

      act(() => {
        beginCookieWorkspace("u-bob", 202);
      });
      await flush();

      assert.equal(latestSession.activeWorkspace, "u-bob");
      assert.equal(mounts, 3);
      assert.equal(unmounts, 2);

      act(() => tree.unmount());
    },
  );
});
