import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api } from "../src/api/client.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import { TwinProfile } from "../src/interview/settings/TwinProfile.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function futureIso(daysFromNow) {
  const shanghaiNow = Date.now() + 8 * 3600 * 1000;
  return new Date(shanghaiNow + daysFromNow * 86400 * 1000).toISOString().slice(0, 10);
}

function setupDom(t) {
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
    location: { origin: "http://localhost:5173", pathname: "/twin", search: "", assign() {} },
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
  t.after(() => {
    for (const [k, desc] of Object.entries(prev)) {
      if (desc) Object.defineProperty(globalThis, k, desc);
      else delete globalThis[k];
    }
  });
}

async function flush() {
  for (let i = 0; i < 6; i += 1) {
    await new Promise((r) => setTimeout(r, 0));
  }
}

function makeProfile(sprintTimeline) {
  return {
    pack_id: "ai-engineering",
    pack_meta: { pack_id: "ai-engineering", name_zh: "AI 工程", name_en: "AI Engineering", domain_count: 1 },
    competency_domains: [
      { key: "rag", name_zh: "RAG 与知识检索", name_en: "RAG", status: "unknown", calibrated: false, independent_count: 0, score_estimate: null },
    ],
    due_retests: [],
    sprint_timeline: sprintTimeline,
    blocks: { target_focus: ["AI Agent 工程师"], project_chips: [], combat_power: [], pinned_habits: [] },
    facts: [],
    habits: [],
  };
}

test("TwinOverviewTab deduplicates target date and removes fallback bullet dot (ZH & EN)", async (t) => {
  setupDom(t);
  const target = futureIso(31);
  const profile = makeProfile({
    target_date: target,
    days_remaining: 31,
    daily_minutes: 60,
    milestones: [],
  });

  let zhView;
  await act(async () => {
    zhView = create(
      h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile, { initialProfile: profile, language: "zh-CN" })),
    );
    await flush();
  });

  const headerStage = zhView.root.findByProps({ className: "ib-v5-focal-stage cp-tabular" });
  assert.equal(collectText(headerStage), `目标 ${target} · 剩余 31 天`);

  const footer = zhView.root.findByProps({ "data-testid": "twin-sprint-timeline" });
  assert.equal(footer.findAllByProps({ className: "ib-v5-sprint-dot" }).length, 0);

  const cadence = footer.findByProps({ "data-testid": "twin-sprint-cadence" });
  const desktopOnlyNodes = cadence.children.filter(
    (c) => !(c && typeof c === "object" && String(c.props?.className || "").includes("ib-v5-sprint-target-mobile")),
  );
  const desktopCadenceText = collectText(desktopOnlyNodes);
  assert.match(desktopCadenceText, /每日节奏 60 分钟/);
  assert.doesNotMatch(desktopCadenceText, new RegExp(target));

  const mobileTarget = cadence.findByProps({ className: "ib-v5-sprint-target-mobile" });
  assert.match(collectText(mobileTarget), new RegExp(`目标 ${target}`));

  await act(async () => zhView.unmount());

  let enView;
  await act(async () => {
    enView = create(
      h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile, { initialProfile: profile, language: "en" })),
    );
    await flush();
  });
  const enStage = enView.root.findByProps({ className: "ib-v5-focal-stage cp-tabular" });
  assert.equal(collectText(enStage), `Target ${target} · 31d left`);
  assert.doesNotMatch(collectText(enStage), /60m\/d/);
  await act(async () => enView.unmount());
});

