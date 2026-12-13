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
  saveLocalTts,
} from "../src/interview/settings/localByokVault.ts";
import { localFetch, switchLocalWorkspace } from "../src/api/localTransport.ts";

function setupMockStorage() {
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  const map = new Map();
  const storage = {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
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
  return {
    dispatched,
    cleanup() {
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
    assert.equal(globalThis.localStorage.getItem(LOCAL_BYOK_STORAGE_KEY), null);
    assert.equal(encodeLocalByokHeader(), null);
  } finally {
    env.cleanup();
  }
});

test("localFetch attaches X-IB-Local-Model-Config for real workspaces and omits it in demo workspace", async () => {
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
