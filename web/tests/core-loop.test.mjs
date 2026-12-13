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
