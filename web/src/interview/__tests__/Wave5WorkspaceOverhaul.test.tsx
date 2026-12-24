import React from "react";
import { MemoryRouter, createMemoryRouter, RouterProvider } from "react-router-dom";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { AppStateProvider } from "../../components/AppState";
import { setLocale } from "../../i18n";
import { resetPyodideRuntimeCacheForTests } from "../../lib/pyodideRunner";
import { InterviewAppearance } from "../appearance";
import InterviewShell from "../InterviewShell";
import { CodeEditor } from "../exam/CodeEditor";
import { EdgeStatusCapsule } from "../layout/EdgeStatusCapsule";
import { DevicesPanel } from "../settings/DevicesPanel";
import { PluginsAndEdgeCenter } from "../settings/PluginsAndEdgeCenter";
import { TwinProfile, type TwinProfileData } from "../settings/TwinProfile";
import { VoiceCallPod } from "../voice/VoiceCallPod";

export interface TestAssert {
  ok(value: unknown, message?: string): void;
  equal(actual: unknown, expected: unknown, message?: string): void;
  match(value: string, regExp: RegExp, message?: string): void;
  doesNotMatch(value: string, regExp: RegExp, message?: string): void;
}

export interface TestHarness {
  test(name: string, fn: () => void | Promise<void>): void;
  assert: TestAssert;
}

interface MockStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
  clear(): void;
}

function createMemoryStorage(initial: Record<string, string> = {}): MockStorage {
  const store = new Map<string, string>(Object.entries(initial));
  return {
    getItem: (key) => (store.has(key) ? (store.get(key) ?? null) : null),
    setItem: (key, value) => {
      store.set(key, String(value));
    },
    removeItem: (key) => {
      store.delete(key);
    },
    clear: () => {
      store.clear();
    },
  };
}

function collectText(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in (node as Record<string, unknown>)) {
    return collectText((node as { children?: unknown }).children);
  }
  return "";
}

async function flushMicrotasks(rounds = 6): Promise<void> {
  for (let i = 0; i < rounds; i += 1) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

interface RecordedCall {
  method: string;
  path: string;
  body: Record<string, unknown> | null;
}

async function withMockWorkspaceEnv(
  options: {
    mobile?: boolean;
    workspaceSlug?: string;
    userAgent?: string;
    handleApi?: (call: RecordedCall) => unknown;
  },
  run: (ctx: {
    calls: RecordedCall[];
    localStorage: MockStorage;
  }) => Promise<void>,
): Promise<void> {
  const saved = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    SpeechSynthesisUtterance: Object.getOwnPropertyDescriptor(globalThis, "SpeechSynthesisUtterance"),
  };

  const mobile = Boolean(options.mobile);
  const localStorage = createMemoryStorage(
    options.workspaceSlug ? { "cp-active-workspace": options.workspaceSlug } : {},
  );
  const sessionStorage = createMemoryStorage();
  const calls: RecordedCall[] = [];
  const ua = options.userAgent ?? "Mozilla/5.0 (Windows NT 10.0; Win64; x64)";

  const nav = {
    userAgent: ua,
    language: "zh-CN",
    languages: ["zh-CN"],
    onLine: false,
    clipboard: {
      writeText: async () => undefined,
    },
  };

  const docEl = { dataset: {} as Record<string, string>, style: {} as Record<string, string> };
  const win = Object.assign(new EventTarget(), {
    innerWidth: mobile ? 390 : 1440,
    innerHeight: mobile ? 844 : 900,
    localStorage,
    sessionStorage,
    navigator: nav,
    location: {
      origin: "https://interview-buddy.com",
      pathname: "/chat",
      search: "",
      hash: "",
      href: "https://interview-buddy.com/chat",
      assign: () => undefined,
    },
    matchMedia: (query: string) => ({
      media: query,
      matches: query.includes("max-width: 768px")
        ? mobile
        : query.includes("min-width: 769px")
          ? !mobile
          : false,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }),
    speechSynthesis: {
      speak: (u: { onend?: () => void }) => {
        const t = globalThis.setTimeout(() => u.onend?.(), 2);
        (t as unknown as { unref?: () => void }).unref?.();
      },
      cancel: () => undefined,
    },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    setInterval: globalThis.setInterval.bind(globalThis),
    clearInterval: globalThis.clearInterval.bind(globalThis),
  });

  const doc = Object.assign(new EventTarget(), {
    documentElement: docEl,
    body: { style: {}, dataset: {} },
    activeElement: null,
    visibilityState: "visible",
    querySelector: () => null,
  });

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "navigator", { value: nav, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "SpeechSynthesisUtterance", {
    value: class {
      text: string;
      lang = "zh-CN";
      onend?: () => void;
      onerror?: () => void;
      constructor(t: string) {
        this.text = t;
      }
    },
    configurable: true,
    writable: true,
  });

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const rawUrl = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const parsed = new URL(rawUrl, "https://interview-buddy.com");
    const method = (init?.method ?? "GET").toUpperCase();
    let body: Record<string, unknown> | null = null;
    if (typeof init?.body === "string" && init.body.trim().startsWith("{")) {
      try {
        body = JSON.parse(init.body) as Record<string, unknown>;
      } catch {
        body = null;
      }
    }
    const recorded: RecordedCall = { method, path: parsed.pathname, body };
    calls.push(recorded);

    if (options.handleApi) {
      const custom = options.handleApi(recorded);
      if (custom !== undefined) {
        return Response.json(custom);
      }
    }

    if (parsed.pathname.endsWith("/settings/overview")) {
      return Response.json({
        account: { display_name: "Lueyu", email: "lueyu@example.com" },
        workspace: {
          id: 1,
          name: options.workspaceSlug === "demo" ? "Demo" : "Personal",
          slug: options.workspaceSlug ?? "personal",
          is_demo: options.workspaceSlug === "demo",
        },
        counts: { memory: 6 },
      });
    }
    if (parsed.pathname.endsWith("/study/sessions")) {
      return Response.json({ items: [{ id: 1, title: "Agent 架构费曼伴学" }] });
    }
    return Response.json({ items: [] });
  }) as typeof fetch;

  setLocale("zh-CN");
  try {
    await run({ calls, localStorage });
  } finally {
    resetPyodideRuntimeCacheForTests();
    delete (globalThis as { __ibPyodideLoader?: unknown }).__ibPyodideLoader;
    for (const [key, desc] of Object.entries(saved)) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete (globalThis as Record<string, unknown>)[key];
    }
  }
}

