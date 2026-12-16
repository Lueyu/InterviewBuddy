import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider } from "react-router-dom";

import { runtimeApi } from "../src/api/runtime.ts";
import { podcastApi } from "../src/api/podcasts.ts";
import { StorageQuotaCard } from "../src/interview/settings/StorageQuotaCard.tsx";
import { AppQueryProvider, createAppQueryClient } from "../src/query/client.tsx";
import { queryKeys } from "../src/query/keys.ts";
import { EpisodeList } from "../src/podcasts/library/EpisodeList.tsx";
import { AppStateProvider } from "../src/components/AppState.tsx";
import { AuthGate, WorkspaceSessionContext } from "../src/interview/auth/AuthGate.tsx";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";
import { OnboardingWizard } from "../src/interview/onboarding/OnboardingWizard.tsx";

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
    setItem: (k, v) => {
      map.set(k, String(v));
    },
    removeItem: (k) => {
      map.delete(k);
    },
    clear: () => {
      map.clear();
    },
  };
}

function setupBrowserEnv(pathname = "/onboarding") {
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
    location: { origin: "http://localhost:5173", pathname, search: "" },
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

  return () => {
    for (const [k, desc] of Object.entries(prevDescriptors)) {
      if (desc) Object.defineProperty(globalThis, k, desc);
      else delete globalThis[k];
    }
  };
}

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function flushMicrotasks() {
  await Promise.resolve();
  await Promise.resolve();
  await new Promise((r) => setTimeout(r, 0));
}

test("runtimeApi + StorageQuotaCard renders 300MB breakdown and archives sessions", async (t) => {
  const restore = setupBrowserEnv("/settings");
  let renderer;
  const client = createAppQueryClient();
  t.after(async () => { await act(async () => renderer?.unmount()); client.clear(); });
  t.after(restore);

  const calls = [];
  let quotaState = {
    workspace_id: 1,
    quota_bytes: 300 * 1024 * 1024,
    used_bytes: 120 * 1024 * 1024,
    remaining_bytes: 180 * 1024 * 1024,
    usage_pct: 40.0,
    exceeded: false,
    breakdown: {
      knowledge_documents: 40 * 1024 * 1024,
      search_chunks: 50 * 1024 * 1024,
      study_messages: 18 * 1024 * 1024,
      memories: 2 * 1024 * 1024,
      podcasts: 4 * 1024 * 1024,
      projects: 6 * 1024 * 1024,
    },
    guidance: [],
  };

  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    const method = (init.method || "GET").toUpperCase();
    calls.push({ url: raw, method, body: init.body });
    if (raw.includes("/runtime/capabilities")) {
      return jsonResponse({
        topology: "cloud",
        require_account: true,
        demo_readonly: true,
        spend_fuse_tripped: false,
        paired_device_ids: [],
      });
    }
    if (raw.includes("/runtime/storage-quota/archive-sessions") && method === "POST") {
      quotaState = {
        ...quotaState,
        used_bytes: 102 * 1024 * 1024,
        remaining_bytes: 198 * 1024 * 1024,
        usage_pct: 34.0,
        breakdown: { ...quotaState.breakdown, study_messages: 0 },
      };
      return jsonResponse({
        archived_sessions_count: 3,
        deleted_messages_count: 42,
        freed_bytes: 18 * 1024 * 1024,
        preserved_memories_count: 9,
        preserved_summaries_count: 3,
      });
    }
    if (raw.includes("/runtime/storage-quota")) {
      return jsonResponse(quotaState);
    }
    return jsonResponse({});
  };

  const caps = await runtimeApi.capabilities();
  assert.equal(caps.topology, "cloud");

  const snapshot = { id: 1, messages: [{ content: "old raw text" }] };
  client.setQueryData(queryKeys.chatSession(1), snapshot);
  await act(async () => {
    renderer = create(h(AppQueryProvider, { scopeKey: "archive", client }, h(StorageQuotaCard)));
    await flushMicrotasks();
  });

  const renderedText = textContent(renderer.toJSON());
  assert.match(renderedText, /300/);
  assert.match(renderedText, /资料文档/);
  assert.match(renderedText, /归档/);
  const meter = renderer.root.findByProps({ role: "progressbar" });
  assert.equal(meter.props["aria-valuenow"], 40);

  const archiveBtn = renderer.root
    .findAllByType("button")
    .find((btn) => textContent(btn).includes("归档"));
  assert.ok(archiveBtn, "Expected archive sessions button");

  await act(async () => {
    archiveBtn.props.onClick();
    await flushMicrotasks();
  });

  const posts = () => calls.filter((c) => c.url.endsWith("/runtime/storage-quota/archive-sessions") && c.method === "POST");
  assert.equal(posts().length, 0, "Opening the dialog must not delete any messages");
  const dialog = () => renderer.root.findByProps({ role: "dialog" });
  assert.match(textContent(dialog()), /最近.*5.*会话/);
  assert.match(textContent(dialog()), /删除.*原始消息/);
  const clickAction = async (name) => {
    await act(async () => {
      dialog().findAllByType("button").find((btn) => textContent(btn) === name).props.onClick();
      await flushMicrotasks();
    });
  };
  await clickAction("取消");
  assert.equal(posts().length, 0);
  assert.deepEqual(client.getQueryData(queryKeys.chatSession(1)), snapshot);
  await act(async () => { archiveBtn.props.onClick(); });
  await clickAction("确认归档并删除原文");
  assert.equal(posts().length, 1);
  assert.deepEqual(JSON.parse(posts()[0].body), { keep_recent_sessions: 5, keep_recent_messages_per_session: 0 });
  assert.equal(client.getQueryData(queryKeys.chatSession(1)), undefined);
  assert.equal(renderer.root.findByProps({ role: "progressbar" }).props["aria-valuenow"], 34);
  const afterText = textContent(renderer.toJSON());
  assert.match(afterText, /已归档\s+3\s+个旧会话/);
});

