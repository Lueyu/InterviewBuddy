import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { setLocale } from "../src/i18n.ts";
import { VoiceBattleReportView } from "../src/interview/voice/VoiceBattleReportView.tsx";

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join(" ");
  if (typeof node === "object" && "children" in node && node.children) {
    return textOf(node.children);
  }
  return "";
}

test("VoiceBattleReportView renders evaluated battle report, Agent sync receipt, RAG links, 90s scripts, and zero raw enums", async () => {
  setLocale("zh-CN");
  const report = {
    exam_id: 88,
    session_id: 55,
    generation_mode: "llm",
    overall_score: 76,
    readiness_level: "almost_ready",
    executive_summary: "核心链路清晰，需补齐量化延迟指标与熔断边界。",
    valid_answer_count: 4,
    model_id: "deepseek-chat",
    tokens_used: 920,
    dimension_scores: [
      { key: "depth", label: "技术原理深度", score: 80, analysis: "掌握混合检索与父块回填。" },
      { key: "project", label: "项目实证与量化", score: 62, analysis: "缺 Recall@5 与 P95 实测指标。" },
    ],
    skill_assessments: [
      {
        skill_key: "rag",
        skill_name: "RAG 检索与知识工程",
        observed_level: 2.6,
        verdict: "WEAK",
        gaps: ["缺量化指标"],
        strengths: ["熟悉双路召回"],
      },
    ],
    question_reviews: [
      {
        turn_index: 1,
        question: "介绍 OrderRAG 架构权衡",
        user_answer_summary: "讲了 BM25 与向量融合。",
        score_10: 6,
        verdict: "PARTIAL",
        missing_points: ["缺少延迟与降级阈值"],
        interviewer_insight: "需要证明这是你本人主导落地。",
        improved_answer_90s: "我在 OrderRAG 中主导混合检索改造，并在【待补充你的实测指标】验证收益。",
      },
    ],
    rag_references: [
      { doc_id: 12, title: "RAG 混合检索笔记", snippet: "MaxP 文档级 RRF 融合与父块回填。" },
    ],
    project_alignment: [{ id: 3, name: "OrderRAG", weak_point: "缺少压测指标" }],
    coaching_plan: [
      {
        priority: 1,
        title: "补齐 RAG 量化评测口径",
        skill_key: "rag",
        why: "解决面试官对项目真实收益的质疑",
        action_type: "chat_drill",
        suggested_chat_prompt: "请结合我的 RAG 混合检索笔记带我演练量化回答",
        linked_doc_titles: ["RAG 混合检索笔记"],
      },
    ],
    agent_sync: {
      synced: true,
      memories_synced: 4,
      skills_evaluated: 2,
      rag_docs_linked: 1,
      projects_linked: 1,
      tasks_created: 2,
    },
  };

  let view;
  try {
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(VoiceBattleReportView, { report, english: false, layout: "page" }),
        ),
      );
    });
    const fullText = textOf(view.toJSON());
    assert.match(fullText, /76/);
    assert.match(fullText, /接近达标/);
    assert.doesNotMatch(fullText, /almost_ready|needs_work/);
    assert.match(fullText, /已同步至专属 Agent/);
    assert.match(fullText, /写入 4 条能力记忆/);
    assert.match(fullText, /RAG 混合检索笔记/);
    assert.match(fullText, /OrderRAG/);
    assert.match(fullText, /90 秒高分改口示范/);

    const coachBtn = view.root.findByProps({ "data-testid": "voice-report-open-coach-btn" });
    const drill = view.root.findAllByProps({ className: "vp-inline-coach-btn" })[0];
    assert.ok(drill.props["aria-label"].includes(report.coaching_plan[0].title));
    assert.match(coachBtn.props.to, /^\/chat\?report=88&prompt=/);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

test("VoiceBattleReportView renders honest degraded fallback with regenerate button when no LLM key configured", async () => {
  setLocale("zh-CN");
  let regenCalled = false;
  const degradedReport = {
    exam_id: 90,
    session_id: 60,
    generation_mode: "degraded_no_llm",
    degraded: true,
    degraded_reason: "missing_key",
    score: null,
    overall_score: null,
    valid_answer_count: 2,
    cost_summary: { total_cost_cny: null },
  };

  let view;
  try {
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(VoiceBattleReportView, {
            report: degradedReport,
            english: false,
            onRegenerate: () => { regenCalled = true; },
          }),
        ),
      );
    });
    const fullText = textOf(view.toJSON());
    assert.match(fullText, /尚未配置评估模型密钥/);
    assert.match(fullText, /去配置评估模型/);
    const regenBtn = view.root.findByProps({ "data-testid": "voice-report-regenerate-btn" });
    await act(async () => {
      regenBtn.props.onClick();
    });
    assert.equal(regenCalled, true);
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

for (const [reason, message] of [
  ["invalid_output", /报告格式/],
  ["invalid_evidence", /作答原文/],
  ["truncated", /截断/],
  ["upstream", /暂时不可用/],
  ["denied", /访问/],
]) {
  test("Explain the report failure after a completed practice session " + reason, async () => {
    let view;
    try {
      await act(async () => {
        view = create(h(VoiceBattleReportView, {
          report: { generation_mode: "degraded_no_llm", degraded_reason: reason, valid_answer_count: 1 },
          english: false,
          onRegenerate: () => {},
        }));
      });
      const content = textOf(view.toJSON());
      assert.match(content, message);
      assert.match(content, /未评分/);
      assert.match(content, /重新生成/);
      assert.doesNotMatch(content, /已同步|未配置评估模型密钥|0 tokens/);
    } finally {
      if (view) await act(async () => view.unmount());
    }
  });
}