export function runWave5WorkspaceSuite({ test, assert }: TestHarness): void {
  test("1. Converged 5-Hub InterviewShell & EdgeStatusCapsule render online RTT/policy, offline fallback, and zero-mutation demo mode", async () => {
    await withMockWorkspaceEnv(
      {
        mobile: false,
        handleApi: ({ path }) => {
          if (path.endsWith("/devices")) {
            return {
              items: [
                {
                  id: 101,
                  name: "Lueyu-Workstation",
                  scopes: ["code.read"],
                  capabilities: ["wss"],
                  repos: [],
                  byok_sync_consented: true,
                  online: true,
                  transport: "wss",
                  rtt_ms: 23,
                  policy_mode: "workspace",
                  authorized_roots: ["D:/agent-interview"],
                  plugins_count: 2,
                  last_seen_at: "2026-12-12T04:00:00Z",
                  revoked_at: null,
                  queued_tasks_count: 0,
                },
              ],
              total_count: 1,
              online_count: 1,
              queued_tasks_count: 0,
            };
          }
          if (path.endsWith("/devices/approvals/pending")) {
            return { items: [], total_count: 0 };
          }
          return undefined;
        },
      },
      async () => {
        const router = createMemoryRouter(
          [
            {
              path: "/",
              element: React.createElement(InterviewShell),
              children: [
                { path: "chat", element: React.createElement("div", null, "Hub1") },
                { path: "exam", element: React.createElement("div", null, "Hub2") },
                { path: "twin", element: React.createElement("div", null, "Hub3") },
                { path: "library", element: React.createElement("div", null, "Hub4") },
                { path: "plugins", element: React.createElement("div", null, "Hub5") },
              ],
            },
          ],
          { initialEntries: ["/chat"] },
        );

        let renderer: ReactTestRenderer | undefined;
        try {
          await act(async () => {
            renderer = create(
              React.createElement(
                AppStateProvider,
                null,
                React.createElement(InterviewAppearance, null, React.createElement(RouterProvider, { router })),
              ),
            );
          });
          await flushMicrotasks();

          const shellText = collectText(renderer!.toJSON());
          assert.match(shellText, /伴学对话/);
          assert.match(shellText, /严肃测评/);
          assert.match(shellText, /备战档案/);
          assert.match(shellText, /题库与资料/);
          assert.match(shellText, /设置与设备/);
          assert.doesNotMatch(shellText, /床头语音/);
          assert.match(shellText, /架构文档/);
          assert.match(shellText, /产品首页/);

          const capsule = renderer!.root.findByProps({ "data-testid": "edge-status-capsule" });
          assert.equal(capsule.props["data-status"], "online");
          assert.match(collectText(capsule), /本地电脑在线/);
          assert.doesNotMatch(shellText, /台式机|TIER B/);

          await act(async () => {
            capsule.props.onClick();
          });
          await flushMicrotasks();
          const drawer = renderer!.root.findByProps({ "data-testid": "edge-pairing-drawer" });
          assert.match(collectText(drawer), /在线 · 23ms/);
          assert.match(collectText(drawer), /已授权项目内免问/);
          assert.doesNotMatch(collectText(drawer), /18ms|Workspace 档|policy_mode/);
        } finally {
          if (renderer) await act(async () => renderer!.unmount());
        }
      },
    );

    // Offline fallback shows Thick Evidence Pack mode
    await withMockWorkspaceEnv(
      {
        handleApi: ({ path }) => {
          if (path.endsWith("/devices")) {
            return {
              items: [
                {
                  id: 102,
                  name: "Home-PC",
                  scopes: [],
                  capabilities: [],
                  repos: [],
                  byok_sync_consented: false,
                  online: false,
                  policy_mode: "workspace",
                  last_seen_at: null,
                  revoked_at: null,
                  queued_tasks_count: 0,
                },
              ],
              total_count: 1,
              online_count: 0,
              queued_tasks_count: 0,
            };
          }
          if (path.endsWith("/devices/approvals/pending")) return { items: [], total_count: 0 };
          return undefined;
        },
      },
      async () => {
        let renderer: ReactTestRenderer | undefined;
        try {
          await act(async () => {
            renderer = create(
              React.createElement(MemoryRouter, null, React.createElement(EdgeStatusCapsule)),
            );
          });
          await flushMicrotasks();

          const capsule = renderer!.root.findByProps({ "data-testid": "edge-status-capsule" });
          assert.equal(capsule.props["data-status"], "offline");
          assert.match(collectText(capsule), /本地电脑未连接/);
          assert.doesNotMatch(collectText(capsule), /台式机/);
        } finally {
          if (renderer) await act(async () => renderer!.unmount());
        }
      },
    );

    // Demo workspace renders static read-only badge with ZERO background device/approval fetches
    await withMockWorkspaceEnv({ workspaceSlug: "demo" }, async ({ calls }) => {
      let renderer: ReactTestRenderer | undefined;
      try {
        await act(async () => {
          renderer = create(
            React.createElement(MemoryRouter, null, React.createElement(EdgeStatusCapsule, { isDemo: true })),
          );
        });
        await flushMicrotasks();

        const capsule = renderer!.root.findByProps({ "data-testid": "edge-status-capsule" });
        assert.equal(capsule.props["data-status"], "demo");
        assert.match(collectText(capsule), /只读 Demo/);
        assert.equal(
          calls.filter((c) => c.path.includes("/devices")).length,
          0,
          "Demo workspace EdgeStatusCapsule must issue 0 background device/approval calls",
        );
      } finally {
        if (renderer) await act(async () => renderer!.unmount());
      }
    });
  });

  test("2. Edge Pairing Drawer & DevicesPanel render pure Windows PowerShell 5.1 (0 && tokens) & POSIX commands instead of broken pip install", async () => {
    const consents: unknown[] = [];
    await withMockWorkspaceEnv(
      {
        handleApi: ({ method, path, body }) => {
          if (method === "GET" && path.endsWith("/devices")) {
            return { items: [], total_count: 0, online_count: 0, queued_tasks_count: 0 };
          }
          if (method === "GET" && path.endsWith("/devices/approvals/pending")) {
            return { items: [], total_count: 0 };
          }
          if (method === "POST" && path.endsWith("/devices/pair/start")) {
            consents.push(body?.byok_sync_consented);
            return {
              pairing_code: "942817",
              expires_in_seconds: 600,
              byok_sync_consented: false,
              server_url: "https://interview-buddy.com",
              cli_command: "interviewbuddy pair 942817 --server https://interview-buddy.com",
              cli_command_powershell:
                "irm https://interview-buddy.com/install.ps1 | iex; if ($?) { interviewbuddy pair 942817 --server https://interview-buddy.com; if ($LASTEXITCODE -eq 0) { interviewbuddy daemon start } }",
              cli_command_posix:
                "curl -fsSL https://interview-buddy.com/install.sh | sh && interviewbuddy pair 942817 --server https://interview-buddy.com && interviewbuddy daemon start",
            };
          }
          return undefined;
        },
      },
      async () => {
        let capsuleView: ReactTestRenderer | undefined;
        let panelView: ReactTestRenderer | undefined;
        try {
          await act(async () => {
            capsuleView = create(
              React.createElement(MemoryRouter, null, React.createElement(EdgeStatusCapsule)),
            );
          });
          await flushMicrotasks();

          const openDrawerBtn = capsuleView!.root.findByProps({ "data-testid": "edge-status-capsule" });
          await act(async () => {
            openDrawerBtn.props.onClick();
          });
          await flushMicrotasks();

          const drawer = capsuleView!.root.findByProps({ "data-testid": "edge-pairing-drawer" });
          const startBtn = capsuleView!.root.findByProps({ "data-testid": "edge-drawer-generate-code-btn" });
          await act(async () => {
            startBtn.props.onClick();
          });
          await flushMicrotasks();

          const drawerCode = collectText(
            capsuleView!.root.findByProps({ "data-testid": "edge-drawer-os-cmd-code" }),
          );
          assert.match(drawerCode, /install\.ps1 \| iex;/);
          assert.match(drawerCode, /942817/);
          assert.doesNotMatch(drawerCode, /&&/, "Windows PowerShell 5.1 command must contain ZERO && tokens");
          assert.doesNotMatch(collectText(drawer), /pip install interviewbuddy-cli/);

          // Switch to POSIX tab
          const posixTab = capsuleView!.root.findByProps({
            "data-testid": "edge-drawer-os-cmd-tab-posix",
          });
          await act(async () => {
            posixTab.props.onClick();
          });
          const posixCode = collectText(
            capsuleView!.root.findByProps({ "data-testid": "edge-drawer-os-cmd-code" }),
          );
          assert.match(posixCode, /install\.sh \| sh && interviewbuddy pair 942817/);

          // Also verify DevicesPanel uses verified commands with 0 legacy pip install
          await act(async () => {
            panelView = create(React.createElement(DevicesPanel));
          });
          await flushMicrotasks();
          await act(async () => {
            panelView!.root.findByProps({ "data-testid": "devices-generate-pair-btn" }).props.onClick();
          });
          await flushMicrotasks();
          const panelText = collectText(panelView!.toJSON());
          assert.doesNotMatch(panelText, /pip install interviewbuddy-cli/);
          assert.match(panelText, /942817/);
          assert.equal(consents.length, 2);
          for (const consent of consents) assert.equal(consent, false, "Pairing alone never grants access to model keys");
        } finally {
          if (capsuleView) await act(async () => capsuleView!.unmount());
          if (panelView) await act(async () => panelView!.unmount());
        }
      },
    );
  });

  test("3. Cross-Device Ask Permission Approval Card renders pending request and submits allow_once & deny decisions", async () => {
    const decisions: Array<{ path: string; decision: unknown }> = [];
    let pendingList = [
      {
        approval_id: "apr-701",
        device_id: 101,
        device_name: "Lueyu-Desktop-Win11",
        action_kind: "read_symbol_slice",
        target_summary: "server/app/interview/agent_loop.py#L40-L95",
        status: "pending",
      },
      {
        approval_id: "apr-702",
        device_id: 101,
        device_name: "Lueyu-Desktop-Win11",
        action_kind: "call_local_plugin",
        target_summary: "blame_hotspot(path='outbox.py')",
        status: "pending",
      },
    ];

    await withMockWorkspaceEnv(
      {
        mobile: true,
        handleApi: ({ method, path, body }) => {
          if (method === "GET" && path.endsWith("/devices")) {
            return {
              items: [
                {
                  id: 101,
                  name: "Lueyu-Desktop-Win11",
                  scopes: [],
                  capabilities: [],
                  repos: [],
                  byok_sync_consented: true,
                  online: true,
                  rtt_ms: 16,
                  last_seen_at: null,
                  revoked_at: null,
                  queued_tasks_count: 0,
                },
              ],
              total_count: 1,
              online_count: 1,
              queued_tasks_count: 0,
            };
          }
          if (method === "GET" && path.endsWith("/devices/approvals/pending")) {
            return { items: pendingList, total_count: pendingList.length };
          }
          if (method === "POST" && path.includes("/devices/approvals/") && path.endsWith("/decide")) {
            decisions.push({ path, decision: body?.decision });
            pendingList = pendingList.slice(1);
            return { ok: true, approval_id: "apr", status: body?.decision === "allow_once" ? "approved" : "denied" };
          }
          return undefined;
        },
      },
      async () => {
        let view: ReactTestRenderer | undefined;
        try {
          await act(async () => {
            view = create(React.createElement(MemoryRouter, null, React.createElement(EdgeStatusCapsule)));
          });
          await flushMicrotasks();

          const askCards = view!.root.findAllByProps({ "data-testid": "cross-device-ask-card" });
          assert.equal(askCards.length, 2);
          const firstCardText = collectText(askCards[0]);
          assert.match(firstCardText, /Lueyu-Desktop-Win11/);
          assert.match(firstCardText, /agent_loop\.py#L40-L95/);
          assert.doesNotMatch(firstCardText, /\bread_symbol_slice\b/, "Action enum must be humanized");

          // Click allow_once on apr-701
          await act(async () => {
            view!.root.findByProps({ "data-testid": "ask-approve-btn-apr-701" }).props.onClick();
          });
          await flushMicrotasks();
          assert.equal(decisions[0]?.path, "/api/v1/devices/approvals/apr-701/decide");
          assert.equal(decisions[0]?.decision, "allow_once");

          // Click deny on apr-702
          await act(async () => {
            view!.root.findByProps({ "data-testid": "ask-deny-btn-apr-702" }).props.onClick();
          });
          await flushMicrotasks();
          assert.equal(decisions[1]?.path, "/api/v1/devices/approvals/apr-702/decide");
          assert.equal(decisions[1]?.decision, "deny");
        } finally {
          if (view) await act(async () => view!.unmount());
        }
      },
    );
  });

  test("4. Tier-C console retains manifest reads and freezes mutation controls", async () => {
    const patches: Array<{ path: string; body: Record<string, unknown> | null }> = [];
    await withMockWorkspaceEnv(
      {
        handleApi: ({ method, path, body }) => {
          if (method === "GET" && path.endsWith("/devices")) {
            return {
              items: [
                {
                  id: 501,
                  name: "Studio-Rig",
                  scopes: [],
                  capabilities: [],
                  repos: [],
                  byok_sync_consented: true,
                  online: true,
                  rtt_ms: 14,
                  policy_mode: "workspace",
                  last_seen_at: null,
                  revoked_at: null,
                  queued_tasks_count: 0,
                },
              ],
              total_count: 1,
              online_count: 1,
              queued_tasks_count: 0,
            };
          }
          if (method === "GET" && path.endsWith("/devices/501/plugins")) {
            return {
              device_id: 501,
              items: [
                {
                  plugin_id: "local-ast-slicer",
                  name: "Local AST Symbol Slicer",
                  version: "1.2.0",
                  description: "Extracts Python/TS function slices locally with 0 cloud repository upload.",
                  tools_count: 3,
                  tools: [{ name: "slice_symbol" }, { name: "trace_callers" }, { name: "check_invariants" }],
                  enabled: true,
                  workspace_scope: "D:/agent-interview",
                  approval_tier: "workspace",
                  zero_cloud_upload: true,
                },
              ],
            };
          }
          if (method === "PATCH" && path.endsWith("/devices/501/plugins/local-ast-slicer")) {
            patches.push({ path, body });
            return {
              plugin: {
                plugin_id: "local-ast-slicer",
                name: "Local AST Symbol Slicer",
                version: "1.2.0",
                tools_count: 3,
                tools: [{ name: "slice_symbol" }],
                enabled: body?.enabled ?? true,
                workspace_scope: body?.workspace_scope ?? "D:/agent-interview",
                approval_tier: body?.approval_tier ?? "workspace",
              },
            };
          }
          return undefined;
        },
      },
      async () => {
        let view: ReactTestRenderer | undefined;
        try {
          await act(async () => {
            view = create(React.createElement(MemoryRouter, null, React.createElement(PluginsAndEdgeCenter)));
          });
          await flushMicrotasks();

          const consoleEl = view!.root.findByProps({ "data-testid": "tier-c-plugins-console" });
          const fullText = collectText(view!.toJSON());
          const templateText = collectText(view!.root.findByProps({ "data-testid": "tier-b-pack-panel" }));
          assert.match(templateText, /AI 工程求职包/);
          assert.match(templateText, /模板预览/);
          assert.doesNotMatch(templateText, /当前使用/);
          assert.doesNotMatch(fullText, /management-consulting/i, "Must not promote management-consulting in catalog");
          assert.match(collectText(consoleEl), /Local AST Symbol Slicer/);
          assert.match(collectText(consoleEl), /源码留在本地/);
          assert.doesNotMatch(fullText, /TIER B|TIER C|403 物理拒止|台式机/);

          // D1A keeps the manifest visible while freezing new execution controls.
          assert.equal(view!.root.findByProps({ "data-testid": "plugin-tier-toggle-local-ast-slicer" }).props.disabled, true);
          assert.equal(view!.root.findByProps({ "data-testid": "plugin-enable-toggle-local-ast-slicer" }).props.disabled, true);
          for (const action of ["plugin-tier-toggle", "plugin-enable-toggle", "plugin-scope-save"]) {
            const control = view!.root.findByProps({ "data-testid": action + "-local-ast-slicer" });
            assert.equal(control.props.disabled, true);
            assert.equal(control.props.onClick, undefined, action + " has no write handler");
          }
          const scope = view!.root.findByProps({ "data-testid": "plugin-scope-input-local-ast-slicer" });
          assert.equal(scope.props.value, "D:/agent-interview");
          assert.equal(scope.props.disabled, true);
          assert.equal(scope.props.onChange, undefined);
          assert.equal(view!.root.findByProps({ "id": "ib-plugin-enable-local-ast-slicer" }).props.onChange, undefined);
          assert.equal(view!.root.findByProps({ "data-testid": "nl-skill-apply-btn" }).props.onClick, undefined);
          assert.equal(patches.length, 0);
        } finally {
          if (view) await act(async () => view!.unmount());
        }
      },
    );
  });

  test("5. VoiceCallPod opaque stage & blind veil, Pyodide WASM 0-byte runner, mobile 0-code-editor rule, and TwinProfile degraded_no_llm banner", async () => {
    // Mobile practice keeps captions readable by default. Hiding captions is opt-in.
    await withMockWorkspaceEnv({ mobile: true, handleApi: ({ path }) => {
      if (path.endsWith("/voice-mock/current")) return {
        ok: true, session_id: 42, status: "active", interviewer_text: "请口述你如何实现幂等？",
        state: { version: 0, duration_minutes: 15, elapsed_seconds: 0, current_question_index: 0, question_count: 3 },
      };
      return {};
    } }, async () => {
      let podView: ReactTestRenderer | undefined;
      let mobileEditor: ReactTestRenderer | undefined;
      try {
        await act(async () => {
          podView = create(React.createElement(MemoryRouter, null, React.createElement(VoiceCallPod)));
        });
        await flushMicrotasks();
        const podRoot = podView!.root.findByProps({ "data-testid": "voice-call-pod" });
        assert.equal(podView!.root.findAllByType("textarea").length, 0);
        assert.equal(podRoot.findAllByProps({ "data-testid": "voice-pod-exhibit-card" }).length, 0);
        assert.match(collectText(podRoot), /如何实现幂等/);
        const veil = podRoot.findByProps({ "data-testid": "voice-pod-subtitle-box" });
        assert.equal(veil.props["data-blurred"], "false");
        await act(async () => {
          podRoot.findByProps({ "data-testid": "voice-pod-veil-toggle" }).props.onClick();
        });
        assert.equal(veil.props["data-blurred"], "true");
        assert.doesNotMatch(collectText(veil), /如何实现幂等/);

        // Verify CodeEditor on <=768px mobile renders 0 textareas / 0 CodeMirror
        let codeWithNote = "";
        await act(async () => {
          mobileEditor = create(
            React.createElement(CodeEditor, {
              value: "function solve(nums) {}",
              onChange: (v: string) => { codeWithNote = v; },
              language: "typescript",
              onLanguageChange: () => undefined,
            }),
          );
        });
        assert.ok(mobileEditor!.root.findByProps({ "data-testid": "mobile-spoken-reasoning-only" }));
        assert.equal(mobileEditor!.root.findAllByType("textarea").length, 0, "Mobile CodeEditor must render 0 textareas");
        const field = mobileEditor!.root.findByType("input");
        await act(async () => field.props.onChange({ target: { value: "  O(n)  " } }));
        await act(async () => field.props.onKeyDown({
          key: "Enter", nativeEvent: { isComposing: true }, preventDefault() {},
        }));
        assert.equal(codeWithNote, "", "confirming an IME candidate must not save a note");
        await act(async () => field.props.onKeyDown({
          key: "Enter", nativeEvent: { isComposing: false }, preventDefault() {},
        }));
        assert.equal(codeWithNote, "function solve(nums) {}\n// O(n)\n");
        assert.equal(field.props.value, "");
        await act(async () => field.props.onChange({ target: { value: "empty input" } }));
        await act(async () => mobileEditor!.root.findByType("button").props.onClick());
        assert.equal(codeWithNote, "function solve(nums) {}\n// empty input\n");
      } finally {
        if (podView) await act(async () => podView!.unmount());
        if (mobileEditor) await act(async () => mobileEditor!.unmount());
      }
    });

    // Component-only environments must report not executed, never fabricate a runtime pass.
    await withMockWorkspaceEnv({ mobile: false }, async ({ calls }) => {
      let desktopEditor: ReactTestRenderer | undefined;
      try {
        await act(async () => {
          desktopEditor = create(
            React.createElement(CodeEditor, {
              value: "def rate_limit(qps: int) -> int:\n    print('sliding_window_ok=True')\n    return qps\n",
              onChange: () => undefined,
              language: "python",
              onLanguageChange: () => undefined,
            }),
          );
        });

        const callsBefore = calls.length;
        const runBtn = desktopEditor!.root.findByProps({ "data-testid": "pyodide-wasm-run-btn" });
        await act(async () => {
          await runBtn.props.onClick();
        });
        await flushMicrotasks();

        assert.equal(calls.length, callsBefore, "Pyodide WASM execution must send 0 bytes over HTTP");
        const wasmOut = desktopEditor!.root.findByProps({ "data-testid": "pyodide-wasm-output" });
        assert.equal(wasmOut.props["data-wasm-mode"], "not_executed");
        assert.match(collectText(wasmOut), /代码未执行/);
        assert.doesNotMatch(collectText(wasmOut), /sliding_window_ok=True/);
      } finally {
        if (desktopEditor) await act(async () => desktopEditor!.unmount());
      }
    });

    // 5C: TwinProfile renders explicit degraded_no_llm warning banner, humanizes raw enums, and switches 1/3/10m spoken narratives
    await withMockWorkspaceEnv({ mobile: false }, async () => {
      const degradedTwin: TwinProfileData = {
        needs_cold_start: false,
        token_count: 512,
        generation_mode: "degraded_no_llm",
        degraded: true,
        degraded_reason: "NO_ACTIVE_LLM_CREDENTIALS",
        answerability_rate: 86,
        narratives: {
          project_name: "CareerPilot Agent Engine",
          pitch_1m: "1分钟破冰：基于 Hybrid RAG 与 Outbox 状态机构建零上云面试引擎。",
          narrative_3m: "3分钟主干：拆解 HNSW iterative_scan 召回补偿与双评委盲评隔离。",
          deep_dive_10m: "10分钟深挖：复盘跨端 WSS 配对与并发幂等锁演进。",
          evidence_refs: ["server/app/interview/outbox.py:L18-L62"],
          generation_mode: "degraded_no_llm",
          degraded: true,
        },
        blocks: {
          target_focus: ["目标岗位: ai_agent_engineer · senior_3_5"],
          project_chips: ["agent-engine (answerability 86%): Outbox 幂等投递 [code_ast]"],
          combat_power: ["Hybrid RAG L4"],
          pinned_habits: [],
        },
        facts: [
          { id: 1, content: "Outbox CAS 更新防止重复扣费", source: "code_ast" },
          { id: 2, content: "生产峰值并发 450 QPS", source: "user_statement" },
        ],
        habits: [],
      };

      let twinView: ReactTestRenderer | undefined;
      try {
        await act(async () => {
          twinView = create(
            React.createElement(
              MemoryRouter,
              null,
              React.createElement(TwinProfile, { initialProfile: degradedTwin, language: "zh-CN" }),
            ),
          );
        });
        await flushMicrotasks();

        const banner = twinView!.root.findByProps({ "data-testid": "twin-degraded-no-llm-banner" });
        assert.match(collectText(banner), /尚未配置模型/);
        assert.match(collectText(banner), /连接模型后才能生成分析。已有资料仍可查看/);
        assert.doesNotMatch(collectText(banner), /网关暂时不可达|额度受限/);
        const byokLink = twinView!.root.findByProps({ "data-testid": "twin-degraded-no-llm-banner-byok-link" });
        assert.equal(byokLink.props.to, "/settings?tab=models");

        const twinText = collectText(twinView!.toJSON());
        assert.match(twinText, /社招 3-5 年/);
        assert.doesNotMatch(twinText, /\bsenior_3_5\b/);
        assert.doesNotMatch(twinText, /\bcode_ast\b/);
        assert.doesNotMatch(twinText, /\buser_statement\b/);

        await act(async () => {
          twinView!.root.findByProps({ "data-testid": "twin-tab-memory" }).props.onClick();
        });
        const memoryText = collectText(twinView!.toJSON());
        assert.match(memoryText, /\[代码实证\]/);
        assert.match(memoryText, /\[本人口述\]/);
        assert.doesNotMatch(memoryText, /\bcode_ast\b|\buser_statement\b|\bAI_AUTO\b/);

        await act(async () => {
          twinView!.root.findByProps({ "data-testid": "twin-tab-projects" }).props.onClick();
        });
        await act(async () => {
          twinView!.root.findByProps({ "data-testid": "twin-narrative-tab-3m" }).props.onClick();
        });
        assert.match(
          collectText(twinView!.root.findByProps({ "data-testid": "twin-narrative-active-body" })),
          /3分钟主干/,
        );
      } finally {
        if (twinView) await act(async () => twinView!.unmount());
      }
    });
  });

  test("6. Slice 2 Airy Console Craft: hides raw ProjectCard/Memory hash IDs behind progressive disclosure, stamps carved seal & doodles, and enforces zero 台式机 / HUB / TIER labels", async () => {
    await withMockWorkspaceEnv({ mobile: false }, async () => {
      const groundedTwin: TwinProfileData = {
        needs_cold_start: false,
        token_count: 680,
        generation_mode: "llm",
        degraded: false,
        model_id: "deepseek-v4-flash",
        tokens_used: 412,
        answerability_rate: 93,
        narratives: {
          project_name: "agent-harness",
          pitch_1m: "1分钟破冰：单条出站 WebSocket 隧道按需读取本地符号切片。",
          narrative_3m: "3分钟主干：顶层固定单一网关工具，长对话缓存命中率稳定在 94%。",
          deep_dive_10m: "10分钟深挖：Outbox CAS 幂等与离线回退演进。",
          evidence_refs: [
            "ProjectCard:card_de167a9f1288",
            "card_de167c3ea247414c#summary",
            "card_de167c3ea247414c#weak",
            "#weak:2",
            "Memory:18",
            "server/app/interview/ws_hub.py:L142",
          ],
          generation_mode: "llm",
          degraded: false,
        },
        blocks: {
          target_focus: ["目标岗位: ai_agent_engineer · senior_3_5 | Track: ai-engineering"],
          project_chips: ["agent-harness: card_de167a9f1288#summary 实测支撑 [code_ast]"],
          combat_power: ["Prefix KV Cache 94%"],
          pinned_habits: [],
        },
        facts: [
          { id: 1, content: "出站 WSS 往返延迟 18ms", source: "code_ast" },
          { id: 2, content: "Memory:18 记录口述峰值并发", source: "user_statement" },
        ],
        habits: [],
      };

      let twinView: ReactTestRenderer | undefined;
      try {
        await act(async () => {
          twinView = create(
            React.createElement(
              MemoryRouter,
              null,
              React.createElement(TwinProfile, { initialProfile: groundedTwin, language: "zh-CN" }),
            ),
          );
        });
        await flushMicrotasks();

        const defaultText = collectText(twinView!.toJSON());
        assert.doesNotMatch(defaultText, /card_de167|#weak|#summary/i, "Raw card hash IDs must never appear");
        assert.doesNotMatch(defaultText, /\bMemory:18\b/i, "Raw Memory numeric IDs must never appear");
        assert.doesNotMatch(defaultText, /HUB 03|台式机|Track:\s*ai-engineering/);
        assert.ok(twinView!.root.findByProps({ "data-testid": "twin-compass-doodle" }));
        assert.equal(twinView!.root.findAllByProps({ "data-testid": "twin-carved-code-seal" }).length, 0);

        await act(async () => {
          twinView!.root.findByProps({ "data-testid": "twin-tab-projects" }).props.onClick();
        });
        const pill = twinView!.root.findByProps({ "data-testid": "twin-evidence-disclosure-pill" });
        assert.match(collectText(pill), /记录的来源引用（未经独立核实）/);

        const expandedList = twinView!.root.findByProps({
          "data-testid": "twin-evidence-disclosure-pill-list",
        });
        const expandedText = collectText(expandedList);
        assert.match(expandedText, /项目卡材料/);
        assert.match(expandedText, /历史记忆记录/);
        assert.match(expandedText, /ws_hub\.py:L142/);
        assert.doesNotMatch(expandedText, /card_de167|#weak|#summary|Memory:18/i);
      } finally {
        if (twinView) await act(async () => twinView!.unmount());
      }
    });
  });
}
