import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api } from "../src/api/client.ts";
import { setLocale } from "../src/i18n.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import BedsideVoicePage from "../src/interview/voice/BedsideVoicePage.tsx";
import { splitCompletedSentences } from "../src/interview/voice/useSentenceTts.ts";
import { VadDecisionEngine } from "../src/interview/voice/useVoiceActivityDetector.ts";
import { VoiceCallPod } from "../src/interview/voice/VoiceCallPod.tsx";

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join(" ");
  if (typeof node === "object" && "children" in node && node.children) {
    return textOf(node.children);
  }
  return "";
}

test("VadDecisionEngine adapts noise floor, discards <220ms coughs, and commits sustained speech after hangover", () => {
  const vad = new VadDecisionEngine({
    minSpeechRms: 0.018,
    confirmSpeechMs: 220,
    silenceHangoverMs: 1000,
    discardNoiseTimeoutMs: 400,
  });

  // 1. Calm ambient silence adapts floor smoothly without triggering capture
  let now = 0;
  for (let i = 0; i < 10; i += 1) {
    now += 40;
    const r = vad.feedFrame(0.005, now, false);
    assert.equal(r.action.type, "none");
    assert.equal(r.state, "monitoring");
  }

  // 2. Brief 120ms cough/click starts capture then discards without uploading
  now += 40;
  assert.equal(vad.feedFrame(0.05, now, false).action.type, "start_capture");
  now += 40;
  assert.equal(vad.feedFrame(0.05, now, false).action.type, "none");
  now += 40;
  assert.equal(vad.feedFrame(0.05, now, false).action.type, "none");
  let discarded = false;
  for (let i = 0; i < 12; i += 1) {
    now += 40;
    const r = vad.feedFrame(0.004, now, false);
    if (r.action.type === "discard_noise") discarded = true;
  }
  assert.equal(discarded, true, "Brief transient noise must be discarded locally");

  // 3. Genuine 600ms speech followed by 1000ms silence commits utterance with speechMs
  now += 40;
  assert.equal(vad.feedFrame(0.06, now, false).action.type, "start_capture");
  for (let i = 0; i < 14; i += 1) {
    now += 40;
    const r = vad.feedFrame(0.06, now, false);
    assert.equal(r.action.type, "none");
  }
  assert.equal(vad.isConfirmedSpeech(), true);

  let committed = null;
  for (let i = 0; i < 28; i += 1) {
    now += 40;
    const r = vad.feedFrame(0.004, now, false);
    if (r.action.type === "commit_utterance") {
      committed = r.action;
      break;
    }
  }
  assert.ok(committed, "Sustained speech must commit after silence hangover");
  assert.ok(committed.speechMs >= 560, `Expected speechMs >= 560, got ${committed.speechMs}`);
});

test("VadDecisionEngine rejects moderate speaker echo during playback, triggers barge-in on sustained user voice, and guards reverb tail", () => {
  const vad = new VadDecisionEngine({
    bargeInMinRms: 0.04,
    bargeInConfirmMs: 240,
    postPlaybackGuardMs: 240,
  });

  let now = 0;
  // Moderate speaker echo during playback (0.028 < 0.04) must NOT trigger barge-in
  for (let i = 0; i < 12; i += 1) {
    now += 40;
    const r = vad.feedFrame(0.028, now, true);
    assert.equal(r.action.type, "none");
  }

  // Right after playback ends, speaker reverb tail inside 240ms cooldown must NOT trigger start_capture
  now += 40;
  assert.equal(vad.feedFrame(0.03, now, false).action.type, "none");
  now += 80;
  assert.equal(vad.feedFrame(0.03, now, false).action.type, "none");

  // Genuine user voice (0.075) sustained >= 240ms while AI is speaking triggers barge_in
  let bargedIn = false;
  for (let i = 0; i < 8; i += 1) {
    now += 40;
    const r = vad.feedFrame(0.075, now, true);
    if (r.action.type === "barge_in") {
      bargedIn = true;
      break;
    }
  }
  assert.equal(bargedIn, true, "Sustained voice above barge-in threshold must interrupt AI playback");
  assert.equal(vad.isCapturing(), true, "Barge-in must seamlessly stay capturing user utterance");
});

