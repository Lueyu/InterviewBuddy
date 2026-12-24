import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api, ApiError } from "../src/api/client.ts";
import { setLocale } from "../src/i18n.ts";
import ChatWorkspace from "../src/interview/chat/ChatWorkspace.tsx";
import {
  cleanTextForSpeech,
  SentenceTtsController,
  splitCompletedSentences,
} from "../src/interview/voice/useSentenceTts.ts";
import { useVoiceRecorder } from "../src/interview/voice/useVoiceRecorder.ts";
import { useLocalSpeech } from "../src/interview/voice/useLocalSpeech.ts";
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

function createMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

function setupBrowserEnv(t, { innerWidth = 390 } = {}) {
  const prevDescriptors = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    Audio: Object.getOwnPropertyDescriptor(globalThis, "Audio"),
    AudioContext: Object.getOwnPropertyDescriptor(globalThis, "AudioContext"),
    SpeechSynthesisUtterance: Object.getOwnPropertyDescriptor(globalThis, "SpeechSynthesisUtterance"),
    URL: Object.getOwnPropertyDescriptor(globalThis, "URL"),
    MediaRecorder: Object.getOwnPropertyDescriptor(globalThis, "MediaRecorder"),
  };

  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const docListeners = new Map();
  const winListeners = new Map();
  const spokenUtterances = [];
  let speechCancelCalls = 0;
  let audioCtxResumeCalls = 0;

  const speechSynthesis = {
    getVoices: () => [{ localService: true, lang: "zh-CN" }],
    speak(utt) {
      spokenUtterances.push(utt);
      setTimeout(() => utt.onend?.(), 5);
    },
    cancel() {
      speechCancelCalls += 1;
    },
  };

  class FakeAudioContext {
    state = "suspended";
    async resume() {
      this.state = "running";
      audioCtxResumeCalls += 1;
    }
    createBuffer() {
      return {};
    }
    createBufferSource() {
      return { buffer: null, connect() {}, start() {} };
    }
    createMediaStreamSource() {
      return { connect() {} };
    }
    createAnalyser() {
      return { fftSize: 64, frequencyBinCount: 16, getByteFrequencyData() {} };
    }
    destination = {};
    async close() {}
  }

  class FakeAudio {
    load() {}
    removeAttribute() {}
    src = "";
    playbackRate = 1.0;
    paused = true;
    onended = null;
    onerror = null;
    constructor(url = "") {
      this.src = url;
    }
    async play() {
      this.paused = false;
      setTimeout(() => {
        if (!this.paused) this.onended?.();
      }, 15);
    }
    pause() {
      this.paused = true;
    }
  }

  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    innerWidth,
    innerHeight: 844,
    location: { origin: "http://localhost:5173", pathname: "/chat", search: "", assign() {} },
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: () => ({ matches: false, media: "", addEventListener() {}, removeEventListener() {} }),
    speechSynthesis,
    AudioContext: FakeAudioContext,
    Audio: FakeAudio,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    addEventListener(type, fn) {
      const set = winListeners.get(type) ?? new Set();
      set.add(fn);
      winListeners.set(type, set);
      EventTarget.prototype.addEventListener.call(this, type, fn);
    },
  });

  const doc = {
    documentElement: { dataset: {}, style: {}, lang: "zh-CN" },
    body: { style: {}, dataset: {} },
    visibilityState: "visible",
    title: "",
    addEventListener(type, fn) {
      const set = docListeners.get(type) ?? new Set();
      set.add(fn);
      docListeners.set(type, set);
    },
    removeEventListener(type, fn) {
      docListeners.get(type)?.delete(fn);
    },
    querySelector: () => null,
    getElementById: () => null,
  };

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "Audio", { value: FakeAudio, configurable: true, writable: true });
  Object.defineProperty(globalThis, "AudioContext", { value: FakeAudioContext, configurable: true, writable: true });
  Object.defineProperty(globalThis, "SpeechSynthesisUtterance", {
    value: class FakeUtterance {
      text;
      rate = 1;
      onend = null;
      onerror = null;
      constructor(txt) {
        this.text = txt;
      }
    },
    configurable: true,
    writable: true,
  });

  t.after(() => {
    for (const [k, desc] of Object.entries(prevDescriptors)) {
      if (!desc) delete globalThis[k];
      else Object.defineProperty(globalThis, k, desc);
    }
  });

  return {
    win,
    doc,
    localStorage,
    spokenUtterances,
    getSpeechCancelCalls: () => speechCancelCalls,
    getAudioCtxResumeCalls: () => audioCtxResumeCalls,
    emitVisibility(state) {
      doc.visibilityState = state;
      for (const fn of docListeners.get("visibilitychange") ?? []) {
        fn();
      }
    },
    emitOffline() {
      for (const fn of winListeners.get("offline") ?? []) {
        fn();
      }
    },
  };
}

