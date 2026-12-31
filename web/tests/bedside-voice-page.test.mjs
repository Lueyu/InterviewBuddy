import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api } from "../src/api/client.ts";
import { setLocale } from "../src/i18n.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import BedsideVoicePage from "../src/interview/voice/BedsideVoicePage.tsx";

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join(" ");
  if (typeof node === "object" && "children" in node && node.children) {
    return textOf(node.children);
  }
  return "";
}

function setupBedsideEnv(t) {
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
    Audio: Object.getOwnPropertyDescriptor(globalThis, "Audio"),
    AudioContext: Object.getOwnPropertyDescriptor(globalThis, "AudioContext"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
  };

  const storageMap = new Map();
  const storage = {
    getItem: (k) => (storageMap.has(k) ? storageMap.get(k) : null),
    setItem: (k, v) => storageMap.set(k, String(v)),
    removeItem: (k) => storageMap.delete(k),
    clear: () => storageMap.clear(),
  };

  class FakeAudio {
    src = "";
    playbackRate = 1;
    paused = true;
    onended = null;
    onerror = null;
    async play() {
      this.paused = false;
      if (this.src.startsWith("data:audio/wav")) return;
      setTimeout(() => {
        if (!this.paused) this.onended?.();
      }, 10);
    }
    pause() {
      this.paused = true;
    }
  }

  class FakeAudioContext {
    state = "running";
    currentTime = 0;
    async resume() {}
    async close() {}
    createBuffer() { return {}; }
    createBufferSource() { return { buffer: null, connect() {}, start() {} }; }
    createOscillator() { return { type: "sine", frequency: { value: 440 }, connect() {}, start() {}, stop() {} }; }
    createGain() { return { gain: { value: 0.04 }, connect() {} }; }
    destination = {};
  }

  const doc = {
    visibilityState: "visible",
    documentElement: { dataset: {}, style: {} },
    addEventListener() {},
    removeEventListener() {},
  };

  const win = {
    localStorage: storage,
    Audio: FakeAudio,
    AudioContext: FakeAudioContext,
    speechSynthesis: {
      getVoices: () => [{ localService: true, lang: "zh-CN" }],
      speak(u) { setTimeout(() => u.onend?.(), 5); },
      cancel() {},
    },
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
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    writable: true,
    value: {
      language: "zh-CN",
      vibrate() { return true; },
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

function renderBedside(workspace = "personal", initialPath = "/voice") {
  setLocale("zh-CN");
  return create(
    h(
      WorkspaceSessionProviderForTest,
      { activeWorkspace: workspace, demoReadonly: workspace === "demo" },
      h(
        MemoryRouter,
        { initialEntries: [initialPath] },
        h(Routes, null, h(Route, { path: "/voice", element: h(BedsideVoicePage) })),
      ),
    ),
  );
}

test("BedsideVoicePage stays 100% read-only in demo workspace with zero mutating API requests", async (t) => {
  setupBedsideEnv(t);
  let postCount = 0;
  t.mock.method(api, "post", async () => {
    postCount += 1;
    return {};
  });

  let view;
  await act(async () => {
    view = renderBedside("demo");
  });
  assert.equal(postCount, 0, "Demo workspace must not fire POST /voice-companion/sessions");
  const notice = view.root.findByProps({ "data-testid": "bedside-demo-notice" });
  assert.ok(textOf(notice).includes("演示工作区仅支持只读体验"));
  await act(async () => view.unmount());
});

test("BedsideVoicePage boots grounded context, streams spoken reply via text fallback, and generates study note without SRS side effects", async (t) => {
  setupBedsideEnv(t);
  const posted = [];

  t.mock.method(api, "post", async (path, body) => {
    posted.push({ path, body });
    if (path === "/voice-companion/sessions") {
      return {
        ok: true,
        session_id: 42,
        resumed: false,
        title: "语音伴学",
        status: "active",
        channel: "voice_companion",
        grounding: {
          project_names: ["InterviewBuddy"],
          project_cards_count: 1,
          active_jd_title: "上海 AI Agent 架构师",
        },
        audio: {
          asr_configured: true,
          tts_configured: true,
          asr_provider: "siliconflow",
          asr_model: "FunAudioLLM/SenseVoiceSmall",
          tts_provider: "siliconflow",
          tts_model: "FunAudioLLM/CosyVoice2-0.5B",
        },
      };
    }
    if (path === "/study/sessions/42/messages") {
      return {
        user_message_id: 101,
        assistant_message_id: 102,
        status: "generating",
        attempt: 1,
      };
    }
    if (path === "/voice-companion/sessions/42/finish-note") {
      return {
        ok: true,
        session_id: 42,
        session_status: "ended",
        note_id: 77,
        version_id: 88,
        title: "三阶段短事务与项目并发复盘",
        body: "## 核心概念精炼\n- 耗时外部调用移出数据库行锁短事务。\n\n## 结合我的项目 · 面试表达要点\n- 结合 InterviewBuddy 阐述写回围栏。",
        sources: [],
        model: "doubao-seed-1-6",
        conflict: false,
        message_count: 2,
        generation_mode: "llm",
        side_effects: { srs_cards_created: 0, memories_created: 0 },
        replayed: false,
      };
    }
    return {};
  });

  t.mock.method(api, "get", async (path) => {
    if (path === "/audio/capabilities") return { tts_configured: true, asr_configured: true };
    return {};
  });

  // Mock SSE stream & TTS audio fetch
  globalThis.fetch = async (url) => {
    const s = String(url);
    if (s.includes("/messages/102/stream")) {
      const sse =
        `data: ${JSON.stringify({ id: 102, status: "generating", stage: "streaming", content: "先说核心结论。", attempt: 1 })}\n\n` +
        `data: ${JSON.stringify({ id: 102, status: "completed", stage: "completed", content: "先说核心结论。在你的 InterviewBuddy 项目里，短事务先落票释放锁。", attempt: 1 })}\n\n`;
      return new Response(sse, { status: 200, headers: { "content-type": "text/event-stream" } });
    }
    if (s.includes("/audio/speech")) {
      return new Response(new Uint8Array([1, 2, 3]), { status: 200, headers: { "content-type": "audio/mpeg" } });
    }
    return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
  };

  let view;
  await act(async () => {
    view = renderBedside("personal");
    await new Promise((r) => setTimeout(r, 30));
  });

  const groundingEl = view.root.findByProps({ "data-testid": "bedside-grounding-summary" });
  const groundingText = textOf(groundingEl);
  assert.ok(groundingText.includes("InterviewBuddy"));
  assert.ok(groundingText.includes("上海 AI Agent 架构师"));
  assert.ok(!groundingText.includes("card_"), "Must never leak raw entity hash IDs");

  // Open text fallback & send a turn
  const textBtn = view.root.findByProps({ "data-testid": "bedside-text-toggle-btn" });
  await act(async () => textBtn.props.onClick());
  const textArea = view.root.findByProps({ "data-testid": "bedside-text-input" });
  await act(async () => textArea.props.onChange({ target: { value: "聊聊我项目里的短事务设计" } }));
  const form = view.root.findByProps({ "data-testid": "bedside-text-sheet" });
  await act(async () => {
    form.props.onSubmit({ preventDefault() {} });
    await new Promise((r) => setTimeout(r, 80));
  });

  const sendReq = posted.find((p) => p.path === "/study/sessions/42/messages");
  assert.ok(sendReq, "Should send turn to StudyChat");
  assert.equal(sendReq.body.voice_context.channel, "voice_companion");

  // Finish session & generate note
  const finishBtn = view.root.findByProps({ "data-testid": "bedside-finish-note-btn" });
  await act(async () => finishBtn.props.onClick());
  const confirmBtn = view.root.findByProps({ "data-testid": "bedside-confirm-finish-btn" });
  await act(async () => {
    confirmBtn.props.onClick();
    await new Promise((r) => setTimeout(r, 40));
  });

  const noteSheet = view.root.findByProps({ "data-testid": "bedside-note-result-sheet" });
  const noteText = textOf(noteSheet);
  assert.ok(noteText.includes("三阶段短事务与项目并发复盘"));
  assert.ok(noteText.includes("未修改记忆与复习卡"));

  const finishReq = posted.find((p) => p.path === "/voice-companion/sessions/42/finish-note");
  assert.ok(finishReq);
  assert.equal(finishReq.body.end_session, true);
  assert.ok(finishReq.body.request_id.startsWith("vcnote"));

  await act(async () => view.unmount());
});

test("BedsideVoicePage preserves interrupted_message_id on post-stream barge-in and interrupts before sending text fallback", async (t) => {
  setupBedsideEnv(t);
  const posted = [];
  let audioFinishTrigger = null;

  globalThis.Audio = class HoldAudio {
    src = "";
    playbackRate = 1;
    paused = true;
    onended = null;
    onerror = null;
    removeAttribute(attr) {
      if (attr === "src") this.src = "";
    }
    load() {}
    async play() {
      this.paused = false;
      if (this.src.startsWith("data:audio/wav")) return;
      audioFinishTrigger = () => this.onended?.();
    }
    pause() {
      this.paused = true;
    }
  };

  let msgSeq = 0;
  t.mock.method(api, "post", async (path, body) => {
    posted.push({ path, body });
    if (path === "/voice-companion/sessions") {
      return {
        ok: true,
        session_id: 99,
        resumed: false,
        title: "语音伴学",
        status: "active",
        channel: "voice_companion",
        grounding: { project_names: ["InterviewBuddy"], project_cards_count: 1, active_jd_title: null },
        audio: { asr_configured: true, tts_configured: true, asr_provider: "siliconflow", asr_model: "", tts_provider: "siliconflow", tts_model: "" },
      };
    }
    if (path === "/study/sessions/99/messages") {
      msgSeq += 1;
      return {
        user_message_id: 200 + msgSeq * 2,
        assistant_message_id: 201 + msgSeq * 2,
        status: "generating",
        attempt: 1,
      };
    }
    return { ok: true };
  });

  t.mock.method(api, "get", async (path) => {
    if (path === "/audio/capabilities") return { tts_configured: true, asr_configured: true };
    return {};
  });

  globalThis.fetch = async (url) => {
    const s = String(url);
    if (s.includes("/messages/203/stream")) {
      // SSE completes quickly while TTS audio is still playing
      const sse = `data: ${JSON.stringify({ id: 203, status: "completed", stage: "completed", content: "第一句先讲锁粒度。第二句讲写回围栏。", attempt: 1 })}\n\n`;
      return new Response(sse, { status: 200, headers: { "content-type": "text/event-stream" } });
    }
    if (s.includes("/messages/205/stream")) {
      const sse = `data: ${JSON.stringify({ id: 205, status: "completed", stage: "completed", content: "好的，顺着锁粒度继续拆解。", attempt: 1 })}\n\n`;
      return new Response(sse, { status: 200, headers: { "content-type": "text/event-stream" } });
    }
    if (s.includes("/audio/speech")) {
      return new Response(new Uint8Array([1, 2, 3]), { status: 200, headers: { "content-type": "audio/mpeg" } });
    }
    return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
  };

  let view;
  await act(async () => {
    view = renderBedside("personal");
    await new Promise((r) => setTimeout(r, 30));
  });

  // Turn 1 via text fallback
  const textBtn = view.root.findByProps({ "data-testid": "bedside-text-toggle-btn" });
  await act(async () => textBtn.props.onClick());
  const input1 = view.root.findByProps({ "data-testid": "bedside-text-input" });
  await act(async () => input1.props.onChange({ target: { value: "聊聊锁粒度" } }));
  await act(async () => {
    view.root.findByProps({ "data-testid": "bedside-text-sheet" }).props.onSubmit({ preventDefault() {} });
    await new Promise((r) => setTimeout(r, 50));
  });

  // SSE completed already, but audio is STILL speaking (HoldAudio didn't end)
  const rootEl = view.root.findByProps({ "data-testid": "bedside-voice-page" });
  assert.equal(rootEl.props["data-phase"], "speaking");
  assert.ok(typeof audioFinishTrigger === "function");

  // Turn 2 via text fallback WHILE speaking -> must carry interrupted_message_id === 203 and spoken_up_to!
  await act(async () => textBtn.props.onClick());
  const input2 = view.root.findByProps({ "data-testid": "bedside-text-input" });
  await act(async () => input2.props.onChange({ target: { value: "等等，锁粒度这里再细讲下" } }));
  await act(async () => {
    view.root.findByProps({ "data-testid": "bedside-text-sheet" }).props.onSubmit({ preventDefault() {} });
    await new Promise((r) => setTimeout(r, 50));
  });

  const msgPosts = posted.filter((p) => p.path === "/study/sessions/99/messages");
  assert.equal(msgPosts.length, 2);
  assert.equal(msgPosts[1].body.voice_context.interrupted_message_id, 203);
  assert.ok(msgPosts[1].body.voice_context.spoken_up_to.includes("第一句先讲锁粒度"));

  await act(async () => view.unmount());
});

test("BedsideVoicePage forwards ?session=ID to POST /voice-companion/sessions and drops it on New Session", async (t) => {
  setupBedsideEnv(t);
  const startBodies = [];

  t.mock.method(api, "post", async (path, body) => {
    if (path === "/voice-companion/sessions") {
      startBodies.push(body);
      return {
        ok: true,
        session_id: body.session_id ?? 120,
        resumed: Boolean(body.session_id),
        title: body.session_id ? "Redis 缓存一致性复盘" : "语音伴学",
        status: "active",
        channel: "voice_companion",
        grounding: { project_names: [], project_cards_count: 0, active_jd_title: null },
        audio: { asr_configured: true, tts_configured: true, asr_provider: "siliconflow", asr_model: "", tts_provider: "siliconflow", tts_model: "" },
      };
    }
    return {};
  });
  t.mock.method(api, "get", async () => ({ tts_configured: true, asr_configured: true }));

  let view;
  await act(async () => {
    view = renderBedside("personal", "/voice?session=88");
    await new Promise((r) => setTimeout(r, 30));
  });

  assert.equal(startBodies.length, 1);
  assert.equal(startBodies[0].session_id, 88);
  assert.equal(startBodies[0].resume_latest, true);
  assert.doesNotMatch(textOf(view.toJSON()), /床头语音/);

  const freshBtn = view.root.findByProps({ "data-testid": "bedside-fresh-session-btn" });
  await act(async () => {
    freshBtn.props.onClick();
    await new Promise((r) => setTimeout(r, 30));
  });
  assert.equal(startBodies.length, 2);
  assert.equal(startBodies[1].session_id, undefined);
  assert.equal(startBodies[1].resume_latest, false);

  await act(async () => view.unmount());
});

test("BedsideVoicePage clears rejected ?session=ID when bootstrap fails so turns cannot target a stale session", async (t) => {
  setupBedsideEnv(t);
  t.mock.method(api, "post", async (path) => {
    if (path === "/voice-companion/sessions") {
      throw new Error("指定的学习会话不存在或不属于当前工作区。");
    }
    return {};
  });
  t.mock.method(api, "get", async () => ({ tts_configured: true, asr_configured: true }));

  let view;
  await act(async () => {
    view = renderBedside("personal", "/voice?session=99999");
    await new Promise((r) => setTimeout(r, 30));
  });

  const finishBtn = view.root.findByProps({ "data-testid": "bedside-finish-note-btn" });
  assert.equal(finishBtn.props.disabled, true, "Finish note button must remain disabled after rejected session bootstrap");
  await act(async () => view.unmount());
});

test("mobile /voice topbar CSS expands icon and segmented tap targets to 44px without border-inline bleed", async () => {
  const { readFileSync } = await import("node:fs");
  const { resolve } = await import("node:path");

  const css = readFileSync(resolve("src/interview/voice/bedsideVoice.css"), "utf8");
  const mobileIdx = css.indexOf("@media (max-width: 640px)");
  assert.ok(mobileIdx !== -1, "bedsideVoice.css must define @media (max-width: 640px)");
  const mobileCss = css.slice(mobileIdx);

  const ruleBody = (pattern) => {
    const re = pattern instanceof RegExp ? pattern : new RegExp(`${pattern.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*\\{([^}]*)\\}`);
    const m = mobileCss.match(re);
    assert.ok(m, `Missing mobile rule for ${pattern}`);
    return m[1];
  };

  const topBtn = ruleBody(".bv-top-btn");
  assert.match(topBtn, /box-sizing:\s*border-box;/);
  assert.match(topBtn, /width:\s*44px;/);
  assert.match(topBtn, /height:\s*44px;/);
  assert.match(topBtn, /min-width:\s*44px;/);
  assert.match(topBtn, /min-height:\s*44px;/);
  assert.match(topBtn, /border:\s*4px solid transparent;/);
  assert.match(topBtn, /background-clip:\s*padding-box;/);
  assert.match(topBtn, /box-shadow:\s*inset 0 0 0 1px var\(--vd-border-control\);/);

  const topBtnActive = ruleBody(/\.bv-top-btn:hover:not\(:disabled\),\s*\.bv-top-btn\.is-active\s*\{([^}]*)\}/);
  assert.match(topBtnActive, /border-color:\s*transparent;/);
  assert.match(topBtnActive, /background-clip:\s*padding-box;/);
  assert.match(topBtnActive, /box-shadow:\s*inset 0 0 0 1px var\(--vd-text-primary\);/);

  const segTrack = ruleBody(".bv-mode-segment");
  assert.match(segTrack, /border:\s*0;/);
  assert.match(segTrack, /background:\s*transparent;/);

  const segTrackPaint = ruleBody(".bv-mode-segment::before");
  assert.match(segTrackPaint, /pointer-events:\s*none;/);
  assert.match(segTrackPaint, /box-shadow:\s*inset 0 0 0 1px var\(--vd-border-hairline\);/);

  const segBtn = ruleBody(".bv-mode-seg-btn");
  assert.match(segBtn, /box-sizing:\s*border-box;/);
  assert.match(segBtn, /height:\s*44px;/);
  assert.match(segBtn, /min-height:\s*44px;/);
  assert.match(segBtn, /border:\s*0 solid transparent;/);
  assert.match(segBtn, /border-block-width:\s*var\(--bv-seg-trim\);/);
  assert.match(segBtn, /background-clip:\s*padding-box;/);

  const segBtnActive = ruleBody(".bv-mode-seg-btn.is-active");
  assert.match(segBtnActive, /border-color:\s*transparent;/);
  assert.match(segBtnActive, /background-clip:\s*padding-box;/);
  assert.match(segBtnActive, /box-shadow:\s*inset 0 0 0 1px var\(--vd-border-hairline\);/);
});

test("bedsideVoice.css balances degraded empty-state copy and footnote to avoid orphan trailing chars", async () => {
  const { readFile } = await import("node:fs/promises");
  const css = await readFile(new URL("../src/interview/voice/bedsideVoice.css", import.meta.url), "utf8");
  const degradedCopy = css.match(/\.bv-degraded-copy,\s*\.bv-demo-stage p\s*\{([^}]*)\}/);
  assert.ok(degradedCopy, "Missing .bv-degraded-copy rule");
  assert.match(degradedCopy[1], /text-wrap:\s*(balance|pretty);/);

  const degradedFootnote = css.match(/\.bv-degraded-footnote\s*\{([^}]*)\}/);
  assert.ok(degradedFootnote, "Missing .bv-degraded-footnote rule");
  assert.match(degradedFootnote[1], /text-wrap:\s*(balance|pretty);/);

  const clause = css.match(/\.bv-copy-clause\s*\{([^}]*)\}/);
  assert.ok(clause, "Missing .bv-copy-clause rule");
  assert.match(clause[1], /display:\s*inline-block;/);
  assert.match(clause[1], /max-width:\s*100%;/);

  const mobileIdx = css.indexOf("@media (max-width: 640px)");
  const mobileCss = css.slice(mobileIdx);
  const mobileStage = mobileCss.match(/\.bv-degraded-stage\s*\{([^}]*)\}/);
  assert.ok(mobileStage, "Missing mobile .bv-degraded-stage padding rule");
  assert.match(mobileStage[1], /padding:\s*16px 4px;/);
});

