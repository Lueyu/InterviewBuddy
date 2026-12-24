import assert from "node:assert/strict";
import { test } from "node:test";
import {
  clearLocalByokVault,
  encodeLocalByokHeader,
  LOCAL_BYOK_HEADER_NAME,
  LOCAL_BYOK_STORAGE_KEY,
  readLocalByokVault,
  removeLocalLlmModel,
  saveLocalAsr,
  saveLocalFastLlm,
  saveLocalLlm,
  saveLocalLlmCandidate,
  currentLocalByokScope,
  saveLocalTts,
} from "../src/interview/settings/localByokVault.ts";
import { beginCookieWorkspace, beginLocalSession, clearLocalSession, localFetch, switchLocalWorkspace } from "../src/api/localTransport.ts";

function setupMockStorage() {
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevSession = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  function memoryStorage() {
    const map = new Map();
    return {
      get length() { return map.size; },
      key: (i) => Array.from(map.keys())[i],
      getItem: (k) => (map.has(k) ? map.get(k) : null),
      setItem: (k, v) => map.set(k, String(v)),
      removeItem: (k) => map.delete(k),
      clear: () => map.clear(),
    };
  }
  const storage = memoryStorage();
  const dispatched = [];
  const win = {
    location: { origin: "http://127.0.0.1:5173", pathname: "/settings", search: "" },
    localStorage: storage,
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent(evt) {
      dispatched.push(evt.type);
      return true;
    },
  };
  Object.defineProperty(globalThis, "localStorage", { value: storage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: memoryStorage(), configurable: true, writable: true });
  beginCookieWorkspace("personal", 101);
  return {
    dispatched,
    cleanup() {
      clearLocalSession();
      if (prevSession) Object.defineProperty(globalThis, "sessionStorage", prevSession);
      else delete globalThis.sessionStorage;
      if (prevStorage) Object.defineProperty(globalThis, "localStorage", prevStorage);
      else delete globalThis.localStorage;
      if (prevWindow) Object.defineProperty(globalThis, "window", prevWindow);
      else delete globalThis.window;
      if (prevFetch) Object.defineProperty(globalThis, "fetch", prevFetch);
      else delete globalThis.fetch;
    },
  };
}

test("localByokVault persists LLM/TTS/ASR strictly in localStorage and encodes UTF-8 Base64 header", () => {
  const env = setupMockStorage();
  try {
    assert.equal(encodeLocalByokHeader(), null);

    saveLocalLlm({
      provider: "deepseek",
      provider_id: "deepseek",
      label: "深度求索 DeepSeek V3",
      base_url: "https://api.deepseek.com/v1/",
      model: "deepseek-chat",
      api_key: "sk-local-secret-123",
      capabilities: { vision: false, native_pdf: false, reasoning: false },
    });
    saveLocalTts({
      provider: "minimax",
      base_url: "https://api.minimaxi.com/v1/t2a_v2",
      model: "speech-2.6-hd",
      voice: "male-qn-jingying",
      api_key: "mm-local-tts-key",
    });
    saveLocalAsr({
      provider: "siliconflow",
      base_url: "https://api.siliconflow.cn/v1/audio/transcriptions",
      model: "FunAudioLLM/SenseVoiceSmall",
      api_key: "sf-local-asr-key",
    });

    const vault = readLocalByokVault();
    assert.equal(vault.llm?.base_url, "https://api.deepseek.com/v1");
    assert.equal(vault.llm?.model_id, "local::deepseek::deepseek-chat");
    assert.equal(vault.tts?.api_key, "mm-local-tts-key");
    assert.equal(vault.asr?.api_key, "sf-local-asr-key");
    assert.ok(env.dispatched.includes("ib-local-byok-changed"));
    assert.ok(env.dispatched.includes("interview-context-changed"));

    const encoded = encodeLocalByokHeader();
    assert.ok(encoded, "Expected non-empty Base64 header");
    const decoded = JSON.parse(Buffer.from(encoded, "base64").toString("utf8"));
    assert.equal(decoded.llm.api_key, "sk-local-secret-123");
    assert.equal(decoded.llm.label, "深度求索 DeepSeek V3");
    assert.equal(decoded.tts.provider, "minimax");
    assert.equal(decoded.asr.provider, "siliconflow");

    // Fast slot & model removal
    saveLocalFastLlm(vault.llm);
    assert.equal(readLocalByokVault().fast_llm?.model, "deepseek-chat");
    removeLocalLlmModel("local::deepseek::deepseek-chat");
    assert.equal(readLocalByokVault().llm, null);
    assert.equal(readLocalByokVault().fast_llm, null);

    clearLocalByokVault();
    assert.equal(globalThis.localStorage.getItem("cp:u:101:ws:personal:ib.local_byok.v1"), null);
    assert.equal(encodeLocalByokHeader(), null);
  } finally {
    env.cleanup();
  }
});

