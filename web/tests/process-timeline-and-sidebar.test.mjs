import assert from 'node:assert/strict';
import test from 'node:test';
import { createElement as h } from 'react';
import { act, create } from 'react-test-renderer';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { AgentPartsRail, formatDuration } from '../src/interview/chat/AgentPartsRail.tsx';
import { replyProgress } from '../src/interview/chat/citationPresentation.ts';
import { buildActivityTree, reduceStreamWireFrame } from '../src/interview/chat/streamPartsReducer.ts';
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

test('AgentPartsRail streams auto-fold thoughts, renders compact settled rail (<=6 steps), folds >6 steps, and opens Observation drawer', async () => {
  const prevWin = globalThis.window;
  globalThis.window = Object.assign(new EventTarget(), {
    setInterval: () => 1,
    clearInterval: () => {},
  });
  let view;
  try {
    const parts = [
      { id: 'thought:r0', kind: 'thought', round: 0, status: 'done', title: '先核对 RRF 检索细节', text: '先核对 RRF 检索细节与权重配置', elapsed_ms: 1200 },
      {
        id: 'tool:tc1',
        kind: 'tool',
        round: 1,
        batch_id: 'b:r1',
        tool: 'search_knowledge',
        tool_call_id: 'tc1',
        title_zh: '检索知识库',
        title_en: 'Search library',
        args_summary: 'Hybrid RRF',
        input_fields: [{ k: 'query', v: 'Hybrid RRF' }],
        status: 'done',
        elapsed_ms: 342,
        result_summary: '命中 3 条 · 《RAG 检索》BM25+Vector 融合',
        observation_preview: { items: ['《RAG 检索》BM25+Vector 融合'], total_bytes: 512, has_full_output: true },
        has_full_output: true,
      },
      {
        id: 'tool:tc2',
        kind: 'tool',
        round: 1,
        batch_id: 'b:r1',
        tool: 'code_read_slices',
        tool_call_id: 'tc2',
        title_zh: '读取代码片段',
        title_en: 'Read code excerpts',
        args_summary: 'server/app/main.py:10-40',
        status: 'error',
        elapsed_ms: 89,
        result_summary: '本机守护进程未连接 · 无法直接读取本地源码',
        recovery_kind: 'device_offline',
        observation_preview: {
          items: ['本机守护进程未连接 · 无法直接读取本地源码'],
          recovery_hint: '请在本机运行 interviewbuddy daemon start',
        },
      },
      { id: 'subprog:s1', kind: 'thought', round: 1, parent_id: 'tool:tc1', status: 'done', title: '子思考', text: '对比 RRF k=60 曲线', elapsed_ms: 300 },
      { id: 'thought:r1', kind: 'thought', round: 1, status: 'streaming', title: '整理最终结论', text: '正在结合检索命中组织回答', elapsed_ms: 600 },
    ];

    const liveMsg = {
      id: 101,
      role: 'assistant',
      request_id: 'req-1',
      content: '',
      status: 'generating',
      attempt: 1,
      parts,
      parts_meta: { total_ms: 2231, thinking_ms: 1800, tool_count: 2, thought_count: 3, step_count: 5, error_count: 1, has_thought: true },
    };

    await act(async () => {
      view = create(h(AgentPartsRail, { message: liveMsg, sessionId: 9, english: false, isDeveloper: false }));
    });
    const thoughtNodes = view.root.findAllByProps({ 'data-testid': 'process-timeline-thought' });
    const r0 = thoughtNodes.find((n) => n.props['data-part-id'] === 'thought:r0');
    const r1 = thoughtNodes.find((n) => n.props['data-part-id'] === 'thought:r1');
    assert.equal(r0.props['data-expanded'], 'false', 'older finished thought auto-folds while streaming');
    assert.equal(r1.props['data-expanded'], 'true', 'active tail streaming thought auto-expands');

    // Parallel batch and subagent indented tree render cleanly
    assert.equal(view.root.findAllByProps({ 'data-testid': 'process-timeline-batch' }).length, 1);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'process-timeline-subagent' }).length, 1);

    const toolNodes = view.root.findAllByProps({ 'data-testid': 'process-timeline-tool' });
    assert.equal(toolNodes.length, 2);
    assert.equal(toolNodes[0].props['data-tool-status'], 'done');
    assert.equal(toolNodes[1].props['data-tool-status'], 'error');

    // Clicking tool 1 opens Input + Observation drawer (no raw JSON button for standard user)
    await act(async () => {
      toolNodes[0].findByType('button').props.onClick();
    });
    const drawer = view.root.findByProps({ 'data-testid': 'process-timeline-observation' });
    const drawerText = collectText(drawer.toJSON ? drawer.toJSON() : view.toJSON());
    assert.match(drawerText, /query\s*:\s*Hybrid RRF/);
    assert.match(drawerText, /BM25\+Vector 融合/);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'process-timeline-raw-json-toggle' }).length, 0);

    // Settled <= 6 steps stays visible as Antigravity compact rail (thoughts collapsed, tools scan-friendly)
    const settledMsg = {
      ...liveMsg,
      status: 'completed',
      content: '完整回答',
      parts: parts.map((it) => (it.kind === 'thought' ? { ...it, status: 'done' } : it)),
    };
    await act(async () => {
      view.update(h(AgentPartsRail, { message: settledMsg, sessionId: 9, english: false, isDeveloper: true }));
    });
    assert.equal(view.root.findAllByProps({ 'data-testid': 'process-timeline-body' }).length, 1);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'process-timeline-raw-json-toggle' }).length, 1, 'developer sees raw JSON toggle');

    // Settled > 6 steps auto-folds behind summary toggle bar and expands on click
    const longParts = Array.from({ length: 7 }, (_, i) => ({
      id: `tool:long_${i}`,
      kind: 'tool',
      round: i + 1,
      tool: 'code_search_text',
      args_summary: `pat_${i}`,
      status: 'done',
      elapsed_ms: 100,
    }));
    await act(async () => {
      view.update(h(AgentPartsRail, { message: { ...settledMsg, parts: longParts, parts_meta: { tool_count: 7, step_count: 7, total_ms: 700 } }, english: false }));
    });
    const toggleBtn = view.root.findByProps({ 'data-testid': 'process-timeline-toggle' });
    assert.equal(toggleBtn.props['aria-expanded'], false);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'process-timeline-body' }).length, 0);
    await act(async () => {
      toggleBtn.props.onClick();
    });
    assert.equal(view.root.findAllByProps({ 'data-testid': 'process-timeline-body' }).length, 1);
  } finally {
    if (view) await act(async () => view.unmount());
    globalThis.window = prevWin;
  }
});

