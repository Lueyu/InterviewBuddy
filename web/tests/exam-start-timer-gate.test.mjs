import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { selectWorkspace } from "../src/api/client.ts";
import { AppQueryProvider } from "../src/query/client.tsx";
import ExamWorkspace from "../src/interview/exam/ExamWorkspace.tsx";
import { StudyMasteryLoopBar } from "../src/interview/study-pane/StudyMasteryLoopBar.tsx";

const h = React.createElement;
const flush = () => new Promise((resolve) => setTimeout(resolve, 35));

function text(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(text).join(" ");
  if (typeof node === "object" && "children" in node) return text(node.children);
  return "";
}

function setupDom(t) {
  const names = ["localStorage", "sessionStorage", "window", "document", "fetch"];
  const saved = Object.fromEntries(names.map((n) => [n, Object.getOwnPropertyDescriptor(globalThis, n)]));
  const mkStore = () => {
    const map = new Map();
    return {
      getItem: (k) => map.get(k) ?? null,
      setItem: (k, v) => map.set(k, String(v)),
      removeItem: (k) => map.delete(k),
    };
  };
  globalThis.localStorage = mkStore();
  globalThis.sessionStorage = mkStore();
  const viewport = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: { language: "zh-CN" },
    location: { search: "", pathname: "/exam/91", hash: "" },
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
    requestAnimationFrame: (f) => setTimeout(f, 0),
    setTimeout,
    clearTimeout,
    innerWidth: 1440,
    scrollTo() {},
  });
  Object.defineProperty(globalThis, "window", { value: viewport, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: {
      documentElement: { dataset: {}, style: { setProperty() {}, removeProperty() {} } },
      body: { style: {} },
      addEventListener() {},
      removeEventListener() {},
      querySelector() {
        return null;
      },
    },
    configurable: true,
    writable: true,
  });
  selectWorkspace("personal");
  t.after(() => {
    for (const n of names) {
      if (saved[n]) Object.defineProperty(globalThis, n, saved[n]);
      else delete globalThis[n];
    }
  });
}

function makeCreatedExam(id = 91) {
  return {
    id,
    title: "模拟考试 (AI 实时出卷) · RAG 与 Agent",
    kind: "bank_exam",
    status: "CREATED",
    source: "ai_live",
    interview_agent: true,
    duration_minutes: 25,
    started_at: null,
    deadline_at: null,
    server_now: new Date().toISOString(),
    selection_reason: "AI 实时出卷 2 题。独立作答结果用于评估能力。",
    questions: [
      {
        order_no: 1,
        short_code: "LIVE-1",
        title: "SECRET_STEM_MUST_NOT_LEAK_BEFORE_START_1",
        qtype: "single_choice",
        answer_format: "single_choice",
        options: ["SECRET_OPT_A", "SECRET_OPT_B"],
        ai_live: true,
        difficulty: 3,
        skill: "RAG",
        answer: null,
      },
      {
        order_no: 2,
        short_code: "LIVE-2",
        title: "SECRET_STEM_MUST_NOT_LEAK_BEFORE_START_2",
        qtype: "open",
        answer_format: "open",
        options: null,
        ai_live: true,
        difficulty: 4,
        skill: "Agent",
        answer: null,
      },
    ],
  };
}