test("EpisodeList renders expired audio badge and podcastApi.regenerateStream posts to regenerate-stream", async (t) => {
  const restore = setupBrowserEnv("/podcasts");
  t.after(restore);

  let streamCalled = false;
  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    if (raw.includes("/podcasts/episodes/77/regenerate-stream") && (init.method || "GET").toUpperCase() === "POST") {
      streamCalled = true;
      return new Response(new Uint8Array([0x49, 0x44, 0x33, 0x03, 0x00]), {
        status: 200,
        headers: { "Content-Type": "audio/mpeg" },
      });
    }
    return jsonResponse({});
  };

  const blob = await podcastApi.regenerateStream(77);
  assert.equal(streamCalled, true);
  assert.ok(blob.size > 0);

  let playedEpisode = null;
  let regeneratedEpisode = null;
  const renderer = create(
    h(EpisodeList, {
      episodes: [
        {
          id: 77,
          source_id: 10,
          question_id: 5,
          question_code: "Q-77",
          title: "Halfvec 与播客存储分离",
          topic: "RAG",
          source_type: "GENERATED",
          language: "zh",
          part: 1,
          status: "ready",
          duration_seconds: 120,
          position_seconds: 0,
          familiarity: "unseen",
          error: null,
          audio_expired: true,
          audio_expires_at: "2026-11-01T00:00:00Z",
          tts_model: "tts-1",
          tts_voice: "alloy",
          cost_cny: 0.12,
        },
      ],
      selectedId: null,
      playing: false,
      regeneratingId: null,
      onPlay: (ep) => {
        playedEpisode = ep;
      },
      onRegenerate: (ep) => {
        regeneratedEpisode = ep;
      },
      onRemove: () => {},
    }),
  );

  const fullText = textContent(renderer.toJSON());
  assert.match(fullText, /音频已过期/);
  assert.doesNotMatch(fullText, /Q-77/);
  assert.match(fullText, /一键重新生成/);

  // Keep the topic and language readable without the internal source identifier.
  const smallTexts = renderer.root.findAllByType("small").map((node) => node.children.at(-1));
  assert.deepEqual(smallTexts, ["RAG · 中文"]);

  const regenBtn = renderer.root
    .findAllByType("button")
    .find((btn) => textContent(btn.props.children).includes("一键重新生成"));
  assert.ok(regenBtn, "Expected one-click regenerate button");
  regenBtn.props.onClick({ stopPropagation() {} });
  assert.equal(regeneratedEpisode?.id, 77);
  assert.equal(playedEpisode, null);
});

