import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { selectWorkspace } from "../src/api/client.ts";
import { TimedExam } from "../src/interview/exam/TimedExam.tsx";
import ExamWorkspace from "../src/interview/exam/ExamWorkspace.tsx";

const h = React.createElement;
const flush = () => new Promise((resolve) => setTimeout(resolve, 25));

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
    location: { search: "", pathname: "/exam/35", hash: "" },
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

test("TimedExam auto-submits for grading and navigates to report when countdown reaches zero", async (t) => {
  setupDom(t);
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://fixture").pathname;
    calls.push({ method: options.method || "GET", path, body: options.body });
    if (path.endsWith("/exams/35/submit")) {
      return Response.json({ exam_id: 35, task_id: 99, status: "SCORING" }, { status: 202 });
    }
    return Response.json({});
  };

  const now = new Date();
  const expiredAttempt = {
    id: 35,
    title: "Prefix KV-Cache Mock",
    kind: "bank_exam",
    status: "ACTIVE",
    duration_minutes: 15,
    started_at: new Date(now.getTime() - 16 * 60_000).toISOString(),
    deadline_at: new Date(now.getTime() - 1000).toISOString(),
    server_now: now.toISOString(),
    questions: [
      {
        order_no: 1,
        short_code: "Q1",
        title: "Explain KV-Cache prefix pinning",
        qtype: "open",
        answer_format: "open",
        options: null,
        skill: "Context",
        difficulty: 3,
        answer: { text_answer: "Pin system prompt and tools.", revision: 1 },
      },
    ],
  };

  let tree;
  await act(async () => {
    tree = create(
      h(
        MemoryRouter,
        { initialEntries: ["/exam/35"] },
        h(
          Routes,
          null,
          h(Route, {
            path: "/exam/:attemptId",
            element: h(TimedExam, {
              attempt: expiredAttempt,
              receivedAt: performance.now(),
              refresh: async () => expiredAttempt,
            }),
          }),
          h(Route, {
            path: "/exam/:attemptId/report",
            element: h("div", { "data-testid": "navigated-report-sentinel" }, "REPORT"),
          }),
        ),
      ),
    );
    await flush();
  });
  t.after(async () => {
    await act(async () => tree.unmount());
  });

  const submitCalls = calls.filter((c) => c.method === "POST" && c.path.endsWith("/exams/35/submit"));
  assert.equal(submitCalls.length, 1, "TimedExam must POST /submit once on timeout");
  assert.deepEqual(JSON.parse(submitCalls[0].body), { answers: [], auto_timeout: true });
  assert.equal(
    tree.root.findAllByProps({ "data-testid": "navigated-report-sentinel" }).length,
    1,
    "TimedExam must navigate straight to /exam/35/report after auto-submit",
  );
});

test("TimedExam refreshes instead of POST /submit when countdown hits zero on an untouched blank exam", async (t) => {
  setupDom(t);
  const calls = [];
  let refreshed = 0;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://fixture").pathname;
    calls.push({ method: options.method || "GET", path });
    return Response.json({});
  };

  const now = new Date();
  const blankExpiredAttempt = {
    id: 37,
    title: "Blank Timeout Guard",
    kind: "bank_exam",
    status: "ACTIVE",
    duration_minutes: 15,
    started_at: new Date(now.getTime() - 16 * 60_000).toISOString(),
    deadline_at: new Date(now.getTime() - 1000).toISOString(),
    server_now: now.toISOString(),
    questions: [
      {
        order_no: 1,
        short_code: "Q1",
        title: "Untouched open question",
        qtype: "open",
        answer_format: "open",
        options: null,
        skill: "Context",
        difficulty: 3,
        answer: null,
      },
    ],
  };

  let tree;
  await act(async () => {
    tree = create(
      h(
        MemoryRouter,
        { initialEntries: ["/exam/37"] },
        h(
          Routes,
          null,
          h(Route, {
            path: "/exam/:attemptId",
            element: h(TimedExam, {
              attempt: blankExpiredAttempt,
              receivedAt: performance.now(),
              refresh: async () => {
                refreshed += 1;
                return { ...blankExpiredAttempt, status: "EXPIRED" };
              },
            }),
          }),
        ),
      ),
    );
    await flush();
  });
  t.after(async () => {
    await act(async () => tree.unmount());
  });

  const submitCalls = calls.filter((c) => c.method === "POST" && c.path.endsWith("/exams/37/submit"));
  assert.equal(submitCalls.length, 0, "Blank timed-out exam must never POST /submit");
  assert.ok(refreshed >= 1, "Blank timed-out exam must call refresh() to sync EXPIRED state");
});

test("ExamWorkspace allows grading a legacy EXPIRED exam that has saved answers, and hides CTA when blank", async (t) => {
  setupDom(t);
  let status = "EXPIRED";
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://fixture").pathname;
    calls.push({ method: options.method || "GET", path });
    if (path.endsWith("/exams/35") && (options.method || "GET") === "GET") {
      return Response.json({
        id: 35,
        title: "Expired With Answers",
        kind: "bank_exam",
        status,
        duration_minutes: 15,
        questions: [
          {
            order_no: 1,
            short_code: "Q1",
            title: "Question 1",
            qtype: "open",
            answer: { text_answer: "Saved before deadline", revision: 2 },
          },
        ],
      });
    }
    if (path.endsWith("/exams/35/submit")) {
      status = "SCORING";
      return Response.json({ exam_id: 35, task_id: 101, status: "SCORING" }, { status: 202 });
    }
    if (path.endsWith("/exams/35/report")) {
      return Response.json({
        id: 35,
        title: "Expired With Answers",
        kind: "bank_exam",
        status: "SCORING",
        scoring_task: { id: 101, status: "QUEUED", completed_count: 0, total_count: 1, questions: [] },
        questions: [],
      });
    }
    if (path.endsWith("/exams/36") && (options.method || "GET") === "GET") {
      return Response.json({
        id: 36,
        title: "Expired Blank",
        kind: "bank_exam",
        status: "EXPIRED",
        duration_minutes: 15,
        questions: [
          { order_no: 1, short_code: "Q1", title: "Question 1", qtype: "open", answer: null },
        ],
      });
    }
    return Response.json({});
  };

  let tree;
  await act(async () => {
    tree = create(
      h(
        MemoryRouter,
        { initialEntries: ["/exam/35/report"] },
        h(Routes, null, h(Route, { path: "/exam/:attemptId/report", element: h(ExamWorkspace) })),
      ),
    );
    await flush();
  });
  const btn = tree.root.findByProps({ "data-testid": "grade-expired-exam-btn" });
  await act(async () => {
    await btn.props.onClick();
    await flush();
  });
  assert.ok(
    calls.some((c) => c.method === "POST" && c.path.endsWith("/exams/35/submit")),
    "Clicking CTA must POST /exams/35/submit",
  );
  assert.ok(
    calls.some((c) => c.method === "GET" && c.path.endsWith("/exams/35/report")),
    "After triggering grading, ExamWorkspace must transition into ExamReport",
  );
  await act(async () => tree.unmount());

  // Blank EXPIRED exam should NOT show grade button
  let blankTree;
  await act(async () => {
    blankTree = create(
      h(
        MemoryRouter,
        { initialEntries: ["/exam/36/report"] },
        h(Routes, null, h(Route, { path: "/exam/:attemptId/report", element: h(ExamWorkspace) })),
      ),
    );
    await flush();
  });
  assert.equal(blankTree.root.findAllByProps({ "data-testid": "grade-expired-exam-btn" }).length, 0);
  await act(async () => blankTree.unmount());
});
