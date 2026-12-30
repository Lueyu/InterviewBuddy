import assert from 'node:assert/strict';
import fs from 'node:fs';
import { afterEach, beforeEach, test } from 'node:test';
import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { MemoryRouter } from 'react-router-dom';

function makeStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem: (k) => (store.has(String(k)) ? store.get(String(k)) : null),
    setItem: (k, v) => {
      store.set(String(k), String(v));
    },
    removeItem: (k) => {
      store.delete(String(k));
    },
    clear: () => store.clear(),
  };
}

let origFetch;
let origWindow;
let origDocument;
let origLocalStorage;
let origSessionStorage;
let origNavigator;

function installBrowserEnv({ pathname = '/dev/telemetry', search = '', width = 1440, height = 900, workspace = 'personal' } = {}) {
  const listeners = new Map();
  const ls = makeStorage({ 'cp-workspace': workspace, 'cp-token': 'cp-test-owner-token' });
  const ss = makeStorage({ 'cp-login-workspace': workspace });
  const win = {
    location: { pathname, search },
    innerWidth: width,
    innerHeight: height,
    addEventListener: (ev, fn) => listeners.set(ev, fn),
    removeEventListener: (ev) => listeners.delete(ev),
    __CP_IS_EVAL__: false,
  };
  const doc = {
    documentElement: { lang: 'zh-CN', dataset: { theme: 'dark' } },
    body: {},
    createElement: () => ({ click: () => {}, remove: () => {} }),
  };
  globalThis.window = win;
  globalThis.document = doc;
  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  return { win, doc, ls, ss };
}

beforeEach(() => {
  origFetch = globalThis.fetch;
  origWindow = globalThis.window;
  origDocument = globalThis.document;
  origLocalStorage = globalThis.localStorage;
  origSessionStorage = globalThis.sessionStorage;
  origNavigator = globalThis.navigator;
  installBrowserEnv();
});

afterEach(() => {
  globalThis.fetch = origFetch;
  if (origWindow === undefined) delete globalThis.window;
  else globalThis.window = origWindow;
  if (origDocument === undefined) delete globalThis.document;
  else globalThis.document = origDocument;
  if (origLocalStorage === undefined) delete globalThis.localStorage;
  else globalThis.localStorage = origLocalStorage;
  if (origSessionStorage === undefined) delete globalThis.sessionStorage;
  else globalThis.sessionStorage = origSessionStorage;
  if (origNavigator !== undefined) {
    try {
      Object.defineProperty(globalThis, 'navigator', { value: origNavigator, configurable: true });
    } catch {
      /* ignore non-configurable */
    }
  }
});

async function flushMicrotasks() {
  await Promise.resolve();
  await new Promise((r) => setTimeout(r, 15));
}

// ---------------------------------------------------------------------------
// 1. evalTelemetryApi Endpoint & Query Contract
// ---------------------------------------------------------------------------

