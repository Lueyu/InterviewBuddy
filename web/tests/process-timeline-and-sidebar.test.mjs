import assert from 'node:assert/strict';
import test from 'node:test';
import { createElement as h } from 'react';
import { act, create } from 'react-test-renderer';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { ProcessTimeline, formatDuration } from '../src/interview/chat/ProcessTimeline.tsx';
import Composer from '../src/interview/chat/Composer.tsx';
import InterviewShell from '../src/interview/InterviewShell.tsx';
import { AppStateProvider } from '../src/components/AppState.tsx';
import { InterviewAppearance } from '../src/interview/appearance.tsx';
import { setLocale } from '../src/i18n.ts';

function collectText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(' ');
  if (typeof node === 'object' && 'children' in node) return collectText(node.children);
  return '';
}

test('formatDuration formats sub-second and multi-second durations cleanly', () => {
  assert.equal(formatDuration(342), '342ms');
  assert.equal(formatDuration(1460), '1.5s');
  assert.equal(formatDuration(12400), '12s');
  assert.equal(formatDuration(undefined), '');
});

test('ProcessTimeline auto-expands when generating, auto-collapses when settled, and styles error tools honestly', async () => {
  const prevWin = globalThis.window;
  globalThis.window = Object.assign(new EventTarget(), {
    setInterval: () => 1,
    clearInterval: () => {},
  });
  try {
    const timeline = [
      { id: 'thought:r1', kind: 'thought', round: 1, status: 'streaming', text: '先核对 RRF 检索细节', elapsed_ms: 1200 },
      {
        id: 'tool:tc1',
        kind: 'tool',
        round: 1,
        tool: 'search_knowledge',
        title_zh: '检索知识库',
        title_en: 'Search library',
        args_summary: 'Hybrid RRF',
        status: 'done',
        elapsed_ms: 342,
        result_summary: '命中 3 条 · 《RAG 检索》BM25+Vector 融合',
      },
      {
        id: 'tool:tc2',
        kind: 'tool',
        round: 1,
        tool: 'code_read_slices',
        title_zh: '读取代码片段',
        title_en: 'Read code excerpts',
        args_summary: 'server/app/main.py:10-40',
        status: 'error',
        elapsed_ms: 89,
        result_summary: '本机守护进程未连接 · 无法直接读取本地源码',
      },
    ];

    const liveMsg = {
      id: 101,
      role: 'assistant',
      request_id: 'req-1',
      content: '',
      status: 'generating',
      attempt: 1,
      process_timeline: timeline,
      process_meta: { total_ms: 1631, thinking_ms: 1200, tool_count: 2, error_count: 1, has_thought: true },
    };

    let view;
    await act(async () => {
      view = create(h(ProcessTimeline, { message: liveMsg, english: false }));
    });
    const liveBody = view.root.findByProps({ 'data-testid': 'process-timeline-body' });
    const liveText = collectText(liveBody.toJSON ? liveBody.toJSON() : view.toJSON());
    assert.match(liveText, /先核对 RRF 检索细节/);
    assert.match(liveText, /342ms/);
    assert.match(liveText, /Hybrid RRF/);
    assert.match(liveText, /命中 3 条/);

    const toolNodes = view.root.findAllByProps({ 'data-testid': 'process-timeline-tool' });
    assert.equal(toolNodes.length, 2);
    assert.equal(toolNodes[0].props['data-tool-status'], 'done');
    assert.equal(toolNodes[1].props['data-tool-status'], 'error');

    // Transition to completed -> auto-collapses to airy summary bar
    const settledMsg = {
      ...liveMsg,
      status: 'completed',
      content: '完整回答',
      process_timeline: timeline.map((it) => (it.kind === 'thought' ? { ...it, status: 'done' } : it)),
    };
    await act(async () => {
      view.update(h(ProcessTimeline, { message: settledMsg, english: false }));
    });
    const toggleBtn = view.root.findByProps({ 'data-testid': 'process-timeline-toggle' });
    assert.equal(toggleBtn.props['aria-expanded'], false);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'process-timeline-body' }).length, 0);
    const headerText = collectText(view.toJSON());
    assert.match(headerText, /已思考 1\.2s/);
    assert.match(headerText, /调用 2 个工具/);
    assert.match(headerText, /1 项异常/);

    // Clicking toggle expands full timeline again
    await act(async () => {
      toggleBtn.props.onClick();
    });
    assert.equal(view.root.findByProps({ 'data-testid': 'process-timeline-toggle' }).props['aria-expanded'], true);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'process-timeline-body' }).length, 1);

    await act(async () => view.unmount());
  } finally {
    globalThis.window = prevWin;
  }
});

