import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api } from "../src/api/client.ts";
import { setLocale } from "../src/i18n.ts";
import { TwinProfile } from "../src/interview/settings/TwinProfile.tsx";
import { DebriefPanel } from "../src/interview/chat/DebriefPanel.tsx";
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

test("DebriefPanel shows compliance disclaimer, imports transcript directly without NDA modal, swaps speakers, audits 3 colors, records feedback, and renders PolicyDecisionCard", async (t) => {
  setupBrowserEnv(t);
  setLocale("zh-CN");
  const apiCalls = [];

  t.mock.method(api, "post", async (path, body) => {
    apiCalls.push({ path, body });
    if (path === "/debrief/import") {
      return {
        ok: true,
        debrief_id: 701,
        entry_type: "transcript",
        turns: [
          { turn_index: 0, speaker: "interviewer", text: "请介绍某客户企业A的项目" },
          { turn_index: 1, speaker: "candidate", text: "我们优化了检索" },
        ],
        qa_items: [
          { id: "qa-1", question: "请介绍某客户企业A的项目", answer: "我们优化了检索", followups: [] },
        ],
      };
    }
    if (path === "/debrief/701/swap-speakers") {
      return {
        ok: true,
        debrief_id: 701,
        turns: [
          { turn_index: 0, speaker: "candidate", text: "请介绍某客户企业A的项目" },
          { turn_index: 1, speaker: "interviewer", text: "我们优化了检索" },
        ],
        qa_items: [
          { id: "qa-1", question: "我们优化了检索", answer: "请介绍某客户企业A的项目", followups: [] },
        ],
      };
    }
    if (path === "/debrief/701/audit") {
      return {
        ok: true,
        debrief_id: 701,
        audit_items: [
          {
            id: "qa-1",
            color: "yellow",
            status: "missed_flex",
            question: "请介绍项目",
            answer: "我们优化了检索",
            reason: "未提及实测召回率 91%",
            evidence_links: [{ kind: "project_card", id: 1, ref: "project_card:rag-v2", title: "rag-v2", excerpt: "Recall@5 91%" }],
            script_90s: "90秒嘴替：在 rag-v2 中通过 RRF 将召回提升到 91%...",
            feedback: null,
          },
        ],
      };
    }
    if (path === "/debrief/701/feedback") {
      return { ok: true, item_id: "qa-1", rating: body.rating };
    }
    if (path === "/debrief/701/commit") {
      return {
        ok: true,
        status: "pending_approval",
        invocation_id: 808,
        tool_name: "debrief_batch_commit",
        side_effect_level: "PROPOSAL_WRITE",
        idempotency_key: "debrief-701",
        risk_tier: "T2",
        title: "批量入库真题与排入 RETEST",
        summary: "保存 1 道面经真题并写入 asked_in 关联",
        diff_fields: [{ label: "面经入库", before: "0", after: "1 题 + asked_in + RETEST" }],
        revision: 1,
      };
    }
    return { ok: true };
  });

  let view;
  try {
    await act(async () => {
      view = create(
        h(MemoryRouter, null, h(DebriefPanel, { sessionId: 50 })),
      );
    });

    // 1. Compliance banner must be present
    const banner = view.root.findByProps({ "data-testid": "debrief-compliance-banner" });
    assert.match(textOf(banner), /当地法律/);
    const meta = view.root.findByProps({ className: "cp-debrief-panel__meta-row" });
    assert.equal(meta.findAllByType("label").length, 3);
    assert.deepEqual(meta.findAllByType("input").map(({ props }) => props.maxLength), [120, 120, 80]);
    const tabs = view.root.findByProps({ className: "cp-debrief-panel__tabs" });
    assert.deepEqual(tabs.findAllByType("button").map(({ props }) => props["aria-pressed"]), [true, false]);

    // 2. Paste transcript and import directly with zero NDA modal gate
    const textarea = view.root.findByProps({ "data-testid": "debrief-transcript-input" });
    assert.ok(textarea.props["aria-label"]);
    assert.equal(textarea.props.maxLength, 60000);
    await act(async () => {
      textarea.props.onChange({
        target: { value: "面试官：请介绍某客户企业A的项目\n我：我们优化了检索" },
      });
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "debrief-import-transcript-btn" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "privacy-redaction-modal" }).length, 0);

    const importCall = apiCalls.find((c) => c.path === "/debrief/import");
    assert.ok(importCall);
    assert.ok(importCall.body.transcript.includes("某客户企业A"));

    // 3. Swap speakers
    await act(async () => {
      view.root.findByProps({ "data-testid": "debrief-swap-speakers-btn" }).props.onClick();
      await new Promise((r) => setTimeout(r, 15));
    });
    assert.ok(apiCalls.some((c) => c.path === "/debrief/701/swap-speakers"));

    // 4. Run 3-color audit -> Missed Flex + evidence link + "准/不准" feedback
    await act(async () => {
      view.root.findByProps({ "data-testid": "debrief-run-audit-btn" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    const auditCard = view.root.findByProps({ "data-testid": "debrief-audit-item-qa-1" });
    assert.match(textOf(auditCard), /91%/);
    assert.ok(auditCard.findByProps({ type: "checkbox" }).props["aria-label"].includes("请介绍项目"));
    assert.doesNotMatch(textOf(auditCard), /missed_flex|Missed Flex/);

    await act(async () => {
      view.root.findByProps({ "data-testid": "debrief-feedback-accurate-qa-1" }).props.onClick();
      await new Promise((r) => setTimeout(r, 15));
    });
    assert.ok(apiCalls.some((c) => c.path === "/debrief/701/feedback" && c.body.rating === "accurate"));
    assert.equal(view.root.findByProps({ "data-testid": "debrief-feedback-accurate-qa-1" }).props["aria-pressed"], true);

    // 5. Commit -> renders PolicyDecisionCard
    await act(async () => {
      view.root.findByProps({ "data-testid": "debrief-commit-btn" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.ok(apiCalls.some((c) => c.path === "/debrief/701/commit"));
    assert.ok(view.root.findByProps({ "data-testid": "debrief-policy-card" }));
    const pick = view.root.findByProps({ type: "checkbox" });
    await act(async () => pick.props.onChange({ target: { checked: false } }));
    assert.equal(view.root.findAllByProps({ "data-testid": "debrief-policy-card" }).length, 0);
    assert.equal(view.root.findByProps({ "data-testid": "debrief-commit-btn" }).props.disabled, true);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});


test("DebriefPanel retains keyless source answers without colors, scripts or commit permission", async (t) => {
  setupBrowserEnv(t);
  setLocale("zh-CN");
  t.mock.method(api, "post", async (path) => path === "/debrief/import"
    ? { ok: true, debrief_id: 900, turns: [{ turn_index: 0, speaker: "candidate", text: "我不知道" }] }
    : { generation_mode: "degraded_no_llm", degraded: true, degraded_reason: "NO_ACTIVE_LLM_CREDENTIALS",
        audit_items: [{ id: "q1", color: null, status: "unassessed", question: "如何实现", answer: "我不知道", reason: "尚未完成模型审计", evidence_links: [], script_90s: "" }] });
  let view;
  try {
    await act(async () => { view = create(h(MemoryRouter, null, h(DebriefPanel))); });
    await act(async () => view.root.findByProps({ "data-testid": "debrief-transcript-input" }).props.onChange({ target: { value: "我：我不知道" } }));
    await act(async () => {
      view.root.findByProps({ "data-testid": "debrief-import-transcript-btn" }).props.onClick();
      await new Promise((r) => setTimeout(r, 15));
    });
    await act(async () => view.root.findByProps({ "data-testid": "debrief-run-audit-btn" }).props.onClick());
    assert.match(textOf(view.toJSON()), /尚未审计/);
    assert.doesNotMatch(textOf(view.toJSON()), /扎实掌握|卡壳 \/ 风险点|unassessed|degraded_no_llm|90秒/);
    assert.equal(view.root.findByProps({ "data-testid": "debrief-commit-btn" }).props.disabled, true);
    assert.equal(view.root.findAllByProps({ "data-testid": "debrief-feedback-accurate-q1" }).length, 0);
  } finally { if (view) await act(async () => view.unmount()); }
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
    await act(async () => view.root.findByProps({ "data-testid": "twin-remote-deep-research-btn" }).props.onClick());
    assert.match(textOf(view.toJSON()), /此页面暂不支持源码同步/);
    assert.equal(api.post.mock.calls.length, 0);
  } finally { if (view) await act(async () => view.unmount()); }
});