test("splitCompletedSentences fast-flushes only segment 0 on comma/colon when fastFirstClauseMinChars is enabled", () => {
  const text = "关于 Edge WSS 断线重连时的幂等保护，离线邮箱会在重连瞬间排空，同时避免旧轮询重复消费任务。";
  const fast = splitCompletedSentences(text, { final: false, fastFirstClauseMinChars: 14 });
  assert.equal(fast.sentences.length, 2);
  assert.equal(fast.sentences[0], "关于 Edge WSS 断线重连时的幂等保护，");
  assert.equal(fast.sentences[1], "离线邮箱会在重连瞬间排空，同时避免旧轮询重复消费任务。");

  // Default behavior without fastFirstClauseMinChars keeps full sentence intact
  const normal = splitCompletedSentences(text, { final: false });
  assert.equal(normal.sentences.length, 1);
});

function setupVoiceUiEnv(t) {
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
    Audio: Object.getOwnPropertyDescriptor(globalThis, "Audio"),
    AudioContext: Object.getOwnPropertyDescriptor(globalThis, "AudioContext"),
    MediaRecorder: Object.getOwnPropertyDescriptor(globalThis, "MediaRecorder"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
  };

  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };

  class FakeAudio {
    src = "";
    paused = true;
    onended = null;
    onerror = null;
    async play() {
      this.paused = false;
      if (this.src.startsWith("data:audio/wav")) return;
      setTimeout(() => {
        if (!this.paused) this.onended?.();
      }, 6);
    }
    pause() {
      this.paused = true;
    }
    removeAttribute() {
      this.src = "";
    }
    load() {}
  }

  class FakeAudioContext {
    state = "running";
    async resume() {}
    async close() {}
    createBuffer() { return {}; }
    createBufferSource() { return { buffer: null, connect() {}, start() {} }; }
    createMediaStreamSource() { return { connect() {} }; }
    createAnalyser() {
      return { fftSize: 512, smoothingTimeConstant: 0.5, getFloatTimeDomainData() {} };
    }
    destination = {};
  }

  class FakeMediaRecorder {
    static isTypeSupported(m) { return m === "audio/webm;codecs=opus"; }
    state = "inactive";
    start() { this.state = "recording"; }
    stop() { this.state = "inactive"; this.onstop?.(); }
  }

  const doc = {
    visibilityState: "visible",
    documentElement: { dataset: {}, style: {} },
    body: { dataset: {}, style: {} },
    addEventListener() {},
    removeEventListener() {},
  };
  const win = {
    innerWidth: 1440,
    innerHeight: 900,
    localStorage: storage,
    Audio: FakeAudio,
    AudioContext: FakeAudioContext,
    speechSynthesis: { getVoices: () => [], speak() {}, cancel() {} },
    addEventListener() {},
    removeEventListener() {},
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  };

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: storage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "Audio", { value: FakeAudio, configurable: true, writable: true });
  Object.defineProperty(globalThis, "AudioContext", { value: FakeAudioContext, configurable: true, writable: true });
  Object.defineProperty(globalThis, "MediaRecorder", { value: FakeMediaRecorder, configurable: true, writable: true });
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    writable: true,
    value: {
      language: "zh-CN",
      mediaDevices: {
        getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }),
      },
      wakeLock: {
        request: async () => ({ released: false, async release() {}, addEventListener() {} }),
      },
    },
  });

  t.after(() => {
    for (const [k, d] of Object.entries(prev)) {
      if (!d) delete globalThis[k];
      else Object.defineProperty(globalThis, k, d);
    }
  });
}

