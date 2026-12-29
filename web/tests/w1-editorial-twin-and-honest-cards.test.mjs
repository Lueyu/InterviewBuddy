import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api } from "../src/api/client.ts";
import { packsApi } from "../src/api/packs.ts";
import { setLocale } from "../src/i18n.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import ChatWorkspace from "../src/interview/chat/ChatWorkspace.tsx";
import { CoachRetakeCard } from "../src/interview/chat/CoachRetakeCard.tsx";
import { TwinMemoryTab } from "../src/interview/settings/TwinMemoryTab.tsx";
import { TwinProfile } from "../src/interview/settings/TwinProfile.tsx";
import { TeachingBlockBody } from "../src/interview/teaching/TeachingRenderers.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function setupDom(t, pathname = "/twin", search = "") {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
  };
  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };
  const win = Object.assign(new EventTarget(), {
    localStorage: storage,
    sessionStorage: storage,
    innerWidth: 1440,
    innerHeight: 900,
    location: { origin: "http://localhost:5173", pathname, search, assign() {} },
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: () => ({ matches: false, media: "", addEventListener() {}, removeEventListener() {} }),
    requestAnimationFrame: (fn) => setTimeout(fn, 0),
    setTimeout,
    clearTimeout,
  });
  const doc = {
    documentElement: { dataset: {}, style: {}, lang: "zh-CN" },
    body: { style: {}, dataset: {} },
    title: "",
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
    getElementById: () => null,
  };
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: storage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: storage, configurable: true, writable: true });
  setLocale("zh-CN");
  t.after(() => {
    for (const [k, v] of Object.entries(prev)) {
      if (v === undefined) delete globalThis[k];
      else globalThis[k] = v;
    }
  });
}

async function flush() {
  for (let i = 0; i < 6; i++) {
    await Promise.resolve();
    await new Promise((r) => setTimeout(r, 0));
  }
}

