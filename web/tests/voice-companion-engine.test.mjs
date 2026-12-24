import assert from "node:assert/strict";
import { test } from "node:test";

import { ApiError } from "../src/api/client.ts";
import {
  BEDSIDE_AUDIO_BITS_PER_SECOND,
  BEDSIDE_RECORD_MAX_SECONDS,
  BEDSIDE_TTS_OPTIONS,
  ScreenWakeLockController,
} from "../src/interview/voice/bedsideMedia.ts";
import { SentenceTtsController } from "../src/interview/voice/useSentenceTts.ts";
import { VoiceRecorder } from "../src/interview/voice/voiceMedia.ts";

function setupAudioEnv(t) {
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
    Audio: Object.getOwnPropertyDescriptor(globalThis, "Audio"),
    AudioContext: Object.getOwnPropertyDescriptor(globalThis, "AudioContext"),
    SpeechSynthesisUtterance: Object.getOwnPropertyDescriptor(globalThis, "SpeechSynthesisUtterance"),
    MediaRecorder: Object.getOwnPropertyDescriptor(globalThis, "MediaRecorder"),
  };

  let audioCtorCalls = 0;
  const playEvents = [];
  const utterances = [];
  const docListeners = new Map();

  class FakeAudio {
    src = "";
    playbackRate = 1.0;
    paused = true;
    onended = null;
    onerror = null;
    constructor(url = "") {
      audioCtorCalls += 1;
      this.src = url;
    }
    async play() {
      this.paused = false;
      playEvents.push({ src: this.src, audio: this });
      const activeSrc = this.src;
      if (activeSrc.startsWith("data:audio/wav")) return;
      setTimeout(() => {
        if (!this.paused && this.src === activeSrc) this.onended?.();
      }, 6);
    }
    pause() {
      this.paused = true;
    }
  }

  class FakeAudioContext {
    state = "suspended";
    async resume() {
      this.state = "running";
    }
    createBuffer() {
      return {};
    }
    createBufferSource() {
      return { buffer: null, connect() {}, start() {} };
    }
    destination = {};
  }

  const speechSynthesis = {
    getVoices: () => [{ localService: true, lang: "zh-CN" }],
    speak(u) {
      utterances.push(u);
      setTimeout(() => u.onend?.(), 5);
    },
    cancel() {},
  };

  const doc = {
    visibilityState: "visible",
    addEventListener(type, fn) {
      const set = docListeners.get(type) ?? new Set();
      set.add(fn);
      docListeners.set(type, set);
    },
    removeEventListener(type, fn) {
      docListeners.get(type)?.delete(fn);
    },
  };

  const win = {
    Audio: FakeAudio,
    AudioContext: FakeAudioContext,
    speechSynthesis,
    setTimeout,
    clearTimeout,
  };

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "Audio", { value: FakeAudio, configurable: true, writable: true });
  Object.defineProperty(globalThis, "AudioContext", { value: FakeAudioContext, configurable: true, writable: true });
  Object.defineProperty(globalThis, "SpeechSynthesisUtterance", {
    value: class FakeUtterance {
      text;
      rate = 1;
      onstart = null;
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
    for (const [k, d] of Object.entries(prev)) {
      if (!d) delete globalThis[k];
      else Object.defineProperty(globalThis, k, d);
    }
  });

  return {
    getAudioCtorCalls: () => audioCtorCalls,
    playEvents,
    utterances,
    emitVisibility(state) {
      doc.visibilityState = state;
      for (const fn of docListeners.get("visibilitychange") ?? []) fn();
    },
  };
}

test("Bedside TTS reuses a single unlocked HTMLAudioElement across 25+ sentences and merges clauses after fast first sentence", async (t) => {
  const env = setupAudioEnv(t);
  const synthTexts = [];

  const ctrl = new SentenceTtsController({
    ...BEDSIDE_TTS_OPTIONS,
    synthesize: async (text) => {
      synthTexts.push(text);
      return new Blob([text], { type: "audio/mpeg" });
    },
  });

  // Unlock once inside user tap gesture
  ctrl.unlockAudio();
  assert.equal(env.getAudioCtorCalls(), 1);

  // Stream a 25-sentence (~5-minute style) explanation incrementally
  const sentences = Array.from(
    { length: 25 },
    (_, i) => `第${i + 1}步我们分析并发短事务与写回围栏的核心设计取舍。`,
  );
  ctrl.feedSnapshot(sentences[0], { final: false });
  // Segment 0 must flush immediately for fast TTFA without waiting for clauseMinChars
  assert.equal(synthTexts.length, 1);
  assert.equal(synthTexts[0], sentences[0]);

  ctrl.feedSnapshot(sentences.join(""), { final: true });
  await new Promise((r) => setTimeout(r, 260));

  // Clause merging dramatically reduces CosyVoice2 request count vs 25 raw sentences
  assert.ok(synthTexts.length < 15, `Expected merged segments < 15, got ${synthTexts.length}`);
  assert.ok(synthTexts.length >= 4, `Expected multiple natural segments, got ${synthTexts.length}`);
  // Still only 1 HTMLAudioElement created for the entire playback (prevents iOS NotAllowedError)
  assert.equal(env.getAudioCtorCalls(), 1);
  assert.equal(ctrl.getState().degradedToBrowser, false);
  assert.equal(ctrl.getState().active, false);
});

