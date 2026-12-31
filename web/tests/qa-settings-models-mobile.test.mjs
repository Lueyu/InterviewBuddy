import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { beginCookieWorkspace, clearLocalSession } from "../src/api/localTransport.ts";
import { api } from "../src/api/client.ts";
import { setLocale } from "../src/i18n.ts";
import { LocalModelSetupPanel } from "../src/interview/settings/ModelsRegistryPanel.tsx";
import { clearLocalByokVault, saveLocalLlm } from "../src/interview/settings/localByokVault.ts";

function collectText(node) {
  if (!node) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (node.children) return node.children.map(collectText).join(" ");
  return "";
}

function flush() {
  return new Promise((r) => setTimeout(r, 0));
}

function setupMinimalDom(t) {
  const prev = {
    window: globalThis.window,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
    document: globalThis.document,
    fetch: globalThis.fetch,
  };
  const makeStore = () => {
    const map = new Map();
    return {
      getItem: (k) => (map.has(k) ? map.get(k) : null),
      setItem: (k, v) => map.set(k, String(v)),
      removeItem: (k) => map.delete(k),
      clear: () => map.clear(),
    };
  };
  globalThis.localStorage = makeStore();
  globalThis.sessionStorage = makeStore();
  globalThis.window = {
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => true,
    matchMedia: () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }),
  };
  globalThis.document = {
    documentElement: { dataset: {}, lang: "zh-CN", setAttribute: () => {} },
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  globalThis.fetch = async () => Response.json({});
  t.after(() => {
    setLocale("zh-CN");
    clearLocalByokVault();
    clearLocalSession();
    for (const [k, v] of Object.entries(prev)) {
      if (v === undefined) delete globalThis[k];
      else globalThis[k] = v;
    }
  });
}

async function renderPanelWithModels(t, payload, locale = "zh-CN") {
  setLocale(locale);
  const mock = t.mock.method(api, "get", async (url) => {
    if (url === "/settings/models") return payload;
    return {};
  });
  let view;
  await act(async () => {
    view = create(h(MemoryRouter, null, h(LocalModelSetupPanel)));
  });
  await act(async () => {
    await flush();
    await flush();
  });
  const strip = view.root.findByProps({ "data-testid": "model-readiness-strip" });
  const main = strip.findByProps({ className: "lms-status-main" });
  const mode = strip.findByProps({ "data-testid": "model-readiness-mode" });
  const mainText = collectText(main);
  const modeText = collectText(mode);
  const browserTab = view.root.findByProps({ "data-testid": "mode-browser-local" });
  const daemonTab = view.root.findByProps({ "data-testid": "mode-edge-daemon" });
  const result = {
    mainText,
    modeText,
    browserTabText: collectText(browserTab),
    daemonTabText: collectText(daemonTab),
  };
  await act(async () => view.unmount());
  mock.mock.restore();
  return result;
}

