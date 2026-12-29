import assert from 'node:assert/strict';
import test from 'node:test';
import { createElement as h } from 'react';
import { act, create } from 'react-test-renderer';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import ChatWorkspace from '../src/interview/chat/ChatWorkspace.tsx';
import { getLocale, setLocale, t } from '../src/i18n.ts';

test('history retry and follow-up keep their model while the catalogue is loading', async () => {
  const previous = { window: globalThis.window, localStorage: globalThis.localStorage, fetch: globalThis.fetch };
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  globalThis.localStorage = storage;
  globalThis.window = Object.assign(new EventTarget(), { localStorage: storage });
  const sent = [];
  let finish;
  const catalogue = new Promise(resolve => { finish = resolve; });
  globalThis.fetch = async (url, options) => {
    const path = new URL(url, 'http://localhost').pathname;
    if (path.endsWith('/settings/models')) return catalogue;
    if (path.endsWith('/study/sessions/7')) {
      return Response.json({ id: 7, title: '上次的对话', status: 'active',
        context: { active_model_id: 'gateway::history' }, messages: [
          { id: 1, role: 'user', request_id: 'q', content: '上次的问题', status: 'completed', attempt: 1 },
          { id: 2, role: 'assistant', request_id: 'q', content: '', status: 'interrupted', attempt: 1,
            model_id: 'edge::device::interrupted' },
        ] });
    }
    if (path.endsWith('/messages/2/retry') || path.endsWith('/messages')) {
      sent.push([path.split('/').at(-1), options.body ? JSON.parse(options.body)?.model_id : null]);
      return Response.json({ status: 'completed', assistant_message_id: 2 });
    }
    return Response.json({ items: [] });
  };
  const router = createMemoryRouter([{ path: '/chat/:sessionId', element: h(ChatWorkspace) }],
    { initialEntries: ['/chat/7'] });
  let view;
  try {
    await act(async () => { view = create(h(RouterProvider, { router })); });
    const retry = view.root.findAllByType('button').find(b => b.children.includes(t('interview.message.retry')));
    assert.ok(retry && !retry.props.disabled);
    await act(async () => { retry.props.onClick(); });
    assert.deepEqual(sent[0], ['retry', 'edge::device::interrupted']);
    await act(async () => view.root.findByProps({ 'aria-label': '聊天输入' }).props.onChange({ target: { value: '继续讲' } }));
    await act(async () => { await view.root.findByProps({ className: 'ia-chat-composer-box' }).props.onSubmit({ preventDefault() {} }); });
    assert.equal(sent.length, 1, 'a legacy reference needs the complete catalogue first');
    await act(async () => finish(Response.json({ models: [
      { id: 'local::gateway::history', model: 'history', provider_id: 'gateway' },
      { id: 'gateway::history', model: 'history', provider_id: 'gateway' },
    ] })));
    await act(async () => { await view.root.findByProps({ className: 'ia-chat-composer-box' }).props.onSubmit({ preventDefault() {} }); });
    assert.deepEqual(sent[1], ['messages', 'gateway::history']);
  } finally {
    if (view) await act(async () => view.unmount());
    finish(Response.json({ models: [] }));
    router.dispose();
    Object.assign(globalThis, previous);
  }
});