test('ProcessTimeline legacy fallback treats status=error without ok field as error (never green)', async () => {
  const legacyMsg = {
    id: 202,
    role: 'assistant',
    request_id: 'req-legacy',
    content: 'done',
    status: 'completed',
    attempt: 1,
    trace: {
      agent_react: {
        steps: [
          { tool: 'web_search', status: 'error', elapsed_ms: 410, result_preview: 'timeout' },
        ],
      },
    },
  };
  let view;
  await act(async () => {
    view = create(h(ProcessTimeline, { message: legacyMsg, english: false }));
  });
  await act(async () => {
    view.root.findByProps({ 'data-testid': 'process-timeline-toggle' }).props.onClick();
  });
  const toolNode = view.root.findByProps({ 'data-testid': 'process-timeline-tool' });
  assert.equal(toolNode.props['data-tool-status'], 'error');
  const txt = collectText(view.toJSON());
  assert.match(txt, /410ms/);
  assert.match(txt, /失败/);
  await act(async () => view.unmount());
});

test('Composer renders Deep Thinking toggle and flips between enabled and disabled', async () => {
  setLocale('zh-CN');
  const prev = { window: globalThis.window, localStorage: globalThis.localStorage, fetch: globalThis.fetch };
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  globalThis.localStorage = storage;
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: storage,
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  });
  globalThis.fetch = async () => Response.json({ models: [] });

  let lastMode = null;
  let view;
  try {
    await act(async () => {
      view = create(
        h(Composer, {
          input: '',
          put: () => {},
          role: null,
          selectRole: () => {},
          palette: false,
          togglePalette: () => {},
          start: () => {},
          open: () => {},
          send: () => {},
          disabled: false,
          running: false,
          interrupt: () => {},
          thinkingMode: 'enabled',
          onChangeThinkingMode: (next) => {
            lastMode = next;
          },
        }),
      );
    });
    const btn = view.root.findByProps({ 'data-testid': 'composer-thinking-toggle' });
    assert.equal(btn.props['aria-pressed'], true);
    assert.match(collectText(btn.toJSON ? btn.toJSON() : view.toJSON()), /深度思考/);
    await act(async () => {
      btn.props.onClick();
    });
    assert.equal(lastMode, 'disabled');
  } finally {
    if (view) await act(async () => view.unmount());
    Object.assign(globalThis, prev);
  }
});

test('InterviewShell shows working indicator for generating sessions and supports resizing sidebar width', async () => {
  setLocale('zh-CN');
  const prev = {
    window: globalThis.window,
    localStorage: globalThis.localStorage,
    document: globalThis.document,
    fetch: globalThis.fetch,
  };
  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
  };
  globalThis.localStorage = storage;
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: storage,
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    setInterval: () => 1,
    clearInterval: () => {},
    requestAnimationFrame: (cb) => { cb(); return 1; },
    cancelAnimationFrame: () => {},
  });
  globalThis.document = {
    title: '',
    documentElement: { dataset: {}, setAttribute() {}, style: { setProperty() {} } },
    body: { style: { cursor: '', userSelect: '' } },
    addEventListener() {},
    removeEventListener() {},
  };
  globalThis.fetch = async (url) => {
    const path = new URL(url, 'http://localhost').pathname;
    if (path.endsWith('/study/sessions')) {
      return Response.json({
        items: [
          { id: 11, title: '正在深挖 RAG 架构', is_generating: true, generating_stage: 'thinking' },
          { id: 12, title: '历史复盘记录', is_generating: false, generating_stage: null },
        ],
      });
    }
    if (path.endsWith('/settings/overview')) {
      return Response.json({ workspace: { name: 'Personal' }, account: { display_name: 'Lueyu' } });
    }
    if (path.endsWith('/packs')) {
      return Response.json({ default_pack_id: 'ai-engineering', packs: [] });
    }
    if (path.endsWith('/onboarding/state')) {
      return Response.json({ completed: true, steps: [] });
    }
    if (path.endsWith('/tasks')) {
      return Response.json({ items: [] });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [{ path: '/', element: h(InterviewShell), children: [{ path: 'chat', element: h('div', null, 'chat') }] }],
    { initialEntries: ['/chat'] },
  );
  let view;
  try {
    await act(async () => {
      view = create(
        h(AppStateProvider, null, h(InterviewAppearance, null, h(RouterProvider, { router }))),
      );
    });
    for (let i = 0; i < 6; i += 1) {
      await act(async () => { await Promise.resolve(); });
    }

    const badges = view.root.findAllByProps({ 'data-testid': 'recent-session-working-badge' });
    assert.equal(badges.length, 1);
    assert.match(collectText(view.toJSON()), /工作中/);

    // Live session activity event marks session #12 working immediately
    await act(async () => {
      globalThis.window.dispatchEvent(
        new CustomEvent('study-session-activity', {
          detail: { sessionId: 12, generating: true, stage: 'tools' },
        }),
      );
    });
    assert.equal(view.root.findAllByProps({ 'data-testid': 'recent-session-working-badge' }).length, 2);

    // Resizer handle widens via keyboard ArrowRight and resets via Home
    const resizer = view.root.findByProps({ 'data-testid': 'sidebar-rail-resizer' });
    assert.equal(resizer.props['aria-valuenow'], 224);
    await act(async () => {
      resizer.props.onKeyDown({ key: 'ArrowRight', preventDefault() {} });
    });
    assert.equal(view.root.findByProps({ 'data-testid': 'sidebar-rail-resizer' }).props['aria-valuenow'], 240);
    await act(async () => {
      view.root.findByProps({ 'data-testid': 'sidebar-rail-resizer' }).props.onKeyDown({ key: 'Home', preventDefault() {} });
    });
    assert.equal(view.root.findByProps({ 'data-testid': 'sidebar-rail-resizer' }).props['aria-valuenow'], 224);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    Object.assign(globalThis, prev);
  }
});

