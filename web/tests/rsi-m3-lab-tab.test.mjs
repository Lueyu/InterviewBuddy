import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { RsiLabTab } from "../src/interview/dev/RsiLabTab.tsx";

const DEV_CSS_PATH = new URL("../src/interview/dev/devTelemetry.css", import.meta.url);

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
  assert.match(allText, /幻觉编造/);
  assert.match(allText, /对照组/);
  assert.doesNotMatch(allText, /msg:501|\bhallucination\b/);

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

  // Healthy fuse badge stays visually quiet (no bright green pill or dot)
  const fuseBadge = view.root.findByProps({ "data-testid": "rsi-fuse-badge" });
  assert.match(fuseBadge.props.className, /\bis-quiet\b/);
  assert.doesNotMatch(fuseBadge.props.className, /\bis-ok\b/);
  assert.equal(
    fuseBadge.findAll((n) => typeof n.type === "string" && String(n.props.className || "").includes("cp-dev-dot")).length,
    0,
  );

  await act(async () => view.unmount());
});

test("RsiLabTab 4-Stage Flywheel Strip reads exact Phase 2 overview.flywheel_stages contract and escalates alerts", async () => {
  const healthyOverview = {
    ...SAMPLE_OVERVIEW,
    flywheel_stages: {
      stage1_signals: {
        window_24h: { judge_bad_cases: 2, tool_error_clusters: 1, system_error_clusters: 0, open_user_feedback: 1 },
        window_7d: { judge_bad_cases: 9, tool_error_clusters: 3, system_error_clusters: 1, open_user_feedback: 4 },
        open_user_feedback_total: 5,
      },
      stage2_triage: {
        active_cooldown_domains: ["voice"],
        cooldown_details: { voice: "2026-12-21T00:00:00Z" },
        eligible_top_tracks: [
          { track: "rag", label: "检索重排", ship_policy: "canary", candidates_7d: 4, eligible: true },
          { track: "voice", label: "语音模拟面", ship_policy: "soak", candidates_7d: 2, eligible: false },
        ],
        daily_budget_cap_cny: 30,
        daily_budget_spent_cny: 4.5,
        daily_budget_remaining_cny: 25.5,
      },
      stage3_gates: {
        ledger_exists: true,
        total_runs: 6,
        keep_count: 5,
        discard_count: 0,
        rollback_count: 1,
        recent_runs: [],
        blind_holdout: { verified: false, status: "MISSING_ON_RUNTIME", manifest_present: false, reason: "blind holdout absent on prod runtime" },
        tier3_evolution_fused_off: true,
      },
      stage4_rollout: {
        active_experiments_count: 1,
        active_experiments: [],
        by_status: { CANARY_10: 1 },
        soak_stage: "CANARY_10",
        watchdog_status: "HEALTHY",
        watchdog_reasons: [],
        watchdog_warnings: [],
        latest_watchdog_event: {
          id: 14,
          experiment_id: 7,
          action: "check_ok",
          from_status: "CANARY_10",
          to_status: "CANARY_10",
          created_at: "2026-12-19T07:50:00Z",
        },
      },
    },
  };

  let view;
  await act(async () => {
    view = create(
      h(RsiLabTab, {
        overview: healthyOverview,
        loading: false,
        onTransition: async () => {},
        onRefresh: () => {},
        onCopyPullCommand: () => {},
      }),
    );
  });

  const stripText = textContent(view.root.findByProps({ "data-testid": "rsi-flywheel-strip" })).replace(/\s+/g, " ");
  assert.match(stripText, /24h 4 · 7d 17/);
  assert.match(stripText, /待处理反馈 5/);
  assert.match(stripText, /1 域可进化 · 1 域冷却/);
  assert.match(stripText, /含冷却域/);
  assert.match(stripText, /日预算 4\.5 \/ 30 元/);
  assert.doesNotMatch(stripText, /¥|DEV_ONLY|ROLLED_BACK|DISCARDED/);

  // MISSING_ON_RUNTIME -> warn badge
  const stage3 = view.root.findByProps({ "data-testid": "rsi-flywheel-stage-holdout_gate" });
  assert.match(stage3.props.className, /is-warn/);
  assert.match(textContent(stage3), /运行态缺盲测集/);
  assert.match(textContent(stage3), /保留 5 \/ 6 轮/);

  // Stage 2 active_cooldown_domains -> warn
  const stage2 = view.root.findByProps({ "data-testid": "rsi-flywheel-stage-triage" });
  assert.match(stage2.props.className, /is-warn/);

  // Escalation case: HASH_MISMATCH + BREACHED watchdog + exhausted budget
  const breachedOverview = {
    ...SAMPLE_OVERVIEW,
    flywheel_stages: {
      stage1_signals: healthyOverview.flywheel_stages.stage1_signals,
      stage2_triage: {
        ...healthyOverview.flywheel_stages.stage2_triage,
        daily_budget_spent_cny: 30,
        daily_budget_remaining_cny: 0,
      },
      stage3_gates: {
        ...healthyOverview.flywheel_stages.stage3_gates,
        blind_holdout: { verified: false, status: "HASH_MISMATCH", manifest_present: true, reason: "sha256 mismatch on holdout_v2.jsonl" },
      },
      stage4_rollout: {
        ...healthyOverview.flywheel_stages.stage4_rollout,
        soak_stage: "DEV_ONLY",
        watchdog_status: "BREACHED",
        watchdog_reasons: ["error_rate_pp +4.2pp > +2.0pp"],
        watchdog_warnings: [],
      },
    },
  };

  await act(async () => {
    view.update(
      h(RsiLabTab, {
        overview: breachedOverview,
        loading: false,
        onTransition: async () => {},
        onRefresh: () => {},
        onCopyPullCommand: () => {},
      }),
    );
  });

  const stage2Err = view.root.findByProps({ "data-testid": "rsi-flywheel-stage-triage" });
  assert.match(stage2Err.props.className, /is-err/);
  assert.match(textContent(stage2Err), /预算耗尽/);

  const stage3Err = view.root.findByProps({ "data-testid": "rsi-flywheel-stage-holdout_gate" });
  assert.match(stage3Err.props.className, /is-err/);
  assert.match(textContent(stage3Err), /盲测哈希异常/);
  assert.match(textContent(stage3Err), /盲测集 SHA-256 校验不一致/);

  const stage4Err = view.root.findByProps({ "data-testid": "rsi-flywheel-stage-watchdog" });
  assert.match(stage4Err.props.className, /is-err/);
  assert.match(textContent(stage4Err), /触发自愈阻断/);
  assert.match(textContent(stage4Err), /错误率突破护栏阈值 \(\+4\.2pp\)/);
  assert.doesNotMatch(textContent(stage4Err), /DEV_ONLY|error_rate_pp/);

  await act(async () => view.unmount());
});