test('failed first send keeps its visible error, draft, session and retry ticket', async () => {
  const previous = { window: globalThis.window, localStorage: globalThis.localStorage, fetch: globalThis.fetch };
  const locale = getLocale();
  const values = new Map();
  const storage = { getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key) };
  globalThis.localStorage = storage;
  globalThis.window = Object.assign(new EventTarget(), { localStorage: storage });
  let created = 0;
  const sent = [];
  const prompt = '题库里有哪些关于F7BOUNDARY的题';
  globalThis.fetch = async (url, options) => {
    const path = new URL(url, 'http://localhost').pathname;
    if (path.endsWith('/study/sessions') && options.method === 'POST') {
      created++;
      return Response.json({ id: 7, title: prompt, status: 'active', context: {}, messages: [] });
    }
    if (path.endsWith('/study/sessions/7/messages')) {
      sent.push(JSON.parse(options.body));
      return sent.length === 1
        ? Response.json({ detail: { code: 'INTERNAL_ERROR', message: '服务暂时出错，请稍后重试。' } }, { status: 500 })
        : Response.json({ status: 'completed', assistant_message_id: 2 });
    }
    if (path.endsWith('/study/sessions/7')) {
      return Response.json({ id: 7, title: prompt, status: 'active', context: {}, messages: [] });
    }
    return Response.json({ items: [] });
  };
  const router = createMemoryRouter([{ path: '/chat', element: h(ChatWorkspace) },
    { path: '/chat/:sessionId', element: h(ChatWorkspace) }], { initialEntries: ['/chat?new=1'] });
  let view;
  try {
    setLocale('zh-CN');
    await act(async () => { view = create(h(RouterProvider, { router })); });
    await act(async () => view.root.findByProps({ 'aria-label': '聊天输入' }).props.onChange({ target: { value: prompt } }));
    const send = () => view.root.findByProps({ className: 'ia-chat-composer-box' }).props.onSubmit({ preventDefault() {} });
    await act(async () => { await send(); });
    assert.equal(router.state.location.pathname, '/chat');
    assert.match(JSON.stringify(view.root.findByProps({ role: 'alert' }).children), /服务暂时出错/);
    assert.equal(view.root.findByProps({ 'aria-label': '聊天输入' }).props.value, prompt);
    await act(async () => { await send(); });
    assert.equal(router.state.location.pathname, '/chat/7');
    assert.equal(created, 1);
    assert.equal(sent.length, 2);
    assert.equal(sent[0].request_id, sent[1].request_id);
    assert.equal(sent[0].content, sent[1].content);
    assert.equal(view.root.findAllByProps({ role: 'alert' }).length, 0);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    setLocale(locale);
    Object.assign(globalThis, previous);
  }
});

for (const slower of ['models', 'session', 'rejected send']) {
  test('report question preserves model, focus and content on ' + slower, async () => {
    const previous = { window: globalThis.window, localStorage: globalThis.localStorage, fetch: globalThis.fetch };
    const storage = { getItem: () => null, setItem() {}, removeItem() {} };
    globalThis.localStorage = storage;
    globalThis.window = Object.assign(new EventTarget(), { localStorage: storage });
    const sent = [];
    let release;
    const ready = new Promise(resolve => { release = resolve; });
    globalThis.fetch = async (url, options) => {
      const path = new URL(url, 'http://localhost').pathname;
      if (path.endsWith('/settings/models')) {
        if (slower === 'models') await ready;
        return Response.json({ default_model_id: 'gateway::default', models: [
          { id: 'gateway::default', model: 'default' },
          { id: 'gateway::history', model: 'history' },
        ] });
      }
      if (path.endsWith('/study/sessions/26')) {
        if (slower === 'session') await ready;
        return Response.json({ id: 26, title: '复盘', status: 'active',
          context: { active_model_id: 'gateway::history' }, messages: [] });
      }
      if (path.endsWith('/exams/15/report')) {
        return Response.json({ id: 15, title: '复测试卷', kind: 'bank_exam', status: 'SCORING', summary: {}, questions: [] });
      }
      if (path.endsWith('/study/sessions/26/messages')) {
        sent.push(JSON.parse(options.body));
        if (slower === 'rejected send') {
          return Response.json({ detail: '暂时无法接收问题' }, { status: 409 });
        }
        return Response.json({ status: 'completed', assistant_message_id: 20 });
      }
      return Response.json({ items: [] });
    };
    const router = createMemoryRouter([{ path: '/chat/:sessionId', element: h(ChatWorkspace) }],
      { initialEntries: ['/chat/26?report=15&focus=2&rubric=rollback&prompt=Explain'] });
    let view;
    try {
      await act(async () => { view = create(h(RouterProvider, { router })); });
      if (slower !== 'rejected send') {
        assert.equal(sent.length, 0);
        assert.match(router.state.location.search, /prompt=Explain/);
        await act(async () => { release(); });
      }
      assert.deepEqual(
        sent.map(m => [
          m.model_id,
          m.content,
          m.viewport_exam_id,
          m.context_attachments?.[0]?.kind,
          m.context_attachments?.[0]?.ref_id,
          m.context_attachments?.[0]?.meta?.rubric_criterion,
        ]),
        [['gateway::history', 'Explain', 15, 'exam_question', '15:2', 'rollback']],
      );
      assert.equal(router.state.location.search, '?report=15');
      if (slower === 'rejected send') {
        assert.ok(view.root.findAllByProps({ role: 'alert' }).length);
        assert.equal(view.root.findByProps({ 'aria-label': '聊天输入' }).props.value, 'Explain');
        assert.ok(view.root.findByProps({ 'data-testid': 'composer-context-chip-exam-q:15:2' }));
      }
    } finally {
      if (view) await act(async () => view.unmount());
      release();
      router.dispose();
      Object.assign(globalThis, previous);
    }
  });
}