test("localFetch attaches X-IB-Local-Model-Config for the active workspace, including the retired demo alias", async () => {
  const env = setupMockStorage();
  const captured = [];
  globalThis.fetch = async (url, init = {}) => {
    const headers = new Headers(init.headers);
    captured.push({
      url: String(url),
      localByok: headers.get(LOCAL_BYOK_HEADER_NAME),
      workspace: headers.get("X-Workspace"),
    });
    return Response.json({ ok: true });
  };

  try {
    saveLocalLlm({
      provider: "qwen",
      provider_id: "qwen",
      label: "Qwen Plus",
      base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
      model: "qwen-plus",
      api_key: "sk-qwen-local-demo-guard",
      capabilities: { vision: false, native_pdf: false, reasoning: false },
    });

    switchLocalWorkspace("personal", { silent: true });
    await localFetch("/settings/models");
    assert.ok(captured[0].localByok, "Expected X-IB-Local-Model-Config header on personal workspace");
    const decoded = JSON.parse(Buffer.from(captured[0].localByok, "base64").toString("utf8"));
    assert.equal(decoded.llm.api_key, "sk-qwen-local-demo-guard");

    switchLocalWorkspace("demo", { silent: true });
    await localFetch("/settings/models");
    assert.equal(captured[1].workspace, "personal", "Demo mode is removed: demo workspace coerces cleanly to personal");
    assert.ok(captured[1].localByok, "Coerced personal workspace retains local BYOK config");
  } finally {
    switchLocalWorkspace("personal", { silent: true });
    clearLocalByokVault();
    env.cleanup();
  }
});

test("Unowned keys, other accounts, stale tabs, auth and device pairing cannot use this vault", async () => {
  const env = setupMockStorage();
  const sent = [];
  globalThis.fetch = async (_, init) => {
    sent.push(new Headers(init.headers).has(LOCAL_BYOK_HEADER_NAME));
    return Response.json({});
  };
  const asr = { provider: "test", model: "speech", base_url: "https://example.invalid", api_key: "local-only" };
  try {
    localStorage.setItem(LOCAL_BYOK_STORAGE_KEY, JSON.stringify({ asr }));
    assert.equal(encodeLocalByokHeader(), null, "legacy vault has no proven owner");
    saveLocalAsr(asr);
    assert.ok(encodeLocalByokHeader());
    for (const path of ["/auth/me", "/auth/login", "/auth/logout", "/devices/pair/start", "/settings/models", "/audio/capabilities"]) {
      await localFetch(path);
    }
    assert.deepEqual(sent, [false, false, false, false, false, true], "ASR is visible to audio readiness only");
    switchLocalWorkspace("second");
    assert.equal(readLocalByokVault().asr, null);
    beginCookieWorkspace("personal", 202);
    assert.equal(encodeLocalByokHeader(), null);
    clearLocalByokVault();
    beginCookieWorkspace("personal", 101);
    assert.deepEqual(readLocalByokVault().asr, asr);
    localStorage.setItem("cp-cookie-account", "202");
    assert.equal(encodeLocalByokHeader(), null, "cookie changed in another tab");
    assert.throws(() => saveLocalAsr(asr));
    clearLocalSession();
    assert.equal(localStorage.getItem("cp-cookie-account"), "202", "stale tab cannot clear current identity");
    assert.equal(encodeLocalByokHeader(), null);
    assert.throws(() => saveLocalAsr(asr));
    beginCookieWorkspace("personal");
    assert.equal(encodeLocalByokHeader(), null);
  } finally {
    env.cleanup();
  }
});