test("5-step OnboardingWizard walks Account -> Track -> Model -> Experience -> Optional Device Pair -> Launch Diagnosis", async (t) => {
  const restore = setupBrowserEnv("/onboarding");
  t.after(restore);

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
    account_registered: true,
    experience_imported: false,
    device_paired: false,
    pairing_code: null,
  };

  const makePayload = (completedItems = 0) => ({
    onboarding: onboardingState,
    workspace: {
      slug: "ws-alice",
      industry_key: "tech_ai",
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
    checklist: {
      total_count: 4,
      completed_count: completedItems,
      material_or_competency_checked: false,
      items: [],
    },
    demo_workspace_slug: "demo",
  });

  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    const method = (init.method || "GET").toUpperCase();
    if (raw.includes("/auth/providers")) {
      return jsonResponse({
        registration_enabled: true,
        has_any_account: true,
        require_account: true,
        demo_readonly: true,
        invite_code_enabled: true,
        invite_code_required: false,
        oauth: [],
        password_rules: { min_length: 8, max_length: 64, require_mixed_classes: true },
      });
    }
    if (raw.includes("/onboarding/state") && method === "GET") {
      return jsonResponse(makePayload(0));
    }
    if (raw.includes("/onboarding/state") && method === "PATCH") {
      const body = JSON.parse(String(init.body || "{}"));
      patchActions.push(body.action);
      if (body.action === "save_profile") {
        onboardingState = { ...onboardingState, focus_domains: body.focus_domains || [] };
      } else if (body.action === "mark_experience_imported") {
        onboardingState = { ...onboardingState, experience_imported: true };
      } else if (body.action === "init_device_pair") {
        onboardingState = { ...onboardingState, pairing_code: "482910", pairing: {
          pairing_code: "482910", expires_in_seconds: 600, byok_sync_consented: false,
          server_url: "https://training.example", cli_command: "interviewbuddy pair 482910 --server https://training.example",
        } };
      } else if (body.action === "skip_device_pair") {
        onboardingState = { ...onboardingState, device_paired: false };
      } else if (body.action === "complete_wizard") {
        onboardingState = { ...onboardingState, wizard_completed_at: "2026-12-10T16:00:00Z", should_show_wizard: false };
      }
      return jsonResponse(makePayload(1));
    }
    if (raw.includes("/onboarding/starter-pack") && method === "POST") {
      return jsonResponse({
        status: "ready",
        generated_count: 1,
        items: [{ id: 1, title: "首轮诊断示例题", skill_name: "RAG", difficulty: "L2", question_format: "code" }],
      });
    }
    return jsonResponse({});
  };

  let visitedPaths = [];
  const router = createMemoryRouter(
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
                canSignOut: true,
                signOut() {},
                account: { id: 1, username: "alice", display_name: "Alice" },
                isOwner: false,
                accountTier: "registered",
                isDeveloper: false,
                authMethod: "session",
                identities: [],
                activeWorkspace: "ws-alice",
                sessionNamespaceKey: "ws-alice",
                switchWorkspace() {},
                refreshSession: async () => {},
                requireAccount: true,
                demoReadonly: true,
              },
            },
            h(OnboardingProvider, null, h(OnboardingWizard)),
          ),
        ),
      },
      { path: "/chat", element: h("div", null, "CHAT_DEST") },
      { path: "/exam", element: h("div", null, "EXAM_DEST") },
    ],
    { initialEntries: ["/onboarding"] },
  );

  let renderer;
  await act(async () => {
    renderer = create(h(RouterProvider, { router }));
    await flushMicrotasks();
  });

  // Step 1 -> 2
  assert.match(textContent(renderer.toJSON()), /1 \/ 5/);
  const cta1 = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
  await act(async () => {
    cta1.props.onClick();
    await flushMicrotasks();
  });

  // Step 2 -> 3
  assert.match(textContent(renderer.toJSON()), /2 \/ 5/);
  const cta2 = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
  await act(async () => {
    await cta2.props.onClick();
    await flushMicrotasks();
  });

  // Step 3 -> 4
  assert.match(textContent(renderer.toJSON()), /3 \/ 5/);
  const cta3 = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
  await act(async () => {
    cta3.props.onClick();
    await flushMicrotasks();
  });

  // Step 4 -> 5
  assert.match(textContent(renderer.toJSON()), /4 \/ 5/);
  const cta4 = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
  await act(async () => {
    await cta4.props.onClick();
    await flushMicrotasks();
  });

  // Step 5: Optional Device Connection with 6-digit code & CLI command
  assert.match(textContent(renderer.toJSON()), /5 \/ 5/);
  assert.match(textContent(renderer.toJSON()), /482910/);
  assert.match(textContent(renderer.toJSON()), /interviewbuddy pair 482910 --server https:\/\/training\.example/);
  assert.match(textContent(renderer.toJSON()), /interviewbuddy daemon start/);
  assert.doesNotMatch(textContent(renderer.toJSON()), /pip install interviewbuddy-cli/);
  assert.match(textContent(renderer.toJSON()), /interviewbuddy/);

  const cta5 = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
  await act(async () => {
    await cta5.props.onClick();
    await flushMicrotasks();
  });

  assert.ok(patchActions.includes("save_profile"));
  assert.ok(patchActions.includes("init_device_pair"));
  assert.ok(patchActions.includes("complete_wizard"));
});