test('an accepted deep link keeps split pane visible, sends turn-scoped attachment without sticky composer chip, and closes cleanly', async () => {
  const previous = { window: globalThis.window, localStorage: globalThis.localStorage, fetch: globalThis.fetch };
  const locale = getLocale();
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  globalThis.localStorage = storage;
  globalThis.window = Object.assign(new EventTarget(), { localStorage: storage });
  const context = {};
  const sent = [];
  const patches = [];
  globalThis.fetch = async (url, options) => {
    const path = new URL(url, 'http://localhost').pathname;
    if (path.endsWith('/study/sessions/26/messages')) {
      const turn = JSON.parse(options.body);
      sent.push(turn);
      return Response.json({ status: 'completed', assistant_message_id: 20 });
    }
    if (path.endsWith('/study/sessions') || path.endsWith('/study/sessions/26')) {
      if (options.method === 'PATCH') {
        const patch = JSON.parse(options.body);
        patches.push(patch);
        Object.assign(context, patch);
      }
      return Response.json({ id: 26, title: '复盘', status: 'active', context, messages: [] });
    }
    if (path.endsWith('/exams/15/report')) {
      return Response.json({ id: 15, title: '复测试卷', kind: 'bank_exam', status: 'SCORING', summary: {}, questions: [] });
    }
    return Response.json({ items: [] });
  };
  const router = createMemoryRouter([{ path: '/chat/:sessionId?', element: h(ChatWorkspace) }],
    { initialEntries: ['/chat?report=15&focus=2&prompt=Explain'] });
  let view;
  try {
    setLocale('zh-CN');
    await act(async () => { view = create(h(RouterProvider, { router })); });
    assert.equal(router.state.location.pathname, '/chat/26');
    assert.equal(router.state.location.search, '?report=15');
    assert.deepEqual(
      sent.map(t => [t.viewport_exam_id, t.context_attachments?.[0]?.kind, t.context_attachments?.[0]?.ref_id]),
      [[15, 'exam_question', '15:2']],
    );
    const pane = () => view.root.findByProps({ className: 'ia-chat-workspace' }).props;
    assert.equal(pane()['data-mobile-split-tab'], 'chat');
    assert.equal(pane()['data-split-exam'], 'true');
    // No sticky exam pill or lingering composer chip after send
    assert.equal(view.root.findAllByProps({ 'data-testid': 'composer-exam-focus-pill' }).length, 0);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'composer-context-chip-exam-q:15:2' }).length, 0);
    // Closing the split pane dismisses viewport cleanly without sticky active_exam_id PATCH
    const closeBtn = view.root.findByProps({ 'data-testid': 'close-exam-split-pane' });
    await act(async () => { await closeBtn.props.onClick(); });
    assert.equal(pane()['data-split-exam'], 'false');
    assert.equal(router.state.location.search, '');
    assert.equal(sent.length, 1);
    assert.equal(patches.length, 0);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    setLocale(locale);
    Object.assign(globalThis, previous);
  }
});

