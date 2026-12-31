import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api } from "../src/api/client.ts";
import { setLocale } from "../src/i18n.ts";
import { TwinProfile } from "../src/interview/settings/TwinProfile.tsx";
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

function setupBrowserEnv(t) {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
    Audio: globalThis.Audio,
    AudioContext: globalThis.AudioContext,
    SpeechSynthesisUtterance: globalThis.SpeechSynthesisUtterance,
    fetch: globalThis.fetch,
  };
  const ls = createMemoryStorage();
  const ss = createMemoryStorage();
  const win = Object.assign(new EventTarget(), {
    localStorage: ls,
    sessionStorage: ss,
    innerWidth: 390,
    innerHeight: 844,
    location: { origin: "http://localhost:5173", pathname: "/chat", search: "", assign() {} },
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    speechSynthesis: { speak(u) { setTimeout(() => u.onend?.(), 2); }, cancel() {} },
    AudioContext: class {
      state = "suspended";
      async resume() { this.state = "running"; }
      createBuffer() { return {}; }
      createBufferSource() { return { buffer: null, connect() {}, start() {} }; }
    },
    Audio: class {
      paused = true;
      async play() { this.paused = false; setTimeout(() => this.onended?.(), 5); }
      pause() { this.paused = true; }
    },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  });
  globalThis.window = win;
  globalThis.document = {
    documentElement: { dataset: {}, style: {}, lang: "zh-CN" },
    body: { style: {}, dataset: {} },
    visibilityState: "visible",
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
  };
  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.Audio = win.Audio;
  globalThis.AudioContext = win.AudioContext;
  globalThis.SpeechSynthesisUtterance = class { constructor(txt) { this.text = txt; } };
  globalThis.fetch = async () => new Response(new Uint8Array([0xff, 0xfb]), { status: 200, headers: { "content-type": "audio/mpeg" } });

  t.after(() => {
    for (const [k, v] of Object.entries(prev)) {
      if (v === undefined) delete globalThis[k];
      else globalThis[k] = v;
    }
  });
}