test("CREATED exam renders ExamReadyGate without leaking stems and starts timer only on explicit Start Exam click", async (t) => {
  setupDom(t);
  const calls = [];
  const created = makeCreatedExam(91);
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://fixture").pathname;
    const method = (options.method || "GET").toUpperCase();
    calls.push({ method, path });
    if (path.endsWith("/exams/91") && method === "GET") {
      return Response.json(created);
    }
    if (path.endsWith("/exams/91/start") && method === "POST") {
      const now = new Date();
      return Response.json({
        ...created,
        status: "ACTIVE",
        started_at: now.toISOString(),
        deadline_at: new Date(now.getTime() + 25 * 60_000).toISOString(),
        server_now: now.toISOString(),
      });
    }
    return Response.json({});
  };

  let tree;
  try {
    await act(async () => {
      tree = create(
        h(
          AppQueryProvider,
          null,
          h(
            MemoryRouter,
            { initialEntries: ["/exam/91"] },
            h(
              Routes,
              null,
              h(Route, { path: "/exam/:attemptId", element: h(ExamWorkspace) }),
              h(Route, { path: "/exam/:attemptId/report", element: h(ExamWorkspace) }),
              h(Route, { path: "/exam", element: h(ExamWorkspace) }),
            ),
          ),
        ),
      );
      await flush();
    });

    // 1. Ready gate renders, timer is paused, NO POST /start yet, and question stems are NOT exposed
    const gate = tree.root.findByProps({ "data-testid": "exam-ready-gate" });
    const gateText = text(gate);
    assert.match(gateText, /尚未开始计时/);
    assert.match(gateText, /2 题/);
    assert.match(gateText, /25 分钟/);
    assert.match(gateText, /单选题\s*×\s*1/);
    assert.match(gateText, /自由问答\s*×\s*1/);
    assert.doesNotMatch(gateText, /SECRET_STEM_MUST_NOT_LEAK_BEFORE_START/);
    assert.doesNotMatch(gateText, /SECRET_OPT_A/);
    assert.equal(calls.some((c) => c.path.endsWith("/exams/91/start")), false);

    // 2. Clicking Start Exam posts /exams/91/start and transitions directly into TimedExam
    const startBtn = tree.root.findByProps({ "data-testid": "start-exam-btn" });
    await act(async () => {
      startBtn.props.onClick();
      await flush();
    });

    assert.equal(calls.filter((c) => c.method === "POST" && c.path.endsWith("/exams/91/start")).length, 1);
    assert.equal(tree.root.findAllByProps({ "data-testid": "exam-ready-gate" }).length, 0);
    const cockpitText = text(tree.toJSON());
    assert.match(cockpitText, /SECRET_STEM_MUST_NOT_LEAK_BEFORE_START_1/);
  } finally {
    if (tree) await act(async () => tree.unmount());
  }
});

test("Visiting /exam/:id/report for a CREATED paper redirects to the Ready Gate instead of closed-attempt screen", async (t) => {
  setupDom(t);
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://fixture").pathname;
    if (path.endsWith("/exams/92")) return Response.json(makeCreatedExam(92));
    return Response.json({});
  };

  let tree;
  try {
    await act(async () => {
      tree = create(
        h(
          AppQueryProvider,
          null,
          h(
            MemoryRouter,
            { initialEntries: ["/exam/92/report"] },
            h(
              Routes,
              null,
              h(Route, { path: "/exam/:attemptId", element: h(ExamWorkspace) }),
              h(Route, { path: "/exam/:attemptId/report", element: h(ExamWorkspace) }),
            ),
          ),
        ),
      );
      await flush();
    });

    assert.equal(tree.root.findAllByProps({ "data-testid": "exam-ready-gate" }).length, 1);
    assert.doesNotMatch(text(tree.toJSON()), /本次作答已关闭/);
  } finally {
    if (tree) await act(async () => tree.unmount());
  }
});

test("ExamWorkspace configuration page surfaces CREATED papers as Ready-to-Start linked to /exam/:id", async (t) => {
  setupDom(t);
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://fixture").pathname;
    if (path.endsWith("/exams")) {
      return Response.json({
        history: [
          {
            id: 95,
            title: "模拟考试 · KV Cache",
            kind: "bank_exam",
            status: "CREATED",
            question_count: 5,
            duration_minutes: 25,
            created_at: new Date().toISOString(),
            started_at: null,
            deadline_at: null,
            interview_agent: true,
          },
        ],
      });
    }
    return Response.json({ items: [] });
  };

  let tree;
  try {
    await act(async () => {
      tree = create(
        h(
          AppQueryProvider,
          null,
          h(
            MemoryRouter,
            { initialEntries: ["/exam"] },
            h(Routes, null, h(Route, { path: "/exam", element: h(ExamWorkspace) })),
          ),
        ),
      );
      await flush();
    });

    const readyCard = tree.root.findByProps({ "data-testid": "ready-created-exam-card" });
    assert.match(text(readyCard), /待开始的试卷/);
    assert.match(text(readyCard), /尚未开始计时/);
    const startLink = tree.root.findByProps({ "data-testid": "start-ready-exam-btn" });
    assert.equal(startLink.props.to, "/exam/95");
    const recentLinks = tree.root.findAllByType("a").filter((a) => String(a.props.href).includes("/exam/95"));
    assert.ok(recentLinks.length >= 2);
    for (const link of recentLinks) {
      assert.equal(link.props.href, "/exam/95", "CREATED exam links must point to /exam/:id, never /report");
    }
  } finally {
    if (tree) await act(async () => tree.unmount());
  }
});

