import { beginCookieWorkspace, clearLocalSession, switchLocalWorkspace } from "../src/api/localTransport.ts";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { createElement as h, StrictMode } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { authApi } from "../src/api/auth.ts";
import { knowledgeApi } from "../src/api/knowledge.ts";
import { setLocale } from "../src/i18n.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import Library from "../src/interview/library/Library.tsx";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";
import { OnboardingWizard } from "../src/interview/onboarding/OnboardingWizard.tsx";
import {
  clearLocalByokVault,
  encodeLocalByokHeader,
  readLocalByokVault,
  saveLocalAsr,
  saveLocalLlm,
  saveLocalLlmCandidate,
  saveLocalTts,
} from "../src/interview/settings/localByokVault.ts";
import {
  resetLegacyByokSyncMarkersForTest,
  useAutoSyncLegacyByokToCloud,
} from "../src/interview/settings/cloudByokSync.ts";
import { LocalModelSetupPanel } from "../src/interview/settings/ModelsRegistryPanel.tsx";
import { PluginsAndEdgeCenter } from "../src/interview/settings/PluginsAndEdgeCenter.tsx";
import { VoiceModelSection } from "../src/interview/settings/VoiceModelSection.tsx";
import {
  PODCAST_OFFLINE_CACHE_NAME,
  resolvePodcastPlaybackTier,
} from "../src/podcasts/library/model.ts";
import PublicLandingPage from "../src/public/PublicLandingPage.tsx";

function createMemoryStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };
}

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ").replace(/\s+/g, " ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

async function flush(turns = 5) {
  for (let i = 0; i < turns; i += 1) {
    await act(async () => {
      await new Promise((resolve) => setImmediate(resolve));
    });
  }
}

const mountedByTest = new WeakMap();

function trackView(t, view) {
  const list = mountedByTest.get(t);
  if (list) list.push(view);
  return view;
}

function setupBrowserEnv(t, { mobile = false, clipboard = null, caches = null } = {}) {
  const keys = [
    "window",
    "document",
    "navigator",
    "localStorage",
    "sessionStorage",
    "caches",
    "fetch",
  ];
  const saved = new Map(keys.map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const nav = {
    language: "zh-CN",
    languages: ["zh-CN"],
    userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    clipboard,
  };
  const win = Object.assign(new EventTarget(), {
    innerWidth: mobile ? 390 : 1440,
    innerHeight: mobile ? 844 : 900,
    localStorage,
    sessionStorage,
    navigator: nav,
    location: { origin: "https://ib.test", pathname: "/library", search: "", hash: "" },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    matchMedia: (q) =>
      Object.assign(new EventTarget(), {
        media: q,
        matches: q.includes("max-width: 768px") ? mobile : false,
        addEventListener() {},
        removeEventListener() {},
      }),
  });
  const doc = {
    documentElement: { dataset: {}, lang: "zh-CN", style: {} },
    querySelector: () => null,
  };

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "navigator", { value: nav, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  if (caches !== null) {
    Object.defineProperty(globalThis, "caches", { value: caches, configurable: true, writable: true });
  } else {
    delete globalThis.caches;
  }

  if (!mountedByTest.has(t)) {
    mountedByTest.set(t, []);
  }
  t.after(async () => {
    const views = mountedByTest.get(t) ?? [];
    mountedByTest.set(t, []);
    for (const view of views) {
      await act(async () => view.unmount());
    }
    clearLocalSession();
    setLocale("zh-CN");
    for (const [k, desc] of saved.entries()) {
      if (desc) Object.defineProperty(globalThis, k, desc);
      else delete globalThis[k];
    }
  });
  return { win, localStorage, sessionStorage };
}

function mockLibraryReads(
  t,
  { notes = [], projects = [], sets = [], episodes = [], ttsConfigured = false, scriptText = "面试官老陈：口播草稿片段" } = {},
) {
  const sources = [
    ...notes.map((n) => ({
      source_id: `NOTE-${n.id}`,
      kind: "note",
      title: n.title || `学习笔记 #${n.id}`,
      updated_at: n.updated_at ? String(n.updated_at).slice(0, 10) : "",
      to: `/library/materials?note=${n.id}`,
    })),
    ...projects.map((p) => ({
      source_id: `PROJ-${p.id}`,
      kind: "project",
      title: p.name || `项目 #${p.id}`,
      updated_at: String(p.last_scanned_at || p.updated_at || "").slice(0, 10),
      to: "/library/projects",
    })),
    ...sets.map((s) => ({
      source_id: `SET-${s.id}`,
      kind: "set",
      title: s.title || s.project_name || `面经合集 ${s.id}`,
      updated_at: "",
      to: "/library/notes",
    })),
  ];
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: {
      uploaded_file: 0,
      library_note: notes.length,
      library_question: 0,
      library_interview_set: sets.length,
      project_dossier: projects.length,
      jd_source: 0,
    },
    total_ready: notes.length + sets.length + projects.length,
  }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/library/summary") {
      return {
        counts: {
          memory: 0,
          core_memory: 0,
          projects: projects.length,
          questions: 0,
          admitted_notes: 0,
          interview_sets: sets.length,
          notes: sets.length,
          study_notes: notes.length,
          podcasts_previewable: episodes.length,
          materials: notes.length + episodes.length,
          history: 0,
        },
        recent_note_titles: notes.slice(0, 2).map((n) => n.title),
        sources,
        audio_capabilities: { tts_configured: ttsConfigured, asr_configured: false },
        podcasts: { episodes, playlists: [] },
      };
    }
    if (reqPath === "/audio/capabilities") return { tts_configured: ttsConfigured };
    if (reqPath === "/memory") return { items: [] };
    if (reqPath === "/projects") return { items: projects };
    if (reqPath === "/bank?limit=1") return { total: 0 };
    if (reqPath === "/bank/curation/admitted") return { items: [], total: 0 };
    if (reqPath === "/bank/interview-sets") return { items: sets };
    if (reqPath === "/study/notes") return { items: notes };
    if (reqPath === "/podcasts") return { episodes, playlists: [] };
    if (reqPath === "/exams/history") return { total_count: 0, history: [] };
    if (reqPath.endsWith("/script")) return { title: "Draft", script: scriptText };
    return { items: [] };
  });
}

async function mountLibrary(t, route = "/library") {
  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        {
          initialEntries: [route],
          future: { v7_startTransition: true, v7_relativeSplatPath: true },
        },
        h(
          WorkspaceSessionProviderForTest,
          { isOwner: false, isDeveloper: false, accountTier: "standard" },
          h(Routes, null, h(Route, { path: "/library/:section?", element: h(Library) })),
        ),
      ),
    );
  });
  await flush();
  return trackView(t, view);
}

// ============================================================================
// IB-16: Traceable Sources (Empty, Project-Only, Same-Prefix Notes, Keyboard, EN)
// ============================================================================

test("Mobile library offers 4-pillar Bento hub with direct asset tiles, wrong book, dreaming, and starter pack trigger", async (t) => {
  setupBrowserEnv(t, { mobile: true });
  mockLibraryReads(t, { projects: [{ id: 706, name: "Gateway Notes" }] });
  const view = await mountLibrary(t);
  const text = collectText(view.toJSON());
  assert.match(text, /资料库/);
  assert.match(text, /参考文档/);
  assert.match(text, /项目档案/);
  assert.match(text, /收藏 JD/);
  assert.match(text, /复习笔记/);
  assert.match(text, /错题本/);
  assert.match(text, /夜间整理/);
  assert.match(text, /播客/);
  assert.doesNotMatch(text, /4 项|5-8m|高频追问防线|生成首期讲稿/);
  const pack = view.root.findByProps({ "data-testid": "bento-generate-starter-btn" });
  assert.equal(typeof pack?.props.onClick, "function", "mobile can request the same starter pack");
  assert.equal(pack.props.disabled, false);
  const projectTile = view.root.findByProps({ "data-testid": "bento-asset-projects" });
  assert.equal(projectTile.props.to, "/library/projects");
  assert.match(collectText(projectTile), /1/);
  const composeLink = view.root.findByProps({ "data-testid": "bento-podcast-compose-link" });
  assert.equal(composeLink.props.to, "/library/podcasts?compose=1");
});