test("TwinOverviewTab allows inline cadence editing via PUT /learning/daily-plan with validation & error handling", async (t) => {
  setupDom(t);
  const initialTarget = futureIso(31);
  const nextTarget = futureIso(14);
  const putCalls = [];
  let shouldReject = false;

  t.mock.method(api, "put", async (path, body) => {
    putCalls.push({ path, body });
    if (shouldReject) throw new Error("请选择未来 180 天内的目标日期");
    return {
      sprint_timeline: {
        target_date: body.deadline,
        days_remaining: 14,
        daily_minutes: body.daily_minutes,
        // Real PUT /learning/daily-plan includes plan-derived milestones while /twin/profile omits them.
        milestones: [{ date: nextTarget, stage: "冲刺", title: "模拟面试", kind: "sprint", status: "scheduled" }],
      },
    };
  });

  const profile = makeProfile({
    target_date: initialTarget,
    days_remaining: 31,
    daily_minutes: 60,
    milestones: [],
  });

  let view;
  await act(async () => {
    view = create(
      h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile, { initialProfile: profile, language: "zh-CN" })),
    );
    await flush();
  });

  // Open inline editor
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-sprint-edit-btn" }).props.onClick();
  });
  assert.equal(view.root.findByProps({ "data-testid": "twin-sprint-minutes-input" }).props.value, "60");
  assert.equal(view.root.findByProps({ "data-testid": "twin-sprint-deadline-input" }).props.value, initialTarget);

  // Cancel closes without calling API
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-sprint-cancel-btn" }).props.onClick();
  });
  assert.equal(view.root.findAllByProps({ "data-testid": "twin-sprint-edit-form" }).length, 0);
  assert.equal(putCalls.length, 0);

  // Reopen and validate out-of-range minutes
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-sprint-edit-btn" }).props.onClick();
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-sprint-minutes-input" }).props.onChange({ target: { value: "20" } });
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "twin-sprint-edit-form" }).props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.equal(putCalls.length, 0);
  assert.match(collectText(view.root.findByProps({ "data-testid": "twin-sprint-edit-error" })), /35–480/);

  // Validate past deadline
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-sprint-minutes-input" }).props.onChange({ target: { value: "90" } });
    view.root.findByProps({ "data-testid": "twin-sprint-deadline-input" }).props.onChange({ target: { value: "2020-01-01" } });
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "twin-sprint-edit-form" }).props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.equal(putCalls.length, 0);
  assert.match(collectText(view.root.findByProps({ "data-testid": "twin-sprint-edit-error" })), /180/);

  // Server error keeps form open and shows error message
  shouldReject = true;
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-sprint-deadline-input" }).props.onChange({ target: { value: nextTarget } });
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "twin-sprint-edit-form" }).props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.equal(putCalls.length, 1);
  assert.deepEqual(putCalls[0], { path: "/learning/daily-plan", body: { deadline: nextTarget, daily_minutes: 90 } });
  assert.match(collectText(view.root.findByProps({ "data-testid": "twin-sprint-edit-error" })), /180 天/);

  // Success updates header and footer immediately
  shouldReject = false;
  await act(async () => {
    await view.root.findByProps({ "data-testid": "twin-sprint-edit-form" }).props.onSubmit({ preventDefault() {} });
    await flush();
  });
  assert.equal(putCalls.length, 2);
  assert.equal(view.root.findAllByProps({ "data-testid": "twin-sprint-edit-form" }).length, 0);
  assert.equal(collectText(view.root.findByProps({ className: "ib-v5-focal-stage cp-tabular" })), `目标 ${nextTarget} · 剩余 14 天`);
  assert.match(collectText(view.root.findByProps({ "data-testid": "twin-sprint-cadence" })), /每日节奏 90 分钟/);

  await act(async () => view.unmount());
});

test("TwinOverviewTab keeps edit reachable with milestones and hides edit trigger in demo mode", async (t) => {
  setupDom(t);
  const target = futureIso(20);
  const msProfile = makeProfile({
    target_date: target,
    days_remaining: 20,
    daily_minutes: 75,
    milestones: [{ date: futureIso(2), stage: "补薄弱域", title: "攻克 RAG", kind: "retest", status: "due" }],
  });

  let normalView;
  await act(async () => {
    normalView = create(
      h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile, { initialProfile: msProfile, language: "zh-CN" })),
    );
    await flush();
  });
  assert.ok(normalView.root.findByProps({ "data-testid": "twin-sprint-edit-btn" }));
  await act(async () => normalView.unmount());

  let demoView;
  await act(async () => {
    demoView = create(
      h(
        WorkspaceSessionProviderForTest,
        { activeWorkspace: "demo" },
        h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile, { initialProfile: msProfile, language: "zh-CN" })),
      ),
    );
    await flush();
  });
  assert.equal(demoView.root.findAllByProps({ "data-testid": "twin-sprint-edit-btn" }).length, 0);
  await act(async () => demoView.unmount());
});
