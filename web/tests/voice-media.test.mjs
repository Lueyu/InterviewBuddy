import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { HoldToTalkButton } from "../src/interview/voice/HoldToTalkButton.tsx";
import {
  VoicePlayer,
  VoiceRecorder,
  speakText,
  transcribeClip,
  voiceErrorMessage,
} from "../src/interview/voice/voiceMedia.ts";

function replaceGlobal(t, key, value) {
  const original = Object.getOwnPropertyDescriptor(globalThis, key);
  Object.defineProperty(globalThis, key, { configurable: true, value });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, key, original);
    else delete globalThis[key];
  });
}

function microphone(t) {
  const track = { stop: t.mock.fn() };
  const stream = { getTracks: () => [track] };
  const getUserMedia = t.mock.fn(async () => stream);
  replaceGlobal(t, "navigator", { mediaDevices: { getUserMedia } });
  const captures = [];
  class Capture {
    static isTypeSupported(type) {
      return type === "audio/mp4";
    }
    constructor(_, { mimeType }) {
      this.mimeType = mimeType;
      captures.push(this);
    }
    state = "inactive";
    timeslice = null;
    start(ms) {
      this.timeslice = ms;
      this.state = "recording";
    }
    emit(size = 512) {
      this.ondataavailable?.({ data: new Blob([new Uint8Array(size)], { type: this.mimeType }) });
    }
    stop() {
      this.state = "inactive";
      queueMicrotask(() => {
        this.emit();
        this.onstop?.();
      });
    }
  }
  replaceGlobal(t, "MediaRecorder", Capture);
  const recorder = new VoiceRecorder();
  t.after(() => recorder.cancel());
  const clips = [],
    errors = [];
  const start = (seconds) =>
    recorder.start(
      (file) => clips.push(file),
      (e) => errors.push(e.code),
      seconds,
    );
  return { recorder, start, clips, errors, track, stream, getUserMedia, captures, Capture };
}

test("tap twice, stop twice, retain exactly one Safari clip including final chunk", async (t) => {
  const { recorder, start, clips, errors, getUserMedia, captures, track } = microphone(t);
  const pending = start();
  assert.equal(await start(), false);
  assert.equal(await pending, true);
  assert.equal(getUserMedia.mock.callCount(), 1);
  assert.equal(captures[0].timeslice, 250);
  captures[0].emit(1234);
  recorder.stop();
  recorder.stop();
  await Promise.resolve();
  assert.deepEqual(errors, []);
  assert.equal(track.stop.mock.callCount(), 1);
  assert.equal(clips.length, 1);
  assert.equal(clips[0].type, "audio/mp4");
  assert.match(clips[0].name, /\.m4a$/);
  assert.equal(clips[0].size, 1746);
});

test("cancel during permission or final data does not leak tracks or old bytes", async (t) => {
  const { start, recorder, stream, track, getUserMedia, clips, errors } = microphone(t);
  const late = Promise.withResolvers();
  getUserMedia.mock.mockImplementationOnce(() => late.promise);
  const old = start();
  recorder.cancel();
  assert.equal(await old, false);
  assert.equal(await start(), true);
  recorder.stop();
  recorder.cancel();
  assert.equal(await start(), true);
  late.resolve(stream);
  await Promise.resolve();
  assert.equal(track.stop.mock.callCount(), 2);
  recorder.stop();
  await Promise.resolve();
  assert.equal(clips.length, 1);
  assert.equal(clips[0].size, 512);
  assert.deepEqual(errors, []);
});

test("unsupported MIME or denied permission gives a text alternative, never browser dictation", async (t) => {
  const { start, Capture, errors, getUserMedia } = microphone(t);
  getUserMedia.mock.mockImplementationOnce(async () => {
    throw new DOMException("", "NotAllowedError");
  });
  assert.equal(await start(), false);
  Capture.isTypeSupported = () => false;
  assert.equal(await start(), false);
  assert.equal(getUserMedia.mock.callCount(), 1);
  assert.deepEqual(errors, ["denied", "unsupported"]);
});

test("hard limits and capture failures close the microphone once without sending fragments", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { start, captures, errors, clips, track } = microphone(t);
  await start();
  captures[0].emit(5 * 1024 * 1024 + 1);
  await start();
  captures[1].onerror();
  await start(500);
  t.mock.timers.tick(180000);
  await Promise.resolve();
  assert.equal(track.stop.mock.callCount(), 3);
  assert.equal(clips.length, 1);
  assert.deepEqual(errors, ["oversize", "capture"]);
});

function speaker(t) {
  const elements = [];
  class Audio {
    constructor() {
      elements.push(this);
    }
    play = t.mock.fn(async () => {});
    pause() {}
    removeAttribute() {
      this.src = "";
    }
    load() {}
  }
  replaceGlobal(t, "Audio", Audio);
  const player = new VoicePlayer();
  t.after(() => player.stop());
  return { player, elements };
}

const sound = new Blob(["mock speech"], { type: "audio/mpeg" });

test("playback that never advances unlocks the controls and keeps the audio for manual replay", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval"] });
  const { player, elements } = speaker(t);
  const load = t.mock.fn(async () => sound);
  const stale = player.play(load, "silent");
  await new Promise((resolve) => setImmediate(resolve));
  t.mock.timers.tick(15_000);
  await assert.rejects(stale, { code: "playback" });
  assert.equal(elements[0].src, "");
  const replay = player.play(load, "silent");
  elements[0].onended();
  assert.equal(await replay, true);
  assert.equal(load.mock.callCount(), 1);
});

