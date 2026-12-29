"""Comprehensive unit & integration tests for Option B Plan-as-a-Tool (`update_plan`)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.contracts.specs import CORE_TOOL_ORDER, RuntimeCapabilities
from app.ai.harness.loop.checkpointer import (
    apply_hitl_resolution_to_state,
    build_react_checkpoint_state,
    compute_checkpoint_sha256,
    verify_and_extract_resume_state,
)
from app.ai.harness.loop.plan_state import PlanTracker, format_unfinished_plan_recitation
from app.ai.harness.loop.process_timeline import ProcessTimelineCollector
from app.ai.harness.loop.react import BoundedReActBudget, run_bounded_react_loop
from app.ai.harness.loop.react_batch import can_parallelize_round
from app.ai.harness.tools import (
    AgentToolContext,
    AgentToolSpec,
    StrictToolArgs,
    ToolsetComposer,
    get_agent_tool_registry,
)
from app.ai.harness.tools.generic.plan_tool import UPDATE_PLAN_SPEC, UpdatePlanArgs, update_plan_tool
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem


class _ProbeArgs(StrictToolArgs):
    topic: str


async def _dummy_probe_handler(_session: Any, _ctx: AgentToolContext, args: _ProbeArgs) -> dict[str, Any]:
    return {"ok": True, "topic": args.topic, "detail": f"verified evidence for {args.topic} " + ("x" * 450)}


def _dummy_probe_spec() -> AgentToolSpec:
    return AgentToolSpec(
        name="dummy_probe",
        description="Read-only test probe",
        args_model=_ProbeArgs,
        side_effect_level="READ_ONLY",
        handler=_dummy_probe_handler,
    )


def test_update_plan_in_core_toolset_and_parallelizable() -> None:
    assert "update_plan" in CORE_TOOL_ORDER
    composer = ToolsetComposer()
    tools = composer.compose(RuntimeCapabilities(web_search_enabled=True, paired_devices=("mbp",), device_capabilities=frozenset({"docker"})))
    names = [t["function"]["name"] for t in tools]
    assert "update_plan" in names
    assert len(tools) <= 19
    reg = get_agent_tool_registry()
    assert "update_plan" in reg
    assert reg["update_plan"].side_effect_level == "READ_ONLY"
    assert can_parallelize_round(
        [
            ToolCallItem(id="c1", name="update_plan", arguments='{"steps":[{"title":"Step 1","status":"in_progress"}]}'),
            ToolCallItem(id="c2", name="query_resources", arguments='{"kind":"note"}'),
        ],
        reg,
    )


@pytest.mark.asyncio
async def test_update_plan_tool_normalizes_scrubs_secrets_and_counts() -> None:
    ctx = AgentToolContext(workspace_id=1, session_id=1, channel="web")
    args = UpdatePlanArgs.model_validate(
        {
            "explanation": "Check token sk-1234567890abcdefghijklmnop safely",
            "steps": [
                {"title": "Inspect loop architecture", "status": "completed"},
                {"title": "Verify KV-Cache stability", "status": "in_progress", "note": "reading masking.py"},
                {"title": "Run ablation", "status": "pending"},
            ],
        }
    )
    out = await update_plan_tool(None, ctx, args)  # type: ignore[arg-type]
    assert out["ok"] is True
    plan = out["_plan_update"]
    assert plan["status"] == "in_progress"
    assert plan["counts"] == {"total": 3, "completed": 1, "in_progress": 1, "pending": 1, "skipped": 0, "blocked": 0}
    assert [s["id"] for s in plan["steps"]] == ["s1", "s2", "s3"]
    assert "sk-1234567890" not in plan["explanation"]
    assert len(out["remaining_steps"]) == 2


@pytest.mark.asyncio
async def test_react_parallel_plan_plus_probe_zero_extra_round_and_latest_only_masking(db_session, test_workspace, monkeypatch) -> None:
    """Batching update_plan + read probe takes 0 extra rounds, and epoch masking folds old plans while keeping latest unmasked."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=1, channel="web")
    probe_spec = _dummy_probe_spec()
    reg = {"update_plan": UPDATE_PLAN_SPEC, "dummy_probe": probe_spec}
    monkeypatch.setattr("app.ai.harness.loop.react.get_agent_tool_registry", lambda **_kw: dict(reg))

    tools = [UPDATE_PLAN_SPEC.to_openai_schema(), probe_spec.to_openai_schema()]
    seen_prompt_msgs: list[list[dict[str, Any]]] = []

    plan_v1 = {
        "explanation": "Initial plan " + ("alpha " * 30),
        "steps": [
            {"id": "s1", "title": "Inspect subsystem A " + ("detail " * 8), "status": "in_progress"},
            {"id": "s2", "title": "Inspect subsystem B " + ("detail " * 8), "status": "pending"},
            {"id": "s3", "title": "Synthesize answer " + ("detail " * 8), "status": "pending"},
        ],
    }
    plan_v2 = {
        "explanation": "Updated after A & B " + ("beta " * 30),
        "steps": [
            {"id": "s1", "title": "Inspect subsystem A " + ("detail " * 8), "status": "completed"},
            {"id": "s2", "title": "Inspect subsystem B " + ("detail " * 8), "status": "completed"},
            {"id": "s3", "title": "Synthesize answer " + ("detail " * 8), "status": "in_progress"},
        ],
    }

    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(
            ToolCallItem(id="p1", name="update_plan", arguments=json.dumps(plan_v1)),
            ToolCallItem(id="r1", name="dummy_probe", arguments=json.dumps({"topic": "A"})),
        ),
        usage={"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130},
    )

    round_replies = [
        LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="r2", name="dummy_probe", arguments=json.dumps({"topic": "B"})),),
            usage={"prompt_tokens": 140, "completion_tokens": 20, "total_tokens": 160},
        ),
        LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(id="p2", name="update_plan", arguments=json.dumps(plan_v2)),
                ToolCallItem(id="r3", name="dummy_probe", arguments=json.dumps({"topic": "C"})),
            ),
            usage={"prompt_tokens": 180, "completion_tokens": 30, "total_tokens": 210},
        ),
        LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="r4", name="dummy_probe", arguments=json.dumps({"topic": "D"})),),
            usage={"prompt_tokens": 200, "completion_tokens": 20, "total_tokens": 220},
        ),
        LLMCallResult(
            ok=True,
            content="All subsystems verified cleanly.",
            finish_reason="stop",
            tool_calls=(),
            usage={"prompt_tokens": 210, "completion_tokens": 20, "total_tokens": 230},
        ),
    ]

    async def _llm_caller(msgs, _tools, _tc, _round_no):
        seen_prompt_msgs.append(json.loads(json.dumps(msgs)))
        return round_replies.pop(0)

    budget = BoundedReActBudget(observation_mask_watermark_chars=400, context_window_tokens=16_000)
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "audit A B C D"}],
        tools=tools,
        llm_caller=_llm_caller,
        session_factory=factory,
        ctx=ctx,
        budget=budget,
    )

    assert outcome.stop_reason == "completed"
    assert outcome.rounds_used == 4
    # 2 update_plan calls + 4 dummy_probe calls = 6 total, 4 real non-visual calls
    assert outcome.tool_calls_executed == 6
    assert outcome.non_visual_tool_calls_executed == 4
    assert outcome.active_plan is not None
    assert outcome.active_plan["counts"]["completed"] == 2

    # On final round (after r4), plan_v1 (p1) is old and MUST be masked, while plan_v2 (p2) MUST stay unmasked!
    final_prompt = seen_prompt_msgs[-1]
    by_call_id = {m.get("tool_call_id"): str(m.get("content") or "") for m in final_prompt if m.get("role") == "tool"}
    assert by_call_id["p1"].startswith("[observation_masked "), f"Old update_plan should be folded, got: {by_call_id['p1'][:120]}"
    assert not by_call_id["p2"].startswith("[observation_masked "), "Latest update_plan MUST stay unmasked for Attention Recitation"
    assert "Updated after A & B" in by_call_id["p2"]