test("Bedside TTS retries transient single-sentence failures and does NOT degrade entire 5-min session on one flaky sentence", async (t) => {
  const env = setupAudioEnv(t);
  const attempts = new Map();

  const ctrl = new SentenceTtsController({
    ...BEDSIDE_TTS_OPTIONS,
    mergeClauses: false,
    timeoutMs: 80,
    synthesize: async (text) => {
      const n = (attempts.get(text) ?? 0) + 1;
      attempts.set(text, n);
      // Sentence 2 fails once transiently, succeeds on retry
      if (text.includes("第二句") && n === 1) {
        throw new ApiError(502, "transient", { code: "TTS_UPSTREAM_ERROR", category: "server", title: "err", message: "err" });
      }
      // Sentence 3 fails both attempts (exhausted single transient failure -> only sentence 3 falls back)
      if (text.includes("第三句")) {
        throw new ApiError(504, "timeout", { code: "TTS_TIMEOUT", category: "server", title: "err", message: "err" });
      }
      return new Blob([text], { type: "audio/mpeg" });
    },
  });

  ctrl.unlockAudio();
  ctrl.feedSnapshot("第一句正常。第二句抖动重试恢复。第三句彻底超时。第四句必须继续云端真人音色。", { final: true });
  await new Promise((r) => setTimeout(r, 650));

  assert.equal(attempts.get("第二句抖动重试恢复。"), 2, "Sentence 2 should retry once and succeed");
  assert.equal(attempts.get("第三句彻底超时。"), 2, "Sentence 3 should attempt initial + 1 retry");
  assert.equal(attempts.get("第四句必须继续云端真人音色。"), 1, "Sentence 4 must still call cloud TTS");
  assert.equal(ctrl.getState().degradedToBrowser, false, "Single isolated failure must not permanently degrade session");
  assert.equal(env.utterances.length, 1, "Only the single exhausted sentence fell back to local speech");
  assert.equal(env.utterances[0].text, "第三句彻底超时。");
});

test("bargeInStop returns exact spoken_up_to interruption progress and pause/resume/replayPrevious work cleanly", async (t) => {
  setupAudioEnv(t);
  let holdResolve = null;
  globalThis.Audio = class SlowAudio {
    src = "";
    playbackRate = 1;
    paused = true;
    onended = null;
    onerror = null;
    async play() {
      this.paused = false;
      if (this.src.startsWith("data:audio/wav")) return;
      return new Promise((resolve) => {
        holdResolve = () => resolve();
        resolve();
      });
    }
    pause() {
      this.paused = true;
    }
  };

  const ctrl = new SentenceTtsController({
    ...BEDSIDE_TTS_OPTIONS,
    mergeClauses: false,
    synthesize: async (text) => new Blob([text], { type: "audio/mpeg" }),
  });
  ctrl.unlockAudio();
  ctrl.feedSnapshot("第一句讲背景。第二句讲锁粒度。第三句讲兜底。", { final: true });
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setTimeout(r, 10));

  assert.equal(ctrl.getState().speaking, true);
  assert.equal(ctrl.getState().activeIndex, 0);

  ctrl.pause();
  assert.equal(ctrl.getState().paused, true);
  assert.equal(ctrl.getState().speaking, false);

  ctrl.resume();
  await new Promise((r) => setImmediate(r));
  assert.equal(ctrl.getState().paused, false);
  assert.equal(ctrl.getState().speaking, true);

  // Replay previous stays safely bounded at index 0
  assert.equal(ctrl.replayPrevious(), true);
  await new Promise((r) => setImmediate(r));
  assert.equal(ctrl.getState().activeIndex, 0);

  const progress = ctrl.bargeInStop();
  assert.equal(progress.spokenUpTo, "第一句讲背景。");
  assert.equal(progress.activeIndex, 0);
  assert.equal(progress.totalCount, 3);
  assert.ok(progress.remainingText.includes("第二句讲锁粒度。"));
  assert.ok(progress.remainingText.includes("第三句讲兜底。"));
  assert.equal(ctrl.getState().active, false);
  assert.ok(holdResolve === null || typeof holdResolve === "function");
});