test("IB-01/05/06/07: CoachRetakeCard zero fake success, idempotent retry key, assisted practice label, and grounded code provenance", async (t) => {
  setupDom(t, "/chat");
  const scheduleCalls = [];
  const retakeCalls = [];
  let failSchedule = true;
  let failRetake = true;

  t.mock.method(api, "post", async (path, body) => {
    if (path === "/learning/retests/schedule") {
      scheduleCalls.push(body);
      if (failSchedule) throw new Error("服务暂不可用");
      return {
        ok: true,
        task_id: 418,
        task_ids: [418, 419, 420],
        scheduled_dates: ["2026-12-15", "2026-12-17", "2026-12-21"],
        question_added: false,
        deduplicated: false,
      };
    }
    if (path === "/twin/retake") {
      retakeCalls.push(body);
      if (failRetake) throw new Error("网络抖动");
      return { assistance: "ASSISTED", skill_state_mutated: false };
    }
    return {};
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/chat"] },
        h(CoachRetakeCard, {
          sessionId: 88,
          language: "zh-CN",
          block: {
            id: "r-honest",
            type: "coach_retake_card",
            title: "为什么不能在持锁事务里等待 LLM？",
            content_points: ["短事务按幂等键受理并释放行锁"],
            script_90s: "先写幂等受理记录再提交释放行锁，随后做慢外调。",
            evidence_anchors: [
              "server/app/api/v1/study_chat.py:784",
              "Memory:12",
              "用户口述笔记",
            ],
          },
        }),
      ),
    );
    await flush();
  });

  // IB-06: Only real verified code path gets [代码实证]; non-code/unverified anchors never get [代码实证]
  const codeBadge0 = view.root.findByProps({ "data-testid": "coach-retake-code-badge-0" });
  assert.match(collectText(codeBadge0), /\[代码实证\]/);
  assert.match(collectText(codeBadge0), /study_chat\.py:784/);
  const note1 = view.root.findByProps({ "data-testid": "coach-retake-anchor-note-1" });
  assert.doesNotMatch(collectText(note1), /代码实证/);
  const note2 = view.root.findByProps({ "data-testid": "coach-retake-anchor-note-2" });
  assert.doesNotMatch(collectText(note2), /代码实证/);

  // IB-05: Assisted practice label is always explicit (even when covered mode toggled)
  const assistedNote = view.root.findByProps({ "data-testid": "coach-retake-assisted-notice" });
  assert.match(collectText(assistedNote), /含示范参考 · 记为辅助练习（不升级独立掌握）/);
  await act(async () => {
    view.root.findByProps({ "data-testid": "coach-retake-cover-toggle-btn" }).props.onClick();
  });
  assert.match(collectText(view.root.findByProps({ "data-testid": "coach-retake-assisted-notice" })), /辅助练习/);
  assert.equal(view.root.findByProps({ "data-testid": "coach-retake-cover-toggle-btn" }).props["aria-pressed"], true);
  assert.equal(view.root.findByProps({ className: "ib-v5-script-box" }).props["aria-hidden"], true);
  assert.equal(view.root.findAllByProps({ "data-testid": "coach-retake-tts-btn" }).length, 0);

  // IB-01: Schedule failure MUST show inline error, NEVER green receipt
  await act(async () => {
    await view.root.findByProps({ "data-testid": "coach-retake-enqueue-retest-btn" }).props.onClick();
    await flush();
  });
  assert.equal(view.root.findAllByProps({ "data-testid": "coach-retake-schedule-receipt" }).length, 0);
  const errBox = view.root.findByProps({ "data-testid": "coach-retake-schedule-error" });
  assert.match(collectText(errBox), /排期保存失败（服务暂不可用），原稿已保留/);
  assert.ok(scheduleCalls[0].client_submission_key, "must send client_submission_key");

  // Retry reuses the EXACT same client_submission_key and shows honest receipt on success
  failSchedule = false;
  await act(async () => {
    await view.root.findByProps({ "data-testid": "coach-retake-schedule-retry-btn" }).props.onClick();
    await flush();
  });
  assert.equal(scheduleCalls.length, 2);
  assert.equal(scheduleCalls[1].client_submission_key, scheduleCalls[0].client_submission_key);
  const receipt = view.root.findByProps({ "data-testid": "coach-retake-schedule-receipt" });
  assert.equal(receipt.props["data-task-id"], 418);
  assert.match(collectText(receipt), /已创建学习任务/);
  assert.doesNotMatch(collectText(receipt), /#418|幂等/);
  assert.match(collectText(receipt), /12-15 \/ 12-17 \/ 12-21/);
  assert.match(collectText(receipt), /本次仅建复测任务，未自动写入私题库/);
  assert.equal(view.root.findByProps({ "data-testid": "coach-retake-twin-link" }).props.to, "/twin");

  // IB-07: Retake failure preserves draft & retries with exact same client_submission_key
  const textarea = view.root.findByProps({ "data-testid": "coach-retake-input" });
  assert.ok(textarea.props["aria-label"], "retake keeps its accessible name after typing");
  await act(async () => {
    textarea.props.onChange({ target: { value: "我先开短事务写幂等键再释放行锁" } });
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "coach-retake-submit-btn" }).props.onClick();
    await flush();
  });
  assert.equal(view.root.findByProps({ "data-testid": "coach-retake-input" }).props.value, "我先开短事务写幂等键再释放行锁");
  assert.match(collectText(view.root.findByProps({ "data-testid": "coach-retake-submit-error" })), /原稿已保留/);

  failRetake = false;
  await act(async () => {
    await view.root.findByProps({ "data-testid": "coach-retake-submit-retry-btn" }).props.onClick();
    await flush();
  });
  assert.equal(retakeCalls.length, 2);
  assert.equal(retakeCalls[1].client_submission_key, retakeCalls[0].client_submission_key);
  assert.equal(view.root.findByProps({ "data-testid": "coach-retake-input" }).props.value, "");

  // Subsequent intentional retake generates a fresh key
  await act(async () => {
    view.root.findByProps({ "data-testid": "coach-retake-input" }).props.onChange({ target: { value: "第二轮复述" } });
  });
  assert.doesNotMatch(collectText(assistedNote), /已记为/);
  await act(async () => {
    await view.root.findByProps({ "data-testid": "coach-retake-submit-btn" }).props.onClick();
    await flush();
  });
  assert.equal(retakeCalls.length, 3);
  assert.notEqual(retakeCalls[2].client_submission_key, retakeCalls[1].client_submission_key);

  await act(async () => view.unmount());
});