test("StudyMasteryLoopBar renders Start Exam link to /exam/:id when active_exam is CREATED", async (t) => {
  setupDom(t);
  let tree;
  await act(async () => {
    tree = create(
      h(
        MemoryRouter,
        null,
        h(StudyMasteryLoopBar, {
          note: {
            id: 12,
            title: "第 3 讲：KV Cache 优化",
            kind: "curriculum",
            domain_id: "infer",
            mastery_loop: {
              note_id: 12,
              attempt_count: 1,
              completed_count: 0,
              active_exam: {
                exam_id: 77,
                title: "学前测 · KV Cache 优化",
                phase: "pre",
                status: "CREATED",
                score: null,
                question_count: 5,
                completed_at: null,
                started_at: null,
              },
              pre_exam: null,
              post_exam: null,
              latest_completed_exam: null,
              hake_gain: null,
              hake_status: "pending",
              passed: false,
              zero_rubric_holes: 0,
              latest_gaps: [],
              recommended_action: "resume_exam",
            },
          },
        }),
      ),
    );
  });
  t.after(async () => {
    await act(async () => tree.unmount());
  });

  const btn = tree.root.findByProps({ "data-testid": "study-mastery-resume-btn" });
  assert.equal(btn.props.to, "/exam/77");
  assert.match(text(btn), /开始考试/);
});

test("ExamReadyGate supports discard confirmation (POST /abort) and reconciles on cross-tab 409 start failure", async (t) => {
  setupDom(t);
  const calls = [];
  let serverStatus = "CREATED";
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://fixture").pathname;
    const method = (options.method || "GET").toUpperCase();
    calls.push({ method, path });
    if (path.endsWith("/exams/96") && method === "GET") {
      return Response.json({ ...makeCreatedExam(96), status: serverStatus });
    }
    if (path.endsWith("/exams/96/start") && method === "POST") {
      serverStatus = "ABORTED";
      return Response.json({ detail: "当前答卷状态不支持开始考试。" }, { status: 409 });
    }
    if (path.endsWith("/exams/97") && method === "GET") {
      return Response.json(makeCreatedExam(97));
    }
    if (path.endsWith("/exams/97/abort") && method === "POST") {
      return Response.json({ id: 97, status: "ABORTED" });
    }
    if (path.endsWith("/exams") && method === "GET") {
      return Response.json({ history: [] });
    }
    return Response.json({});
  };

  // 1. Cross-tab 409 on Start reconciles cleanly to closed attempt view
  let tree1;
  try {
    await act(async () => {
      tree1 = create(
        h(
          AppQueryProvider,
          null,
          h(
            MemoryRouter,
            { initialEntries: ["/exam/96"] },
            h(
              Routes,
              null,
              h(Route, { path: "/exam/:attemptId", element: h(ExamWorkspace) }),
              h(Route, { path: "/exam/:attemptId/report", element: h(ExamWorkspace) }),
              h(Route, { path: "/exam", element: h(ExamWorkspace) }),
            ),
          ),
        ),
      );
      await flush();
    });
    const startBtn = tree1.root.findByProps({ "data-testid": "start-exam-btn" });
    await act(async () => {
      startBtn.props.onClick();
      await flush();
    });
    assert.equal(tree1.root.findAllByProps({ "data-testid": "exam-ready-gate" }).length, 0);
    assert.match(text(tree1.toJSON()), /本次作答已关闭/);
  } finally {
    if (tree1) await act(async () => tree1.unmount());
  }

  // 2. Discard confirmation posts /exams/97/abort and navigates back to /exam
  let tree2;
  try {
    await act(async () => {
      tree2 = create(
        h(
          AppQueryProvider,
          null,
          h(
            MemoryRouter,
            { initialEntries: ["/exam/97"] },
            h(
              Routes,
              null,
              h(Route, { path: "/exam/:attemptId", element: h(ExamWorkspace) }),
              h(Route, { path: "/exam", element: h(ExamWorkspace) }),
            ),
          ),
        ),
      );
      await flush();
    });
    const abortBtn = tree2.root.findByProps({ "data-testid": "abort-created-exam-btn" });
    await act(async () => {
      abortBtn.props.onClick();
      await flush();
    });
    const confirmBtn = tree2.root
      .findAllByType("button")
      .find((b) => text(b).includes("确认放弃"));
    assert.ok(confirmBtn, "ConfirmDialog must render 确认放弃 button");
    await act(async () => {
      confirmBtn.props.onClick();
      await flush();
    });
    assert.equal(calls.filter((c) => c.method === "POST" && c.path.endsWith("/exams/97/abort")).length, 1);
    assert.equal(tree2.root.findAllByProps({ "data-testid": "hub-exam-stage" }).length, 1);
  } finally {
    if (tree2) await act(async () => tree2.unmount());
  }
});
