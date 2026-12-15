import assert from "node:assert/strict";
import { test } from "node:test";
import React from "react";
import { act, create } from "react-test-renderer";
import { setLocale } from "../src/i18n.ts";
import { RagRetrievalSection } from "../src/interview/settings/RagRetrievalSection.tsx";

function setupBrowserEnv({ mobile = false, fetchHandler }) {
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevDocument = Object.getOwnPropertyDescriptor(globalThis, "document");

  const map = new Map();
  const storage = {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };

  const timers = [];
  const win = {
    innerWidth: mobile ? 390 : 1440,
    location: { origin: "http://127.0.0.1:5173", pathname: "/settings", search: "" },
    localStorage: storage,
    matchMedia: (query) => ({
      matches: mobile && query.includes("max-width"),
      media: query,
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
    setInterval(fn, ms) {
      const id = timers.length + 1;
      timers.push({ id, fn, ms, cleared: false });
      return id;
    },
    clearInterval(id) {
      const found = timers.find((t) => t.id === id);
      if (found) found.cleared = true;
    },
  };

  Object.defineProperty(globalThis, "localStorage", { value: storage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: { documentElement: { lang: "zh-CN" } },
    configurable: true,
    writable: true,
  });
  Object.defineProperty(globalThis, "fetch", { value: fetchHandler, configurable: true, writable: true });
  setLocale("zh");

  return {
    cleanup() {
      if (prevWindow) Object.defineProperty(globalThis, "window", prevWindow);
      else delete globalThis.window;
      if (prevFetch) Object.defineProperty(globalThis, "fetch", prevFetch);
      else delete globalThis.fetch;
      if (prevStorage) Object.defineProperty(globalThis, "localStorage", prevStorage);
      else delete globalThis.localStorage;
      if (prevDocument) Object.defineProperty(globalThis, "document", prevDocument);
      else delete globalThis.document;
    },
  };
}

function jsonResp(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function collectText(node) {
  if (node == null) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join("");
  return collectText(node.children);
}

const LOCAL_DEFAULT = {
  editable: true,
  deployment_mode: "local_self_hosted",
  active_mode: "lexical_only",
  configured: false,
  provider: "siliconflow",
  base_url: "https://api.siliconflow.cn/v1",
  embedding_model: "Qwen/Qwen3-Embedding-4B",
  embedding_dim: 512,
  rerank_model: "Qwen/Qwen3-Reranker-4B",
  rerank_active: false,
  api_key_masked: null,
  has_saved_key: false,
  source: "none",
  doc_count: 14,
  stale_doc_count: 0,
  reindex: { running: false, total: 0, done: 0, failed: 0 },
};

test("RagRetrievalSection renders nothing and makes zero requests on mobile viewports", async () => {
  const calls = [];
  const env = setupBrowserEnv({
    mobile: true,
    fetchHandler: async (url) => {
      calls.push(String(url));
      return jsonResp(LOCAL_DEFAULT);
    },
  });
  try {
    let renderer;
    await act(async () => {
      renderer = create(React.createElement(RagRetrievalSection));
    });
    assert.equal(renderer.toJSON(), null);
    assert.equal(calls.length, 0);
    await act(async () => {
      renderer.unmount();
    });
  } finally {
    env.cleanup();
  }
});

test("RagRetrievalSection renders only quiet read-only strip in cloud_managed mode", async () => {
  const env = setupBrowserEnv({
    mobile: false,
    fetchHandler: async () =>
      jsonResp({
        editable: false,
        deployment_mode: "cloud_managed",
        active_mode: "remote",
        configured: true,
        doc_count: 8,
        stale_doc_count: 0,
        reindex: { running: false, total: 0, done: 0, failed: 0 },
      }),
  });
  try {
    let renderer;
    await act(async () => {
      renderer = create(React.createElement(RagRetrievalSection));
      await Promise.resolve();
      await Promise.resolve();
    });
    const text = collectText(renderer.toJSON());
    assert.match(text, /资料搜索增强已由平台统一配置并托管/);
    assert.equal(renderer.root.findAllByProps({ "data-testid": "rag-api-key-input" }).length, 0);
    assert.equal(renderer.root.findAllByProps({ "data-testid": "rag-save-btn" }).length, 0);
    await act(async () => {
      renderer.unmount();
    });
  } finally {
    env.cleanup();
  }
});

test("RagRetrievalSection saves directly without modal, shows auto background reindex progress, and resets immediately", async () => {
  const calls = [];
  const env = setupBrowserEnv({
    mobile: false,
    fetchHandler: async (url, init = {}) => {
      const method = String(init.method || "GET").toUpperCase();
      calls.push({ method, url: String(url), body: init.body ? JSON.parse(String(init.body)) : null });
      if (method === "GET") return jsonResp(LOCAL_DEFAULT);
      if (method === "PUT") {
        return jsonResp({
          ...LOCAL_DEFAULT,
          active_mode: "remote",
          configured: true,
          has_saved_key: true,
          api_key_masked: "sk-dem••••••••••••8f2a",
          reindex: { running: true, total: 14, done: 5, failed: 0 },
        });
      }
      if (method === "DELETE") return jsonResp(LOCAL_DEFAULT);
      return jsonResp({}, 404);
    },
  });
  try {
    let renderer;
    await act(async () => {
      renderer = create(React.createElement(RagRetrievalSection));
      await Promise.resolve();
      await Promise.resolve();
    });

    const keyInput = renderer.root.findByProps({ "data-testid": "rag-api-key-input" });
    await act(async () => {
      keyInput.props.onChange({ target: { value: "sk-demo-test-key-8f2a" } });
    });

    const saveBtn = renderer.root.findByProps({ "data-testid": "rag-save-btn" });
    await act(async () => {
      saveBtn.props.onClick();
      await Promise.resolve();
      await Promise.resolve();
    });

    const putCall = calls.find((c) => c.method === "PUT");
    assert.ok(putCall, "PUT /settings/rag should fire directly without confirmation dialog");
    assert.equal(putCall.body.api_key, "sk-demo-test-key-8f2a");

    const progressNode = renderer.root.findByProps({ "data-testid": "rag-reindex-progress" });
    assert.match(collectText(progressNode.children), /5 \/ 14 篇/);

    const maskedNode = renderer.root.findByProps({ "data-testid": "rag-masked-key" });
    assert.match(collectText(maskedNode.children), /sk-dem••••••••••••8f2a/);

    const resetBtn = renderer.root.findByProps({ "data-testid": "rag-reset-btn" });
    await act(async () => {
      resetBtn.props.onClick();
      await Promise.resolve();
      await Promise.resolve();
    });

    assert.ok(calls.some((c) => c.method === "DELETE"));
    const statusStrip = renderer.root.findByProps({ "data-testid": "rag-status-strip" });
    assert.match(collectText(statusStrip.children), /本机基础搜索/);

    await act(async () => {
      renderer.unmount();
    });
  } finally {
    env.cleanup();
  }
});
