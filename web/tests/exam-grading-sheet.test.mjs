import assert from "node:assert/strict";
import test from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { ExamReviewPane } from "../src/interview/exam/ExamReviewPane.tsx";
import {
  buildChoiceSummaryLine,
  buildFillBlankSlots,
  buildOptionStates,
  formatPoints,
  isDeterministicBoilerplate,
} from "../src/interview/exam/reviewScoring.ts";

const zhCopy = (zh) => zh;

const text = (node) => {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(text).join(" ");
  const html = node.props?.dangerouslySetInnerHTML?.__html ?? "";
  return [html, text(node.children)].filter(Boolean).join(" ");
};

async function renderPane(t, report, extraProps = {}) {
  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        h(ExamReviewPane, { examId: report.id, initialReport: report, ...extraProps }),
      ),
    );
  });
  t.after(async () => {
    await act(async () => view.unmount());
  });
  return view;
}

test("formatPoints strips raw float tails without forcing .0 on integers", () => {
  assert.equal(formatPoints(6.9375), "6.9");
  assert.equal(formatPoints(3.3333), "3.3");
  assert.equal(formatPoints(5.0), "5");
  assert.equal(formatPoints(0), "0");
  assert.equal(formatPoints(null), "—");
  assert.equal(isDeterministicBoilerplate("按冻结的选择题正确选项确定性比较。"), true);
  assert.equal(isDeterministicBoilerplate("未说明前缀缓存失效机制"), false);
});

test("multi-choice grading sheet renders all A-E options inline with 4-state badges and strips machine boilerplate", async (t) => {
  const report = {
    id: 501,
    title: "Prefix KV-Cache 失效排查与 4-Zone 上下文",
    status: "COMPLETED",
    kind: "ai_live",
    score: 27.8,
    gained_points: 6.9375,
    total_points: 25,
    started_at: "2026-12-29T01:00:00Z",
    submitted_at: "2026-12-29T01:15:00Z",
    skill_breakdown: [
      { skill_key: "", skill_name: "未归属能力域", q_count: 2, ratio: 0.278, percentage: 27.8, order_nos: [1, 2] },
    ],
    questions: [
      {
        order_no: 1,
        title: "以下哪些改动会破坏 Prefix KV-Cache 的前缀逐字节一致？（多选）",
        qtype: "multi_choice",
        answer_format: "multi_choice",
        skill: "未归属能力域",
        skill_key: "",
        options: [
          "在 system 段首注入时间戳",
          "按本轮鉴权结果动态过滤并重排 tools",
          "超长时从最早历史消息开始裁剪",
          "仅在末尾追加新 user 消息与工具结果",
          "对工具参数 schema 做 canonical 序列化",
        ],
        correct_choice_indices: [0, 1, 2],
        reference_answer: "<p>正确选项为 A、B、C。选项 D 仅尾部追加；选项 E 提升命中率。</p>",
        provenance: { ai_live: true, rubric_version: "mcq-multi-v1" },
        frozen: { rubric: { rubric_version: "mcq-multi-v1", max_points: 5, criteria: [] } },
        answer: {
          structured_answer: { choice_indices: [0, 1] },
          points: 3.3333,
          max_points: 5,
          verdict: "PARTIAL",
          feedback: { judge_reasoning: "按冻结的选择题正确选项确定性比较。" },
        },
      },
      {
        order_no: 2,
        title: "4-Zone 架构中哪一类信息应放在最尾部动态区？",
        qtype: "single_choice",
        answer_format: "single_choice",
        skill: "未归属能力域",
        skill_key: "",
        options: [
          "全局系统提示词",
          "全量固定排序的工具 Schema",
          "当前轮次设备状态与时间戳尾注",
          "只读知识库规约",
        ],
        correct_choice_index: 2,
        reference_answer: "<p>选 C，尾部动态注记保护前序缓存。</p>",
        provenance: { ai_live: true },
        answer: {
          choice_index: 1,
          points: 0,
          max_points: 5,
          verdict: "WRONG",
          feedback: { judge_reasoning: "按冻结的选择题正确选项确定性比较。" },
        },
      },
    ],
  };

  const view = await renderPane(t, report, { compact: true, activeOrderNo: 1 });
  const out = text(view.toJSON());

  // Clean 1-decimal score formatting, zero raw 6.9375 / 3.3333
  assert.match(out, /6\.9 \/ 25/);
  assert.match(out, /3\.3\/5/);
  assert.doesNotMatch(out, /6\.9375|3\.3333/);

  // Machine boilerplate & empty unassigned noise completely suppressed
  assert.doesNotMatch(out, /按冻结的选择题正确选项确定性比较/);
  assert.doesNotMatch(out, /这次评分没有逐项引用原答/);
  assert.doesNotMatch(out, /未归属能力域/);
  assert.equal(view.root.findAllByProps({ "data-testid": "exam-skill-breakdown" }).length, 0);

  // All 5 options (A..E) visible inline on Q1, including unselected distractors D & E!
  const q1Opts = view.root.findByProps({ "data-testid": "review-options-1" });
  const q1Lis = q1Opts.findAllByType("li");
  assert.equal(q1Lis.length, 5);
  assert.deepEqual(
    q1Lis.map((li) => li.props["data-option-state"]),
    ["hit", "hit", "missed", "neutral", "neutral"],
  );
  assert.match(out, /仅在末尾追加新 user 消息与工具结果/);
  assert.match(out, /对工具参数 schema 做 canonical 序列化/);
  assert.match(out, /已选 A、B · 漏选 C/);

  // Single-choice Q2 shows wrong pick (B) + correct key (C) inline without expanding!
  const q2Opts = view.root.findByProps({ "data-testid": "review-options-2" });
  assert.deepEqual(
    q2Opts.findAllByType("li").map((li) => li.props["data-option-state"]),
    ["neutral", "wrong", "correct-key", "neutral"],
  );
  assert.match(out, /已选 B · 正确 C/);

  // Expanded accordion for Q1 de-duplicates original answer & correct options list, keeps explanation + provenance
  const acc1 = view.root.findByProps({ "data-testid": "review-question-accordion-1" });
  const accText = text(acc1.toJSON?.() ?? acc1);
  assert.match(accText, /参考答案与解析/);
  assert.match(accText, /正确选项为 A、B、C/);
  assert.match(accText, /版本与评分溯源/);
  assert.match(accText, /mcq-multi-v1/);
  assert.doesNotMatch(accText, /我的原答|正确选项集合|交卷时的评分标准/);
});