test("AuthGate blocks obsolete unauthenticated demo responses even with a cookie hint", async (t) => {
  const restore = setupBrowserEnv("/chat");
  t.after(restore);

  globalThis.fetch = async (url) => {
    const raw = String(url);
    if (raw.includes("/auth/providers")) {
      return jsonResponse({
        session_cookie_present: true,
        registration_enabled: true,
        has_any_account: true,
        require_account: true,
        demo_readonly: true,
        invite_code_enabled: true,
        invite_code_required: false,
        oauth: [],
        password_rules: { min_length: 8, max_length: 64, require_mixed_classes: true },
      });
    }
    if (raw.includes("/auth/me")) {
      return jsonResponse({
        authenticated: false,
        auth_method: "none",
        is_owner: false,
        account: null,
        workspace: { slug: "demo", kind: "demo", title: "Demo 体验工作区" },
        identities: [],
        require_account: true,
        demo_readonly: true,
      });
    }
    return jsonResponse({});
  };

  let renderer;
  await act(async () => {
    renderer = create(
      h(
        AppStateProvider,
        null,
        h(
          AuthGate,
          null,
          h("div", { "data-testid": "demo-child" }, "DEMO_WORKSPACE_CONTENT"),
        ),
      ),
    );
    await flushMicrotasks();
  });

  const renderedText = textContent(renderer.toJSON());
  assert.doesNotMatch(renderedText, /DEMO_WORKSPACE_CONTENT/);
  assert.match(renderedText, /无法验证登录状态|Could not verify your session/);
  assert.equal(renderer.root.findAllByType("form").length, 1);
  assert.doesNotMatch(renderedText, /只读体验/);
  await act(async () => renderer.unmount());
});