test("a lost retake response only reuses the submission key for the same answer", async (t) => {
  setupDom(t, "/chat");
  const attempts = [];
  let release;
  const wait = new Promise((resolve) => { release = resolve; });
  let view;
  await act(async () => {
    view = create(h(CoachRetakeCard, {
      block: { type: "coach_retake_card", content_points: ["先说结论"], evidence_anchors: ["用户自述"], script_90s: "技术取舍" },
      onSubmitRetake: async (payload) => {
        attempts.push(payload);
        await wait;
        if (attempts.length < 3) throw new Error("连接中断");
      },
    }));
  });
  const control = (key) => view.root.findByProps({ "data-testid": "coach-retake-" + key });
  const change = (value) => act(async () => control("input").props.onChange({ target: { value } }));
  const submit = () => control("submit-btn").props.onClick();
  await change("第一版");
  await act(async () => { submit(); });
  assert.equal(control("input").props.readOnly, true);
  await act(async () => { release(); });
  assert.equal(control("input").props.readOnly, false);
  await act(async () => control("cover-toggle-btn").props.onClick());
  assert.equal(control("cover-toggle-btn").props["aria-pressed"], true);
  await change(" 第一版 ");
  await act(async () => { submit(); });
  assert.deepEqual(attempts[1], attempts[0], "toggling the reference must not create another submission");
  await change("修订版");
  await act(async () => { submit(); });
  assert.equal(attempts.length, 3);
  assert.equal(attempts[0].client_submission_key, attempts[1].client_submission_key);
  assert.notEqual(attempts[1].client_submission_key, attempts[2].client_submission_key);
  assert.equal(attempts[0].covered_mode, false);
  assert.equal(attempts[2].covered_mode, true);
  assert.equal(attempts[2].user_answer, "修订版");
  await act(async () => view.unmount());
});

test("IB-01 & IB-06: TeachingRenderers InterviewPlaybook honest schedule receipt & CodeBlock grounded badge", async (t) => {
  setupDom(t, "/chat");
  const scheduleCalls = [];
  let shouldFail = true;

  t.mock.method(api, "post", async (path, body) => {
    if (path === "/learning/retests/schedule") {
      scheduleCalls.push(body);
      if (shouldFail) throw new Error("数据库连接超时");
      return {
        ok: true,
        task_id: 509,
        task_ids: [509, 510, 511],
        scheduled_dates: ["2026-12-16", "2026-12-18", "2026-12-22"],
        question_added: false,
      };
    }
    return {};
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/chat"] },
        h("div", null, [
          h(TeachingBlockBody, {
            key: "pb",
            sources: [],
            block: {
              id: "pb-1",
              type: "interview_playbook",
              title: "Memory 冲突消解",
              summary: "",
              opening_pitch: "先区分权威事实与历史草稿，再按槽位覆盖。",
              answer_layers: [{ tag: "核心结论", content: "显式版本控制" }],
              red_flags: ["不要把聊天口头禅静默覆写核心事实"],
            },
          }),
          h(TeachingBlockBody, {
            key: "code-unverified",
            sources: [],
            block: {
              id: "cb-1",
              type: "code",
              title: "RAG / Rerank 教学示例",
              summary: "",
              language: "python",
              mode: "annotated",
              lines: [{ no: 1, code: "score = rrf(a, b)" }],
            },
          }),
        ]),
      ),
    );
    await flush();
  });

  // Title with "/" is NOT a verified code path -> must NOT render [代码实证]
  assert.doesNotMatch(collectText(view.toJSON()), /\[代码实证\]/);

  // Fail first -> ZERO receipt, explicit error
  await act(async () => {
    await view.root.findByProps({ "data-testid": "playbook-enqueue-retest-btn" }).props.onClick();
    await flush();
  });
  assert.equal(view.root.findAllByProps({ "data-testid": "playbook-schedule-receipt" }).length, 0);
  assert.match(collectText(view.root.findByProps({ "data-testid": "playbook-schedule-error" })), /排期保存失败（数据库连接超时）/);

  // Retry succeeds with exact same key
  shouldFail = false;
  await act(async () => {
    await view.root.findByProps({ "data-testid": "playbook-schedule-retry-btn" }).props.onClick();
    await flush();
  });
  assert.equal(scheduleCalls.length, 2);
  assert.equal(scheduleCalls[1].client_submission_key, scheduleCalls[0].client_submission_key);
  const receipt = view.root.findByProps({ "data-testid": "playbook-schedule-receipt" });
  assert.equal(receipt.props["data-task-id"], 509);
  assert.match(collectText(receipt), /已创建学习任务/);
  assert.doesNotMatch(collectText(receipt), /#509|幂等/);
  assert.match(collectText(receipt), /本次仅建复测任务，未自动写入私题库/);

  await act(async () => view.unmount());
});

