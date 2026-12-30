import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { getLocale, setLocale } from "../src/i18n.ts";
import CommandPalette from "../src/interview/CommandPalette.tsx";
import { alertStatusTone } from "../src/interview/dev/consoleLabels.ts";
import DevTelemetryPage from "../src/interview/dev/DevTelemetryPage.tsx";
import { RsiLabTab } from "../src/interview/dev/RsiLabTab.tsx";
import { AnnotatedCodeBlock } from "../src/interview/study-pane/AnnotatedCodeBlock.tsx";
import { parseCurriculumMarkdown } from "../src/interview/study-pane/sections.ts";

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join(" ");
  if (typeof node === "object" && "children" in node) return textOf(node.children);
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
  const prevLocale = getLocale();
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
    setLocale(prevLocale);
    for (const [key, desc] of Object.entries(prev)) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  };
}

test("BUG-01: parseCurriculumMarkdown & AnnotatedCodeBlock normalize line/start_line/end_line and survive malformed annotations", () => {
  const md = [
    "## RRF Walkthrough",
    "```code-walkthrough",
    JSON.stringify({
      title: "RRF Merge",
      language: "python",
      code: "def rrf_merge(a, b, k=60):\n    scores = {}\n    for rank, doc in enumerate(a, 1):\n        scores[doc] = scores.get(doc, 0) + 1 / (k + rank)\n    return sorted(scores)",
      annotations: [
        { line: 4, label: "RRF Weight", explanation: "Reciprocal rank weighting" },
        { start_line: 2, end_line: 3, title: "Accumulator", body: "Initialize and iterate" },
        { lines: 1, title: "Signature", body: "Function header" },
        {},
        null,
      ],
    }),
    "```",
  ].join("\n");

  const { segments } = parseCurriculumMarkdown(md);
  const walkthrough = segments.find((s) => s.kind === "code-walkthrough");
  assert.ok(walkthrough);
  assert.equal(walkthrough.spec.annotations.length, 3);
  assert.deepEqual(
    walkthrough.spec.annotations.map((a) => a.lines),
    ["L4", "L2-L3", "L1"],
  );
  assert.equal(walkthrough.spec.annotations[0].title, "RRF Weight");
  assert.equal(walkthrough.spec.annotations[0].body, "Reciprocal rank weighting");

  // Direct render with unnormalized/malformed annotations must never throw or render blank cards / invalid tone classes
  const nullProtoTone = Object.create(null);
  let tr;
  act(() => {
    tr = create(
      h(AnnotatedCodeBlock, {
        spec: {
          title: "Direct Raw",
          language: "python",
          code: "line1\nline2\nline3\nline4",
          annotations: [
            { line: 4, label: "Fourth", explanation: "Line four", tone: {} },
            {},
            [],
            { line: 0, title: "ZeroLine", body: "Invalid line number ignored" },
            { line: -2 },
            { lines: undefined, title: "General Note", body: "Applies to whole snippet", tone: nullProtoTone },
          ],
        },
      }),
    );
  });
  const rendered = textOf(tr.toJSON());
  assert.match(rendered, /L4/);
  assert.match(rendered, /General Note/);
  assert.doesNotMatch(rendered, /\bL0\b/);
  const noteCards = tr.root.findAll(
    (node) => node.type === "button" && String(node.props.className || "").includes("cp-ac-note-card"),
  );
  assert.equal(noteCards.length, 3, "Empty {}, [], and { line: -2 } must be skipped without blank button cards");
  for (const card of noteCards) {
    assert.doesNotMatch(String(card.props.className || ""), /\[object Object\]/);
  }
  tr.unmount();
});

test("BUG-02 helper: alertStatusTone normalizes case/whitespace and never treats empty/UNKNOWN as healthy", () => {
  assert.equal(alertStatusTone("ok"), "is-ok");
  assert.equal(alertStatusTone(" NORMAL "), "is-ok");
  assert.equal(alertStatusTone("HEALTHY"), "is-ok");
  assert.equal(alertStatusTone("alert"), "is-err");
  assert.equal(alertStatusTone(" critical "), "is-err");
  assert.equal(alertStatusTone(" warn "), "is-warn");
  assert.equal(alertStatusTone("WARNING"), "is-warn");
  assert.equal(alertStatusTone("UNKNOWN"), "");
  assert.equal(alertStatusTone("   "), "");
  assert.equal(alertStatusTone(undefined), "");
  assert.equal(alertStatusTone(null), "");
});

