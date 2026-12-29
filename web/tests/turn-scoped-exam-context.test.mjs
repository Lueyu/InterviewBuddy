import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { createElement as h } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { act, create } from 'react-test-renderer';

import { getLocale, setLocale } from '../src/i18n.ts';
import ChatWorkspace from '../src/interview/chat/ChatWorkspace.tsx';

function installTestBrowserEnv(fetchHandler) {
  const previous = { window: globalThis.window, localStorage: globalThis.localStorage, fetch: globalThis.fetch };
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  globalThis.localStorage = storage;
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: storage,
    innerWidth: 1440,
    innerHeight: 900,
    location: new URL('http://localhost/chat'),
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  });
  globalThis.fetch = fetchHandler;
  return () => Object.assign(globalThis, previous);
}

const SAMPLE_REPORT = {
  id: 42,
  title: '模拟考试（AI 实时出卷）· Prefix KV-Cache 与动态权限治理',
  kind: 'diagnosis',
  status: 'COMPLETED',
  score: 27.8,
  gained_points: 6.94,
  total_points: 25,
  duration_minutes: 15,
  summary: { overall: { weak: ['上下文工程'] } },
  questions: [
    {
      order_no: 2,
      question_id: 202,
      title: '请为多租户多轮 Agent 设计 4-Zone 上下文与动态权限治理方案',
      qtype: 'open',
      skill: '上下文工程',
      verdict: 'WRONG',
      points: 1.5625,
      max_points: 5,
      answer: {
        verdict: 'WRONG',
        points: 1.5625,
        max_points: 5,
        text_answer: '原答摘要',
        feedback: { advice: '补强权限失效策略' },
      },
    },
  ],
};

test('turn-scoped exam mount auto-clears after send, stamps user bubble provenance, and keeps Turn 2 clean', async () => {
  const locale = getLocale();
  setLocale('zh-CN');
  const sentBodies = [];
  const messages = [];
  let nextMsgId = 100;

  const restore = installTestBrowserEnv(async (url, options = {}) => {
    const path = new URL(url, 'http://localhost').pathname;
    if (path.endsWith('/study/sessions/26/messages')) {
      const body = JSON.parse(options.body);
      sentBodies.push(body);
      const uId = nextMsgId++;
      const aId = nextMsgId++;
      messages.push(
        {
          id: uId,
          request_id: body.request_id,
          role: 'user',
          content: body.content,
          status: 'completed',
          context_attachments: body.context_attachments ?? null,
        },
        {
          id: aId,
          request_id: body.request_id,
          role: 'assistant',
          content: '好的，已复盘。',
          status: 'completed',
        },
      );
      return Response.json({ status: 'completed', assistant_message_id: aId });
    }
    if (path.endsWith('/study/sessions/26')) {
      return Response.json({ id: 26, title: '复盘对话', status: 'active', context: {}, messages });
    }
    if (path.endsWith('/exams/42/report')) {
      return Response.json(SAMPLE_REPORT);
    }
    if (path.endsWith('/exams')) {
      return Response.json({
        kinds: [],
        history: [
          {
            id: 42,
            title: SAMPLE_REPORT.title,
            kind: 'diagnosis',
            status: 'COMPLETED',
            score: 27.8,
            question_count: 5,
            completed_at: '2026-12-29T10:00:00Z',
          },
        ],
      });
    }
    if (path.endsWith('/projects')) {
      return Response.json({ items: [] });
    }
    return Response.json({ items: [] });
  });

  const router = createMemoryRouter([{ path: '/chat/:sessionId?', element: h(ChatWorkspace) }], {
    initialEntries: ['/chat/26?report=42'],
  });
  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });
    // 1. Pre-mounted turn-scoped exam chip appears in unified composer strip (NO sticky red-box bar!)
    assert.equal(view.root.findAllByProps({ 'data-testid': 'composer-exam-focus-pill' }).length, 0);
    assert.ok(view.root.findByProps({ 'data-testid': 'composer-context-chip-exam:42' }));
    // Slim topbar has teaching modes WITHOUT "已绑定考试" text
    const modeBar = view.root.findByProps({ 'data-testid': 'exam-tutor-mode-bar' });
    assert.equal(modeBar.findAllByProps({ className: 'ia-tutor-bound-pill' }).length, 0);

    // 2. Send Turn 1 -> carries exam:42 attachment, then auto-clears Composer chip
    const input = () => view.root.findByProps({ 'aria-label': '聊天输入' });
    const form = () => view.root.findByProps({ 'data-tour-id': 'composer' });
    await act(async () => {
      input().props.onChange({ target: { value: '帮我总结整场失分共性' } });
    });
    await act(async () => {
      await form().props.onSubmit({ preventDefault() {} });
    });
    assert.equal(sentBodies.length, 1);
    assert.equal(sentBodies[0].context_attachments?.[0]?.kind, 'exam');
    assert.equal(sentBodies[0].context_attachments?.[0]?.ref_id, 42);
    assert.equal(sentBodies[0].viewport_exam_id, 42);
    // Chip auto-cleared from Composer!
    assert.equal(view.root.findAllByProps({ 'data-testid': 'composer-context-chip-exam:42' }).length, 0);
    // Provenance capsule rendered on sent Turn 1 user bubble!
    assert.ok(view.root.findByProps({ 'data-testid': 'user-context-capsule-exam-42' }));

    // 3. Send Turn 2 -> NO context_attachments re-sent (only lightweight viewport_exam_id!)
    await act(async () => {
      input().props.onChange({ target: { value: '顺便问一下 Redis 哨兵怎么选主？' } });
    });
    await act(async () => {
      await form().props.onSubmit({ preventDefault() {} });
    });
    assert.equal(sentBodies.length, 2);
    assert.equal(sentBodies[1].context_attachments, undefined);
    assert.equal(sentBodies[1].viewport_exam_id, 42);

    // 4. Quote Question 2 from ExamReviewPane mounts chip WITHOUT auto-sending
    const quoteBtn = view.root.findByProps({ 'data-testid': 'quote-question-btn-2' });
    await act(async () => {
      quoteBtn.props.onClick();
    });
    assert.equal(sentBodies.length, 2);
    assert.ok(view.root.findByProps({ 'data-testid': 'composer-context-chip-exam-q:42:2' }));

    // 5. Pinning Q2 keeps it mounted after send until explicitly unpinned
    const pinBtn = view.root.findByProps({ 'data-testid': 'context-pin-exam-q:42:2' });
    await act(async () => {
      pinBtn.props.onClick();
    });
    await act(async () => {
      input().props.onChange({ target: { value: '请逐点拆解第 2 题权限失效策略' } });
    });
    await act(async () => {
      await form().props.onSubmit({ preventDefault() {} });
    });
    assert.equal(sentBodies.length, 3);
    assert.equal(sentBodies[2].context_attachments?.[0]?.kind, 'exam_question');
    assert.equal(sentBodies[2].context_attachments?.[0]?.pinned, true);
    // Pinned chip stays in Composer!
    assert.ok(view.root.findByProps({ 'data-testid': 'composer-context-chip-exam-q:42:2' }));
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    setLocale(locale);
    restore();
  }
});

