import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';

import { trajectoriesApi } from '../src/api/trajectories.ts';
import { isExecutionResult, sandboxApi } from '../src/api/sandbox.ts';
import { TrajectoryReplayTab } from '../src/interview/dev/TrajectoryReplayTab.tsx';

function installMockFetch(handler) {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    const req = {
      url: String(url),
      method: (init.method || 'GET').toUpperCase(),
      body: init.body ? JSON.parse(String(init.body)) : undefined,
      headers: init.headers || {},
    };
    calls.push(req);
    const payload = await handler(req);
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      json: async () => payload,
      text: async () => JSON.stringify(payload),
    };
  };
  return {
    calls,
    restore() {
      globalThis.fetch = originalFetch;
    },
  };
}

function findText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(findText).join(' ').replace(/\s+/g, ' ').trim();
  return findText(node.children || []);
}

test('R1 trajectoriesApi builds filtered queries and replay/fork payloads', async () => {
  const mock = installMockFetch(async (req) => {
    if (req.url.includes('/ops/trajectories/7/replay')) {
      return { trajectory: { id: 8, short_code: 'TRJ-8' }, steps: [], diff: { fork_from_step: 0, steps: [] } };
    }
    if (req.url.includes('/ops/trajectories/7/fork')) {
      return { parent: { id: 7 }, fork: { id: 9, short_code: 'TRJ-9' }, steps: [], diff: { fork_from_step: 1, steps: [] } };
    }
    if (req.url.includes('/ops/trajectories/7')) {
      return { trajectory: { id: 7 }, steps: [], decision_diff: null, parent: null };
    }
    return { items: [], total: 0 };
  });

  try {
    await trajectoriesApi.list({ kind: 'all', model: '', include_eval: true, limit: 20 });
    assert.match(mock.calls[0].url, /\/ops\/trajectories\?include_eval=true&limit=20$/);

    await trajectoriesApi.getDetail(7);
    assert.match(mock.calls[1].url, /\/ops\/trajectories\/7$/);

    await trajectoriesApi.replay(7, { model_override: 'deepseek-reasoner' });
    assert.equal(mock.calls[2].method, 'POST');
    assert.deepEqual(mock.calls[2].body, {
      freeze_tools: true,
      replay_mode: 'frozen_recorded',
      tool_replay_policy: 'frozen_only',
      model_override: 'deepseek-reasoner',
    });

    await trajectoriesApi.fork(7, {
      fork_from_step: 1,
      system_prompt_override: 'Be concise',
    });
    assert.equal(mock.calls[3].method, 'POST');
    assert.deepEqual(mock.calls[3].body, {
      freeze_tools: true,
      tool_replay_policy: 'frozen_only',
      fork_from_step: 1,
      system_prompt_override: 'Be concise',
    });
  } finally {
    mock.restore();
  }
});

test('R2 sandboxApi calls status, run-code, and verify endpoints', async () => {
  const mock = installMockFetch(async (req) => ({ ok: true, url: req.url }));
  try {
    await sandboxApi.getStatus();
    assert.match(mock.calls[0].url, /\/sandbox\/status$/);
    assert.equal(mock.calls[0].method, 'GET');

    await sandboxApi.runExamQuestionCode(42, 3, { code: 'print(1)' });
    assert.match(mock.calls[1].url, /\/exams\/42\/questions\/3\/run-code$/);
    assert.equal(mock.calls[1].method, 'POST');
    assert.deepEqual(mock.calls[1].body, { language: 'python', code: 'print(1)' });

    await sandboxApi.verify({
      purpose: 'readonly_unittest',
      code: 'assert 1 + 1 == 2',
      read_only_files: { 'helper.py': 'x = 1' },
    });
    assert.match(mock.calls[2].url, /\/sandbox\/verify$/);
    assert.equal(mock.calls[2].body.purpose, 'readonly_unittest');
    assert.equal(mock.calls[2].body.language, 'python');
  } finally {
    mock.restore();
  }
});