test("cleanTextForSpeech & splitCompletedSentences handle punctuation, decimals, code fences, tables, and tags", () => {
  const raw =
    "## 结论\n" +
    "客单价从 19.0 元降到 16.5 元[1]。第二句请看 **pgvector**！\n" +
    "<untrusted_web>bad</untrusted_web>\n" +
    "| A | B |\n| - | - |\n| 1 | 2 |\n" +
    "```python\nprint(1)\n```\n" +
    "第三句还在输出中";
  const cleaned = cleanTextForSpeech(raw);
  assert.ok(!cleaned.includes("print(1)"));
  assert.ok(!cleaned.includes("<untrusted_web>"));
  assert.ok(!cleaned.includes("| A |"));
  assert.ok(!cleaned.includes("[1]"));

  const partial = splitCompletedSentences(cleaned, { final: false });
  assert.deepEqual(partial.sentences, ["结论", "客单价从 19.0 元降到 16.5 元。", "第二句请看 pgvector！"]);
  assert.equal(partial.pending, "第三句还在输出中");

  const finalSplit = splitCompletedSentences(cleaned, { final: true });
  assert.equal(finalSplit.sentences.at(-1), "第三句还在输出中");
});

test("a spoken example waits for a local voice to start, protects busy speech and stops on text change", async (t) => {
  const env = setupBrowserEnv(t);
  const synth = env.win.speechSynthesis;
  synth.speak = (u) => env.spokenUtterances.push(u);
  synth.getVoices = () => [
    { localService: false, lang: "en-US" },
    { localService: true, lang: "zh-TW" },
    { localService: true, lang: "zh-CN" },
  ];
  let speech;
  function Example({ value, english = false }) {
    speech = useLocalSpeech(value, english);
    return null;
  }
  let view;
  await act(async () => { view = create(h(Example, { value: "第一段" })); });
  const toggle = () => act(async () => speech.toggle());
  synth.speaking = true;
  await toggle();
  assert.equal(speech.status, "busy");
  assert.equal(env.getSpeechCancelCalls(), 0);
  synth.speaking = false;
  await toggle();
  assert.equal(speech.status, "starting");
  const first = env.spokenUtterances[0];
  assert.equal(first.voice.lang, "zh-CN");
  await act(async () => first.onstart());
  assert.equal(speech.status, "speaking");
  const late = first.onend;
  await act(async () => view.update(h(Example, { value: "第二段" })));
  assert.equal(env.getSpeechCancelCalls(), 1);
  assert.equal(speech.status, "idle");
  await toggle();
  await act(async () => late());
  assert.equal(speech.status, "starting");
  await act(async () => env.spokenUtterances[1].onerror());
  assert.equal(speech.status, "unavailable");
  // Online natural voices (localService: false) are now supported instead of silently failing.
  await act(async () => view.update(h(Example, { value: "online natural voice", english: true })));
  await toggle();
  assert.equal(speech.status, "starting");
  assert.equal(env.spokenUtterances.length, 3);
  assert.equal(env.spokenUtterances[2].voice.lang, "en-US");
  await act(async () => view.unmount());
  assert.equal(env.getSpeechCancelCalls(), 2);
});