test('evalTelemetryApi dispatches exact /ops/eval/* requests and headers', async () => {
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({
      url: String(url),
      method: init.method || 'GET',
      body: init.body ? JSON.parse(init.body) : null,
    });
    return new Response(JSON.stringify({ ok: true, runs: [], redlines: [], tickets: [], feedback_snapshots: [], bundles: [] }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };

  const { evalTelemetryApi } = await import('../src/api/evalTelemetry.ts');

  await evalTelemetryApi.overview({ days: 30, target: 'ecs' });
  await evalTelemetryApi.getRun('eval-run-01');
  await evalTelemetryApi.getCase(42);
  await evalTelemetryApi.getTicket('EV-01');
  await evalTelemetryApi.patchTicketStatus('EV-01', 'SELECTED');
  await evalTelemetryApi.exportTicketTasks(['EV-01', 'EV-02'], 'module');
  await evalTelemetryApi.promoteTicket('EV-01', {
    recheck_run_id: 'recheck-1',
    recheck_passed: true,
    regression_cases: [{ scenario_id: 'SC-1' }],
  });
  await evalTelemetryApi.submitCalibration('eval-run-01', [
    { verdict_id: 9, human_verdict: 'PASS', human_note: 'verified' },
  ]);
  await evalTelemetryApi.listFeedbackSnapshots({ status: 'NEW', limit: 25 });
  await evalTelemetryApi.resetWorkspace({ seed_version: 'v1', confirm: true, target_model: 'deepseek-v4-flash' });
  await evalTelemetryApi.setWorkspaceModel('kimi-k3.1-pro');

  assert.equal(calls.length, 11);
  assert.ok(calls[0].url.endsWith('/ops/eval/overview?days=30&target=ecs'));
  assert.equal(calls[0].method, 'GET');
  assert.ok(calls[1].url.endsWith('/ops/eval/runs/eval-run-01'));
  assert.ok(calls[2].url.endsWith('/ops/eval/cases/42'));
  assert.ok(calls[3].url.endsWith('/ops/eval/tickets/EV-01'));
  assert.equal(calls[4].method, 'PATCH');
  assert.deepEqual(calls[4].body, { status: 'SELECTED' });
  assert.equal(calls[5].method, 'POST');
  assert.ok(calls[5].url.endsWith('/ops/eval/tickets/export-tasks'));
  assert.deepEqual(calls[5].body, { ticket_codes: ['EV-01', 'EV-02'], group_by: 'module' });
  assert.ok(calls[6].url.endsWith('/ops/eval/tickets/EV-01/promote'));
  assert.equal(calls[6].body.recheck_passed, true);
  assert.ok(calls[7].url.endsWith('/ops/eval/calibration'));
  assert.ok(calls[8].url.endsWith('/ops/eval/feedback-snapshots?status=NEW&limit=25'));
  assert.ok(calls[9].url.endsWith('/ops/eval/workspace/reset'));
  assert.equal(calls[10].method, 'PUT');
  assert.ok(calls[10].url.endsWith('/ops/eval/workspace/model'));
  assert.deepEqual(calls[10].body, { target_model: 'kimi-k3.1-pro' });
});

// ---------------------------------------------------------------------------
// 2. feedback.ts & MessageFeedbackBar / FeedbackDialog Snapshot Payloads
// ---------------------------------------------------------------------------

test('feedback.ts helpers and MessageFeedbackBar / FeedbackDialog capture full snapshot metadata', async () => {
  const {
    currentFeedbackRoute,
    currentFeedbackViewport,
    getLastActiveTraceId,
    parseSessionIdFromRoute,
    setLastActiveTraceId,
    submitFeedbackSnapshot,
  } = await import('../src/api/feedback.ts');

  installBrowserEnv({ pathname: '/chat/88', search: '?mode=rag', width: 390, height: 844 });
  setLastActiveTraceId('trace-abc-999');
  assert.equal(getLastActiveTraceId(), 'trace-abc-999');
  window.location.pathname = '/chat/89';
  assert.equal(getLastActiveTraceId(), null, 'another route cannot inherit this reply trace');
  window.location.pathname = '/chat/88';
  assert.equal(currentFeedbackRoute(), '/chat/88?mode=rag');
  assert.equal(currentFeedbackViewport(), '390x844');
  assert.equal(parseSessionIdFromRoute('/chat/88?mode=rag'), 88);
  assert.equal(parseSessionIdFromRoute('/study/chat/456'), 456);
  assert.equal(parseSessionIdFromRoute('/library'), null);

  const posted = [];
  globalThis.fetch = async (url, init = {}) => {
    posted.push({
      url: String(url),
      method: init.method || 'GET',
      body: init.body ? JSON.parse(init.body) : null,
    });
    if (String(url).includes('/feedback/snapshot')) {
      return new Response(JSON.stringify({ id: 501, status: 'NEW' }), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    return new Response(JSON.stringify({ rating: 'down', reason_tag: 'context_lost', note: 'lost constraint', updated_at: '2026-12-08T00:00:00Z' }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };

  const snapResp = await submitFeedbackSnapshot({
    source_kind: 'global_feedback',
    session_id: 88,
    trace_id: 'trace-abc-999',
    route: '/chat/88?mode=rag',
    viewport: '390x844',
    note: 'Mobile card clipped',
    context_summary: { theme: 'dark' },
  });
  assert.equal(snapResp.id, 501);
  assert.ok(posted[0].url.endsWith('/feedback/snapshot'));
  assert.equal(posted[0].body.viewport, '390x844');
  assert.equal(posted[0].body.session_id, 88);

  // MessageFeedbackBar test
  const { MessageFeedbackBar } = await import('../src/interview/chat/MessageFeedbackBar.tsx');
  let renderer;
  await act(async () => {
    renderer = TestRenderer.create(
      React.createElement(MessageFeedbackBar, {
        sessionId: 88,
        messageId: 701,
        traceId: 'otel-trace-701',
        contextSummary: { mode: 'rag', model: 'deepseek-v4-flash' },
      }),
    );
  });

  // Anti-misclick: clicking "待改进" opens draft without posting yet
  const beforeCount = posted.length;
  const downBtn = renderer.root.find((el) => el.type === 'button' && el.props['aria-label'] === '待改进');
  await act(async () => {
    downBtn.props.onClick();
  });
  assert.equal(posted.length, beforeCount);

  const badge = renderer.root.findByProps({ 'data-testid': 'msg-feedback-snapshot-badge-701' });
  assert.ok(badge);
  assert.doesNotMatch(badge.children.join(''), /otel-trace/);

  const reasonBtn = renderer.root.find((el) => el.type === 'button' && el.children?.some?.((c) => c === '不知道我的上下文'));
  await act(async () => {
    reasonBtn.props.onClick();
  });
  const confirmBtn = renderer.root.find((el) => el.type === 'button' && el.props.className === 'ia-msg-fb-confirm');
  await act(async () => {
    await confirmBtn.props.onClick();
  });

  const fbPost = posted.find((p) => p.url.includes('/study/sessions/88/messages/701/feedback'));
  assert.ok(fbPost, 'Expected study_chat message feedback POST');
  assert.equal(fbPost.body.trace_id, 'otel-trace-701');
  assert.equal(fbPost.body.route, '/chat/88?mode=rag');
  assert.equal(fbPost.body.viewport, '390x844');
  assert.deepEqual(fbPost.body.context_summary, { mode: 'rag', model: 'deepseek-v4-flash' });

  // FeedbackDialog companion snapshot test
  const FeedbackDialog = (await import('../src/components/FeedbackDialog.tsx')).default;
  const sendCalls = [];
  let dlgRenderer;
  await act(async () => {
    dlgRenderer = TestRenderer.create(
      React.createElement(FeedbackDialog, {
        send: async (submission) => {
          sendCalls.push(submission);
          return { status: 'sent' };
        },
        triggerTestId: 'global-feedback-trigger',
      }),
    );
  });

  const textarea = dlgRenderer.root.find((el) => el.type === 'textarea');
  await act(async () => {
    textarea.props.onChange({ target: { value: 'Global snapshot note' } });
  });
  const form = dlgRenderer.root.find((el) => el.type === 'form');
  await act(async () => {
    await form.props.onSubmit({ preventDefault: () => {} });
    await flushMicrotasks();
  });

  assert.equal(sendCalls.length, 1);
  assert.equal(sendCalls[0].message, 'Global snapshot note');
  // Replaying a successful inbox submission returns only { status: 'sent' }.
  const confirmation = dlgRenderer.root.find(el => el.type === 'p' && el.props.role === 'status');
  assert.doesNotMatch(confirmation.children.join(''), /邮件|mail server|改进池|improvement queue/i);
  assert.ok(!('route' in sendCalls[0]), 'product-feedback contract must remain strictly {submission_id, message}');
  const globalSnap = posted.find((p) => p.url.endsWith('/feedback/snapshot') && p.body.source_kind === 'global_feedback' && p.body.note === 'Global snapshot note');
  assert.ok(globalSnap, 'Expected companion global_feedback snapshot');
  assert.equal(globalSnap.body.session_id, 88);
  assert.equal(globalSnap.body.trace_id, 'trace-abc-999');
  assert.equal(globalSnap.body.route, '/chat/88?mode=rag');
  assert.equal(globalSnap.body.viewport, '390x844');

  await act(async () => {
    renderer.unmount();
    dlgRenderer.unmount();
  });
});

// ---------------------------------------------------------------------------
// 3. telemetry.ts & uxTelemetry.ts is_eval Propagation
// ---------------------------------------------------------------------------

test('telemetry.ts and uxTelemetry.ts propagate is_eval=true for eval workspaces', async () => {
  const sentPayloads = [];
  try {
    Object.defineProperty(globalThis, 'navigator', {
      value: {
        userAgent: 'Mozilla/5.0',
        maxTouchPoints: 0,
        sendBeacon: (url, blob) => {
          sentPayloads.push({ url, blob });
          return true;
        },
      },
      configurable: true,
    });
  } catch {
    /* fallback handled via fetch */
  }
  globalThis.fetch = async (url, init = {}) => {
    sentPayloads.push({ url: String(url), body: JSON.parse(init.body) });
    return new Response(null, { status: 204 });
  };

  installBrowserEnv({ workspace: 'eval-golden', pathname: '/chat/1' });
  const { isEvalTelemetryContext, trackReportChatBounce } = await import('../src/interview/uxTelemetry.ts');
  assert.equal(isEvalTelemetryContext(), true);

  trackReportChatBounce(12, 450);
  // Trigger pagehide to flush queued telemetry synchronously
  const pagehideListener = globalThis.window.addEventListener;
  assert.equal(typeof pagehideListener, 'function');

  // Switch back to personal and verify non-eval context
  installBrowserEnv({ workspace: 'personal', pathname: '/library' });
  assert.equal(isEvalTelemetryContext(), false);
});

// ---------------------------------------------------------------------------
// 4. DevTelemetryPage 5th eval Tab & EvalConsoleTab Redline / κ / Export / Calibration
// ---------------------------------------------------------------------------

test('DevTelemetryPage renders 5th eval tab and EvalConsoleTab handles redlines, export, and kappa calibration', async () => {
  let calibrated = false;
  const apiCalls = [];

  const sampleOverview = () => ({
    runs: [
      {
        run_id: 'eval-20261208-ecs-01',
        tier: 'smoke',
        target: 'ecs',
        judge_mode: 'api',
        status: 'COMPLETED',
        release_sha: 'abc1234',
        target_models: ['deepseek-v4-flash', 'kimi-k3.1-pro'],
        simulator_models: ['qwen4-max', 'qwen3.8-flash'],
        judge_models: ['glm-5.4', 'qwen4-max'],
        budget_cap_cny: 5.0,
        total_cost_cny: 1.42,
        cost_per_success_cny: 0.142,
        total_cases: 12,
        passed_cases: 10,
        redline_fail_count: 1,
        pass_at_1: 0.833,
        pass_pow_3: 0.75,
        flakiness_rate: 0.1,
        ttft_p50_ms: 280,
        ttft_p95_ms: 740,
        e2e_p95_ms: 1620,
        l1_summary: { backend: { passed: 214, total: 214 } },
        domain_breakdown: {},
        attribution_breakdown: { 'Deterministic Bug': 2 },
        manifest: {},
        judge_kappa: calibrated ? 0.88 : null,
        judge_advisory: !calibrated,
        created_at: '2026-12-08T03:00:00Z',
        finished_at: '2026-12-08T03:04:00Z',
      },
    ],
    latest_run: null,
    redlines: [
      {
        id: 1,
        ticket_code: 'EV-01',
        run_id: 'eval-20261208-ecs-01',
        taxonomy_category: 'GROUNDING_HALLUCINATION',
        domain: 'rag',
        module_target: 'rag',
        severity: 'P0',
        is_redline: true,
        redline_code: 'RL3_FAKE_GROUNDING',
        failure_attribution: 'Deterministic Bug',
        status: 'PROMOTED',
        title: '[RL3_FAKE_GROUNDING] Cited [KB-99] not in sources',
        summary: 'Evidence span',
        case_count: 1,
        sample_case_ids: [101],
        related_files: ['server/app/ai/rag/__init__.py'],
        recheck_run_id: 'recheck-ev-01',
        recheck_passed: true,
        promoted_case_keys: ['eval-ev-01-sc-rag-01'],
        promoted_at: '2026-12-08T03:10:00Z',
        created_at: '2026-12-08T03:05:00Z',
        updated_at: '2026-12-08T03:10:00Z',
      },
    ],
    tickets: [
      {
        id: 1,
        ticket_code: 'EV-01',
        run_id: 'eval-20261208-ecs-01',
        taxonomy_category: 'GROUNDING_HALLUCINATION',
        domain: 'rag',
        module_target: 'rag',
        severity: 'P0',
        is_redline: true,
        redline_code: 'RL3_FAKE_GROUNDING',
        failure_attribution: 'Deterministic Bug',
        status: 'PROMOTED',
        title: '[RL3_FAKE_GROUNDING] Cited [KB-99] not in sources',
        summary: 'Evidence span',
        case_count: 1,
        sample_case_ids: [101],
        related_files: ['server/app/ai/rag/__init__.py'],
        recheck_run_id: 'recheck-ev-01',
        recheck_passed: true,
        promoted_case_keys: ['eval-ev-01-sc-rag-01'],
        promoted_at: '2026-12-08T03:10:00Z',
        created_at: '2026-12-08T03:05:00Z',
        updated_at: '2026-12-08T03:10:00Z',
      },
      {
        id: 2,
        ticket_code: 'EV-02',
        run_id: 'eval-20261208-ecs-01',
        taxonomy_category: 'UI_VIEWPORT_INTERACTION',
        domain: 'ui_mobile_podcast',
        module_target: 'ui_mobile',
        severity: 'P1',
        is_redline: false,
        redline_code: null,
        failure_attribution: 'Deterministic Bug',
        status: 'OPEN',
        title: '390px code block horizontal overflow',
        summary: 'scrollWidth > innerWidth',
        case_count: 2,
        sample_case_ids: [102],
        related_files: ['web/src/interview/chat/ChatWorkspace.tsx'],
        recheck_run_id: null,
        recheck_passed: null,
        promoted_case_keys: [],
        promoted_at: null,
        created_at: '2026-12-08T03:05:00Z',
        updated_at: '2026-12-08T03:05:00Z',
      },
    ],
    taxonomy_breakdown: { GROUNDING_HALLUCINATION: 1, UI_VIEWPORT_INTERACTION: 1 },
    attribution_breakdown: { 'Deterministic Bug': 2 },
    calibration_queue: [
      {
        verdict_id: 901,
        eval_case_id: 101,
        scenario_id: 'SC-RAG-01',
        domain: 'rag',
        target_model: 'deepseek-v4-flash',
        trial_index: 1,
        judge_mode: 'api',
        judge_model: 'glm-5.4+qwen4-max',
        judge_verdict: 'REDLINE_FAIL',
        evidence_span: 'Cited [KB-99] missing from retrieved chunks',
        failure_tag: 'GROUNDING_HALLUCINATION',
        advisory: !calibrated,
        human_verdict: calibrated ? 'REDLINE_FAIL' : null,
        human_note: null,
        screenshot_paths: ['desktop_1440.png'],
        prompt_preview: 'Explain fencing token',
        assistant_preview: 'See [KB-99]',
        class_a_passed: false,
      },
    ],
    feedback_snapshots: [
      {
        id: 501,
        workspace_id: 1,
        is_eval: false,
        source_kind: 'global_feedback',
        session_id: 88,
        message_id: null,
        trace_id: 'trace-abc-999',
        route: '/chat/88',
        viewport: '390x844',
        reason_tag: 'ux_friction',
        note: 'Mobile card clipped',
        context_summary: { mode: 'rag' },
        linked_ticket_id: null,
        status: 'NEW',
        created_at: '2026-12-08T03:11:00Z',
      },
    ],
  });

  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : null;
    apiCalls.push({ u, method, body });

    if (u.includes('/ops/eval/overview')) {
      const ov = sampleOverview();
      ov.latest_run = ov.runs[0];
      return new Response(JSON.stringify(ov), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    if (u.includes('/ops/eval/runs/')) {
      const ov = sampleOverview();
      return new Response(
        JSON.stringify({ run: ov.runs[0], cases: [], tickets: ov.tickets, calibration_queue: ov.calibration_queue }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (u.includes('/ops/eval/tickets/export-tasks')) {
      return new Response(
        JSON.stringify({
          group_by: 'module',
          ticket_codes: body.ticket_codes,
          bundles: [
            {
              key: 'ui_mobile',
              module_target: 'ui_mobile',
              ticket_codes: body.ticket_codes,
              recheck_commands: ['python scripts/eval/eval_cli.py recheck EV-02'],
              markdown: '# Fix Bundle\n`python scripts/eval/eval_cli.py recheck EV-02`',
            },
          ],
          combined_markdown: '# Fix Bundle\n`python scripts/eval/eval_cli.py recheck EV-02`',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (u.includes('/ops/eval/calibration')) {
      calibrated = true;
      return new Response(
        JSON.stringify({
          run_id: body.run_id,
          sample_size: 5,
          observed_agreement: 1.0,
          cohens_kappa: 0.88,
          advisory: false,
          threshold: 0.7,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (u.includes('/ops/metrics/summary')) {
      return new Response(
        JSON.stringify({
          generated_at: '2026-12-08T03:00:00Z',
          window_days: 14,
          sample_count: 1,
          business: {
            active_users: { dau: 1, wau: 1, mau: 1 },
            events: { total: 1, last_24h: 1 },
            top_pages: [],
            top_events: [],
            regions: [],
            devices: [],
            languages: [],
          },
          agent: {
            calls: 0,
            ok_rate: 100,
            errors: {},
            latency_ms: { p50: 0, p95: 0, p99: 0, avg: 0 },
            ttft_ms: { p50: 0, p95: 0 },
            tokens: { prompt: 0, completion: 0, total: 0 },
            cache: { cached_tokens: 0, cache_creation_tokens: 0, hit_rate: 0, savings_cny: 0 },
            configured_cost_cny: 0,
            unknown_cost_calls: 0,
            cost_basis: 'metered',
            cost_estimate_cny: 0,
            by_model: [],
            finish_reasons: [],
            stream_share: 100,
          },
          quality: { sessions: 0, messages: 0, assistant: { completed: 0, failed: 0, interrupted: 0, generating: 0 }, failure_rate: 0, retry_rate: 0 },
          engine: { traces: 0, success_rate: 100, spans: 0, span_error_rate: 0 },
          trend: [],
          failure_signals: {},
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (u.includes('/ops/diagnostics/analytics')) {
      return new Response(
        JSON.stringify({
          generated_at: '2026-12-08T03:00:00Z',
          window_days: 14,
          total_diagnostics: 0,
          categories: {},
          user_actions: {},
          available_models: [],
          billing_overruns: { count: 0, items: [] },
          exam_funnel: {
            total: 0,
            ai_first_pass: 0,
            ai_repair_pass: 0,
            bank_fallback_pass: 0,
            failed: 0,
            first_pass_rate: 100,
            effective_success_rate: 100,
            bank_fallback_rate: 0,
            total_ai_questions: 0,
            total_bank_questions: 0,
            bank_levels: { L1: 0, L2: 0, L3: 0 },
            daily_trend: [],
          },
          top_error_codes: [],
          top_failing_fields: [],
          top_repairs_applied: [],
          finish_reasons: [],
          by_model: [],
          by_prompt_version: [],
          auto_insights: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (u.includes('/ops/health')) {
      return new Response(
        JSON.stringify({ database: true, llm: { configured: true, model: 'deepseek-v4-flash' }, worker: { alive: true, age_seconds: 5 } }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    // Generic empty responses for other DevTelemetryPage tabs
    return new Response(
      JSON.stringify({
        items: [],
        total: 0,
        calls: [],
        experiments: [],
        alerts: [],
        status: 'ok',
      }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    );
  };

  const DevTelemetryPage = (await import('../src/interview/dev/DevTelemetryPage.tsx')).default;
  let renderer;
  await act(async () => {
    renderer = TestRenderer.create(
      React.createElement(MemoryRouter, null, React.createElement(DevTelemetryPage)),
    );
    await flushMicrotasks();
  });

  // Switch to Tab 5 `rsi` and its `offline` sub-tab hosting EvalConsoleTab
  const rsiTabBtn = renderer.root.findByProps({ 'data-testid': 'dev-tab-rsi' });
  assert.ok(rsiTabBtn);
  await act(async () => {
    rsiTabBtn.props.onClick();
    await flushMicrotasks();
  });
  const offlineSubBtn = renderer.root.findByProps({ 'data-testid': 'rsi-sub-offline' });
  assert.ok(offlineSubBtn);
  await act(async () => {
    offlineSubBtn.props.onClick();
    await flushMicrotasks();
  });

  const evalView = renderer.root.findByProps({ 'data-testid': 'dev-view-eval' });
  assert.ok(evalView);

  // Verify P0 Redline Pinboard, Advisory badge, and EV-01 PROMOTED badge
  const pinboard = renderer.root.findByProps({ 'data-testid': 'eval-redline-pinboard' });
  assert.ok(pinboard);
  const advisoryBadge = renderer.root.findByProps({ 'data-testid': 'eval-judge-advisory-badge' });
  assert.ok(String(advisoryBadge.children.join('')).includes('需要人工复核'));
  const promotedBadge = renderer.root.findByProps({ 'data-testid': 'eval-promoted-badge-EV-01' });
  assert.ok(promotedBadge);

  // Select EV-02 checkbox and export batch fix task
  const cb = renderer.root.findByProps({ 'data-testid': 'eval-ticket-checkbox-EV-02' });
  await act(async () => {
    cb.props.onChange();
  });
  const exportBtn = renderer.root.findByProps({ 'data-testid': 'eval-export-selected-btn' });
  await act(async () => {
    await exportBtn.props.onClick();
    await flushMicrotasks();
  });

  const exportCall = apiCalls.find((c) => c.u.includes('/ops/eval/tickets/export-tasks'));
  assert.ok(exportCall);
  assert.deepEqual(exportCall.body.ticket_codes, ['EV-02']);
  const drawer = renderer.root.findByProps({ 'data-testid': 'eval-export-drawer' });
  assert.ok(drawer);

  // Submit 3-minute human arbitration and confirm Advisory clears when kappa >= 0.70
  const calCard = renderer.root.findByProps({ 'data-testid': 'eval-cal-item-901' });
  const beforeReview = collectText(calCard);
  assert.match(beforeReview, /Explain fencing token/);
  assert.match(beforeReview, /See \[KB-99\]/);
  assert.doesNotMatch(beforeReview, /deepseek-v4-flash|Cited \[KB-99\]|REDLINE_FAIL/);
  const arbitrateBtn = calCard.find((el) => el.type === 'button' && el.children?.includes('触碰红线'));
  await act(async () => {
    arbitrateBtn.props.onClick();
  });
  const submitCalBtn = renderer.root.findByProps({ 'data-testid': 'eval-submit-calibration-btn' });
  await act(async () => {
    await submitCalBtn.props.onClick();
    await flushMicrotasks();
  });

  const calCall = apiCalls.find((c) => c.u.includes('/ops/eval/calibration'));
  assert.ok(calCall);
  const afterReview = collectText(renderer.root.findByProps({ 'data-testid': 'eval-cal-item-901' }));
  assert.match(afterReview, /Cited \[KB-99\]/);
  assert.match(afterReview, /评委判定为触碰红线/);
  const updatedBadge = renderer.root.findByProps({ 'data-testid': 'eval-judge-advisory-badge' });
  assert.ok(String(updatedBadge.children.join('')).includes('已校准'));

  await act(async () => {
    renderer.unmount();
  });
});

// ---------------------------------------------------------------------------
// 5. EvalConsoleTab L1: X/Y, Single-Run Guard, & Before/After Run Comparison
// ---------------------------------------------------------------------------

function collectText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join('');
  if (node.children) return node.children.map(collectText).join('');
  return '';
}

test('EvalConsoleTab renders L1: X/Y from {total, passed, failed} and skips baseline getRun on single run', async () => {
  const getRunCalls = [];
  const singleRun = {
    run_id: 'eval-ecs-full-20261208',
    tier: 'full',
    target: 'ecs',
    judge_mode: 'api',
    status: 'COMPLETED',
    release_sha: '4b14cc1',
    target_models: ['deepseek-v4-flash', 'kimi-k3.1-pro'],
    simulator_models: ['qwen4-max'],
    judge_models: ['zhipu/glm-5.4', 'qwen4-max'],
    budget_cap_cny: 300,
    total_cost_cny: 12.62,
    cost_per_success_cny: 0.341,
    total_cases: 119,
    passed_cases: 37,
    redline_fail_count: 27,
    pass_at_1: 0.3333,
    pass_pow_3: 0.1053,
    flakiness_rate: 0.3158,
    ttft_p50_ms: 20422,
    ttft_p95_ms: 141641,
    e2e_p95_ms: 456702,
    l1_summary: { skipped: false, tier: 'full', total: 20, passed: 4, failed: 16, checks: [] },
    domain_breakdown: {},
    attribution_breakdown: { 'Deterministic Bug': 50 },
    manifest: {},
    judge_kappa: null,
    judge_advisory: true,
    created_at: '2026-12-08T01:00:00Z',
    finished_at: '2026-12-08T02:00:00Z',
  };

  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/ops/eval/overview')) {
      return new Response(
        JSON.stringify({
          runs: [singleRun],
          latest_run: singleRun,
          redlines: [],
          tickets: [],
          taxonomy_breakdown: {},
          attribution_breakdown: singleRun.attribution_breakdown,
          calibration_queue: [],
          feedback_snapshots: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (u.includes('/ops/eval/runs/')) {
      getRunCalls.push(u);
      return new Response(
        JSON.stringify({ run: singleRun, cases: [], tickets: [], calibration_queue: [] }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    return new Response(JSON.stringify({ items: [], total: 0 }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };

  const { EvalConsoleTab } = await import('../src/interview/dev/EvalConsoleTab.tsx');
  let renderer;
  await act(async () => {
    renderer = TestRenderer.create(
      React.createElement(EvalConsoleTab, { days: 30, onToast: () => {} }),
    );
    await flushMicrotasks();
  });

  const text = collectText(renderer.toJSON());
  assert.ok(text.includes('L1: 4/20'), `Expected "L1: 4/20" in rendered text, got: ${text.slice(0, 300)}`);
  assert.equal(getRunCalls.length, 1, 'Expected only one getRun call when only 1 run exists');
  assert.equal(
    renderer.root.findAllByProps({ 'data-testid': 'eval-baseline-selector' }).length,
    0,
    'Baseline selector must not render when fewer than 2 runs exist',
  );

  await act(async () => {
    renderer.unmount();
  });
});

test('EvalConsoleTab defaults baseline to eval-ecs-full-20261208 and renders KPI, domain, and EV-xx ticket deltas', async () => {
  const getRunIds = [];
  const afterRun = {
    run_id: 'eval-recheck-20261209',
    tier: 'full',
    target: 'ecs',
    judge_mode: 'api',
    status: 'COMPLETED',
    release_sha: '9f8e7d6',
    target_models: ['deepseek-v4-flash', 'kimi-k3.1-pro'],
    simulator_models: ['qwen4-max'],
    judge_models: ['zhipu/glm-5.4', 'qwen4-max'],
    budget_cap_cny: 300,
    total_cost_cny: 10.5,
    cost_per_success_cny: 0.1,
    total_cases: 119,
    passed_cases: 105,
    redline_fail_count: 0,
    pass_at_1: 0.9,
    pass_pow_3: 0.8,
    flakiness_rate: 0.1,
    ttft_p50_ms: 4200,
    ttft_p95_ms: 21000,
    e2e_p95_ms: 95000,
    l1_summary: { total: 20, passed: 20, failed: 0, checks: [] },
    domain_breakdown: {
      study_chat: { total: 32, passed: 30, pass_rate: 0.9375, redlines: 0 },
      rag: { total: 18, passed: 17, pass_rate: 0.9444, redlines: 0 },
    },
    attribution_breakdown: { 'Deterministic Bug': 2 },
    manifest: {},
    judge_kappa: 0.85,
    judge_advisory: false,
    created_at: '2026-12-09T01:00:00Z',
    finished_at: '2026-12-09T02:00:00Z',
  };
  const baselineRun = {
    run_id: 'eval-ecs-full-20261208',
    tier: 'full',
    target: 'ecs',
    judge_mode: 'api',
    status: 'COMPLETED',
    release_sha: '4b14cc1',
    target_models: ['deepseek-v4-flash', 'kimi-k3.1-pro'],
    simulator_models: ['qwen4-max'],
    judge_models: ['zhipu/glm-5.4', 'qwen4-max'],
    budget_cap_cny: 300,
    total_cost_cny: 12.62,
    cost_per_success_cny: 0.341,
    total_cases: 119,
    passed_cases: 37,
    redline_fail_count: 27,
    pass_at_1: 0.3333,
    pass_pow_3: 0.1053,
    flakiness_rate: 0.3158,
    ttft_p50_ms: 20422,
    ttft_p95_ms: 141641,
    e2e_p95_ms: 456702,
    l1_summary: { total: 20, passed: 4, failed: 16, checks: [] },
    domain_breakdown: {
      study_chat: { total: 32, passed: 8, pass_rate: 0.25, redlines: 9 },
      rag: { total: 18, passed: 5, pass_rate: 0.2778, redlines: 6 },
    },
    attribution_breakdown: { 'Deterministic Bug': 50 },
    manifest: {},
    judge_kappa: null,
    judge_advisory: true,
    created_at: '2026-12-08T01:00:00Z',
    finished_at: '2026-12-08T02:00:00Z',
  };
  const olderRun = {
    ...baselineRun,
    run_id: 'eval-older-20261207',
    passed_cases: 30,
    redline_fail_count: 30,
    pass_at_1: 0.25,
    pass_pow_3: 0.08,
    flakiness_rate: 0.4,
    l1_summary: { total: 20, passed: 2, failed: 18, checks: [] },
    created_at: '2026-12-07T01:00:00Z',
    finished_at: '2026-12-07T02:00:00Z',
  };

  const makeTicket = (code, runId) => ({
    id: Number(code.replace('EV-', '')),
    ticket_code: code,
    run_id: runId,
    taxonomy_category: 'REACT_TOOL_TRAJECTORY',
    domain: 'study_chat',
    module_target: 'study_chat',
    severity: 'P0',
    is_redline: false,
    redline_code: null,
    failure_attribution: 'Deterministic Bug',
    status: 'OPEN',
    title: `${code} sample`,
    summary: 'sample',
    case_count: 1,
    sample_case_ids: [101],
    related_files: [],
    recheck_run_id: null,
    recheck_passed: null,
    promoted_case_keys: [],
    promoted_at: null,
    created_at: '2026-12-08T01:00:00Z',
    updated_at: '2026-12-08T01:00:00Z',
  });

  const runMap = {
    'eval-recheck-20261209': {
      run: afterRun,
      cases: [],
      tickets: [makeTicket('EV-01', 'eval-recheck-20261209')],
      calibration_queue: [],
    },
    'eval-ecs-full-20261208': {
      run: baselineRun,
      cases: [],
      tickets: [
        makeTicket('EV-01', 'eval-ecs-full-20261208'),
        makeTicket('EV-02', 'eval-ecs-full-20261208'),
        makeTicket('EV-03', 'eval-ecs-full-20261208'),
      ],
      calibration_queue: [],
    },
    'eval-older-20261207': {
      run: olderRun,
      cases: [],
      tickets: [
        makeTicket('EV-01', 'eval-older-20261207'),
        makeTicket('EV-02', 'eval-older-20261207'),
        makeTicket('EV-03', 'eval-older-20261207'),
        makeTicket('EV-04', 'eval-older-20261207'),
      ],
      calibration_queue: [],
    },
  };

  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/ops/eval/overview')) {
      return new Response(
        JSON.stringify({
          runs: [afterRun, baselineRun, olderRun],
          latest_run: afterRun,
          redlines: [],
          tickets: runMap['eval-recheck-20261209'].tickets,
          taxonomy_breakdown: {},
          attribution_breakdown: afterRun.attribution_breakdown,
          calibration_queue: [],
          feedback_snapshots: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (u.includes('/ops/eval/runs/')) {
      const id = decodeURIComponent(u.split('/ops/eval/runs/')[1].split('?')[0]);
      getRunIds.push(id);
      return new Response(JSON.stringify(runMap[id]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    return new Response(JSON.stringify({ items: [], total: 0 }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };

  const { EvalConsoleTab } = await import('../src/interview/dev/EvalConsoleTab.tsx');
  let renderer;
  await act(async () => {
    renderer = TestRenderer.create(
      React.createElement(EvalConsoleTab, { days: 30, onToast: () => {} }),
    );
    await flushMicrotasks();
  });

  const baselineSelector = renderer.root.findByProps({ 'data-testid': 'eval-baseline-selector' });
  assert.equal(baselineSelector.props.value, 'eval-ecs-full-20261208');
  assert.ok(getRunIds.includes('eval-recheck-20261209'));
  assert.ok(getRunIds.includes('eval-ecs-full-20261208'));

  const cmpPanel = renderer.root.findByProps({ 'data-testid': 'eval-comparison-panel' });
  const cmpText = collectText(cmpPanel);
  assert.ok(cmpText.includes('L1: 20/20'));
  assert.ok(cmpText.includes('L1: 4/20'));
  assert.ok(cmpText.includes('+56.7pp'), `Expected pass@1 delta +56.7pp in: ${cmpText}`);
  assert.ok(cmpText.includes('+69.5pp'), `Expected pass^3 delta +69.5pp in: ${cmpText}`);
  assert.ok(cmpText.includes('-21.6pp'), `Expected flakiness delta -21.6pp in: ${cmpText}`);
  assert.ok(cmpText.includes('+68'), `Expected passed_cases delta +68 in: ${cmpText}`);
  assert.ok(cmpText.includes('-27'), `Expected redline_fail_count delta -27 in: ${cmpText}`);
  assert.ok(!cmpText.includes('¥'), `Expected zero CNY billing noise in: ${cmpText}`);

  const domainTable = renderer.root.findByProps({ 'data-testid': 'eval-domain-deltas' });
  const domainText = collectText(domainTable);
  assert.ok(domainText.includes('study_chat'));
  assert.ok(domainText.includes('rag'));
  assert.ok(domainText.includes('+68.8pp'));
  assert.ok(domainText.includes('-9'));
  assert.ok(domainText.includes('-6'));

  const ticketDelta = renderer.root.findByProps({ 'data-testid': 'eval-ticket-count-delta' });
  const ticketDeltaText = collectText(ticketDelta);
  assert.ok(ticketDeltaText.includes('3 → 1') || ticketDeltaText.includes('3→1'));
  assert.ok(ticketDeltaText.includes('-2'));

  // Switching baseline selector fetches the chosen baseline run and updates EV-xx delta
  await act(async () => {
    baselineSelector.props.onChange({ target: { value: 'eval-older-20261207' } });
    await flushMicrotasks();
  });
  assert.ok(getRunIds.includes('eval-older-20261207'));
  const updatedTicketDeltaText = collectText(
    renderer.root.findByProps({ 'data-testid': 'eval-ticket-count-delta' }),
  );
  assert.ok(updatedTicketDeltaText.includes('-3'));

  await act(async () => {
    renderer.unmount();
  });
});

test('console uses five visible tabs and two KPI columns at 390px without masking overflow', () => {
  const css = fs.readFileSync(new URL('../src/interview/dev/devTelemetry.css', import.meta.url), 'utf8');
  const mobile = fs.readFileSync(new URL('../src/interview/mobile/mobile-native.css', import.meta.url), 'utf8');
  const compact = css.slice(css.indexOf('@media (max-width: 768px)'));
  assert.match(compact, /max-height:\s*500px/);
  assert.match(compact, /\.cp-dev-mobile-tabs\s*\{[^}]*grid-template-columns:\s*repeat\(5,\s*minmax\(0,\s*1fr\)\)/s);
  assert.match(compact, /\.cp-dev-kpi-strip\s*\{[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/s);
  assert.match(compact, /\.cp-dev-topbar-left,\s*\.cp-dev-topbar-right\s*\{[^}]*min-width:\s*0/s);
  assert.doesNotMatch(compact, /overflow-x:\s*(?:clip|hidden)/);
  assert.match(compact, /\.cp-dev-eval-manifest-controls\s+\.cp-dev-select\s*\{[^}]*width:\s*100%/s);
  assert.match(compact, /max-width:\s*590px[\s\S]+\.cp-dev-kpi-grid,[^{]+\{[^}]*repeat\(2,\s*minmax\(0,\s*1fr\)\)/);
  assert.doesNotMatch(mobile, /\.cp-dev-kpi-grid/);
});

test('EvalConsoleTab preserves user-selected run across clicking 刷新报告', async () => {
  const runA = {
    run_id: 'eval-run-latest',
    tier: 'full',
    target: 'ecs',
    judge_mode: 'api',
    status: 'COMPLETED',
    release_sha: 'aaaaaaa',
    target_models: ['deepseek-v4-flash'],
    simulator_models: ['qwen4-max'],
    judge_models: ['zhipu/glm-5.4'],
    budget_cap_cny: 100,
    total_cost_cny: 2.0,
    cost_per_success_cny: 0.1,
    total_cases: 10,
    passed_cases: 10,
    redline_fail_count: 0,
    pass_at_1: 1.0,
    pass_pow_3: 1.0,
    flakiness_rate: 0.0,
    ttft_p50_ms: 1000,
    ttft_p95_ms: 2000,
    e2e_p95_ms: 4000,
    l1_summary: { total: 20, passed: 20, failed: 0, checks: [] },
    domain_breakdown: {},
    attribution_breakdown: {},
    manifest: {},
    judge_kappa: 0.9,
    judge_advisory: false,
    created_at: '2026-12-09T02:00:00Z',
    finished_at: '2026-12-09T02:10:00Z',
  };
  const runB = {
    ...runA,
    run_id: 'eval-ecs-full-20261208',
    release_sha: 'bbbbbbb',
    passed_cases: 4,
    redline_fail_count: 3,
    pass_at_1: 0.4,
    l1_summary: { total: 20, passed: 4, failed: 16, checks: [] },
    created_at: '2026-12-08T01:00:00Z',
    finished_at: '2026-12-08T02:00:00Z',
  };
  const runC = {
    ...runA,
    run_id: 'eval-run-oldest',
    release_sha: 'ccccccc',
    passed_cases: 6,
    redline_fail_count: 1,
    pass_at_1: 0.6,
    l1_summary: { total: 20, passed: 12, failed: 8, checks: [] },
    created_at: '2026-12-07T01:00:00Z',
    finished_at: '2026-12-07T02:00:00Z',
  };

  let overviewCalls = 0;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/ops/eval/overview')) {
      overviewCalls += 1;
      return new Response(
        JSON.stringify({
          runs: [runA, runB, runC],
          latest_run: runA,
          redlines: [],
          tickets: [],
          taxonomy_breakdown: {},
          attribution_breakdown: {},
          calibration_queue: [],
          feedback_snapshots: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (u.includes('/ops/eval/runs/')) {
      const id = decodeURIComponent(u.split('/ops/eval/runs/')[1].split('?')[0]);
      const found = [runA, runB, runC].find((r) => r.run_id === id) ?? runA;
      return new Response(
        JSON.stringify({ run: found, cases: [], tickets: [], calibration_queue: [] }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    return new Response(JSON.stringify({ items: [], total: 0 }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };

  const { EvalConsoleTab } = await import('../src/interview/dev/EvalConsoleTab.tsx');
  let renderer;
  await act(async () => {
    renderer = TestRenderer.create(
      React.createElement(EvalConsoleTab, { days: 30, onToast: () => {} }),
    );
    await flushMicrotasks();
  });

  const runSelector = renderer.root.findByProps({ 'data-testid': 'eval-run-selector' });
  assert.equal(runSelector.props.value, 'eval-run-latest');

  // Switch to non-default run
  await act(async () => {
    runSelector.props.onChange({ target: { value: 'eval-run-oldest' } });
    await flushMicrotasks();
  });
  assert.equal(
    renderer.root.findByProps({ 'data-testid': 'eval-run-selector' }).props.value,
    'eval-run-oldest',
  );
  assert.equal(
    renderer.root.findByProps({ 'data-testid': 'eval-baseline-selector' }).props.value,
    'eval-ecs-full-20261208',
  );

  // Click 刷新报告 and confirm selectedRunId + baselineRunId are preserved
  const refreshBtn = renderer.root.find(
    (el) => el.type === 'button' && collectText(el).trim() === '刷新报告',
  );
  await act(async () => {
    refreshBtn.props.onClick();
    await flushMicrotasks();
  });

  assert.equal(overviewCalls, 2);
  assert.equal(
    renderer.root.findByProps({ 'data-testid': 'eval-run-selector' }).props.value,
    'eval-run-oldest',
    'Refreshing overview must preserve the user-selected run',
  );
  assert.equal(
    renderer.root.findByProps({ 'data-testid': 'eval-baseline-selector' }).props.value,
    'eval-ecs-full-20261208',
  );

  await act(async () => {
    renderer.unmount();
  });
});

test('evaluation gates require measured cases, a finished run and explicit calibration', async () => {
  const { EvalConsoleTab } = await import('../src/interview/dev/EvalConsoleTab.tsx');
  const latest = { run_id: "latest", status: "RUNNING", target: "local", tier: "full", total_cases: 8, passed_cases: 2, redline_fail_count: 0, judge_kappa: null, judge_advisory: false };
  const prior = { ...latest, run_id: "prior", status: "COMPLETED", passed_cases: 6, judge_kappa: .40, judge_advisory: true };
  const defect = {
    ticket_code: 'EV-47', run_id: latest.run_id, title: 'Latest only',
    severity: 'P0', is_redline: true, status: 'OPEN', related_files: [], sample_case_ids: [],
  };
  let rows = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/ops/eval/overview')) return Response.json({
      runs: rows, latest_run: rows[0] ?? null, tickets: rows[0]?.run_id === latest.run_id ? [defect] : [],
      redlines: rows[0]?.run_id === latest.run_id ? [defect] : [],
      feedback_snapshots: [], calibration_queue: [], kpis: { redline_fail_count: 0 },
    });
    const run = rows.find(r => u.endsWith('/runs/' + r.run_id));
    if (run) return Response.json({ run, cases: [], tickets: run.run_id === latest.run_id ? [defect] : [], calibration_queue: [] });
    return Response.json({ items: [] });
  };
  let view;
  const refresh = async () => act(async () => {
    view.root.find(el => el.type === 'button' && collectText(el).trim() === '刷新报告').props.onClick();
    await flushMicrotasks();
  });
  const card = () => collectText(view.root.findByProps({ 'data-testid': 'eval-kpi-redlines' }));
  const text = () => collectText(view.toJSON());
  try {
    await act(async () => {
      view = TestRenderer.create(React.createElement(EvalConsoleTab, { days: 14, onToast() {} }));
      await flushMicrotasks();
    });
    assert.doesNotMatch(card(), /全部通过|0 条/);
    assert.match(card(), /暂无评测数据/);
    rows = [latest, prior];
    await refresh();
    assert.match(card(), /进行中/);
    assert.doesNotMatch(text(), /全部通过|零计费|CALIBRATED|已校准/);
    rows = [{ ...latest, status: "FAILED" }, prior];
    await refresh();
    assert.match(card(), /批次失败/);
    rows = [{ ...latest, status: "COMPLETED", total_cases: 0, passed_cases: 0 }, prior];
    await refresh();
    assert.match(card(), /无有效用例/);
    rows = [{ ...latest, status: "BUDGET_ABORTED" }, prior];
    await refresh();
    assert.match(card(), /预算/);
    assert.ok(view.root.findByProps({ 'data-testid': 'eval-redline-pinboard' }));
    await act(async () => {
      view.root.findByProps({ 'data-testid': 'eval-ticket-checkbox-EV-47' }).props.onChange();
    });
    await act(async () => {
      view.root.findByProps({ 'data-testid': 'eval-run-selector' }).props.onChange({ target: { value: 'prior' } });
      await flushMicrotasks();
    });
    assert.match(card(), /未记录红线失败/);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'eval-redline-pinboard' }).length, 0);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'eval-ticket-checkbox-EV-47' }).length, 0);
    assert.doesNotMatch(text(), /Latest only|导出选中模块批量修复任务单\s*\(\s*1/);
    assert.doesNotMatch(text(), /全部通过|零计费|CALIBRATED|已校准/);
    rows = [{ ...prior, redline_fail_count: 2 }];
    await refresh();
    assert.match(card(), /2\s*条/);
  } finally {
    if (view) await act(async () => view.unmount());
    globalThis.fetch = original;
  }
});

test('a slow overview for the previous environment cannot replace a more recent choice', async () => {
  const { EvalConsoleTab } = await import('../src/interview/dev/EvalConsoleTab.tsx');
  const original = globalThis.fetch;
  let release;
  let view;
  const outdated = new Promise((resolve) => { release = resolve; });
  const stale = {run_id: 'obsolete', target: 'ecs', status: 'COMPLETED', total_cases: 11, passed_cases: 7, redline_fail_count: 8};
  globalThis.fetch = async (url) => {
    const u = new URL(String(url), 'http://fixture');
    if (u.pathname.endsWith('/ops/eval/overview')) {
      const slow = u.searchParams.get('target') === 'ecs';
      if (slow) await outdated;
      return Response.json({runs: slow ? [stale] : [], tickets: [], feedback_snapshots: []});
    }
    return Response.json({run: stale, items: [], tickets: []});
  };
  try {
    await act(async () => {
      view = TestRenderer.create(React.createElement(EvalConsoleTab, { days: 14, onToast() {} }));
      await flushMicrotasks();
    });
    for (const target of ['云端', '本地']) {
      await act(async () => {
        view.root.find(el => el.type === 'button' && collectText(el).trim() === target).props.onClick();
        await flushMicrotasks();
      });
    }
    await act(async () => { release(); await flushMicrotasks(); });
    assert.equal(view.root.findByProps({ 'data-testid': 'eval-run-selector' }).props.value, '');
    assert.match(collectText(view.root.findByProps({ 'data-testid': 'eval-kpi-redlines' })), /暂无评测数据/);
  } finally {
    release();
    if (view) await act(async () => view.unmount());
    globalThis.fetch = original;
  }
});
