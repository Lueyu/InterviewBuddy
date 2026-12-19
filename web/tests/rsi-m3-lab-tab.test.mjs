import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { RsiLabTab } from "../src/interview/dev/RsiLabTab.tsx";

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (typeof node === "object" && "children" in node) return textContent(node.children);
  return "";
}

const SAMPLE_OVERVIEW = {
  generated_at: "2026-12-04T08:00:00Z",
  window_days: 14,
  online_judge: {
    total_evaluated: 42,
    avg_overall_score: 4.15,
    dimension_averages: {
      correctness: 4.3,
      faithfulness: 4.1,
      relevance: 4.2,
      actionability: 4.0,
    },
    by_kind: {
      study_chat: { count: 30, avg_score: 4.2 },
      exam_scoring: { count: 12, avg_score: 4.0 },
    },
    same_family_ratio: 0.0,
    top_failure_tags: [{ tag: "hallucination", count: 3 }],
    daily_trend: [{ date: "2026-12-04", count: 42, avg_score: 4.15 }],
    queue_by_status: { QUEUED: 2, RUNNING: 1, COMPLETED: 42, SKIPPED_FUSE: 0, FAILED: 0 },
    safety_fuse: {
      tripped: false,
      reason: null,
      hourly_calls: 18,
      hourly_max_calls: 200,
      daily_cost_cny: 1.45,
      daily_max_cny: 30.0,
    },
  },
  experiments: [
    {
      id: 7,
      slug: "exp-rag-threshold-v2",
      tier: "tier1_config",
      target_domain: "rag",
      hypothesis: "Raise MIN_CE_ANSWERABLE_SCORE to cut low-confidence hallucinations",
      ledger_run_id: "20261204-01",
      status: "CANARY_10",
      traffic_pct: 10,
      override_payload: { MIN_CE_ANSWERABLE_SCORE: 0.08 },
      release_sha: "abc1234",
      baseline_release_sha: null,
      prev_backup_dir: null,
      guardrails: {},
      soak_until: null,
      rollback_reason: null,
      created_at: "2026-12-04T06:00:00Z",
      updated_at: "2026-12-04T07:30:00Z",
      comparison: {
        control: {
          calls: 120,
          errors: 2,
          error_rate_pct: 1.7,
          p95_latency_ms: 2100,
          p95_ttft_ms: 680,
          avg_cost_cny: 0.012,
          judge_count: 40,
          judge_avg_score: 3.9,
          feedback_total: 20,
          feedback_down: 4,
          feedback_down_rate_pct: 20.0,
        },
        canary: {
          calls: 18,
          errors: 0,
          error_rate_pct: 0.0,
          p95_latency_ms: 2050,
          p95_ttft_ms: 640,
          avg_cost_cny: 0.011,
          judge_count: 15,
          judge_avg_score: 4.4,
          feedback_total: 5,
          feedback_down: 0,
          feedback_down_rate_pct: 0.0,
        },
        deltas: {
          error_rate_pp: -1.7,
          judge_score_delta: 0.5,
          p95_ttft_ratio: 0.94,
          avg_cost_ratio: 0.92,
        },
      },
    },
  ],
  low_score_evals: [
    {
      id: 99,
      target_kind: "study_chat",
      target_id: "msg:501",
      overall_score: 2.0,
      dimension_scores: { correctness: 2 },
      failure_tags: ["hallucination"],
      rationale: "Cited unsupported benchmark number",
      judge_model: "judge-hetero",
      release_sha: "abc1234",
      experiment_id: 7,
      variant: "control",
      created_at: "2026-12-04T07:00:00Z",
    },
  ],
};