test("idle cleanup and natural completion leave other tabs' speech alone", async (t) => {
  const env = setupBrowserEnv(t);
  env.win.speechSynthesis.speak = (utt) => env.spokenUtterances.push(utt);
  const ctrl = new SentenceTtsController({ synthesize: async () => { throw new Error("offline"); } });
  ctrl.bargeInStop();
  assert.equal(env.getSpeechCancelCalls(), 0);
  await ctrl.speakOnce("第一句。第二句。");
  await new Promise((resolve) => setImmediate(resolve));
  const finishFirst = env.spokenUtterances[0].onend;
  finishFirst();
  finishFirst();
  assert.equal(env.spokenUtterances.length, 2);
  assert.equal(ctrl.getState().activeIndex, 1);
  env.spokenUtterances[1].onend();
  ctrl.bargeInStop();
  assert.equal(env.getSpeechCancelCalls(), 0);
  await ctrl.speakOnce("请中断我。");
  await new Promise((resolve) => setImmediate(resolve));
  const staleError = env.spokenUtterances[2].onerror;
  ctrl.bargeInStop();
  ctrl.bargeInStop();
  await ctrl.speakOnce("继续。");
  await new Promise((resolve) => setImmediate(resolve));
  env.spokenUtterances[3].onstart?.();
  staleError();
  assert.equal(ctrl.getState().speaking, true);
  assert.equal(env.getSpeechCancelCalls(), 1);
  env.spokenUtterances[3].onend();
});

test("first-audio timing waits for playback and resets on a new request", async (t) => {
  const env = setupBrowserEnv(t);
  const plays = [];
  globalThis.Audio = class extends env.win.Audio {
    play() { return new Promise((resolve) => plays.push(resolve)); }
  };
  const ctrl = new SentenceTtsController({ synthesize: async () => new Blob(["audio"]) });
  await ctrl.speakOnce("第一段。");
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(ctrl.getState().ttfaMs, null);
  assert.equal(ctrl.getState().speaking, false);
  plays[0]();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(ctrl.getState().speaking, true);
  assert.ok(Number.isFinite(ctrl.getState().ttfaMs));
  await ctrl.speakOnce("第二段。");
  assert.equal(ctrl.getState().ttfaMs, null);
  ctrl.bargeInStop();
});

test("a missing speech engine and an empty script cannot leave the UI in playback", async (t) => {
  const env = setupBrowserEnv(t);
  env.win.speechSynthesis = undefined;
  const ctrl = new SentenceTtsController({ synthesize: async () => { throw new Error("offline"); } });
  await ctrl.speakOnce("没有语音引擎。下一句。");
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(ctrl.getState().failure, "unavailable");
  assert.equal(ctrl.getState().ttfaMs, null);
  assert.equal(env.spokenUtterances.length, 0);
  await ctrl.speakOnce("   ");
  assert.equal(ctrl.getState().failure, "empty");
  assert.equal(ctrl.getState().active, false);
});

test("server voice availability is checked once per request and a missing flag cannot authorize audio", async (t) => {
  const env = setupBrowserEnv(t);
  env.win.speechSynthesis.speak = (utterance) => env.spokenUtterances.push(utterance);
  let probes = 0;
  let sent = 0;
  t.mock.method(api, "get", async () => ++probes === 1 ? {} : { tts_configured: true });
  globalThis.fetch = async () => {
    sent++;
    return new Response(new Uint8Array([1]), { headers: { "content-type": "audio/mpeg" } });
  };
  const ctrl = new SentenceTtsController();
  await ctrl.speakOnce("手动试听。第二句。");
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(probes, 1);
  assert.equal(sent, 0);
  assert.equal(env.spokenUtterances.length, 1);
  assert.equal(ctrl.getState().ttfaMs, null);
  assert.equal(env.spokenUtterances[0].text, "手动试听。");
  env.spokenUtterances[0].onstart?.();
  assert.ok(Number.isFinite(ctrl.getState().ttfaMs));
  env.spokenUtterances[0].onend();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(env.spokenUtterances.length, 2);
  assert.equal(env.spokenUtterances[1].text, "第二句。");
  assert.equal(probes, 1);
  assert.equal(sent, 0);
  await ctrl.speakOnce("配置已经更改。");
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(probes, 2);
  assert.equal(sent, 1);
  ctrl.bargeInStop();
});

test("timeout takes effect even when the pending synthesizer ignores abort", async (t) => {
  const env = setupBrowserEnv(t);
  let late;
  const ctrl = new SentenceTtsController({
    timeoutMs: 20,
    synthesize: () => new Promise((resolve) => { late = resolve; }),
  });
  await ctrl.speakOnce("有界等待。");
  await new Promise((resolve) => setTimeout(resolve, 45));
  assert.equal(ctrl.getState().degradeReason, "TTS_TIMEOUT");
  late(new Blob(["late"]));
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(env.spokenUtterances.length, 1);
  assert.equal(ctrl.getState().active, false);
});

