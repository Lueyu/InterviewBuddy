import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { setLocale, getLocale } from "../src/i18n.ts";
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
