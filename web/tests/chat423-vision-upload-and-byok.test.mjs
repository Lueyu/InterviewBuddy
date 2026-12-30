import { beginCookieWorkspace } from "../src/api/localTransport.ts";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  readLocalByokVault,
  saveLocalLlm,
  inferLocalModelCapabilities,
} from "../src/interview/settings/localByokVault.ts";

function installMemoryStorage() {
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => {
      store.set(k, String(v));
    },
    removeItem: (k) => {
      store.delete(k);
    },
    clear: () => store.clear(),
  };
  return store;
}

test("inferLocalModelCapabilities detects kimi-k3.1-pro vision and upgrades legacy localStorage vault", () => {
  installMemoryStorage();
  beginCookieWorkspace("personal", 101);

  // Simulate legacy localStorage saved BEFORE this fix (vision: false for custom kimi-k3.1-pro)
  globalThis.localStorage.setItem(
    "cp:u:101:ws:personal:ib.local_byok.v1",
    JSON.stringify({
      version: 1,
      llm: {
        provider: "custom",
        provider_id: "custom",
        label: "自定义兼容 · kimi-k3.1-pro",
        base_url: "https://gateway.invalid/v1",
        model: "kimi-k3.1-pro",
        model_id: "local::custom::kimi-k3.1-pro",
        api_key: "sk-test-kimi",
        capabilities: { vision: false, native_pdf: false, reasoning: false },
      },
      fast_llm: null,
      extra_models: [
        {
          provider: "custom",
          provider_id: "custom",
          label: "自定义兼容 · kimi-k3.1-pro",
          base_url: "https://gateway.invalid/v1",
          model: "kimi-k3.1-pro",
          model_id: "local::custom::kimi-k3.1-pro",
          api_key: "sk-test-kimi",
          capabilities: { vision: false, native_pdf: false, reasoning: false },
        },
      ],
      tts: null,
      asr: null,
    }),
  );

  assert.equal(inferLocalModelCapabilities("kimi-k3.1-pro").vision, true);
  assert.equal(inferLocalModelCapabilities("deepseek-chat").vision, false);
  assert.equal(inferLocalModelCapabilities("my-private-vlm", { vision: true }).vision, true);

  const vault = readLocalByokVault();
  assert.equal(vault.llm?.capabilities.vision, true);
  assert.equal(vault.extra_models[0]?.capabilities.vision, true);

  // Saving a fresh custom kimi-k3.1-pro without explicit vision flag also gets vision=true
  const updated = saveLocalLlm({
    provider: "custom",
    provider_id: "custom",
    label: "自定义兼容 · kimi-k3.1-pro",
    base_url: "https://gateway.invalid/v1",
    model: "kimi-k3.1-pro",
    api_key: "sk-test-kimi",
    capabilities: { vision: false, native_pdf: false, reasoning: false },
  });
  assert.equal(updated.llm?.capabilities.vision, true);
});

test("ChatWorkspace raises multi-file attachment cap to 20 and avoids blind retry on failed import", () => {
  const src = [
    fs.readFileSync(path.resolve("src/interview/chat/ChatWorkspace.tsx"), "utf8"),
    fs.readFileSync(path.resolve("src/interview/chat/useChatHeaderAndMedia.ts"), "utf8"),
  ].join("\n");
  assert.match(src, /MAX_CHAT_UPLOAD_FILES\s*=\s*20/);
  assert.match(src, /单次最多同时上传\s*\$\{MAX_CHAT_UPLOAD_FILES\}\s*个附件|单次最多同时上传 20 个附件/);
  assert.match(src, /import_parse_failed|import_parse_error/);
});