test("RsiLabTab renders Online Judge KPIs, fuse status, Control-vs-Canary metrics, Promote and 2-step Rollback", async () => {
  const transitions = [];
  let copied = false;
  let view;
  await act(async () => {
    view = create(
      h(RsiLabTab, {
        overview: SAMPLE_OVERVIEW,
        loading: false,
        onTransition: async (id, status, reason) => {
          transitions.push({ id, status, reason });
        },
        onRefresh: () => {},
        onCopyPullCommand: () => {
          copied = true;
        },
      }),
    );
  });

  const allText = textContent(view.toJSON()).replace(/\s+/g, " ");
  assert.match(allText, /4\.15 \/ 5\.0/);
  assert.match(allText, /运行正常/);
  assert.match(allText, /18 \/ 200/);
  assert.match(allText, /3 待处理/);
  assert.match(allText, /exp-rag-threshold-v2/);
  assert.match(allText, /Control \(Baseline\)/);
  assert.match(allText, /Canary \(10%\)/);
  assert.match(allText, /msg:501/);
  assert.match(allText, /hallucination/);

  // Promote CANARY_10 -> CANARY_30
  const promoteBtn = view.root.findByProps({ "data-testid": "rsi-exp-promote-7" });
  await act(async () => {
    await promoteBtn.props.onClick();
  });
  assert.deepEqual(transitions[0], { id: 7, status: "CANARY_30", reason: undefined });

  // Rollback requires 2-step inline confirmation
  const rbBtn = view.root.findByProps({ "data-testid": "rsi-exp-rollback-7" });
  await act(async () => {
    rbBtn.props.onClick();
  });
  assert.equal(transitions.length, 1, "First rollback click must only arm confirmation");

  const confirmRbBtn = view.root.findByProps({ "data-testid": "rsi-exp-confirm-rollback-7" });
  await act(async () => {
    await confirmRbBtn.props.onClick();
  });
  assert.equal(transitions.length, 2);
  assert.equal(transitions[1].id, 7);
  assert.equal(transitions[1].status, "ROLLED_BACK");

  // Copy pull command button
  const copyBtn = view.root.findAllByType("button").find((b) => textContent(b.props.children).includes("rsi_cli pull"));
  assert.ok(copyBtn);
  copyBtn.props.onClick();
  assert.equal(copied, true);

  // 4-Stage Flywheel Status Strip renders graceful fallback when overview.flywheel_stages is omitted
  const strip = view.root.findByProps({ "data-testid": "rsi-flywheel-strip" });
  const stripText = textContent(strip).replace(/\s+/g, " ");
  assert.match(stripText, /生产信号采集/);
  assert.match(stripText, /统一分诊与冷却/);
  assert.match(stripText, /反作弊盲测门禁/);
  assert.match(stripText, /灰度放量与自愈/);
  assert.match(stripText, /42 条已评/);
  assert.match(stripText, /1 条待分诊/);
  assert.match(stripText, /1 项放量中/);

  await act(async () => view.unmount());
});

test("RsiLabTab 4-Stage Flywheel Strip reads additive overview.flywheel_stages (object and array forms)", async () => {
  const overviewWithObject = {
    ...SAMPLE_OVERVIEW,
    flywheel_stages: {
      signals: { status: "healthy", metric: "128 脱敏轨迹", summary: "采样覆盖率 100%" },
      triage: { status: "cooldown", metric: "2 域冷却", summary: "RAG 与语音域冷却保护" },
      holdout_gate: { status: "passed", metric: "4/4 盲测通过", summary: "反作弊门禁 0 违规" },
      watchdog: { status: "active", metric: "CANARY 30%", summary: "近 24h 零异常回滚" },
    },
  };

  let view;
  await act(async () => {
    view = create(
      h(RsiLabTab, {
        overview: overviewWithObject,
        loading: false,
        onTransition: async () => {},
        onRefresh: () => {},
        onCopyPullCommand: () => {},
      }),
    );
  });

  const objText = textContent(view.root.findByProps({ "data-testid": "rsi-flywheel-strip" })).replace(/\s+/g, " ");
  assert.match(objText, /128 脱敏轨迹/);
  assert.match(objText, /2 域冷却/);
  assert.match(objText, /4\/4 盲测通过/);
  assert.match(objText, /CANARY 30%/);
  assert.match(objText, /冷却中/);

  const overviewWithArray = {
    ...SAMPLE_OVERVIEW,
    flywheel_stages: [
      { key: "signals", status: "tripped", metric: "熔断暂停", detail: "日令牌已达上限" },
      { key: "triage", status: "idle", metric: "0 待分诊", detail: "无新增低分" },
      { key: "holdout_gate", status: "warning", metric: "待复测", detail: "存在 1 项待确认" },
      { key: "watchdog", status: "healthy", metric: "0 异常", detail: "灰度稳定" },
    ],
  };

  await act(async () => {
    view.update(
      h(RsiLabTab, {
        overview: overviewWithArray,
        loading: false,
        onTransition: async () => {},
        onRefresh: () => {},
        onCopyPullCommand: () => {},
      }),
    );
  });

  const arrText = textContent(view.root.findByProps({ "data-testid": "rsi-flywheel-strip" })).replace(/\s+/g, " ");
  assert.match(arrText, /熔断暂停/);
  assert.match(arrText, /已熔断/);
  assert.match(arrText, /待复测/);
  assert.match(arrText, /0 异常/);

  await act(async () => view.unmount());
});