test("IB-16: Empty library podcasts composer shows honest empty state with import CTAs and zero fake causal graph nodes", async (t) => {
  setupBrowserEnv(t);
  mockLibraryReads(t, { notes: [], projects: [], sets: [], episodes: [] });
  const view = await mountLibrary(t, "/library/podcasts?compose=1");

  assert.equal(view.root.findAllByProps({ "data-testid": "library-knowledge-graph" }).length, 0);
  assert.ok(view.root.findByProps({ "data-testid": "library-source-list" }));
  assert.ok(view.root.findByProps({ "data-testid": "library-source-empty" }));

  const text = collectText(view.toJSON());
  assert.doesNotMatch(text, /Hybrid RAG 检索|Outbox 幂等状态机|Judge-v2 双评委盲评|Edge-WSS 零上云切片|示例节点/);
  assert.match(text, /导入/);
});

test("IB-16: Project-only library lists PROJ-{id} honestly without claiming personal notes or graph", async (t) => {
  setupBrowserEnv(t);
  mockLibraryReads(t, {
    notes: [],
    projects: [{ id: 7, name: "Agent Gateway Router", last_scanned_at: "2026-12-14T08:00:00Z" }],
    sets: [],
  });
  const view = await mountLibrary(t, "/library/podcasts?compose=1");

  assert.ok(view.root.findByProps({ "data-testid": "library-source-project-only-note" }));
  const projBtn = view.root.findByProps({ "data-testid": "library-source-item-PROJ-7" });
  assert.equal(projBtn.type, "button");
  assert.match(collectText(projBtn), /PROJ-7/);
  assert.match(collectText(projBtn), /Agent Gateway Router/);
  const link = view.root.findByProps({ "data-testid": "library-source-link-PROJ-7" });
  assert.equal(link.props.to, "/library/projects");
});

test("IB-16: Identical 12-char prefix notes stay distinct by full title & NOTE-{id}, support keyboard selection, and leak zero Chinese in EN locale", async (t) => {
  setupBrowserEnv(t);
  const noteA = { id: 101, title: "RAG 混合检索架构升级方案 — RRF 与过滤补偿（第 1 篇）", updated_at: "2026-12-12T10:00:00Z" };
  const noteB = { id: 102, title: "RAG 混合检索架构升级方案 — 跨空间隔离与拒答（第 2 篇）", updated_at: "2026-12-13T10:00:00Z" };
  const set1 = { id: "s9", import_id: 9, title: "字节 AI Agent 一面真题", project_name: "Agent" };
  mockLibraryReads(t, { notes: [noteA, noteB], projects: [], sets: [set1] });

  const view = await mountLibrary(t, "/library/podcasts?compose=1");

  const btnA = view.root.findByProps({ "data-testid": "library-source-item-NOTE-101" });
  const btnB = view.root.findByProps({ "data-testid": "library-source-item-NOTE-102" });
  const btnSet = view.root.findByProps({ "data-testid": "library-source-item-SET-s9" });
  assert.equal(btnA.type, "button");
  assert.equal(btnB.type, "button");
  assert.equal(btnSet.type, "button");
  assert.match(collectText(btnA), /NOTE-101/);
  assert.match(collectText(btnA), /RRF 与过滤补偿/);
  assert.match(collectText(btnB), /NOTE-102/);
  assert.match(collectText(btnB), /跨空间隔离与拒答/);
  assert.equal(view.root.findByProps({ "data-testid": "library-source-link-NOTE-101" }).props.to, "/library/materials?note=101");
  assert.equal(view.root.findByProps({ "data-testid": "library-source-link-NOTE-102" }).props.to, "/library/materials?note=102");

  // Keyboard ArrowDown moves selection from NOTE-101 to NOTE-102 and updates editable topic input
  assert.equal(btnA.props["aria-pressed"], true);
  await act(async () => {
    btnA.props.onKeyDown({ key: "ArrowDown", preventDefault() {} });
  });
  assert.equal(view.root.findByProps({ "data-testid": "library-source-item-NOTE-102" }).props["aria-pressed"], true);
  assert.match(collectText(view.root.findByProps({ "data-testid": "commute-selected-source" })), /NOTE-102/);
  assert.equal(
    view.root.findByProps({ "data-testid": "commute-topic-input" }).props.value,
    noteB.title,
  );

  // English locale must have ZERO leaked Chinese characters in Library chrome & copy
  setLocale("en");
  mockLibraryReads(t, {
    notes: [{ id: 201, title: "Hybrid RAG Architecture Note", updated_at: "2026-12-13T10:00:00Z" }],
    projects: [{ id: 202, name: "Edge Tunnel Service" }],
    sets: [{ id: "en-1", import_id: 1, title: "Senior Agent Loop Set", project_name: "Agent" }],
    scriptText: "Interviewer: Walk through your hybrid retrieval fallback budget.",
    episodes: [
      {
        id: 50,
        source_id: 50,
        question_id: 1,
        question_code: "Q-1",
        title: "Hybrid RAG Deep Dive",
        topic: "RAG",
        part: 1,
        status: "draft",
        duration_seconds: 0,
        position_seconds: 0,
        familiarity: "unmarked",
        error: null,
      },
    ],
  });
  const enView = await mountLibrary(t);
  const enText = collectText(enView.toJSON());
  assert.doesNotMatch(enText, /[\u4e00-\u9fff]/, `Found leaked Chinese in English Library: ${enText}`);
});

// ============================================================================
// IB-17: Strict 4-State Podcast UI & Explicit Bank-Save Confirmation Gate
// ============================================================================

test("IB-17: Podcast 4-state badges strictly distinguish Draft, Synthesizing, Playable Online, and Cached Offline", async (t) => {
  const cachedIds = new Set([4]);
  const fakeCaches = {
    open: async (name) => {
      assert.equal(name, PODCAST_OFFLINE_CACHE_NAME);
      return {
        match: async (url) => {
          for (const id of cachedIds) {
            if (String(url).includes(`/episodes/${id}/audio`)) return new Response("mp3");
          }
          return undefined;
        },
      };
    },
  };
  setupBrowserEnv(t, { caches: fakeCaches });

  assert.equal(resolvePodcastPlaybackTier({ status: "draft" }).labelZh, "讲稿草稿");
  assert.equal(resolvePodcastPlaybackTier({ status: "synthesizing" }).labelZh, "音频合成中");
  assert.equal(resolvePodcastPlaybackTier({ status: "ready", audio_expired: false }, { offlineCached: false }).labelZh, "云端可播");
  assert.equal(resolvePodcastPlaybackTier({ status: "ready", audio_expired: false }, { offlineCached: true }).labelZh, "本机已缓存");

  const cases = [
    {
      ep: { id: 1, source_id: 1, question_id: 1, question_code: "Q-1", title: "草稿集", topic: "RAG", part: 1, status: "draft", duration_seconds: 0, position_seconds: 0, familiarity: "unmarked", error: null },
      expected: "讲稿草稿",
    },
    {
      ep: { id: 2, source_id: 2, question_id: 2, question_code: "Q-2", title: "合成集", topic: "Agent", part: 1, status: "synthesizing", duration_seconds: 0, position_seconds: 0, familiarity: "unmarked", error: null },
      expected: "音频合成中",
    },
    {
      ep: { id: 3, source_id: 3, question_id: 3, question_code: "Q-3", title: "云端集", topic: "KV", part: 1, status: "ready", audio_expired: false, duration_seconds: 180, position_seconds: 0, familiarity: "unmarked", error: null },
      expected: "云端可播",
    },
    {
      ep: { id: 4, source_id: 4, question_id: 4, question_code: "Q-4", title: "离线集", topic: "Memory", part: 1, status: "ready", audio_expired: false, duration_seconds: 210, position_seconds: 0, familiarity: "unmarked", error: null },
      expected: "本机已缓存",
    },
  ];
  for (const c of cases) {
    mockLibraryReads(t, { episodes: [c.ep], ttsConfigured: false });
    const view = await mountLibrary(t);
    assert.equal(collectText(view.root.findByProps({ "data-testid": `podcast-tier-badge-${c.ep.id}` })).trim(), c.expected);
    assert.doesNotMatch(collectText(view.toJSON()), /可随时离线收听/);
  }
});