test("ModelsRegistryPanel separates active model identity and mode tag without full-width parens", async (t) => {
  setupMinimalDom(t);

  const cloudSync = await renderPanelWithModels(t, {
    default_model_id: "stub::e2e-chat-model",
    fast_model_id: null,
    models: [],
    server_models: [{ id: "stub::e2e-chat-model", provider: "stub", provider_name: "E2E Local Stub", model: "e2e-chat-model" }],
    local_byok_only: false,
    has_cloud_byok: true,
  });
  assert.equal(cloudSync.mainText, "当前生效：E2E Local Stub · e2e-chat-model");
  assert.equal(cloudSync.modeText, "云端账号加密同步");
  assert.doesNotMatch(cloudSync.mainText, /[（()）]/);
  assert.doesNotMatch(cloudSync.modeText, /[（()）]/);
  assert.equal(cloudSync.browserTabText, "云端账号与浏览器保存");
  assert.equal(cloudSync.daemonTabText, "本机电脑助手（钥匙串直连）");

  const builtIn = await renderPanelWithModels(t, {
    default_model_id: "env::gpt",
    fast_model_id: null,
    models: [],
    server_models: [{ id: "env::gpt", provider: "openai", provider_name: "OpenAI", model: "gpt-4.1-mini" }],
    local_byok_only: false,
    has_cloud_byok: false,
  });
  assert.equal(builtIn.mainText, "当前生效：OpenAI · gpt-4.1-mini");
  assert.equal(builtIn.modeText, "服务端默认内置模型");
  assert.doesNotMatch(builtIn.modeText, /[（()）]/);

  const edgeDaemon = await renderPanelWithModels(t, {
    default_model_id: "edge::claude",
    fast_model_id: null,
    models: [],
    edge_models: [{ id: "edge::claude", provider: "anthropic", provider_name: "Anthropic", model: "claude-sonnet", is_default: true }],
    local_byok_only: true,
    has_cloud_byok: false,
  });
  assert.equal(edgeDaemon.mainText, "当前生效：Anthropic · claude-sonnet");
  assert.equal(edgeDaemon.modeText, "本机电脑助手直连");

  const cloudSyncEn = await renderPanelWithModels(
    t,
    {
      default_model_id: "stub::e2e-chat-model",
      fast_model_id: null,
      models: [],
      server_models: [{ id: "stub::e2e-chat-model", provider: "stub", provider_name: "E2E Local Stub", model: "e2e-chat-model" }],
      local_byok_only: false,
      has_cloud_byok: true,
    },
    "en",
  );
  assert.equal(cloudSyncEn.mainText, "Active: E2E Local Stub · e2e-chat-model");
  assert.equal(cloudSyncEn.modeText, "Encrypted in cloud account");

  beginCookieWorkspace("personal", 101);
  saveLocalLlm({
    provider: "deepseek",
    provider_id: "deepseek",
    label: "DeepSeek Chat",
    base_url: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    api_key: "sk-test-1234",
    capabilities: { vision: false, native_pdf: false, reasoning: false },
    verified: true,
    latency_ms: 88,
  });
  const browserLocal = await renderPanelWithModels(
    t,
    {
      default_model_id: null,
      fast_model_id: null,
      models: [],
      local_byok_only: true,
      has_cloud_byok: false,
    },
    "zh-CN",
  );
  assert.equal(browserLocal.mainText, "当前生效：DeepSeek · deepseek-chat");
  assert.equal(browserLocal.modeText, "本机浏览器保存 · 88 ms");
  assert.doesNotMatch(browserLocal.modeText, /[（()）]/);
});

test("mobile model storage segmented tabs use ::after 44px hit target, flex breathing room, and non-elliptical radii", async () => {
  const [mobileControls, lmsCss] = await Promise.all([
    readFile(new URL("../src/interview/mobile/mobile-controls.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/settings/local-model-setup.css", import.meta.url), "utf8"),
  ]);

  const legacySegRule = mobileControls.match(/\.interview-app :is\(([^)]*\.cp-auth-seg[^)]*)\)/)?.[1] ?? "";
  assert.doesNotMatch(legacySegRule, /lms-mode-segmented/, "lms-mode-segmented must not use legacy elliptical border-block patch");

  const segBlock = mobileControls.match(/\.interview-app \.lms-root \.lms-mode-segmented\s*\{([^}]+)\}/)?.[1] ?? "";
  assert.match(segBlock, /display:\s*flex/);
  assert.match(segBlock, /gap:\s*4px/);
  assert.match(segBlock, /border-radius:\s*12px/);

  const btnBlock = mobileControls.match(/\.interview-app \.lms-root \.lms-mode-segmented > \.lms-mode-btn\s*\{([^}]+)\}/)?.[1] ?? "";
  assert.match(btnBlock, /flex:\s*1 1 auto/);
  assert.match(btnBlock, /min-height:\s*var\(--cp-tab-height\)/);
  assert.doesNotMatch(btnBlock, /min-height:\s*44px/);
  assert.doesNotMatch(btnBlock, /border-block-width/);
  assert.match(btnBlock, /border-radius:\s*8px/);

  const afterBlock = mobileControls.match(/\.interview-app \.lms-root \.lms-mode-segmented > \.lms-mode-btn::after\s*\{([^}]+)\}/)?.[1] ?? "";
  assert.match(afterBlock, /content:\s*""/);
  assert.match(afterBlock, /position:\s*absolute/);
  assert.match(afterBlock, /left:\s*0/);
  assert.match(afterBlock, /right:\s*0/);
  assert.match(afterBlock, /height:\s*max\(100%,\s*var\(--cp-touch,\s*44px\)\)/);

  assert.match(lmsCss, /\.lms-status-text:has\(> \.lms-status-mode\)\s*\{[^}]*flex-wrap:\s*wrap/);
  assert.match(lmsCss, /\.lms-status-mode\s*\{[^}]*border-radius:\s*9999px/);
});