test('a missing model keeps the report prompt until a replacement is chosen, even without storage', async () => {
  const previous = { window: globalThis.window, localStorage: globalThis.localStorage, fetch: globalThis.fetch };
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  globalThis.localStorage = storage;
  globalThis.window = Object.assign(new EventTarget(), { localStorage: storage });
  const sent = [];
  globalThis.fetch = async (url, options) => {
    const path = new URL(url, 'http://localhost').pathname;
    if (path.endsWith('/settings/models')) return Response.json({ models: [
      { id: 'default', model: 'default' }, { id: 'selected', model: 'replacement' },
    ] });
    if (path.endsWith('/study/sessions/26')) {
      return Response.json({ id: 26, title: 'Review', status: 'active',
        context: { active_model_id: 'local::removed::missing' }, messages: [] });
    }
    if (path.endsWith('/exams/15/report')) {
      return Response.json({ id: 15, title: 'Exam', kind: 'bank_exam', status: 'SCORING', summary: {}, questions: [] });
    }
    if (path.endsWith('/study/sessions/26/messages')) {
      sent.push(JSON.parse(options.body));
      return Response.json({ status: 'completed', assistant_message_id: 20 });
    }
    return Response.json({ items: [] });
  };
  const router = createMemoryRouter([{ path: '/chat/:sessionId', element: h(ChatWorkspace) }],
    { initialEntries: ['/chat/26?report=15&focus=2&rubric=rollback&prompt=Explain'] });
  let view;
  try {
    await act(async () => { view = create(h(RouterProvider, { router })); });
    assert.equal(sent.length, 0);
    assert.match(router.state.location.search, /prompt=Explain/);
    const trigger = () => view.root.findByProps({ 'data-testid': 'composer-model-picker' });
    assert.equal(trigger().props.disabled, false);
    await act(async () => trigger().props.onClick());
    await act(async () => {
      view.root.findByProps({ 'data-testid': 'model-option-selected' }).props.onClick();
      window.dispatchEvent(new Event('interview-context-changed'));
    });
    await act(async () => { window.dispatchEvent(new Event('interview-context-changed')); });
    assert.deepEqual(
      sent.map(m => [
        m.model_id,
        m.content,
        m.viewport_exam_id,
        m.context_attachments?.[0]?.kind,
        m.context_attachments?.[0]?.ref_id,
        m.context_attachments?.[0]?.meta?.rubric_criterion,
      ]),
      [['selected', 'Explain', 15, 'exam_question', '15:2', 'rollback']],
    );
    assert.equal(router.state.location.search, '?report=15');
    assert.match(trigger().props.title, /replacement/);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    Object.assign(globalThis, previous);
  }
});

for (const matching of [true, false]) {
  test('stop unblocks the composer before reconciliation only for the current ticket, matching=' + matching, async () => {
    const previous = { window: globalThis.window, localStorage: globalThis.localStorage, fetch: globalThis.fetch };
    const storage = { getItem: () => null, setItem() {}, removeItem() {} };
    globalThis.localStorage = storage;
    globalThis.window = Object.assign(new EventTarget(), { localStorage: storage });
    let release, streamDone;
    const reading = new Promise(resolve => { release = resolve; });
    const stream = new Promise(resolve => { streamDone = resolve; });
    const reads = [];
    const stopped = [];
    globalThis.fetch = async (url, options) => {
      const request = new URL(url, 'http://localhost');
      if (request.pathname.endsWith('/study/sessions/7/messages/2/stream')) {
        await stream;
        return new Response('', { headers: { 'Content-Type': 'text/event-stream' } });
      }
      if (request.pathname.endsWith('/study/sessions/7/messages/2/interrupt')) {
        stopped.push(request.search);
        return Response.json({ status: 'interrupted', user_message_id: 1, assistant_message_id: 2, attempt: matching ? 1 : 2 });
      }
      if (request.pathname.endsWith('/study/sessions/7')) {
        const first = !reads.length;
        reads.push(request.pathname);
        if (!first) await reading;
        return Response.json({ id: 7, title: 'Conversation', status: 'active', context: {}, messages: [
          { id: 1, role: 'user', request_id: 'a', content: 'go', status: 'completed', attempt: 1 },
          { id: 2, role: 'assistant', request_id: 'a', content: first ? 'part' : 'stored',
            status: first ? 'generating' : 'interrupted', attempt: 1 },
        ] });
      }
      return Response.json({ items: [] });
    };
    const router = createMemoryRouter([{ path: '/chat/:sessionId', element: h(ChatWorkspace) }], { initialEntries: ['/chat/7'] });
    let view;
    try {
      await act(async () => { view = create(h(RouterProvider, { router })); });
      const stop = () => view.root.findAllByType('button').find(b => b.children.includes(t('interview.stop')));
      const field = () => view.root.findByProps({ 'aria-label': '聊天输入' });
      await act(async () => { stop().props.onClick(); });
      assert.deepEqual(stopped, ['?expected_attempt=1']);
      assert.equal(reads.length, 2);
      assert.equal(!!stop(), !matching);
      assert.equal(!!field().props.disabled, !matching);
      if (matching) assert.ok(JSON.stringify(view.toJSON()).includes('part'));
      await act(async () => { release(); });
      assert.equal(stop(), undefined);
      assert.ok(JSON.stringify(view.toJSON()).includes('stored'));
      assert.equal(!!field().props.disabled, false);
    } finally {
      if (view) await act(async () => view.unmount());
      release();
      streamDone();
      router.dispose();
      Object.assign(globalThis, previous);
    }
  });
}
