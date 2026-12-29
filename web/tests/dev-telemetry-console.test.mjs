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

test("DevTelemetryPage renders KPIs, exam funnel, Zero-LLM insights, 4-layer Repro Inspector, and External Agent exports", async () => {
  const env = setupBrowserGlobals();
  const exportCalls = [];

  globalThis.fetch = async (url) => {
    const u = new URL(String(url), "http://localhost");
    if (u.pathname.endsWith("/ops/metrics/summary")) {
      return Response.json({
        generated_at: "2026-12-02T10:00:00Z",
        window_days: 14,
        sample_count: 18,
        business: { active_users: { dau: 3, wau: 7, mau: 15 }, events: { total: 42, last_24h: 12 }, top_pages: [], top_events: [], regions: [], devices: [], languages: [] },
        agent: {
          calls: 18,
          ok_rate: 94.4,
          errors: { timeout: 1 },
          latency_ms: { p50: 1400, p95: 4250, p99: 6100, avg: 1890 },
          ttft_ms: { p50: 410, p95: 920 },
          tokens: { prompt: 12000, completion: 8400, total: 20400 },
          configured_cost_cny: 0.1234,
          unknown_cost_calls: 2,
          cost_basis: "unknown",
          cost_estimate_cny: null,
          finish_reasons: [{ name: "stop", count: 16 }, { name: "length", count: 2 }],
          stream_share: 88.9,
          by_model: [],
        },
        quality: { sessions: 6, messages: 24, assistant: { completed: 11, failed: 1, interrupted: 0, generating: 0 }, failure_rate: 8.3, retry_rate: 0 },
        engine: { traces: 12, success_rate: 91.7, spans: 40, span_error_rate: 2.5 },
        trend: [],
        failure_signals: {},
      });
    }
    if (u.pathname.endsWith("/ops/diagnostics/analytics")) {
      return Response.json({
        generated_at: "2026-12-02T10:00:00Z",
        window_days: 14,
        total_diagnostics: 5,
        categories: { exam_generation: 4, billing_overrun: 1 },
        user_actions: { cleared: 1, active: 4 },
        available_models: ["deepseek-chat", "deepseek-reasoner"],
        exam_funnel: {
          total: 4,
          ai_first_pass: 2,
          ai_repair_pass: 1,
          bank_fallback_pass: 1,
          failed: 0,
          first_pass_rate: 50.0,
          effective_success_rate: 100.0,
          bank_fallback_rate: 25.0,
          total_ai_questions: 14,
          total_bank_questions: 2,
          bank_levels: { L1: 1, L2: 1, L3: 0 },
          daily_trend: [
            { date: "2026-12-02", total: 4, ai_first_pass: 2, ai_repair_pass: 1, bank_fallback_pass: 1, failed: 0 },
          ],
        },
        top_error_codes: [{ code: "AI_LIVE_GENERATION_INVALID", count: 1, pct: 100, latest_at: "2026-12-02T09:50:00Z" }],
        top_failing_fields: [{ field: "fill_blank:placeholder_mismatch", count: 3, pct: 100 }],
        top_repairs_applied: [{ repair: "strip_extra:explanation", count: 5, pct: 100 }],
        finish_reasons: [{ name: "length", count: 2 }],
        by_model: [
          {
            model: "deepseek-reasoner",
            total: 3,
            exam_total: 2,
            ai_first_pass: 1,
            ai_repair_pass: 0,
            bank_fallback_pass: 1,
            failed: 0,
            first_pass_rate: 50.0,
            bank_fallback_rate: 50.0,
            avg_duration_ms: 4800,
            avg_ttft_ms: 920,
            top_error_code: "AI_LIVE_GENERATION_INVALID",
          },
        ],
        by_prompt_version: [],
        billing_overruns: { count: 1, total_overrun_cny: 0.0125, max_overrun_cny: 0.0125, recent: [] },
        auto_insights: [
          {
            id: "truncation_detected",
            severity: "critical",
            badge: "CRITICAL",
            impact: "2 次截断",
            headline: "检测到模型输出被 length / max_tokens 截断",
            detail: "建议提高 output_limit 上限。",
            evidence_tag: "finish_reason=length (2)",
            filter_hint: { category: "exam_generation" },
            related_files: ["server/app/services/live_exam_tasks.py"],
          },
          {
            id: "baseline_healthy",
            severity: "healthy",
            badge: "HEALTHY",
            impact: "0 条诊断记录",
            headline: "诊断库已就绪，等待采集新运行数据",
            detail: "后台自动留存。",
            evidence_tag: "window=14d",
            filter_hint: {},
            related_files: [],
          },
        ],
      });
    }
    if (u.pathname.endsWith("/ops/health")) {
      return Response.json({ ok: true, database: true, llm: { configured: true, model: "deepseek-chat" }, worker: { alive: true, age_seconds: 5, last_seen: "2026-12-02T10:00:00Z" }, failure_signals: {} });
    }
    if (u.pathname.endsWith("/ops/http-errors")) {
      return Response.json({ total: 0 });
    }
    if (u.pathname.endsWith("/ops/alerts")) {
      return Response.json({ health: "HEALTHY", notification_readiness: "READY", monitors: [] });
    }
    if (u.pathname.endsWith("/ops/metrics/recent")) {
      return Response.json({ items: [] });
    }
    if (u.pathname.endsWith("/ops/diagnostics/export")) {
      exportCalls.push(u.pathname + u.search);
      return new Response("# InterviewBuddy 开发者遥测诊断导出包\n- TTFT P95: 920ms\n", {
        status: 200,
        headers: { "Content-Type": "text/markdown; charset=utf-8" },
      });
    }
    if (u.pathname.endsWith("/ops/diagnostics/42/export")) {
      exportCalls.push(u.pathname + u.search);
      return new Response("# Diagnostic #42 Repro Bundle\n", {
        status: 200,
        headers: { "Content-Type": "text/markdown; charset=utf-8" },
      });
    }
    if (u.pathname.endsWith("/ops/diagnostics/42")) {
      return Response.json({
        id: 42,
        created_at: "2026-12-02T09:50:00Z",
        category: "exam_generation",
        outcome: "bank_fallback_pass",
        severity: "warning",
        correlation_id: "corr-42",
        workspace_id: 1,
        source_task_id: "task_live_42",
        error_code: "AI_LIVE_GENERATION_INVALID",
        provider: "deepseek",
        model: "deepseek-reasoner",
        base_url: "api.deepseek.com",
        prompt_bundle_version: "live-exam-prompts-v5",
        prompt_sha256: "abc123",
        duration_ms: 8100,
        ttft_ms: 920,
        user_action: "cleared",
        user_action_at: "2026-12-02T09:55:00Z",
        has_repro_payload: true,
        similar_count_14d: 3,
        estimated_tokens: 450,
        summary: { bank_filled_count: 2, bank_fill_levels: { L1: 1, L2: 1, L3: 0 } },
        attribution: {
          rule_id: "output_truncated_length",
          severity: "critical",
          headline: "模型输出因 max_tokens / length 被截断",
          cause: "reasoning 模型思考消耗过多输出预算。",
          suggestion: "提高 output_limit 上限。",
          related_files: ["server/app/services/live_exam_tasks.py"],
        },
        repro_payload: {
          input: { messages: [{ role: "user", content: "prompt" }] },
          llm_rounds: [{ round: 0, batch: 1, finish_reason: "length", raw_content: "{...}" }],
          validation: [{ round: 0, batch: 1, passed: false, error_detail: "placeholder mismatch", repairs_applied: ["shift:fill_blank_1based"] }],
          bank_backfill: { used: true, count: 2, levels: { L1: 1, L2: 1, L3: 0 } },
        },
      });
    }
    if (u.pathname.endsWith("/ops/diagnostics")) {
      return Response.json({
        total: 1,
        limit: 80,
        offset: 0,
        items: [
          {
            id: 42,
            created_at: "2026-12-02T09:50:00Z",
            category: "exam_generation",
            outcome: "bank_fallback_pass",
            severity: "warning",
            correlation_id: "corr-42",
            workspace_id: 1,
            source_task_id: "task_live_42",
            error_code: "AI_LIVE_GENERATION_INVALID",
            provider: "deepseek",
            model: "deepseek-reasoner",
            prompt_bundle_version: "live-exam-prompts-v5",
            prompt_sha256: "abc123",
            duration_ms: 8100,
            ttft_ms: 920,
            summary: {},
            user_action: "cleared",
            user_action_at: "2026-12-02T09:55:00Z",
            has_repro_payload: true,
          },
        ],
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

    // Overview KPIs & Zero-LLM Auto-Insights render cleanly
    assert.match(textContent(view.root.findByProps({ "data-testid": "kpi-ttft" })), /920ms/);
    assert.match(textContent(view.root.findByProps({ "data-testid": "kpi-latency" })), /4\.25s/);
    assert.match(textContent(view.root.findByProps({ "data-testid": "kpi-first-pass" })), /50\.0%/);
    assert.match(textContent(view.root.findByProps({ "data-testid": "kpi-bank-backfill" })), /25\.0%/);
    const insightsText = textContent(view.root.findByProps({ "data-testid": "dev-auto-insights" }));
    assert.match(insightsText, /length \/ max_tokens/);
    assert.match(insightsText, /严重/);
    assert.match(insightsText, /输出截断 · 2 次/);
    assert.match(insightsText, /运行健康/);
    assert.match(insightsText, /近 14 天/);
    assert.doesNotMatch(insightsText, /\b(HEALTHY|CRITICAL|WARN|WARNING|DEGRADED)\b/);
    assert.doesNotMatch(insightsText, /window=\d+[dhm]/i);
    assert.doesNotMatch(insightsText, /finish_reason=/i);

    // Batch Agent Prompt Markdown copy
    await act(async () => {
      await view.root.findByProps({ "data-testid": "dev-copy-batch-md" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(exportCalls.length, 1);
    assert.match(exportCalls[0], /\/ops\/diagnostics\/export/);
    assert.match(env.copiedTexts[0], /InterviewBuddy 开发者遥测诊断导出包/);

    // Switch to View 2: 4-Layer Repro Inspector + User Disposal Tag + Agent Repro Bundle Builder
    await act(async () => {
      view.root.findByProps({ "data-testid": "dev-tab-repro" }).props.onClick();
      await new Promise((r) => setTimeout(r, 30));
    });
    const streamText = textContent(view.root.findByProps({ "data-testid": "dev-diag-stream" }));
    assert.match(streamText, /用户已清空 · 仅后台留存/);
    const inspectorText = textContent(view.root.findByProps({ "data-testid": "dev-repro-inspector" }));
    assert.match(inspectorText, /诊断详情/);
    assert.doesNotMatch(streamText + inspectorText, /#\s*42|ai_first_pass|bank_fallback_pass/);
    assert.match(inspectorText, /placeholder mismatch/);

    await act(async () => {
      await view.root.findByProps({ "data-testid": "dev-copy-single-md" }).props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(exportCalls.length, 2);
    assert.match(exportCalls[1], /\/ops\/diagnostics\/42\/export/);
    assert.match(env.copiedTexts[1], /Diagnostic #42 Repro Bundle/);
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