test('R1 TrajectoryReplayTab renders stream, step inspector, replay, and Step-K fork diff', async () => {
  const parentSummary = {
    id: 11,
    short_code: 'TRJ-PARENT11',
    workspace_id: 1,
    trace_id: 100,
    session_id: 5,
    message_id: 9,
    kind: 'study_chat_react',
    status: 'COMPLETED',
    model: 'deepseek-chat',
    provider: 'deepseek',
    prompt_bundle_version: 'v2',
    prompt_sha256: 'abc123def4567890',
    tool_schema_sha256: 'toolsha1',
    parent_trajectory_id: null,
    fork_from_step: null,
    replay_mode: null,
    total_steps: 2,
    total_tokens: 420,
    stop_reason: 'completed',
    final_text: 'Original answer',
    decision_diff: null,
    is_eval: false,
    created_at: '2026-12-08T12:00:00Z',
  };
  const step0 = {
    id: 201,
    trajectory_id: 11,
    step_index: 0,
    round_no: 0,
    messages: [{ role: 'user', content: 'How does BM25 work?' }],
    tools: [],
    tool_choice: 'auto',
    model: 'deepseek-chat',
    prompt_version: 'v2',
    prompt_sha256: 'abc123def456',
    assistant_content: '',
    tool_calls: [{ id: 'tc1', name: 'search_bank', arguments: '{"query":"BM25"}' }],
    tool_observations: [{ tool_call_id: 'tc1', tool_name: 'search_bank', status: 'ok', content: '{"hits":1}' }],
    finish_reason: 'tool_calls',
    usage: { prompt_tokens: 100, completion_tokens: 20, total_tokens: 120 },
    replayed_from_step_id: null,
    created_at: '2026-12-08T12:00:00Z',
  };
  const step1 = {
    id: 202,
    trajectory_id: 11,
    step_index: 1,
    round_no: 1,
    messages: [{ role: 'user', content: 'How does BM25 work?' }],
    tools: [],
    tool_choice: 'auto',
    model: 'deepseek-chat',
    prompt_version: 'v2',
    prompt_sha256: 'abc123def456',
    assistant_content: 'Original answer',
    tool_calls: [],
    tool_observations: [],
    finish_reason: 'stop',
    usage: { prompt_tokens: 200, completion_tokens: 100, total_tokens: 300 },
    replayed_from_step_id: null,
    created_at: '2026-12-08T12:00:01Z',
  };
  const forkSummary = {
    ...parentSummary,
    id: 12,
    short_code: 'TRJ-FORK12',
    kind: 'fork',
    parent_trajectory_id: 11,
    fork_from_step: 1,
    model: 'deepseek-reasoner',
    final_text: 'Forked answer',
  };
  const forkDiff = {
    fork_from_step: 1,
    first_diverged_step: 1,
    parent_total_steps: 2,
    child_total_steps: 2,
    tool_sequence_match_rate: 1.0,
    final_answer_changed: true,
    token_delta: -35,
    stop_reason_parent: 'completed',
    stop_reason_child: 'completed',
    steps: [
      {
        step_index: 0,
        status: 'inherited',
        parent_tool_calls: step0.tool_calls,
        child_tool_calls: step0.tool_calls,
        tool_name_changed: false,
        tool_args_changed: false,
        content_changed: false,
        parent_content_preview: '',
        child_content_preview: '',
      },
      {
        step_index: 1,
        status: 'diverged',
        parent_tool_calls: [],
        child_tool_calls: [],
        tool_name_changed: false,
        tool_args_changed: false,
        content_changed: true,
        parent_content_preview: 'Original answer',
        child_content_preview: 'Forked answer',
      },
    ],
  };

  let forked = false;
  const toasts = [];
  const mock = installMockFetch(async (req) => {
    if (req.url.includes('/ops/trajectories/11/fork')) {
      forked = true;
      return {
        parent: parentSummary,
        fork: forkSummary,
        steps: [step0, { ...step1, id: 203, trajectory_id: 12, assistant_content: 'Forked answer' }],
        diff: forkDiff,
      };
    }
    if (req.url.includes('/ops/trajectories/12')) {
      return {
        trajectory: { ...forkSummary, decision_diff: forkDiff },
        steps: [step0, { ...step1, id: 203, trajectory_id: 12, assistant_content: 'Forked answer' }],
        decision_diff: forkDiff,
        parent: parentSummary,
      };
    }
    if (req.url.includes('/ops/trajectories/11')) {
      return {
        trajectory: parentSummary,
        steps: [step0, step1],
        decision_diff: null,
        parent: null,
      };
    }
    return {
      items: forked ? [forkSummary, parentSummary] : [parentSummary],
      total: forked ? 2 : 1,
    };
  });

  let renderer;
  try {
    await act(async () => {
      renderer = TestRenderer.create(
        React.createElement(TrajectoryReplayTab, {
          availableModels: ['deepseek-chat', 'deepseek-reasoner'],
          onToast: (m) => toasts.push(m),
        }),
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 15));
    });

    const tree = renderer.toJSON();
    const initialText = findText(tree);
    assert.match(initialText, /TRJ-PARENT11/);
    assert.match(initialText, /Step 0/);
    assert.match(initialText, /Step 1/);

    const forkBtn = renderer.root.findByProps({ 'data-testid': 'trajectory-fork-submit-btn' });
    await act(async () => {
      forkBtn.props.onClick();
      await new Promise((r) => setTimeout(r, 20));
    });

    const afterText = findText(renderer.toJSON());
    assert.match(afterText, /TRJ-FORK12/);
    assert.match(afterText, /Decision Diff/);
    assert.match(afterText, /沿用父步/);
    assert.match(afterText, /发生分叉/);
    assert.doesNotMatch(afterText, /tool_name_changed|fork_from_step=|model_override/);
    assert.ok(toasts.some((m) => m.includes('TRJ-FORK12')));
  } finally {
    renderer?.unmount();
    mock.restore();
  }
});

