import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { ConditionalWorkflowBanner } from "../src/interview/chat/ConditionalWorkflowBanner.tsx";
import { mockInterviewProgress } from "../src/interview/chat/mockInterview.ts";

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

  // Project mode: standard vs developer
  const projState = {
    mode: "project_subagent",
    revision: 3,
    project_id: 9,
    transition: "TRACE_CALL_CHAIN",
    badge_code: "SPAN -> TRACE_CHAIN",
    signal_source: "deterministic_repo_evidence",
    title_zh: "项目深挖 · 执行链路梳理（已对照 2 处源码）",
    title_en: "Project Deep-Dive · Execution Path Walkthrough (2 spans)",
    reason_zh: "已定位核心入口片段，正在梳理完整执行链路。",
    reason_en: "Entry span located — tracing caller-to-callee boundaries.",
    signals: { code_span_count: 2, call_chain_requested: true },
  };
  const stdProjJson = JSON.stringify(
    renderEl(h(ConditionalWorkflowBanner, { activeMode: "project", projectState: projState, isDeveloper: false })).toJSON(),
  );
  assert.match(stdProjJson, /项目深挖/);
  assert.match(stdProjJson, /记录中含 2 条代码引用/);
  assert.doesNotMatch(stdProjJson, /已对照|已定位/);
  const manual = renderEl(h(ConditionalWorkflowBanner, {
    activeMode: "project", projectState: { ...projState, transition: "LOCATE_ENTRY_SYMBOLS",
      title_zh: "正在定位相关源码", signals: {code_span_count: 0, scope_gap_count: 1} },
  }));
  assert.match(JSON.stringify(manual.toJSON()), /没有可引用的源码片段/);
  assert.doesNotMatch(JSON.stringify(manual.toJSON()), /正在定位|已核对/);
  for (const signals of [undefined, {code_span_count: 0}, {code_span_count: "unknown"}]) {
    const empty = renderEl(h(ConditionalWorkflowBanner, {
      activeMode: "project", projectState: { ...projState, signals },
    }));
    assert.doesNotMatch(JSON.stringify(empty.toJSON()), /源码|正在|已定位/);
  }
  const failed = renderEl(h(ConditionalWorkflowBanner, {
    activeMode: "project", projectState: projState, isDeveloper: true, projectReplyFailed: true,
  }));
  assert.match(JSON.stringify(failed.toJSON()), /本轮回复未完成/);
  assert.doesNotMatch(JSON.stringify(failed.toJSON()), /已对照|已定位/);
  const diagnostics = failed.root.findByType("details");
  assert.equal(!!diagnostics.props.open, false);
  assert.doesNotMatch(diagnostics.findByType("summary").children.join(""), /TRACE_CHAIN|deterministic_repo_evidence/);
  assert.doesNotMatch(stdProjJson, /PROJECT SUBAGENT|SPAN -> TRACE_CHAIN|\(rev=3\)|dev-lens-badge/);

  const devProjJson = JSON.stringify(
    renderEl(h(ConditionalWorkflowBanner, { activeMode: "project", projectState: projState, isDeveloper: true })).toJSON(),
  );
  assert.match(devProjJson, /SPAN -> TRACE_CHAIN \(rev=3\)/);
  assert.match(devProjJson, /dev-lens-signals/);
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
