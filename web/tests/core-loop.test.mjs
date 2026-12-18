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

test('answerPayload encodes each question format cleanly', async () => {
  const { answerPayload } = await import('../src/lib/coreLoop.ts');
  assert.deepEqual(answerPayload({ order_no: 7, qtype: 'mcq' }, 2), { order_no: 7, choice_index: 2 });
  assert.deepEqual(answerPayload({ order_no: 9, qtype: 'open' }, 'new text'), { order_no: 9, text_answer: 'new text' });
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