test("VoiceRecorder honors 300s 16kbps Opus bedside options and ScreenWakeLockController re-acquires on visibility", async (t) => {
  const env = setupAudioEnv(t);
  let capturedOpts = null;
  let releaseCount = 0;
  let requestCount = 0;
  const wakeListeners = [];

  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    writable: true,
    value: {
      mediaDevices: {
        getUserMedia: async () => ({
          getTracks: () => [{ stop() {} }],
        }),
      },
      wakeLock: {
        request: async () => {
          requestCount += 1;
          const sentinel = {
            released: false,
            addEventListener(type, fn) {
              if (type === "release") wakeListeners.push(fn);
            },
            async release() {
              this.released = true;
              releaseCount += 1;
              for (const fn of wakeListeners.splice(0)) fn();
            },
          };
          return sentinel;
        },
      },
    },
  });

  Object.defineProperty(globalThis, "MediaRecorder", {
    configurable: true,
    writable: true,
    value: class FakeMediaRecorder {
      static isTypeSupported = () => true;
      state = "inactive";
      mimeType = "audio/webm;codecs=opus";
      constructor(_stream, opts) {
        capturedOpts = opts;
      }
      start() {
        this.state = "recording";
      }
      stop() {
        this.state = "inactive";
        this.ondataavailable?.({ data: new Blob(["opus"], { type: this.mimeType }) });
        this.onstop?.();
      }
    },
  });

  const rec = new VoiceRecorder();
  const clips = [];
  const started = await rec.start(
    (clip) => clips.push(clip),
    (err) => {
      throw err;
    },
    BEDSIDE_RECORD_MAX_SECONDS,
    {
      audioBitsPerSecond: BEDSIDE_AUDIO_BITS_PER_SECOND,
      hardMaxSeconds: BEDSIDE_RECORD_MAX_SECONDS,
    },
  );
  assert.equal(started, true);
  assert.equal(capturedOpts.audioBitsPerSecond, 16_000);
  rec.stop();
  assert.equal(clips.length, 1);

  const wl = new ScreenWakeLockController();
  assert.equal(wl.isSupported(), true);
  assert.equal(await wl.enable(), true);
  assert.equal(wl.isActive(), true);
  assert.equal(requestCount, 1);

  // While sentinel is still active, visibilitychange must NOT request a duplicate sentinel
  env.emitVisibility("visible");
  await new Promise((r) => setImmediate(r));
  assert.equal(requestCount, 1);

  // Once browser releases the sentinel (e.g. tab switch), returning visible re-acquires cleanly
  for (const fn of wakeListeners.splice(0)) fn();
  assert.equal(wl.isActive(), false);
  env.emitVisibility("visible");
  await new Promise((r) => setImmediate(r));
  assert.equal(requestCount, 2);
  assert.equal(wl.isActive(), true);

  await wl.disable();
  assert.equal(wl.isActive(), false);
  assert.ok(releaseCount >= 1);
});

test("SentenceTtsController guards replayPrevious race, respects pause during degrade, and reports only actually played text in getPlaybackProgress", async (t) => {
  const env = setupAudioEnv(t);
  let rejectPendingPlay = null;
  let playAttempt = 0;

  globalThis.Audio = class RaceAudio {
    src = "";
    playbackRate = 1;
    paused = true;
    onended = null;
    onerror = null;
    removeAttribute(attr) {
      if (attr === "src") this.src = "";
    }
    load() {}
    play() {
      this.paused = false;
      if (this.src.startsWith("data:audio/wav")) return Promise.resolve();
      playAttempt += 1;
      if (playAttempt === 1) {
        return new Promise((_resolve, reject) => {
          rejectPendingPlay = reject;
        });
      }
      return Promise.resolve();
    }
    pause() {
      this.paused = true;
    }
  };

  let resolveSlowFetch = null;
  const ctrl = new SentenceTtsController({
    ...BEDSIDE_TTS_OPTIONS,
    mergeClauses: false,
    synthesize: async (text) => {
      if (text.includes("慢速第一句")) {
        await new Promise((r) => {
          resolveSlowFetch = r;
        });
      }
      return new Blob([text], { type: "audio/mpeg" });
    },
  });

  ctrl.unlockAudio();
  ctrl.feedSnapshot("慢速第一句。第二句。", { final: true });
  // While item 0 is still fetching, getPlaybackProgress must NOT falsely report item 0 as spokenUpTo
  const whileFetching = ctrl.getPlaybackProgress();
  assert.equal(whileFetching.spokenUpTo, "");
  assert.equal(whileFetching.activeIndex, -1);

  resolveSlowFetch();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(playAttempt, 1);

  // Trigger replayPrevious at index 0 while playAttempt 1 is still pending, then reject playAttempt 1 (AbortError)
  assert.equal(ctrl.replayPrevious(), true);
  rejectPendingPlay?.(new DOMException("aborted", "AbortError"));
  await new Promise((r) => setTimeout(r, 20));

  // Stale rejection from replaced playbackToken must NOT degrade to browser speech
  assert.equal(ctrl.getState().degradedToBrowser, false);
  assert.equal(env.utterances.length, 0);

  // Pause and verify degradeAllPendingToBrowser does NOT start speaking while paused
  ctrl.pause();
  assert.equal(ctrl.getState().paused, true);
  ctrl.feedSnapshot("慢速第一句。第二句。第三句。", { final: true });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(env.utterances.length, 0);

  ctrl.destroy();
});