test('AddContextPopover lists exams and expands inline questions to mount in a normal non-split chat', async () => {
  const locale = getLocale();
  setLocale('zh-CN');

  const restore = installTestBrowserEnv(async (url) => {
    const path = new URL(url, 'http://localhost').pathname;
    if (path.endsWith('/study/sessions/30')) {
      return Response.json({ id: 30, title: '普通对话', status: 'active', context: {}, messages: [] });
    }
    if (path.endsWith('/exams')) {
      return Response.json({
        kinds: [],
        history: [
          {
            id: 42,
            title: SAMPLE_REPORT.title,
            kind: 'diagnosis',
            status: 'COMPLETED',
            score: 27.8,
            question_count: 5,
            completed_at: '2026-12-29T10:00:00Z',
          },
        ],
      });
    }
    if (path.endsWith('/exams/42/report')) {
      return Response.json(SAMPLE_REPORT);
    }
    if (path.endsWith('/projects')) {
      return Response.json({ items: [] });
    }
    return Response.json({ items: [] });
  });

  const router = createMemoryRouter([{ path: '/chat/:sessionId?', element: h(ChatWorkspace) }], {
    initialEntries: ['/chat/30'],
  });
  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });
    // Initially normal chat has no teaching mode bar
    assert.equal(view.root.findAllByProps({ 'data-testid': 'exam-tutor-mode-bar' }).length, 0);

    // Open "+ 挂载资料" popover
    const plusBtn = view.root.findByProps({ 'data-testid': 'composer-plus-trigger' });
    await act(async () => {
      plusBtn.props.onClick();
    });
    assert.ok(view.root.findByProps({ 'data-testid': 'ctx-exam-reports' }));
    assert.ok(view.root.findByProps({ 'data-testid': 'ctx-exam-row-42' }));

    // Expand inline questions without nested modal & mount Q2
    const expandBtn = view.root.findByProps({ 'data-testid': 'ctx-exam-expand-42' });
    await act(async () => {
      expandBtn.props.onClick();
    });
    const q2Btn = view.root.findByProps({ 'data-testid': 'ctx-exam-42-q-2' });
    await act(async () => {
      q2Btn.props.onClick();
    });
    assert.ok(view.root.findByProps({ 'data-testid': 'composer-context-chip-exam-q:42:2' }));
    // Mounting an exam chip activates the slim teaching mode bar even in a normal chat!
    assert.ok(view.root.findByProps({ 'data-testid': 'exam-tutor-mode-bar' }));
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    setLocale(locale);
    restore();
  }
});