@pytest.mark.asyncio
async def test_plan_only_loop_guard_allows_first_plan_round_blocks_second_consecutive(db_session, test_workspace, monkeypatch) -> None:
    """1st plan-only round is allowed; 2nd consecutive plan-only round with 0 real tools trips plan_only_loop_detected."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=1, channel="web")
    probe_spec = _dummy_probe_spec()
    reg = {"update_plan": UPDATE_PLAN_SPEC, "dummy_probe": probe_spec}
    monkeypatch.setattr("app.ai.harness.loop.react.get_agent_tool_registry", lambda **_kw: dict(reg))
    tools = [UPDATE_PLAN_SPEC.to_openai_schema(), probe_spec.to_openai_schema()]

    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(
            ToolCallItem(
                id="p1",
                name="update_plan",
                arguments=json.dumps({"steps": [{"title": "Step 1", "status": "in_progress"}, {"title": "Step 2", "status": "pending"}]}),
            ),
        ),
        usage={"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
    )

    seen_tool_choices: list[str | None] = []
    seen_last_user_msgs: list[str] = []
    replies = [
        # Round 2: another plan-only edit with NO real tool call -> must trip guard!
        LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(
                    id="p2",
                    name="update_plan",
                    arguments=json.dumps({"steps": [{"title": "Step 1 tweaked", "status": "in_progress"}, {"title": "Step 2", "status": "pending"}]}),
                ),
            ),
            usage={"prompt_tokens": 60, "completion_tokens": 20, "total_tokens": 80},
        ),
        # Final forced synthesis (tool_choice='none')
        LLMCallResult(
            ok=True,
            content="Synthesized with honest unfinished steps.",
            finish_reason="stop",
            tool_calls=(),
            usage={"prompt_tokens": 70, "completion_tokens": 20, "total_tokens": 90},
        ),
    ]

    async def _llm_caller(msgs, _tools, tc, _round_no):
        seen_tool_choices.append(tc)
        seen_last_user_msgs.append(str(msgs[-1].get("content") or ""))
        return replies.pop(0)

    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}],
        tools=tools,
        llm_caller=_llm_caller,
        session_factory=factory,
        ctx=ctx,
        budget=BoundedReActBudget(),
    )

    assert outcome.stop_reason == "plan_only_loop_detected"
    assert seen_tool_choices == ["auto", "none"]
    assert "[ACTIVE_PLAN 0/2 completed]" in seen_last_user_msgs[-1]
    assert "Step 1 tweaked" in seen_last_user_msgs[-1]


@pytest.mark.asyncio
async def test_checkpoint_roundtrip_preserves_active_plan_and_hitl_resume_recitation(db_session, test_workspace, monkeypatch) -> None:
    """Active plan survives SHA-256 durable checkpoint + HITL approval resume with unfinished-step recitation."""
    plan = {
        "status": "in_progress",
        "steps": [
            {"id": "s1", "title": "Read architecture doc", "status": "completed"},
            {"id": "s2", "title": "Apply target role patch", "status": "in_progress"},
            {"id": "s3", "title": "Generate review roadmap", "status": "pending"},
        ],
        "counts": {"total": 3, "completed": 1, "in_progress": 1, "pending": 1, "skipped": 0, "blocked": 0},
    }
    state = build_react_checkpoint_state(
        working_messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "help me plan"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "p1", "type": "function", "function": {"name": "update_plan", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "p1", "content": json.dumps({"ok": True, "plan": plan}, ensure_ascii=False)},
        ],
        rounds_used=1,
        tool_calls_executed=1,
        non_visual_tool_calls_executed=0,
        total_tokens=200,
        budget_tokens=200,
        base_prompt_tokens=100,
        seen_tool_signatures=set(),
        tool_name_counts={"update_plan": 1},
        active_plan=plan,
    )
    digest = compute_checkpoint_sha256(state)
    verified = verify_and_extract_resume_state({"checkpoint_id": "ckpt_plan_1", "state_json": state, "state_sha256": digest})
    assert verified["active_plan"] == plan

    resumed_state = apply_hitl_resolution_to_state(
        verified,
        invocation_id=42,
        tool_name="propose_settings_patch",
        decision="APPROVED",
        result_payload={"ok": True},
    )
    last_msg = resumed_state["messages_history"][-1]["content"]
    assert "[HITL_RESOLUTION]" in last_msg
    assert "[ACTIVE_PLAN 1/3 completed]" in last_msg
    assert "Generate review roadmap" in last_msg

    # PlanTracker.from_resume restores latest_plan_msg_index & active_plan
    tracker = PlanTracker.from_resume(resumed_state["active_plan"], resumed_state["messages_history"])
    assert tracker.active_plan == plan
    assert tracker.latest_plan_msg_index == 3
    assert format_unfinished_plan_recitation({"steps": [{"title": "Done", "status": "completed"}]}) == ""


def test_process_timeline_emits_single_in_place_plan_part() -> None:
    events: list[dict[str, Any]] = []
    tl = ProcessTimelineCollector(on_event=events.append)

    p1 = tl.upsert_plan(
        1,
        {
            "explanation": "Break down 3 checks",
            "steps": [
                {"id": "s1", "title": "Check A", "status": "in_progress"},
                {"id": "s2", "title": "Check B", "status": "pending"},
            ],
        },
    )
    assert p1 is not None and p1["id"] == "plan:active" and p1["kind"] == "plan"
    assert events[-1]["type"] == "part_start"

    p2 = tl.upsert_plan(
        2,
        {
            "steps": [
                {"id": "s1", "title": "Check A", "status": "completed"},
                {"id": "s2", "title": "Check B", "status": "completed"},
            ],
        },
    )
    assert p2 is not None and p2["status"] == "completed"
    assert events[-1]["type"] == "part_update"
    assert events[-1]["part_id"] == "plan:active"

    # Only ONE plan item exists in parts_snapshot and parts_for_storage; legacy snapshot() omits plan
    live_plans = [p for p in tl.parts_snapshot() if p.get("kind") == "plan"]
    stored_plans = [p for p in tl.parts_for_storage(final_content="Done.") if p.get("kind") == "plan"]
    legacy_plans = [p for p in tl.snapshot() if p.get("kind") == "plan"]
    assert len(live_plans) == 1 and live_plans[0]["counts"]["completed"] == 2
    assert len(stored_plans) == 1 and stored_plans[0]["status"] == "completed"
    assert legacy_plans == []
    assert tl.summary_meta()["has_plan"] is True


@pytest.mark.asyncio
async def test_update_plan_review_regressions_empty_title_and_resume_error_pin() -> None:
    """P1-2 & P1-3 regressions: empty post-scrub titles fail closed without wiping plan; resume ignores failed plan msgs."""
    from types import SimpleNamespace

    # P1-2: Empty normalized steps returns ok=False and PlanTracker refuses to overwrite valid active_plan
    ctx = AgentToolContext(workspace_id=1, session_id=1, channel="web")
    args_empty = UpdatePlanArgs.model_construct(steps=[SimpleNamespace(model_dump=lambda mode="json": {"title": "   ", "status": "pending"})], explanation=None)
    err_out = await update_plan_tool(None, ctx, args_empty)  # type: ignore[arg-type]
    assert err_out["ok"] is False and err_out["status"] == "error"

    tracker = PlanTracker(active_plan={"status": "in_progress", "steps": [{"id": "s1", "title": "Keep me", "status": "in_progress"}]})
    changed = tracker.record_step(SimpleNamespace(tool_name="update_plan", status="ok", error_code=None, plan_update={"status": "pending", "steps": []}), msg_index=9)
    assert changed is False
    assert tracker.active_plan["steps"][0]["title"] == "Keep me"

    # P1-3: Resume skips failed / duplicate_skipped update_plan messages and pins the last valid plan message index
    valid_plan = {"status": "in_progress", "steps": [{"id": "s1", "title": "Real step", "status": "in_progress"}]}
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "p1", "type": "function", "function": {"name": "update_plan", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "p1", "content": json.dumps({"ok": True, "plan": valid_plan})},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "p2", "type": "function", "function": {"name": "update_plan", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "p2", "content": json.dumps({"ok": False, "status": "error", "error_code": "invalid_tool_arguments"})},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "p3", "type": "function", "function": {"name": "update_plan", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "p3", "content": json.dumps({"ok": True, "status": "duplicate_skipped", "tool": "update_plan"})},
    ]
    resumed = PlanTracker.from_resume(None, msgs)
    assert resumed.latest_plan_msg_index == 3
    assert resumed.active_plan == valid_plan


@pytest.mark.asyncio
async def test_cli_local_react_loop_update_plan_parallel_and_loop_guard(tmp_path: Path) -> None:
    from interviewbuddy_cli.local_agent_llm import LocalLlmResponse, LocalLlmToolCall
    from interviewbuddy_cli.local_agent_loop import run_local_react_loop
    from interviewbuddy_cli.local_agent_tools import LocalAgentContext

    events: list[dict[str, Any]] = []

    async def _progress(ev: dict[str, Any]) -> None:
        events.append(ev)

    ctx = LocalAgentContext(ib_home=tmp_path / "ib", mode="local_cli", progress_callback=_progress)
    calls = 0

    async def _caller(messages, _tools):
        nonlocal calls
        calls += 1
        if calls == 1:
            return LocalLlmResponse(
                ok=True,
                tokens_used=50,
                tool_calls=(
                    LocalLlmToolCall(
                        id="c1",
                        name="update_plan",
                        arguments={
                            "steps": [
                                {"title": "Inspect runtime", "status": "in_progress"},
                                {"title": "Summarize findings", "status": "pending"},
                            ]
                        },
                    ),
                    LocalLlmToolCall(id="c2", name="inspect_daemon_runtime", arguments={"include_processes": False}),
                ),
            )
        if calls == 2:
            return LocalLlmResponse(
                ok=True,
                tokens_used=60,
                tool_calls=(
                    LocalLlmToolCall(
                        id="c3",
                        name="update_plan",
                        arguments={
                            "steps": [
                                {"title": "Inspect runtime", "status": "completed"},
                                {"title": "Summarize findings", "status": "completed"},
                            ]
                        },
                    ),
                ),
            )
        return LocalLlmResponse(ok=True, content="All diagnostics complete.", tokens_used=40)

    res = await run_local_react_loop(
        ctx,
        system_prompt="sys",
        user_prompt="diagnose",
        tool_names=("update_plan", "inspect_daemon_runtime"),
        llm_caller=_caller,
    )
    assert res["ok"] is True
    assert res["active_plan"]["status"] == "completed"
    assert res["active_plan"]["counts"]["completed"] == 2
    assert any(ev.get("stage") == "plan" for ev in events)

    # Guard: two consecutive plan-only rounds with 0 real tools stop cleanly via plan_only_loop_detected
    loop_calls = 0

    async def _plan_loop_caller(_msgs, tools):
        nonlocal loop_calls
        loop_calls += 1
        if not tools:
            return LocalLlmResponse(ok=True, content="Finalized after guard.", tokens_used=20)
        return LocalLlmResponse(
            ok=True,
            tokens_used=30,
            tool_calls=(
                LocalLlmToolCall(
                    id=f"lp{loop_calls}",
                    name="update_plan",
                    arguments={"steps": [{"title": f"Edit {loop_calls}", "status": "in_progress"}]},
                ),
            ),
        )

    res_guard = await run_local_react_loop(
        ctx,
        system_prompt="sys",
        user_prompt="stuck",
        tool_names=("update_plan", "inspect_daemon_runtime"),
        llm_caller=_plan_loop_caller,
    )
    assert res_guard["fuse_reason"] == "plan_only_loop_detected"
    assert res_guard["answer"] == "Finalized after guard."
