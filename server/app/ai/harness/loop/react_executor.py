"""ORM-free bounded ReAct multi-round turn executor backed by `TurnRuntimePorts`."""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from app.ai.harness.context import messages_tokens as default_messages_tokens
from app.ai.harness.context.masking import derive_tool_output_budget
from app.ai.harness.loop.process_timeline import ProcessTimelineCollector, use_timeline_progress_hook
from app.ai.harness.loop.react import run_bounded_react_loop
from app.ai.harness.loop.react_helpers import BoundedReActBudget
from app.ai.harness.loop.stream_runner import (
    DEFAULT_LIVE_PUSH_SECONDS,
    _visible_stream_text,
    record_call_telemetry,
    run_stream_attempt,
)
from app.ai.harness.loop.turn_fuse import DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS, TurnFuse
from app.ai.harness.loop.visual_parts import stitch_visual_prose_segments
from app.ai.harness.tools import AgentToolContext
from app.ai.harness.tools.generic.search_links import parse_positive_int
from app.ai.llm.adapter import LLMCallResult, is_context_length_result
from app.ai.llm.stream import strip_dsml_markup
from app.ai.memory.short_term import compact_react_messages_for_retry
from app.platform.security.chat_secret_guard import redact_telemetry_text

if TYPE_CHECKING:
    from app.ai.harness.contracts import TurnRuntimePorts


def _is_in_place_live_effect(effect: Mapping[str, Any], *, session_id: int | None) -> bool:
    """Allow immediate mid-stream SSE dispatch ONLY for non-destructive same-session UI effects."""
    etype = str(effect.get("type") or "").strip().lower()
    if etype == "highlight":
        return True
    if etype == "play_podcast":
        return parse_positive_int(effect.get("episode_id")) is not None
    if etype != "navigate":
        return False
    raw_target = effect.get("target") or effect.get("route") or effect.get("path") or ""
    raw_str = str(raw_target)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_str):
        return False
    target = raw_str.strip()
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return False
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc:
        return False
    qs = parse_qs(parsed.query)
    if "study_note" not in qs and "question" not in qs:
        return False
    path = parsed.path.rstrip("/") or "/"
    if path == "/chat":
        return True
    if path.startswith("/chat/"):
        tail = path[len("/chat/") :]
        if tail.isdigit():
            return session_id is None or int(tail) == int(session_id)
    return False


def _build_tool_context(turn: dict[str, Any], message_id: int) -> AgentToolContext:
    raw_skill_ids = (turn.get("request_data") or {}).get("skill_ids") or []
    p_meta = (turn.get("coach") or {}).get("_principal") if isinstance(turn.get("coach"), dict) else None
    p_dict = p_meta if isinstance(p_meta, dict) else {}
    row = turn.get("row")
    return AgentToolContext(
        workspace_id=getattr(row, "workspace_id", None), session_id=getattr(row, "id", None),
        message_id=message_id, project_id=turn.get("project_id"), pack_id=turn.get("pack_id"),
        pack_contract=turn.get("pack_contract"),
        skill_ids=tuple(int(x) for x in raw_skill_ids if isinstance(x, int) and not isinstance(x, bool)),
        is_owner=bool(p_dict.get("is_owner", turn.get("is_owner_ws", False))),
        account_id=p_dict.get("account_id") if isinstance(p_dict.get("account_id"), int) else None,
        account_tier=str(p_dict.get("account_tier") or "standard"),
        auth_method=str(p_dict.get("auth_method") or "pat"),
        channel="web", is_demo=bool(turn.get("is_demo")),
        session_write_mode="readonly" if turn.get("session_write_mode") == "readonly" else "normal",
        spend_fuse_tripped=bool(turn.get("spend_fuse_tripped")),
        paired_devices=tuple(turn.get("paired_devices") or ()),
        online_devices=tuple(turn["online_devices"]) if turn.get("online_devices") is not None else None,
        device_capabilities=frozenset(turn.get("device_capabilities") or ()),
        settings_values=dict(turn.get("settings_values") or {}),
        has_ephemeral_code_upload=bool(turn.get("has_ephemeral_code_upload")),
        web_search_enabled=bool(turn.get("web_search_enabled")),
    )