test("VoiceCallPod managed voice_mock flow handles start, extend +10m, stuck, finish -> transcript confirm -> unscored practice report and unknown costs", async (t) => {
  setupBrowserEnv(t);
  setLocale("zh-CN");
  const base = { session_id: 301, status: "active",
    state: { version: 0, hint: "", duration_minutes: 30, base_duration_minutes: 30, elapsed_seconds: 0, current_question_index: 0, question_count: 3 } };
  t.mock.method(api, "get", async () => ({ ok: true, session_id: null }));
  const apiCalls = [];

  t.mock.method(api, "post", async (path, body) => {
    apiCalls.push({ path, body });
    if (path === "/voice-mock/start") {
      return {
        ok: true,
        ...base,
        exam_id: 401,
        duration_minutes: 30,
        interviewer_text: "请先拆解华东单店净利润下降 22% 的原因。",
        exhibit: {
          type: "table",
          title: "Exhibit 1：单店盈亏表",
          columns: ["指标", "本期"],
          rows: [["单店净利", "31,200 元"]],
        },
      };
    }
    if (path === "/voice-mock/301/extend") {
      return { ok: true, ...base, state: { ...base.state, duration_minutes: 40 } };
    }
    if (path === "/voice-mock/301/stuck") {
      return { ok: true, ...base, assisted: true, hint: "先看堂食与外卖的实收客单价与佣金差异。" };
    }
    if (path === "/voice-mock/301/finish") {
      return {
        ok: true,
        ...base, status: "SUBMITTED",
        calibration_questions: [
          {
            order_no: 1,
            title: "标尺 Case 1",
            raw_transcript: "外卖占比提升拉低了毛利",
            transcript: "外卖占比提升拉低了毛利率",
            corrections: [{ raw: "毛利", replaced: "毛利率", hotword: "毛利率" }],
            assisted: true,
          },
        ],
      };
    }
    if (path === "/voice-mock/301/confirm-transcript") {
      return {
        ok: true,
        ...base, status: "COMPLETED",
        battle_report: {
          exam_id: 401,
          session_id: 301,
          assessment_mode: "PRACTICE",
          score: null,
          jd_match: { score_pct: null, summary: "本场为语音练习，未做独立测评或岗位匹配评估。" },
          calibration_results: [{ order_no: 1, title: "练习题 1", assisted: true, score: null, max_points: null }],
          scripts_90s: [],
          cost_summary: { total_cost_cny: null, llm_cost_cny: null, asr_cost_cny: null, tts_cost_cny: null },
          retest_batch_proposal: null,
        },
      };
    }
    return { ok: true };
  });

  let view;
  try {
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(VoiceCallPod, {
            pressure: "realistic",
          }),
        ),
      );
    });

    await act(async () => {
      view.root.findByProps({ "data-testid": "voice-pod-start-btn" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.ok(apiCalls.some((c) => c.path === "/voice-mock/start"));
    assert.ok(view.root.findByProps({ "data-testid": "voice-pod-exhibit-card" }));

    // Extend +10 min
    await act(async () => {
      view.root.findByProps({ "data-testid": "voice-pod-extend-btn" }).props.onClick();
      await new Promise((r) => setTimeout(r, 15));
    });
    assert.ok(apiCalls.some((c) => c.path === "/voice-mock/301/extend"));

    // Stuck
    await act(async () => {
      view.root.findByProps({ "data-testid": "voice-pod-stuck-btn" }).props.onClick();
      await new Promise((r) => setTimeout(r, 15));
    });
    assert.ok(apiCalls.some((c) => c.path === "/voice-mock/301/stuck"));

    // Finish -> Confirm Transcript UI -> Submit -> unscored practice summary
    await act(async () => {
      view.root.findByProps({ "data-testid": "voice-pod-finish-btn" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    const confirmPanel = view.root.findByProps({ "data-testid": "voice-pod-confirm-panel" });
    assert.match(textOf(confirmPanel), /核对.*作答/);
    assert.match(textOf(confirmPanel), /成功后会同步到伴学记忆和训练计划/);
    assert.doesNotMatch(textOf(confirmPanel), /深度战报|将结合你的项目|同步至你的 Agent/);
    const submit = view.root.findByProps({ "data-testid": "voice-pod-confirm-submit-btn" });
    assert.match(submit.parent.props.className, /\bvp-actions\b/);
    assert.match(textOf(submit), /确认.*报告/);

    await act(async () => {
      view.root.findByProps({ "data-testid": "voice-pod-confirm-submit-btn" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.ok(apiCalls.some((c) => c.path === "/voice-mock/301/confirm-transcript"));
    const reportEl = view.root.findByProps({ "data-testid": "voice-pod-battle-report" });
    assert.match(textOf(reportEl), /未做独立测评/);
    assert.doesNotMatch(textOf(reportEl), /双评委|权威|岗位匹配度|¥0|费用未知|嘴替/);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

test("Twin source sync explains unsupported capability without a device RPC", async (t) => {
  setupBrowserEnv(t);
  t.mock.method(api, "post", async () => { throw new Error("must not call device RPC"); });
  let view;
  try {
    await act(async () => { view = create(h(MemoryRouter, null, h(TwinProfile, {
      initialProfile: { blocks: { target_focus: [], project_chips: [], combat_power: [], pinned_habits: [] } },
      initialTab: "projects",
      language: "zh-CN",
    }))); });
    await act(async () => view.root.findByProps({ "data-testid": "twin-direct-upload-btn" }).props.onClick());
    assert.ok(view.root.findByProps({ "data-testid": "twin-intake-drawer" }));
    assert.equal(api.post.mock.calls.length, 0);
  } finally { if (view) await act(async () => view.unmount()); }
});