test("IB-17: browsing the library does not mark an unseen transcript as exposed", async (t) => {
  setupBrowserEnv(t);
  const draft = {
    id: 35, source_id: 35, question_id: 1, question_code: "Q-1", title: "异步重试",
    topic: "消息队列", part: 1, status: "draft", duration_seconds: 0, position_seconds: 0,
  };
  mockLibraryReads(t, { episodes: [draft], scriptText: "A_B > C\n\n不丢失 **示例**" });
  const view = await mountLibrary(t);
  const reads = () => api.get.mock.calls.filter(({ arguments: [url] }) => url.endsWith("/script")).length;
  assert.equal(reads(), 0);
  await act(async () => {
    await view.root.findByProps({ "data-testid": "podcast-preview-script" }).props.onClick();
  });
  assert.equal(reads(), 1);
  assert.match(collectText(view.toJSON()), /A_B > C/);
});

test("IB-17: Unverified scripts never expose a save or audio path, even with an old receipt", async (t) => {
  setupBrowserEnv(t);
  mockLibraryReads(t, { notes: [], projects: [], sets: [], episodes: [] });
  const requests = [];
  t.mock.method(api, "post", async (path) => {
    requests.push(path);
    return {
      ok: true, saved_to_bank: false, requires_bank_confirmation: true,
      script: "[离线降级讲稿] 不得合成", title: "未生成", draft_receipt: { signature: "legacy" },
      degraded: true, generation_mode: "degraded_no_llm", degraded_reason: "LLM_USAGE_UNAVAILABLE",
    };
  });
  const view = await mountLibrary(t, "/library/podcasts?compose=1");
  await act(async () => {
    await view.root.findByProps({ "data-testid": "library-synthesize-commute-podcast-btn" }).props.onClick();
  });
  assert.deepEqual(requests, ["/podcasts/commute"]);
  assert.equal(view.root.findAllByProps({ "data-testid": "commute-confirm-save-bank-btn" }).length, 0);
  assert.match(collectText(view.root.findByProps({ "data-testid": "commute-podcast-status" })), /未保存.*未合成/);
  assert.doesNotMatch(collectText(view.toJSON()), /不得合成/);
});

test("IB-17: Commute podcast shows preview confirmation banner when requires_bank_confirmation=true and confirms on click", async (t) => {
  setupBrowserEnv(t);
  mockLibraryReads(t, { notes: [], projects: [], sets: [], episodes: [] });
  const postCalls = [];
  t.mock.method(api, "post", async (reqPath, body) => {
    postCalls.push([reqPath, body]);
    if (reqPath === "/podcasts/commute" && !body.confirm_save_question) {
      return {
        ok: true,
        saved_to_bank: false,
        requires_bank_confirmation: true,
        question_id: null,
        episode_id: null,
        title: "自定义架构复盘",
        topic: body.topic,
        status: "draft",
        audio_status: "tts_unconfigured",
        tts_configured: false,
        offline_cached: false,
        draft_receipt: { signature: "sample-receipt" },
        script: "面试官老陈：我们先聊边界条件。\n\n然后讲故障恢复。",
        script_preview: "面试官老陈：我们先聊边界条件。",
        generation_mode: "llm",
        degraded: false,
        degraded_reason: null,
      };
    }
    return {
      ok: true,
      saved_to_bank: true,
      requires_bank_confirmation: false,
      question_id: 91,
      episode_id: 42,
      title: "自定义架构复盘",
      topic: body.topic,
      status: "draft",
      audio_status: "tts_unconfigured",
      tts_configured: false,
      offline_cached: false,
      script: "面试官老陈：我们先聊边界条件。",
      script_preview: "面试官老陈：我们先聊边界条件。",
      generation_mode: "llm",
      degraded: false,
    };
  });

  const view = await mountLibrary(t, "/library/podcasts?compose=1");

  await act(async () => {
    view.root.findByProps({ "data-testid": "commute-topic-input" }).props.onChange({
      target: { value: "自定义架构复盘" },
    });
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "library-synthesize-commute-podcast-btn" }).props.onClick();
  });

  assert.equal(postCalls.length, 1);
  assert.equal(postCalls[0][1].confirm_save_question, false);
  assert.ok(view.root.findByProps({ "data-testid": "commute-bank-confirmation-banner" }));
  assert.match(collectText(view.root.findByProps({ "data-testid": "commute-script-preview" })), /先聊边界条件/);
  assert.doesNotMatch(collectText(view.toJSON()), /可随时离线收听/);

  await act(async () => {
    await view.root.findByProps({ "data-testid": "commute-confirm-save-bank-btn" }).props.onClick();
  });
  assert.equal(postCalls.length, 2);
  assert.equal(postCalls[1][1].confirm_save_question, true);
  assert.deepEqual(postCalls[1][1].preview, {
    title: "自定义架构复盘",
    script: "面试官老陈：我们先聊边界条件。\n\n然后讲故障恢复。",
    draft_receipt: { signature: "sample-receipt" },
  });
  assert.equal(view.root.findAllByProps({ "data-testid": "commute-bank-confirmation-banner" }).length, 0);
  assert.match(collectText(view.root.findByProps({ "data-testid": "commute-podcast-status" })), /讲稿草稿/);
});

// ============================================================================
// IB-18: Save Candidate vs Test & Set Default, Scope Summary, Zero Stale Key Bleed
// ============================================================================