test("Task 3 Pack-Configurable TwinProfile: renders ai-engineering AND management-consulting dynamically, launches bound retest, and wires Memory Hygiene Tab", async (t) => {
  setupDom(t, "/twin");

  // 1. Verify Management Consulting Pack renders consulting title & 4 domains (ZERO hardcoded AI Agent / 六大能力域)
  const consultingProfile = {
    pack_id: "management-consulting",
    pack_meta: {
      pack_id: "management-consulting",
      name_zh: "管理咨询与战略分析",
      name_en: "Management Consulting",
      domain_count: 4,
    },
    competency_domains: [
      { key: "market_sizing", name_zh: "市场测算与逻辑拆解", name_en: "Market Sizing", status: "verified", calibrated: true, independent_count: 3, score_estimate: 4.2, target_level: 3.5, weight_pct: 25, dimensions: ["自顶向下拆解", "边界合理性"] },
      { key: "profitability", name_zh: "盈利能力诊断", name_en: "Profitability", status: "verified", calibrated: false, independent_count: 1, score_estimate: 3.8, target_level: 3.5, weight_pct: 25, dimensions: ["收入结构", "成本驱动"] },
      { key: "pricing", name_zh: "定价与商业模式", name_en: "Pricing Strategy", status: "weak", calibrated: false, independent_count: 2, score_estimate: 2.3, target_level: 3.5, weight_pct: 25, recent_misses: ["弹性系数推导(WRONG)"], dimensions: ["价值定价"] },
      { key: "exec_comm", name_zh: "高管沟通与金字塔表达", name_en: "Executive Synthesis", status: "unknown", calibrated: false, independent_count: 0, score_estimate: null, target_level: 3.5, weight_pct: 25, dimensions: ["结论先行"] },
    ],
    due_retests: [],
    blocks: { target_focus: ["管理咨询 Senior Associate"], project_chips: [], combat_power: [], pinned_habits: [] },
    facts: [],
    habits: [],
  };

  let mcView;
  await act(async () => {
    mcView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/twin"] },
        h(TwinProfile, { initialProfile: consultingProfile, language: "zh-CN" }),
      ),
    );
    await flush();
  });
  const mcText = collectText(mcView.toJSON());
  assert.match(mcText, /管理咨询与战略分析 备战档案/);
  assert.match(mcText, /4 个能力域/);
  assert.match(mcText, /市场测算与逻辑拆解/);
  assert.match(mcText, /盈利能力诊断/);
  assert.doesNotMatch(mcText, /AI Agent|六大能力域|PrivacyRedactionModal|AI_AUTO/);

  // Uncalibrated domain with status="verified" MUST be rendered as "近期估计", NEVER "已验证"
  assert.match(collectText(mcView.root.findByProps({ "data-testid": "twin-domain-status-market_sizing" })), /已验证/);
  assert.match(collectText(mcView.root.findByProps({ "data-testid": "twin-domain-status-profitability" })), /近期估计/);
  assert.doesNotMatch(collectText(mcView.root.findByProps({ "data-testid": "twin-domain-status-profitability" })), /已验证/);

  // Progressive disclosure expands sub-dimensions & recent misses
  await act(async () => {
    mcView.root.findByProps({ "data-testid": "twin-domain-toggle-pricing" }).props.onClick();
  });
  const pricingDetails = mcView.root.findByProps({ "data-testid": "twin-domain-details-pricing" });
  assert.match(collectText(pricingDetails), /价值定价/);
  assert.match(collectText(pricingDetails), /弹性系数推导/);
  await act(async () => mcView.unmount());

  // 2. Verify AI-Engineering Pack + Due Retest Launch + Memory Hygiene Tab API wiring
  const apiPosts = [];
  const apiPatches = [];
  const apiDeletes = [];
  let retestShould409 = true;

  const aiProfile = {
    pack_id: "ai-engineering",
    pack_meta: { pack_id: "ai-engineering", name_zh: "AI Agent", name_en: "AI Engineering", domain_count: 6 },
    competency_domains: [
      { key: "rag_retrieval", name_zh: "RAG 与知识检索架构", name_en: "RAG", status: "estimated", calibrated: false, independent_count: 2, score_estimate: 3.6, target_level: 3.5, dimensions: ["混合检索"] },
      { key: "agent_orchestration", name_zh: "Agent Harness 与工具编排", name_en: "Harness", status: "weak", calibrated: false, independent_count: 2, score_estimate: 2.5, target_level: 3.5, recent_misses: ["超时边界(WRONG)"], dimensions: ["超时策略"] },
      { key: "memory_long_context", name_zh: "Memory 与长上下文治理", name_en: "Memory", status: "weak", calibrated: false, independent_count: 1, score_estimate: 2.4, target_level: 3.5, dimensions: ["冲突消解"] },
      { key: "eval_observability", name_zh: "评估体系与线上可观测", name_en: "Eval", status: "verified", calibrated: true, independent_count: 3, score_estimate: 4.1, target_level: 3.5, dimensions: ["离线基准"] },
      { key: "system_architecture", name_zh: "系统架构与高并发设计", name_en: "Architecture", status: "estimated", calibrated: false, independent_count: 1, score_estimate: 3.5, target_level: 3.5, dimensions: ["幂等性"] },
      { key: "reliability", name_zh: "生产稳定性与故障排障", name_en: "Reliability", status: "unknown", calibrated: false, independent_count: 0, score_estimate: null, target_level: 3.5, dimensions: ["故障复盘"] },
    ],
    due_retests: [
      { task_id: 418, title: "Agent Harness 超时边界与纯文字工具解耦", due_at: "2026-12-14", is_due: true, domain_key: "agent_orchestration", source_exam_id: 72 },
      { task_id: 425, title: "RAG 降级阈值复测", due_at: "2026-12-16", is_due: false, domain_key: "rag_retrieval" },
    ],
    sprint_timeline: {
      target_date: "2027-03-01",
      days_remaining: 77,
      daily_minutes: 90,
      milestones: [{ date: "2026-12-14", stage: "补薄弱域", title: "攻克 Harness", kind: "retest", status: "due" }],
    },
    blocks: { target_focus: ["上海社招冲刺"], project_chips: [], combat_power: [], pinned_habits: [] },
    facts: [],
    habits: [],
  };

  const memoryPayload = {
    items: [
      { id: 101, mtype: "CareerGoal", content: "上海 AI Agent 工程社招", status: "ACTIVE", source: "USER", is_auto_generated: false, is_legacy_noise: false },
      { id: 102, mtype: "Preference", content: "先结合源码追问架构取舍", status: "CANDIDATE", source: "DIALOG_IMPORT", created_at: "2026-12-14T00:00:00Z" },
      { id: 103, mtype: "EpisodicNote", content: "历史自动抽取碎片", status: "ACTIVE", source: "AI_AUTO", is_auto_generated: true, is_legacy_noise: true },
    ],
    active_items: [
      { id: 101, mtype: "CareerGoal", content: "上海 AI Agent 工程社招", status: "ACTIVE", source: "USER", is_auto_generated: false, is_legacy_noise: false },
    ],
    pending_candidates: [
      { id: 102, mtype: "Preference", content: "先结合源码追问架构取舍", status: "CANDIDATE", source: "DIALOG_IMPORT", created_at: "2026-12-14T00:00:00Z" },
    ],
    auto_generated_count: 14,
    legacy_noise_count: 14,
  };

  t.mock.method(api, "get", async (path) => {
    if (path === "/twin/profile") return aiProfile;
    if (path === "/memory") return memoryPayload;
    return {};
  });
  t.mock.method(api, "post", async (path, body) => {
    apiPosts.push({ path, body });
    if (path === "/learning/tasks/418/retest") {
      if (retestShould409) throw new Error("该复测尚未到期");
      return { exam_id: 901, task_id: 418, mode: "delayed", reused: false };
    }
    if (path === "/memory/cleanup-auto") {
      return {
        dry_run: Boolean(body?.dry_run),
        matched_count: 14,
        archived_count: body?.dry_run ? 0 : 14,
        archived_ids: body?.dry_run ? [] : [103],
        preview_items: [{ id: 103, mtype: "EpisodicNote", status: "ACTIVE", source: "AI_AUTO", content: "历史自动抽取碎片", reason: "自动写入记忆（未经手动确认）" }],
        remaining_active_count: 1,
      };
    }
    if (path === "/memory/102/confirm") return { id: 102, status: "ACTIVE", source: "CONFIRMED" };
    if (path === "/memory") return { item: { id: 200, mtype: body.mtype, content: body.content, status: "ACTIVE" } };
    return {};
  });
  t.mock.method(api, "patch", async (path, body) => {
    apiPatches.push({ path, body });
    return { item: { id: 101, content: body.content, status: "ACTIVE" } };
  });
  t.mock.method(api, "del", async (path) => {
    apiDeletes.push(path);
    return { id: 101, status: "DISMISSED" };
  });

  let aiView;
  await act(async () => {
    aiView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/twin"] },
        h(
          Routes,
          null,
          h(Route, { path: "/twin", element: h(TwinProfile, { language: "zh-CN" }) }),
          h(Route, { path: "/exam/:id", element: h("div", { "data-testid": "retest-exam-dest" }, "EXAM_901") }),
        ),
      ),
    );
    await flush();
  });

  const overviewText = collectText(aiView.toJSON());
  assert.match(overviewText, /AI Agent 备战档案/);
  assert.match(overviewText, /6 个能力域/);
  assert.match(overviewText, /Agent Harness 超时边界与纯文字工具解耦/);
  assert.doesNotMatch(overviewText, /#418|#72/);
  assert.match(overviewText, /检测到 14 条历史自动沉淀的低价值记忆，另有 1 条新偏好待你确认/);
  assert.doesNotMatch(overviewText, /AI_AUTO/);

  // Due retest 409 error shows inline alert and NEVER falls back to generic exam
  await act(async () => {
    await aiView.root.findByProps({ "data-testid": "twin-start-retest-418" }).props.onClick();
    await flush();
  });
  assert.match(collectText(aiView.root.findByProps({ "data-testid": "twin-retest-error" })), /尚未到期/);
  assert.equal(aiView.root.findAllByProps({ "data-testid": "retest-exam-dest" }).length, 0);

  // Switch to Tab 2 via bottom whisper bar
  await act(async () => {
    aiView.root.findByProps({ "data-testid": "twin-whisper-open-memory" }).props.onClick();
    await flush();
  });
  const memText = collectText(aiView.toJSON());
  assert.match(memText, /历史自动记忆体检/);
  assert.match(memText, /已关闭后台静默写入/);
  assert.doesNotMatch(memText, /AI_AUTO/);

  // Preview cleanup (dry_run: true) & run cleanup (dry_run: false)
  await act(async () => {
    await aiView.root.findByProps({ "data-testid": "memory-cleanup-preview-btn" }).props.onClick();
    await flush();
  });
  assert.ok(apiPosts.some((p) => p.path === "/memory/cleanup-auto" && p.body.dry_run === true));
  assert.doesNotMatch(collectText(aiView.root.findByProps({ "data-testid": "memory-cleanup-preview-list" })), /AI_AUTO/);

  await act(async () => {
    await aiView.root.findByProps({ "data-testid": "memory-cleanup-run-btn" }).props.onClick();
    await flush();
  });
  assert.ok(apiPosts.some((p) => p.path === "/memory/cleanup-auto" && p.body.dry_run === false));
  assert.match(collectText(aiView.root.findByProps({ "data-testid": "memory-cleanup-status" })), /已归档清理 14 条/);

  // Confirm candidate
  await act(async () => {
    await aiView.root.findByProps({ "data-testid": "memory-confirm-102" }).props.onClick();
    await flush();
  });
  assert.ok(apiPosts.some((p) => p.path === "/memory/102/confirm"));

  // Core dossier Add, Edit, Delete
  await act(async () => {
    aiView.root.findByProps({ "data-testid": "core-dossier-add-btn" }).props.onClick();
  });
  await act(async () => {
    aiView.root.findByProps({ "data-testid": "core-dossier-add-input" }).props.onChange({ target: { value: "重点攻克分布式幂等" } });
  });
  await act(async () => {
    await aiView.root.findByProps({ "data-testid": "core-dossier-add-submit" }).props.onClick();
    await flush();
  });
  assert.ok(apiPosts.some((p) => p.path === "/memory" && p.body.content === "重点攻克分布式幂等"));

  await act(async () => {
    aiView.root.findByProps({ "data-testid": "core-fact-edit-101" }).props.onClick();
  });
  assert.equal(aiView.root.findAllByProps({ "data-testid": "core-fact-edit-101" }).length, 0);
  assert.equal(aiView.root.findAllByProps({ "data-testid": "core-fact-delete-101" }).length, 0);
  assert.ok(aiView.root.findByProps({ "data-testid": "core-fact-input-101" }).props["aria-label"]);
  await act(async () => {
    aiView.root.findByProps({ "data-testid": "core-fact-input-101" }).props.onChange({ target: { value: "上海 AI Agent 社招（2027-03）" } });
  });
  await act(async () => {
    await aiView.root.findByProps({ "data-testid": "core-fact-save-101" }).props.onClick();
    await flush();
  });
  assert.ok(apiPatches.some((p) => p.path === "/memory/101"));

  await act(async () => {
    aiView.root.findByProps({ "data-testid": "core-fact-delete-101" }).props.onClick();
  });
  assert.equal(apiDeletes.length, 0, "First delete click must arm inline confirmation");
  await act(async () => {
    await aiView.root.findByProps({ "data-testid": "core-fact-delete-confirm-101" }).props.onClick();
    await flush();
  });
  assert.ok(apiDeletes.includes("/memory/101"));

  // Switch back to Tab 1 and launch retest successfully -> navigates to /exam/901
  retestShould409 = false;
  await act(async () => {
    aiView.root.findByProps({ "data-testid": "twin-tab-overview" }).props.onClick();
    await flush();
  });
  await act(async () => {
    await aiView.root.findByProps({ "data-testid": "twin-start-retest-418" }).props.onClick();
    await flush();
  });
  assert.ok(aiView.root.findByProps({ "data-testid": "retest-exam-dest" }));
  await act(async () => aiView.unmount());
});