test('AgentPartsRail legacy fallback treats status=error without ok field as error (never green)', async () => {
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
    view = create(h(AgentPartsRail, { message: legacyMsg, english: false }));
  });
  const toolNode = view.root.findByProps({ 'data-testid': 'process-timeline-tool' });
  assert.equal(toolNode.props['data-tool-status'], 'error');
  const txt = collectText(view.toJSON());
  assert.match(txt, /410ms/);
  assert.match(txt, /失败/);
  await act(async () => view.unmount());
});

test('reduceStreamWireFrame applies incremental part_start, part_delta, part_update, and done cleanly', () => {
  let acc = null;
  let ev;
  ({ next: acc, event: ev } = reduceStreamWireFrame(acc, { type: 'snapshot', seq: 0, id: 7, attempt: 1, status: 'generating', stage: 'queued', content: '', parts: [] }));
  assert.equal(ev.stage, 'queued');
  ({ next: acc, event: ev } = reduceStreamWireFrame(acc, { type: 'part_start', seq: 1, id: 7, attempt: 1, part: { id: 'thought:r0', kind: 'thought', round: 0, status: 'streaming', text: '先查' } }));
  ({ next: acc, event: ev } = reduceStreamWireFrame(acc, { type: 'part_delta', seq: 2, id: 7, attempt: 1, part_id: 'thought:r0', delta: '源码' }));
  ({ next: acc, event: ev } = reduceStreamWireFrame(acc, { type: 'part_start', seq: 3, id: 7, attempt: 1, part: { id: 'text:r0', kind: 'text', round: 0, status: 'streaming', text: '结论：' } }));
  ({ next: acc, event: ev } = reduceStreamWireFrame(acc, { type: 'part_delta', seq: 4, id: 7, attempt: 1, part_id: 'text:r0', delta: '正常' }));
  assert.equal(ev.parts?.length, 2);
  assert.equal(ev.content, '结论：正常');
  assert.equal(ev.reasoning, '先查源码');
  assert.equal(ev.seq, 4);
  const tree = buildActivityTree(ev.parts.filter((p) => p.kind !== 'text'));
  assert.equal(tree.length, 1);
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

test('Last-Event-ID reconnect preserves seeded accumulator parts and AgentPartsRail disables full-output fetch during streaming/subagents', async () => {
  const { createStreamAccumulator, reduceStreamWireFrame } = await import('../src/interview/chat/streamPartsReducer.ts');
  const seeded = createStreamAccumulator({
    id: 42,
    attempt: 1,
    status: 'generating',
    stage: 'generating',
    content: '已流式输出的前半段',
    parts: [
      { id: 'thought:r0', kind: 'thought', round: 0, status: 'done', title: '第一轮思考', text: '先查源码', elapsed_ms: 900 },
      { id: 'text:r1', kind: 'text', round: 1, status: 'streaming', text: '已流式输出的前半段' },
    ],
    seq: 5,
  });
  const afterDelta = reduceStreamWireFrame(seeded, {
    type: 'part_delta',
    seq: 6,
    id: 42,
    attempt: 1,
    part_id: 'text:r1',
    delta: '＋续传后半段',
  });
  assert.equal(afterDelta.event.parts.length, 2, 'Reconnect delta must preserve prior thought part');
  assert.equal(afterDelta.event.content, '已流式输出的前半段＋续传后半段');

  // Empty cleared text part_update removes duplicate pre-tool narration from body
  const afterClear = reduceStreamWireFrame(afterDelta.next, {
    type: 'part_update',
    seq: 7,
    id: 42,
    attempt: 1,
    part_id: 'text:r1',
    patch: { status: 'done', text: '' },
  });
  assert.equal(afterClear.event.content, '');

  // AgentPartsRail must NOT render "查看完整输出" during streaming OR for sub:* child tools
  let view;
  try {
    await act(async () => {
      view = create(
        h(AgentPartsRail, {
          sessionId: 1,
          isDeveloper: true,
          message: {
            id: 42,
            role: 'assistant',
            status: 'generating',
            content: '',
            parts: [
              {
                id: 'tool:tc1',
                kind: 'tool',
                round: 1,
                tool: 'code_search_text',
                tool_call_id: 'tc1',
                status: 'done',
                has_full_output: true,
                observation_preview: { items: ['hit'], has_full_output: true },
              },
              {
                id: 'tool:sub:1:r1:tc2',
                kind: 'tool',
                round: 1,
                parent_id: 'tool:tc1',
                tool: 'code_read_slices',
                tool_call_id: 'sub:1:r1:tc2',
                status: 'done',
                has_full_output: false,
                observation_preview: { items: ['slice'], has_full_output: true },
              },
            ],
          },
        }),
      );
    });
    const btns = view.root.findAllByType('button');
    for (const b of btns) {
      await act(async () => b.props.onClick?.());
    }
    assert.equal(
      view.root.findAllByProps({ 'data-testid': 'process-timeline-load-full' }).length,
      0,
      'Must never offer full-output fetch while message is still generating or on sub:* child tool',
    );
  } finally {
    if (view) await act(async () => view.unmount());
  }
});

test('replyProgress formats preparing_tool stages without leaking raw snake_case identifiers', () => {
  assert.equal(replyProgress('preparing_tool:render_visual', false, '准备中'), '正在准备调用「生成图解卡片」…');
  assert.equal(replyProgress('preparing_tool:render_visual', true, 'Preparing'), 'Preparing Generate visual block…');
  assert.equal(replyProgress('preparing_tool:render_', false, '准备中'), '正在准备调用工具…');
  assert.equal(replyProgress('preparing_tool', true, 'Preparing'), 'Preparing tool call…');
});

test('AgentPartsRail ticks active streaming thought timer locally and renders preparing_tool stage at tail', async () => {
  const prevWin = globalThis.window;
  const prevNow = Date.now;
  let fakeNow = 1_700_000_000_000;
  let intervalCb = null;
  Date.now = () => fakeNow;
  globalThis.window = Object.assign(new EventTarget(), {
    setInterval: (fn) => {
      intervalCb = fn;
      return 1;
    },
    clearInterval: () => {
      intervalCb = null;
    },
  });
  let view;
  try {
    const liveMsg = {
      id: 303,
      role: 'assistant',
      request_id: 'req-live-tick',
      content: '',
      status: 'generating',
      attempt: 1,
      parts: [
        {
          id: 'thought:r0',
          kind: 'thought',
          round: 0,
          status: 'streaming',
          title: '正在推理 4-Zone 架构',
          text: '持续深度思考中',
          elapsed_ms: 5000,
        },
      ],
      parts_meta: { total_ms: 5000, thinking_ms: 5000, tool_count: 0, thought_count: 1, step_count: 1, error_count: 0, has_thought: true },
    };

    await act(async () => {
      view = create(h(AgentPartsRail, { message: liveMsg, sessionId: 9, english: false }));
    });
    assert.match(collectText(view.toJSON()), /思考中 5\.0s/);

    // Advance clock 6 seconds with zero new server frames -> local timer keeps ticking.
    fakeNow += 6000;
    await act(async () => {
      intervalCb?.();
    });
    assert.match(collectText(view.toJSON()), /思考中 11s/);

    // Once thought finishes and stage switches to preparing_tool:render_visual, stage row renders at bottom of rail.
    const prepMsg = {
      ...liveMsg,
      trace: { stage: 'preparing_tool:render_visual' },
      parts: [{ ...liveMsg.parts[0], status: 'done', elapsed_ms: 11000 }],
    };
    await act(async () => {
      view.update(
        h(AgentPartsRail, {
          message: prepMsg,
          sessionId: 9,
          english: false,
          fallbackStageLabel: replyProgress('preparing_tool:render_visual', false, '准备中'),
        }),
      );
    });
    const stageNode = view.root.findByProps({ 'data-testid': 'process-timeline-stage' });
    assert.ok(stageNode);
    assert.match(collectText(view.toJSON()), /正在准备调用「生成图解卡片」/);
    const bodyChildren = view.root.findByProps({ 'data-testid': 'process-timeline-body' }).children;
    const lastChild = bodyChildren[bodyChildren.length - 1];
    assert.equal(lastChild.props['data-testid'], 'process-timeline-stage', 'Distinct stage indicator should render at rail tail');
  } finally {
    if (view) await act(async () => view.unmount());
    Date.now = prevNow;
    globalThis.window = prevWin;
  }
});