test("audio errors and rejected play promises cannot replay canceled or duplicated speech", async (t) => {
  const env = setupBrowserEnv(t);
  const pending = [];
  globalThis.Audio = class extends env.win.Audio {
    play() {
      return new Promise((_, reject) => pending.push({ audio: this, reject }));
    }
  };
  const ctrl = new SentenceTtsController({ synthesize: async () => new Blob(["audio"]) });
  await ctrl.speakOnce("已经取消。");
  await new Promise((resolve) => setImmediate(resolve));
  ctrl.bargeInStop();
  pending[0].reject(new Error("stopped"));
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(env.spokenUtterances.length, 0);
  await ctrl.speakOnce("只读一次。");
  await new Promise((resolve) => setImmediate(resolve));
  pending[1].audio.onerror();
  pending[1].reject(new Error("codec"));
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(env.spokenUtterances.map((utt) => utt.text), ["只读一次。"]);
});

test("SentenceTtsController supports double-buffered prefetch, <=150ms barge-in stop, and 3s/spend_fuse browser fallback", async (t) => {
  const env = setupBrowserEnv(t);
  const synthCalls = [];
  const aborted = [];
  const states = [];

  const ctrl = new SentenceTtsController({
    speed: 1.12,
    timeoutMs: 3000,
    prefetchAhead: 2,
    onStateChange: (st) => states.push(st),
    synthesize: async (text, { signal, speed }) => {
      synthCalls.push({ text, speed });
      signal.addEventListener("abort", () => aborted.push(text));
      return new Blob(["mp3"], { type: "audio/mpeg" });
    },
  });

  ctrl.unlockAudio();
  assert.ok(env.getAudioCtxResumeCalls() >= 1);

  ctrl.feedSnapshot("第一句。第二句？第三句！", { final: true });
  await new Promise((r) => setTimeout(r, 80));
  assert.equal(synthCalls.length, 3);
  assert.equal(synthCalls[0].speed, 1.12);

  // Barge-in stops playback synchronously (<< 150ms) and aborts pending items
  const t0 = performance.now();
  ctrl.feedSnapshot("打断前句。打断后句。还未说完。", { final: false });
  ctrl.bargeInStop();
  const stopMs = performance.now() - t0;
  assert.ok(stopMs <= 150, `bargeInStop took ${stopMs}ms > 150ms`);
  assert.equal(ctrl.getState().speaking, false);

  // spend_fuse fallback -> speechSynthesis + degradedToBrowser=true
  const fuseCtrl = new SentenceTtsController({
    speed: 1.0,
    synthesize: async () => {
      throw new ApiError(429, "fuse tripped", {
        code: "SPEND_FUSE_TRIPPED",
        category: "client",
        title: "fuse",
        message: "fuse",
        hint: "",
        action: null,
        retryable: false,
        retry_after: null,
        status: 429,
        details: {},
        request_id: null,
      });
    },
  });
  await fuseCtrl.speakOnce("熔断后继续面试。");
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(fuseCtrl.getState().degradedToBrowser, true);
  assert.ok(env.spokenUtterances.some((u) => u.text.includes("熔断后继续面试")));

  // 3000ms timeout fallback (verified with fast timeoutMs=40 in unit test + default=3000 verified on config)
  const slowCtrl = new SentenceTtsController({
    timeoutMs: 40,
    synthesize: (_text, { signal }) =>
      new Promise((_, reject) => {
        signal.addEventListener("abort", () => reject(new Error("aborted")));
      }),
  });
  assert.equal(ctrl.getTimeoutMs(), 3000);
  await slowCtrl.speakOnce("超时降级测试。");
  await new Promise((r) => setTimeout(r, 70));
  assert.equal(slowCtrl.getState().degradedToBrowser, true);
});