test("IB-02/B-02: ChatWorkspace honors ?retest_task_id=418 and launches bound task retest without silent fallback", async (t) => {
  setupDom(t, "/chat", "?retest_task_id=418");
  const postCalls = [];

  t.mock.method(packsApi, "list", async () => ({ default_pack_id: "ai-engineering", packs: [] }));
  t.mock.method(api, "get", async (path) => {
    if (path === "/learning/tasks/418") {
      return { id: 418, title: "Agent Harness 超时边界复测", due_date: "2026-12-14", status: "PENDING" };
    }
    if (path === "/packs") return { default_pack_id: "ai-engineering", packs: [] };
    if (path === "/onboarding/state") return { workspace: { pack_id: "ai-engineering" } };
    return { items: [] };
  });
  t.mock.method(api, "post", async (path, body) => {
    postCalls.push({ path, body });
    if (path === "/learning/tasks/418/retest") {
      return { exam_id: 777, task_id: 418, mode: "delayed", reused: false };
    }
    return {};
  });

  let view;
  await act(async () => {
    view = create(
      h(
        WorkspaceSessionProviderForTest,
        null,
        h(
          MemoryRouter,
          { initialEntries: ["/chat?retest_task_id=418"] },
          h(
            Routes,
            null,
            h(Route, { path: "/chat", element: h(ChatWorkspace) }),
            h(Route, { path: "/exam/:id", element: h("div", { "data-testid": "bound-exam-777" }, "EXAM_777") }),
          ),
        ),
      ),
    );
    await flush();
  });

  const banner = view.root.findByProps({ "data-testid": "chat-retest-task-banner" });
  assert.equal(banner.props["data-task-id"], 418);
  assert.doesNotMatch(collectText(banner), /#418/);
  assert.match(collectText(banner), /Agent Harness 超时边界复测/);

  await act(async () => {
    await view.root.findByProps({ "data-testid": "chat-retest-launch-btn" }).props.onClick();
    await flush();
  });
  assert.ok(postCalls.some((c) => c.path === "/learning/tasks/418/retest"));
  assert.ok(view.root.findByProps({ "data-testid": "bound-exam-777" }));
  await act(async () => view.unmount());
});

test("A7: TwinMemoryTab hides red cleanup CTA when autoNoiseCount is 0 and shows alert CTA when noise exists", async (t) => {
  setupDom(t, "/twin");
  let previewResponse = {
    dry_run: true,
    matched_count: 0,
    archived_count: 0,
    archived_ids: [],
    preview_items: [],
    remaining_active_count: 2,
  };
  t.mock.method(api, "post", async (path, body) => {
    if (path === "/memory/cleanup-auto" && body?.dry_run === true) {
      return previewResponse;
    }
    return {};
  });

  const baseProps = {
    memoryItems: [
      { id: 1, mtype: "CareerGoal", content: "上海 AI Agent 社招", status: "ACTIVE", source: "USER", is_auto_generated: false, is_legacy_noise: false },
    ],
    pendingCandidates: [],
    autoNoiseCount: 0,
    fallbackFacts: [],
    explainDraft: "",
    onExplainDraftChange() {},
    onSaveExplainStyle: async () => {},
    lastAuditId: null,
    onUndoAgentMd: async () => {},
    examRubric: [],
    isEn: false,
    isStrictMobile: false,
    onRefreshAll: async () => {},
  };

  let view;
  await act(async () => {
    view = create(h(TwinMemoryTab, baseProps));
    await flush();
  });

  // Clean store (0 noise): preview stays available, red archive CTA is hidden
  assert.equal(view.root.findAllByProps({ "data-testid": "memory-cleanup-run-btn" }).length, 0);
  assert.ok(view.root.findByProps({ "data-testid": "memory-cleanup-preview-btn" }));
  assert.match(collectText(view.toJSON()), /当前记忆库干净整洁/);

  // Preview returning 0 matched keeps the red CTA hidden
  await act(async () => {
    await view.root.findByProps({ "data-testid": "memory-cleanup-preview-btn" }).props.onClick();
    await flush();
  });
  assert.equal(view.root.findAllByProps({ "data-testid": "memory-cleanup-run-btn" }).length, 0);

  // Preview discovering stale noise (> 0) reveals the enabled alert CTA
  previewResponse = {
    dry_run: true,
    matched_count: 2,
    archived_count: 0,
    archived_ids: [],
    preview_items: [{ id: 9, mtype: "EpisodicNote", status: "ACTIVE", source: "AI_AUTO", content: "旧碎片", reason: "历史自动写入" }],
    remaining_active_count: 1,
  };
  await act(async () => {
    await view.root.findByProps({ "data-testid": "memory-cleanup-preview-btn" }).props.onClick();
    await flush();
  });
  const revealedBtn = view.root.findByProps({ "data-testid": "memory-cleanup-run-btn" });
  assert.match(String(revealedBtn.props.className), /ib-v5-btn--seal-soft/);
  assert.equal(Boolean(revealedBtn.props.disabled), false);

  // Non-zero autoNoiseCount renders the alert CTA enabled immediately
  await act(async () => {
    view.update(h(TwinMemoryTab, { ...baseProps, autoNoiseCount: 3 }));
    await flush();
  });
  const noiseBtn = view.root.findByProps({ "data-testid": "memory-cleanup-run-btn" });
  assert.match(String(noiseBtn.props.className), /ib-v5-btn--seal-soft/);
  assert.equal(Boolean(noiseBtn.props.disabled), false);

  await act(async () => view.unmount());
});