test("PAT vault stays in its tab and expires on replacement or logout", () => {
  const env = setupMockStorage();
  try {
    beginLocalSession("personal", "pat-one");
    const asr = { provider: "test", model: "speech", base_url: "https://example.invalid", api_key: "speech-only" };
    saveLocalAsr(asr);
    assert.deepEqual(readLocalByokVault().asr, asr);
    const original = currentLocalByokScope();
    beginLocalSession("personal", "pat-new");
    assert.notEqual(currentLocalByokScope(), original, "late responses cannot write into a replacement PAT vault");
    assert.equal(encodeLocalByokHeader(), null);
    saveLocalAsr(asr);
    const dump = (s) => Array.from({ length: s.length }, (_, i) => s.getItem(s.key(i))).join();
    assert.doesNotMatch(dump(localStorage), /speech-only/);
    switchLocalWorkspace("second");
    assert.equal(encodeLocalByokHeader(), null);
    beginLocalSession("personal", "pat-two");
    assert.equal(encodeLocalByokHeader(), null);
    assert.doesNotMatch(dump(sessionStorage), /speech-only/);
    saveLocalAsr(asr);
    clearLocalSession();
    assert.doesNotMatch(dump(sessionStorage), /speech-only/);
  } finally {
    env.cleanup();
  }
});

test("A candidate cannot bypass verification via the fast slot, and storage failures never report success", () => {
  const env = setupMockStorage();
  try {
    const { extra_models: [candidate] } = saveLocalLlmCandidate({
      provider: "custom", provider_id: "custom", label: "candidate",
      base_url: "https://gateway.invalid/v1", model: "pending", api_key: "test-only",
      capabilities: { vision: false, native_pdf: false, reasoning: false },
    });
    assert.throws(() => saveLocalFastLlm(candidate));
    assert.equal(encodeLocalByokHeader(), null);
    localStorage.setItem = () => { throw new Error("quota"); };
    assert.throws(() => saveLocalLlm({ ...candidate, verified: true }), /quota/);
    assert.equal(encodeLocalByokHeader(), null);
  } finally {
    env.cleanup();
  }
});