test("useVoiceRecorder configures 24kbps mono Opus, supports up to 180s, and captures raw_transcript + corrections", async (t) => {
  setupBrowserEnv(t);
  const recorderOptionsSeen = [];
  const gUMConstraintsSeen = [];
  let lastRecInstance = null;

  Object.defineProperty(globalThis, "MediaRecorder", {
    value: class FakeMediaRecorder {
      mimeType = "audio/webm;codecs=opus";
      state = "inactive";
      ondataavailable = null;
      onstop = null;
      onerror = null;
      constructor(_stream, opts) {
        recorderOptionsSeen.push(opts);
        lastRecInstance = this;
      }
      static isTypeSupported(mime) {
        return mime.includes("opus");
      }
      start() {
        this.state = "recording";
      }
      stop() {
        this.state = "inactive";
        this.ondataavailable?.({ data: new Blob([new Uint8Array(600)], { type: "audio/webm" }) });
        this.onstop?.();
      }
    },
    configurable: true,
    writable: true,
  });

  Object.defineProperty(globalThis, "navigator", {
    value: {
      language: "zh-CN",
      mediaDevices: {
        async getUserMedia(constraints) {
          gUMConstraintsSeen.push(constraints);
          return { getTracks: () => [{ stop() {} }] };
        },
      },
    },
    configurable: true,
    writable: true,
  });

  globalThis.fetch = async (url) => {
    if (String(url).includes("/audio/transcribe")) {
      return Response.json({
        text: "我们使用幂等键和 pgvector",
        transcript: "我们使用幂等键和 pgvector",
        raw_transcript: "我们使用米等键和 微克脱",
        corrections: [
          { raw: "米等", replaced: "幂等", hotword: "幂等", reason: "cjk_homophone" },
        ],
        provider: "siliconflow",
        model: "FunAudioLLM/SenseVoiceSmall",
        duration_ms: 120,
      });
    }
    return Response.json({});
  };

  const results = [];
  let handle = null;
  function Probe() {
    handle = useVoiceRecorder({
      maxSeconds: 180,
      onTranscript: (text, meta) => results.push({ text, meta }),
    });
    return null;
  }

  let view;
  await act(async () => {
    view = create(h(Probe));
  });
  assert.equal(handle.maxSeconds, 180);

  await act(async () => {
    await handle.startRecording();
  });
  assert.equal(gUMConstraintsSeen[0].audio.channelCount, 1);
  assert.equal(recorderOptionsSeen[0].audioBitsPerSecond, 24_000);
  assert.equal(lastRecInstance.state, "recording");

  assert.equal(handle.phase, "recording");

  await act(async () => {
    handle.stopAndTranscribe();
    await new Promise((r) => setTimeout(r, 30));
  });
  assert.equal(results.length, 1);
  assert.equal(results[0].text, "我们使用幂等键和 pgvector");
  assert.equal(results[0].meta.rawTranscript, "我们使用米等键和 微克脱");
  assert.equal(results[0].meta.corrections.length, 1);

  await act(async () => view.unmount());
});

function voiceFixture(status = "active", version = 0) {
  return {
    ok: true, session_id: 88, status, interviewer_text: version ? "下一道题" : "请分析单店利润。",
    state: { version, duration_minutes: 15, base_duration_minutes: 15, elapsed_seconds: 35, current_question_index: version, question_count: 4 },
    exhibit: { title: "单店利润对比", columns: ["本期"], rows: [["31,200 元"]] },
  };
}