test("BedsideVoicePage shows honest degraded recovery when ASR is unconfigured and toggles Hands-Free / Tap mode", async (t) => {
  setupVoiceUiEnv(t);
  setLocale("zh-CN");
  t.mock.method(api, "post", async (path) => {
    if (path === "/voice-companion/sessions") {
      return {
        ok: true,
        session_id: 501,
        resumed: false,
        title: "语音伴学",
        status: "active",
        channel: "voice_companion",
        grounding: { project_names: ["InterviewBuddy"], project_cards_count: 2, active_jd_title: "AI Agent 工程师" },
        audio: { asr_configured: false, tts_configured: false, asr_provider: "", asr_model: "", tts_provider: "", tts_model: "" },
      };
    }
    return {};
  });
  t.mock.method(api, "get", async () => ({ tts_configured: false, asr_configured: false }));

  let view;
  await act(async () => {
    view = create(
      h(
        WorkspaceSessionProviderForTest,
        { activeWorkspace: "personal", demoReadonly: false },
        h(
          MemoryRouter,
          { initialEntries: ["/voice"] },
          h(Routes, null, h(Route, { path: "/voice", element: h(BedsideVoicePage) })),
        ),
      ),
    );
    await new Promise((r) => setTimeout(r, 30));
  });

  const degraded = view.root.findByProps({ "data-testid": "bedside-degraded-recovery" });
  const copy = textOf(degraded);
  assert.ok(copy.includes("尚未配置语音转写服务"));
  assert.ok(copy.includes("去配置语音服务"));
  assert.ok(!copy.includes("ASR_UNCONFIGURED"), "Must never leak internal error enum strings");
  assert.ok(!copy.includes("degraded_no_llm"), "Must never leak internal mode enums");

  // Toggle hands-free -> tap mode
  const root = view.root.findByProps({ "data-testid": "bedside-voice-page" });
  assert.equal(root.props["data-duplex-mode"], "hands_free");
  await act(async () => {
    view.root.findByProps({ "data-testid": "bedside-mode-tap-btn" }).props.onClick();
  });
  assert.equal(root.props["data-duplex-mode"], "tap");

  await act(async () => view.unmount());
});

test("VoiceCallPod uses sentence-level streaming TTS (stream: true) and renders Hands-Free duplex controls", async (t) => {
  setupVoiceUiEnv(t);
  setLocale("zh-CN");
  const speechBodies = [];

  t.mock.method(api, "get", async (path) => {
    if (path === "/audio/capabilities") {
      return { tts_configured: true, asr_configured: true, tts_streaming: true };
    }
    if (path === "/voice-mock/current") {
      return {
        ok: true,
        session_id: 707,
        status: "active",
        interviewer_text: "先说说你项目里的 Edge WSS 通道设计，断网重连怎么保证幂等？",
        state: {
          version: 1,
          duration_minutes: 30,
          base_duration_minutes: 30,
          elapsed_seconds: 12,
          current_question_index: 1,
          question_count: 6,
          hint: "",
        },
      };
    }
    return {};
  });

  globalThis.fetch = async (url, opts) => {
    if (String(url).includes("/audio/speech")) {
      speechBodies.push(JSON.parse(String(opts?.body || "{}")));
      return new Response(new Uint8Array([0xff, 0xfb, 0x90, 0x00]), {
        status: 200,
        headers: { "content-type": "audio/mpeg", "x-audio-stream": "chunked" },
      });
    }
    return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
  };

  let view;
  await act(async () => {
    view = create(h(MemoryRouter, null, h(VoiceCallPod)));
    await new Promise((r) => setTimeout(r, 30));
  });

  // Hands-free mode toggle present
  assert.ok(view.root.findAllByProps({ "data-testid": "voice-pod-mode-handsfree-btn" }).length >= 1);

  // Trigger replay -> fires sentence-level streaming TTS with stream: true and fast first clause split
  await act(async () => {
    view.root.findByProps({ "data-testid": "voice-pod-play-btn" }).props.onClick();
    await new Promise((r) => setTimeout(r, 60));
  });

  assert.ok(speechBodies.length >= 2, `Expected multi-clause streaming TTS, got ${speechBodies.length}`);
  assert.equal(speechBodies[0].stream, true);
  assert.ok(speechBodies[0].text.endsWith("，"), `Expected fast first clause split, got: ${speechBodies[0].text}`);

  await act(async () => view.unmount());
});

