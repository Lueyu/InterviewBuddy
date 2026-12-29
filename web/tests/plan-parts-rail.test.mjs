import assert from 'node:assert/strict';
import test from 'node:test';
import { createElement as h } from 'react';
import { act, create } from 'react-test-renderer';
import { AgentPartsRail } from '../src/interview/chat/AgentPartsRail.tsx';
import { normalizeMessageParts, reduceStreamWireFrame } from '../src/interview/chat/streamPartsReducer.ts';

function collectText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(' ');
  if (typeof node === 'object' && 'children' in node) return collectText(node.children);
  return '';
}

test('reduceStreamWireFrame updates plan:active in place across part_start and part_update without duplicating items', () => {
  const f1 = reduceStreamWireFrame(null, {
    type: 'part_start',
    id: 101,
    attempt: 1,
    seq: 1,
    part: {
      id: 'plan:active',
      kind: 'plan',
      round: 1,
      status: 'in_progress',
      explanation: '先核对源码再对比权衡',
      steps: [
        { id: 's1', title: '检查 ReAct 循环机制', status: 'in_progress' },
        { id: 's2', title: '汇总对比权衡表', status: 'pending' },
      ],
      counts: { total: 2, completed: 0, in_progress: 1, pending: 1, skipped: 0, blocked: 0 },
    },
  });
  assert.equal(f1.next.parts.filter((p) => p.kind === 'plan').length, 1);

  const f2 = reduceStreamWireFrame(f1.next, {
    type: 'part_update',
    id: 101,
    attempt: 1,
    seq: 2,
    part_id: 'plan:active',
    patch: {
      id: 'plan:active',
      kind: 'plan',
      round: 2,
      status: 'completed',
      steps: [
        { id: 's1', title: '检查 ReAct 循环机制', status: 'completed' },
        { id: 's2', title: '汇总对比权衡表', status: 'completed' },
      ],
      counts: { total: 2, completed: 2, in_progress: 0, pending: 0, skipped: 0, blocked: 0 },
    },
  });

  const planParts = f2.next.parts.filter((p) => p.kind === 'plan');
  assert.equal(planParts.length, 1);
  assert.equal(planParts[0].status, 'completed');
  assert.equal(planParts[0].explanation, undefined, 'Stale explanation should clear when omitted from replacement patch');
  assert.equal(f2.event.process_timeline, undefined, 'Plan part stays separated from legacy thought/tool timeline');

  // Replayed part_start without explanation also clears stale explanation (P2-2)
  const f3 = reduceStreamWireFrame(f1.next, {
    type: 'part_start',
    id: 101,
    attempt: 1,
    seq: 3,
    part: {
      id: 'plan:active',
      kind: 'plan',
      round: 2,
      status: 'completed',
      steps: [{ id: 's1', title: '检查 ReAct 循环机制', status: 'completed' }],
    },
  });
  assert.equal(f3.next.parts.find((p) => p.kind === 'plan')?.explanation, undefined);
});