test("chat and retry attach the chosen model, never unrelated verified candidates", async () => {
  const env = setupMockStorage();
  const wire = [];
  globalThis.fetch = async (_, init) => {
    const raw = new Headers(init.headers).get(LOCAL_BYOK_HEADER_NAME);
    wire.push(raw ? JSON.parse(Buffer.from(raw, "base64").toString("utf8")) : {});
    return Response.json({});
  };
  try {
    const entry = (provider, model) => ({
      provider, provider_id: provider, label: model, model,
      base_url: "https://example.invalid/v1", api_key: "fixture-" + provider,
    });
    saveLocalLlm(entry("first", "same"));
    saveLocalLlm(entry("second", "same"));
    saveLocalLlm(entry("main", "core"));
    saveLocalLlmCandidate(entry("unchecked", "pending"));
    const send = (path, model_id) => localFetch(path, { method: "POST", body: JSON.stringify({ model_id }) });
    const path = "/study/sessions/1/messages";
    await send(path);
    assert.deepEqual(Object.keys(wire.at(-1)), ["llm"]);
    assert.equal(wire.at(-1).llm.provider, "main");
    for (const route of [path, path + "/3/retry?from=history"]) {
      await send(route, "local::first::same");
      assert.deepEqual(Object.keys(wire.at(-1)), ["llm"]);
      assert.equal(wire.at(-1).llm.api_key, "fixture-first");
    // A fully qualified server ID can look like a browser alias. Only the
    // picker can disambiguate that reference using the full registry.
    for (const id of ["first::same", "core", "same"]) {
      await send(route, id);
      assert.deepEqual(wire.at(-1), {});
    }
    }
    await send(path, "edge::machine::same");
    assert.deepEqual(wire.at(-1), {});
    const before = wire.length;
    await assert.rejects(async () => send(path, "local::unchecked::pending"), /模型|model/i);
    await assert.rejects(async () => send(path, "local::missing::same"), /模型|model/i);
    assert.equal(wire.length, before);
    await localFetch("/settings/models?fresh=1");
    assert.deepEqual(wire.at(-1).models.map(m => m.provider).sort(), ["first", "second"]);
    assert.equal(wire.at(-1).llm.provider, "main");
    await localFetch("/settings/overview");
    assert.deepEqual(Object.keys(wire.at(-1)), ["llm"]);
    await send("/study/sessions/1/import-materials");
    assert.equal(wire.at(-1).models.length, 2);
    await send("/study/sessions/1/messages/3/interrupt", "local::first::same");
    assert.deepEqual(wire.at(-1), {});
    const other = readLocalByokVault().extra_models.find(m => m.provider === "second");
    saveLocalFastLlm(other);
    await send(path);
    assert.equal(wire.at(-1).llm.provider, "main");
    assert.equal(wire.at(-1).fast_llm.provider, "second");
    assert.equal(wire.at(-1).models, undefined);
    await send(path, other.model_id);
    assert.deepEqual(Object.keys(wire.at(-1)), ["llm"]);
    assert.equal(wire.at(-1).llm.provider, "second");
    await send(path, "edge::machine::same");
    assert.deepEqual(wire.at(-1), {});
    saveLocalLlm({ ...other, api_key: "rotated-fixture" });
    assert.equal(readLocalByokVault().fast_llm.api_key, "rotated-fixture");
  } finally {
    env.cleanup();
  }
});

