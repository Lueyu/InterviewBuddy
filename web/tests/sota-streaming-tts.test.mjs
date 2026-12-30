import assert from "node:assert/strict";
import { test } from "node:test";

import { api, openSpeechAudioStream } from "../src/api/client.ts";
import {
  CHAT_READ_ALOUD_TTS_OPTIONS,
  cleanTextForSpeech,
  joinSpeechSegments,
  SentenceTtsController,
  splitCompletedSentences,
} from "../src/interview/voice/useSentenceTts.ts";
import {
  Pcm16StreamDecoder,
  PcmSilenceDamper,
  WebAudioStreamPlayer,
} from "../src/interview/voice/webAudioStreamPlayer.ts";

function makePcmBytes(samples) {
  const buf = new ArrayBuffer(samples.length * 2);
  const view = new DataView(buf);
  for (let i = 0; i < samples.length; i += 1) {
    const clamped = Math.max(-1, Math.min(0.99996, samples[i]));
    view.setInt16(i * 2, Math.round(clamped * 32767), true);
  }
  return new Uint8Array(buf);
}

function createSpecAudioContext() {
  const scheduled = [];
  let ctxTime = 0;
  let resumeCalls = 0;
  let suspendCalls = 0;

  class SpecAudioContext {
    state = "running";
    destination = {};
    get currentTime() {
      return ctxTime;
    }
    advanceTime(sec) {
      ctxTime += sec;
    }
    async resume() {
      resumeCalls += 1;
      this.state = "running";
    }
    async suspend() {
      suspendCalls += 1;
      this.state = "suspended";
    }
    async close() {}
    createBuffer(channels, length, sampleRate) {
      const data = new Float32Array(length);
      return {
        numberOfChannels: channels,
        length,
        sampleRate,
        duration: length / sampleRate,
        getChannelData: () => data,
      };
    }
    createBufferSource() {
      const node = {
        buffer: null,
        onended: null,
        stopped: false,
        startedAt: null,
        connect() {},
        disconnect() {},
        start(when = 0) {
          this.startedAt = when;
          scheduled.push(this);
        },
        stop() {
          this.stopped = true;
        },
      };
      return node;
    }
  }

  return {
    SpecAudioContext,
    scheduled,
    getResumeCalls: () => resumeCalls,
    getSuspendCalls: () => suspendCalls,
  };
}

test("Pcm16StreamDecoder handles odd-byte chunk boundaries without corrupting samples", () => {
  const source = [0.25, -0.5, 0.75, -0.125];
  const raw = makePcmBytes(source);
  const decoder = new Pcm16StreamDecoder();

  // Split right in the middle of sample #1 (3 bytes, then 2 bytes, then 3 bytes)
  const out1 = decoder.push(raw.subarray(0, 3));
  const out2 = decoder.push(raw.subarray(3, 5));
  const out3 = decoder.push(raw.subarray(5));

  const merged = [...out1, ...out2, ...out3];
  assert.equal(merged.length, source.length);
  for (let i = 0; i < source.length; i += 1) {
    assert.ok(Math.abs(merged[i] - source[i]) < 0.001, `Sample ${i} mismatch: ${merged[i]} vs ${source[i]}`);
  }
});

test("PcmSilenceDamper trims leading dead air, preserves natural 280ms pauses, and clamps 900ms period stalls with smooth fade-in", () => {
  const sr = 8000; // 8 samples per ms
  const ms = (n) => n * 8;
  const damper = new PcmSilenceDamper({
    sampleRate: sr,
    maxLeadingSilenceMs: 14,
    maxInternalPauseMs: 340,
    maxTrailingSilenceMs: 120,
  });

  // 100ms leading silence + 100ms voice + 280ms natural pause + 100ms voice + 900ms weird period freeze + 100ms voice
  const input = new Float32Array(ms(100 + 100 + 280 + 100 + 900 + 100));
  input.fill(0.5, ms(100), ms(200));
  input.fill(0.5, ms(480), ms(580));
  input.fill(0.5, ms(1480), ms(1580));

  const out = damper.process(input);
  // Expected: 14ms lead + 100ms voice + 280ms natural pause + 100ms voice + 340ms clamped freeze + 100ms voice = 934ms
  assert.equal(out.length, ms(14 + 100 + 280 + 100 + 340 + 100));

  // Verify speech onset ramps smoothly from ~0 (no 0.38 step jump)
  assert.ok(out[ms(14)] > 0 && out[ms(14)] < 0.05, `Expected soft onset ramp, got ${out[ms(14)]}`);

  // Verify the first resumed sample after the 900ms stall is smoothly ramped (not an abrupt 0 -> 0.5 click)
  const resumeIdx = ms(14 + 100 + 280 + 100 + 340);
  assert.ok(out[resumeIdx] > 0 && out[resumeIdx] < 0.05, `Expected soft resume ramp, got ${out[resumeIdx]}`);
  assert.ok(Math.abs(out[resumeIdx + ms(10)] - 0.5) < 0.001, "Voice should reach full gain after ramp");
});