async def execute_react_turn(
    *, turn: dict[str, Any], result: LLMCallResult, messages: list[dict[str, Any]],
    call_tools: list[dict[str, Any]] | None, sources: list[Any], text_only_request: bool,
    message_id: int, attempt: int, index: int, selected: Any, cfg: dict[str, Any],
    model: str, allowance: int, missing: list[str], deadline: float, settings: Any,
    adapter: Any, trace: dict[str, Any], save: Any, budget_ref: list[int],
    ports: TurnRuntimePorts, trajectory_capture: Any = None,
    messages_tokens_fn: Callable[..., int] | None = None,
    live_push_interval_seconds: float = DEFAULT_LIVE_PUSH_SECONDS,
    timeline: ProcessTimelineCollector | None = None,
    fuse: TurnFuse | None = None,
    per_call_output_cap: int | None = None,
) -> tuple[Any, list[dict[str, Any]], list[dict[str, Any]], list[str], str]:
    """Run the ReAct tool loop under the single outer TurnFuse without cross-round max_tokens subtraction."""
    del allowance
    artifact = turn["artifact"]
    token_counter = messages_tokens_fn or default_messages_tokens
    tool_ctx = _build_tool_context(turn, message_id)
    make_cc = getattr(ports, "make_cancel_check", None)
    default_cancel_check = make_cc(message_id=message_id, attempt=attempt) if callable(make_cc) else None
    cfg_idle = float(
        getattr(settings, "study_first_content_timeout_seconds", DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS)
        or DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS
    )
    active_fuse = fuse or TurnFuse(
        wall_deadline=deadline,
        stream_idle_timeout=max(1.0, cfg_idle),
        max_concurrent_subagents=max(1, int(getattr(settings, "subagent_max_concurrent", 3) or 3)),
        cancel_check=default_cancel_check,
    )
    from app.ai.harness.context.tool_fit import effective_candidate_output_limit

    selected_output_limit = effective_candidate_output_limit(selected)
    effective_per_call_cap = (
        int(per_call_output_cap)
        if per_call_output_cap is not None
        else int(budget_ref[0] if budget_ref else selected_output_limit)
    )

    live_tool_steps: list[dict[str, Any]] = []
    live_visual_blocks: list[dict[str, Any]] = []
    live_timeline = timeline if timeline is not None else ProcessTimelineCollector()
    live_content_state = [_visible_stream_text(strip_dsml_markup(result.content or "")[0])]
    has_visual_initial = bool(result.tool_calls) and any(
        tc.name == "render_visual" or tc.name.startswith("render_") for tc in result.tool_calls
    )
    if not has_visual_initial and live_content_state[0].strip():
        live_timeline.record_narration(0, live_content_state[0].strip())
    prior_visual_stream = [live_content_state[0].strip()] if (has_visual_initial and live_content_state[0].strip()) else []

    def _new_call(retry_kind: str, output_limit: int) -> dict[str, Any]:
        c: dict[str, Any] = {
            "provider": cfg["provider"], "requested_model": model, "reported_model": None,
            "usage": None, "cost": None, "outcome": "unknown", "attempt": attempt,
            "generation": index + 1, "escalation": 0, "elapsed_ms": None, "error": None,
            "tier": selected.tier, "retry_kind": retry_kind, "output_limit": output_limit,
            "capability_gaps": missing,
        }
        if "thinking" in cfg:
            c["thinking_mode"] = cfg["thinking"]
        return c

    async def _react_llm_caller(react_messages, react_tools, react_tool_choice, round_no):
        stop, rem_follow = await active_fuse.check()
        if stop == "cancelled":
            raise InterruptedError
        if stop is not None or rem_follow < 0.5:
            return LLMCallResult(ok=False, error={"kind": "budget_or_deadline_exhausted"})
        fu_prompt_tokens = token_counter(
            react_messages, tools=react_tools, provider=cfg.get("provider"), model=cfg.get("model"),
        )
        # Each LLM round receives its own full per-call output ceiling (never subtracted by prior rounds).
        fu_output = min(effective_per_call_cap, selected.context - fu_prompt_tokens - 64, selected_output_limit)
        if fu_output < 128:
            return LLMCallResult(ok=False, error={"kind": "context_budget_exhausted"})
        fu_call = _new_call("tool_followup" if round_no == 1 else f"react_round_{round_no + 1}", fu_output)
        trace["calls"].append(fu_call)
        stream_prefix = "\n\n".join(prior_visual_stream) if prior_visual_stream else ""
        fu_result, _ = await run_stream_attempt(
            adapter, cfg, model, react_messages, fu_output, fu_call,
            rem_follow,
            active_fuse.effective_stream_idle_timeout(),
            turn=turn, artifact=artifact, message_id=message_id, attempt=attempt, trace=trace, save=save,
            ports=ports, tools=react_tools, tool_choice=react_tool_choice if react_tools else None,
            outer_deadline=active_fuse.wall_deadline, live_prefix=stream_prefix,
            live_push_interval_seconds=live_push_interval_seconds,
            timeline=live_timeline, timeline_round=round_no, fuse=active_fuse,
        )
        record_call_telemetry(trace, fu_call, fu_result)
        if not fu_result.ok and is_context_length_result(fu_result) and active_fuse.remaining_wall_seconds() > 2.0:
            fu_call["error"] = (fu_result.error or {}).get("kind", "http")
            if "status" in (fu_result.error or {}):
                fu_call["http_status"] = fu_result.error["status"]
            fu_call["outcome"] = "failed"
            shrunk_react = compact_react_messages_for_retry(react_messages)
            sh_fu_tokens = token_counter(
                shrunk_react, tools=react_tools, provider=cfg.get("provider"), model=cfg.get("model"),
            )
            sh_fu_output = min(effective_per_call_cap, selected.context - sh_fu_tokens - 64, selected_output_limit)
            if sh_fu_output >= 128:
                fu_call = _new_call("context_shrink", sh_fu_output)
                trace["calls"].append(fu_call)
                trace.setdefault("context_shrink_retry", {})["react_round"] = round_no
                shrink_stop, rem_shrink = await active_fuse.check()
                if shrink_stop == "cancelled":
                    raise InterruptedError
                if shrink_stop is not None:
                    return LLMCallResult(ok=False, error={"kind": "budget_or_deadline_exhausted"})
                fu_result, _ = await run_stream_attempt(
                    adapter, cfg, model, shrunk_react, sh_fu_output, fu_call,
                    rem_shrink,
                    active_fuse.effective_stream_idle_timeout(),
                    turn=turn, artifact=artifact, message_id=message_id, attempt=attempt, trace=trace, save=save,
                    ports=ports, tools=react_tools, tool_choice=react_tool_choice if react_tools else None,
                    outer_deadline=active_fuse.wall_deadline, live_prefix=stream_prefix,
                    live_push_interval_seconds=live_push_interval_seconds,
                    timeline=live_timeline, timeline_round=round_no, fuse=active_fuse,
                )
                record_call_telemetry(trace, fu_call, fu_result)
        clean_fu_content, _ = strip_dsml_markup(fu_result.content or "")
        vis_fu_content = _visible_stream_text(clean_fu_content)
        if vis_fu_content:
            if prior_visual_stream:
                live_content_state[0] = stitch_visual_prose_segments(prior_visual_stream, vis_fu_content)
            else:
                live_content_state[0] = vis_fu_content
            if fu_result.tool_calls and any(tc.name == "render_visual" or tc.name.startswith("render_") for tc in fu_result.tool_calls):
                if vis_fu_content.strip():
                    prior_visual_stream.append(vis_fu_content.strip())
            elif fu_result.tool_calls and vis_fu_content.strip():
                live_timeline.record_narration(round_no, vis_fu_content.strip())
        if fu_result.ok and (bool(clean_fu_content.strip()) or bool(fu_result.tool_calls)):
            fu_call["outcome"] = "completed"
        else:
            fu_err = fu_result.error or {"kind": "followup_empty"}
            fu_call["error"] = fu_err.get("kind", "followup_empty")
            if "status" in fu_err:
                fu_call["http_status"] = fu_err["status"]
            fu_call["outcome"] = "failed"
        return fu_result

    raw_web_cap = getattr(settings, "web_search_max_calls_per_turn", None)
    base_react_budget = BoundedReActBudget(
        max_rounds=active_fuse.max_rounds,
        max_tool_calls=active_fuse.max_tool_calls,
        max_total_tokens=active_fuse.effective_max_total_tokens(selected.context),
        per_tool_timeout_seconds=None,
        min_remaining_wall_seconds=0.5,
        max_web_search_calls_per_turn=(
            int(raw_web_cap) if isinstance(raw_web_cap, int) and not isinstance(raw_web_cap, bool) and raw_web_cap > 0 else None
        ),
        max_visual_schema_retries=2,
        max_concurrent_subagents=active_fuse.max_concurrent_subagents,
        tool_output_budget=derive_tool_output_budget(selected.context),
        context_window_tokens=selected.context,
    )
    try:
        from app.ai.rsi.overrides import resolve_react_budget
        effective_react_budget, _ = resolve_react_budget(base_react_budget, workspace_id=tool_ctx.workspace_id)
    except Exception:
        effective_react_budget = base_react_budget

    use_delta_stream = callable(getattr(ports, "publish_live_delta", None))

    def _push_timeline_snapshot(live_client_effects: list[dict[str, Any]] | None = None) -> None:
        if use_delta_stream:
            return
        prev = None
        if ports.has_active_stream(message_id):
            latest_fn = getattr(ports, "latest_live_snapshot", None)
            prev = latest_fn(message_id) if callable(latest_fn) else None
        preserved_content = live_content_state[0]
        preserved_reasoning = live_timeline.accumulated_reasoning()
        if isinstance(prev, dict) and prev.get("attempt") == attempt:
            if isinstance(prev.get("content"), str) and prev["content"]:
                preserved_content = _visible_stream_text(strip_dsml_markup(prev["content"])[0])
                live_content_state[0] = preserved_content
            if not preserved_reasoning:
                preserved_reasoning = prev.get("reasoning")
        snap_payload: dict[str, Any] = {
            "id": message_id, "status": "generating", "content": preserved_content,
            "model": model, "attempt": attempt, "error": None, "stage": "generating",
            "reasoning": preserved_reasoning,
            "tool_steps": live_timeline.tool_steps_compat() or list(live_tool_steps),
            "process_timeline": live_timeline.snapshot(),
            "parts": live_timeline.parts_snapshot(),
            "parts_meta": live_timeline.summary_meta(),
        }
        if live_visual_blocks:
            snap_payload["blocks"] = list(live_visual_blocks)
        if live_client_effects:
            snap_payload["client_effects"] = list(live_client_effects)
        ports.publish_live_snapshot(message_id, snap_payload)

    def _publish_visual_block(round_no: int, block: dict[str, Any], tc_id: str | None) -> None:
        if not isinstance(block, dict):
            return
        bid = str(block.get("id") or "").strip()
        if bid:
            for idx, existing in enumerate(live_visual_blocks):
                if str(existing.get("id") or "").strip() == bid:
                    live_visual_blocks[idx] = dict(block)
                    break
            else:
                live_visual_blocks.append(dict(block))
        else:
            live_visual_blocks.append(dict(block))
        live_timeline.record_visual_block(round_no, block, tool_call_id=tc_id)
        _push_timeline_snapshot()

    active_round = [1]

    def _publish_tool_start(round_no: int, tc_id: str, tool_name: str, raw_args: Any) -> None:
        active_round[0] = max(1, int(round_no or 1))
        if tool_name == "update_plan":
            return
        live_timeline.start_tool(round_no, tc_id, tool_name, raw_args)
        _push_timeline_snapshot()

    def _publish_tool_step(step_rec: Any) -> None:
        if step_rec.tool_name == "update_plan":
            if getattr(step_rec, "plan_update", None):
                live_timeline.upsert_plan(step_rec.round_no, step_rec.plan_update)
                _push_timeline_snapshot()
            return
        live_tool_steps.append({
            "tool": step_rec.tool_name, "status": step_rec.status,
            "round": step_rec.round_no, "elapsed_ms": step_rec.elapsed_ms, "duration_ms": step_rec.elapsed_ms,
        })
        live_timeline.finish_tool(step_rec)
        live_effects = (
            [
                dict(eff)
                for eff in (getattr(step_rec, "client_effects", None) or ())
                if isinstance(eff, Mapping) and _is_in_place_live_effect(eff, session_id=tool_ctx.session_id)
            ]
            if getattr(step_rec, "status", None) == "ok"
            else []
        )
        if live_effects and use_delta_stream:
            ports.publish_live_delta(
                message_id,
                attempt,
                {"type": "meta", "client_effects": live_effects},
            )
        _push_timeline_snapshot(live_client_effects=live_effects or None)

    def _handle_sub_progress(event: Mapping[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        rno = int(event.get("round") or active_round[0] or 1)
        raw_parent = event.get("parent_id")
        parent_id = str(raw_parent).strip() if isinstance(raw_parent, str) and raw_parent.strip() else None
        if kind == "tool_start":
            live_timeline.start_tool(
                rno, str(event.get("tc_id") or ""), str(event.get("tool") or "tool"), event.get("args"),
                parent_id=parent_id,
            )
            _push_timeline_snapshot()
        elif kind == "tool_done" and event.get("step") is not None:
            step_obj = event["step"]
            tc_override = str(event.get("tc_id") or "")
            if tc_override and getattr(step_obj, "tool_call_id", "") != tc_override:
                try:
                    step_obj = replace(step_obj, tool_call_id=tc_override, round_no=rno)
                except Exception:
                    pass
            live_timeline.finish_tool(step_obj, parent_id=parent_id)
            _push_timeline_snapshot()
        elif kind == "progress_note":
            detail = str(event.get("detail") or "").strip()
            raw_key = event.get("key")
            key_str = str(raw_key).strip() if isinstance(raw_key, str) and raw_key.strip() else None
            if detail and live_timeline.record_progress_note(rno, detail, key=key_str, parent_id=parent_id) is not None:
                _push_timeline_snapshot()

    ckpt_store_fn = getattr(ports, "get_checkpoint_store", None)
    ckpt_store = ckpt_store_fn() if callable(ckpt_store_fn) else None
    latest_ckpt_id: list[str | None] = [None]
    on_checkpoint_cb = None
    if ckpt_store is not None and tool_ctx.workspace_id is not None:
        thread_key = f"study_msg:{int(message_id)}"

        async def _persist_react_checkpoint(
            state_json: dict[str, Any],
            *,
            node_kind: str,
            status: str,
            step_no: int,
            pending_approval_ids: list[int],
        ) -> str | None:
            try:
                saved_id = await ckpt_store.save_checkpoint(
                    workspace_id=int(tool_ctx.workspace_id),
                    thread_key=thread_key,
                    step_no=step_no,
                    node_kind=node_kind,
                    status=status,
                    state_json=state_json,
                    parent_checkpoint_id=latest_ckpt_id[0],
                    session_id=tool_ctx.session_id,
                    message_id=message_id,
                    attempt=attempt,
                    pending_approval_ids=pending_approval_ids,
                    metadata_json={"model": model, "provider": cfg.get("provider")},
                )
                latest_ckpt_id[0] = saved_id
                return saved_id
            except Exception as ckpt_exc:
                logging.getLogger(__name__).warning(
                    "durable checkpoint save skipped (%s: %s)",
                    type(ckpt_exc).__name__,
                    redact_telemetry_text(str(ckpt_exc), max_len=180),
                )
                return None

        on_checkpoint_cb = _persist_react_checkpoint

    with use_timeline_progress_hook(_handle_sub_progress):
        react_outcome = await run_bounded_react_loop(
            initial_result=result, base_messages=messages, tools=call_tools, llm_caller=_react_llm_caller,
            session_factory=ports.build_tool_session_factory(), ctx=tool_ctx, sources=sources,
            allow_visual_tools=not text_only_request, budget=effective_react_budget,
            wall_deadline=active_fuse.wall_deadline, cancel_check=active_fuse.cancel_check,
            on_step=_publish_tool_step, on_tool_start=_publish_tool_start,
            on_visual_block=_publish_visual_block,
            trajectory_capture=trajectory_capture, on_checkpoint=on_checkpoint_cb,
        )
    if latest_ckpt_id[0]:
        trace["checkpoint_id"] = latest_ckpt_id[0]
    if react_outcome.stop_reason == "cancelled":
        raise InterruptedError
    tool_blocks = [] if text_only_request else react_outcome.visual_blocks
    trace["agent_react"] = {
        "rounds_used": react_outcome.rounds_used, "tool_calls_executed": react_outcome.tool_calls_executed,
        "non_visual_tool_calls_executed": react_outcome.non_visual_tool_calls_executed,
        "total_tokens_used": react_outcome.total_tokens_used, "stop_reason": react_outcome.stop_reason,
        "obs_masking_count": int(getattr(react_outcome, "obs_masking_count", 0) or 0),
        **({"active_plan": react_outcome.active_plan} if react_outcome.active_plan else {}),
        "steps": [
            {
                "round": s.round_no, "tool": s.tool_name, "tool_target": s.tool_target or s.tool_name,
                "side_effect_level": s.side_effect_level,
                "status": s.status, "elapsed_ms": s.elapsed_ms, "duration_ms": s.elapsed_ms,
                "truncated": s.truncated, "error_code": s.error_code,
                **({"preview_truncated": True} if getattr(s, "preview_truncated", False) else {}),
                "validation_fields": list(s.validation_fields or ()),
                "arguments_preview": s.arguments_preview, "result_preview": s.result_preview,
                **({"subagent_meta": s.subagent_meta} if getattr(s, "subagent_meta", None) else {}),
            }
            for s in react_outcome.steps
        ],
    }
    return react_outcome, tool_blocks, react_outcome.proposal_blocks, react_outcome.visual_warnings, react_outcome.final_text


__all__ = ["execute_react_turn"]