test("browser vault only accompanies operations that need each credential", async () => {
  const env = setupMockStorage();
  let kinds;
  globalThis.fetch = async (_, init) => {
    const raw = new Headers(init.headers).get(LOCAL_BYOK_HEADER_NAME);
    kinds = raw ? Object.keys(JSON.parse(Buffer.from(raw, "base64").toString("utf8"))).sort() : [];
    return Response.json({});
  };
  try {
    const entry = { provider: "test", base_url: "https://example.invalid", model: "fixture", api_key: "fixture" };
    saveLocalLlm({ ...entry, provider_id: "test", label: "Test" });
    saveLocalAsr(entry);
    saveLocalTts({ ...entry, voice: "test" });
    const check = async (path, expected, method = "GET", body, approvalTool) => {
      await localFetch(path, { method, body }, approvalTool);
      assert.deepEqual(kinds, expected, method + " " + path);
    };
    for (const path of [
      "/auth/me", "/devices?online=1", "/study/sessions/1/messages/2/stream", "/study/sessions",
      "/packs", "/projects", "/bank?page=1", "/settings/export", "/tasks", "/tasks/abc/stream",
      "/memory", "/exams/1/report", "/runtime/storage-quota", "/new-api",
    ]) await check(path, []);
    for (const path of [
      "/auth/logout", "/devices/pair/start", "/telemetry/events", "/product-feedback",
      "/feedback/snapshot", "/tasks/errors/report", "/settings/local-byok/test", "/tasks/id/cancel",
      "/study/sessions/2/messages/3/interrupt", "/exams/1/answers", "/new-api",
      "/study/sessions", "/study/sessions/2/practices", "/study/practices/4/assistance",
      "/study/practices/4/skip", "/study/practices/4/retest", "/study/cards/5/review",
      "/study/cards/5/reveal", "/study/sessions/3/unknown", "/study/other/7/answers",
      "/study/practices/4/answers/debug", "/study/sessions/2/messages/3/feedback",
    ]) await check(path, [], "POST");
    await check("/settings/models", ["llm"]);
    await check("/settings/overview?force=1", ["llm"]);
    await check("/onboarding/state", ["llm"]);
    await check("/twin/profile", ["llm"]);
    await check("/audio/capabilities", ["asr", "tts"]);
    await check("/library/summary", ["asr", "tts"]);
    await check("/audio/transcribe", ["asr"], "POST");
    await check("/debrief/7/audit", ["llm"], "POST");
    for (const path of ["/debrief/import", "/debrief/7/swap-speakers", "/debrief/7/feedback",
      "/debrief/7/commit", "/debrief/7/audit/debug", "/debrief/not-a-number/audit"]) {
      await check(path, [], "POST");
    }
    for (const name of ["debrief_batch_commit", "voice_mock_retest_batch", "propose_settings_patch", undefined]) {
      await check("/tool-invocations/2/approve", [], "POST", "{}", name);
    }
    for (const name of ["run_workflow", "propose_resource_change"]) {
      await check("/tool-invocations/2/approve", ["llm", "tts"], "POST", "{}", name);
      await check("/tool-invocations/2/reject", [], "POST", "{}", name);
      await check("/tool-invocations/2/changes/approve", [], "POST", "{}", name);
    }
    await check("/audio/speech", ["tts"], "POST");
    await check("/podcasts/import", ["llm"], "POST");
    await check("/podcasts/commute", ["llm", "tts"], "POST", JSON.stringify({ topic: "练习" }));
    await check("/podcasts/commute", ["tts"], "POST", JSON.stringify({
      confirm_save_question: true, preview: { script: "确认原文" },
    }));
    await check("/podcasts/commute", [], "POST", JSON.stringify({ confirm_save_question: true }));
    await check("/podcasts/commute", [], "POST", "invalid");
    await check("/podcasts/commute/history", [], "POST");
    await check("/podcasts/episodes/invalid/retry", [], "POST");
    await check("/podcasts/playlists/1/synthesize", [], "POST");
    await check("/podcasts/episodes/2/synthesize", ["tts"], "POST");
    await check("/podcasts/episodes/2/regenerate-stream", ["tts"], "POST");
    await check("/podcasts/episodes/2/retry", ["llm", "tts"], "POST");
    await check("/podcasts/playlists", [], "POST");
    await check("/exams/3/submit", ["llm"], "POST");
    await check("/tasks/live-exam", ["llm"], "POST");
    await check("/study/sessions/2/messages", ["llm", "tts"], "POST");
    await check("/study/sessions/2/messages/3/retry", ["llm", "tts"], "POST");
    for (const path of [
      "/study/practices/4/answers", "/study/practices/4/answers/?view=short",
      "/study/sessions/2/note-jobs", "/study/sessions/3/interview-question",
      "/study/sessions/2/import-materials", "/study/sessions/2/import-staging/commit",
      "/study/note-jobs/4/retry", "/study/notes/3/cards",
    ]) await check(path, ["llm"], "POST");
  } finally {
    env.cleanup();
  }
});