test('pinned exam_question hydrates canonical exam-q id without duplicates and provenance capsule switches split exam even when ?report= is set', async () => {
  const locale = getLocale();
  setLocale('zh-CN');
  const requestedReports = [];

  const restore = installTestBrowserEnv(async (url) => {
    const path = new URL(url, 'http://localhost').pathname;
    if (path.endsWith('/study/sessions/31')) {
      return Response.json({
        id: 31,
        title: '复盘切卷验证',
        status: 'active',
        context: {
          pinned_contexts: [
            {
              kind: 'exam_question',
              ref_id: '42:2',
              label: '第 2 题 · 4-Zone 上下文',
              meta: { exam_id: 42, order_no: 2 },
              pinned: true,
            },
          ],
        },
        messages: [
          {
            id: 501,
            request_id: 'req-501',
            role: 'user',
            content: '顺便看下 99 号试卷第 1 题',
            status: 'completed',
            context_attachments: [
              {
                kind: 'exam_question',
                ref_id: '99:1',
                label: '第 1 题 · 另一场考试',
                meta: { exam_id: 99 },
                pinned: false,
              },
            ],
          },
          {
            id: 502,
            request_id: 'req-501',
            role: 'assistant',
            content: '已查看 99 号试卷第 1 题。',
            status: 'completed',
          },
        ],
      });
    }
    const m = path.match(/\/exams\/(\d+)\/report$/);
    if (m) {
      const id = Number(m[1]);
      requestedReports.push(id);
      return Response.json({ ...SAMPLE_REPORT, id, title: `试卷 #${id}` });
    }
    return Response.json({ items: [], history: [] });
  });

  const router = createMemoryRouter([{ path: '/chat/:sessionId?', element: h(ChatWorkspace) }], {
    initialEntries: ['/chat/31?report=42'],
  });
  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });
    // 1. Pinned exam_question hydrates with canonical exam-q:42:2 id; quoting Q2 does not duplicate it
    assert.equal(view.root.findAllByProps({ 'data-testid': 'composer-context-chip-exam-q:42:2' }).length, 1);
    const quoteBtn = view.root.findByProps({ 'data-testid': 'quote-question-btn-2' });
    await act(async () => {
      quoteBtn.props.onClick();
    });
    assert.equal(view.root.findAllByProps({ 'data-testid': 'composer-context-chip-exam-q:42:2' }).length, 1);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'composer-context-chip-exam_question:42:2' }).length, 0);

    // 2. Clicking provenance capsule for exam 99 switches split pane away from ?report=42
    const cap99 = view.root.findByProps({ 'data-testid': 'user-context-capsule-exam_question-99:1' });
    await act(async () => {
      cap99.props.onClick();
    });
    assert.ok(requestedReports.includes(99));
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    setLocale(locale);
    restore();
  }
});

test('empty-chat exam topbar docking, borderless skill-param select cascade, and chip alignment CSS invariants', () => {
  const dir = path.dirname(fileURLToPath(import.meta.url));
  const editorialCss = fs.readFileSync(
    path.join(dir, '../src/interview/styles/editorial-v5.css'),
    'utf8',
  );
  const chatCss = fs.readFileSync(
    path.join(dir, '../src/interview/chat/chat.css'),
    'utf8',
  );
  const mobileCss = fs.readFileSync(
    path.join(dir, '../src/interview/mobile/mobile-native.css'),
    'utf8',
  );

  // 1. Empty chat with a top slot (e.g. exam tutor mode bar) docks top-slot instead of centering it in mid-air
  assert.match(
    editorialCss,
    /\.ia-chat-main\[data-minimal-empty="true"\]\[data-has-top-bar="true"\]\s*>\s*\.ia-chat-top-slot\s*\{[^}]*position:\s*sticky;[^}]*top:\s*0;/s,
  );
  // 2. Inline skill param <select> has >= (0,3,1) specificity to beat .ia-chat :is(input:not(...), select, textarea)
  assert.match(
    chatCss,
    /\.ia-chat\s+\.cp-skill-param-pill\s+select\.cp-skill-param-select\s*\{[^}]*width:\s*auto;[^}]*border:\s*0;[^}]*background:\s*transparent;/s,
  );
  // 3. Mobile override preserves >= (0,4,1) specificity & >= 44px touch pill without restoring inner select borders
  assert.match(
    mobileCss,
    /\.interview-app\s+\.ia-chat\s+\.cp-skill-param-pill\s+select\.cp-skill-param-select\s*\{[^}]*border:\s*0;[^}]*min-height:\s*42px;/s,
  );
  // 4. Composer attachment tray has zero horizontal indent and allows full exam titles before ellipsizing
  assert.match(
    chatCss,
    /\.cp-composer-attachments\s*\{[^}]*padding:\s*2px\s+0;/s,
  );
  assert.match(
    chatCss,
    /\.cp-composer-attach-chip\s*\{[^}]*max-width:\s*min\(100%,\s*420px\);/s,
  );
});
