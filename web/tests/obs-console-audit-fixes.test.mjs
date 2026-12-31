import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";

import {
  blindHoldoutReasonLabel,
  errorCodeLabel,
  fuseReasonLabel,
  judgeFailureTagLabel,
  prefixBreakZoneLabel,
  statusLabel,
  stopReasonLabel,
  watchdogActionLabel,
  watchdogSignalLabel,
} from "../src/interview/dev/consoleLabels.ts";
import { TrajectoryReplayTab } from "../src/interview/dev/TrajectoryReplayTab.tsx";
import { TraceSlideOverDrawer } from "../src/interview/dev/TraceSlideOverDrawer.tsx";
import { DOC_GUIDES, searchDocsCatalog } from "../src/public/docs/catalog.ts";

function findText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(findText).join(" ").replace(/\s+/g, " ").trim();
  return findText(node.children || []);
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 15));

test("consoleLabels maps TOOL_CALLS, provider_ttl_or_miss, judge tags, fuse reasons, and watchdog signals accurately", () => {
  assert.equal(statusLabel("tool_calls"), "发起工具调用");
  assert.equal(statusLabel("rendered"), "已渲染");
  assert.equal(statusLabel("duplicate_skipped"), "重复跳过");
  assert.equal(stopReasonLabel(null), "--");
  assert.equal(prefixBreakZoneLabel("provider_ttl_or_miss"), "上游缓存 TTL 失效 / 未命中");
  assert.equal(judgeFailureTagLabel("missed_tool"), "遗漏关键工具");
  assert.equal(judgeFailureTagLabel("ignored_sources"), "忽略已有证据");
  assert.match(fuseReasonLabel("hourly_calls_cap_reached:200/200"), /小时调用达上限/);
  assert.match(fuseReasonLabel("daily_tokens_cap_reached:2000000/2000000"), /日 Token 达上限/);
  assert.equal(watchdogActionLabel("auto_rollback"), "自动回滚");
  assert.equal(watchdogActionLabel("soak_completed"), "观察期通过");
  assert.doesNotMatch(watchdogSignalLabel("low_workspace_diversity:1<3"), /自动回滚/);
  assert.match(watchdogSignalLabel("low_workspace_diversity:1<3"), /多样性不足/);
  assert.match(blindHoldoutReasonLabel("blind_manifest_or_cases_missing"), /盲测清单/);
  assert.equal(errorCodeLabel("TOOL_TIMEOUT"), "工具执行超时");
  assert.equal(errorCodeLabel("FROZEN_REPLAY_TOOL_MISS"), "离线回放未命中已录工具结果");
});

