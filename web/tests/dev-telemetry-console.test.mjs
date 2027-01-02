import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { AppStateProvider } from "../src/components/AppState.tsx";
import WorkspaceLogin from "../src/components/WorkspaceLogin.tsx";
import { getLocale, setLocale } from "../src/i18n.ts";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import { OwnerOnlyRoute } from "../src/interview/dev/OwnerOnlyRoute.tsx";
import DevTelemetryPage from "../src/interview/dev/DevTelemetryPage.tsx";
import {
  alertStatusLabel,
  alertStatusTone,
  insightBadgeLabel,
  insightEvidenceLabel,
} from "../src/interview/dev/consoleLabels.ts";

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

function setupBrowserGlobals() {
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
  const copiedTexts = [];
  const nav = {
    language: "zh-CN",
    languages: ["zh-CN"],
    clipboard: {
      writeText: async (txt) => {
        copiedTexts.push(txt);
      },
    },
  };
  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: nav,
    location: { origin: "https://telemetry.local:8443", pathname: "/dev/telemetry" },
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
    getComputedStyle: () => ({ lineHeight: "22px" }),
  });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "navigator", { value: nav, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: {
      activeElement: null,
      documentElement: { lang: "zh-CN", dataset: {} },
      querySelector: () => null,
    },
    configurable: true,
    writable: true,
  });
  return {
    copiedTexts,
    cleanup() {
      setLocale(prevLocale);
      for (const [key, desc] of Object.entries(prev)) {
        if (desc) Object.defineProperty(globalThis, key, desc);
        else delete globalThis[key];
      }
    },
  };
}