test("unscored objective question renders user selections inline without leaking correct keys", () => {
  const item = {
    order_no: 1,
    title: "Test MCQ",
    qtype: "multi_choice",
    options: ["Opt A", "Opt B", "Opt C"],
    correct_choice_indices: [0, 2],
    answer: { structured_answer: { choice_indices: [0, 1] } },
  };
  const states = buildOptionStates(item, false);
  assert.deepEqual(
    states.map((s) => s.state),
    ["selected", "selected", "neutral"],
  );
  assert.equal(buildChoiceSummaryLine(item, false, zhCopy), "已选 A、B");
});

test("open & unanswered questions display inline original answer and clean empty state directly on card", async (t) => {
  const report = {
    id: 502,
    title: "开放题与填空题批改单",
    status: "COMPLETED",
    kind: "focused",
    score: 50,
    gained_points: 5,
    total_points: 10,
    questions: [
      {
        order_no: 1,
        title: "如何保护 Prefix KV-Cache 下的动态权限？",
        qtype: "open",
        answer_format: "open",
        answer: {
          text_answer: "固定工具 Schema 并在 tool dispatch 阶段鉴权。",
          points: 5,
          max_points: 5,
          verdict: "CORRECT",
          feedback: { hit_points: ["执行层鉴权"], missed_points: [] },
        },
      },
      {
        order_no: 2,
        title: "实现 canonical JSON 签名函数",
        qtype: "code",
        answer_format: "code",
        answer: {
          text_answer: "",
          points: 0,
          max_points: 5,
          verdict: "WRONG",
          feedback: {},
        },
      },
    ],
  };

  const view = await renderPane(t, report);
  const q1Ans = view.root.findByProps({ "data-testid": "review-inline-answer-1" });
  assert.match(text(q1Ans.toJSON?.() ?? q1Ans), /固定工具 Schema 并在 tool dispatch 阶段鉴权/);
  const q2Ans = view.root.findByProps({ "data-testid": "review-inline-answer-2" });
  assert.match(text(q2Ans.toJSON?.() ?? q2Ans), /交卷时未填写本题作答/);
});