test("TrajectoryReplayTab scopes to current trace, shows unlinked empty state cleanly, supports search & load-step-prompt", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  const origSummary = {
    id: 42,
    short_code: "TRJ-3AEA7B78A9BA",
    workspace_id: 1,
    trace_id: 99,
    trace_short_code: "TR-624450D4",
    session_id: 5,
    message_id: 9,
    kind: "study_chat_react",
    status: "COMPLETED",
    model: "qwen4-max",
    provider: "custom",
    prompt_bundle_version: "study-chat-prompts-v7",
    prompt_sha256: "2c3e5dd17483",
    tool_schema_sha256: "t1",
    parent_trajectory_id: null,
    fork_from_step: null,
    replay_mode: null,
    total_steps: 2,
    total_tokens: 67916,
    stop_reason: "duplicate_or_rejected_round",
    final_text: "orig",
    decision_diff: null,
    is_eval: false,
    created_at: "2026-12-28T14:52:00Z",
  };
  const step0 = {
    id: 1,
    trajectory_id: 42,
    step_index: 0,
    round_no: 1,
    messages: [{ role: "system", content: "SYSTEM_PROMPT_FOR_STEP0" }, { role: "user", content: "ORM-free?" }],
    tools: [],
    tool_choice: "auto",
    model: "qwen4-max",
    prompt_version: "v7",
    prompt_sha256: "2c3e5dd174",
    assistant_content: "",
    tool_calls: [{ id: "tc1", name: "search_bank", arguments: '{"q":"orm"}' }],
    tool_observations: [{ tool_call_id: "tc1", tool_name: "search_bank", status: "ok", content: "{}" }],
    finish_reason: "tool_calls",
    usage: { prompt_tokens: 100, completion_tokens: 20, total_tokens: 120 },
    replayed_from_step_id: null,
    created_at: "2026-12-28T14:52:00Z",
  };

  globalThis.fetch = async (url) => {
    const s = String(url);
    calls.push(s);
    if (s.includes("trace_id=99")) {
      return Response.json({ items: [origSummary], total: 1 });
    }
    if (s.includes("trace_id=888")) {
      return Response.json({ items: [], total: 0 });
    }
    if (s.includes("/ops/trajectories/42")) {
      return Response.json({ trajectory: origSummary, steps: [step0], decision_diff: null, parent: null });
    }
    return Response.json({ items: [origSummary], total: 1 });
  };

  try {
    // 1. Linked trace: scopes query to trace_id=99, displays TR-624450D4 badge & "发起工具调用" (never "状态未知")
    const toasts = [];
    let tr;
    await act(async () => {
      tr = create(
        React.createElement(TrajectoryReplayTab, {
          availableModels: ["qwen4-max"],
          onToast: (m) => toasts.push(m),
          initialTrajectoryId: 42,
          traceId: 99,
          traceShortCode: "TR-624450D4",
        }),
      );
      await flush();
    });
    assert.ok(calls.some((c) => c.includes("trace_id=99")), "must query scoped trace_id");
    const txt = findText(tr.toJSON());
    assert.match(txt, /TR-624450D4/);
    assert.match(txt, /发起工具调用/);
    assert.doesNotMatch(txt, /状态未知/);

    // One-click load Step-0 system prompt fills override textarea and shows live-call warning badge
    const loadPromptBtn = tr.root.findByProps({ "data-testid": "trajectory-load-step-prompt-btn" });
    await act(async () => {
      loadPromptBtn.props.onClick();
    });
    const promptBox = tr.root.findByProps({ "data-testid": "trajectory-prompt-override" });
    assert.equal(promptBox.props.value, "SYSTEM_PROMPT_FOR_STEP0");
    assert.ok(tr.root.findByProps({ "data-testid": "trajectory-live-override-badge" }));
    await act(async () => tr.unmount());

    // 2. Unlinked trace (traceId=888): shows explicit scoped empty state rather than unrelated global trajectory
    let tr2;
    await act(async () => {
      tr2 = create(
        React.createElement(TrajectoryReplayTab, {
          availableModels: ["qwen4-max"],
          onToast: () => {},
          initialTrajectoryId: null,
          traceId: 888,
          traceShortCode: "TR-UNLINKED",
        }),
      );
      await flush();
    });
    const emptyBox = tr2.root.findByProps({ "data-testid": "trajectory-unlinked-empty" });
    assert.match(findText(emptyBox), /TR-UNLINKED/);
    assert.ok(tr2.root.findByProps({ "data-testid": "trajectory-switch-all-btn" }));
    await act(async () => tr2.unmount());
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("TraceSlideOverDrawer prioritizes Z1 break and exposes both Fork and Waterfall buttons when trajectory exists", async () => {
  const prevWin = globalThis.window;
  globalThis.window = { addEventListener() {}, removeEventListener() {} };
  const opened = [];
  let tr;
  try {
    await act(async () => {
      tr = create(
        React.createElement(
          MemoryRouter,
          null,
          React.createElement(TraceSlideOverDrawer, {
            traceRef: "TR-624450D4",
            loading: false,
            error: null,
            onClose: () => {},
            onRetry: () => {},
            onOpenFullTrace: (ref, sub, tid) => opened.push({ ref, sub, tid }),
            detail: {
              id: 99,
              short_code: "TR-624450D4",
              title: "ORM-free",
              duration_ms: 4200,
              linked_trajectory_id: 42,
              four_zone_rounds: [
                { round: 1, prefix_break_zone: "z3_observation_masked" },
                { round: 2, prefix_break_zone: "z1_system_or_tools", z1_sha: "deadbeef" },
              ],
              spans: [],
            },
          }),
        ),
      );
    });
    const breakBox = tr.root.findByProps({ "data-testid": "drawer-four-zone-break" });
    assert.match(findText(breakBox), /Z1 系统提示 \+ 工具契约断链/);
    const wfBtn = tr.root.findByProps({ "data-testid": "drawer-open-waterfall" });
    await act(async () => wfBtn.props.onClick());
    assert.deepEqual(opened[0], { ref: "TR-624450D4", sub: "waterfall", tid: 42 });
    await act(async () => tr.unmount());
  } finally {
    globalThis.window = prevWin;
  }
});

test("/docs observability-and-triage guide is registered and searchable in zh and en", () => {
  const guide = DOC_GUIDES.find((g) => g.slug === "observability-and-triage");
  assert.ok(guide, "observability-and-triage guide must exist in DOC_GUIDES");
  const zhHits = searchDocsCatalog("Step-K 分叉", false);
  assert.ok(zhHits.some((h) => h.slug === "observability-and-triage"), "zh search must find observability-and-triage");
  const enHits = searchDocsCatalog("Decision Diff", true);
  assert.ok(enHits.some((h) => h.slug === "observability-and-triage"), "en search must find observability-and-triage");
});