test("BedsideVoicePage groups degraded ASR copy and TTS footnote into cohesive Chinese clauses", async (t) => {
  setupBedsideEnv(t);
  t.mock.method(api, "post", async (path) => {
    if (path === "/voice-companion/sessions") {
      return {
        ok: true,
        session_id: 141,
        resumed: false,
        title: "语音伴学",
        status: "active",
        channel: "voice_companion",
        grounding: { project_names: [], project_cards_count: 0, active_jd_title: null },
        audio: { asr_configured: false, tts_configured: false, asr_provider: "", asr_model: "", tts_provider: "", tts_model: "" },
      };
    }
    return {};
  });
  t.mock.method(api, "get", async () => ({ tts_configured: false, asr_configured: false }));

  let view;
  await act(async () => {
    view = renderBedside("personal");
    await new Promise((r) => setTimeout(r, 30));
  });

  const copyClauses = view.root
    .findByProps({ className: "bv-degraded-copy" })
    .findAllByProps({ className: "bv-copy-clause" })
    .map(textOf);
  assert.deepEqual(copyClauses, [
    "未检测到硅基流动或兼容语音转写 Key。",
    "配置后即可开启免按住连续对话，",
    "或先直接打字发一句。",
  ]);

  const footnoteClauses = view.root
    .findByProps({ className: "bv-degraded-footnote" })
    .findAllByProps({ className: "bv-copy-clause" })
    .map(textOf);
  assert.deepEqual(footnoteClauses, [
    "若仅缺云端音色，",
    "将自动切至本机朗读，",
    "不中断对话。",
  ]);

  await act(async () => view.unmount());
});