test('R1 & R2 UI integration is wired into DevTelemetryPage and TimedExam', () => {
  const devPage = readFileSync(new URL('../src/interview/dev/DevTelemetryPage.tsx', import.meta.url), 'utf8');
  const traceInspector = readFileSync(new URL('../src/interview/dev/TraceInspectorTab.tsx', import.meta.url), 'utf8');
  assert.match(devPage, /import\s*\{[^}]*TraceInspectorTab[^}]*\}\s*from\s*["']\.\/TraceInspectorTab["']/);
  assert.match(devPage, /"traces"/);
  assert.match(traceInspector, /import\s*\{\s*TrajectoryReplayTab\s*\}\s*from\s*["']\.\/TrajectoryReplayTab["']/);
  assert.match(traceInspector, /<TrajectoryReplayTab/);

  const timedExam = [
    readFileSync(new URL('../src/interview/exam/TimedExam.tsx', import.meta.url), 'utf8'),
    readFileSync(new URL('../src/interview/exam/useTimedExamSandbox.ts', import.meta.url), 'utf8'),
    readFileSync(new URL('../src/interview/exam/TimedExamCodeWorkspace.tsx', import.meta.url), 'utf8'),
  ].join('\n');
  assert.match(timedExam, /sandboxApi/);
  assert.match(timedExam, /runExamQuestionCode/);
  assert.match(timedExam, /exam-sandbox-result-status/);
  assert.match(timedExam, /exam-sandbox-case-/);
});

test('only a structured execution may render test results', () => {
  const completed = {
    status: 'no_test_cases', ok: true, duration_ms: 23, exit_code: 0,
    stdout: '123', stderr: '', cleaned_up: true,
    passed_count: 0, total_count: 0, test_results: [],
  };
  assert.equal(isExecutionResult(completed), true);
  assert.equal(isExecutionResult({ task_id: 'dt_1', queued: true, ok: true }), false);
  assert.equal(isExecutionResult({ ...completed, task_id: 'dt_2' }), false);
  assert.equal(isExecutionResult({ ...completed, duration_ms: NaN }), false);
  assert.equal(isExecutionResult({ ...completed, test_results: [null] }), false);
  assert.equal(isExecutionResult({ ...completed, status: 'unknown' }), false);
});
