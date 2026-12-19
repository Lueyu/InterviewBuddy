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
    if (u.pathname.endsWith("/ops/health")) {
      return Response.json({
        ok: true,
        database: true,
        llm: { configured: true, model: "deepseek-chat", source: "server_env" },
        worker: { alive: true, age_seconds: 3, last_seen: "2026-12-19T00:00:00Z" },
        edge_fleet: { online_devices: 0, total_local_models: 0, avg_rtt_ms: null, pending_rpcs: 0, devices: [] },
        rsi_judge: { configured: true, source: "server_fallback", tripped: false, daily_tokens: 5000, daily_max_tokens: 2000000, skipped_no_key_jobs: 0 },
        failure_signals: {},
      });
    }
    if (u.pathname.endsWith("/ops/http-errors")) {
      return Response.json({ total: 0, by_status: {} });
    }
    if (u.pathname.endsWith("/ops/alerts")) {
      return Response.json({
        health: " alert ",
        notification_readiness: "READY",
        monitors: [
          { monitor: "heartbeat", observation: "ok", reason: "heartbeat_age" },
          { monitor: "queue", observation: "   ", reason: "monitor_not_observed_or_stale" },
          { monitor: "daily_cost", observation: "NORMAL" },
          { monitor: "model_errors", observation: "alert" },
          { monitor: "backup" },
          { monitor: "rsi_judge_fuse", observation: "OK" },
          { monitor: "rsi_guardrail", observation: " warn " },
        ],
      });
    }
    if (u.pathname.endsWith("/ops/metrics/recent")) {
      return Response.json({
        items: [
          {
            id: 501,
            kind: "study_chat",
            model: "deepseek-chat",
            provider: "deepseek",
            transport: "server_env",
            duration_ms: 820,
            ttft_ms: 190,
            total_tokens: 940,
            ok: true,
            error_kind: null,
            finish_reason: "stop",
            stream: true,
            trace_id: "trace-a11y-001",
            created_at: "2026-12-19T00:00:00Z",
          },
        ],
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

    const overview = view.root.findByProps({ "data-testid": "dev-view-overview" });
    const overviewText = textOf(overview);

    // BUG-02: Alert monitors resolve `monitor` key + Chinese labels & honest tones, never defaulting missing status to is-ok
    const healthPill = view.root.findByProps({ "data-testid": "dev-alerts-health-pill" });
    assert.match(String(healthPill.props.className || ""), /\bis-err\b/);
    assert.match(textOf(healthPill), /告警\s*告警/);

    const feedbackCard = view.root.findByProps({ "data-testid": "agent-trajectory-feedback-card" });
    const feedbackCardText = textOf(feedbackCard);
    assert.match(feedbackCardText, /心跳存活.*正常/);
    assert.match(feedbackCardText, /任务队列.*待观测/);
    assert.match(feedbackCardText, /日预算水位.*正常/);
    assert.match(feedbackCardText, /模型异常率.*告警/);
    assert.match(feedbackCardText, /数据库备份.*待观测/);
    assert.match(feedbackCardText, /RSI 评审熔断.*正常/);
    assert.match(feedbackCardText, /RSI 灰度护栏.*有警告/);
    assert.doesNotMatch(feedbackCardText, /:\s*UNKNOWN|\bUNKNOWN\b/);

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

    // BUG-05: Exam funnel filters out USER_FEEDBACK_* and humanizes exam error codes
    assert.doesNotMatch(overviewText, /USER_FEEDBACK_INACCURATE/);
    assert.doesNotMatch(overviewText, /AI_LIVE_GENERATION_INVALID/);
    assert.match(overviewText, /出卷格式校验未通过\s*×\s*2/);

    // NEW-BUG-10 (part 1): RSI Judge source humanized, never raw `server_fallback`
    assert.match(overviewText, /服务端默认配置/);
    assert.doesNotMatch(overviewText, /server_fallback/);

    // BUG-06: Recent calls trace row uses a single semantic <button> tab stop while preserving row click
    const recentCard = view.root.findByProps({ "data-testid": "dev-recent-calls-card" });
    const traceRow = recentCard.findAllByType("tr").find((r) => String(r.props.className || "").includes("is-clickable"));
    assert.ok(traceRow, "Expected clickable trace row");
    assert.equal(traceRow.props.tabIndex, undefined, "Trace <tr> must not duplicate focus stop alongside semantic button");

    const traceBtn = traceRow.findAllByType("button")[0];
    assert.ok(traceBtn, "Trace row must include a semantic button trigger");
    assert.equal(traceBtn.props["aria-expanded"], false);

    let stopped = false;
    await act(async () => {
      traceBtn.props.onClick({
        stopPropagation() {
          stopped = true;
        },
      });
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(stopped, true);
    assert.ok(requested.some((p) => p.endsWith("/ops/traces/trace-a11y-001")));
    assert.ok(view.root.findByProps({ "data-testid": "dev-inline-otel-drawer" }));
    assert.equal(traceRow.findAllByType("button")[0].props["aria-expanded"], true);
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