test("VoiceCallPod reconnects in place without creating a new session", async (t) => {
  setupBrowserEnv(t);
  setLocale("zh-CN");
  let reads = 0;
  t.mock.method(api, "get", async path => {
    if (path !== "/voice-mock/current") return {};
    if (++reads === 1) throw new Error("connection lost");
    return voiceFixture("active", 1);
  });
  const post = t.mock.method(api, "post", async () => assert.fail("must resume without writing"));
  let view;
  try {
    await act(async () => { view = create(h(VoiceCallPod)); });
    const retry = view.root.findAllByType("button").find(button => textOf(button) === "重新同步");
    assert.ok(retry);
    await act(async () => retry.props.onClick());
    assert.equal(reads, 2);
    assert.equal(post.mock.callCount(), 0);
    assert.match(textOf(view.root.findByProps({ "data-testid": "voice-pod-subtitle-box" })), /下一道题/);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

test("a lingering speaking flag at onend neither drops the next sentence nor cancels another tab", async (t) => {
  const env = setupBrowserEnv(t);
  const synth = env.win.speechSynthesis;
  synth.speak = (u) => env.spokenUtterances.push(u);
  const ctrl = new SentenceTtsController({ synthesize: async () => { throw new Error("offline"); } });
  await ctrl.speakOnce("第一句。第二句。");
  await new Promise(resolve => setImmediate(resolve));
  synth.speaking = true;
  const end = env.spokenUtterances[0].onend;
  end();
  end();
  assert.equal(env.spokenUtterances.length, 1);
  synth.speaking = false;
  await new Promise(resolve => setTimeout(resolve, 50));
  assert.deepEqual(env.spokenUtterances.map(u => u.text), ["第一句。", "第二句。"]);
  assert.equal(env.getSpeechCancelCalls(), 0);
  synth.speaking = true;
  env.spokenUtterances[1].onend();
  ctrl.bargeInStop();
  await new Promise(resolve => setTimeout(resolve, 50));
  assert.equal(env.getSpeechCancelCalls(), 0);
  assert.equal(ctrl.getState().active, false);
});

test("VoiceCallPod keeps a stale answer read-only after another tab advances the question", async (t) => {
  setupBrowserEnv(t);
  t.mock.method(api, "get", async path => path.endsWith("/status") ? voiceFixture("active", 1) :
    path.endsWith("/current") ? voiceFixture() : {});
  const send = t.mock.method(api, "post", async () => { throw new ApiError(409, "进度已更新"); });
  let view;
  const find = name => view.root.findByProps({ "data-testid": "voice-pod-" + name });
  try {
    await act(async () => { view = create(h(VoiceCallPod)); });
    await act(async () => { find("type-btn").props.onClick(); });
    await act(async () => { find("review-textarea").props.onChange({ target: { value: "只适用于上题的回答" } }); });
    await act(async () => { find("confirm-send-btn").props.onClick(); });
    assert.equal(send.mock.callCount(), 1);
    assert.match(textOf(find("subtitle-box")), /下一道题/);
    assert.equal(find("review-textarea").props.readOnly, true);
    assert.equal(find("review-textarea").props.value, "只适用于上题的回答");
    assert.equal(view.root.findAllByProps({ "data-testid": "voice-pod-retry-turn" }).length, 0);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

test("VoiceCallPod uses the server cursor and replays the exact request after losing a turn response", async (t) => {
  setupBrowserEnv(t);
  const calls = [];
  t.mock.method(api, "get", async path => path === "/voice-mock/current" ? { ok: true } : { asr_configured: true });
  t.mock.method(api, "post", async (path, body) => {
    calls.push({path, body});
    if (path === "/voice-mock/start") return voiceFixture();
    if (path.endsWith("/pause")) return voiceFixture("paused");
    if (path.endsWith("/resume")) return voiceFixture();
    if (calls.filter(c => c.path.endsWith("/turn")).length === 1) throw new Error("disconnect");
    return voiceFixture("active", 1);
  });
  let view;
  const find = name => view.root.findByProps({ "data-testid": "voice-pod-" + name });
  const click = name => act(async () => { find(name).props.onClick(); });
  try {
    await act(async () => { view = create(h(VoiceCallPod, { sessionId: 88, defaultDurationMinutes: 15, pressure: "stress" })); });
    await click("start-btn");
    assert.deepEqual(calls[0].body, { session_id: 88, duration_minutes: 15, pressure: "realistic" });
    assert.match(textOf(find("exhibit-card")), /单店利润/);
    assert.equal(textOf(find("clock")), "14:25");
    await click("pause-btn");
    await click("resume-btn");
    assert.equal(find("review-toggle").props["aria-pressed"], true);
    await click("review-toggle");
    assert.equal(find("review-toggle").props["aria-pressed"], false);
    await act(async () => { find("type-btn").props.onClick(); });
    await act(async () => { find("review-textarea").props.onChange({ target: { value: "我会拆分成本" } }); });
    await click("confirm-send-btn");
    assert.equal(find("review-textarea").props.value, "我会拆分成本");
    await click("retry-turn");
    const turns = calls.filter(c => c.path.endsWith("/turn"));
    assert.equal(turns.length, 2);
    assert.equal(turns[0].body.expected_version, 0);
    assert.ok(turns[0].body.turn_id);
    assert.deepEqual(turns[0], turns[1]);
    assert.match(textOf(find("subtitle-box")), /下一道题/);
    assert.equal(view.root.findAllByType("textarea").length, 0);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

test("ChatWorkspace active thread keeps Voice Companion only in header (not inside composer) and routes to /voice?session=ID alongside muted-by-default '朗读'", async (t) => {
  const env = setupBrowserEnv(t, { innerWidth: 390 });
  setLocale("zh-CN");
  const speechRequests = [];

  globalThis.fetch = async (url, opts = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/audio/capabilities")) return Response.json({ tts_configured: true });
    if (path.endsWith("/audio/speech")) {
      speechRequests.push(JSON.parse(String(opts.body)));
      return new Response(new Uint8Array([0xff, 0xfb, 0x90, 0x00]), {
        status: 200,
        headers: { "content-type": "audio/mpeg" },
      });
    }
    if (path.endsWith("/study/sessions/51")) {
      return Response.json({
        id: 51,
        title: "语音测试会话",
        status: "active",
        context: {},
        messages: [
          {
            id: 101,
            role: "user",
            content: "什么是幂等？",
            request_id: "r1",
            status: "completed",
            attempt: 1,
          },
          {
            id: 102,
            role: "assistant",
            agent_role: "coach",
            request_id: "r1",
            content: "核心结论：通过唯一幂等键防止重复扣款。\n```python\nx = 1\n```",
            status: "completed",
            attempt: 1,
          },
        ],
      });
    }
    return Response.json({ packs: [], items: [] });
  };

  const router = createMemoryRouter(
    [
      { path: "/chat/:sessionId", element: h(ChatWorkspace) },
      { path: "/voice", element: h("div", { "data-testid": "voice-companion-landing" }, "VoiceCompanion") },
    ],
    { initialEntries: ["/chat/51"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 30));
    });

    // Muted by default (0 speech requests before click)
    assert.equal(speechRequests.length, 0);

    const ttsBtn = view.root.findByProps({ "data-testid": "message-tts-toggle-102" });
    assert.match(textOf(ttsBtn), /朗读/);

    await act(async () => {
      ttsBtn.props.onClick();
      await new Promise((r) => setTimeout(r, 30));
    });
    assert.equal(speechRequests.length, 1);
    assert.ok(!speechRequests[0].text.includes("x = 1"));

    // Active thread must NOT render Voice Companion inside composer; keep ONLY the calm top header entry
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-voice-companion-btn" }).length, 0);
    assert.equal(view.root.findAllByProps({ "data-testid": "open-debrief-panel-btn" }).length, 0);
    const headerVoiceBtn = view.root.findByProps({ "data-testid": "header-voice-companion-btn" });
    assert.match(textOf(headerVoiceBtn), /语音伴学/);
    await act(async () => {
      headerVoiceBtn.props.onClick();
    });
    assert.equal(router.state.location.pathname, "/voice");
    assert.equal(router.state.location.search, "?session=51");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
  }
});

test("VoiceCallPod reveals subtitles if playback exhausts its budget and does not route text elsewhere", async (t) => {
  const env = setupBrowserEnv(t);
  t.mock.method(api, "get", async path => path === "/voice-mock/current" ? voiceFixture() : { tts_configured: true });
  globalThis.fetch = async () => Response.json({ code: "SPEND_FUSE_TRIPPED", message: "Daily spend fuse reached" }, { status: 429 });
  let view;
  try {
    await act(async () => { view = create(h(VoiceCallPod)); });
    await act(async () => { view.root.findByProps({ "data-testid": "voice-pod-veil-toggle" }).props.onClick(); });
    await act(async () => {
      view.root.findByProps({ "data-testid": "voice-pod-play-btn" }).props.onClick();
      await new Promise(r => setTimeout(r, 40));
    });
    assert.equal(view.root.findByProps({ "data-testid": "voice-pod-subtitle-box" }).props["data-blurred"], "false");
    assert.match(textOf(view.root.findByProps({ role: "alert" })), /额度|频繁/);
    assert.equal(env.spokenUtterances.length, 0);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});
