import assert from "node:assert/strict";
import test from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { ExamReport } from "../src/interview/exam/ExamReport.tsx";
import { ExamReviewPane } from "../src/interview/exam/ExamReviewPane.tsx";
import { formatPriorityAdvice, reviewQuestion } from "../src/interview/exam/reviewScoring.ts";

const answer = {
  text_answer: "my response",
  points: 4,
  max_points: 5,
  verdict: "CORRECT",
  feedback: { judge_reasoning: "old evaluation", hit_points: ["old hit"] },
  evidence_refs: ["old evidence"],
};
const first = {
  order_no: 1,
  title: "First",
  qtype: "open",
  answer,
  frozen_rubric_summary: {
    rubric_version: "saved-v1",
    max_points: 5,
    criteria: [{ title: "Frozen title" }],
  },
};
const pending = {
  id: 81,
  title: "Test attempt",
  status: "SCORING",
  kind: "bank_exam",
  questions: [first],
  score: 80,
  gained_points: 4,
  total_points: 5,
  scoring_task: {
    id: 11,
    completed_count: 0,
    total_count: 1,
    questions: [{ order_no: 1, status: "QUEUED" }],
  },
  observations: [{ order_no: 1, independent: true, evidence_interpretation: "old interpretation" }],
};
const text = (node) =>
  typeof node === "string"
    ? node
    : Array.isArray(node)
      ? node.map(text).join("")
      : text(node?.children ?? []);

async function render(t, element) {
  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        element,
      ),
    );
  });
  t.after(async () => {
    await act(async () => view.unmount());
  });
  return view;
}