test("IB-18: ModelsRegistryPanel decouples candidate save from verified default, prevents key bleed, and preserves default on failed test", async (t) => {
  setupBrowserEnv(t);
  beginCookieWorkspace("personal", 101);
  clearLocalByokVault();

  // Seed verified DeepSeek default
  saveLocalLlm({
    provider: "deepseek",
    provider_id: "deepseek",
    label: "DeepSeek Chat (V3)",
    base_url: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    api_key: "sk-deepseek-verified",
    capabilities: { vision: false, native_pdf: false, reasoning: false },
    verified: true,
    latency_ms: 120,
  });

  // Saving an unverified candidate directly must NOT alter vault.llm
  const afterCand = saveLocalLlmCandidate({
    provider: "zhipu",
    provider_id: "zhipu",
    label: "GLM-4.5 Air",
    base_url: "https://open.bigmodel.cn/api/paas/v4",
    model: "glm-4.5-air",
    api_key: "id.zhipu-cand",
    capabilities: { vision: false, native_pdf: false, reasoning: false },
  });
  assert.equal(afterCand.llm?.model, "deepseek-chat");
  assert.equal(afterCand.extra_models.find((m) => m.model === "glm-4.5-air")?.verified, false);

  // Clear vault and verify unverified-only vault does NOT promote itself into X-IB-Local-Model-Config
  clearLocalByokVault();
  saveLocalLlmCandidate({
    provider: "qwen",
    provider_id: "qwen",
    label: "Qwen Plus",
    base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    model: "qwen-plus",
    api_key: "sk-unverified-only",
    capabilities: { vision: false, native_pdf: false, reasoning: false },
  });
  assert.equal(encodeLocalByokHeader(), null, "Unverified candidate alone must not activate header default");

  // Re-seed verified DeepSeek default for UI flow
  clearLocalByokVault();
  saveLocalLlm({
    provider: "deepseek",
    provider_id: "deepseek",
    label: "DeepSeek Chat (V3)",
    base_url: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    api_key: "sk-deepseek-verified",
    capabilities: { vision: false, native_pdf: false, reasoning: false },
    verified: true,
    latency_ms: 120,
  });

  let testResult = { ok: false, error: "401 Invalid API key" };
  const testPosts = [];
  t.mock.method(authApi, "llmSharing", async () => ({ enabled: false }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/settings/models") {
      return {
        default_model_id: "local::deepseek::deepseek-chat",
        fast_model_id: null,
        models: [],
        browser_models: [],
        edge_models: [],
        server_models: [],
        local_byok_only: true,
        scope: "local",
      };
    }
    return {};
  });
  t.mock.method(api, "post", async (reqPath, body) => {
    if (reqPath === "/settings/local-byok/test") {
      testPosts.push(body);
      return testResult;
    }
    return { ok: true };
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/settings?tab=models"] },
        h(WorkspaceSessionProviderForTest, { isOwner: false }, h(LocalModelSetupPanel)),
      ),
    );
  });
  await flush();
  trackView(t, view);

  // Scope & impact summary visible
  const scopeSummary = collectText(view.root.findByProps({ "data-testid": "model-scope-summary" }));
  assert.match(scopeSummary, /本机浏览器/);
  assert.match(scopeSummary, /仅保存为候选/);
  assert.match(scopeSummary, /测试连通并设为主力/);

  // Switching to Qwen (no saved entry) MUST reset apiKeyInput to "" (no DeepSeek key bleed!)
  assert.equal(view.root.findByProps({ "data-testid": "local-byok-key-input" }).props.value, "sk-deepseek-verified");
  await act(async () => {
    view.root.findByProps({ "data-testid": "preset-chip-qwen" }).props.onClick();
  });
  const providers = view.root.findAllByProps({ className: "lms-chip-row" }).flatMap(
    (row) => row.findAllByType("button"),
  );
  assert.deepEqual(
    providers.filter((button) => button.props["aria-pressed"]).map((button) => button.props["data-testid"]),
    ["preset-chip-qwen"],
  );
  assert.equal(
    view.root.findByProps({ "data-testid": "local-byok-key-input" }).props.value,
    "",
    "Switching to an unsaved preset must clear API key input to prevent cross-provider key bleed",
  );

  // Enter Qwen key and click "仅保存为候选"
  await act(async () => {
    view.root.findByProps({ "data-testid": "local-byok-key-input" }).props.onChange({
      target: { value: "sk-qwen-candidate" },
    });
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "local-byok-save-candidate-btn" }).props.onClick();
  });
  assert.equal(testPosts.length, 0, "Saving candidate must not run connectivity test");
  assert.equal(readLocalByokVault().llm?.model, "deepseek-chat", "Active default must remain deepseek-chat");
  assert.match(
    collectText(view.root.findByProps({ "data-testid": "local-byok-feedback" })),
    /已保存为候选（未校验连通性）/,
  );
  assert.match(
    collectText(view.root.findByProps({ "data-testid": "candidate-verified-badge-local::qwen::qwen-plus" })),
    /未校验/,
  );

  // Clicking "设为主力" on Qwen candidate when test fails MUST preserve deepseek-chat default!
  await act(async () => {
    await view.root.findByProps({ "data-testid": "candidate-set-default-local::qwen::qwen-plus" }).props.onClick();
  });
  assert.equal(testPosts.length, 1);
  assert.equal(readLocalByokVault().llm?.model, "deepseek-chat", "Failed promotion must keep previous default intact");
  assert.match(
    collectText(view.root.findByProps({ "data-testid": "local-byok-feedback" })),
    /原主力默认 deepseek-chat 保持不变/,
  );

  // When test succeeds, "设为主力" promotes Qwen and marks it 已校验
  testResult = { ok: true, latency_ms: 95 };
  await act(async () => {
    await view.root.findByProps({ "data-testid": "candidate-set-default-local::qwen::qwen-plus" }).props.onClick();
  });
  assert.equal(readLocalByokVault().llm?.model, "qwen-plus");
  assert.equal(readLocalByokVault().llm?.verified, true);
  assert.match(
    collectText(view.root.findByProps({ "data-testid": "candidate-verified-badge-local::qwen::qwen-plus" })),
    /已校验/,
  );

  const el = (id) => view.root.findByProps({ "data-testid": id });
  const change = (id, value) => act(async () => el(id).props.onChange({ target: { value } }));
  const click = (id) => act(async () => { await el(id).props.onClick(); });
  await click("local-byok-save-candidate-btn");
  assert.equal(readLocalByokVault().extra_models.find(m => m.model === "qwen-plus").verified, true);
  assert.match(collectText(el("local-byok-feedback")), /已是主力/);
  await click("preset-chip-custom");
  await change("local-byok-model-input", "gpt-4o");
  assert.equal(view.root.findAllByProps({ "data-testid": "local-byok-vision-checkbox" }).length, 0);
  assert.match(collectText(el("local-byok-vision-inferred")), /模型名/);
  await change("local-byok-model-input", "my-text-only");
  assert.equal(el("local-byok-vision-checkbox").props.checked, false);
  await act(async () => el("local-byok-vision-checkbox").props.onChange({ target: { checked: true } }));
  await change("local-byok-model-input", "another-model");
  assert.equal(el("local-byok-vision-checkbox").props.checked, false);
  await click("candidate-set-default-local::deepseek::deepseek-chat");
  assert.equal(el("local-byok-key-input").props.value, "sk-deepseek-verified");
  assert.equal(el("local-byok-key-input").props.type, "password");
  await click("candidate-remove-local::deepseek::deepseek-chat");
  assert.equal(readLocalByokVault().llm?.model, "qwen-plus");
  assert.equal(el("local-byok-key-input").props.value, "sk-qwen-candidate");
  await click("candidate-remove-local::qwen::qwen-plus");
  assert.equal(readLocalByokVault().llm, null);
  assert.equal(el("local-byok-key-input").props.value, "");
  assert.doesNotMatch(collectText(el("local-byok-feedback")), /连接成功/);
});

test("Cloud BYOK auto-syncs legacy verified browser-local key once when has_cloud_byok is false", async (t) => {
  setupBrowserEnv(t);
  beginCookieWorkspace("personal", 101);
  clearLocalByokVault();
  saveLocalLlm({
    provider: "deepseek",
    provider_id: "deepseek",
    label: "DeepSeek Chat",
    base_url: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    api_key: "sk-legacy-phone-key-999",
    capabilities: { vision: false, native_pdf: false, reasoning: false },
    verified: true,
    latency_ms: 95,
  });

  let syncedOnServer = false;
  const putCalls = [];
  t.mock.method(authApi, "llmSharing", async () => ({ enabled: false }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/settings/models") {
      return {
        default_model_id: "deepseek::deepseek-chat",
        fast_model_id: null,
        models: [],
        browser_models: [],
        edge_models: [],
        server_models: syncedOnServer
          ? [{ id: "deepseek::deepseek-chat", provider: "deepseek", model: "deepseek-chat" }]
          : [],
        local_byok_only: false,
        has_cloud_byok: syncedOnServer,
        scope: "workspace",
      };
    }
    return {};
  });
  t.mock.method(api, "put", async (reqPath, body) => {
    putCalls.push({ reqPath, body });
    if (reqPath.startsWith("/settings/models/providers/")) {
      syncedOnServer = true;
    }
    return { ok: true };
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/settings?tab=models"] },
        h(WorkspaceSessionProviderForTest, { isOwner: false }, h(LocalModelSetupPanel)),
      ),
    );
  });
  await flush();
  await flush();
  trackView(t, view);

  assert.equal(putCalls.length, 2);
  assert.equal(putCalls[0].reqPath, "/settings/models/providers/deepseek");
  assert.equal(putCalls[0].body.api_key, "sk-legacy-phone-key-999");
  assert.equal(putCalls[1].reqPath, "/settings/models/routing");
  assert.equal(putCalls[1].body.default_model_id, "deepseek::deepseek-chat");
  assert.match(collectText(view.root), /云端账号加密保存/);
});