test("live replay and fork send just the requested verified browser slot, no unrelated catalogue", async () => {
  const env = setupMockStorage();
  const calls = [];
  globalThis.fetch = async (_, init) => {
    const raw = new Headers(init.headers).get(LOCAL_BYOK_HEADER_NAME);
    calls.push(raw ? JSON.parse(Buffer.from(raw, "base64").toString("utf8")) : {});
    return Response.json({});
  };
  try {
    const entry = (provider) => ({
      provider, provider_id: provider, label: provider, model: "same",
      base_url: "https://example.invalid/v1", api_key: "test-request-" + provider,
    });
    saveLocalLlm(entry("extra"));
    saveLocalLlm(entry("other"));
    saveLocalLlm(entry("main"));
    saveLocalFastLlm({ ...entry("fast"), model_id: "local::fast::same", verified: true });
    saveLocalLlmCandidate(entry("unchecked"));
    const send = (action, body) => localFetch("/ops/trajectories/26/" + action + "?v=2",
      { method: "POST", body: JSON.stringify(body) });
    for (const action of ["replay", "fork"]) {
      const options = action === "replay" ? { replay_mode: "frozen_tools" } : { fork_from_step: 0 };
      for (const provider of ["main", "fast", "extra"]) {
        await send(action, { ...options, model_override: " local::" + provider + "::same " });
        assert.deepEqual(Object.keys(calls.at(-1)), ["llm"]);
        assert.equal(calls.at(-1).llm.api_key, "test-request-" + provider);
      }
      const before = calls.length;
      for (const provider of ["removed", "unchecked"]) {
        await assert.rejects(send(action, { ...options, model_override: "local::" + provider + "::same" }), /模型|model/i);
      }
      assert.equal(calls.length, before);
      await send(action, { ...options, model_override: "edge::daemon::same" });
      assert.deepEqual(calls.at(-1), {});
      await send(action, options);
      assert.equal(calls.at(-1).llm.provider, "main");
    }
    await send("replay", { replay_mode: "frozen_recorded" });
    assert.deepEqual(calls.at(-1), {});
    await send("export", { model_override: "local::extra::same" });
    assert.deepEqual(calls.at(-1), {});
    await localFetch("/ops/trajectories/26/replay");
    assert.deepEqual(calls.at(-1), {});
  } finally {
    env.cleanup();
  }
});

test("voice-companion routes strictly scope BYOK vault credentials per endpoint", async () => {
  const env = setupMockStorage();
  try {
    saveLocalLlm({
      provider: "volcengine",
      provider_id: "volcengine",
      label: "Doubao",
      base_url: "https://ark.cn-beijing.volces.com/api/v3",
      model: "doubao-seed-1-6",
      api_key: "sk-llm-vc",
      capabilities: { vision: false, native_pdf: false, reasoning: false },
    });
    saveLocalAsr({
      provider: "siliconflow",
      base_url: "https://api.siliconflow.cn/v1/audio/transcriptions",
      model: "FunAudioLLM/SenseVoiceSmall",
      api_key: "sk-asr-vc",
    });
    saveLocalTts({
      provider: "siliconflow",
      base_url: "https://api.siliconflow.cn/v1/audio/speech",
      model: "FunAudioLLM/CosyVoice2-0.5B",
      voice: "alex",
      api_key: "sk-tts-vc",
    });

    const seen = [];
    globalThis.fetch = async (_url, init) => {
      const raw = init?.headers?.[LOCAL_BYOK_HEADER_NAME];
      seen.push(raw ? JSON.parse(Buffer.from(raw, "base64").toString("utf8")) : {});
      return new Response("{}", { status: 200 });
    };

    await localFetch("/voice-companion/sessions", { method: "POST", body: "{}" });
    assert.deepEqual(Object.keys(seen.at(-1)).sort(), ["asr", "tts"]);

    await localFetch("/voice-companion/sessions/42/finish-note", { method: "POST", body: "{}" });
    assert.ok(seen.at(-1).llm, "finish-note must include LLM credential");
    assert.equal(seen.at(-1).asr, undefined, "finish-note must not leak ASR key");
    assert.equal(seen.at(-1).tts, undefined, "finish-note must not leak TTS key");

    await localFetch("/voice-companion/unknown", { method: "POST", body: "{}" });
    assert.deepEqual(seen.at(-1), {});
  } finally {
    env.cleanup();
  }
});