test("review P1 regressions: boundary rounding, English boilerplate, fill-blank semantic credit, judge notes, and unscored honesty", async (t) => {
  // Boundary-safe rounding never shows 5/5 for 4.96 or 0/5 for 0.04
  assert.equal(formatPoints(4.96, 5), "4.9");
  assert.equal(formatPoints(3.96, 4), "3.9");
  assert.equal(formatPoints(0.04, 5), "0.1");
  assert.equal(
    isDeterministicBoilerplate("The scoring rule checks the selected option against the saved answer key."),
    true,
  );

  // Fill-blank punctuation, substring, and LLM semantic hit_points credit on PARTIAL
  const fbSlots = buildFillBlankSlots(
    {
      order_no: 1,
      title: "Use {{blank_0}}, {{blank_1}}, and {{blank_2}}",
      qtype: "fill_blank",
      blanks_count: 3,
      correct_blanks: [
        { label: "空 1", accepted_keywords: ["max_tokens"] },
        { label: "空 2", accepted_keywords: ["TTFT"] },
        { label: "空 3", accepted_keywords: ["工具执行层"] },
      ],
      answer: {
        structured_answer: { blanks: ["`max_tokens`", "首字延迟衡量指标", "Prompt 层"] },
        feedback: { hit_points: [{ title: "空 2 (TTFT)", keywords: ["TTFT"] }] },
      },
    },
    true,
    "PARTIAL",
    zhCopy,
  );
  assert.deepEqual(
    fbSlots.map((s) => s.state),
    ["hit", "hit", "wrong"],
  );

  // Expanded open question keeps judge_reasoning + advice even when missed_points is non-empty,
  // and spot_bug renders options + diagnosis reason cleanly
  const openAndSpot = {
    id: 503,
    title: "审阅回归验证",
    status: "COMPLETED",
    kind: "focused",
    score: 40,
    gained_points: 4,
    total_points: 10,
    questions: [
      {
        order_no: 1,
        title: "如何防缓存失效？",
        qtype: "open",
        answer_format: "open",
        reference_answer: "<p>参考要点</p>",
        answer: {
          text_answer: "原答内容",
          points: 2,
          max_points: 5,
          verdict: "PARTIAL",
          feedback: {
            missed_points: ["执行层鉴权"],
            judge_reasoning: "思路方向正确但缺少执行层权限拦截细节。",
            advice: "补充 tool dispatch 权限检查与尾部尾注示例。",
          },
        },
      },
      {
        order_no: 2,
        title: "排查异步取消泄漏",
        qtype: "spot_bug",
        answer_format: "spot_bug",
        options: ["finally 未屏蔽取消", "日志级别错误"],
        correct_choice_index: 0,
        answer: {
          structured_answer: { choice_index: 0, reason: "CancelledError 中断 finally 里的 settle()" },
          points: 2,
          max_points: 5,
          verdict: "PARTIAL",
          feedback: { judge_reasoning: "The scoring rule checks the selected option against the saved answer key." },
        },
      },
    ],
  };

  const view = await renderPane(t, openAndSpot, { activeOrderNo: 1 });
  const out = text(view.toJSON());
  assert.match(out, /思路方向正确但缺少执行层权限拦截细节/);
  assert.match(out, /补充 tool dispatch 权限检查与尾部尾注示例/);
  assert.match(out, /CancelledError 中断 finally/);
  assert.doesNotMatch(out, /The scoring rule checks the selected option/);

  // Unscored/failed empty code answer does not promise reference/AI tutoring
  const failedReport = {
    id: 504,
    title: "失败态诚实测试",
    status: "SCORING_FAILED",
    kind: "focused",
    questions: [
      {
        order_no: 1,
        title: "代码题",
        qtype: "code",
        answer_format: "code",
        answer: { text_answer: "", points: null, max_points: 5, verdict: null, feedback: null },
      },
    ],
  };
  const failedView = await renderPane(t, failedReport, { activeOrderNo: 1 });
  const failedOut = text(failedView.toJSON());
  assert.match(failedOut, /交卷时未填写本题作答。/);
  assert.doesNotMatch(failedOut, /可展开查看参考答案或进入 AI 精讲/);
});