test("Cloud BYOK fresh browser omits dead Retest button and failed auto-sync never loops", async (t) => {
  setupBrowserEnv(t);
  beginCookieWorkspace("personal", 101);
  clearLocalByokVault();

  // Case 1: Fresh browser (vault.llm === null) with cloud BYOK shows synced status and omits dead Retest button
  t.mock.method(authApi, "llmSharing", async () => ({ enabled: false }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/settings/models") {
      return {
        default_model_id: "deepseek::deepseek-chat",
        fast_model_id: null,
        models: [{ id: "deepseek::deepseek-chat", provider: "deepseek", model: "deepseek-chat" }],
        browser_models: [],
        edge_models: [],
        server_models: [{ id: "deepseek::deepseek-chat", provider: "deepseek", model: "deepseek-chat" }],
        local_byok_only: false,
        has_cloud_byok: true,
        scope: "workspace",
      };
    }
    return {};
  });
  let freshView;
  await act(async () => {
    freshView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/settings?tab=models"] },
        h(WorkspaceSessionProviderForTest, { isOwner: false }, h(LocalModelSetupPanel)),
      ),
    );
  });
  await flush();
  trackView(t, freshView);
  const stripText = collectText(freshView.root.findByProps({ "data-testid": "model-readiness-strip" }));
  assert.match(stripText, /云端账号加密同步/);
  assert.doesNotMatch(stripText, /重新测速|Retest/);
  await act(async () => {
    freshView.unmount();
  });

  // Case 2: Persistent PUT failure does not loop on unrelated vault updates
  clearLocalByokVault();
  saveLocalLlm({
    provider: "deepseek",
    provider_id: "deepseek",
    label: "DeepSeek Chat",
    base_url: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    api_key: "sk-failing-sync-key-123",
    capabilities: { vision: false, native_pdf: false, reasoning: false },
    verified: true,
    latency_ms: 88,
  });
  let putAttempts = 0;
  t.mock.method(authApi, "llmSharing", async () => ({ enabled: false }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/settings/models") {
      return {
        default_model_id: null,
        fast_model_id: null,
        models: [],
        browser_models: [],
        edge_models: [],
        server_models: [],
        local_byok_only: false,
        has_cloud_byok: false,
        scope: "workspace",
      };
    }
    return {};
  });
  t.mock.method(api, "put", async () => {
    putAttempts += 1;
    throw new Error("503 Service Unavailable");
  });
  let failView;
  await act(async () => {
    failView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/settings?tab=models"] },
        h(WorkspaceSessionProviderForTest, { isOwner: false }, h(LocalModelSetupPanel)),
      ),
    );
  });
  await flush();
  await flush();
  trackView(t, failView);
  assert.equal(putAttempts, 1);

  // Trigger unrelated vault update — must NOT retry the failed auto-sync marker
  await act(async () => {
    saveLocalLlmCandidate({
      provider: "qwen",
      provider_id: "qwen",
      label: "Qwen Plus",
      base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
      model: "qwen-plus",
      api_key: "sk-extra-candidate",
      capabilities: { vision: false, native_pdf: false, reasoning: false },
    });
  });
  await flush();
  assert.equal(putAttempts, 1);
});

test("IB-18: VoiceModelSection respects defaultFocus (tts and asr)", async (t) => {
  setupBrowserEnv(t);
  t.mock.method(api, "get", async () => ({ configured: false, has_cloud_key: false, local_byok_only: false }));
  let focusedId = null;
  let view;
  await act(async () => {
    view = create(h(VoiceModelSection, { isDemo: false, defaultFocus: "tts" }), {
      createNodeMock: (el) => ({
        focus: () => {
          focusedId = el.props?.id ?? null;
        },
        scrollIntoView: () => {},
      }),
    });
  });
  trackView(t, view);
  assert.equal(focusedId, "lms-tts-key");
  assert.equal(view.root.findByProps({ "data-testid": "voice-tts-block" }).props["data-focused"], "true");

  let viewAsr;
  await act(async () => {
    viewAsr = create(h(VoiceModelSection, { isDemo: false, defaultFocus: "asr" }), {
      createNodeMock: (el) => ({
        focus: () => {
          focusedId = el.props?.id ?? null;
        },
        scrollIntoView: () => {},
      }),
    });
  });
  trackView(t, viewAsr);
  assert.equal(focusedId, "lms-asr-key");
  assert.equal(viewAsr.root.findByProps({ "data-testid": "voice-asr-block" }).props["data-focused"], "true");
});

// ============================================================================
// IB-23: Docs Alignment & Legacy Consulting Onboarding Switch
// ============================================================================

test("IB-23: README, README.en, getting-started, and docsContent align with capability boundary and remove deleted claims/links", () => {
  const rootDir = path.resolve("..");
  const docsBundle = [
    path.resolve("src/public/docsContent.ts"),
    path.resolve("src/public/docs/guides/gettingStarted.ts"),
    path.resolve("src/public/docs/guides/coreLoop.ts"),
    path.resolve("src/public/docs/guides/cliAndHost.ts"),
    path.resolve("src/public/docs/guides/privacyAndFaq.ts"),
  ]
    .map((f) => readFileSync(f, "utf8"))
    .join("\n");
  const targets = [
    { label: "README.md", content: readFileSync(path.join(rootDir, "README.md"), "utf8") },
    { label: "README.en.md", content: readFileSync(path.join(rootDir, "README.en.md"), "utf8") },
    { label: "docs/getting-started.md", content: readFileSync(path.join(rootDir, "docs", "getting-started.md"), "utf8") },
    { label: "src/public/docs/*", content: docsBundle },
  ];
  for (const { label, content } of targets) {
    assert.doesNotMatch(content, /privacyRedactor\.ts/, `${label} must not claim deleted privacyRedactor.ts`);
    assert.doesNotMatch(content, /\/settings\/twin\b/, `${label} must use /twin instead of /settings/twin`);
    assert.doesNotMatch(content, /\/settings\/devices\b/, `${label} must use /settings?tab=devices`);
    assert.match(content, /active_new/, `${label} must document active_new boundary`);
    assert.match(content, /historical_readonly/, `${label} must document historical_readonly boundary`);
    assert.match(content, /frozen/, `${label} must document frozen boundary`);
  }
});

test("IB-23: OnboardingWizard renders locked career badge and new-account link instead of removed legacy switch hack", async (t) => {
  setupBrowserEnv(t);
  globalThis.fetch = async (url) => {
    const p = String(url);
    if (p.endsWith("/onboarding/state")) {
      return Response.json({
        onboarding: {
          version: 3,
          focus_domains: ["MECE 商业案例拆解"],
          should_show_wizard: true,
          should_show_tour: false,
          show_checklist: true,
        },
        pack_binding: {
          pack_id: "management-consulting",
          pack_name_zh: "管理咨询",
          pack_name_en: "Management Consulting",
          locked: true,
          locked_at: "2026-12-19T10:00:00Z",
          can_switch: false,
          recommended_action: "register_new_account",
          message_zh: "当前账号已绑定「管理咨询」方向；如需切换方向，建议新建账号。",
          message_en: "This account is bound to Management Consulting. Create a new account to switch tracks.",
        },
        ui_capabilities: {
          code_ide: false,
          repo_scan: false,
          docker_sandbox: false,
          sandbox: false,
          case_exhibit: true,
          pptx_redaction: true,
          voice_asr: true,
          online_podcast: true,
        },
        workspace: {
          id: 99,
          slug: "bound-mc",
          name: "Consulting Workspace",
          pack_id: "management-consulting",
          industry_key: "management_consulting",
          target_role: "管理咨询顾问",
          target_level: "senior_3_5",
          is_demo: false,
          has_existing_profile: true,
        },
        llm: { configured: true, source: "shared", preset_id: "deepseek", presets: [] },
        checklist: { role_configured: true, model_ready: true, first_practice_done: false, material_or_competency_checked: false, completed_count: 2, total_count: 4 },
      });
    }
    return Response.json({});
  };

  let view;
  await act(async () => {
    view = create(
      h(MemoryRouter, { initialEntries: ["/onboarding"] }, h(OnboardingProvider, null, h(OnboardingWizard))),
    );
  });
  await flush();
  trackView(t, view);

  assert.equal(view.root.findAllByProps({ "data-testid": "legacy-consulting-boundary-notice" }).length, 0);
  assert.equal(view.root.findAllByProps({ "data-testid": "switch-legacy-to-ai-engineering-btn" }).length, 0);
  assert.ok(view.root.findByProps({ "data-testid": "cp-ob-pack-locked-badge" }));
  const switchLink = view.root.findByProps({ "data-testid": "cp-ob-switch-account-link" });
  assert.equal(switchLink.props.to, "/register?switch_track=1&pack=ai-engineering");
});