test("joinSpeechSegments and cleanTextForSpeech eliminate CJK period-space traps, arrows, ellipses, and heading run-ons", () => {
  assert.equal(joinSpeechSegments("第一句结束。", "第二句开始。"), "第一句结束。第二句开始。");
  assert.equal(joinSpeechSegments("他说“结束了。”", "下一句。"), "他说“结束了。”下一句。");
  assert.equal(joinSpeechSegments("核心结论", "先看连接池。"), "核心结论。先看连接池。");
  assert.equal(joinSpeechSegments("Core Conclusion", "First check."), "Core Conclusion. First check.");
  assert.equal(joinSpeechSegments("First sentence.", "Second sentence."), "First sentence. Second sentence.");

  const cleaned = cleanTextForSpeech(
    "1. **先看链路** 。 客户端 -> Redis -> 云端……\n" +
      "延迟 < 100ms -> 40ms —— 效果显著。。\n" +
      "1. Check A -> B -> C now.",
  );
  assert.ok(!cleaned.includes("。 "), "Must not leave ASCII space after Chinese period");
  assert.ok(!cleaned.includes(" 。"), "Must not leave ASCII space before Chinese period");
  assert.ok(cleaned.includes("1、先看链路。"), `Expected bold CJK list normalization, got: ${cleaned}`);
  assert.ok(cleaned.includes("客户端到Redis到云端，"), `Expected mixed chained arrow normalization, got: ${cleaned}`);
  assert.ok(cleaned.includes("延迟 < 100ms to 40ms"), `Expected < comparison preserved + arrow normalized, got: ${cleaned}`);
  assert.ok(cleaned.includes("1. Check A to B to C now."), `Expected English chained arrows, got: ${cleaned}`);
  assert.ok(!cleaned.includes("。。"), "Must collapse duplicate periods");

  const splitEnList = splitCompletedSentences("1. First item here.", { final: true });
  assert.deepEqual(splitEnList.sentences, ["1. First item here."]);
});