test('AgentPartsRail renders live-expanded, settled-collapsed, blocked-open, and zero-plan simple turns cleanly', async () => {
  const prevWin = globalThis.window;
  globalThis.window = Object.assign(new EventTarget(), {
    setInterval: () => 1,
    clearInterval: () => {},
  });
  let view;
  try {
    // 1. Simple turn without plan renders zero plan strip
    const simpleMsg = {
      id: 200,
      role: 'assistant',
      status: 'completed',
      content: '纯概念回答。',
      parts: [{ id: 'text:final', kind: 'text', round: 0, status: 'done', ref: 'content' }],
    };
    await act(async () => {
      view = create(h(AgentPartsRail, { message: simpleMsg }));
    });
    assert.equal(view.toJSON(), null);

    // 2. Streaming multi-step turn auto-expands plan checklist
    const livePlanParts = [
      {
        id: 'plan:active',
        kind: 'plan',
        round: 1,
        status: 'in_progress',
        explanation: '分三步完成对比与验证',
        steps: [
          { id: 's1', title: '核对核心循环边界', status: 'completed' },
          { id: 's2', title: '检查工具缓存指纹', status: 'in_progress', note: '正在对照 toolset.py' },
          { id: 's3', title: '跳过旧索引器对照', status: 'skipped' },
          { id: 's4', title: '输出最终权衡结论', status: 'pending' },
        ],
        counts: { total: 4, completed: 1, in_progress: 1, pending: 1, skipped: 1, blocked: 0 },
      },
    ];
    await act(async () => {
      view.update(h(AgentPartsRail, {
        message: { id: 201, role: 'assistant', status: 'generating', attempt: 1, content: '', parts: livePlanParts },
      }));
    });
    const livePlan = view.root.findByProps({ 'data-testid': 'process-plan-checklist' });
    assert.equal(livePlan.props['data-expanded'], 'true');
    const liveText = collectText(view.toJSON());
    assert.match(liveText, /执行计划 · 1\/4/);
    assert.match(liveText, /核对核心循环边界/);
    assert.match(liveText, /正在对照 toolset\.py/);
    assert.doesNotMatch(liveText, /update_plan|in_progress|pending/);

    // 3. Settled completed plan auto-collapses to compact header bar, expandable on full-row click
    const settledPlanParts = [
      {
        id: 'plan:active',
        kind: 'plan',
        round: 2,
        status: 'completed',
        steps: [
          { id: 's1', title: '核对核心循环边界', status: 'completed' },
          { id: 's2', title: '检查工具缓存指纹', status: 'completed' },
        ],
        counts: { total: 2, completed: 2, in_progress: 0, pending: 0, skipped: 0, blocked: 0 },
      },
    ];
    await act(async () => {
      view.update(h(AgentPartsRail, {
        message: { id: 201, role: 'assistant', status: 'completed', attempt: 1, content: '完成。', parts: settledPlanParts },
      }));
    });
    const settledPlan = view.root.findByProps({ 'data-testid': 'process-plan-checklist' });
    assert.equal(settledPlan.props['data-expanded'], 'false');
    assert.match(collectText(view.toJSON()), /执行计划 · 已完成 2\/2/);

    const toggleBtn = view.root.findByProps({ 'data-testid': 'process-plan-toggle' });
    await act(async () => {
      toggleBtn.props.onClick();
    });
    assert.equal(view.root.findByProps({ 'data-testid': 'process-plan-checklist' }).props['data-expanded'], 'true');
    assert.equal(view.root.findAllByProps({ 'data-testid': 'process-plan-step' }).length, 2);

    // 4. Blocked plan stays expanded on settle and shows alert badge (EN locale check)
    const blockedMsg = {
      id: 202,
      role: 'assistant',
      status: 'completed',
      attempt: 1,
      content: 'Partial result.',
      parts: [
        {
          id: 'plan:active',
          kind: 'plan',
          round: 2,
          status: 'blocked',
          steps: [
            { id: 's1', title: 'Inspect local repo', status: 'blocked', note: 'Companion daemon offline' },
            { id: 's2', title: 'Review uploaded notes', status: 'completed' },
          ],
          counts: { total: 2, completed: 1, in_progress: 0, pending: 0, skipped: 0, blocked: 1 },
        },
      ],
    };
    const norm = normalizeMessageParts(blockedMsg);
    assert.equal(norm.planPart?.status, 'blocked');
    assert.equal(norm.meta.has_plan, true);

    await act(async () => {
      view.update(h(AgentPartsRail, { message: blockedMsg, english: true }));
    });
    const blockedEl = view.root.findByProps({ 'data-testid': 'process-plan-checklist' });
    assert.equal(blockedEl.props['data-expanded'], 'true');
    const enText = collectText(view.toJSON());
    assert.match(enText, /Plan · 1\/2/);
    assert.match(enText, /1 blocked/);
    assert.match(enText, /Blocked/);
  } finally {
    if (view) {
      await act(async () => {
        view.unmount();
      });
    }
    globalThis.window = prevWin;
  }
});