test("the full report header counts current results without asserting calibration or independent evidence", async (t) => {
  t.mock.method(api, "get", async () => pending);
  const view = await render(t, h(ExamReport, { attempt: pending }));
  const output = text(view.toJSON());
  assert.match(output, /已评分 0\/1/);
  assert.doesNotMatch(output, /#81\b/);
  assert.match(output, /等待评分 · —\/5/);
  assert.doesNotMatch(output, /正式独立证据|盲测|盲评|校准|专项复盘|分屏 AI|80%|4\/5|old /);
});

test("mixed results use order numbers, preserve legacy blanks, and keep objective keys and actions hidden", async (t) => {
  const second = {
    order_no: 2,
    title: "Second",
    qtype: "fill_blank",
    answer: {
      ...answer,
      text_answer: "alpha|beta",
      points: 0,
      verdict: "WRONG",
      feedback: { judge_reasoning: "Rule result", missed_points: ["private keyword"] },
    },
    reference_answer: "private reference",
  };
  const mixed = {
    ...pending,
    status: "SCORING_FAILED",
    questions: [first, second],
    scoring_task: {
      questions: [
        { order_no: 2, status: "SUCCEEDED" },
        { order_no: 1, status: "FAILED" },
      ],
    },
  };
  const view = await render(
    t,
    h(ExamReviewPane, { examId: mixed.id, initialReport: mixed, activeOrderNo: 1, compact: true }),
  );
  const output = text(view.toJSON());
  assert.match(output, /Frozen title/);
  assert.match(output, /saved-v1/);
  assert.match(output, /my response/);
  assert.match(output, /0\/5/);
  assert.match(output, /Rule result/);
  assert.doesNotMatch(output, /old |private |80%|4\/5|微复测|精讲|影子复评|已达标/);
  const card = view.root.findByProps({ "data-testid": "review-question-card-2" });
  await act(async () => card.findByProps({ role: "button" }).props.onClick());
  assert.match(text(view.toJSON()), /空位 1: alpha\s+空位 2: beta/);
  assert.doesNotMatch(text(view.toJSON()), /old |private |未作答/);
});

test("invalid, stale, and failed grades cannot become current even with a verdict", () => {
  const completed = {
    ...pending,
    status: "COMPLETED",
    scoring_task: { questions: [{ order_no: 1, status: "SUCCEEDED" }] },
  };
  for (const patch of [
    { points: -1 },
    { points: 6 },
    { points: NaN },
    { points: Infinity },
    { points: "4" },
    { max_points: 0 },
    { max_points: Infinity },
    { verdict: "UNKNOWN" },
    { feedback: { error: "failed" } },
  ]) {
    const row = reviewQuestion(completed, { ...first, answer: { ...answer, ...patch } });
    assert.equal(row.verdict, "UNKNOWN");
    assert.equal(row.feedback, undefined);
  }
  for (const report of [
    { ...completed, scoring_task: { questions: [] } },
    { ...completed, scoring_task: {}, scoring_failed: [1] },
    { ...completed, scoring_task: null, scoring_failed: [1] },
    { ...pending, scoring_task: null },
  ]) {
    assert.equal(reviewQuestion(report, first).graded, false);
  }
});

test("a full historical two-point criterion never gets the four-point partial label", async (t) => {
  const graded = {
    ...answer,
    feedback: {
      criterion_scores: [{ criterion_id: "a", title: "Legacy", score: 2, max_score: 2 }],
    },
  };
  const report = {
    ...pending,
    status: "COMPLETED",
    scoring_task: null,
    questions: [{ ...first, answer: graded }],
  };
  const view = await render(
    t,
    h(ExamReviewPane, { examId: report.id, initialReport: report, activeOrderNo: 1 }),
  );
  assert.match(text(view.toJSON()), /Legacy/);
  assert.doesNotMatch(text(view.toJSON()), /#81\b/);
  assert.doesNotMatch(text(view.toJSON()), /已有部分依据|尚未达标|校准|已计入画像/);
});

test("an unassigned live question keeps its score without offering an unrelated skill retest", async (t) => {
  const report = {
    ...pending, status: "COMPLETED", scoring_task: null, score: 0, gained_points: 0,
    questions: [{ ...first, skill_key: "", skill: "未归属能力域", answer: { ...answer, verdict: "WRONG", points: 0 } }],
    skill_breakdown: [{ skill_key: "", skill_name: "未归属能力域", q_count: 1, ratio: 0, order_nos: [1] }],
  };
  const view = await render(t, h(ExamReviewPane, { examId: report.id, initialReport: report }));
  const output = text(view.toJSON());
  assert.match(output, /0%/);
  assert.match(output, /0\/5/);
  assert.doesNotMatch(output, /微复测/);
  // Single all-unassigned breakdown bar is redundant with the score ribbon and stays hidden
  assert.equal(view.root.findAllByProps({ "data-testid": "exam-skill-breakdown" }).length, 0);

  // When real skill domains coexist with unassigned questions, breakdown renders unassigned cleanly without 微复测
  const mixedDomainReport = {
    ...report,
    score: 40,
    gained_points: 4,
    total_points: 10,
    questions: [
      { ...first, order_no: 1, skill_key: "rag", skill: "RAG", answer: { ...answer, verdict: "CORRECT", points: 4 } },
      { ...first, order_no: 2, skill_key: "", skill: "未归属能力域", answer: { ...answer, verdict: "WRONG", points: 0 } },
    ],
    skill_breakdown: [
      { skill_key: "", skill_name: "未归属能力域", q_count: 1, ratio: 0, order_nos: [2] },
      { skill_key: "rag", skill_name: "RAG", q_count: 1, ratio: 0.8, order_nos: [1] },
    ],
  };
  const mixedView = await render(t, h(ExamReviewPane, { examId: mixedDomainReport.id, initialReport: mixedDomainReport }));
  const mixedOutput = text(mixedView.toJSON());
  assert.match(mixedOutput, /未归属能力域/);
  assert.match(mixedOutput, /0%/);
  assert.equal(mixedView.root.findAllByProps({ className: "cp-skill-retest-btn" }).length, 1);
});

test("the frozen diagnosis displays its estimate without exposing a legacy status", async (t) => {
  const priority = { skill_key: "rag", skill_name: "RAG", status: "BELOW_TARGET", advice: "当前估计 3.3/5（BELOW_TARGET）。" };
  const report = {
    ...pending, status: "COMPLETED", scoring_task: null, questions: [first],
    skill_breakdown: [{ skill_key: "rag", skill_name: "RAG", q_count: 1, ratio: 0.8, order_nos: [1] }],
    overall: { priority },
  };
  const view = await render(t, h(ExamReviewPane, { examId: report.id, initialReport: report }));
  const output = text(view.toJSON());
  assert.match(output, /当前估计 3.3\/5。/);
  assert.doesNotMatch(output, /BELOW_TARGET/);
  assert.match(output, /微复测/);
  assert.match(priority.advice, /BELOW_TARGET/);
});

test("a failed retest preserves the current report, shows the reason and reuses an uncertain request", async (t) => {
  const report = {
    ...pending, status: "COMPLETED", scoring_task: null,
    questions: [{ ...first, skill_key: "rag", skill: "检索" }],
    skill_breakdown: [{ skill_key: "rag", skill_name: "检索", q_count: 1, ratio: 0.6, order_nos: [1] }],
  };
  const requests = [];
  t.mock.method(api, "post", async (url, body) => {
    requests.push([url, body]);
    throw new Error("本次提交未收到回执");
  });
  const view = await render(t, h(ExamReviewPane, { examId: report.id, initialReport: report }));
  for (let n = 0; n < 2; n++) {
    await act(async () => {
      view.root.findByProps({ className: "cp-skill-retest-btn" }).props.onClick();
    });
    assert.match(text(view.toJSON()), /本次提交未收到回执/);
    assert.match(text(view.toJSON()), /First/);
  }
  assert.equal(requests.length, 2);
  assert.equal(requests[0][1].skill_key, "rag");
  assert.ok(requests[0][1].idempotency_key);
  assert.deepEqual(requests[0], requests[1]);
});

for (const mode of ["llm", "degraded_no_llm", "legacy"]) {
  test("chat review shows only the matching voice report, including " + mode, async (t) => {
    const voice = {
      exam_id: mode === "legacy" ? 82 : 81,
      generation_mode: mode,
      overall_score: mode === "llm" ? 68 : null,
      executive_summary: "Confirmed summary",
      valid_answer_count: 2,
      calibration_results: [{ order_no: 1, title: "Reviewed", transcript: "Edited only" }],
      degraded_reason: "invalid_output",
    };
    const attempt = { ...pending, status: "COMPLETED", kind: "voice_mock", score: 68, summary: { voice_battle_report: voice } };
    const asks = [];
    const view = await render(t, h(ExamReviewPane, {
      examId: attempt.id, initialReport: attempt, activeOrderNo: 1, compact: true,
      onAskQuestion: (q) => asks.push(q),
    }));
    const content = text(view.toJSON());
    assert.doesNotMatch(content, /my response|old hit|old evaluation|Frozen title|第 1 题|Q#?0?1|4\/5/);
    assert.equal(view.root.findAllByProps({ "data-testid": "voice-pod-battle-report" }).length, mode === "legacy" ? 0 : 1);
    if (mode === "llm") {
      assert.match(content, /Confirmed summary/);
      assert.match(content, /Edited only/);
      await act(async () => view.root.findByProps({ "data-testid": "voice-report-open-coach-btn" }).props.onClick());
      assert.equal(asks.length, 1);
      assert.equal(asks[0].examId, 81);
      assert.equal(asks[0].orderNo, null);
      assert.match(content, /68/);
    } else if (mode === "degraded_no_llm") {
      assert.match(content, /Edited only/);
      assert.doesNotMatch(content, /68%/);
    } else {
      assert.match(content, /全屏|Full/);
    }
  });
}

test("skill score matches the raw grade without rounding to an integer or hiding a low band", async (t) => {
  const report = {
    ...pending, status: "COMPLETED", score: 59.5, scoring_task: undefined, gained_points: 2.975,
    questions: [{ ...first, skill_key: "rag", answer: { ...answer, points: 2.975, verdict: "PARTIAL" } }],
    skill_breakdown: [{ skill_key: "rag", skill_name: "RAG", q_count: 1, ratio: .595, percentage: 59.5, order_nos: [1] }],
  };
  t.mock.method(api, "get", async () => report);
  const view = await render(t, h(ExamReviewPane, { examId: 81 }));
  const bars = view.root.findByProps({ "data-testid": "exam-skill-breakdown" });
  assert.match(text(view.toJSON()), /59\.5% · 1 题/);
  assert.equal(bars.findAllByProps({ className: "cp-skill-bar-fill is-wrong" }).length, 1);
});

test("full report hides duplicate whole-exam review CTA while compact split pane keeps it", async (t) => {
  const report = {
    ...pending,
    status: "COMPLETED",
    scoring_task: null,
    score: 20,
    gained_points: 2,
    total_points: 10,
    questions: [
      { ...first, order_no: 1, skill_key: "rag", skill: "RAG", answer: { ...answer, verdict: "WRONG", points: 0 } },
      { ...first, order_no: 2, skill_key: "rag", skill: "RAG", answer: { ...answer, verdict: "PARTIAL", points: 2 } },
    ],
    skill_breakdown: [{ skill_key: "rag", skill_name: "RAG", q_count: 2, ratio: 0.2, order_nos: [1, 2] }],
    overall: {
      priority: {
        skill_key: "rag",
        skill_name: "RAG",
        status: "BELOW_TARGET",
        advice: "优先补「RAG」：本次得分率 20%。",
      },
    },
  };
  const fullView = await render(t, h(ExamReviewPane, { examId: report.id, initialReport: report }));
  assert.doesNotMatch(text(fullView.toJSON()), /复盘整场考试/);

  const asks = [];
  const compactView = await render(
    t,
    h(ExamReviewPane, {
      examId: report.id,
      initialReport: report,
      compact: true,
      onAskQuestion: (payload) => asks.push(payload),
    }),
  );
  assert.match(text(compactView.toJSON()), /复盘整场考试/);
  const wholeExamBtn = compactView.root
    .findAllByType("button")
    .find((b) => text(b.children).includes("复盘整场考试"));
  assert.ok(wholeExamBtn, "compact split pane must keep 复盘整场考试 button");
  await act(async () => wholeExamBtn.props.onClick());
  assert.equal(asks.length, 1);
  assert.equal(asks[0].orderNo, null);
});

test("priority banner drops redundant heading echo while preserving exact facts and raw advice", async (t) => {
  const priority = {
    skill_key: "rag",
    skill_name: "RAG 与上下文工程",
    status: "UNKNOWN",
    advice: "优先补「RAG 与上下文工程」：本次得分率 20%，整体能力仍未知；当前观察已记录，需更多独立题目验证。",
  };
  assert.equal(
    formatPriorityAdvice(priority),
    "本次得分率 20%，整体能力仍未知；当前观察已记录，需更多独立题目验证。",
  );
  assert.equal(
    formatPriorityAdvice({
      skill_name: "RAG",
      status: "BELOW_TARGET",
      advice: "当前估计 3.3/5（BELOW_TARGET）。",
    }),
    "当前估计 3.3/5。",
  );
  assert.equal(
    formatPriorityAdvice({
      skill_name: "RAG & Context (v2)",
      status: "UNKNOWN",
      advice: "Prioritize \"RAG & Context (v2)\": score 20% this run.",
    }),
    "score 20% this run.",
  );
  assert.match(priority.advice, /^优先补「RAG 与上下文工程」：/);

  const report = {
    ...pending,
    status: "COMPLETED",
    scoring_task: null,
    score: 20,
    gained_points: 2,
    total_points: 10,
    questions: [
      { ...first, order_no: 1, skill_key: "rag", skill: "RAG 与上下文工程", answer: { ...answer, verdict: "WRONG", points: 0 } },
      { ...first, order_no: 2, skill_key: "rag", skill: "RAG 与上下文工程", answer: { ...answer, verdict: "PARTIAL", points: 2 } },
    ],
    skill_breakdown: [{ skill_key: "rag", skill_name: "RAG 与上下文工程", q_count: 2, ratio: 0.2, order_nos: [1, 2] }],
    overall: { priority },
  };
  const view = await render(t, h(ExamReviewPane, { examId: report.id, initialReport: report }));
  const banner = view.root.findByProps({ className: "cp-report-priority" });
  const bannerText = text(banner);
  assert.match(bannerText, /优先补强域 · RAG 与上下文工程/);
  assert.match(bannerText, /本次得分率 20%，整体能力仍未知；当前观察已记录，需更多独立题目验证。/);
  assert.doesNotMatch(bannerText, /优先补「RAG 与上下文工程」/);
});
