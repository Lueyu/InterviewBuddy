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

test("devTelemetry.css uses Warm Xuan-Paper Day & Pine-Soot Night tokens (zero dark-only neon slate or backdrop-filter)", async () => {
  const css = await readFile(DEV_CSS_PATH, "utf8");
  assert.doesNotMatch(css, /#0b0e14|#6366f1|#818cf8/i);
  assert.doesNotMatch(css, /backdrop-filter\s*:/i);
  assert.match(css, /#f6f3ec/i);
  assert.match(css, /#141311/i);
  assert.match(css, /data-dev-theme="dark"/);
});

test("Rebuilt DevTelemetryPage supports Day/Night toggle, lazy tab loads, real DAU/HTTP/Transport/Edge Fleet, RSI Ledger & Create, and Feedback Triage", async () => {
  const cleanup = setupBrowser();
  const requested = [];
  const overviewQueries = [];
  const createdExps = [];
  const patchedFeedbacks = [];

  globalThis.fetch = async (url, init = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (init.method || "GET").toUpperCase();
    requested.push(`${method} ${u.pathname}`);
    if (u.pathname.includes("/ops/metrics/")) overviewQueries.push(u);

    if (u.pathname.endsWith("/ops/metrics/summary")) {
      return Response.json({
        generated_at: "2026-12-14T00:00:00Z",
        window_days: 14,
        sample_count: 25,
        business: {
          users: { total: 42, active_1d: 5, active_7d: 14, active_30d: 31 },
          events_total: 320,
          top_pages: [],
          top_events: [],
          regions: [],
          devices: [],
          locales: [],
        },
        agent: {
          calls: 25,
          ok_rate: 96.0,
          errors: {},
          latency_ms: { p50: 1100, p95: 3200, p99: 4500, avg: 1500 },
          ttft_ms: { p50: 320, p95: 780, count: 15 },
          tokens: { prompt: 30000, completion: 15000, total: 45000 },
          cache_hit_rate: 0.42,
          cost_basis: "token_only",
          finish_reasons: [{ name: "stop", count: 25 }],
          stream_share: 92.0,
          by_transport: [
            { transport: "browser_local", calls: 18, errors: 0, ok_rate: 100.0, avg_ms: 1400, p95_ttft_ms: 650, tokens: 32000, avg_tokens: 1777, cache_hit_rate: 0.45 },
            { transport: "edge_daemon", calls: 7, errors: 1, ok_rate: 85.7, avg_ms: 1800, p95_ttft_ms: 910, tokens: 13000, avg_tokens: 1857, cache_hit_rate: 0.32 },
          ],
          by_model: [
            { model: "deepseek-chat", calls: 18, errors: 0, avg_ms: 1400, p95_ttft_ms: 650, tokens: 32000, avg_tokens: 1777, cache_hit_rate: 0.45, primary_transport: "browser_local" },
          ],
        },
        quality: { sessions: 8, messages: 40, assistant: { completed: 24, failed: 1, interrupted: 0, generating: 0 }, failure_rate: 4.0, retry_rate: 0 },
        engine: { traces: 12, success_rate: 95.0, spans: 48, span_error_rate: 2.1 },
        trend: [],
        failure_signals: {},
      });
    }
    if (u.pathname.endsWith("/ops/diagnostics/analytics")) {
      return Response.json({
        generated_at: "2026-12-14T00:00:00Z",
        window_days: 14,
        total_diagnostics: 2,
        categories: {},
        user_actions: {},
        available_models: ["deepseek-chat"],
        exam_funnel: { total: 4, ai_first_pass: 3, ai_repair_pass: 1, bank_fallback_pass: 0, failed: 0, first_pass_rate: 75.0, effective_success_rate: 100.0, bank_fallback_rate: 0.0, total_ai_questions: 16, total_bank_questions: 0, bank_levels: { L1: 0, L2: 0, L3: 0 }, daily_trend: [] },
        top_error_codes: [],
        top_failing_fields: [],
        top_repairs_applied: [],
        finish_reasons: [],
        by_model: [],
        by_prompt_version: [],
        billing_overruns: { count: 0, total_overrun_cny: 0, max_overrun_cny: 0, recent: [] },
        auto_insights: [],
      });
    }
    if (u.pathname.endsWith("/ops/health")) {
      return Response.json({
        ok: true,
        database: true,
        llm: { configured: false, model: null, source: "none", byok_mode: "local_only" },
        worker: { alive: true, age_seconds: 8, last_seen: "2026-12-14T00:00:00Z" },
        edge_fleet: { online_devices: 2, total_local_models: 3, avg_rtt_ms: 41, pending_rpcs: 0, devices: [] },
        rsi_judge: { configured: true, source: "env_judge", tripped: false, daily_tokens: 125000, daily_max_tokens: 2000000, skipped_no_key_jobs: 0 },
        failure_signals: {},
      });
    }
    if (u.pathname.endsWith("/ops/http-errors")) {
      return Response.json({ total: 3, by_status: { "404": 2, "500": 1 } });
    }
    if (u.pathname.endsWith("/ops/alerts")) {
      return Response.json({ health: "HEALTHY", notification_readiness: "READY", monitors: [{ key: "daily_cost", name: "daily_tokens", observation: "OK" }] });
    }
    if (u.pathname.endsWith("/ops/metrics/recent")) {
      return Response.json({
        items: [{ id: 10, kind: "chat", model: "deepseek-chat", provider: "deepseek", transport: "browser_local", duration_ms: 1200, ttft_ms: 340, total_tokens: 1800, ok: true, error_kind: null, finish_reason: "stop", stream: true, trace_id: "4bf92f3577b34da6a3ce929d0e0e4736", created_at: "2026-12-14T00:00:00Z" }],
      });
    }
    if (u.pathname.endsWith("/ops/traces/4bf92f3577b34da6a3ce929d0e0e4736")) {
      return Response.json({
        id: 77,
        short_code: "TR-77",
        otel_trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
        duration_ms: 1200,
        spans: [{ id: 1, name: "gen_ai.chat.completions", status: "OK", duration_ms: 1180, offset_ms: 0, depth: 0, attributes: { "gen_ai.usage.total_tokens": 1800, "interviewbuddy.transport": "browser_local" } }],
      });
    }
    if (u.pathname.endsWith("/ops/rsi/overview")) {
      return Response.json({
        generated_at: "2026-12-14T00:00:00Z",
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
        runs: [
          { run_id: "20261213-02", target_domain: "voice", verdict: "ROLLED_BACK", hypothesis: "Tune voice rubric timeout", notes: "TTFT +12% rollback" },
        ],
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
          { id: 301, workspace_id: 1, is_eval: false, source_kind: "exam_ambiguity", session_id: null, message_id: null, trace_id: null, route: "/exam/12/report", viewport: "1440x900", reason_tag: "ambiguous_rubric", note: "Q3 rubric wording ambiguous", context_summary: {}, linked_ticket_id: null, status: "NEW", created_at: "2026-12-14T00:00:00Z" },
        ],
      });
    }
    if (u.pathname.endsWith("/ops/eval/feedback-snapshots/301") && method === "PATCH") {
      const body = JSON.parse(init.body);
      patchedFeedbacks.push(body);
      return Response.json({ id: 301, status: body.status, resolved_note: body.resolved_note });
    }
    if (u.pathname.endsWith("/ops/diagnostics")) {
      return Response.json({ total: 0, limit: 80, offset: 0, items: [] });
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

    // 1. Lazy loading: RSI & Feedback endpoints MUST NOT fire on initial Overview load
    assert.equal(requested.some((r) => r.includes("/ops/rsi/")), false, "Must lazy-load RSI endpoints only when RSI tab opens");
    assert.equal(requested.some((r) => r.includes("/feedback-snapshots")), false, "Must lazy-load feedback snapshots only when Repro tab opens");

    // 2. Fixed BUG-1 (DAU/WAU/MAU), BUG-2 (HTTP total=3), Transport & Edge Fleet, zero CNY
    const overviewText = textContent(view.root.findByProps({ "data-testid": "dev-view-overview" }));
    const usageText = textContent(view.root.findByProps({ "data-testid": "kpi-tokens-cost" }));
    assert.match(usageText, /DAU\s*5\s*WAU\s*14\s*MAU\s*31/);
    assert.match(overviewText, /进程 HTTP 错\s*3/);
    assert.match(overviewText, /Edge WSS\s*2\s*台在线/);
    assert.match(overviewText, /浏览器本地 BYOK/);
    assert.doesNotMatch(overviewText, /¥/);

    assert.match(overviewText, /有效样本\s+15\s+次/);
    await act(async () => {
      view.root.findByProps({ "aria-label": "按模型筛选" }).props.onChange({ target: { value: "deepseek-chat" } });
    });
    const filtered = overviewQueries.slice(-2);
    assert.deepEqual(filtered.map((u) => u.pathname.split("/").at(-1)), ["summary", "recent"]);
    assert.ok(filtered.every((u) => u.searchParams.get("days") === "14" && u.searchParams.get("model") === "deepseek-chat"));
    await act(async () => {
      view.root.findByProps({ "aria-label": "按模型筛选" }).props.onChange({ target: { value: "all" } });
    });

    // 2b. Clickable recent call row with string OTel trace_id hits /ops/traces/{ref} and mounts GenAISpanTree
    const callRow = view.root.findAllByType("tr").find((r) => String(r.props.className || "").includes("is-clickable"));
    assert.ok(callRow, "Recent call row with string trace_id must be clickable");
    await act(async () => {
      await callRow.props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.ok(requested.some((r) => r.includes("/ops/traces/4bf92f3577b34da6a3ce929d0e0e4736")));
    assert.ok(view.root.findByProps({ "data-testid": "dev-inline-otel-drawer" }));

    // 3. Day/Night editorial theme toggle works
    const shell = view.root.findByProps({ "data-testid": "dev-telemetry-page" });
    assert.equal(shell.props["data-dev-theme"], "light");
    await act(async () => {
      view.root.findByProps({ "data-testid": "dev-theme-toggle" }).props.onClick();
    });
    assert.equal(view.root.findByProps({ "data-testid": "dev-telemetry-page" }).props["data-dev-theme"], "dark");

    // 4. Switch to RSI tab -> loads overview + ledger + domain cooldowns + create Tier 1 experiment
    await act(async () => {
      view.root.findByProps({ "data-testid": "dev-tab-rsi" }).props.onClick();
      await new Promise((r) => setTimeout(r, 30));
    });
    const rsiText = textContent(view.root.findByProps({ "data-testid": "dev-view-rsi" }));
    assert.match(rsiText, /125\.0k\s*\/\s*2\.00M\s*tok/);
    assert.match(rsiText, /无Key跳过\s*2/);
    assert.match(rsiText, /冷却中/);
    assert.match(rsiText, /已回滚/);
    assert.doesNotMatch(rsiText, /DISCARDED|ROLLED_BACK|DEV_ONLY|零用户延迟/);
    assert.match(rsiText, /20261213-02/);
    assert.doesNotMatch(rsiText, /¥/);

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
    assert.equal(createdExps[0].target_domain, "voice");

    // 5. Switch to Diagnostics & Feedback tab -> triage feedback snapshot
    await act(async () => {
      view.root.findByProps({ "data-testid": "dev-tab-repro" }).props.onClick();
      await new Promise((r) => setTimeout(r, 30));
    });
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
    id, status: "NEW", note: "待核对 " + id, route: "/exam", source_kind: "global_feedback",
    created_at: "2026-12-14T00:00:00Z",
  }));
  const writes = [];
  let deferList;
  let failList = false;
  let diagnostics = 0;
  globalThis.fetch = async (url, init = {}) => {
    const u = new URL(String(url), "http://localhost");
    if (u.pathname.endsWith("/ops/metrics/summary")) return Response.json({ agent: { unavailable: true } });
    if (u.pathname.endsWith("/ops/diagnostics")) diagnostics++;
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
    await act(async () => { view = create(h(RouterProvider, { router })); });
    const byId = (id) => view.root.findByProps({ "data-testid": id });
    const body = () => textContent(byId("dev-feedback-triage"));
    const filter = async (value) => {
      await act(async () => {
        view.root.findByProps({ "aria-label": "筛选反馈状态" }).props.onChange({ target: { value } });
      });
    };
    const click = async (id) => act(async () => { byId(id).props.onClick(); });
    await click("dev-tab-repro");
    await filter("NEW");
    assert.match(body(), /待核对 301/);
    assert.match(body(), /待核对 321/, "all fetched rows must be reachable");
    await click("dev-feedback-resolve-301");
    assert.doesNotMatch(body(), /待核对 301/);
    assert.match(body(), /待核对 302/);
    await click("dev-feedback-dismiss-302");
    assert.doesNotMatch(body(), /待核对 302/);
    assert.deepEqual(writes, [[301, "RESOLVED"], [302, "DISMISSED"]]);

    let release;
    deferList = new Promise((resolve) => { release = resolve; });
    await filter("RESOLVED");
    deferList = null;
    await filter("DISMISSED");
    assert.match(body(), /待核对 302/);
    await act(async () => release());
    assert.match(body(), /待核对 302/);
    assert.doesNotMatch(body(), /待核对 301/);

    failList = true;
    await filter("NEW");
    assert.doesNotMatch(body(), /待核对|暂无用户反馈/);
    assert.match(body(), /反馈.*失败/);
    failList = false;
    await act(async () => {
      byId("dev-feedback-triage").findAllByType("button").find((b) => textContent(b) === "刷新反馈").props.onClick();
    });
    assert.match(body(), /待核对 321/);
    assert.doesNotMatch(body(), /待核对 30[12]/);
    await filter("all");
    assert.match(body(), /待核对 301/);
    assert.match(body(), /待核对 302/);
    assert.equal(diagnostics, 1, "feedback-only changes must not repeat diagnostic requests");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
  }
});