test("DevTelemetryPage renders 5-Tab SOTA Harness, Cognitive, Stability views, 1-click export, and Global Trace Drawer", async () => {
  const env = setupBrowserGlobals();
  const exportCalls = [];

  globalThis.fetch = async (url) => {
    const u = new URL(String(url), "http://localhost");
    if (u.pathname.endsWith("/ops/harness/triage")) {
      return Response.json({
        generated_at: "2026-12-30T10:00:00Z",
        window_days: 14,
        health_bar: {
          db_ok: true,
          worker: { alive: true, age_seconds: 5 },
          edge_fleet: { online_devices: 1, avg_rtt_ms: 28, pending_rpcs: 0 },
          judge: { configured: true, tripped: false, model: "deepseek-chat" },
          storage: { total_mb: 18.2, top_table: "trace_spans", top_table_pct: 52.0 },
          active_alerts: 0,
          process_rss_mb: 295.0,
        },
        north_star: {
          slo: { total_turns: 20, effective_successful_turns: 19, effective_turn_success_rate_pct: 95.0, study_chat_cost_cny: 0.85, cost_per_successful_turn_cny: 0.044, failure_breakdown: {} },
          cache: { effective_cache_hit_rate: 0.812, raw_cache_hit_rate: 0.65, cache_savings_cny: 0.35, prefix_break_zones: { z1_system_or_tools: 1 }, warm_cache_calls: 16 },
          stream: { ttft_p50_ms: 410, ttft_p95_ms: 920, avg_output_tps: 44.0, reasoning_token_share_pct: 12.5 },
          tools: { total_calls: 42, actionable_errors: 1, expected_guard_blocks: 2, self_healed_errors: 1, duplicate_call_rate: 2.4, retry_waste_tokens: 900 },
          zero_progress_loop_rate_pct: 0.0,
        },
        tool_triage: {
          stats: {},
          expected_guard_hidden_count: 2,
          clusters: [
            {
              fingerprint: "c1",
              tool_target: "code_search_text",
              error_code: "REGEX_INVALID",
              error_family: "contract_friction",
              occurrence_count: 1,
              self_heal_rate: 100.0,
              p95_elapsed_ms: 95,
              validation_fields: ["pattern"],
              models: [{ model: "deepseek-chat", cluster_errors: 1, target_calls: 10, target_first_pass_rate: 90.0 }],
              sample_trace_codes: ["TR-100001"],
              sample_result_preview: "unterminated subpattern",
            },
          ],
          mcp_breakers: [],
        },
        context_and_routing: {
          cache: { effective_cache_hit_rate: 0.812, prefix_break_zones: { z1_system_or_tools: 1 }, cache_savings_cny: 0.35 },
          break_samples: [],
          self_heal: { context_shrink_rate_pct: 5.0, observation_mask_rate_pct: 10.0, tool_headroom_prune_rate_pct: 0.0 },
          routing: { total_calls: 20, fast_rule_calls: 18, llm_fallback_calls: 2, p95_ms: 14, low_conf_count: 0, low_conf_samples: [] },
        },
        turn_fuse_and_subagents: {
          trajectory: { turn_outcomes: { turns: 20, fuse_interruption_rate: 0, stop_reason_buckets: { completed: 20 } }, subagents: { calls: 2, p95_queue_wait_ms: 80, reserve_trigger_rate: 0, avg_cache_hit_rate: 0.8 } },
          samples: [],
          checkpoints: { COMPLETED: 20 },
        },
      });
    }
    if (u.pathname.endsWith("/ops/cognitive/health")) {
      return Response.json({
        generated_at: "2026-12-30T10:00:00Z",
        window_days: 14,
        memory: {
          total_items: 42,
          active_items: 36,
          accessed_active_in_window: 24,
          active_recall_pct: 66.7,
          tiers: { core: { total: 5, ACTIVE: 5 }, long_term: { total: 25, ACTIVE: 21 }, short_term: { total: 12, ACTIVE: 10 } },
          embedding_alignment: { active_model: "text-embedding-v3", embedded_active_items: 36, mismatch_count: 0, by_model: { "text-embedding-v3": 36 } },
          nli_summary: { total_resolutions: 8, degraded_no_supersede: 0, lexical_fallback: 1, epoch_fail_open: 0, events: {} },
          pipelines: [{ name: "memory.nli_resolve", calls: 8, errors: 0, degraded_fallbacks: 1, p95_ms: 420, sample_trace_ref: "TR-100001" }],
        },
        rag: {
          caches: { l1: { hits: 14, misses: 6 }, l2: { hits: 9, misses: 11 }, combined_hit_rate_pct: 57.5 },
          retrieval: { calls: 20, errors: 0, p95_ms: 185 },
          rerank: { counts: { cross_encoder: 18, degraded_bm25: 2 }, total: 20, degraded_rate_pct: 10.0, refused_rate_pct: 0.0 },
          index_coverage: { total_chunks: 1280, embedded_chunks: 1280, vector_coverage_pct: 100.0, documents_by_status: { READY: 14 }, pending_index_docs: 0, failed_index_docs: 0 },
          miss_count: 1,
          miss_samples: [{ id: 1, query_preview: "MVCC 幻读", domain: "library_note", rerank_mode: "degraded_bm25", chunks_returned: 0, coverage_or_score: 0.0, duration_ms: 210, reason: "空召回", trace_ref: "TR-100001", created_at: "2026-12-30T10:00:00Z" }],
        },
      });
    }
    if (u.pathname.endsWith("/ops/system/stability")) {
      return Response.json({
        generated_at: "2026-12-30T10:00:00Z",
        window_days: 14,
        http: { total_requests: 1200, count_4xx: 6, count_5xx: 0, count_403: 1, count_429: 2, availability_pct: 100.0, p95_ms: 145, p99_ms: 320, slowest_routes: [] },
        concurrency: { active_study_turns: 2, global_limit: 12, workspace_limit: 4, peak_active_study_turns: 5, study_capacity_429: 0, rate_limit_429: { read: 1, write: 0, llm: 1 }, active_rate_buckets: 3 },
        database: { pool_size: 10, checked_out: 2, checked_in: 8, overflow: 0, pg_active_conns: 2, pg_idle_conns: 6, lock_waits: 0 },
        host: { process_rss_mb: 318.4, host_ram_budget_mb: 2048, uptime_seconds: 86400, event_loop_lag: { samples: 60, p50_ms: 1.2, p95_ms: 4.5, max_ms: 12.1 } },
        queues_and_alerts: { queues: { rsi_eval: { counts: { QUEUED: 1, RUNNING: 0, FAILED: 0 }, oldest_pending_seconds: 12 } }, worker: { alive: true, age_seconds: 4, last_seen: "2026-12-30T10:00:00Z" }, alerts: { active_firing: 0, total_monitors: 1, monitors: [{ monitor: "heartbeat", observation: "OK", incident_state: "NORMAL", reason: "ok" }] } },
        edge_fleet: { online_devices: 1, avg_rtt_ms: 28, pending_rpcs: 0, recent_error_count: 0 },
        providers: [{ provider: "deepseek", top_models: ["deepseek-chat"], calls: 42, success_rate_pct: 97.6, ttft_p95_ms: 920, errors: {}, sample_trace_ref: "TR-100001" }],
        mcp_breakers: [],
        storage: { retention_days: 90, total_mb: 18.2, tables: { trace_spans: { total_mb: 9.4, rows_est: 1200 } } },
        spend_fuse: { spent_cny: 12.34, daily_limit_cny: 40, tripped: false, degraded_features: [] },
        security_guardrails: { degraded_no_llm_count: 0, secret_redacted_count: 3, outbound_blocked_count: 1, budget_blocked_count: 0, http_403_count: 1 },
      });
    }
    if (u.pathname.endsWith("/ops/traces/TR-100001")) {
      return Response.json({
        id: 101,
        short_code: "TR-100001",
        otel_trace_id: "0123456789abcdef0123456789abcdef",
        title: "索引排查",
        duration_ms: 950,
        spans: [{ id: 1, name: "tool.code_search_text", status: "ERROR", duration_ms: 95, offset_ms: 0, depth: 0, attributes: {} }],
      });
    }
    if (u.pathname.endsWith("/ops/diagnostics/export")) {
      exportCalls.push(u.pathname + u.search);
      return new Response('{"window_days":14}', {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return Response.json({});
  };

  const router = createMemoryRouter(
    [
      { path: "/dev/telemetry", element: h(DevTelemetryPage) },
      { path: "/chat", element: h("div", null, "Chat Home") },
    ],
    { initialEntries: ["/dev/telemetry"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 30));
    });

    // Tab 1 Harness North Star KPIs & 3-way sub-tabs
    const harnessNode = view.root.findByProps({ "data-testid": "dev-view-overview" });
    const harnessText = textContent(harnessNode);
    assert.match(harnessText, /95\.0%/);
    assert.match(harnessText, /81\.2%/);
    assert.match(harnessText, /920ms/);
    assert.match(harnessText, /code_search_text/);
    assert.match(harnessText, /契约摩擦/);

    const kpiTags = harnessNode.findAllByProps({ className: "cp-dev-kpi-tag" }).map(textContent);
    assert.deepEqual(kpiTags, ["北极星 SLO", "4-Zone 温调用"]);
    const kpiPair = textContent(harnessNode.findByProps({ className: "cp-dev-kpi-pair" }));
    assert.match(kpiPair, /Z1 断链\s+1\s+次\s*·\s*Z2 压缩\s+0\s+次/);
    const toolErrorKpi = textContent(harnessNode.findByProps({ "data-testid": "harness-kpi-tool-errors" }));
    assert.match(toolErrorKpi, /1\s+次\s*·\s*900\s+tok\b/);

    const subTabGroup = harnessNode.findByProps({ "aria-label": "Harness 排障维度" });
    assert.match(String(subTabGroup.props.className || ""), /\bis-three-up\b/);
    const subTabs = subTabGroup.findAllByProps({ role: "tab" });
    assert.equal(subTabs.length, 3);
    assert.equal(subTabs[0].props["aria-label"], "工具与 MCP 契约 (1)");
    assert.equal(subTabs[1].props["aria-label"], "上下文、4-Zone 与路由 (0)");
    assert.equal(subTabs[2].props["aria-label"], "TurnFuse、子代理与检查点 (0)");
    assert.match(textContent(subTabs[2].findByProps({ className: "cp-dev-mobile-only" })), /TurnFuse \(0\)/);

    await act(async () => {
      view.root.findByProps({ "data-testid": "harness-sub-context" }).props.onClick();
    });
    assert.ok(view.root.findByProps({ "data-testid": "harness-context-breaks-card" }));

    await act(async () => {
      view.root.findByProps({ "data-testid": "harness-sub-fuse" }).props.onClick();
    });
    assert.ok(view.root.findByProps({ "data-testid": "harness-fuse-samples-card" }));

    // 1-click redacted diagnostics bundle export
    await act(async () => {
      await view.root.findByProps({ "data-testid": "btn-export-redacted-bundle" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(exportCalls.length, 1);
    assert.match(exportCalls[0], /\/ops\/diagnostics\/export/);

    // Tab 2 Cognitive (Memory & RAG) + click rag_miss row -> opens Global Slide-Over Drawer
    await act(async () => {
      view.root.findByProps({ "data-testid": "dev-tab-cognitive" }).props.onClick();
      await new Promise((r) => setTimeout(r, 30));
    });
    const cogText = textContent(view.root.findByProps({ "data-testid": "dev-view-cognitive" }));
    assert.match(cogText, /66\.7%/);
    assert.match(cogText, /57\.5%/);
    assert.match(cogText, /MVCC 幻读/);

    const missRow = view.root.findByProps({ "data-testid": "cognitive-rag-card" }).findAllByType("tr").find((r) => String(r.props.className || "").includes("is-clickable"));
    await act(async () => {
      missRow.props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.ok(view.root.findByProps({ "data-testid": "dev-inline-otel-drawer" }));

    // Tab 4 System Stability & Concurrency
    await act(async () => {
      view.root.findByProps({ "data-testid": "dev-tab-stability" }).props.onClick();
      await new Promise((r) => setTimeout(r, 30));
    });
    const stabText = textContent(view.root.findByProps({ "data-testid": "dev-view-stability" }));
    assert.match(stabText, /2\s+\/\s+12\s+槽/);
    assert.match(stabText, /318 MB/);
    assert.match(stabText, /¥12\.34/);
    assert.match(stabText, /4\.5ms/);
    assert.match(stabText, /0\s+次无模型降级回复/);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("Non-owner session redirects away from /dev/telemetry to /chat and hides sidebar entry link", async () => {
  const env = setupBrowserGlobals();
  globalThis.fetch = async (url) => {
    const u = new URL(String(url), "http://localhost");
    if (u.pathname.endsWith("/auth/providers")) return Response.json({ session_cookie_present: true });
    if (u.pathname.endsWith("/auth/me")) {
      return Response.json({
        authenticated: true,
        auth_method: "cookie",
        is_owner: false,
        account: { id: 9, username: "regular", display_name: "Regular User", email: null },
        workspace: { id: 9, slug: "regular-ws", name: "Regular WS", is_demo: false },
        identities: [],
        requires_onboarding: false,
      });
    }
    if (u.pathname.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Regular User" }, workspace: { name: "Regular WS", is_demo: false }, counts: { memory: 0 } });
    }
    if (u.pathname.endsWith("/tasks")) {
      return Response.json({ concurrency: { active: 0, limit: 3 }, tasks: [] });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(
          AppStateProvider,
          null,
          h(
            WorkspaceLogin,
            null,
            h(InterviewAppearance, null, h(InterviewShell)),
          ),
        ),
        children: [
          { path: "/chat", element: h("div", { "data-testid": "chat-landing" }, "Chat Landing") },
        ],
      },
      {
        path: "/dev/telemetry",
        element: h(
          AppStateProvider,
          null,
          h(
            WorkspaceLogin,
            null,
            h(OwnerOnlyRoute, null, h("div", { "data-testid": "secret-dev-page" }, "Secret")),
          ),
        ),
      },
    ],
    { initialEntries: ["/dev/telemetry"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 40));
    });

    assert.equal(router.state.location.pathname, "/chat", "Non-owner must be redirected to /chat");
    assert.equal(view.root.findAllByProps({ "data-testid": "secret-dev-page" }).length, 0);
    assert.equal(
      view.root.findAllByProps({ "data-testid": "owner-dev-telemetry-link" }).length,
      0,
      "Non-owner must not see Dev Telemetry sidebar entry link",
    );
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("devTelemetry.css follows CSS discipline (zero external URLs/@import/global leaks, reduced motion)", async () => {
  const raw = await readFile(DEV_CSS_PATH, "utf8");
  const css = raw.replace(/\r\n/g, "\n").replace(/\/\*[\s\S]*?\*\//g, "");
  assert.equal(/https?:\/\//i.test(css), false, "devTelemetry.css must not reference external URLs");
  assert.equal(/@import\b/i.test(css), false, "devTelemetry.css must not use @import");
  assert.equal(/(^|[\s,}])(:root|html|body)\b/m.test(css), false, "devTelemetry.css must not leak global selectors");
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
});

test("Auto-Insights badge and evidence helpers map raw enums and window specs to plain Chinese", () => {
  assert.equal(insightBadgeLabel("HEALTHY"), "运行健康");
  assert.equal(insightBadgeLabel("ok"), "运行健康");
  assert.equal(insightBadgeLabel("WARN"), "预警");
  assert.equal(insightBadgeLabel("WARNING"), "预警");
  assert.equal(insightBadgeLabel("DEGRADED"), "降级");
  assert.equal(insightBadgeLabel("CRITICAL"), "严重");
  assert.equal(insightBadgeLabel("ERROR"), "异常");
  assert.equal(insightBadgeLabel(undefined, "healthy"), "运行健康");
  assert.equal(insightBadgeLabel("自定义状态"), "自定义状态");
  assert.equal(alertStatusLabel("DEGRADED"), "降级");
  assert.equal(alertStatusTone("DEGRADED"), "is-warn");

  assert.equal(insightEvidenceLabel("window=14d"), "近 14 天");
  assert.equal(insightEvidenceLabel("window=24h"), "近 24 小时");
  assert.equal(insightEvidenceLabel("window=30m"), "近 30 分钟");
  assert.equal(insightEvidenceLabel("finish_reason=length (2)"), "输出截断 · 2 次");
  assert.equal(insightEvidenceLabel("bank_fallback_pass=3"), "题库补齐 · 3 次");
  assert.equal(insightEvidenceLabel("billing_overrun × 4"), "费用超预留 · 4 次");
  assert.equal(insightEvidenceLabel("fill_blank:placeholder_mismatch × 2"), "fill_blank:placeholder_mismatch × 2");
});