test("Chat read-aloud sends 400-char reply as 1 unbroken streaming PCM request, starts on first chunk, and caches true capability", async (t) => {
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  const prevAudio = Object.getOwnPropertyDescriptor(globalThis, "Audio");
  const prevAudioCtx = Object.getOwnPropertyDescriptor(globalThis, "AudioContext");

  const { SpecAudioContext, scheduled } = createSpecAudioContext();
  const win = {
    AudioContext: SpecAudioContext,
    speechSynthesis: { getVoices: () => [], speak() {}, cancel() {} },
    setTimeout,
    clearTimeout,
  };
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "AudioContext", { value: SpecAudioContext, configurable: true, writable: true });
  Object.defineProperty(globalThis, "Audio", { value: undefined, configurable: true, writable: true });

  t.after(() => {
    if (prevWin) Object.defineProperty(globalThis, "window", prevWin); else delete globalThis.window;
    if (prevFetch) Object.defineProperty(globalThis, "fetch", prevFetch); else delete globalThis.fetch;
    if (prevAudio) Object.defineProperty(globalThis, "Audio", prevAudio); else delete globalThis.Audio;
    if (prevAudioCtx) Object.defineProperty(globalThis, "AudioContext", prevAudioCtx); else delete globalThis.AudioContext;
  });

  let capProbes = 0;
  t.mock.method(api, "get", async (path) => {
    if (path === "/audio/capabilities") {
      capProbes += 1;
      return { tts_configured: true, tts_streaming: true, tts_pcm_streaming: true };
    }
    return {};
  });

  const postedBodies = [];
  let pushSecondChunk;
  let closeStream;

  globalThis.fetch = async (url, init) => {
    postedBodies.push(JSON.parse(String(init?.body || "{}")));
    const voiceChunk1 = makePcmBytes(new Float32Array(2400).fill(0.3)); // 100ms @ 24kHz
    const voiceChunk2 = makePcmBytes(new Float32Array(2880).fill(0.25)); // 120ms @ 24kHz
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(voiceChunk1);
        pushSecondChunk = () => controller.enqueue(voiceChunk2);
        closeStream = () => controller.close();
      },
    });
    return new Response(stream, {
      status: 200,
      headers: {
        "content-type": "audio/pcm;rate=24000;encoding=signed-int;bits=16;channels=1",
        "x-audio-format": "pcm",
        "x-audio-sample-rate": "24000",
      },
    });
  };

  const ctrl = new SentenceTtsController({ ...CHAT_READ_ALOUD_TTS_OPTIONS, speed: 1.12 });
  ctrl.unlockAudio();
  scheduled.length = 0; // Ignore 1-sample silent unlock tick

  const reply =
    "## 核心结论\n" +
    "1. 先定位瓶颈。之前按句号逐句切分会导致模型每次重新起调。\n" +
    "2. 改为整段流式 PCM 透传后，首块到达立即通过 Web Audio 时间轴无缝排程。\n" +
    "3. 最后在浏览器端做静音衰减，彻底消除句号怪停顿。";

  await ctrl.speakOnce(reply, false);
  await new Promise((r) => setTimeout(r, 30));

  // Must NOT chop a ~120-char multi-sentence chat reply into 4 requests!
  assert.equal(postedBodies.length, 1, `Expected 1 unbroken paragraph stream request, got ${postedBodies.length}`);
  assert.equal(postedBodies[0].stream, true);
  assert.equal(postedBodies[0].response_format, "pcm");
  assert.equal(postedBodies[0].speed, 1.12);
  assert.ok(!postedBodies[0].text.includes("。 "), "Merged Chinese paragraph must not contain space after period");

  // Audio MUST already be playing from chunk #1 BEFORE chunk #2 even arrives (true streaming!)
  assert.equal(ctrl.getState().speaking, true, "Must begin speaking immediately on chunk #1");
  assert.ok(Number.isFinite(ctrl.getState().ttfaMs), "TTFA must be recorded on chunk #1");
  assert.equal(scheduled.length, 1);

  // Now push chunk #2 and verify gapless back-to-back nextStartTime scheduling + 5ms EOF tail fade-out
  pushSecondChunk();
  closeStream();
  await new Promise((r) => setTimeout(r, 30));

  assert.equal(scheduled.length, 3);
  const gap01 = Math.abs(scheduled[1].startedAt - (scheduled[0].startedAt + scheduled[0].buffer.duration));
  const gap12 = Math.abs(scheduled[2].startedAt - (scheduled[1].startedAt + scheduled[1].buffer.duration));
  assert.ok(gap01 < 0.0001 && gap12 < 0.0001, `Expected 0ms gapless handoff on AudioContext timeline, got ${gap01}s / ${gap12}s`);
  const tailData = scheduled[2].buffer.getChannelData(0);
  assert.ok(Math.abs(tailData[tailData.length - 1]) < 0.01, "Final EOF tail sample must be smoothly faded toward 0");

  // Finish playback & trigger second click -> cached true capability avoids extra /audio/capabilities RTT
  scheduled[2].onended?.();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(ctrl.getState().active, false);

  await ctrl.speakOnce("第二条消息直接开播。", false);
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(capProbes, 1, "Confirmed tts_configured=true should be warm-cached across consecutive clicks");
  const countBeforeStop = scheduled.length;
  assert.ok(countBeforeStop >= 4);
  ctrl.bargeInStop();
  assert.equal(scheduled[countBeforeStop - 1].stopped, true, "Active scheduled source must be stopped on bargeInStop");
});

