import assert from 'node:assert/strict';
import test from 'node:test';
import * as client from '../src/api/client.ts';

test('API requests default to the personal workspace', async () => {
  const saved = globalThis.fetch;
  let workspace;
  globalThis.fetch = async (_url, options) => { workspace = options.headers['X-Workspace']; return new Response('{}'); };
  try { await client.api.get('/dashboard'); assert.equal(workspace, 'personal'); }
  finally { globalThis.fetch = saved; }
});

test('workspace export shares the selected workspace with JSON requests', async () => {
  const savedFetch = globalThis.fetch;
  const savedStorage = globalThis.localStorage;
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value) };
  const workspaces = [];
  globalThis.fetch = async (_url, options) => { workspaces.push(options.headers['X-Workspace']); return new Response('{}'); };
  try {
    client.selectWorkspace('actual-selection');
    await client.api.get('/dashboard'); await client.downloadWorkspaceExport();
    assert.deepEqual(workspaces, ['actual-selection', 'actual-selection']);
  } finally { globalThis.fetch = savedFetch; globalThis.localStorage = savedStorage; }
});

async function core() {
  try { return await import('../src/lib/coreLoop.ts'); }
  catch (error) { assert.fail(`Core loop behavior is missing: ${error.message}`); }
}

const exam = { id: 42, questions: [{ order_no: 7, qtype: 'mcq' }, { order_no: 9, qtype: 'open' }] };

test('failed atomic submission retains the callers final answers', async () => {
  const { submitExam } = await core();
  const answers = [1, 'my actual answer'];
  const calls = [];
  const transport = { post: async (path) => { calls.push(path); throw new Error('save unavailable'); } };
  await assert.rejects(submitExam(exam, answers, transport), /save unavailable/);
  assert.deepEqual(answers, [1, 'my actual answer']);
  assert.deepEqual(calls, ['/exams/42/submit']);
});

test('all final answers and revisions are submitted atomically using their own question type', async () => {
  const { submitExam } = await core();
  const calls = [];
  const transport = { post: async (path, body) => { calls.push([path, body]); return {}; } };
  await submitExam(exam, [2, 'new text'], transport, [2,4]);
  assert.deepEqual(calls, [
    ['/exams/42/submit', {answers:[{order_no:7,choice_index:2,expected_revision:2},{order_no:9,text_answer:'new text',expected_revision:4}]}],
  ]);
});

test('loading an explicit exam never creates or substitutes another exam', async () => {
  const { loadOrCreateExam } = await core();
  const calls = [];
  const transport = { get: async (path) => { calls.push(path); throw new Error('exam unavailable'); }, post: async () => assert.fail('must not create') };
  await assert.rejects(loadOrCreateExam('77', transport, new Map(), 'personal'), /exam unavailable/);
  assert.deepEqual(calls, ['/exams/77']);
});

test('concurrent creation uses the same persisted idempotency key', async () => {
  const { loadOrCreateExam } = await core();
  const stored = new Map();
  const storage = { getItem: key => stored.get(key), setItem: (key, value) => stored.set(key, value), removeItem: key => stored.delete(key) };
  const bodies = [];
  const transport = { get: async () => ({ history: [] }), post: async (_path, body) => { bodies.push(body); return { id: 45 }; } };
  await Promise.all([loadOrCreateExam(null, transport, storage, 'personal'), loadOrCreateExam(null, transport, storage, 'personal')]);
  assert.equal(bodies.length, 2);
  assert.ok(bodies[0].idempotency_key);
  assert.equal(bodies[0].idempotency_key, bodies[1].idempotency_key);
});

async function overview(t, domains, isEn = false) {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { TwinOverviewTab } = await import('../src/interview/settings/TwinOverviewTab.tsx');
  let tree;
  await act(async () => {
    tree = create(React.createElement(TwinOverviewTab, {
      domains, dueRetests: [], autoNoiseCount: 0, pendingCandidatesCount: 0, isEn,
    }));
  });
  t.after(() => act(async () => tree.unmount()));
  return async (id) => {
    const byId = (kind) => tree.root.findByProps({ 'data-testid': 'twin-domain-' + kind + '-' + id });
    await act(async () => byId('toggle').props.onClick());
    const strings = node => typeof node === 'string' ? node : node.children.map(strings).join('');
    const aria = byId('toggle').findAll(n => n.props['aria-label']).map(n => n.props['aria-label']);
    return [strings(byId('toggle')), strings(byId('details')), ...aria].join(' ');
  };
}

test('unknown values remain unknown instead of a numeric zero', async t => {
  const read = await overview(t, [
    { key: 'missing', name_zh: '检索', status: 'unknown', independent_count: 0, score_estimate: null },
    { key: 'zero', name_zh: '排序', status: 'weak', independent_count: 1, score_estimate: 0 },
  ]);
  const unknown = await read('missing');
  assert.match(unknown, /未测评/);
  assert.match(unknown, /暂无独立估计/);
  assert.doesNotMatch(unknown, /L0\.0|掌握度 0\/3/);
  assert.match(await read('zero'), /L0\.0/);
  const english = await overview(t, [
    { key: 'missing', name_en: 'Retrieval', status: 'unknown', independent_count: 0, score_estimate: null },
  ], true);
  const missing = await english('missing');
  assert.match(missing, /Untested.*Not calibrated/);
  assert.doesNotMatch(missing, /L0\.0|0 of 3 mastery beads/);
});

test('heuristic confidence describes observation coverage rather than scoring reliability', async t => {
  const observations = [1, 2, 5, 12];
  const domains = observations.map(n => ({
    key: String(n), name_zh: '检索', name_en: 'Retrieval', status: 'verified',
    calibrated: false, independent_count: n, score_estimate: 2.3,
  }));
  for (const en of [false, true]) {
    const read = await overview(t, domains, en);
    for (const n of observations) {
      const row = await read(String(n));
      assert.ok(row.includes(n + (en ? ' independent' : ' 题独立')), row);
      assert.match(row, en ? /Estimated/ : /近期估计/);
      assert.match(row, en ? /uncalibrated/ : /待校准/);
      assert.doesNotMatch(row, /可靠|把握|准确率|置信|概率|已验证|verified|reliable|confidence|accuracy|probability/i);
    }
  }
});
