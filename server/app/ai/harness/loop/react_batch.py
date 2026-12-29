"""Two-wave safe parallel dispatcher for read-only ReAct tool batches.

Preserves every `BoundedReActBudget`, repeat-cap, duplicate-signature, and per-scope
`SOURCE_DISCLOSURE_NOT_AUTHORIZED` short-circuit invariant while running independent
read-only tools concurrently via `asyncio.gather` and preserving wire-order determinism.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from typing import Any

from app.ai.harness.loop.budget_guard import (
    CancelCheck,
    check_before_action,
    check_non_visual_dispatch_gates,
    execute_guarded_tool_call,
    record_signature_outcome,
    source_read_scope,
)
from app.ai.harness.loop.plan_state import PLAN_TOOL_NAME, PlanTracker
from app.ai.harness.loop.process_timeline import use_timeline_batch_id, use_timeline_parent_tool
from app.ai.harness.loop.react_helpers import (
    BoundedReActBudget,
    ReActStepRecord,
    _canonical_tool_signature,
)
from app.ai.harness.tools import AgentToolContext, AgentToolSpec

_EDGE_CODE_TOOLS = frozenset({
    "run_readonly_command",
    "code_list_tree",
    "code_read_skeletons",
    "code_read_slices",
    "code_search_text",
})


def _wave_scope(
    ctx: AgentToolContext,
    signature: tuple[str, str],
    auth_scope: tuple[int | None, str] | None,
) -> tuple[int | None, str] | None:
    """Group edge-device code/command calls sharing one repo selector into ordered waves even on cold start."""
    if auth_scope is not None:
        return auth_scope
    name, arguments = signature
    if name not in _EDGE_CODE_TOOLS or ctx.has_ephemeral_code_upload or len(ctx.online_devices or ()) > 1:
        return None
    try:
        values = json.loads(arguments)
    except (ValueError, RecursionError):
        return None
    if not isinstance(values, dict):
        return None
    repo = values.get("repo")
    if repo is not None and not isinstance(repo, str):
        return None
    return ctx.project_id, (repo or "").strip()


def _parse_workflow_call(tc: Any) -> tuple[str, str] | None:
    if getattr(tc, "name", "") != "run_workflow":
        return None
    raw_args = getattr(tc, "arguments", None)
    if isinstance(raw_args, Mapping):
        parsed = raw_args
    elif isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except (ValueError, RecursionError):
            return None
    else:
        return None
    if not isinstance(parsed, Mapping):
        return None
    wf_name = str(parsed.get("workflow") or "").strip()
    action_name = str(parsed.get("action") or "").strip()
    if not wf_name or not action_name:
        return None
    return wf_name, action_name


def _is_parallel_safe_workflow_call(tc: Any) -> bool:
    """Return True when a `run_workflow` call targets a pure read-only T0 op with no undo/secret side effects."""
    parsed = _parse_workflow_call(tc)
    if parsed is None:
        return False
    wf_name, action_name = parsed
    from app.ai.harness.tools.generic.errors import resolve_harness_registry

    try:
        wf = resolve_harness_registry().workflows.get(wf_name)
    except RuntimeError:
        return False
    op = wf.actions.get(action_name) if wf is not None else None
    return bool(op is not None and op.readonly and op.risk == "T0" and op.undo is None and not op.secret)


def _is_subagent_fanout_call(tc: Any) -> bool:
    if getattr(tc, "name", "") == "deep_dive_project_source":
        return True
    return _parse_workflow_call(tc) == ("project_deep_dive", "start")


def can_parallelize_round(
    tool_calls: Sequence[Any],
    registry: Mapping[str, AgentToolSpec],
    *,
    wall_deadline: float | None = None,
) -> bool:
    """Return True when a multi-call round consists purely of safe parallel READ_ONLY tools or T0 read-only workflow ops."""
    if len(tool_calls) < 2:
        return False
    if wall_deadline is not None and (float(wall_deadline) - time.monotonic()) < 2.0:
        return False
    for tc in tool_calls:
        name = getattr(tc, "name", "")
        if not name or name.startswith("render_") or name == "ui_navigate":
            return False
        spec = registry.get(name)
        if spec is None:
            return False
        if spec.side_effect_level != "READ_ONLY" and not _is_parallel_safe_workflow_call(tc):
            return False
    return True


async def execute_parallel_readonly_round(
    *,
    tool_calls: Sequence[Any],
    effective_tool_executor: Callable[..., Awaitable[tuple[dict[str, Any], ReActStepRecord, dict[str, Any] | None]]],
    session_factory: Any,
    ctx: AgentToolContext,
    rounds_used: int,
    registry: Mapping[str, AgentToolSpec],
    budget: BoundedReActBudget,
    wall_deadline: float | None,
    cancel_check: CancelCheck | None,
    seen_tool_signatures: set[tuple[str, str]],
    failed_tool_signatures: dict[tuple[str, str], str] | None = None,
    retried_transient_sigs: set[tuple[str, str]] | None = None,
    non_visual_tool_calls_executed: int,
    tool_name_counts: dict[str, int],
    readonly_violation_seen: bool,
    denied_sources: set[tuple[int | None, str]],
    total_tokens: int,
    on_tool_start: Callable[[int, str, str, Any], None] | None,
    on_step: Callable[[ReActStepRecord], None] | None,
) -> dict[str, Any]:
    """Run all READ_ONLY tool calls in up to 2 safe parallel waves, returning ordered outcomes."""
    from app.ai.harness.subagents import (
        TreeBudget,
        get_active_tree_budget,
        use_subagent_session_factory,
        use_tree_budget,
    )

    # First pass: apply static gates in wire order and split into Wave 1 (unique scopes + scopeless)
    # and Wave 2 (subsequent calls sharing a scope already probed in Wave 1).
    n = len(tool_calls)
    slots: list[dict[str, Any] | None] = [None] * n
    wave1: list[tuple[int, Any, tuple[int | None, str] | None]] = []
    wave2: list[tuple[int, Any, tuple[int | None, str] | None, tuple[str, str]]] = []
    seen_scopes_wave1: set[tuple[int | None, str]] = set()
    budget_hit_mid_round = False
    round_repeat_cap_hit = False
    round_new_info_count = 0
    tool_calls_delta = 0
    non_visual_delta = 0
    abort_reason: str | None = None
    stop_reason: str | None = None

    gate_stop, rem_wall = await check_before_action(wall_deadline=wall_deadline, cancel_check=cancel_check)
    if gate_stop is not None:
        return {
            "slots": slots,
            "abort_reason": gate_stop,
            "stop_reason": gate_stop,
            "budget_hit_mid_round": False,
            "round_repeat_cap_hit": False,
            "round_new_info_count": 0,
            "tool_calls_delta": 0,
            "non_visual_delta": 0,
            "tokens_delta": 0,
            "readonly_violation_seen": readonly_violation_seen,
        }

    for idx, tc in enumerate(tool_calls):
        tc_sig = _canonical_tool_signature(tc.name, tc.arguments)
        scope = source_read_scope(ctx, tc_sig)
        tmp_wire: list[dict[str, Any]] = []
        tmp_steps: list[ReActStepRecord] = []
        tmp_obs: list[dict[str, Any]] = []
        gate_hit = check_non_visual_dispatch_gates(
            source_denied=scope is not None and scope in denied_sources,
            ctx=ctx, tc_id=tc.id, tc_name=tc.name, tc_arguments=tc.arguments, tc_sig=tc_sig,
            seen_tool_signatures=seen_tool_signatures,
            failed_tool_signatures=failed_tool_signatures,
            non_visual_tool_calls_executed=non_visual_tool_calls_executed + non_visual_delta,
            tool_name_counts=tool_name_counts,
            readonly_violation_seen=readonly_violation_seen,
            batch_size=n, budget=budget, registry=registry,
            tool_wire_msgs=tmp_wire, steps=tmp_steps, step_observations=tmp_obs,
            round_no=rounds_used, on_step=on_step,
        )
        if gate_hit is not None:
            if gate_hit == "budget":
                budget_hit_mid_round = True
                stop_reason = "tool_budget_exhausted"
            elif gate_hit == "repeat_cap":
                round_repeat_cap_hit = True
            elif gate_hit == "readonly":
                readonly_violation_seen = True
            slots[idx] = {
                "kind": "gated",
                "wire_msg": tmp_wire[0],
                "step_rec": tmp_steps[0],
                "obs": tmp_obs[0],
                "prop_blk": None,
                "scope": scope,
            }
            continue
        tool_calls_delta += 1
        if tc.name != PLAN_TOOL_NAME:
            non_visual_delta += 1
            round_new_info_count += 1
        tool_name_counts[tc.name] = tool_name_counts.get(tc.name, 0) + 1
        seen_tool_signatures.add(tc_sig)
        w_scope = _wave_scope(ctx, tc_sig, scope)
        if w_scope is not None and w_scope in seen_scopes_wave1:
            wave2.append((idx, tc, scope, tc_sig))
        else:
            if w_scope is not None:
                seen_scopes_wave1.add(w_scope)
            wave1.append((idx, tc, scope))

    existing_tb = get_active_tree_budget()
    if existing_tb is None:
        active_tb = TreeBudget(
            max_tokens=budget.max_total_tokens,
            used_tokens=total_tokens,
            max_rounds=budget.max_rounds,
            used_rounds=rounds_used,
            max_tool_calls=budget.max_tool_calls,
            used_tool_calls=non_visual_tool_calls_executed + non_visual_delta,
            wall_deadline=wall_deadline,
            max_concurrent_children=max(1, int(getattr(budget, "max_concurrent_subagents", 3) or 3)),
        )
        tb_cm = use_tree_budget(active_tb)
        sf_cm = use_subagent_session_factory(session_factory)
    else:
        active_tb = existing_tb
        tb_cm = nullcontext(active_tb)
        sf_cm = nullcontext(session_factory)

    tokens_before = int(active_tb.used_tokens)
    calls_before = int(active_tb.used_tool_calls)

    async def _run_wave(wave: list[tuple[int, Any, tuple[int | None, str] | None]]) -> None:
        nonlocal abort_reason, stop_reason
        if not wave:
            return
        with use_timeline_batch_id(f"b:r{rounds_used}" if len(tool_calls) > 1 else None):
            if on_tool_start is not None:
                for _idx, tc, _scope in wave:
                    on_tool_start(rounds_used, tc.id, tc.name, tc.arguments)

        async def _exec_one(idx: int, tc: Any, scope: tuple[int | None, str] | None):
            with use_timeline_parent_tool(f"tool:{tc.id}" if tc.id else None):
                wire_msg, step_rec, prop_blk, wall_expired = await execute_guarded_tool_call(
                    effective_tool_executor,
                    session_factory,
                    ctx,
                    tc_id=tc.id,
                    tc_name=tc.name,
                    tc_arguments=tc.arguments,
                    round_no=rounds_used,
                    registry=registry,
                    budget=budget,
                    rem_wall=rem_wall,
                    wall_deadline=wall_deadline,
                )
            if on_step is not None:
                on_step(step_rec)
            return idx, tc, scope, wire_msg, step_rec, prop_blk, wall_expired

        results = await asyncio.gather(*(_exec_one(i, tc, sc) for i, tc, sc in wave))
        for idx, tc, scope, wire_msg, step_rec, prop_blk, wall_expired in results:
            if failed_tool_signatures is not None and retried_transient_sigs is not None:
                record_signature_outcome(
                    _canonical_tool_signature(tc.name, tc.arguments),
                    step_rec,
                    seen_tool_signatures=seen_tool_signatures,
                    failed_tool_signatures=failed_tool_signatures,
                    retried_transient_sigs=retried_transient_sigs,
                )
            if scope is not None and step_rec.error_code == "SOURCE_DISCLOSURE_NOT_AUTHORIZED":
                denied_sources.add(scope)
            if wall_expired:
                abort_reason = "wall_time_exhausted"
                stop_reason = "wall_time_exhausted"
            slots[idx] = {
                "kind": "executed",
                "tc": tc,
                "wire_msg": wire_msg,
                "step_rec": step_rec,
                "prop_blk": prop_blk,
                "scope": scope,
            }

    def _undo_wave2_reservation(tc_name: str, tc_sig: tuple[str, str]) -> None:
        nonlocal tool_calls_delta, non_visual_delta, round_new_info_count
        tool_calls_delta = max(0, tool_calls_delta - 1)
        if tc_name != PLAN_TOOL_NAME:
            non_visual_delta = max(0, non_visual_delta - 1)
            round_new_info_count = max(0, round_new_info_count - 1)
        cur_cnt = tool_name_counts.get(tc_name, 0)
        if cur_cnt > 1:
            tool_name_counts[tc_name] = cur_cnt - 1
        else:
            tool_name_counts.pop(tc_name, None)
        seen_tool_signatures.discard(tc_sig)

    with tb_cm, sf_cm:
        subagent_fanout = sum(1 for _, tc, _ in wave1 if _is_subagent_fanout_call(tc))
        prev_fanout = active_tb.pending_fanout_count
        if subagent_fanout > 1:
            active_tb.pending_fanout_count = subagent_fanout
        try:
            await _run_wave(wave1)
        finally:
            active_tb.pending_fanout_count = prev_fanout

        if wave2:
            if abort_reason is None:
                gate_stop, rem_wall = await check_before_action(
                    wall_deadline=wall_deadline,
                    cancel_check=cancel_check,
                )
                if gate_stop is not None:
                    abort_reason = gate_stop
                    stop_reason = gate_stop

            runnable_wave2: list[tuple[int, Any, tuple[int | None, str] | None]] = []
            for idx, tc, scope, tc_sig in wave2:
                if abort_reason is not None or (scope is not None and scope in denied_sources):
                    _undo_wave2_reservation(tc.name, tc_sig)
                    if abort_reason is None and scope is not None and scope in denied_sources:
                        tmp_wire: list[dict[str, Any]] = []
                        tmp_steps: list[ReActStepRecord] = []
                        tmp_obs: list[dict[str, Any]] = []
                        check_non_visual_dispatch_gates(
                            source_denied=True,
                            ctx=ctx, tc_id=tc.id, tc_name=tc.name, tc_arguments=tc.arguments, tc_sig=tc_sig,
                            seen_tool_signatures=set(),
                            non_visual_tool_calls_executed=non_visual_tool_calls_executed,
                            tool_name_counts={},
                            readonly_violation_seen=False,
                            batch_size=n, budget=budget, registry=registry,
                            tool_wire_msgs=tmp_wire, steps=tmp_steps, step_observations=tmp_obs,
                            round_no=rounds_used, on_step=on_step,
                        )
                        slots[idx] = {
                            "kind": "gated",
                            "wire_msg": tmp_wire[0],
                            "step_rec": tmp_steps[0],
                            "obs": tmp_obs[0],
                            "prop_blk": None,
                            "scope": scope,
                        }
                    continue
                runnable_wave2.append((idx, tc, scope))
            if abort_reason is None and runnable_wave2:
                await _run_wave(runnable_wave2)

    return {
        "slots": slots,
        "abort_reason": abort_reason,
        "stop_reason": stop_reason,
        "budget_hit_mid_round": budget_hit_mid_round,
        "round_repeat_cap_hit": round_repeat_cap_hit,
        "round_new_info_count": round_new_info_count,
        "tool_calls_delta": tool_calls_delta,
        "non_visual_delta": non_visual_delta + max(0, int(active_tb.used_tool_calls) - calls_before),
        "tokens_delta": max(0, int(active_tb.used_tokens) - tokens_before),
        "readonly_violation_seen": readonly_violation_seen,
    }


def fold_parallel_round_results(
    *,
    tool_calls: Sequence[Any],
    p_res: Mapping[str, Any],
    rounds_used: int,
    ctx: AgentToolContext,
    masker: Any,
    working_messages: Sequence[Any],
    read_chars_left: int,
    tool_wire_msgs: list[dict[str, Any]],
    steps: list[ReActStepRecord],
    step_observations: list[dict[str, Any]],
    recent_reads: set[int],
    proposal_blocks: list[dict[str, Any]],
    memory_events: list[dict[str, Any]],
    config_cards: list[dict[str, Any]],
    client_effects: list[dict[str, Any]],
    visual_blocks: list[dict[str, Any]],
    on_step: Callable[[ReActStepRecord], None] | None,
    evidence_sources: list[dict[str, Any]] | None = None,
    plan_tracker: PlanTracker | None = None,
) -> tuple[AgentToolContext, int, bool, dict[str, Any] | None, bool]:
    """Fold ordered parallel execution slots back into loop accumulators."""
    from app.ai.harness.loop.budget_guard import append_unexecuted_gate_observation, sync_ctx_after_step
    from app.ai.harness.loop.trajectory import build_tool_observation_entry

    readonly_seen = bool(p_res["readonly_violation_seen"])
    imported_payload: dict[str, Any] | None = None
    round_plan_changed = False
    for idx, tc in enumerate(tool_calls):
        slot = p_res["slots"][idx]
        if slot is None:
            append_unexecuted_gate_observation(
                reason=p_res["abort_reason"] or "wall_time_exhausted",
                tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
                round_no=rounds_used, tc_id=tc.id, tc_name=tc.name, on_step=on_step,
            )
            continue
        if slot["kind"] == "gated":
            tool_wire_msgs.append(slot["wire_msg"])
            steps.append(slot["step_rec"])
            step_observations.append(slot["obs"])
            continue
        wire_msg, step_rec, prop_blk = slot["wire_msg"], slot["step_rec"], slot["prop_blk"]
        content = wire_msg.get("content")
        msg_index = len(working_messages) + len(tool_wire_msgs)
        if plan_tracker is not None and plan_tracker.record_step(step_rec, msg_index=msg_index):
            round_plan_changed = True
        if (
            tc.name not in ("describe_capabilities", PLAN_TOOL_NAME)
            and step_rec.side_effect_level == "READ_ONLY" and step_rec.status == "ok"
            and not step_rec.error_code and isinstance(content, str)
            and masker.fold_threshold_chars < len(content) <= read_chars_left
        ):
            recent_reads.add(msg_index)
            read_chars_left -= len(content)
        tool_wire_msgs.append(wire_msg)
        steps.append(step_rec)
        step_observations.append(
            build_tool_observation_entry(
                tool_call_id=tc.id, tool_name=step_rec.tool_name, side_effect_level=step_rec.side_effect_level,
                status=step_rec.status, error_code=step_rec.error_code, truncated=step_rec.truncated,
                elapsed_ms=step_rec.elapsed_ms, content=content,
            )
        )
        if prop_blk is not None:
            proposal_blocks.append(prop_blk)
        if step_rec.memory_event is not None:
            memory_events.append(step_rec.memory_event)
        if step_rec.project_import is not None:
            imported_payload = step_rec.project_import
        ctx = sync_ctx_after_step(ctx, step_rec)
        for card in step_rec.config_cards:
            if card.get("reason_code") == "SOURCE_DISCLOSURE_NOT_AUTHORIZED" and card in config_cards:
                continue
            config_cards.append(card)
        if step_rec.client_effects:
            client_effects.extend(step_rec.client_effects)
        if step_rec.error_code in ("SESSION_READONLY", "SESSION_READONLY_LOCKED"):
            readonly_seen = True
        if step_rec.visual_blocks:
            visual_blocks.extend(step_rec.visual_blocks)
        if evidence_sources is not None and step_rec.evidence_sources:
            evidence_sources.extend(step_rec.evidence_sources)
    return ctx, read_chars_left, readonly_seen, imported_payload, round_plan_changed


__all__ = ["can_parallelize_round", "execute_parallel_readonly_round", "fold_parallel_round_results"]