test("RsiLabTab keeps healthy flywheel & fuse badges quiet, preserves alert dots, and splits 24h/7d metric typography", async () => {
  const allHealthyOverview = {
    ...SAMPLE_OVERVIEW,
    flywheel_stages: {
      stage1_signals: {
        window_24h: { judge_bad_cases: 1, tool_error_clusters: 0, system_error_clusters: 1, open_user_feedback: 0 },
        window_7d: { judge_bad_cases: 2, tool_error_clusters: 0, system_error_clusters: 2, open_user_feedback: 0 },
        open_user_feedback_total: 0,
      },
      stage2_triage: {
        active_cooldown_domains: [],
        cooldown_details: {},
        eligible_top_tracks: [{ track: "rag", label: "检索重排", ship_policy: "canary", candidates_7d: 2, eligible: true }],
        daily_budget_cap_cny: 200,
        daily_budget_spent_cny: 0,
        daily_budget_remaining_cny: 200,
      },
      stage3_gates: {
        ledger_exists: true,
        total_runs: 35,
        keep_count: 34,
        discard_count: 1,
        rollback_count: 0,
        recent_runs: [],
        blind_holdout: { verified: true, status: "VERIFIED", manifest_present: true, reason: null },
        tier3_evolution_fused_off: true,
      },
      stage4_rollout: {
        active_experiments_count: 1,
        active_experiments: [],
        by_status: { CANARY_10: 1 },
        soak_stage: "CANARY_10",
        watchdog_status: "HEALTHY",
        watchdog_reasons: [],
        watchdog_warnings: [],
        latest_watchdog_event: null,
      },
    },
  };

  let view;
  await act(async () => {
    view = create(
      h(RsiLabTab, {
        overview: allHealthyOverview,
        loading: false,
        onTransition: async () => {},
        onRefresh: () => {},
        onCopyPullCommand: () => {},
      }),
    );
  });

  const hasDot = (node) =>
    node.findAll((n) => typeof n.type === "string" && String(n.props.className || "").includes("cp-dev-dot")).length > 0;
  const stagePill = (key) =>
    view.root
      .findByProps({ "data-testid": `rsi-flywheel-stage-${key}` })
      .find((n) => typeof n.type === "string" && String(n.props.className || "").includes("cp-dev-status-pill"));

  for (const key of ["signals", "triage", "holdout_gate", "watchdog"]) {
    const pill = stagePill(key);
    assert.match(pill.props.className, /\bis-quiet\b/, `${key} healthy pill must use is-quiet`);
    assert.doesNotMatch(pill.props.className, /\bis-ok\b/, `${key} healthy pill must not use bright is-ok`);
    assert.equal(hasDot(pill), false, `${key} healthy pill must omit status dot`);
  }

  const stage1 = view.root.findByProps({ "data-testid": "rsi-flywheel-stage-signals" });
  const labels = stage1.findAll((n) => typeof n.type === "string" && String(n.props.className || "").includes("cp-dev-rsi-window-label"));
  const counts = stage1.findAll((n) => typeof n.type === "string" && String(n.props.className || "").includes("cp-dev-rsi-window-count"));
  assert.deepEqual(labels.map((n) => textContent(n).trim()), ["24h", "7d"]);
  assert.deepEqual(counts.map((n) => textContent(n).trim()), ["2", "4"]);

  const fuseBadgeHealthy = view.root.findByProps({ "data-testid": "rsi-fuse-badge" });
  assert.match(fuseBadgeHealthy.props.className, /\bis-quiet\b/);
  assert.equal(hasDot(fuseBadgeHealthy), false);

  // Tripped fuse escalates back to alert pill + dot
  await act(async () => {
    view.update(
      h(RsiLabTab, {
        overview: {
          ...allHealthyOverview,
          online_judge: {
            ...allHealthyOverview.online_judge,
            safety_fuse: { ...allHealthyOverview.online_judge.safety_fuse, tripped: true, reason: "hourly_cap" },
          },
        },
        loading: false,
        onTransition: async () => {},
        onRefresh: () => {},
        onCopyPullCommand: () => {},
      }),
    );
  });
  const fuseBadgeTripped = view.root.findByProps({ "data-testid": "rsi-fuse-badge" });
  assert.match(fuseBadgeTripped.props.className, /\bis-err\b/);
  assert.equal(hasDot(fuseBadgeTripped), true);
  assert.match(stagePill("signals").props.className, /\bis-err\b/);
  assert.equal(hasDot(stagePill("signals")), true);

  // Unconfigured judge key escalates to warn pill + dot
  await act(async () => {
    view.update(
      h(RsiLabTab, {
        overview: {
          ...allHealthyOverview,
          online_judge: {
            ...allHealthyOverview.online_judge,
            safety_fuse: { ...allHealthyOverview.online_judge.safety_fuse, tripped: false, judge_configured: false },
          },
        },
        loading: false,
        onTransition: async () => {},
        onRefresh: () => {},
        onCopyPullCommand: () => {},
      }),
    );
  });
  const fuseBadgeNoKey = view.root.findByProps({ "data-testid": "rsi-fuse-badge" });
  assert.match(fuseBadgeNoKey.props.className, /\bis-warn\b/);
  assert.equal(hasDot(fuseBadgeNoKey), true);
  assert.match(stagePill("signals").props.className, /\bis-warn\b/);
  assert.equal(hasDot(stagePill("signals")), true);

  await act(async () => view.unmount());

  // CSS contract for quiet badge and differentiated 24h/7d metric typography
  const css = await readFile(DEV_CSS_PATH, "utf8");
  assert.match(css, /\.cp-dev-status-pill\.is-quiet\s*\{[^}]*color:\s*var\(--dev-ink-muted\)/s);
  assert.match(css, /\.cp-dev-rsi-window-label\s*\{[^}]*color:\s*var\(--dev-ink-muted\)/s);
  assert.match(css, /\.cp-dev-rsi-window-count\s*\{[^}]*font-weight:\s*700/s);
});