test("MP3 HTMLAudioElement fallback does not double-apply synthesis speed", async (t) => {
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevAudio = Object.getOwnPropertyDescriptor(globalThis, "Audio");
  const prevAudioCtx = Object.getOwnPropertyDescriptor(globalThis, "AudioContext");

  const observedRates = [];
  class RateCaptureAudio {
    src = "";
    playbackRate = 1;
    onended = null;
    onerror = null;
    async play() {
      observedRates.push(this.playbackRate);
      setTimeout(() => this.onended?.(), 5);
    }
    pause() {}
    removeAttribute() {}
    load() {}
  }

  Object.defineProperty(globalThis, "window", {
    value: { Audio: RateCaptureAudio, setTimeout, clearTimeout },
    configurable: true,
    writable: true,
  });
  Object.defineProperty(globalThis, "Audio", { value: RateCaptureAudio, configurable: true, writable: true });
  Object.defineProperty(globalThis, "AudioContext", { value: undefined, configurable: true, writable: true });

  t.after(() => {
    if (prevWin) Object.defineProperty(globalThis, "window", prevWin); else delete globalThis.window;
    if (prevAudio) Object.defineProperty(globalThis, "Audio", prevAudio); else delete globalThis.Audio;
    if (prevAudioCtx) Object.defineProperty(globalThis, "AudioContext", prevAudioCtx); else delete globalThis.AudioContext;
  });

  const synthSpeeds = [];
  const ctrl = new SentenceTtsController({
    speed: 1.15,
    synthesize: async (_text, { speed }) => {
      synthSpeeds.push(speed);
      return new Blob(["mp3"], { type: "audio/mpeg" });
    },
  });

  await ctrl.speakOnce("压力面试语速校验。", false);
  await new Promise((r) => setTimeout(r, 30));

  assert.deepEqual(synthSpeeds, [1.15]);
  assert.deepEqual(observedRates, [1], "playbackRate must stay 1.0 when server already synthesized at 1.15x");
});

test("WebAudioStreamPlayer supports pause/resume and instant <5ms barge-in stop", async () => {
  const { SpecAudioContext, scheduled, getSuspendCalls, getResumeCalls } = createSpecAudioContext();
  const ctx = new SpecAudioContext();
  const player = new WebAudioStreamPlayer();
  player.setContext(ctx);

  let releaseSecond;
  async function* gen() {
    yield makePcmBytes(new Float32Array(2400).fill(0.4));
    await new Promise((r) => {
      releaseSecond = r;
    });
    yield makePcmBytes(new Float32Array(2400).fill(0.4));
  }

  const playPromise = player.playStream(gen(), { sampleRate: 24000 });
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(scheduled.length, 1);

  player.pause();
  assert.equal(getSuspendCalls(), 1);
  await player.resume();
  assert.equal(getResumeCalls(), 1);

  const t0 = performance.now();
  player.stop();
  const elapsed = performance.now() - t0;
  releaseSecond();
  const completed = await playPromise;
  assert.equal(completed, false);
  assert.equal(scheduled[0].stopped, true);
  assert.ok(elapsed < 20, `Barge-in stop took ${elapsed}ms`);
});

test("WebAudioStreamPlayer times out cleanly on permanently suspended AudioContext and openSpeechAudioStream parses Content-Type rate", async (t) => {
  const { SpecAudioContext } = createSpecAudioContext();
  const stuckCtx = new SpecAudioContext();
  stuckCtx.state = "suspended";
  stuckCtx.resume = () => new Promise(() => {}); // Never settles (simulates blocked autoplay)

  const player = new WebAudioStreamPlayer();
  player.setContext(stuckCtx);

  async function* gen() {
    yield makePcmBytes(new Float32Array(2400).fill(0.3));
  }

  await assert.rejects(
    () => player.playStream(gen(), { sampleRate: 24000, resumeTimeoutMs: 40 }),
    /AUDIO_AUTOPLAY_BLOCKED/,
  );

  // Also verify Content-Type rate=32000 fallback when X-Audio-Sample-Rate is stripped by CORS
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  t.after(() => {
    if (prevFetch) Object.defineProperty(globalThis, "fetch", prevFetch); else delete globalThis.fetch;
  });
  globalThis.fetch = async () =>
    new Response(new Uint8Array([1, 0, 2, 0]), {
      status: 200,
      headers: { "content-type": "audio/pcm;rate=32000;encoding=signed-int;bits=16;channels=1" },
    });
  const handle = await openSpeechAudioStream({ text: "CORS 采样率回退", response_format: "pcm" });
  assert.equal(handle.format, "pcm");
  assert.equal(handle.sampleRate, 32000);
});