test("touch uses tap to start and finish, retries the retained clip, and drops a late result after navigation", async (t) => {
  const { captures } = microphone(t);
  const doc = Object.assign(new EventTarget(), {
    documentElement: { dataset: {}, lang: "zh" },
    visibilityState: "visible",
  });
  replaceGlobal(t, "document", doc);
  const files = [];
  const received = [];
  const delayed = Promise.withResolvers();
  let signal;
  replaceGlobal(t, "fetch", async (_, options) => {
    files.push(options.body.get("file"));
    signal = options.signal;
    if (files.length === 1)
      return Response.json({ detail: { code: "ASR_UNAVAILABLE" } }, { status: 503 });
    if (files.length === 2) return Response.json({ text: "accepted" });
    return delayed.promise;
  });
  const component = (key) =>
    h(HoldToTalkButton, { key, onTranscript: (text) => received.push(text) });
  let view;
  await act(async () => {
    view = create(component(1));
  });
  t.after(async () => {
    await act(async () => view.unmount());
  });
  async function tap() {
    const button = view.root.findAllByType("button")[0];
    await act(async () => {
      button.props.onPointerDown({ pointerType: "touch", button: 0 });
      button.props.onPointerUp();
      button.props.onClick({ detail: 1 });
    });
  }
  await tap();
  assert.equal(captures[0].state, "recording");
  assert.equal(files.length, 0);
  await tap();
  assert.equal(captures[0].state, "inactive");
  assert.equal(files.length, 1);
  await act(async () => view.root.findByProps({ className: "cp-voice-toast-btn" }).props.onClick());
  assert.equal(files[0], files[1]);
  assert.deepEqual(received, ["accepted"]);
  await tap();
  await tap();
  assert.equal(files.length, 3);
  await act(async () => view.update(component(2)));
  assert.ok(signal.aborted);
  await act(async () => delayed.resolve(Response.json({ text: "stale" })));
  assert.deepEqual(received, ["accepted"]);
  await tap();
  doc.visibilityState = "hidden";
  await act(async () => {
    doc.dispatchEvent(new Event("visibilitychange"));
  });
  assert.equal(captures.at(-1).state, "inactive");
  assert.equal(files.length, 3);
});

test("gesture unlock, a rejected play, and manual retry reuse one element and one synthesis", async (t) => {
  const { player, elements } = speaker(t);
  assert.equal(await player.unlock(), true);
  const audio = elements[0];
  const load = t.mock.fn(async () => sound);
  audio.play.mock.mockImplementationOnce(async () => {
    throw new DOMException("", "NotAllowedError");
  });
  const first = player.play(load, "turn-1");
  assert.equal(player.play(load, "turn-1"), first);
  await assert.rejects(first, { code: "blocked" });
  const retry = player.play(load, "turn-1");
  await new Promise((resolve) => setImmediate(resolve));
  audio.onended();
  assert.equal(await retry, true);
  assert.equal(elements.length, 1);
  assert.equal(load.mock.callCount(), 1);
});

test("next turn cancels stale synthesis, stop releases the active URL and settles playback", async (t) => {
  const { player, elements } = speaker(t);
  const stale = Promise.withResolvers();
  const load = t.mock.fn(() => stale.promise);
  const old = player.play(load, "previous");
  const current = player.play(async () => sound, "current");
  assert.equal(await old, false);
  assert.equal(load.mock.calls[0].arguments[0].aborted, true);
  stale.resolve(sound);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(elements[0].play.mock.callCount(), 1);
  assert.match(elements[0].src, /^blob:/);
  player.stop();
  assert.equal(await current, false);
  assert.equal(elements[0].src, "");
});

test("transcription preserves the source file for retry, distinguishes unavailable from unconfigured", async (t) => {
  const file = new File(["test audio"], "test.m4a", { type: "audio/mp4" });
  let count = 0;
  replaceGlobal(t, "fetch", async (url, options) => {
    assert.match(url, /\/audio\/transcribe$/);
    assert.equal(options.headers["X-Workspace"], "personal");
    assert.equal(options.body.get("file"), file);
    assert.equal(options.body.get("language"), "zh");
    if (++count === 1)
      return Response.json({ detail: { code: "ASR_UNAVAILABLE" } }, { status: 503 });
    return Response.json({ text: "raw", raw_transcript: "raw", transcript: " corrected " });
  });
  await assert.rejects(transcribeClip(file), (error) => {
    assert.doesNotMatch(voiceErrorMessage(error), /配置|密钥/);
    return error.status === 503;
  });
  assert.match(voiceErrorMessage({ code: "ASR_UNCONFIGURED", status: 503 }), /配置/);
  assert.match(voiceErrorMessage({ code: "ASR_INSUFFICIENT_BALANCE", status: 402 }), /余额不足/);
  assert.match(voiceErrorMessage({ code: "SPEND_FUSE_TRIPPED", status: 429 }), /额度/);
  const result = await transcribeClip(file);
  assert.equal(result.text, "corrected");
  assert.equal(result.raw_transcript, "raw");
});

test("ASR timeout and TTS cancellation terminate HTTP even on a stalled response", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const signals = [];
  replaceGlobal(t, "fetch", (_, { signal }) => {
    signals.push(signal);
    return new Promise(() => {});
  });
  const clip = new File(["voice"], "test.webm");
  const timed = transcribeClip(clip);
  const cancel = new AbortController();
  const interrupted = speakText("Question", cancel.signal);
  cancel.abort();
  await assert.rejects(interrupted, { name: "AbortError" });
  t.mock.timers.tick(90000);
  await assert.rejects(timed, { code: "timeout" });
  assert.ok(signals.length === 2 && signals.every((s) => s.aborted));
});