// ============================================================================
// IB-36: Frozen Explanations, Honest Clipboard Errors, Clean Public Landing
// ============================================================================

test("IB-36: PluginsAndEdgeCenter explains frozen controls and reports clipboard failure honestly on desktop & mobile", async (t) => {
  // Desktop with rejecting clipboard
  setupBrowserEnv(t, {
    mobile: false,
    clipboard: {
      writeText: async () => {
        throw new Error("Permission denied");
      },
    },
  });

  let desktopView;
  await act(async () => {
    desktopView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/plugins"] },
        h(
          WorkspaceSessionProviderForTest,
          { isOwner: false },
          h(PluginsAndEdgeCenter, { initialDevices: [], initialPlugins: [] }),
        ),
      ),
    );
  });
  await flush();
  trackView(t, desktopView);
  const template = desktopView.root.findByProps({ "data-testid": "tier-b-pack-panel" });
  assert.match(collectText(template), /模板预览/);
  assert.doesNotMatch(collectText(template), /当前使用/);
  assert.doesNotMatch(collectText(desktopView.toJSON()), /30 秒模型向导/);
  const modelCard = desktopView.root.findByProps({ "data-testid": "openai-byok-quick-card" });
  assert.equal(modelCard.findAllByType("a").length, 1);
  assert.equal(modelCard.findByType("a").props.href, "/settings?tab=models");
  assert.match(collectText(modelCard), /发给应用后端/);

  assert.match(
    collectText(desktopView.root.findByProps({ "data-testid": "nl-skill-frozen-reason" })),
    /已冻结.*导出 JSON/,
  );
  assert.match(
    collectText(desktopView.root.findByProps({ "data-testid": "tier-c-frozen-reason" })),
    /已冻结/,
  );

  // Clicking export JSON when clipboard rejects must show error + selectable textarea, NEVER "已复制"
  await act(async () => {
    await desktopView.root.findByProps({ "data-testid": "nl-skill-export-btn" }).props.onClick();
  });
  const statusEl = desktopView.root.findByProps({ "data-testid": "nl-skill-export-status" });
  assert.equal(statusEl.props.role, "alert");
  assert.match(collectText(statusEl), /复制失败/);
  assert.doesNotMatch(collectText(statusEl), /已复制/);
  assert.ok(desktopView.root.findByProps({ "data-testid": "nl-skill-manual-copy-box" }));

  // Mobile with unavailable clipboard
  setupBrowserEnv(t, { mobile: true, clipboard: null });
  let mobileView;
  await act(async () => {
    mobileView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/plugins"] },
        h(
          WorkspaceSessionProviderForTest,
          { isOwner: false },
          h(PluginsAndEdgeCenter, { initialDevices: [], initialPlugins: [] }),
        ),
      ),
    );
  });
  await flush();
  trackView(t, mobileView);

  await act(async () => {
    await mobileView.root.findByProps({ "data-testid": "mobile-plugins-copy-url-btn" }).props.onClick();
  });
  const mobErr = mobileView.root.findByProps({ "data-testid": "mobile-plugins-copy-error" });
  assert.match(collectText(mobErr), /复制失败/);
  assert.doesNotMatch(
    collectText(mobileView.root.findByProps({ "data-testid": "mobile-plugins-copy-url-btn" })),
    /已复制/,
  );
  assert.match(
    mobileView.root.findByProps({ "data-testid": "mobile-plugins-manual-url" }).props.value,
    /\/plugins$/,
  );
});

test("IB-36: PublicLandingPage contains zero internal code/enum leaks and routes anonymous CTA cleanly to /login", async (t) => {
  setupBrowserEnv(t);
  let lastPath = "/";
  function Probe() {
    const loc = useLocation();
    lastPath = loc.pathname;
    return null;
  }

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/"] },
        h(Probe),
        h(PublicLandingPage),
      ),
    );
  });
  trackView(t, view);

  const bannedRe = /ws_hub\.py|PRIVACY_BLOCKLIST_DENIED|ASK_APPROVAL_REQUIRED|EXAMPLE_READ_ONLY|SkillState \+0\.00|0 Bytes Uploaded/;
  for (const tier of ["ask", "workspace", "global"]) {
    for (const probe of ["repo", "env", "ssh"]) {
      await act(async () => {
        view.root.findByProps({ "data-testid": `ib-privacy-tier-${tier}` }).props.onClick();
        view.root.findByProps({ "data-testid": `ib-privacy-probe-${probe}` }).props.onClick();
      });
      assert.doesNotMatch(collectText(view.toJSON()), bannedRe);
    }
  }
  for (const node of ["feynman", "day1", "day3", "day7"]) {
    await act(async () => {
      view.root.findByProps({ "data-testid": `ib-retest-node-${node}` }).props.onClick();
    });
    assert.doesNotMatch(collectText(view.toJSON()), bannedRe);
  }

  // Anonymous Start Free Study CTA navigates to /login
  await act(async () => {
    view.root.findByProps({ "data-testid": "ib-hero-start-btn" }).props.onClick();
  });
  assert.equal(lastPath, "/login");
});

test("Global useAutoSyncLegacyByokToCloud syncs verified legacy vault on any route once and skips HTTP when vault is empty", async (t) => {
  setupBrowserEnv(t);
  resetLegacyByokSyncMarkersForTest();
  beginCookieWorkspace("personal", 202);
  clearLocalByokVault();

  let getCount = 0;
  const putCalls = [];
  t.mock.method(api, "get", async (reqPath) => {
    getCount += 1;
    if (reqPath === "/settings/models") {
      return {
        default_model_id: null,
        fast_model_id: null,
        models: [],
        local_byok_only: false,
        has_cloud_byok: false,
      };
    }
    return {};
  });
  t.mock.method(api, "put", async (reqPath, body) => {
    putCalls.push({ reqPath, body });
    return { ok: true };
  });

  function ShellProbe({ enabled = true }) {
    useAutoSyncLegacyByokToCloud({ enabled, workspace: "personal" });
    return null;
  }

  // Case 1: Empty vault -> ZERO network requests!
  let emptyView;
  await act(async () => {
    emptyView = create(h(ShellProbe, { enabled: true }));
  });
  await flush();
  assert.equal(getCount, 0);
  assert.equal(putCalls.length, 0);
  await act(async () => {
    emptyView.unmount();
  });

  // Case 2: Legacy verified vault present on /chat/438 -> auto-syncs once & emits interview-context-changed
  saveLocalLlm({
    provider: "deepseek",
    provider_id: "deepseek",
    label: "DeepSeek Chat",
    base_url: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    api_key: "sk-global-shell-sync-777",
    capabilities: { vision: false, native_pdf: false, reasoning: true },
    verified: true,
    latency_ms: 95,
  });
  let contextEvents = 0;
  window.addEventListener("interview-context-changed", () => {
    contextEvents += 1;
  });

  let syncedView;
  await act(async () => {
    syncedView = create(h(StrictMode, null, h(ShellProbe, { enabled: true })));
  });
  await flush();
  await flush();
  trackView(t, syncedView);

  assert.equal(getCount, 1);
  assert.equal(putCalls.length, 2);
  assert.equal(putCalls[0].reqPath, "/settings/models/providers/deepseek");
  assert.equal(putCalls[0].body.api_key, "sk-global-shell-sync-777");
  assert.equal(putCalls[1].reqPath, "/settings/models/routing");
  assert.equal(contextEvents, 1);

  // Remounting another component for the same synced key must NOT double-PUT
  let secondView;
  await act(async () => {
    secondView = create(h(ShellProbe, { enabled: true }));
  });
  await flush();
  trackView(t, secondView);
  assert.equal(putCalls.length, 2);
});

