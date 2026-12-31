import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import DevTelemetryPage from "../src/interview/dev/DevTelemetryPage.tsx";

const DEV_CSS_PATH = new URL("../src/interview/dev/devTelemetry.css", import.meta.url);

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (typeof node === "object" && "children" in node) return textContent(node.children);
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

function setupBrowser() {
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
  };
  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const nav = { language: "zh-CN", languages: ["zh-CN"], clipboard: { writeText: async () => {} } };
  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: nav,
    location: { origin: "https://interview-buddy.com", pathname: "/dev/telemetry" },
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
  });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "navigator", { value: nav, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: {
      activeElement: null,
      documentElement: { lang: "zh-CN", dataset: { theme: "light" } },
      querySelector: () => null,
    },
    configurable: true,
    writable: true,
  });
  return () => {
    for (const [key, desc] of Object.entries(prev)) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  };
}

function sampleHarnessPayload() {
  return {
    generated_at: "2026-12-30T00:00:00Z",
    window_days: 14,
    health_bar: {
      db_ok: true,
      worker: { alive: true, age_seconds: 8 },
      edge_fleet: { online_devices: 2, avg_rtt_ms: 41, pending_rpcs: 0 },
      judge: { configured: true, tripped: false, model: "deepseek-chat" },
      storage: { total_mb: 12.4, top_table: "trace_spans", top_table_pct: 48.2 },
      active_alerts: 0,
      process_rss_mb: 312.5,
    },
    north_star: {
      slo: {
        total_turns: 25,
        effective_successful_turns: 23,
        effective_turn_success_rate_pct: 92.0,
        study_chat_cost_cny: 1.25,
        cost_per_successful_turn_cny: 0.054,
        failure_breakdown: { failed_or_interrupted: 1, fuse_or_loop_truncated: 1, unhealed_tool_error: 0, low_judge_score: 0 },
      },
      cache: {
        effective_cache_hit_rate: 0.785,
        raw_cache_hit_rate: 0.62,
        cache_savings_cny: 0.42,
        prefix_break_zones: { z1_system_or_tools: 1, z2_epoch_compacted: 2, z3_shrink_refit: 0 },
        warm_cache_calls: 20,
      },
      stream: { ttft_p50_ms: 320, ttft_p95_ms: 780, avg_output_tps: 46.2, reasoning_token_share_pct: 14.5 },
      tools: { total_calls: 64, actionable_errors: 2, expected_guard_blocks: 3, self_healed_errors: 1, duplicate_call_rate: 3.1, retry_waste_tokens: 1850 },
      zero_progress_loop_rate_pct: 4.0,
    },
    tool_triage: {
      stats: {},
      expected_guard_hidden_count: 3,
      clusters: [
        {
          fingerprint: "fp-1",
          tool_target: "code_read_slices",
          error_code: "INVALID_CODE_PATH",
          error_family: "contract_friction",
          occurrence_count: 2,
          affected_workspace_count: 1,
          self_healed_count: 1,
          self_heal_rate: 50.0,
          p95_elapsed_ms: 142,
          validation_fields: ["path"],
          models: [{ model: "deepseek-chat", cluster_errors: 2, target_calls: 10, target_first_pass_rate: 80.0 }],
          sample_trace_codes: ["TR-8F2A91"],
          sample_result_preview: "Path outside authorized root",
          last_seen_at: "2026-12-30T00:00:00Z",
        },
      ],
      mcp_breakers: [{ name: "mcp_evidence:1", state: "CLOSED", failure_count: 0, failure_threshold: 3 }],
    },
    context_and_routing: {
      cache: { effective_cache_hit_rate: 0.785, prefix_break_zones: { z1_system_or_tools: 1 }, cache_savings_cny: 0.42 },
      break_samples: [
        {
          metric_id: 1,
          zone: "z1_system_or_tools",
          model: "deepseek-chat",
          expected_cacheable_tokens: 6000,
          cached_tokens: 1200,
          lost_cache_tokens: 4800,
          cache_hit_rate: 0.2,
          trace_ref: "TR-8F2A91",
          created_at: "2026-12-30T00:00:00Z",
        },
      ],
      self_heal: { context_shrink_rate_pct: 4.0, observation_mask_rate_pct: 8.0, tool_headroom_prune_rate_pct: 0.0 },
      routing: {
        total_calls: 25,
        fast_rule_calls: 21,
        clarification_calls: 1,
        llm_fallback_calls: 4,
        p95_ms: 18,
        low_conf_count: 1,
        low_conf_samples: [{ id: 1, headline: "路由澄清 · coach:explain", confidence: 0.41, chosen_route: "coach:explain", trace_ref: "TR-8F2A91", created_at: "2026-12-30T00:00:00Z" }],
      },
    },
    turn_fuse_and_subagents: {
      trajectory: {
        turn_outcomes: { turns: 25, fuse_interruption_rate: 4.0, stop_reason_buckets: { completed: 24, zero_progress_loop: 1 } },
        subagents: { calls: 4, p95_queue_wait_ms: 120, reserve_trigger_rate: 0, avg_cache_hit_rate: 0.81 },
      },
      samples: [],
      checkpoints: { COMPLETED: 24, INTERRUPTED: 1 },
    },
  };
}

