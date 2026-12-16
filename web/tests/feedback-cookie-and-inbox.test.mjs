import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';

async function flushMicrotasks() {
  for (let i = 0; i < 6; i += 1) {
    await Promise.resolve();
  }
}

function makeStorage() {
  const map = new Map();
  return {
    getItem(k) {
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      map.set(k, String(v));
    },
    removeItem(k) {
      map.delete(k);
    },
    clear() {
      map.clear();
    },
  };
}

test('sendLocalFeedback sends credentials include for cookie sessions and omit for PAT sessions', async () => {
  const prevFetch = globalThis.fetch;
  const prevSession = globalThis.sessionStorage;
  const prevLocal = globalThis.localStorage;
  const sessionStorage = makeStorage();
  const localStorage = makeStorage();
  globalThis.sessionStorage = sessionStorage;
  globalThis.localStorage = localStorage;

  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    return {
      ok: true,
      status: 200,
      json: async () => ({ status: 'sent', delivery: 'inbox', snapshot_id: 12 }),
    };
  };

  try {
    const transport = await import('../src/api/localTransport.ts');
    const client = await import('../src/api/client.ts');

    // 1. Cookie session (Owner or regular account) -> credentials MUST be 'include', no X-Api-Token
    transport.beginCookieWorkspace('personal', 1);
    const resCookie = await client.sendLocalFeedback(
      { submission_id: '11111111-1111-4111-8111-111111111111', message: 'Cookie feedback' },
      new AbortController().signal,
    );
    assert.equal(resCookie.delivery, 'inbox');
    assert.equal(calls.length, 1);
    assert.equal(calls[0].init.credentials, 'include');
    assert.equal(calls[0].init.headers['X-Api-Token'], undefined);

    // 2. Fresh tab with no PAT token stored -> defaults to credentials 'include' for ambient HttpOnly cookie
    transport.clearLocalSession();
    await client.sendLocalFeedback(
      { submission_id: '22222222-2222-4222-8222-222222222222', message: 'Fresh tab cookie feedback' },
      new AbortController().signal,
    );
    assert.equal(calls.length, 2);
    assert.equal(calls[1].init.credentials, 'include');

    // 3. Explicit PAT session -> credentials 'omit' and X-Api-Token header present
    transport.beginLocalSession('personal', 'pat-secret-token');
    await client.sendLocalFeedback(
      { submission_id: '33333333-3333-4333-8333-333333333333', message: 'PAT feedback' },
      new AbortController().signal,
    );
    assert.equal(calls.length, 3);
    assert.equal(calls[2].init.credentials, 'omit');
    assert.equal(calls[2].init.headers['X-Api-Token'], 'pat-secret-token');
  } finally {
    globalThis.fetch = prevFetch;
    globalThis.sessionStorage = prevSession;
    globalThis.localStorage = prevLocal;
  }
});

test('FeedbackDialog displays inbox confirmation and passes submission_id to snapshot enrichment', async () => {
  const prevFetch = globalThis.fetch;
  const prevSession = globalThis.sessionStorage;
  const prevLocal = globalThis.localStorage;
  const prevWindow = globalThis.window;
  globalThis.sessionStorage = makeStorage();
  globalThis.localStorage = makeStorage();
  globalThis.window = {
    location: { pathname: '/library/projects', search: '' },
    innerWidth: 1440,
    innerHeight: 900,
    addEventListener: () => {},
    removeEventListener: () => {},
  };

  const snapPosts = [];
  globalThis.fetch = async (url, init = {}) => {
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : null;
    if (String(url).includes('/feedback/snapshot')) {
      snapPosts.push({ url: String(url), body });
      return { ok: true, status: 201, json: async () => ({ id: 99, status: 'NEW' }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  try {
    const FeedbackDialog = (await import('../src/components/FeedbackDialog.tsx')).default;
    const sentPayloads = [];
    let renderer;
    await act(async () => {
      renderer = TestRenderer.create(
        React.createElement(FeedbackDialog, {
          send: async (submission) => {
            sentPayloads.push(submission);
            return { status: 'sent', delivery: 'inbox', snapshot_id: 99 };
          },
        }),
      );
    });

    const textarea = renderer.root.find((el) => el.type === 'textarea');
    const notice = renderer.root.findByProps({ id: textarea.props['aria-describedby'] }).children.join('');
    assert.match(notice, /改进池|improvement queue/i);
    assert.match(notice, /启用邮件时|if email is enabled/i);
    await act(async () => {
      textarea.props.onChange({ target: { value: '自动深度扫描 GitHub 项目' } });
    });
    const form = renderer.root.find((el) => el.type === 'form');
    await act(async () => {
      await form.props.onSubmit({ preventDefault: () => {} });
      await flushMicrotasks();
    });

    assert.equal(sentPayloads.length, 1);
    const statusEl = renderer.root.find((el) => el.type === 'p' && el.props.role === 'status');
    const statusText = Array.isArray(statusEl.children) ? statusEl.children.join('') : String(statusEl.children);
    assert.match(statusText, /改进池|improvement queue/i);

    assert.equal(snapPosts.length, 1);
    assert.equal(snapPosts[0].body.source_kind, 'global_feedback');
    assert.equal(snapPosts[0].body.route, '/library/projects');
    assert.equal(snapPosts[0].body.context_summary.submission_id, sentPayloads[0].submission_id);

    await act(async () => {
      renderer.unmount();
    });
  } finally {
    globalThis.fetch = prevFetch;
    globalThis.sessionStorage = prevSession;
    globalThis.localStorage = prevLocal;
    globalThis.window = prevWindow;
  }
});
