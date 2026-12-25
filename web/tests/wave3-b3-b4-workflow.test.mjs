import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { ConditionalWorkflowBanner } from "../src/interview/chat/ConditionalWorkflowBanner.tsx";
import { mockInterviewProgress } from "../src/interview/chat/mockInterview.ts";
import { UserStudyQuoteCard } from "../src/interview/chat/UserStudyQuoteCard.tsx";

function renderEl(el) {
  let view;
  act(() => {
    view = create(el);
  });
  return view;
}

test("ConditionalWorkflowBanner renders clean Coach UI for standard users and Developer Lens for developers (B9)", () => {
  const freeTree = renderEl(h(ConditionalWorkflowBanner, { activeMode: "free" }));
  assert.equal(freeTree.toJSON(), null);

  let exited = 0;
  const mockRun = {
    id: "mock",
    revision: 4,
    current: 2,
    status: "running",
    steps: ["面试准备", "自我介绍", "技术问答", "系统设计", "行为问题", "复盘报告"],
    skipped: [0, 1],
    conditional_state: {
      mode: "mock_adaptive",
      step: 2,
      transition: "PROBE_DEEP_FOLLOWUP",
      badge_code: "GAP -> PROBE",
      signal_source: "llm_structured",
      title_zh: "第 3/6 阶段 · 技术问答 · 深入追问 (1/2)",
      title_en: "Stage 3/6 · Technical · Follow-Up (1/2)",
      reason_zh: "你的主干思路已收到，可以继续补充关键取舍与边界风险。",
      reason_en: "Good start — deepen this answer with key trade-offs and edge-case boundaries.",
      followup_count: 1,
      hints_given: 0,
      signals: {
        core_mechanism_depth: "adequate",
        tradeoff_awareness: "none",
        confidence: 0.91,
      },
    },
  };

  // 1. Standard user (`isDeveloper: false` / default): clean coaching banner, ZERO internal telemetry or codes!
  const stdMockTree = renderEl(
    h(ConditionalWorkflowBanner, {
      activeMode: "mock",
      workflowRun: mockRun,
      isDeveloper: false,
      onExitMode: () => {
        exited += 1;
      },
    }),
  );
  const stdMockJson = JSON.stringify(stdMockTree.toJSON());
  assert.match(stdMockJson, /模拟面试/);
  assert.match(stdMockJson, /深入追问 \(1\/2\)/);
  assert.doesNotMatch(stdMockJson, /EXPLICIT MODE|显式会话态|MOCK INTERVIEW|GAP -> PROBE|\(rev=4\)|CAP -> ADVANCE|CLARIFY -> HOLD|MODE=INTERVIEW|条件分支|确定性信号|dev-lens-badge|dev-lens-signals/);

  const exitBtn = stdMockTree.root.findByType("button");
  act(() => {
    exitBtn.props.onClick();
  });
  assert.equal(exited, 1);

  // Standard user in `interview` mode: no `MODE=INTERVIEW` or `EXPLICIT MODE`
  const stdInterviewTree = renderEl(
    h(ConditionalWorkflowBanner, {
      activeMode: "interview",
      isDeveloper: false,
    }),
  );
  const stdInterviewJson = JSON.stringify(stdInterviewTree.toJSON());
  assert.match(stdInterviewJson, /面试练习/);
  assert.doesNotMatch(stdInterviewJson, /MODE=INTERVIEW|EXPLICIT MODE|INTERVIEW DRILL|dev-lens-badge/);

  // Legacy pre-B9 internal strings are defensively scrubbed for standard users
  const legacyScrubTree = renderEl(
    h(ConditionalWorkflowBanner, {
      activeMode: "mock",
      isDeveloper: false,
      workflowRun: {
        ...mockRun,
        conditional_state: {
          mode: "mock_adaptive",
          step: 2,
          title_zh: "第 3/6 阶段 · 技术问答 (条件分支: 定向追问 1/2)",
          title_en: "Stage 3/6 · Technical (Branch: Targeted Probe 1/2)",
          reason_zh: "确定性信号检测到缺少权衡分析",
          reason_en: "Branch: missing tradeoffs",
        },
      },
    }),
  );
  const legacyScrubJson = JSON.stringify(legacyScrubTree.toJSON());
  assert.doesNotMatch(legacyScrubJson, /条件分支|确定性信号|Branch:/);

  // 2. Developer (`isDeveloper: true`): dark Developer Lens badge + expandable semantic signal inspector!
  const devMockTree = renderEl(
    h(ConditionalWorkflowBanner, {
      activeMode: "mock",
      workflowRun: mockRun,
      isDeveloper: true,
    }),
  );
  const devMockJson = JSON.stringify(devMockTree.toJSON());
  assert.match(devMockJson, /dev-lens-badge/);
  assert.match(devMockJson, /GAP -> PROBE \(rev=4\)/);
  assert.match(devMockJson, /dev-lens-signals/);
  assert.match(devMockJson, /llm_structured/);
  assert.match(devMockJson, /core_mechanism_depth/);

  // Stale liveConditional from step 2 is ignored when workflowRun advanced to step 3
  const staleDevTree = renderEl(
    h(ConditionalWorkflowBanner, {
      activeMode: "mock",
      isDeveloper: true,
      workflowRun: { ...mockRun, current: 3, conditional_state: undefined },
      liveConditional: mockRun.conditional_state,
    }),
  );
  assert.match(JSON.stringify(staleDevTree.toJSON()), /STAGE_4 -> INIT/);

  const staleStdTree = renderEl(
    h(ConditionalWorkflowBanner, {
      activeMode: "mock",
      isDeveloper: false,
      workflowRun: { ...mockRun, current: 3, conditional_state: undefined },
      liveConditional: mockRun.conditional_state,
    }),
  );
  const staleStdJson = JSON.stringify(staleStdTree.toJSON());
  assert.match(staleStdJson, /第 4\/6 阶段 · 系统设计/);
  assert.doesNotMatch(staleStdJson, /STAGE_4 -> INIT|\(rev=/);

  // Legacy `project` mode is retired and must never render a sticky exit banner
  const legacyProjTree = renderEl(
    h(ConditionalWorkflowBanner, { activeMode: /** @type {any} */ ("project"), isDeveloper: true }),
  );
  assert.equal(legacyProjTree.toJSON(), null);
});

test("UserStudyQuoteCard renders lesson/source/diagram quotes, toggles long excerpts, and jumps to section", () => {
  const empty = renderEl(
    h(UserStudyQuoteCard, { quote: { selected_excerpt: "   " }, english: false }),
  );
  assert.equal(empty.toJSON(), null);

  let jumped = null;
  const shortTree = renderEl(
    h(UserStudyQuoteCard, {
      quote: {
        note_id: 12,
        note_title: "05 · Bounded ReAct 执行循环",
        active_section_id: "sec-1",
        section_title: "一、痛点现场与全局架构",
        selected_excerpt: "1. 死循环预算事故（原地鬼打墙）：裸循环只设 max_steps=15。",
        action: "ask_excerpt",
      },
      english: false,
      onJump: (q) => {
        jumped = q;
      },
    }),
  );
  const shortJson = JSON.stringify(shortTree.toJSON());
  assert.match(shortJson, /引用精讲/);
  assert.match(shortJson, /一、痛点现场与全局架构/);
  assert.match(shortJson, /死循环预算事故/);
  assert.doesNotMatch(shortJson, /user-study-quote-toggle/);

  const jumpBtn = shortTree.root.findByProps({ "data-testid": "user-study-quote-jump" });
  act(() => {
    jumpBtn.props.onClick();
  });
  assert.equal(jumped?.note_id, 12);
  assert.equal(jumped?.active_section_id, "sec-1");

  const longExcerpt =
    "第一段：某次源码排查中，模型用错误行号调用读文件工具报错，或对同一关键词换个空格反复检索。\n" +
    "第二段：裸循环只设了 max_steps=15，结果模型在第 2 轮就陷入完全重复查询。\n" +
    "第三段：白白多空转 13 轮、消耗超过 60,000 Token、耗时 45 秒。\n" +
    "第四段：触顶直接抛 HTTP 500，前两轮好不容易查到的线索全丢。";
  const longTree = renderEl(
    h(UserStudyQuoteCard, {
      quote: {
        note_id: 12,
        selected_excerpt: longExcerpt,
        code_ref: { path: "server/app/ai/harness/loop/react.py", symbol: "run_bounded_react_loop", start_line: 42 },
        action: "explain_with_live_source",
      },
      english: false,
    }),
  );
  const longBefore = JSON.stringify(longTree.toJSON());
  assert.match(longBefore, /引用源码/);
  assert.match(longBefore, /react\.py · run_bounded_react_loop:42/);
  assert.match(longBefore, /is-clamped/);

  const toggleBtn = longTree.root.findByProps({ "data-testid": "user-study-quote-toggle" });
  assert.equal(toggleBtn.props["aria-expanded"], false);
  act(() => {
    toggleBtn.props.onClick();
  });
  assert.equal(toggleBtn.props["aria-expanded"], true);
  assert.doesNotMatch(JSON.stringify(longTree.toJSON()), /is-clamped/);
});

test("mockInterviewProgress tracks latest follow-up answer and feedback within the same stage", () => {
  const run = {
    id: "mock",
    revision: 3,
    current: 2,
    step_revision: 3,
    run_id: "r1",
    boundary_message_id: 0,
    status: "running",
    steps: ["准备", "自我介绍", "技术问答", "系统设计", "行为", "复盘"],
    skipped: [],
  };
  const scope = (purpose) => ({ run_id: "r1", step: 2, step_revision: 3, purpose });
  const msgs = [
    { id: 1, role: "assistant", request_id: "q1", content: "请设计分布式锁。", status: "completed", attempt: 1, workflow: scope("mock_question") },
    { id: 2, role: "user", request_id: "a1", content: "用 Redis SETNX。", status: "completed", attempt: 1, workflow: scope("mock_answer") },
    { id: 3, role: "assistant", request_id: "a1", content: "请补充主从切换与 fencing token。", status: "completed", attempt: 1, workflow: scope("mock_answer") },
    { id: 4, role: "user", request_id: "a2", content: "补充单调递增 fencing token。", status: "completed", attempt: 1, workflow: scope("mock_answer") },
    { id: 5, role: "assistant", request_id: "a2", content: "", status: "generating", attempt: 1, workflow: scope("mock_answer") },
  ];

  // While round-2 feedback is still generating, phase MUST be "feedback" (not stale round-1 "ready"!)
  const inFlight = mockInterviewProgress(run, msgs);
  assert.equal(inFlight.phase, "feedback");
  assert.equal(inFlight.answer?.id, 4);

  msgs[4] = { ...msgs[4], content: "机制与权衡完整，可推进。", status: "completed" };
  const done = mockInterviewProgress(run, msgs);
  assert.equal(done.phase, "ready");
  assert.equal(done.feedback?.id, 5);
});