test("devTelemetry.css uses Warm Xuan-Paper Day & Pine-Soot Night tokens (zero dark-only neon slate or backdrop-filter)", async () => {
  const css = await readFile(DEV_CSS_PATH, "utf8");
  assert.doesNotMatch(css, /#0b0e14|#6366f1|#818cf8/i);
  assert.doesNotMatch(css, /backdrop-filter\s*:/i);
  assert.match(css, /#f6f3ec/i);
  assert.match(css, /#141311/i);
  assert.match(css, /data-dev-theme="dark"/);
});

test("Plan 3 DevTelemetryPage supports Day/Night toggle, lazy 5-tab loads, Global Slide-Over Drawer, RSI Meta-Eval & Feedback Triage", async () => {
  const cleanup = setupBrowser();
  const requested = [];
  const harnessQueries = [];
  const createdExps = [];
  const patchedFeedbacks = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (init.method || "GET").toUpperCase();
    requested.push(`${method} ${u.pathname}`);
    if (u.pathname.endsWith("/ops/harness/triage")) {
      harnessQueries.push(u);
      return Response.json(sampleHarnessPayload());
    }
    if (u.pathname.endsWith("/ops/traces/TR-8F2A91")) {
      return Response.json({
        id: 77,
        short_code: "TR-8F2A91",
        otel_trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
        title: "MVCC 幻读深挖",
        duration_ms: 1420,
        spans: [{ id: 1, name: "tool.code_read_slices", status: "ERROR", duration_ms: 118, offset_ms: 0, depth: 0, attributes: {} }],
        prompt_assembly_snapshot: {
          layer0_blocks: [{ kind: "system_prompt", label: "系统主提示词", tokens: 1240 }],
          layer1_injected: [{ kind: "memory", label: "核心档案", tokens: 280 }],
          layer2_tool_pulls: [{ tool: "code_read_slices", status: "error", round: 1, elapsed_ms: 118 }],
          skipped_blocks: [{ kind: "history", label: "旧轮工具返回", reason: "masked", saved_tokens: 420 }],
        },
        four_zone_rounds: [{ round: 1, model: "deepseek-chat", prefix_break_zone: "z1_system_or_tools", z1_sha: "aaaa1111", cache_hit_rate: 0.2 }],
        context_flags: { shrink_applied: false, observation_masked: true, headroom_pruned: false },
        linked_trajectory_id: 12,
      });
    }
    if (u.pathname.endsWith("/ops/metrics/summary")) {
      return Response.json({
        feedback: {
          total: 10,
          up: 8,
          down: 2,
          positive_rate: 80.0,
          top_reason_tags: [],
          implicit_negative: { "chat.regenerate": 1 },
          implicit_rates_pct: { regenerate_rate_pct: 4.0, early_stop_rate_pct: 8.0, quick_reask_rate_pct: 12.0, mock_abandon_rate_pct: 5.0 },
        },
      });
    }
    if (u.pathname.endsWith("/ops/rsi/overview")) {
      return Response.json({
        generated_at: "2026-12-30T00:00:00Z",
        window_days: 14,
        online_judge: {
          total_evaluated: 18,
          avg_overall_score: 4.35,
          dimension_averages: { correctness: 4.4, faithfulness: 4.3 },
          by_kind: {},
          same_family_ratio: 0,
          top_failure_tags: [],
          daily_trend: [],
          queue_by_status: { COMPLETED: 18, SKIPPED_NO_KEY: 2 },
          safety_fuse: { tripped: false, reason: null, hourly_calls: 4, hourly_max_calls: 200, daily_tokens: 125000, daily_max_tokens: 2000000, judge_configured: true, judge_source: "env_judge", skipped_no_key_jobs: 2 },
        },
        meta_eval: {
          matched_pairs: 10,
          agreed_count: 8,
          agreement_rate_pct: 80.0,
          judge_blindspot_count: 1,
          judge_blindspot_rate_pct: 10.0,
          blindspot_samples: [{ message_id: 901, reason_tag: "inaccurate", judge_score: 4.6, judge_model: "deepseek-chat", trace_ref: "TR-8F2A91" }],
          false_alarm_count: 1,
          false_alarm_rate_pct: 10.0,
          score_distribution: { sample_count: 18, mean: 4.35, stddev: 0.42, p10: 3.8, p50: 4.4, p90: 4.9 },
        },
        implicit_feedback: { study_turns: 25, regenerate_rate_pct: 4.0, early_stop_rate_pct: 8.0, quick_reask_rate_pct: 12.0, mock_abandon_rate_pct: 5.0 },
        experiments: [],
        low_score_evals: [],
      });
    }
    if (u.pathname.endsWith("/ops/rsi/ledger")) {
      return Response.json({
        exists: true,
        total: 2,
        summary: { total: 2, keep: 1, discarded: 0, rolled_back: 1, cooldown_domains: 1 },
        domain_cooldowns: [
          { domain: "rag", total_runs: 1, keep_count: 1, last_run_id: "20261213-01", last_verdict: "KEEP", in_cooldown: false },
          { domain: "voice", total_runs: 1, keep_count: 0, last_run_id: "20261213-02", last_verdict: "ROLLED_BACK", in_cooldown: true },
        ],
        runs: [{ run_id: "20261213-02", target_domain: "voice", verdict: "ROLLED_BACK", hypothesis: "Tune voice rubric timeout", notes: "TTFT +12% rollback" }],
      });
    }
    if (u.pathname.endsWith("/ops/rsi/experiments") && method === "POST") {
      const body = JSON.parse(init.body);
      createdExps.push(body);
      return Response.json({ id: 99, ...body, status: "DRAFT", traffic_pct: 0, comparison: null }, { status: 201 });
    }
    if (u.pathname.endsWith("/ops/eval/feedback-snapshots") && method === "GET") {
      return Response.json({
        items: [
          { id: 301, workspace_id: 1, is_eval: false, source_kind: "exam_ambiguity", session_id: null, message_id: null, trace_id: null, route: "/exam/12/report", viewport: "1440x900", reason_tag: "ambiguous_rubric", note: "Q3 rubric wording ambiguous", context_summary: {}, linked_ticket_id: null, status: "NEW", created_at: "2026-12-30T00:00:00Z" },
        ],
      });
    }
    if (u.pathname.endsWith("/ops/eval/feedback-snapshots/301") && method === "PATCH") {
      const body = JSON.parse(init.body);
      patchedFeedbacks.push(body);
      return Response.json({ id: 301, status: body.status, resolved_note: body.resolved_note });
    }
    return Response.json({});
  };

  const router = createMemoryRouter([{ path: "/dev/telemetry", element: h(DevTelemetryPage) }], {
    initialEntries: ["/dev/telemetry"],
  });

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 30));
    });

    // 1. Lazy loading: Cognitive / Stability / RSI / Feedback endpoints MUST NOT fire on initial Harness load
    assert.equal(requested.some((r) => r.includes("/ops/cognitive/")), false);
    assert.equal(requested.some((r) => r.includes("/ops/system/")), false);
    assert.equal(requested.some((r) => r.includes("/ops/rsi/")), false);
    assert.equal(requested.some((r) => r.includes("/feedback-snapshots")), false);

    // 2. Harness Triage North Star & health bar render real telemetry
    const overviewText = textContent(view.root.findByProps({ "data-testid": "dev-view-overview" }));
    assert.match(overviewText, /92\.0%/);
    assert.match(overviewText, /78\.5%/);
    assert.match(overviewText, /Edge WSS\s+2\s+台/);
    assert.match(overviewText, /code_read_slices/);

    // 2a. Model filter triggers re-fetch of /ops/harness/triage with model param
    await act(async () => {
      view.root.findByProps({ "aria-label": "按模型筛选" }).props.onChange({ target: { value: "deepseek-chat" } });
      await new Promise((r) => setTimeout(r, 20));
    });
    const lastHarnessQuery = harnessQueries.at(-1);
    assert.equal(lastHarnessQuery.searchParams.get("model"), "deepseek-chat");
    assert.equal(lastHarnessQuery.searchParams.get("days"), "14");

    // 2b. Clicking a tool cluster row opens Global Opaque Slide-Over Trace Drawer
    const clusterRow = view.root.findAllByType("tr").find((r) => String(r.props.className || "").includes("is-clickable"));
    assert.ok(clusterRow, "Clickable tool cluster row with trace_ref must exist");
    await act(async () => {
      clusterRow.props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.ok(requested.some((r) => r.includes("/ops/traces/TR-8F2A91")));
    const drawer = view.root.findByProps({ "data-testid": "dev-inline-otel-drawer" });
    const drawerText = textContent(drawer);
    assert.match(drawerText, /MVCC 幻读深挖/);
    assert.match(drawerText, /系统主提示词/);
    assert.match(drawerText, /code_read_slices/);
    assert.doesNotMatch(drawerText, /\[object Object\]/);
    await act(async () => {
      view.root.findByProps({ "data-testid": "drawer-close-btn" }).props.onClick();
    });

    // 3. Day/Night editorial theme toggle works
    const shell = view.root.findByProps({ "data-testid": "dev-telemetry-page" });
    assert.equal(shell.props["data-dev-theme"], "light");
    await act(async () => {
      view.root.findByProps({ "data-testid": "dev-theme-toggle" }).props.onClick();
    });
    assert.equal(view.root.findByProps({ "data-testid": "dev-telemetry-page" }).props["data-dev-theme"], "dark");

    // 4. Switch to Tab 5 RSI -> loads overview + ledger + meta-eval + blindspot + absorbed feedback triage
    await act(async () => {
      view.root.findByProps({ "data-testid": "dev-tab-rsi" }).props.onClick();
      await new Promise((r) => setTimeout(r, 30));
    });
    const rsiText = textContent(view.root.findByProps({ "data-testid": "dev-view-rsi" }));
    assert.match(rsiText, /125\.0k\s*\/\s*2\.00M\s*tok/);
    assert.match(rsiText, /无Key跳过\s*2/);
    assert.match(rsiText, /冷却中/);
    assert.match(rsiText, /已回滚/);
    assert.match(rsiText, /发现\s+1\s+例\s+Judge\s+盲区/);
    assert.match(rsiText, /5\.0%/);
    assert.match(rsiText, /20261213-02/);
    assert.doesNotMatch(rsiText, /DISCARDED|ROLLED_BACK|DEV_ONLY|零用户延迟/);

    // Clicking Judge Blindspot opens Global Trace Drawer
    await act(async () => {
      view.root.findByProps({ "data-testid": "rsi-blindspot-901" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.ok(view.root.findByProps({ "data-testid": "dev-inline-otel-drawer" }));
    await act(async () => {
      view.root.findByProps({ "data-testid": "drawer-close-btn" }).props.onClick();
    });

    // Create Tier 1 experiment
    await act(async () => {
      view.root.findByProps({ "data-testid": "rsi-open-create-btn" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "rsi-create-slug" }).props.onChange({ target: { value: "exp-voice-v3" } });
      view.root.findByProps({ "data-testid": "rsi-create-domain" }).props.onChange({ target: { value: "voice" } });
      view.root.findByProps({ "data-testid": "rsi-create-hypothesis" }).props.onChange({ target: { value: "Shorten voice report prompt to reduce TTFT" } });
    });
    await act(async () => {
      await view.root.findByProps({ "data-testid": "rsi-create-form" }).props.onSubmit({ preventDefault() {} });
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(createdExps.length, 1);
    assert.equal(createdExps[0].slug, "exp-voice-v3");

    // Feedback Triage absorbed inside Tab 5 RSI
    const triageText = textContent(view.root.findByProps({ "data-testid": "dev-feedback-triage" }));
    assert.match(triageText, /题目歧义/);
    assert.match(triageText, /Q3 rubric wording ambiguous/);

    await act(async () => {
      await view.root.findByProps({ "data-testid": "dev-feedback-resolve-301" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(patchedFeedbacks.length, 1);
    assert.equal(patchedFeedbacks[0].status, "RESOLVED");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    cleanup();
  }
});

test("feedback triage removes handled rows from the open filter and ignores late lists", async (t) => {
  const cleanup = setupBrowser();
  t.after(cleanup);
  const rows = Array.from({ length: 21 }, (_, index) => 301 + index).map((id) => ({
    id,
    status: "NEW",
    note: "待核对 " + id,
    route: "/exam",
    source_kind: "global_feedback",
    created_at: "2026-12-30T00:00:00Z",
  }));
  const writes = [];
  let deferList;
  let failList = false;
  let rsiOverviewCalls = 0;
  globalThis.fetch = async (url, init = {}) => {
    const u = new URL(String(url), "http://localhost");
    if (u.pathname.endsWith("/ops/harness/triage")) return Response.json(sampleHarnessPayload());
    if (u.pathname.endsWith("/ops/rsi/overview")) {
      rsiOverviewCalls++;
      return Response.json({ online_judge: { total_evaluated: 0, safety_fuse: {} }, experiments: [], low_score_evals: [] });
    }
    if (u.pathname.endsWith("/ops/rsi/ledger")) return Response.json({ exists: false, total: 0, runs: [], domain_cooldowns: [] });
    if (u.pathname.endsWith("/ops/eval/feedback-snapshots")) {
      if (failList) throw new Error("offline");
      const status = u.searchParams.get("status");
      const res = Response.json({ items: rows.filter((row) => status === "all" || row.status === status) });
      if (deferList) await deferList;
      return res;
    }
    if (init.method === "PATCH" && u.pathname.includes("/ops/eval/feedback-snapshots/")) {
      const row = rows.find((r) => r.id === Number(u.pathname.split("/").at(-1)));
      row.status = JSON.parse(init.body).status;
      writes.push([row.id, row.status]);
      return Response.json(row);
    }
    return Response.json({ items: [] });
  };
  const router = createMemoryRouter([{ path: "/dev/telemetry", element: h(DevTelemetryPage) }], {
    initialEntries: ["/dev/telemetry"],
  });
  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });
    const byId = (id) => view.root.findByProps({ "data-testid": id });
    const body = () => textContent(byId("dev-feedback-triage"));
    const filter = async (value) => {
      await act(async () => {
        view.root.findByProps({ "aria-label": "筛选反馈状态" }).props.onChange({ target: { value } });
        await new Promise((r) => setTimeout(r, 15));
      });
    };
    const click = async (id) =>
      act(async () => {
        byId(id).props.onClick();
        await new Promise((r) => setTimeout(r, 15));
      });
    await click("dev-tab-rsi");
    assert.match(body(), /待核对 301/);
    assert.match(body(), /待核对 321/, "all fetched rows must be reachable");
    await click("dev-feedback-resolve-301");
    assert.doesNotMatch(body(), /待核对 301/);
    assert.match(body(), /待核对 302/);
    await click("dev-feedback-dismiss-302");
    assert.doesNotMatch(body(), /待核对 302/);
    assert.deepEqual(writes, [[301, "RESOLVED"], [302, "DISMISSED"]]);

    let release;
    deferList = new Promise((resolve) => {
      release = resolve;
    });
    await filter("RESOLVED");
    deferList = null;
    await filter("DISMISSED");
    assert.match(body(), /待核对 302/);
    await act(async () => {
      release();
      await new Promise((r) => setTimeout(r, 15));
    });
    assert.match(body(), /待核对 302/);
    assert.doesNotMatch(body(), /待核对 301/);

    failList = true;
    await filter("NEW");
    assert.doesNotMatch(body(), /待核对|暂无用户反馈/);
    assert.match(body(), /反馈.*失败/);
    failList = false;
    await act(async () => {
      byId("dev-feedback-triage")
        .findAllByType("button")
        .find((b) => textContent(b) === "刷新反馈")
        .props.onClick();
      await new Promise((r) => setTimeout(r, 15));
    });
    assert.match(body(), /待核对 321/);
    assert.doesNotMatch(body(), /待核对 30[12]/);
    await filter("all");
    assert.match(body(), /待核对 301/);
    assert.match(body(), /待核对 302/);
    assert.equal(rsiOverviewCalls, 1, "feedback-only filter/refresh must not repeat RSI overview requests");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
  }
});

test("devTelemetry.css gives mobile cp-dev-chip-toggle a 44px ::after hit extender and keeps sub-tabs single-line scrollable", async () => {
  const css = await readFile(DEV_CSS_PATH, "utf8");
  const mobileIdx = css.indexOf("@media (max-width: 768px)");
  assert.ok(mobileIdx >= 0, "expected @media (max-width: 768px) block");
  const compact = css.slice(mobileIdx);

  // Chip toggle must stay position: relative with a >= 44px vertical ::after extender and safe inline inset
  assert.match(css, /\.cp-dev-chip-toggle\s*\{[^}]*position:\s*relative/s);
  assert.match(compact, /\.cp-dev-chip-toggle::after\s*\{[^}]*content:\s*""[^}]*position:\s*absolute[^}]*min-height:\s*44px/s);
  assert.match(compact, /\.cp-dev-chip-toggle::after\s*\{[^}]*inset-inline:\s*0/s);

  // Harness sub-tab strip must stay single-line horizontally scrollable with nowrap buttons
  assert.match(
    compact,
    /\.cp-dev-seg-group\s*\{[^}]*flex-wrap:\s*nowrap[^}]*overflow-x:\s*auto[^}]*scrollbar-width:\s*none/s,
  );
  assert.match(compact, /\.cp-dev-seg-btn\s*\{[^}]*flex:\s*0\s+0\s+auto[^}]*white-space:\s*nowrap/s);

  // Harness KPI cells must expose atomic sub-metric flex wrapping and tag inline-block rules
  assert.match(css, /\.cp-dev-kpi-cell\s+\.cp-dev-kpi-label\s*\{[^}]*display:\s*flex[^}]*flex-wrap:\s*wrap/s);
  assert.match(css, /\.cp-dev-kpi-tag\s*\{[^}]*display:\s*inline-block/s);
  assert.match(css, /\.cp-dev-kpi-cell\s+\.cp-dev-kpi-sub\s*\{[^}]*flex-wrap:\s*wrap/s);
  assert.match(css, /\.cp-dev-kpi-pair\s*\{[^}]*display:\s*inline-flex/s);
  assert.match(compact, /\.cp-dev-kpi-cell\s+\.cp-dev-kpi-label\s*\{[^}]*flex-direction:\s*column/s);
  assert.match(compact, /\.cp-dev-kpi-cell\s+\.cp-dev-kpi-sub\s*>\s*\.cp-dev-kpi-sep\.is-desktop\s*\{[^}]*display:\s*none/s);
});

