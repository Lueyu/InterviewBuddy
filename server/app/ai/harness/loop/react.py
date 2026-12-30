"""Outer-Fuse Bounded ReAct Loop with Error Self-Healing, Observation Masking & Durable Checkpoints."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.harness.context import masking as _masking
from app.ai.harness.loop import budget_guard as _bg
from app.ai.harness.loop import react_batch as _rb
from app.ai.harness.loop import react_helpers as _rh
from app.ai.harness.loop import visual_parts as _vp
from app.ai.harness.loop.checkpointer import (
    check_resume_budget_preconditions,
    emit_react_checkpoint,
    init_react_counters_from_resume,
)
from app.ai.harness.loop.plan_state import PLAN_TOOL_NAME, PlanTracker, build_budget_exhausted_guidance
from app.ai.harness.loop.process_timeline import use_timeline_parent_tool
from app.ai.harness.loop.trajectory import TrajectoryCapture, build_tool_observation_entry
from app.ai.harness.tools import AgentToolContext, get_agent_tool_registry, get_visual_tools_runtime
from app.ai.harness.tools.validation import extract_tool_target
from app.ai.llm.adapter.types import LLMCallResult
from app.ai.llm.stream import strip_dsml_markup

CancelCheck = _bg.CancelCheck
DEFAULT_REACT_BUDGET = _rh.DEFAULT_REACT_BUDGET
PER_TOOL_OUTPUT_BUDGET = _rh.PER_TOOL_OUTPUT_BUDGET
BoundedReActBudget = _rh.BoundedReActBudget
BoundedReActOutcome = _rh.BoundedReActOutcome
LLMCaller = _rh.LLMCaller
ReActStepRecord = _rh.ReActStepRecord
execute_single_agent_tool = _rh.execute_single_agent_tool


async def run_bounded_react_loop(
    *,
    initial_result: LLMCallResult | None,
    base_messages: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]] | None,
    llm_caller: LLMCaller,
    session_factory: async_sessionmaker[AsyncSession],
    ctx: AgentToolContext,
    sources: Sequence[dict[str, Any]] = (),
    allow_visual_tools: bool = True,
    include_proposal_tools: bool = True,
    budget: BoundedReActBudget = DEFAULT_REACT_BUDGET,
    wall_deadline: float | None = None,
    cancel_check: CancelCheck | None = None,
    on_step: Callable[[ReActStepRecord], None] | None = None,
    on_tool_start: Callable[[int, str, str, Any], None] | None = None,
    on_visual_block: Callable[[int, dict[str, Any], str], None] | None = None,
    trajectory_capture: TrajectoryCapture | None = None,
    step_index_offset: int = 0,
    tool_executor: Callable[..., Awaitable[tuple[dict[str, Any], ReActStepRecord, dict[str, Any] | None]]] | None = None,
    on_checkpoint: Callable[..., Awaitable[str | None]] | None = None,
    resume_state: Mapping[str, Any] | None = None,
) -> BoundedReActOutcome:
    """Drive up to `budget.max_rounds` of tool execution + ObservationMasking from `initial_result`."""
    from app.ai.harness.subagents import (
        TreeBudget,
        get_active_tree_budget,
        use_subagent_session_factory,
        use_tree_budget,
    )

    allowed_tool_names = _rh._extract_allowed_tool_names(tools) if tools is not None else None
    registry = get_agent_tool_registry(
        include_proposal_tools=include_proposal_tools,
        include_deep_dive_subagent=bool(allowed_tool_names and "deep_dive_project_source" in allowed_tool_names),
        include_project_import_tools=True,
        include_web_search_tools=True,
        include_config_tools=True,
    )
    if allowed_tool_names is not None:
        registry = {k: v for k, v in registry.items() if k in allowed_tool_names}
    runtime_max_visual_blocks, visual_validator = get_visual_tools_runtime()
    max_visual_blocks = min(runtime_max_visual_blocks, max(0, int(budget.max_visual_blocks_per_turn)))
    masker = _masking.build_react_observation_masker(budget)
    effective_tool_executor, initial_wall_budget, obs_masking_count = tool_executor or execute_single_agent_tool, _bg.remaining_wall_seconds(wall_deadline), 0
    sig_by_msg_index, masked_reread_counts = {}, {}

    if resume_state is not None:
        rs = init_react_counters_from_resume(resume_state)
        working_messages = [_masking.deep_copy_message(m) for m in (rs["working_messages"] or base_messages)]
        rounds_used, tool_calls_executed, non_visual_tool_calls_executed = rs["rounds_used"], rs["tool_calls_executed"], rs["non_visual_tool_calls_executed"]
        total_tokens, budget_tokens, base_prompt_tokens = rs["total_tokens"], rs["budget_tokens"], rs["base_prompt_tokens"]
        seen_tool_signatures, tool_name_counts = rs["seen_tool_signatures"], rs["tool_name_counts"]
        evidence_sources, visual_blocks, proposal_blocks, seen_visual_keys = rs["evidence_sources"], rs["visual_blocks"], rs["proposal_blocks"], rs["seen_visual_keys"]
        plan_tracker = PlanTracker.from_resume(rs.get("active_plan"), working_messages)
        sig_by_msg_index = _masking.rebuild_tool_signatures_by_index(working_messages, seen_tool_signatures=seen_tool_signatures, canonical_sig_fn=_rh._canonical_tool_signature)
        resume_stop: str | None = None
        if initial_result is None:
            pre_stop, rem_res = await _bg.check_before_action(wall_deadline=wall_deadline, cancel_check=cancel_check)
            resume_stop = pre_stop or check_resume_budget_preconditions(
                rem_wall=rem_res, min_remaining_wall_seconds=budget.min_remaining_wall_seconds,
                rounds_used=rounds_used, non_visual_tool_calls_executed=non_visual_tool_calls_executed,
                budget_tokens=budget_tokens, max_rounds=budget.max_rounds,
                max_tool_calls=budget.max_tool_calls, max_total_tokens=budget.max_total_tokens,
            )
            if resume_stop is not None:
                current_result = LLMCallResult(ok=False, error={"kind": resume_stop})
            else:
                resumed_masked, r_masked = _masking.apply_epoch_observation_masking(working_messages, masker=masker, keep_indices=plan_tracker.keep_indices(), sig_by_msg_index=sig_by_msg_index, seen_tool_signatures=seen_tool_signatures, reread_counts=masked_reread_counts)
                obs_masking_count += int(r_masked or 0)
                current_result = await llm_caller(resumed_masked, tools, "auto" if tools else None, rounds_used)
                r_raw, r_bud, _ = _rh._estimate_round_budget_tokens(current_result, resumed_masked, tools, base_prompt_tokens=base_prompt_tokens)
                total_tokens, budget_tokens = total_tokens + r_raw, budget_tokens + r_bud
        else:
            current_result = initial_result
    else:
        working_messages = [_masking.deep_copy_message(m) for m in base_messages]
        current_result = initial_result if initial_result is not None else LLMCallResult(ok=False, error={"kind": "missing_initial_result"})
        rounds_used = tool_calls_executed = non_visual_tool_calls_executed = 0
        total_tokens, budget_tokens, base_prompt_tokens = _rh._estimate_round_budget_tokens(current_result, working_messages, tools)
        seen_tool_signatures, tool_name_counts, evidence_sources, visual_blocks, proposal_blocks, seen_visual_keys = set(), {}, [], [], [], set()
        plan_tracker = PlanTracker()
        resume_stop = None
    current_step_index = int(step_index_offset)
    if trajectory_capture is not None and current_step_index not in trajectory_capture.steps_by_index:
        trajectory_capture.record_step(
            step_index=current_step_index, round_no=current_step_index + 1, messages=working_messages,
            tools=tools, tool_choice="auto" if tools else None, result=current_result,
        )
    visual_followup_retries, visual_followup_exhausted, project_import_payload, readonly_violation_seen = 0, False, None, False
    steps, visual_warnings, memory_events, config_cards, client_effects = [], [], [], [], []
    visual_schema_errors_by_tool, visual_round_prose_parts, recent_reads, failed_tool_signatures, retried_transient_sigs = {}, [], set(), {}, set()
    stop_reason = resume_stop or ("completed" if current_result.ok else "llm_error")

    while current_result.ok and current_result.tool_calls:
        pre_round_stop, _ = await _bg.check_before_action(wall_deadline=wall_deadline, cancel_check=cancel_check)
        if pre_round_stop is not None:
            stop_reason = pre_round_stop
            break
        rounds_used += 1
        vis_count_before_round = len(visual_blocks)
        clean_assistant_content, _ = strip_dsml_markup(current_result.content or "")
        assistant_wire: dict[str, Any] = {
            "role": "assistant",
            "content": clean_assistant_content,
            "tool_calls": [_rh._sanitize_tool_call_wire(tc) for tc in current_result.tool_calls],
        }
        rc = getattr(current_result, "reasoning_content", None)
        if not rc and isinstance(getattr(current_result, "meta", None), Mapping):
            rc = current_result.meta.pop("_transient_reasoning_content", None)
        if isinstance(rc, str) and rc:
            assistant_wire["reasoning_content"] = rc
        working_messages.append(assistant_wire)

        tool_wire_msgs: list[dict[str, Any]] = []
        step_observations: list[dict[str, Any]] = []
        budget_hit_mid_round = False
        round_new_info_count = 0
        round_repeat_cap_hit = round_visual_exhausted = round_recoverable_visual_retry = round_plan_changed = False
        round_has_plan_call = any(tc.name == PLAN_TOOL_NAME for tc in current_result.tool_calls)
        abort_reason: str | None = None

        # Never cache authorization across batches, turns or users.
        denied_sources: set[tuple[int | None, str]] = set()
        only_visual_calls = all(tc.name.startswith("render_") for tc in current_result.tool_calls)
        # Rendering, schema lookup, and plan updates add no external evidence; keep prior reads intact.
        if any(not tc.name.startswith("render_") and tc.name not in ("describe_capabilities", PLAN_TOOL_NAME)
               for tc in current_result.tool_calls):
            recent_reads.clear()
        read_chars_left = max(_masking.EVIDENCE_TOOL_OUTPUT_BUDGET.max_chars, budget.tool_output_budget.max_chars) if any(tc.name in ("run_workflow", "get_resource") for tc in current_result.tool_calls) else budget.tool_output_budget.max_chars
        if _rb.can_parallelize_round(current_result.tool_calls, registry, wall_deadline=wall_deadline):
            p_res = await _rb.execute_parallel_readonly_round(
                tool_calls=current_result.tool_calls, effective_tool_executor=effective_tool_executor,
                session_factory=session_factory, ctx=ctx, rounds_used=rounds_used, registry=registry,
                budget=budget, wall_deadline=wall_deadline, cancel_check=cancel_check,
                seen_tool_signatures=seen_tool_signatures, failed_tool_signatures=failed_tool_signatures, retried_transient_sigs=retried_transient_sigs,
                non_visual_tool_calls_executed=non_visual_tool_calls_executed,
                tool_name_counts=tool_name_counts, readonly_violation_seen=readonly_violation_seen,
                denied_sources=denied_sources, total_tokens=budget_tokens,
                on_tool_start=on_tool_start, on_step=on_step,
            )
            tool_calls_executed += p_res["tool_calls_delta"]
            non_visual_tool_calls_executed += p_res["non_visual_delta"]
            total_tokens += p_res["tokens_delta"]
            budget_tokens += p_res["tokens_delta"]
            round_new_info_count += p_res["round_new_info_count"]
            budget_hit_mid_round = budget_hit_mid_round or p_res["budget_hit_mid_round"]
            round_repeat_cap_hit = round_repeat_cap_hit or p_res["round_repeat_cap_hit"]
            abort_reason = p_res["abort_reason"] or abort_reason
            stop_reason = p_res["stop_reason"] or stop_reason
            ctx, read_chars_left, readonly_violation_seen, p_imp, p_plan_changed = _rb.fold_parallel_round_results(
                tool_calls=current_result.tool_calls, p_res=p_res, rounds_used=rounds_used, ctx=ctx,
                masker=masker, working_messages=working_messages, read_chars_left=read_chars_left,
                tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
                recent_reads=recent_reads, proposal_blocks=proposal_blocks, memory_events=memory_events,
                config_cards=config_cards, client_effects=client_effects, visual_blocks=visual_blocks, on_step=on_step,
                evidence_sources=evidence_sources, plan_tracker=plan_tracker,
            )
            round_plan_changed = round_plan_changed or p_plan_changed
            if p_imp is not None:
                project_import_payload = p_imp
            if on_visual_block is not None:
                for blk in visual_blocks[vis_count_before_round:]:
                    on_visual_block(rounds_used, blk, "")
            iter_calls = ()
        else:
            iter_calls = current_result.tool_calls
        for tc in iter_calls:
            if abort_reason is not None:
                _bg.append_unexecuted_gate_observation(
                    reason=abort_reason, tool_wire_msgs=tool_wire_msgs, steps=steps,
                    step_observations=step_observations, round_no=rounds_used, tc_id=tc.id, tc_name=tc.name, on_step=on_step,
                )
                continue
            gate_stop, rem_wall = await _bg.check_before_action(wall_deadline=wall_deadline, cancel_check=cancel_check)
            if gate_stop is not None:
                abort_reason = gate_stop
                stop_reason = gate_stop
                _bg.append_unexecuted_gate_observation(
                    reason=gate_stop, tool_wire_msgs=tool_wire_msgs, steps=steps,
                    step_observations=step_observations, round_no=rounds_used, tc_id=tc.id, tc_name=tc.name, on_step=on_step,
                )
                continue
            tc_sig = _rh._canonical_tool_signature(tc.name, tc.arguments)
            # Handle UI visual teaching tools (`render_*`) deterministically in-memory
            if tc.name.startswith("render_"):
                v_key = _rh._extract_visual_dedup_key(tc.name, tc.arguments)
                v_target = extract_tool_target(tc.name, tc.arguments)
                if v_key in seen_visual_keys:
                    tool_calls_executed += 1
                    _rh._append_synthetic_observation(
                        tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
                        round_no=rounds_used, tc_id=tc.id, tc_name=tc.name, side_effect_level="UI_RENDER",
                        step_status="rendered", obs_status="duplicate_skipped", on_step=on_step, tool_target=v_target,
                        payload={"status": "duplicate_skipped", "tool": tc.name, "message": "Visual block already rendered; deliver prose explanation directly."},
                    )
                    continue
                if visual_schema_errors_by_tool.get(tc.name, 0) > budget.max_visual_schema_retries:
                    round_visual_exhausted = True
                    visual_warnings.append(f"visual_schema_retry_exhausted:{tc.name}")
                    hint = "Visual schema retry limit reached; deliver prose explanation directly without calling this visual tool again."
                    _rh._append_synthetic_observation(
                        tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
                        round_no=rounds_used, tc_id=tc.id, tc_name=tc.name, side_effect_level="UI_RENDER",
                        step_status="error", obs_status="error", error_code="visual_schema_retry_exhausted",
                        on_step=on_step, tool_target=v_target, result_preview=hint,
                        payload={"status": "rejected", "error_code": "visual_schema_retry_exhausted", "tool": tc.name, "recovery_hint": hint},
                    )
                    continue
                if allow_visual_tools and not visual_followup_exhausted and (tc.name == "render_visual" or visual_validator is not None) and len(visual_blocks) < max_visual_blocks:
                    tool_calls_executed += 1
                    block, warn = _rh.execute_visual_render_call(
                        tc.name, tc.arguments, sources=list(sources), position=len(visual_blocks), fallback_validator=visual_validator,
                    )
                    if block is not None:
                        block = _vp.assign_unique_visual_block_id(block, visual_blocks)
                        round_new_info_count += 1
                        seen_visual_keys.add(v_key)
                        seen_tool_signatures.add(tc_sig)
                        block_title_key = _rh._normalize_visual_title(block.get("title"))
                        if block_title_key:
                            seen_visual_keys.add((str(block.get("type") or tc.name), block_title_key))
                        visual_blocks.append(block)
                        _rh._append_synthetic_observation(
                            tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
                            round_no=rounds_used, tc_id=tc.id, tc_name=tc.name, side_effect_level="UI_RENDER",
                            step_status="rendered", obs_status="rendered", elapsed_ms=0.1, on_step=on_step, tool_target=v_target,
                            payload=_vp.build_visual_tool_payload(block),
                        )
                        if on_visual_block is not None:
                            on_visual_block(rounds_used, block, tc.id)
                    else:
                        from app.ai.harness.tools.generic.visual_tool import build_visual_rejection

                        visual_schema_errors_by_tool[tc.name] = visual_schema_errors_by_tool.get(tc.name, 0) + 1
                        exhausted = visual_schema_errors_by_tool[tc.name] > budget.max_visual_schema_retries
                        err_code, warn_text, rej_payload, v_fields, arg_prev, res_prev = build_visual_rejection(
                            tc.name, tc.arguments, warn, exhausted=exhausted,
                        )
                        if exhausted:
                            round_visual_exhausted = True
                            visual_warnings.append(f"visual_schema_retry_exhausted:{tc.name}")
                        else:
                            round_recoverable_visual_retry = True
                            visual_warnings.append(warn_text)
                        _rh._append_synthetic_observation(
                            tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
                            round_no=rounds_used, tc_id=tc.id, tc_name=tc.name, side_effect_level="UI_RENDER",
                            step_status="error", obs_status="error", error_code=err_code, elapsed_ms=0.1,
                            payload=rej_payload, tool_target=v_target, validation_fields=v_fields,
                            arguments_preview=arg_prev, result_preview=res_prev,
                        )
                else:
                    _rh._append_synthetic_observation(
                        tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
                        round_no=rounds_used, tc_id=tc.id, tc_name=tc.name, side_effect_level="UI_RENDER",
                        step_status=None, obs_status="skipped", payload={"status": "skipped", "reason": "visual_tools_disabled_or_full"},
                    )
                continue

            scope = _bg.source_read_scope(ctx, tc_sig) if len(current_result.tool_calls) > 1 else None
            gate_hit = _bg.check_non_visual_dispatch_gates(
                source_denied=scope is not None and scope in denied_sources,
                ctx=ctx, tc_id=tc.id, tc_name=tc.name, tc_arguments=tc.arguments, tc_sig=tc_sig,
                seen_tool_signatures=seen_tool_signatures, failed_tool_signatures=failed_tool_signatures, non_visual_tool_calls_executed=non_visual_tool_calls_executed,
                tool_name_counts=tool_name_counts, readonly_violation_seen=readonly_violation_seen,
                batch_size=len(current_result.tool_calls), budget=budget, registry=registry,
                tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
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
                continue

            tool_calls_executed += 1
            if tc.name != PLAN_TOOL_NAME:
                non_visual_tool_calls_executed += 1
                round_new_info_count += 1
            tool_name_counts[tc.name] = tool_name_counts.get(tc.name, 0) + 1
            seen_tool_signatures.add(tc_sig)
            existing_tb = get_active_tree_budget()
            if existing_tb is None:
                active_tb = TreeBudget(
                    max_tokens=budget.max_total_tokens, used_tokens=budget_tokens, max_rounds=budget.max_rounds,
                    used_rounds=rounds_used, max_tool_calls=budget.max_tool_calls,
                    used_tool_calls=non_visual_tool_calls_executed, wall_deadline=wall_deadline,
                    max_concurrent_children=budget.max_concurrent_subagents,
                )
                tb_cm, sf_cm = use_tree_budget(active_tb), use_subagent_session_factory(session_factory)
            else:
                active_tb, tb_cm, sf_cm = existing_tb, nullcontext(existing_tb), nullcontext(session_factory)

            tokens_before, calls_before = int(active_tb.used_tokens), int(active_tb.used_tool_calls)
            if on_tool_start is not None:
                on_tool_start(rounds_used, tc.id, tc.name, tc.arguments)
            with tb_cm, sf_cm, use_timeline_parent_tool(f"tool:{tc.id}" if tc.id else None):
                wire_msg, step_rec, prop_blk, wall_expired = await _bg.execute_guarded_tool_call(
                    effective_tool_executor, session_factory, ctx, tc_id=tc.id, tc_name=tc.name,
                    tc_arguments=tc.arguments, round_no=rounds_used, registry=registry,
                    budget=budget, rem_wall=rem_wall, wall_deadline=wall_deadline,
                )
            _bg.record_signature_outcome(tc_sig, step_rec, seen_tool_signatures=seen_tool_signatures, failed_tool_signatures=failed_tool_signatures, retried_transient_sigs=retried_transient_sigs)
            if scope is not None and step_rec.error_code == "SOURCE_DISCLOSURE_NOT_AUTHORIZED":
                denied_sources.add(scope)
            if wall_expired:
                abort_reason = stop_reason = "wall_time_exhausted"
            sub_tokens_delta = max(0, int(active_tb.used_tokens) - tokens_before)
            total_tokens, budget_tokens = total_tokens + sub_tokens_delta, budget_tokens + sub_tokens_delta
            non_visual_tool_calls_executed += max(0, int(active_tb.used_tool_calls) - calls_before)
            content = wire_msg.get("content")
            msg_index = len(working_messages) + len(tool_wire_msgs)
            if plan_tracker.record_step(step_rec, msg_index=msg_index):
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
            step_observations.append(build_tool_observation_entry(
                tool_call_id=tc.id, tool_name=step_rec.tool_name, side_effect_level=step_rec.side_effect_level,
                status=step_rec.status, error_code=step_rec.error_code, truncated=step_rec.truncated,
                elapsed_ms=step_rec.elapsed_ms, content=wire_msg.get("content"),
            ))
            if on_step is not None:
                on_step(step_rec)
            if prop_blk is not None:
                proposal_blocks.append(prop_blk)
            if step_rec.memory_event is not None:
                memory_events.append(step_rec.memory_event)
            if step_rec.project_import is not None:
                project_import_payload = step_rec.project_import
            ctx = _bg.sync_ctx_after_step(ctx, step_rec)
            for card in step_rec.config_cards:
                if card.get("reason_code") == "SOURCE_DISCLOSURE_NOT_AUTHORIZED" and card in config_cards:
                    continue
                config_cards.append(card)
            if step_rec.client_effects:
                client_effects.extend(step_rec.client_effects)
            if step_rec.error_code in ("SESSION_READONLY", "SESSION_READONLY_LOCKED"):
                readonly_violation_seen = True
            if step_rec.visual_blocks:
                for blk in step_rec.visual_blocks:
                    unique_blk = _vp.assign_unique_visual_block_id(blk, visual_blocks)
                    visual_blocks.append(unique_blk)
                    if on_visual_block is not None:
                        on_visual_block(rounds_used, unique_blk, step_rec.tool_call_id)
            if step_rec.evidence_sources:
                evidence_sources.extend(step_rec.evidence_sources)

        tool_start_idx = len(working_messages)
        working_messages.extend(tool_wire_msgs)
        _masking.record_executed_tool_signatures_by_index(working_messages, current_result.tool_calls, start_index=tool_start_idx, seen_tool_signatures=seen_tool_signatures, canonical_sig_fn=_rh._canonical_tool_signature, sig_by_msg_index=sig_by_msg_index)
        if trajectory_capture is not None:
            trajectory_capture.attach_observations(current_step_index, step_observations)
        if on_checkpoint is not None:
            await emit_react_checkpoint(
                on_checkpoint, working_messages=working_messages, rounds_used=rounds_used, tool_calls_executed=tool_calls_executed,
                non_visual_tool_calls_executed=non_visual_tool_calls_executed, total_tokens=total_tokens, budget_tokens=budget_tokens,
                base_prompt_tokens=base_prompt_tokens, seen_tool_signatures=seen_tool_signatures, tool_name_counts=tool_name_counts,
                evidence_sources=evidence_sources, proposal_blocks=proposal_blocks, visual_blocks=visual_blocks,
                node_kind="hitl_interrupt" if proposal_blocks else "react_round",
                status="WAITING_APPROVAL" if proposal_blocks else ("INTERRUPTED" if abort_reason else "ACTIVE"),
                step_no=rounds_used, stop_reason=abort_reason, active_plan=plan_tracker.active_plan,
            )
        if abort_reason is not None:
            stop_reason = abort_reason
            break

        # Only stop early when ALL tool calls were in-memory UI cards (`render_*`) accompanied by substantive prose
        if only_visual_calls and clean_assistant_content.strip() and current_result.finish_reason != "tool_calls":
            break

        # Check cancellation and triple budgets before issuing next LLM call
        pre_llm_stop, rem_after = await _bg.check_before_action(wall_deadline=wall_deadline, cancel_check=cancel_check)
        if pre_llm_stop is not None:
            stop_reason = pre_llm_stop
            break
        if rem_after is not None and rem_after < budget.min_remaining_wall_seconds:
            stop_reason = "wall_time_exhausted"
            break

        round_plan_error = any(
            s.tool_name == PLAN_TOOL_NAME and s.round_no == rounds_used and s.status == "error"
            and s.error_code != "duplicate_failed_call"
            for s in steps
        )
        plan_ok, plan_loop_hit = plan_tracker.check_round_progress(
            round_new_info_count=round_new_info_count, round_plan_changed=round_plan_changed,
            round_has_plan_call=round_has_plan_call, round_plan_error=round_plan_error,
        )
        hard_budget_stop = False
        if budget.max_rounds is not None and rounds_used >= budget.max_rounds:
            stop_reason, hard_budget_stop = "max_rounds_reached", True
        elif budget_hit_mid_round or (budget.max_tool_calls is not None and non_visual_tool_calls_executed >= budget.max_tool_calls):
            stop_reason, hard_budget_stop = "tool_budget_exhausted", True
        elif budget_tokens >= budget.max_total_tokens:
            stop_reason, hard_budget_stop = "token_budget_exhausted", True
        force_final_visual_prose = (
            only_visual_calls and visual_followup_exhausted
            and not round_repeat_cap_hit and not round_visual_exhausted and not plan_loop_hit
        )
        if not hard_budget_stop and not plan_ok and not round_recoverable_visual_retry and not force_final_visual_prose:
            stop_reason = (
                "tool_repeat_cap_reached" if round_repeat_cap_hit else
                "visual_schema_retry_exhausted" if round_visual_exhausted else
                "plan_only_loop_detected" if plan_loop_hit else "duplicate_or_rejected_round"
            )
            hard_budget_stop = True

        if not hard_budget_stop and _bg.should_enter_synthesis_reserve(wall_deadline, initial_wall_budget):
            stop_reason, hard_budget_stop = "wall_time_exhausted", True

        if hard_budget_stop:
            working_messages.append({"role": "user", "content": build_budget_exhausted_guidance(_rh._BUDGET_EXHAUSTED_GUIDANCE, plan_tracker.active_plan)})
        elif only_visual_calls and not round_recoverable_visual_retry:
            working_messages.append({"role": "user", "content": _vp.resolve_visual_followup_guidance(visual_count=len(visual_blocks), max_visual_blocks=max_visual_blocks, visual_followup_retries=visual_followup_retries, max_visual_followup_retries=budget.max_visual_followup_retries)})

        round_had_visual = len(visual_blocks) > vis_count_before_round
        if (only_visual_calls or round_had_visual or round_recoverable_visual_retry) and clean_assistant_content.strip():
            visual_round_prose_parts.append(clean_assistant_content.strip())

        masked_for_llm, n_masked = _masking.apply_epoch_observation_masking(working_messages, masker=masker, keep_indices=plan_tracker.keep_indices(recent_reads), sig_by_msg_index=sig_by_msg_index, seen_tool_signatures=seen_tool_signatures, reread_counts=masked_reread_counts)
        obs_masking_count += int(n_masked or 0)
        next_tool_choice: str | None = "none" if (tools and (hard_budget_stop or visual_followup_exhausted)) else ("auto" if tools else None)
        next_result = await llm_caller(masked_for_llm, tools, next_tool_choice, rounds_used)
        current_step_index += 1
        if trajectory_capture is not None:
            trajectory_capture.record_step(
                step_index=current_step_index, round_no=current_step_index + 1,
                messages=_rh._strip_transient_reasoning(masked_for_llm), tools=tools,
                tool_choice=next_tool_choice, result=next_result,
            )
        round_raw_tok, round_budget_tok, _ = _rh._estimate_round_budget_tokens(
            next_result, masked_for_llm, tools, base_prompt_tokens=base_prompt_tokens,
        )
        total_tokens += round_raw_tok
        budget_tokens += round_budget_tok
        current_result = next_result

        if not current_result.ok:
            stop_reason = _bg.resolve_llm_error_stop_reason(stop_reason, current_result, wall_deadline)
            break
        if hard_budget_stop or force_final_visual_prose:
            break
        if only_visual_calls:
            if not current_result.tool_calls:
                break
            if round_recoverable_visual_retry:
                continue
            if any(
                not tc.name.startswith("render_")
                and _rh._canonical_tool_signature(tc.name, tc.arguments) not in seen_tool_signatures
                for tc in current_result.tool_calls
            ):
                continue
            has_new_visual = any(
                tc.name.startswith("render_")
                and _rh._extract_visual_dedup_key(tc.name, tc.arguments) not in seen_visual_keys
                for tc in current_result.tool_calls
            )
            next_clean, next_dsml = strip_dsml_markup(current_result.content or "")
            action = _vp.resolve_visual_followup_action(
                has_new_visual=has_new_visual, visual_count=len(visual_blocks), max_visual_blocks=max_visual_blocks,
                visual_followup_retries=visual_followup_retries, max_visual_followup_retries=budget.max_visual_followup_retries,
                has_content=bool(next_clean.strip()) or next_dsml,
            )
            if action == "continue_visual":
                visual_followup_retries += 1
            elif action == "exhaust_prose_only":
                visual_followup_exhausted = True
            else:
                break

    tail_text = strip_dsml_markup(current_result.content or "")[0].strip()
    final_text = _vp.stitch_visual_prose_segments(visual_round_prose_parts, tail_text if current_result.ok else "") if visual_round_prose_parts else tail_text

    if trajectory_capture is not None:
        trajectory_capture.stop_reason, trajectory_capture.final_text, trajectory_capture.total_tokens = stop_reason, final_text, total_tokens
    if any(step.status == "error" for step in steps):
        client_effects = [effect for effect in client_effects if effect.get("type") != "navigate"]

    if on_checkpoint is not None:
        term_kind = "hitl_interrupt" if proposal_blocks else ("turn_complete" if stop_reason == "completed" else "turn_interrupted")
        term_status = "WAITING_APPROVAL" if proposal_blocks else ("COMPLETED" if stop_reason == "completed" else "INTERRUPTED")
        await emit_react_checkpoint(
            on_checkpoint, working_messages=working_messages, rounds_used=rounds_used, tool_calls_executed=tool_calls_executed,
            non_visual_tool_calls_executed=non_visual_tool_calls_executed, total_tokens=total_tokens, budget_tokens=budget_tokens,
            base_prompt_tokens=base_prompt_tokens, seen_tool_signatures=seen_tool_signatures, tool_name_counts=tool_name_counts,
            evidence_sources=evidence_sources, proposal_blocks=proposal_blocks, visual_blocks=visual_blocks,
            node_kind=term_kind, status=term_status, step_no=rounds_used + 1, stop_reason=stop_reason,
            final_text=final_text, active_plan=plan_tracker.active_plan,
        )
    return BoundedReActOutcome(
        final_result=current_result, final_text=final_text, rounds_used=rounds_used, tool_calls_executed=tool_calls_executed,
        total_tokens_used=total_tokens, stop_reason=stop_reason, steps=steps, visual_blocks=visual_blocks,
        visual_warnings=visual_warnings, proposal_blocks=proposal_blocks, memory_events=memory_events,
        project_import=project_import_payload, config_cards=config_cards, client_effects=client_effects,
        evidence_sources=evidence_sources, messages_history=_rh._strip_transient_reasoning(masker.mask_messages(working_messages, keep_indices=plan_tracker.keep_indices())),
        non_visual_tool_calls_executed=non_visual_tool_calls_executed, budget_tokens_used=budget_tokens,
        active_plan=plan_tracker.active_plan, obs_masking_count=obs_masking_count,
    )