test("BUG-02, BUG-05, BUG-06, NEW-BUG-10: DevTelemetryPage alert monitors, exam funnel filtering, keyboard/button trace access, and judge source label", async (t) => {
  const cleanup = setupBrowser();
  t.after(cleanup);
  const requested = [];

  globalThis.fetch = async (url) => {
    const u = new URL(String(url), "http://localhost");
    requested.push(u.pathname);
    if (u.pathname.endsWith("/ops/metrics/summary")) {
      return Response.json({
        generated_at: "2026-12-19T00:00:00Z",
        window_days: 14,
        sample_count: 10,
        business: { users: { total: 10, active_1d: 2, active_7d: 5, active_30d: 8 }, events_total: 40, top_pages: [], top_events: [], regions: [], devices: [], locales: [] },
        agent: {
          calls: 10,
          ok_rate: 100,
          errors: {},
          latency_ms: { p50: 500, p95: 900, p99: 1200, avg: 600 },
          ttft_ms: { p50: 150, p95: 250, count: 10 },
          tokens: { prompt: 2000, completion: 1000, total: 3000 },
          cache_hit_rate: 0.3,
          cost_basis: "token_only",
          finish_reasons: [{ name: "stop", count: 10 }],
          stream_share: 100,
          by_transport: [],
          by_model: [],
        },
        quality: { sessions: 3, messages: 12, assistant: { completed: 6, failed: 0, interrupted: 0, generating: 0 }, failure_rate: 0, retry_rate: 0 },
        engine: { traces: 5, success_rate: 100, spans: 15, span_error_rate: 0 },
        trend: [],
        failure_signals: {},
      });
    }
    if (u.pathname.endsWith("/ops/diagnostics/analytics")) {
      return Response.json({
        generated_at: "2026-12-19T00:00:00Z",
        window_days: 14,
        total_diagnostics: 5,
        categories: { exam_generation: 2, study_chat: 3 },
        user_actions: {},
        available_models: ["deepseek-chat"],
        exam_funnel: {
          total: 4,
          ai_first_pass: 2,
          ai_repair_pass: 1,
          bank_fallback_pass: 1,
          failed: 0,
          first_pass_rate: 50,
          effective_success_rate: 100,
          bank_fallback_rate: 25,
          total_ai_questions: 12,
          total_bank_questions: 2,
          bank_levels: { L1: 2, L2: 0, L3: 0 },
          daily_trend: [],
        },
        top_error_codes: [
          { code: "  USER_FEEDBACK_INACCURATE ", count: 3, pct: 60 },
          { code: "AI_LIVE_GENERATION_INVALID", count: 2, pct: 40 },
        ],
        top_failing_fields: [],
        top_repairs_applied: [],
        finish_reasons: [],
        by_model: [],
        by_prompt_version: [],
        billing_overruns: { count: 0, total_overrun_cny: 0, max_overrun_cny: 0, recent: [] },
        auto_insights: [],
      });
    }
    if (u.pathname.endsWith("/ops/harness/triage")) {
      return Response.json({
        generated_at: "2026-12-30T00:00:00Z",
        window_days: 14,
        health_bar: {
          db_ok: true,
          worker: { alive: true, age_seconds: 3 },
          edge_fleet: { online_devices: 0, avg_rtt_ms: null, pending_rpcs: 0 },
          judge: { configured: true, tripped: false, model: "deepseek-chat" },
          storage: { total_mb: 10, top_table: "trace_spans", top_table_pct: 40 },
          active_alerts: 1,
          process_rss_mb: 256,
        },
        north_star: {
          slo: { total_turns: 4, effective_successful_turns: 4, effective_turn_success_rate_pct: 100, study_chat_cost_cny: 0.1, cost_per_successful_turn_cny: 0.025, failure_breakdown: {} },
          cache: { effective_cache_hit_rate: 0.8, raw_cache_hit_rate: 0.7, cache_savings_cny: 0.05, prefix_break_zones: {}, warm_cache_calls: 4 },
          stream: { ttft_p50_ms: 190, ttft_p95_ms: 320, avg_output_tps: 40, reasoning_token_share_pct: 10 },
          tools: { total_calls: 5, actionable_errors: 1, expected_guard_blocks: 0, self_healed_errors: 1, duplicate_call_rate: 0, retry_waste_tokens: 100 },
          zero_progress_loop_rate_pct: 0,
        },
        tool_triage: {
          stats: {},
          expected_guard_hidden_count: 0,
          clusters: [
            {
              fingerprint: "fp-a11y",
              tool_target: "code_read_slices",
              error_code: "INVALID_CODE_PATH",
              error_family: "contract_friction",
              occurrence_count: 1,
              self_heal_rate: 100,
              p95_elapsed_ms: 120,
              validation_fields: ["path"],
              models: [{ model: "deepseek-chat", cluster_errors: 1, target_calls: 5, target_first_pass_rate: 80 }],
              sample_trace_codes: ["trace-a11y-001"],
              sample_result_preview: "bad path",
            },
          ],
          mcp_breakers: [],
        },
        context_and_routing: {
          cache: { effective_cache_hit_rate: 0.8, prefix_break_zones: {}, cache_savings_cny: 0.05 },
          break_samples: [],
          self_heal: { context_shrink_rate_pct: 0, observation_mask_rate_pct: 0, tool_headroom_prune_rate_pct: 0 },
          routing: { total_calls: 4, fast_rule_calls: 4, llm_fallback_calls: 0, p95_ms: 10, low_conf_count: 0, low_conf_samples: [] },
        },
        turn_fuse_and_subagents: {
          trajectory: { turn_outcomes: { turns: 4, fuse_interruption_rate: 0, stop_reason_buckets: { completed: 4 } }, subagents: { calls: 0 } },
          samples: [],
          checkpoints: {},
        },
      });
    }
    if (u.pathname.endsWith("/ops/system/stability")) {
      return Response.json({
        generated_at: "2026-12-30T00:00:00Z",
        window_days: 14,
        http: { total_requests: 50, count_4xx: 0, count_5xx: 0, count_403: 0, count_429: 0, availability_pct: 100, p95_ms: 80, p99_ms: 120, slowest_routes: [] },
        concurrency: { active_study_turns: 1, global_limit: 12, workspace_limit: 4, peak_active_study_turns: 2, study_capacity_429: 0, rate_limit_429: { read: 0, write: 0, llm: 0 }, active_rate_buckets: 1 },
        database: { pool_size: 10, checked_out: 1, checked_in: 9, overflow: 0, pg_active_conns: 1, pg_idle_conns: 4, lock_waits: 0 },
        host: { process_rss_mb: 240, host_ram_budget_mb: 2048, uptime_seconds: 1200, event_loop_lag: { samples: 10, p50_ms: 1, p95_ms: 3, max_ms: 5 } },
        queues_and_alerts: {
          queues: {},
          worker: { alive: true, age_seconds: 3, last_seen: "2026-12-30T00:00:00Z" },
          alerts: {
            active_firing: 1,
            total_monitors: 7,
            monitors: [
              { monitor: "heartbeat", observation: "ok", incident_state: "NORMAL", reason: "heartbeat_age" },
              { monitor: "queue", observation: "   ", incident_state: "", reason: "monitor_not_observed_or_stale" },
              { monitor: "daily_cost", observation: "NORMAL", incident_state: "NORMAL", reason: "" },
              { monitor: "model_errors", observation: "alert", incident_state: "FIRING", reason: "" },
              { monitor: "backup", observation: "", incident_state: "", reason: "" },
              { monitor: "rsi_judge_fuse", observation: "OK", incident_state: "NORMAL", reason: "" },
              { monitor: "rsi_guardrail", observation: " warn ", incident_state: "WARN", reason: "" },
            ],
          },
        },
        edge_fleet: { online_devices: 0, avg_rtt_ms: null, pending_rpcs: 0, recent_error_count: 0 },
        providers: [],
        mcp_breakers: [],
        storage: { retention_days: 90, total_mb: 10, tables: {} },
        spend_fuse: { spent_cny: 0.1, daily_limit_cny: 40, tripped: false, degraded_features: [] },
        security_guardrails: { degraded_no_llm_count: 0, secret_redacted_count: 0, outbound_blocked_count: 0, budget_blocked_count: 0, http_403_count: 0 },
      });
    }
    if (u.pathname.endsWith("/ops/traces/trace-a11y-001")) {
      return Response.json({
        id: 88,
        short_code: "TR-88",
        otel_trace_id: "trace-a11y-001",
        duration_ms: 820,
        spans: [{ id: 1, name: "gen_ai.chat.completions", status: "OK", duration_ms: 800, offset_ms: 0, depth: 0, attributes: {} }],
      });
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

    // BUG-06: Clickable Harness tool cluster row triggers Global Trace Slide-Over Drawer with keyboard & click support
    const clustersCard = view.root.findByProps({ "data-testid": "harness-tool-clusters-card" });
    const traceRow = clustersCard.findAllByType("tr").find((r) => String(r.props.className || "").includes("is-clickable"));
    assert.ok(traceRow, "Expected clickable trace row");
    await act(async () => {
      traceRow.props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.ok(requested.some((p) => p.endsWith("/ops/traces/trace-a11y-001")));
    assert.ok(view.root.findByProps({ "data-testid": "dev-inline-otel-drawer" }));

    // BUG-02: Alert monitors on Tab 4 Stability resolve `monitor` key + Chinese labels & honest tones, never defaulting missing status to is-ok
    await act(async () => {
      view.root.findByProps({ "data-testid": "dev-tab-stability" }).props.onClick();
      await new Promise((r) => setTimeout(r, 30));
    });
    const healthPill = view.root.findByProps({ "data-testid": "dev-alerts-health-pill" });
    assert.match(String(healthPill.props.className || ""), /\bis-err\b/);
    assert.match(textOf(healthPill), /告警 1/);

    const queuesCard = view.root.findByProps({ "data-testid": "stability-queues-card" });
    const queuesCardText = textOf(queuesCard);
    assert.match(queuesCardText, /心跳存活.*正常/);
    assert.match(queuesCardText, /任务队列.*待观测/);
    assert.match(queuesCardText, /日预算水位.*正常/);
    assert.match(queuesCardText, /模型异常率.*告警/);
    assert.match(queuesCardText, /数据库备份.*待观测/);
    assert.match(queuesCardText, /RSI 评审熔断.*正常/);
    assert.match(queuesCardText, /RSI 灰度护栏.*有警告/);
    assert.doesNotMatch(queuesCardText, /:\s*UNKNOWN|\bUNKNOWN\b/);

    const monitorPills = view.root
      .findByProps({ "data-testid": "dev-alert-monitors" })
      .findAllByType("span");
    const pillClassFor = (prefix) => {
      const found = monitorPills.find((p) => textOf(p).includes(prefix));
      assert.ok(found, `Expected monitor pill containing ${prefix}`);
      return String(found.props.className || "");
    };
    assert.match(pillClassFor("心跳存活"), /\bis-ok\b/, "lowercase ok must map to is-ok");
    assert.match(pillClassFor("日预算水位"), /\bis-ok\b/, "NORMAL must map to is-ok");
    assert.match(pillClassFor("模型异常率"), /\bis-err\b/, "lowercase alert must map to is-err");
    assert.match(pillClassFor("RSI 灰度护栏"), /\bis-warn\b/, "trimmed warn must map to is-warn");
    assert.doesNotMatch(pillClassFor("任务队列"), /\bis-(ok|err|warn)\b/, "whitespace-only status must stay neutral UNKNOWN");
    assert.doesNotMatch(pillClassFor("数据库备份"), /\bis-(ok|err|warn)\b/, "missing status must never default to false-green is-ok");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
  }
});

test("NEW-BUG-10 (part 2): RsiLabTab renders Chinese labels for 4D rubric dimensions instead of raw English keys", async () => {
  let view;
  await act(async () => {
    view = create(
      h(RsiLabTab, {
        overview: {
          generated_at: "2026-12-19T00:00:00Z",
          window_days: 14,
          online_judge: {
            total_evaluated: 12,
            avg_overall_score: 4.35,
            dimension_averages: {
              accuracy: 4.5,
              clarity: 4.2,
              depth: 3.9,
              safety: 4.8,
            },
            by_kind: {},
            same_family_ratio: 0,
            top_failure_tags: [],
            daily_trend: [],
            queue_by_status: { COMPLETED: 12 },
            safety_fuse: {
              tripped: false,
              reason: null,
              hourly_calls: 2,
              hourly_max_calls: 200,
              daily_tokens: 2000,
              daily_max_tokens: 2000000,
              judge_configured: true,
            },
          },
          experiments: [],
          low_score_evals: [],
        },
        loading: false,
        onTransition: async () => {},
        onRefresh: () => {},
        onCopyPullCommand: () => {},
      }),
    );
  });

  const text = textOf(view.toJSON());
  assert.match(text, /准确性/);
  assert.match(text, /清晰度/);
  assert.match(text, /深度/);
  assert.match(text, /安全性/);
  assert.doesNotMatch(text, /\b(accuracy|clarity|depth|safety)\b/i);
  await act(async () => view.unmount());
});

test("BUG-03: CommandPalette includes /library quick command and matches 伴学对话 without EN CJK leaks", async (t) => {
  const cleanup = setupBrowser();
  t.after(cleanup);
  globalThis.fetch = async () => Response.json({ items: [] });

  setLocale("zh-CN");
  const router = createMemoryRouter(
    [
      {
        path: "*",
        element: h(CommandPalette, {
          open: true,
          onClose: () => {},
          onOpenMemory: () => {},
          onToggleTheme: () => {},
          dark: false,
        }),
      },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });

    const input = () => view.root.findByProps({ role: "combobox" });
    const options = () => view.root.findAllByProps({ role: "option" });

    // Search "资料库" -> finds /library command with deduplicated meta and navigates
    await act(async () => {
      input().props.onChange({ target: { value: "资料库" } });
      await new Promise((r) => setTimeout(r, 15));
    });
    const libOption = options().find((o) => textOf(o).includes("资料库与题库"));
    assert.ok(libOption);
    assert.equal(textOf(libOption).match(/资料库与题库/g)?.length ?? 0, 1, "Meta label must not duplicate title");
    await act(async () => {
      input().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
    });
    assert.equal(router.state.location.pathname, "/library");

    // Search "伴学对话" -> matches cmd-new-chat
    await act(async () => {
      input().props.onChange({ target: { value: "伴学对话" } });
      await new Promise((r) => setTimeout(r, 15));
    });
    assert.ok(options().some((o) => textOf(o).includes("新建对话")));

    // English mode has zero CJK leak
    await act(async () => {
      setLocale("en");
      input().props.onChange({ target: { value: "library" } });
      await new Promise((r) => setTimeout(r, 15));
    });
    const enText = options().map((o) => textOf(o)).join(" ");
    assert.match(enText, /Library/i);
    assert.equal(/[\u4e00-\u9fff]/.test(enText), false, `EN CommandPalette leaked CJK: ${enText}`);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
  }
});

test("BUG-04, NEW-BUG-07, NEW-BUG-08, NEW-BUG-09: CSS wrapping & CodeEditor lineWrapping regressions", async () => {
  const examCss = await readFile(new URL("../src/interview/exam/exam.css", import.meta.url), "utf8");
  const chatCss = await readFile(new URL("../src/interview/chat/chat.css", import.meta.url), "utf8");
  const devCss = await readFile(new URL("../src/interview/dev/devTelemetry.css", import.meta.url), "utf8");
  const codeEditorTsx = await readFile(new URL("../src/interview/exam/CodeEditor.tsx", import.meta.url), "utf8");

  // BUG-04: Both code diff panes wrap long lines on desktop
  assert.match(
    examCss,
    /\.cp-code-diff-pane\s+pre,\s*\r?\n\.cp-code-diff-single\s*\{[^}]*white-space:\s*pre-wrap;[^}]*overflow-wrap:\s*anywhere;/,
    "Both .cp-code-diff-pane pre panes must wrap long lines",
  );

  // NEW-BUG-07: Split-pane reply container resets .ia-minimal-more-wrap margin-inline-start to 0 & anchors menu inward on non-mobile
  assert.match(
    chatCss,
    /@container\s+reply\s*\(max-width:\s*44rem\)\s*\{[\s\S]*?\.ia-minimal-more-wrap\s*\{[^}]*margin-inline-start:\s*0;[\s\S]*?\.ia-minimal-reply-footer:not\(\[data-mobile\]\)\s+\.ia-minimal-more-menu\s*\{[^}]*left:\s*0;[^}]*right:\s*auto;/,
    "@container reply (max-width: 44rem) must reset .ia-minimal-more-wrap margin-inline-start: 0 and anchor non-mobile menu inward",
  );

  // NEW-BUG-08: Dev telemetry tag chips inside pill rows wrap cleanly without splitting strong labels
  assert.match(
    devCss,
    /\.cp-dev-pill-row\s+\.cp-dev-tag-chip\s*\{[^}]*flex-wrap:\s*wrap;[^}]*overflow-wrap:\s*anywhere;/,
    ".cp-dev-pill-row .cp-dev-tag-chip must enable flex-wrap: wrap and overflow-wrap: anywhere",
  );
  assert.match(
    devCss,
    /\.cp-dev-pill-row\s+\.cp-dev-tag-chip\s+strong\s*\{[^}]*white-space:\s*nowrap;/,
    ".cp-dev-pill-row .cp-dev-tag-chip strong must keep transport label intact",
  );

  // NEW-BUG-09: CodeEditor enables EditorView.lineWrapping
  assert.match(
    codeEditorTsx,
    /EditorView\.lineWrapping/,
    "CodeEditor must include EditorView.lineWrapping in CodeMirror extensions",
  );
});