test("Review regressions: VadDecisionEngine dynamic maxUtteranceMs, ASCII comma live guard, portal CSS tokens, and dark-mode blackout specificity", async () => {
  const { readFileSync } = await import("node:fs");
  const { resolve } = await import("node:path");

  // 1. Dynamic maxUtteranceMs updates live without recreating engine
  const eng = new VadDecisionEngine({
    minSpeechRms: 0.02,
    confirmSpeechMs: 80,
    silenceHangoverMs: 5000,
    maxUtteranceMs: 60_000,
  });
  eng.setMaxUtteranceMs(15_000);
  let committed = false;
  for (let t = 0; t <= 16_000; t += 100) {
    const r = eng.feedFrame(0.06, t, false);
    if (r.action.type === "commit_utterance") {
      committed = true;
      break;
    }
  }
  assert.equal(committed, true, "setMaxUtteranceMs(15_000) must enforce updated utterance limit");

  // 2. ASCII comma at end of partial streaming chunk (final: false) does not prematurely split "1," before "000"
  const partial = splitCompletedSentences("Throughput reaches 1,", {
    final: false,
    fastFirstClauseMinChars: 14,
  });
  assert.equal(partial.sentences.length, 0);
  assert.equal(partial.pending, "Throughput reaches 1,");

  // 3. Portaled .cp-voice-pod declares self-contained tokens & opaque backdrop; .bv-root.is-blackout beats dark selectors
  const voiceCss = readFileSync(resolve("src/interview/voice/voice.css"), "utf8");
  assert.ok(voiceCss.includes("--text-amber:"), "voice.css must declare --text-amber on .cp-voice-pod for Battle Report");
  assert.ok(voiceCss.includes("--text-amber-bg:"), "voice.css must declare --text-amber-bg on .cp-voice-pod");
  assert.ok(voiceCss.includes("--cp-border-control:"), "voice.css must declare --cp-border-control on .cp-voice-pod");
  assert.ok(voiceCss.includes(".cp-voice-pod::backdrop { background: var(--bg-paper); }"), "backdrop must use self-contained --bg-paper");

  const bedsideCss = readFileSync(resolve("src/interview/voice/bedsideVoice.css"), "utf8");
  assert.ok(
    bedsideCss.includes('.interview-app[data-interview-theme="dark"] .bv-root.is-blackout'),
    "blackout selector must match/exceed dark theme specificity",
  );
  assert.ok(
    bedsideCss.includes("--vd-bg-seal-tint: #261513;"),
    "blackout must override bright light tint tokens",
  );

  // 4. Default VAD silence hangover commits promptly at 850ms and SiliconFlow ASR preset defaults to Qwen3-ASR-1.7B
  const defaultVad = new VadDecisionEngine();
  let tMs = 0;
  for (let i = 0; i < 8; i += 1) {
    tMs += 40;
    defaultVad.feedFrame(0.06, tMs, false);
  }
  assert.equal(defaultVad.isConfirmedSpeech(), true);
  let silenceAccum = 0;
  let defaultCommitted = false;
  for (let i = 0; i < 23; i += 1) {
    tMs += 40;
    silenceAccum += 40;
    const res = defaultVad.feedFrame(0.004, tMs, false);
    if (res.action.type === "commit_utterance") {
      defaultCommitted = true;
      break;
    }
  }
  assert.equal(defaultCommitted, true, "Default VAD hangover should commit within 920ms");
  assert.ok(silenceAccum >= 840 && silenceAccum <= 920, `Expected ~850ms hangover, got ${silenceAccum}ms`);

  const { ASR_PROVIDER_PRESETS } = await import("../src/interview/settings/modelPresets.ts");
  assert.equal(ASR_PROVIDER_PRESETS[0].id, "siliconflow");
  assert.equal(ASR_PROVIDER_PRESETS[0].model, "Qwen/Qwen3-ASR-1.7B");
});
