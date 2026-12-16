import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { setLocale, getLocale } from "../src/i18n.ts";
import { CloudTtsCard } from "../src/interview/settings/CloudTtsCard.tsx";
import { VoiceCallPod } from "../src/interview/voice/VoiceCallPod.tsx";

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join(" ");
  if (typeof node === "object" && "children" in node) return textOf(node.children);
  return "";
}

function setupEnv(t, fetchHandler) {
  const prevLocale = getLocale();
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  const prevLocal = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevSession = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  const prevUrl = Object.getOwnPropertyDescriptor(globalThis, "URL");

  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };

  const win = {
    innerWidth: 390,
    innerHeight: 844,
    localStorage: storage,
    sessionStorage: storage,
    location: { origin: "http://localhost:5173", pathname: "/settings", search: "" },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    setTimeout,
    clearTimeout,
    requestAnimationFrame: (cb) => setTimeout(cb, 0),
    confirm: () => true,
  };
  const doc = {
    visibilityState: "visible",
    documentElement: { dataset: {}, style: {} },
    body: { dataset: {}, style: {} },
    addEventListener() {},
    removeEventListener() {},
  };

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: storage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: storage, configurable: true, writable: true });
  globalThis.fetch = fetchHandler;

  t.after(() => {
    setLocale(prevLocale);
    if (prevWin) Object.defineProperty(globalThis, "window", prevWin); else delete globalThis.window;
    if (prevDoc) Object.defineProperty(globalThis, "document", prevDoc); else delete globalThis.document;
    if (prevFetch) Object.defineProperty(globalThis, "fetch", prevFetch); else delete globalThis.fetch;
    if (prevLocal) Object.defineProperty(globalThis, "localStorage", prevLocal); else delete globalThis.localStorage;
    if (prevSession) Object.defineProperty(globalThis, "sessionStorage", prevSession); else delete globalThis.sessionStorage;
    if (prevUrl) Object.defineProperty(globalThis, "URL", prevUrl);
  });
}

test("CloudTtsCard switches MiniMax/OpenAI presets, saves encrypted TTS settings, and runs live preview test", async (t) => {
  setLocale("zh-CN");
  const calls = [];
  setupEnv(t, async (url, init = {}) => {
    const path = new URL(String(url), "http://localhost:5173").pathname;
    const method = (init.method || "GET").toUpperCase();
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, path, body });

    if (path.endsWith("/settings/tts") && method === "GET") {
      return Response.json({ configured: false, active: false, provider: "siliconflow", source: "none" });
    }
    if (path.endsWith("/settings/tts") && method === "PUT") {
      return Response.json({
        configured: true,
        active: true,
        api_key_set: true,
        provider: body.provider,
        base_url: body.base_url,
        model: body.model,
        voice: body.voice,
        voice_secondary: body.voice_secondary,
        key_masked: "sk-o…7890",
        source: "workspace",
      });
    }
    if (path.endsWith("/settings/tts/test") && method === "POST") {
      return Response.json({
        ok: true,
        provider: body.provider,
        model: body.model,
        voice: body.voice,
        latency_ms: 312.5,
        bytes: 1024,
        content_type: "audio/mpeg",
        audio_base64: "",
      });
    }
    return Response.json({});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(CloudTtsCard, { label: (zh) => zh, defaultOpen: true }));
      await new Promise((r) => setTimeout(r, 20));
    });

    // Switch to OpenAI gpt-4o-mini-tts preset
    const openaiBtn = view.root.findByProps({ "data-testid": "tts-preset-openai" });
    await act(async () => {
      openaiBtn.props.onClick();
    });
    assert.equal(view.root.findByProps({ "data-testid": "tts-model-input" }).props.value, "gpt-4o-mini-tts");
    assert.equal(view.root.findByProps({ "data-testid": "tts-voice-primary-select" }).props.value, "coral");
    assert.equal(view.root.findByProps({ "data-testid": "tts-voice-secondary-select" }).props.value, "ash");

    // Enter key & save
    const keyInput = view.root.findByProps({ "data-testid": "tts-api-key-input" });
    await act(async () => {
      keyInput.props.onChange({ target: { value: "sk-openai-1234567890" } });
    });
    const form = view.root.findByProps({ "data-testid": "tts-settings-form" });
    await act(async () => {
      await form.props.onSubmit({ preventDefault() {} });
    });

    const putCall = calls.find((c) => c.method === "PUT" && c.path.endsWith("/settings/tts"));
    assert.ok(putCall);
    assert.equal(putCall.body.provider, "openai");
    assert.equal(putCall.body.voice, "coral");
    assert.equal(putCall.body.voice_secondary, "ash");

    // Run live preview test
    const testBtn = view.root.findByProps({ "data-testid": "tts-test-btn" });
    await act(async () => {
      await testBtn.props.onClick();
    });
    const receipt = view.root.findByProps({ "data-testid": "tts-test-receipt" });
    assert.match(textOf(receipt), /312\.5ms/);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

test("VoiceCallPod renders living acoustic orb, minimal setup copy, and voice setup link when unconfigured", async (t) => {
  setLocale("zh-CN");
  setupEnv(t, async (url) => {
    const path = new URL(String(url), "http://localhost:5173").pathname;
    if (path.endsWith("/audio/capabilities")) {
      return Response.json({ tts_configured: false, asr_configured: false, browser_fallback: true });
    }
    if (path.endsWith("/voice-mock/active")) {
      return Response.json({ active: null });
    }
    return Response.json({});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(VoiceCallPod, { defaultDurationMinutes: 15, english: false }));
      await new Promise((r) => setTimeout(r, 25));
    });

    const orb = view.root.findByProps({ "data-testid": "voice-pod-acoustic-orb" });
    assert.equal(orb.props["data-state"], "setup");

    const setupLink = view.root.findByProps({ "data-testid": "voice-pod-setup-audio-link" });
    assert.equal(setupLink.props.href, "/settings?tab=models&focus=tts");

    const fullText = textOf(view.toJSON());
    assert.match(fullText, /打字/);
    assert.match(fullText, /确认/);
    assert.doesNotMatch(fullText, /真题实测|自动出深度报告/);
    assert.doesNotMatch(fullText, /录音由语音服务转写，文字用于生成追问/);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});