test("Global useAutoSyncLegacyByokToCloud migrates desktop browser ASR and TTS even when cloud LLM is already synced", async (t) => {
  setupBrowserEnv(t);
  resetLegacyByokSyncMarkersForTest();
  beginCookieWorkspace("personal", 203);
  clearLocalByokVault();

  saveLocalLlm({
    provider: "custom",
    provider_id: "custom",
    label: "Doubao",
    base_url: "https://ark.cn-beijing.volces.com/api/v3",
    model: "doubao-seed-2.1-pro",
    api_key: "sk-doubao-already-synced",
    capabilities: { vision: false, native_pdf: false, reasoning: true },
    verified: true,
  });
  saveLocalAsr({
    provider: "siliconflow",
    base_url: "https://api.siliconflow.cn/v1/audio/transcriptions",
    model: "FunAudioLLM/SenseVoiceSmall",
    api_key: "sk-sf-desktop-asr-555",
  });
  saveLocalTts({
    provider: "siliconflow",
    base_url: "https://api.siliconflow.cn/v1/audio/speech",
    model: "FunAudioLLM/CosyVoice2-0.5B",
    voice: "FunAudioLLM/CosyVoice2-0.5B:alex",
    api_key: "sk-sf-desktop-tts-666",
  });

  const putCalls = [];
  t.mock.method(authApi, "llmSharing", async () => ({ enabled: false }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/settings/models") {
      return {
        default_model_id: "custom::doubao-seed-2.1-pro",
        models: [{ id: "custom::doubao-seed-2.1-pro", provider: "custom", model: "doubao-seed-2.1-pro" }],
        local_byok_only: false,
        has_cloud_byok: true,
      };
    }
    if (reqPath === "/settings/asr") {
      return { configured: true, source: "local_byok", has_cloud_key: false, local_byok_only: false };
    }
    if (reqPath === "/settings/tts") {
      return { configured: true, source: "local_byok", has_cloud_key: false, local_byok_only: false };
    }
    return {};
  });
  t.mock.method(api, "put", async (reqPath, body) => {
    putCalls.push({ reqPath, body });
    return { ok: true, has_cloud_key: true };
  });

  function ShellProbe() {
    useAutoSyncLegacyByokToCloud({ enabled: true, workspace: "personal" });
    return null;
  }

  let view;
  await act(async () => {
    view = create(h(StrictMode, null, h(ShellProbe)));
  });
  await flush();
  await flush();
  trackView(t, view);

  // LLM was already synced -> only ASR and TTS should be PUT to cloud, and local copies cleared to avoid split-brain
  assert.deepEqual(
    putCalls.map((c) => c.reqPath).sort(),
    ["/settings/asr", "/settings/tts"],
  );
  assert.equal(putCalls.find((c) => c.reqPath === "/settings/asr").body.api_key, "sk-sf-desktop-asr-555");
  assert.equal(putCalls.find((c) => c.reqPath === "/settings/tts").body.api_key, "sk-sf-desktop-tts-666");
  assert.equal(readLocalByokVault().asr, null);
  assert.equal(readLocalByokVault().tts, null);
});

test("VoiceModelSection displays cloud-synced voice keys on fresh mobile browser, persists to cloud, clears cloud, and rejects non-ASCII keys", async (t) => {
  setupBrowserEnv(t, { mobile: true });
  beginCookieWorkspace("personal", 204);
  clearLocalByokVault();

  let cloudAsr = {
    configured: true,
    has_cloud_key: true,
    local_byok_only: false,
    provider: "siliconflow",
    base_url: "https://api.siliconflow.cn/v1/audio/transcriptions",
    model: "FunAudioLLM/SenseVoiceSmall",
    key_masked: "sk-s…9988",
    source: "workspace",
  };
  let cloudTts = {
    configured: true,
    has_cloud_key: false,
    inherited_from_asr: true,
    local_byok_only: false,
    provider: "siliconflow",
    base_url: "https://api.siliconflow.cn/v1",
    model: "FunAudioLLM/CosyVoice2-0.5B",
    voice: "FunAudioLLM/CosyVoice2-0.5B:alex",
    voice_secondary: "FunAudioLLM/CosyVoice2-0.5B:anna",
    key_masked: "sk-s…9988",
    source: "workspace",
  };

  const calls = [];
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/settings/asr") return cloudAsr;
    if (reqPath === "/settings/tts") return cloudTts;
    return {};
  });
  t.mock.method(api, "post", async (reqPath, body) => {
    calls.push({ method: "POST", reqPath, body });
    return { ok: true, latency_ms: 42 };
  });
  t.mock.method(api, "put", async (reqPath, body) => {
    calls.push({ method: "PUT", reqPath, body });
    if (reqPath === "/settings/asr") {
      cloudAsr = { ...cloudAsr, configured: true, has_cloud_key: true, model: body.model, key_masked: "sk-n…1111" };
      return cloudAsr;
    }
    if (reqPath === "/settings/tts") {
      cloudTts = { ...cloudTts, configured: true, has_cloud_key: true, inherited_from_asr: false, provider: body.provider, key_masked: "mm-k…2222" };
      return cloudTts;
    }
    return {};
  });
  t.mock.method(api, "del", async (reqPath) => {
    calls.push({ method: "DELETE", reqPath });
    if (reqPath === "/settings/asr") {
      cloudAsr = { ...cloudAsr, configured: false, has_cloud_key: false, key_masked: "", source: "none" };
    }
    return { configured: false };
  });

  let view;
  await act(async () => {
    view = create(h(VoiceModelSection, { isDemo: false, cloudByokEnabled: true }));
  });
  await flush();
  trackView(t, view);

  // Fresh phone immediately sees synced ASR + auto-reused SiliconFlow TTS
  assert.match(collectText(view.root.findByProps({ "data-testid": "voice-asr-sync-status" })), /已云端加密同步.*sk-s…9988/);
  assert.match(collectText(view.root.findByProps({ "data-testid": "voice-tts-sync-status" })), /已自动复用云端硅基流动语音密钥/);

  // Non-ASCII pasted key is rejected client-side without hitting /settings/local-byok/test
  await act(async () => {
    view.root.findByProps({ id: "lms-asr-key" }).props.onChange({ target: { value: "sk-bad…中文" } });
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "voice-asr-save-btn" }).props.onClick();
  });
  assert.equal(calls.length, 0);
  assert.match(collectText(view.root.findByProps({ "data-testid": "voice-asr-block" })), /无效字符/);

  // Valid key tests and persists encrypted to cloud DB (and keeps local vault clean)
  await act(async () => {
    view.root.findByProps({ id: "lms-asr-key" }).props.onChange({ target: { value: "sk-new-valid-1111" } });
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "voice-asr-save-btn" }).props.onClick();
  });
  await flush();
  assert.equal(calls.filter((c) => c.method === "POST" && c.reqPath === "/settings/local-byok/test").length, 1);
  assert.equal(calls.filter((c) => c.method === "PUT" && c.reqPath === "/settings/asr").length, 1);
  assert.equal(readLocalByokVault().asr, null);

  // Clearing ASR deletes cloud copy too
  await act(async () => {
    await view.root.findByProps({ "data-testid": "voice-asr-clear-btn" }).props.onClick();
  });
  await flush();
  assert.equal(calls.filter((c) => c.method === "DELETE" && c.reqPath === "/settings/asr").length, 1);
});