test('InterviewShell reconciles optimistic working badge back to idle when server finishes and stops polling', async () => {
  setLocale('zh-CN');
  const prev = {
    window: globalThis.window,
    localStorage: globalThis.localStorage,
    document: globalThis.document,
    fetch: globalThis.fetch,
    setInterval: globalThis.setInterval,
    clearInterval: globalThis.clearInterval,
    DateNow: Date.now,
  };
  let nowMs = 1_700_000_000_000;
  Date.now = () => nowMs;
  let serverGenerating = false;
  let intervalCb = null;
  let clearedCount = 0;
  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
  };
  globalThis.localStorage = storage;
  globalThis.setInterval = (cb) => { intervalCb = cb; return 42; };
  globalThis.clearInterval = () => { clearedCount += 1; intervalCb = null; };
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: storage,
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    setInterval: globalThis.setInterval,
    clearInterval: globalThis.clearInterval,
    requestAnimationFrame: (cb) => { cb(); return 1; },
    cancelAnimationFrame: () => {},
  });
  globalThis.document = {
    title: '',
    documentElement: { dataset: {}, setAttribute() {}, style: { setProperty() {} } },
    body: { style: { cursor: '', userSelect: '' } },
    addEventListener() {},
    removeEventListener() {},
  };
  globalThis.fetch = async (url) => {
    const path = new URL(url, 'http://localhost').pathname;
    if (path.endsWith('/study/sessions')) {
      return Response.json({
        items: [{ id: 12, title: '后台生成的会话', is_generating: serverGenerating, generating_stage: null }],
      });
    }
    if (path.endsWith('/settings/overview')) {
      return Response.json({ workspace: { name: 'Personal' }, account: { display_name: 'Lueyu' } });
    }
    if (path.endsWith('/packs')) {
      return Response.json({ default_pack_id: 'ai-engineering', packs: [] });
    }
    if (path.endsWith('/onboarding/state')) {
      return Response.json({ completed: true, steps: [] });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [{ path: '/', element: h(InterviewShell), children: [{ path: 'chat', element: h('div', null, 'chat') }] }],
    { initialEntries: ['/chat'] },
  );
  let view;
  try {
    await act(async () => {
      view = create(h(AppStateProvider, null, h(InterviewAppearance, null, h(RouterProvider, { router }))));
    });
    for (let i = 0; i < 6; i += 1) {
      await act(async () => { await Promise.resolve(); });
    }
    assert.equal(view.root.findAllByProps({ 'data-testid': 'recent-session-working-badge' }).length, 0);
    assert.equal(intervalCb, null);

    // Local session starts generating then unmounts (simulating user switching away)
    await act(async () => {
      globalThis.window.dispatchEvent(
        new CustomEvent('study-session-activity', {
          detail: { sessionId: 12, generating: true, stage: 'thinking' },
        }),
      );
    });
    assert.equal(view.root.findAllByProps({ 'data-testid': 'recent-session-working-badge' }).length, 1);
    assert.equal(typeof intervalCb, 'function');

    // 4s later, server poll returns is_generating: false -> override reconciles and polling stops
    nowMs += 4000;
    serverGenerating = false;
    await act(async () => {
      intervalCb();
      for (let i = 0; i < 6; i += 1) await Promise.resolve();
    });
    assert.equal(view.root.findAllByProps({ 'data-testid': 'recent-session-working-badge' }).length, 0);
    assert.equal(intervalCb, null);
    assert.ok(clearedCount >= 1);
  } finally {
    Date.now = prev.DateNow;
    globalThis.setInterval = prev.setInterval;
    globalThis.clearInterval = prev.clearInterval;
    if (view) await act(async () => view.unmount());
    router.dispose();
    globalThis.window = prev.window;
    globalThis.localStorage = prev.localStorage;
    globalThis.document = prev.document;
    globalThis.fetch = prev.fetch;
  }
});