test("ModelsRegistryPanel lists cloud-synced account models on fresh mobile browser when localStorage is empty", async (t) => {
  setupBrowserEnv(t, { mobile: true });
  beginCookieWorkspace("personal", 205);
  clearLocalByokVault();

  t.mock.method(authApi, "llmSharing", async () => ({ enabled: false }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/settings/models") {
      return {
        default_model_id: "custom::doubao-seed-2.1-pro",
        fast_model_id: null,
        models: [{ id: "custom::doubao-seed-2.1-pro", provider: "custom", model: "doubao-seed-2.1-pro", label: "Doubao 2.1 Pro" }],
        browser_models: [],
        edge_models: [],
        server_models: [{ id: "custom::doubao-seed-2.1-pro", provider: "custom", model: "doubao-seed-2.1-pro", label: "Doubao 2.1 Pro" }],
        local_byok_only: false,
        has_cloud_byok: true,
        scope: "global",
      };
    }
    return {};
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/settings?tab=models"] },
        h(WorkspaceSessionProviderForTest, { isOwner: true }, h(LocalModelSetupPanel)),
      ),
    );
  });
  await flush();
  trackView(t, view);

  const cloudList = view.root.findByProps({ "data-testid": "saved-cloud-models-list" });
  assert.match(collectText(cloudList), /Doubao 2\.1 Pro/);
  assert.match(collectText(cloudList), /云端已同步/);
  assert.match(collectText(cloudList), /当前主力/);
});

test("P1 guards: workspace switch cancels in-flight voice sync, preset switch blocks blank key reuse, cloud default clears local shadow, and early save probes cloud", async (t) => {
  setupBrowserEnv(t);
  resetLegacyByokSyncMarkersForTest();

  // 1. P1-1: Workspace switch mid-flight must NOT PUT workspace A key into B or wipe B's local key
  beginCookieWorkspace("ws-a", 301);
  clearLocalByokVault();
  saveLocalAsr({
    provider: "siliconflow",
    base_url: "https://api.siliconflow.cn/v1/audio/transcriptions",
    model: "FunAudioLLM/SenseVoiceSmall",
    api_key: "sk-ws-a-secret-111",
  });
  switchLocalWorkspace("ws-b");
  saveLocalAsr({
    provider: "siliconflow",
    base_url: "https://api.siliconflow.cn/v1/audio/transcriptions",
    model: "FunAudioLLM/SenseVoiceSmall",
    api_key: "sk-ws-b-secret-222",
  });
  switchLocalWorkspace("ws-a");

  let releaseProbe;
  const probeDone = new Promise((resolve) => {
    releaseProbe = resolve;
  });
  const wsPutCalls = [];
  const getMock = t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/settings/asr") {
      await probeDone;
      return { configured: true, source: "local_byok", has_cloud_key: false, local_byok_only: false };
    }
    return {};
  });
  const putMock = t.mock.method(api, "put", async (reqPath, body) => {
    wsPutCalls.push({ reqPath, body });
    return { ok: true };
  });

  function SwitchProbe({ ws }) {
    useAutoSyncLegacyByokToCloud({ enabled: true, workspace: ws });
    return null;
  }

  let swView;
  await act(async () => {
    swView = create(h(SwitchProbe, { ws: "ws-a" }));
  });
  // Switch workspace while GET /settings/asr is still in flight
  switchLocalWorkspace("ws-b");
  releaseProbe();
  await flush();
  await flush();
  await act(async () => swView.unmount());
  assert.equal(wsPutCalls.length, 0);
  assert.equal(readLocalByokVault().asr?.api_key, "sk-ws-b-secret-222");
  getMock.mock.restore();
  putMock.mock.restore();

  // 2. P1-2 + P1-5: VoiceModelSection blocks blank key after provider change AND probes cloud if saved before mount GET completes
  beginCookieWorkspace("personal", 302);
  clearLocalByokVault();
  const voiceCalls = [];
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/settings/tts") {
      return {
        configured: true,
        has_cloud_key: true,
        local_byok_only: false,
        provider: "siliconflow",
        base_url: "https://api.siliconflow.cn/v1/audio/speech",
        model: "FunAudioLLM/CosyVoice2-0.5B",
        voice: "FunAudioLLM/CosyVoice2-0.5B:alex",
        key_masked: "sk-s…9999",
        source: "workspace",
      };
    }
    if (reqPath === "/settings/asr") {
      return { configured: false, has_cloud_key: false, local_byok_only: false };
    }
    return {};
  });
  t.mock.method(api, "post", async (reqPath, body) => {
    voiceCalls.push({ method: "POST", reqPath, body });
    return { ok: true };
  });
  t.mock.method(api, "put", async (reqPath, body) => {
    voiceCalls.push({ method: "PUT", reqPath, body });
    return { configured: true, has_cloud_key: true, local_byok_only: false, ...body };
  });

  // Mount with cloudByokEnabled=undefined and save ASR immediately (before flush) -> probes and saves to cloud
  let vView;
  await act(async () => {
    vView = create(h(VoiceModelSection, { isDemo: false }));
  });
  await act(async () => {
    vView.root.findByProps({ id: "lms-asr-key" }).props.onChange({ target: { value: "sk-early-save-777" } });
  });
  await act(async () => {
    await vView.root.findByProps({ "data-testid": "voice-asr-save-btn" }).props.onClick();
  });
  await flush();
  assert.equal(voiceCalls.filter((c) => c.method === "PUT" && c.reqPath === "/settings/asr").length, 1);
  assert.equal(readLocalByokVault().asr, null);

  // Switch TTS preset from synced SiliconFlow to MiniMax -> blank key must be blocked (zero POST/PUT)
  const beforeSwitchCount = voiceCalls.length;
  await act(async () => {
    vView.root.findByProps({ "data-testid": "tts-preset-minimax" }).props.onClick();
  });
  await act(async () => {
    await vView.root.findByProps({ "data-testid": "voice-tts-save-btn" }).props.onClick();
  });
  assert.equal(voiceCalls.length, beforeSwitchCount);
  assert.match(collectText(vView.root.findByProps({ "data-testid": "voice-tts-block" })), /新端点对应的 API Key/);
  await act(async () => vView.unmount());

  // 3. P1-3: Switching cloud default in ModelsRegistryPanel clears shadowing local vault.llm
  beginCookieWorkspace("personal", 303);
  clearLocalByokVault();
  saveLocalLlm({
    provider: "deepseek",
    provider_id: "deepseek",
    label: "DeepSeek Chat",
    base_url: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    api_key: "sk-local-shadow-123",
    capabilities: { vision: false, native_pdf: false, reasoning: true },
    verified: true,
  });
  let cloudDefault = "deepseek::deepseek-chat";
  t.mock.method(authApi, "llmSharing", async () => ({ enabled: false }));
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/settings/models") {
      return {
        default_model_id: readLocalByokVault().llm ? readLocalByokVault().llm.model_id : cloudDefault,
        fast_model_id: null,
        models: [
          { id: "deepseek::deepseek-chat", provider: "deepseek", model: "deepseek-chat", label: "DeepSeek" },
          { id: "qwen::qwen-plus", provider: "qwen", model: "qwen-plus", label: "Qwen Plus" },
        ],
        browser_models: [],
        edge_models: [],
        server_models: [
          { id: "deepseek::deepseek-chat", provider: "deepseek", model: "deepseek-chat", label: "DeepSeek" },
          { id: "qwen::qwen-plus", provider: "qwen", model: "qwen-plus", label: "Qwen Plus" },
        ],
        local_byok_only: false,
        has_cloud_byok: true,
        scope: "workspace",
      };
    }
    return {};
  });
  t.mock.method(api, "put", async (reqPath, body) => {
    if (reqPath === "/settings/models/routing") {
      cloudDefault = body.default_model_id;
    }
    return { ok: true };
  });

  let mView;
  await act(async () => {
    mView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/settings?tab=models"] },
        h(WorkspaceSessionProviderForTest, { isOwner: false }, h(LocalModelSetupPanel)),
      ),
    );
  });
  await flush();
  trackView(t, mView);

  await act(async () => {
    await mView.root.findByProps({ "data-testid": "cloud-model-set-default-qwen::qwen-plus" }).props.onClick();
  });
  await flush();
  assert.equal(cloudDefault, "qwen::qwen-plus");
  assert.equal(readLocalByokVault().llm, null);
  assert.match(collectText(mView.root.findByProps({ "data-testid": "local-byok-feedback" })), /qwen-plus/);
});
