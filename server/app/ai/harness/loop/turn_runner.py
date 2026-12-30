"""ORM-free turn orchestration loop with explicit termination classification."""
from __future__ import annotations

import inspect
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.ai.harness.context import (
    apply_turn_runtime_directives,
    attach_prompt_debug,
    filter_media_profiles,
    fit_candidate_with_tools,
    fit_context_messages,
    new_fit_meta,
    resolve_turn_tool_gating,
)
from app.ai.harness.context import messages_tokens as default_messages_tokens
from app.ai.harness.loop.part_stream import attach_delta_sink
from app.ai.harness.loop.process_timeline import ProcessTimelineCollector
from app.ai.harness.loop.react_executor import execute_react_turn
from app.ai.harness.loop.stream_runner import DEFAULT_LIVE_PUSH_SECONDS, record_call_telemetry, run_stream_attempt
from app.ai.harness.loop.termination import (
    TurnStopReason,
    classify_attempt_outcome,
    should_fallback_without_tools,
    should_retry_with_compaction,
)
from app.ai.harness.loop.trajectory import finalize_study_trajectory, record_study_step0
from app.ai.harness.loop.turn_fuse import DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS, TurnFuse
from app.ai.harness.tools import AGENT_TOOLS_VERSION, assemble_study_blocks_and_prose, dedup_and_order_blocks
from app.ai.llm.adapter import LLMCallResult
from app.ai.llm.stream import strip_dsml_markup
from app.ai.telemetry.http_middleware import current_correlation_id
from app.platform.errors import build_error_object, classify_llm_error
from app.platform.i18n.core import Locale
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.generation import generation_message

if TYPE_CHECKING:
    from app.ai.harness.contracts import TurnRuntimePorts

_NEVER_MATCH_RE = re.compile(r"(?!x)x")


def _default_attempt_deadline(remaining: float, max_calls: int, settings: Any) -> float:
    del max_calls, settings
    return max(0.0, float(remaining))


@dataclass(slots=True)
class TurnDomainHooks:
    """Domain-injected policy callbacks keeping `ai/harness/loop` free of `app.domains` imports."""

    tutoring_profiles_fn: Callable[[dict[str, Any], Any, str, Any], tuple[list[Any], dict[str, str]]]
    transient_failure_fn: Callable[[dict[str, Any], Any], bool] = lambda _err, _se=None: False
    text_only_pattern: re.Pattern[str] = field(default_factory=lambda: _NEVER_MATCH_RE)
    extract_blocks_fn: Callable[[str, list[Any]], tuple[str, list[dict[str, Any]]]] = lambda text, _src=(): (text, [])
    teaching_diagram_fallback_fn: Callable[[str, Locale], dict[str, Any] | None] = lambda _q, _lang: None
    max_visual_blocks: int = 3
    validate_retake_card_fn: Callable[..., tuple[dict[str, Any] | None, str | None]] | None = None
    sanitize_block_provenance_fn: Callable[[dict[str, Any], list[Any]], dict[str, Any]] | None = None
    record_auto_retake_fn: Callable[..., Awaitable[tuple[int, Any]]] | None = None
    fit_messages_fn: Callable[..., tuple[list[dict[str, Any]], int]] = fit_context_messages
    messages_tokens_fn: Callable[..., int] = default_messages_tokens
    attempt_deadline_fn: Callable[[float, int, Any], float] = _default_attempt_deadline
    resolve_turn_tool_gating_fn: Callable[[dict[str, Any], str], tuple[bool, bool, bool]] = resolve_turn_tool_gating
    run_stream_attempt_fn: Callable[..., Awaitable[tuple[LLMCallResult, list[str]]]] | None = None
    execute_react_turn_fn: Callable[..., Awaitable[Any]] | None = None
    live_push_interval_seconds: float = DEFAULT_LIVE_PUSH_SECONDS


def _build_call_entry(
    cfg: dict[str, Any], model: str, *, attempt: int, generation: int, escalation: int,
    tier: str, retry_kind: str | None, allowance: int, missing: list[str],
) -> dict[str, Any]:
    call: dict[str, Any] = {
        "provider": cfg["provider"], "requested_model": model, "reported_model": None,
        "usage": None, "cost": None, "outcome": "unknown", "attempt": attempt,
        "generation": generation, "escalation": escalation, "elapsed_ms": None, "error": None,
        "tier": tier, "retry_kind": retry_kind, "output_limit": allowance, "capability_gaps": missing,
    }
    if "thinking" in cfg:
        call["thinking_mode"] = cfg["thinking"]
    return call


async def _resolve_runtime_prefs_compat(ports: TurnRuntimePorts, turn: dict[str, Any], settings: Any) -> dict[str, Any]:
    try:
        return await ports.resolve_runtime_prefs(settings, turn)
    except TypeError:
        return await ports.resolve_runtime_prefs(settings)


async def run_turn(
    turn: dict[str, Any], settings: Any, deadline: float, trace: dict[str, Any], save: Any, fail: Any,
    language: Locale, *, ports: TurnRuntimePorts, hooks: TurnDomainHooks,
) -> TurnStopReason:
    """Run the selected profile under a single outer TurnFuse with per-call max_tokens (no cross-round subtraction)."""
    timing = trace["latency"]
    base = await ports.resolve_llm_config(turn, deadline)
    rt_prefs = await _resolve_runtime_prefs_compat(ports, turn, settings)
    coach_thinking = (turn.get("coach") or {}).get("thinking_mode") if isinstance(turn.get("coach"), dict) else None
    effective_thinking = (
        coach_thinking if coach_thinking in ("enabled", "disabled")
        else (rt_prefs.get("thinking_mode") if rt_prefs.get("thinking_mode") in ("enabled", "disabled") else None)
    )
    if effective_thinking in ("enabled", "disabled"):
        base = {**base, "thinking_override": effective_thinking}
    raw_per_call_cap = int(rt_prefs.get("effective_max_output_tokens") or settings.study_output_budget)
    has_explicit_numeric_cap = rt_prefs.get("max_output_tokens") is not None
    if effective_thinking == "enabled" and not has_explicit_numeric_cap and raw_per_call_cap < 6144:
        raw_per_call_cap = min(6144, int(settings.study_output_budget))
    per_call_cap = max(0, min(raw_per_call_cap, 64000))
    if rt_prefs.get("override_active") or coach_thinking in ("enabled", "disabled"):
        trace["llm_runtime"] = {
            "thinking_mode": effective_thinking or rt_prefs.get("thinking_mode"),
            "output_budget_preset": rt_prefs.get("output_budget_preset"),
            "effective_max_output_tokens": per_call_cap,
        }

    mode, intent, artifact = turn["mode"], turn["intent"], turn["artifact"]
    question, sources, prior, coach = turn["question"], turn["sources"], turn["prior"], turn["coach"]
    request_data, proactive_diagram = turn["request_data"], turn["proactive_diagram"]
    message_id, attempt = turn["message_id"], turn["attempt"]
    output_language = generation_message("study_chat.output_language", language)
    instruction = f"{turn['instruction']}\n\n{output_language}"
    make_cc = getattr(ports, "make_cancel_check", None)
    cfg_idle = float(getattr(settings, "study_first_content_timeout_seconds", DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS) or DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS)
    fuse = TurnFuse(
        wall_deadline=deadline, stream_idle_timeout=max(1.0, cfg_idle),
        max_concurrent_subagents=max(1, int(getattr(settings, "subagent_max_concurrent", 3) or 3)),
        cancel_check=make_cc(message_id=message_id, attempt=attempt) if callable(make_cc) else None,
    )
    profiles, skipped = hooks.tutoring_profiles_fn(base, settings, mode, intent)
    profiles = filter_media_profiles(profiles, skipped, turn)
    if effective_thinking in ("enabled", "disabled"):
        for cand in profiles:
            if isinstance(getattr(cand, "config", None), dict):
                cand.config["thinking"] = effective_thinking
    trace.update(profile_skips=skipped, max_output_tokens=per_call_cap)
    text_only_request = bool(hooks.text_only_pattern.search(question))
    clarification_active, _is_grill_active, allow_native_tools = hooks.resolve_turn_tool_gating_fn(turn, question)
    fit_meta = new_fit_meta()

    def fit(
        candidate: Any, system: str, remaining_budget: int, *,
        use_tools: bool = allow_native_tools, shrink_ratio: float | None = None, target_prompt_limit: int | None = None,
    ):
        cand_req = apply_turn_runtime_directives(request_data, effective_thinking=effective_thinking, language=language, active_model=str((getattr(candidate, "config", None) or {}).get("model") or base.get("model") or "") or None)
        return fit_candidate_with_tools(
            candidate, system, remaining_budget, turn=turn, request_data=cand_req,
            question=question, coach=coach, artifact=artifact, proactive_diagram=proactive_diagram,
            text_only_request=text_only_request, language=language, use_tools=use_tools, fit_meta=fit_meta,
            shrink_ratio=shrink_ratio, target_prompt_limit=target_prompt_limit,
            fit_messages_fn=hooks.fit_messages_fn, messages_tokens_fn=hooks.messages_tokens_fn,
        )

    def _candidate_cap(candidate: Any) -> int:
        cand_cfg = getattr(candidate, "config", None)
        if isinstance(cand_cfg, dict) and cand_cfg.get("thinking") == "enabled" and not has_explicit_numeric_cap and per_call_cap < 6144:
            return min(6144, int(settings.study_output_budget))
        return per_call_cap

    options = []
    for candidate in profiles:
        cand_msgs, cand_allow, active_tools = fit(candidate, instruction, _candidate_cap(candidate))
        if cand_allow >= 128:
            options.append((candidate, cand_msgs, cand_allow, active_tools))
        else:
            skipped[candidate.tier] = "budget"
    if not options:
        timing["routing_finished_ms"] = round((time.monotonic() - turn["submitted_at"]) * 1000, 2)
        if profiles:
            await fail("budget", localized_message("study.error.budget"))
            stop_reason = TurnStopReason.BUDGET_EXHAUSTED
        else:
            err_k = "capability" if "capability" in skipped.values() else "unavailable"
            await fail(err_k, localized_message(f"study.error.{err_k}"))
            stop_reason = TurnStopReason.UPSTREAM_ERROR
        trace["stop_reason"] = stop_reason.value
        return stop_reason

    selected, messages, allowance, selected_tools = options[0]
    alternate = next(
        (c for c, _, _, _ in options[1:]
         if c.identity != selected.identity and not (settings.study_relay_same_upstream and c.config["model"] == selected.config["model"])),
        None,
    )
    if len(options) > 1 and alternate is None:
        skipped[options[1][0].tier] = "same_endpoint_and_model"
    preferred = trace["preferred_tier"]
    if selected.tier != preferred:
        explanation = {
            "unavailable": "偏好档位未配置", "capability": "偏好档位缺少文本流式能力",
            "budget": "偏好档位无法容纳本轮请求",
        }.get(skipped.get(preferred), "所选档位更符合本轮能力需求")
        trace["reason"] += localized_message("route.separator") + explanation

    if selected_tools is not None:
        trace["agent_tools_schema_version"] = AGENT_TOOLS_VERSION
        if turn.get("toolset_fingerprint"):
            trace["toolset_fingerprint"] = turn["toolset_fingerprint"]
    tools_enabled_for_call = selected_tools is not None
    max_calls = 2 if mode == "auto" and (alternate or artifact) else 1

    trace.update(initial_tier=selected.tier, max_calls=max_calls)
    timing["routing_finished_ms"] = round((time.monotonic() - turn["submitted_at"]) * 1000, 2)
    repair_draft: str | None = None
    retry_kind: str | None = None
    tools_fallback_used = context_shrink_used = sources_updated = False
    stream_attempt_fn = hooks.run_stream_attempt_fn or run_stream_attempt
    react_turn_fn = hooks.execute_react_turn_fn or execute_react_turn

    def _supports_kw(fn: Any, kw: str) -> bool:
        try:
            sig = inspect.signature(fn)
            return kw in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        except Exception:
            return False

    stream_accepts_timeline = _supports_kw(stream_attempt_fn, "timeline")
    stream_accepts_fuse = _supports_kw(stream_attempt_fn, "fuse")
    react_accepts_timeline = _supports_kw(react_turn_fn, "timeline")
    react_accepts_fuse = _supports_kw(react_turn_fn, "fuse")
    react_accepts_cap = _supports_kw(react_turn_fn, "per_call_output_cap")

    try:
        for index in range(max_calls):
            if fuse.remaining_wall_seconds() <= 0:
                raise TimeoutError
            timeline = ProcessTimelineCollector()
            stream_extra_kw: dict[str, Any] = {}
            if stream_accepts_timeline:
                stream_extra_kw.update(timeline=timeline, timeline_round=0)
            if stream_accepts_fuse:
                stream_extra_kw["fuse"] = fuse
            react_extra_kw: dict[str, Any] = {}
            if react_accepts_timeline:
                react_extra_kw["timeline"] = timeline
            if react_accepts_fuse:
                react_extra_kw["fuse"] = fuse
            if react_accepts_cap:
                react_extra_kw["per_call_output_cap"] = _candidate_cap(selected)
            cfg = selected.config
            model = str(cfg["model"])[:200]
            attach_delta_sink(timeline, ports=ports, message_id=message_id, attempt=attempt, model=model)
            missing = sorted(intent.specialties - selected.capabilities)
            adapter = ports.create_llm_adapter()
            call = _build_call_entry(
                cfg, model, attempt=attempt, generation=index + 1,
                escalation=int(bool(index) and selected.tier == "strong" and trace["initial_tier"] == "flash"),
                tier=selected.tier, retry_kind=retry_kind, allowance=allowance, missing=missing,
            )
            trace.update(tier=selected.tier, capabilities=sorted(selected.capabilities), capability_gaps=missing)
            if missing and not index and mode == "auto":
                trace["reason"] += "；配置中缺少本轮偏好的专长，使用可用档位尝试"
            trace["calls"].append(call)
            await save("generating", model=model, content="")
            remaining = hooks.attempt_deadline_fn(fuse.remaining_wall_seconds(), max_calls, settings)
            if remaining <= 0:
                raise TimeoutError
            first_content_timeout = fuse.effective_stream_idle_timeout()
            call_tools = selected_tools if tools_enabled_for_call else None
            result, fragments = await stream_attempt_fn(
                adapter, cfg, model, messages, allowance, call, remaining, first_content_timeout,
                turn=turn, artifact=artifact, message_id=message_id, attempt=attempt, trace=trace, save=save,
                ports=ports, tools=call_tools, tool_choice="auto" if call_tools else None,
                outer_deadline=deadline, live_push_interval_seconds=hooks.live_push_interval_seconds,
                **stream_extra_kw,
            )
            record_call_telemetry(trace, call, result)

            if should_fallback_without_tools(
                result, tools_active=call_tools is not None, already_fell_back=tools_fallback_used,
                first_visible_emitted="first_visible_body_ms" in call,
            ):
                call["error"] = (result.error or {}).get("kind", "http")
                call["http_status"] = (result.error or {}).get("status")
                call["outcome"] = "failed"
                tools_fallback_used, tools_enabled_for_call, selected_tools = True, False, None
                trace["visual_tools_fallback"] = "provider_rejected_tools"
                trace["stop_reason"] = TurnStopReason.TOOL_SCHEMA_FALLBACK.value
                fb_messages, fb_allowance, _ = fit(selected, instruction, _candidate_cap(selected), use_tools=False)
                remaining_fb = hooks.attempt_deadline_fn(fuse.remaining_wall_seconds(), max_calls, settings)
                if fb_allowance >= 128 and remaining_fb > 2.0:
                    messages, allowance, call_tools = fb_messages, fb_allowance, None
                    call = _build_call_entry(
                        cfg, model, attempt=attempt, generation=index + 1, escalation=0,
                        tier=selected.tier, retry_kind="tools_fallback", allowance=allowance, missing=missing,
                    )
                    trace["calls"].append(call)
                    result, fragments = await stream_attempt_fn(
                        adapter, cfg, model, messages, allowance, call, remaining_fb,
                        fuse.effective_stream_idle_timeout(),
                        turn=turn, artifact=artifact, message_id=message_id, attempt=attempt, trace=trace, save=save,
                        ports=ports, outer_deadline=deadline, live_push_interval_seconds=hooks.live_push_interval_seconds,
                        **stream_extra_kw,
                    )
                    record_call_telemetry(trace, call, result)

            if should_retry_with_compaction(
                result, already_retried=context_shrink_used, first_visible_emitted="first_visible_body_ms" in call,
            ):
                before_tokens = hooks.messages_tokens_fn(
                    messages, tools=call_tools, provider=cfg.get("provider"), model=cfg.get("model"),
                )
                shrunk_msgs, shrunk_allow, shrunk_tools = fit(
                    selected, instruction, _candidate_cap(selected), use_tools=tools_enabled_for_call,
                    shrink_ratio=0.55, target_prompt_limit=max(192, int(before_tokens * 0.55)),
                )
                remaining_shrink = hooks.attempt_deadline_fn(fuse.remaining_wall_seconds(), max_calls, settings)
                if shrunk_allow >= 128 and remaining_shrink > 2.0:
                    call["error"] = (result.error or {}).get("kind", "http")
                    if "status" in (result.error or {}):
                        call["http_status"] = result.error["status"]
                    call["outcome"] = "failed"
                    context_shrink_used = True
                    trace["stop_reason"] = TurnStopReason.CONTEXT_OVERFLOW_RETRY.value
                    after_tokens = hooks.messages_tokens_fn(
                        shrunk_msgs, tools=shrunk_tools, provider=cfg.get("provider"), model=cfg.get("model"),
                    )
                    trace["context_shrink_retry"] = {"triggered": True, "before_tokens": before_tokens, "after_tokens": after_tokens}
                    messages, allowance, selected_tools = shrunk_msgs, shrunk_allow, shrunk_tools
                    tools_enabled_for_call = selected_tools is not None
                    call_tools = selected_tools if tools_enabled_for_call else None
                    call = _build_call_entry(
                        cfg, model, attempt=attempt, generation=index + 1, escalation=0,
                        tier=selected.tier, retry_kind="context_shrink", allowance=allowance, missing=missing,
                    )
                    trace["calls"].append(call)
                    result, fragments = await stream_attempt_fn(
                        adapter, cfg, model, messages, allowance, call, remaining_shrink,
                        fuse.effective_stream_idle_timeout(),
                        turn=turn, artifact=artifact, message_id=message_id, attempt=attempt, trace=trace, save=save,
                        ports=ports, tools=call_tools, tool_choice="auto" if call_tools else None,
                        outer_deadline=deadline, live_push_interval_seconds=hooks.live_push_interval_seconds,
                        **stream_extra_kw,
                    )
                    record_call_telemetry(trace, call, result)

            trajectory_capture = record_study_step0(
                turn, messages=messages, tools=call_tools, result=result, model=model, provider=cfg.get("provider"),
            )
            meta = result.meta or {}
            has_tool_calls = bool(result.tool_calls)
            clean_initial_content, initial_dsml_stripped = strip_dsml_markup(result.content or "")
            react_outcome = None

            if result.ok and (bool(clean_initial_content.strip()) or has_tool_calls):
                tool_blocks, proposal_blocks, tool_warnings, raw_text = [], [], [], clean_initial_content
                pre_merge_sources = list(sources)
                source_index_map: dict[int, int] | None = None
                if has_tool_calls:
                    budget_ref = [_candidate_cap(selected)]
                    react_outcome, tool_blocks, proposal_blocks, tool_warnings, raw_text = await react_turn_fn(
                        turn=turn, result=result, messages=messages, call_tools=call_tools, sources=sources,
                        text_only_request=text_only_request, message_id=message_id, attempt=attempt, index=index,
                        selected=selected, cfg=cfg, model=model, allowance=allowance, missing=missing,
                        deadline=deadline, settings=settings, adapter=adapter, trace=trace, save=save,
                        budget_ref=budget_ref, ports=ports, trajectory_capture=trajectory_capture,
                        messages_tokens_fn=hooks.messages_tokens_fn,
                        live_push_interval_seconds=hooks.live_push_interval_seconds,
                        **react_extra_kw,
                    )
                    react_ev = getattr(react_outcome, "evidence_sources", None) if react_outcome is not None else None
                    if react_ev:
                        from app.ai.harness.loop.evidence_sync import (
                            merge_react_evidence_with_index_map,
                            remap_block_source_indices,
                            update_evidence_telemetry,
                        )
                        merged_sources, changed, idx_map = merge_react_evidence_with_index_map(
                            sources, react_ev, project_id=turn.get("project_id"),
                        )
                        if changed:
                            sources = merged_sources
                            turn["sources"] = merged_sources
                            sources_updated = True
                            source_index_map = idx_map
                            tool_blocks = remap_block_source_indices(tool_blocks, idx_map)
                            update_evidence_telemetry(trace, merged_sources)
                if tool_warnings:
                    trace["visual_tool_warnings"] = tool_warnings
                    logging.getLogger(__name__).warning("visual teaching tool validation warnings for message %s: %s", message_id, tool_warnings)
                effective_extract_blocks = hooks.extract_blocks_fn
                if source_index_map is not None:
                    from app.ai.harness.loop.evidence_sync import remap_block_source_indices as _remap_blocks

                    def _extract_and_remap(
                        text: str,
                        _s: list,
                        *,
                        _pre: list = pre_merge_sources,
                        _imap: dict[int, int] = source_index_map,
                        _remap: Any = _remap_blocks,
                    ) -> tuple[str, list[dict]]:
                        txt, fblocks = hooks.extract_blocks_fn(text, _pre)
                        return txt, _remap(fblocks, _imap)

                    effective_extract_blocks = _extract_and_remap
                raw_text, content, blocks = assemble_study_blocks_and_prose(
                    raw_text=raw_text, sources=sources, tool_blocks=tool_blocks, proposal_blocks=proposal_blocks,
                    text_only_request=text_only_request or clarification_active, max_blocks=hooks.max_visual_blocks,
                    extract_blocks_fn=effective_extract_blocks, strip_dsml_fn=strip_dsml_markup, trace=trace,
                    initial_dsml_stripped=initial_dsml_stripped, meta=meta, react_outcome=react_outcome,
                    validate_retake_card_fn=hooks.validate_retake_card_fn,
                    sanitize_block_provenance_fn=hooks.sanitize_block_provenance_fn,
                )
                timeline.reconcile_visual_blocks(blocks)
                can_retry = index == 0 and max_calls == 2 and per_call_cap >= 256 and fuse.remaining_wall_seconds() >= 5
                react_failed = (
                    react_outcome is not None and react_outcome.tool_calls_executed > 0
                    and react_outcome.stop_reason in ("llm_error", "wall_time_exhausted") and not raw_text.strip()
                )
                if react_failed or (not content.strip() and not blocks and not proposal_blocks):
                    call["outcome"] = "failed"
                    if react_outcome is not None and not react_outcome.final_result.ok:
                        result = react_outcome.final_result
                        meta = result.meta or meta
                    elif react_outcome is not None and react_outcome.stop_reason == "wall_time_exhausted":
                        result = LLMCallResult(ok=False, error={"kind": "timeout"}, meta=meta)
                    else:
                        result = LLMCallResult(ok=False, error={"kind": "invalid_response"}, meta=meta)
                else:
                    call["outcome"] = "completed"
                    if proactive_diagram and not clarification_active and not any(b["type"] == "diagram" for b in blocks):
                        can_supplement = not (artifact or has_tool_calls or blocks) and content.strip()
                        fallback = hooks.teaching_diagram_fallback_fn(question, language) if can_supplement else None
                        if fallback:
                            blocks = dedup_and_order_blocks([fallback], [], max_blocks=hooks.max_visual_blocks)
                            trace["diagram_result"] = "teaching_fallback"
                        else:
                            trace["diagram_result"] = "text_only"
                    if artifact and not any(
                        b["type"] == artifact or (artifact == "demo" and b["type"] == "interactive_lab") for b in blocks
                    ):
                        call["error"], repair_draft = "invalid_artifact", content
                        if can_retry:
                            repair = generation_message("study_chat.artifact_repair", language)
                            repair_instruction = f"{turn['instruction']}\n{repair}\n\n{output_language}"
                            next_msgs, next_allow, next_tools = fit(selected, repair_instruction, _candidate_cap(selected), use_tools=tools_enabled_for_call)
                            if next_allow >= 256:
                                call["saved_output"] = repair_draft[:16000]
                                instruction, messages, allowance, selected_tools = repair_instruction, next_msgs, next_allow, next_tools
                                retry_kind = "artifact_repair"
                                trace["reason"] += "；首版教学产物未通过校验，尝试修复一次"
                                await save("repairing")
                                continue
                        trace["error_kind"] = "invalid_artifact"
                        trace["stop_reason"] = TurnStopReason.UPSTREAM_ERROR.value
                        await save("failed", status="failed", content=strip_dsml_markup(repair_draft)[0], error=localized_message("study.error.diagram"), expires_at=None)
                        return TurnStopReason.UPSTREAM_ERROR

                    for blk in blocks:
                        blk["version_message_id"] = message_id
                        blk["parent_message_id"] = coach.get("revision_of") or (prior.id if prior else None)
                    coach["blocks"] = blocks
                    has_auto_retake = any((b.get("type") or b.get("card_type")) == "coach_retake_card" and not b.get("force_retake") for b in blocks)
                    if proposal_blocks:
                        coach["tool_proposals"] = proposal_blocks
                    for attr in ("memory_events", "project_import", "config_cards", "client_effects"):
                        val = getattr(react_outcome, attr, None) if react_outcome is not None else None
                        if val:
                            coach[attr] = dict(val) if attr == "project_import" else list(val)
                    final_content = strip_dsml_markup(content)[0]
                    turn["final_content"] = final_content
                    finalize_study_trajectory(turn, final_text=final_content, react_outcome=react_outcome)
                    attach_prompt_debug(
                        trace, messages=messages, call_tools=call_tools, selected=selected, call=call,
                        turn=turn, allowance=allowance, fit_meta=fit_meta, tools_fallback_used=tools_fallback_used,
                        react_outcome=react_outcome,
                    )
                    eff_result = react_outcome.final_result if react_outcome is not None else result
                    eff_meta = eff_result.meta if isinstance(getattr(eff_result, "meta", None), dict) and eff_result.meta else meta
                    stop_reason = classify_attempt_outcome(
                        result=eff_result, has_proposals=bool(proposal_blocks),
                        react_stop_reason=getattr(react_outcome, "stop_reason", None), react_failed=False, meta=eff_meta,
                    )
                    parts_v2 = timeline.parts_for_storage(final_content=final_content)
                    if parts_v2:
                        coach["parts"], coach["parts_meta"] = parts_v2, timeline.summary_meta()
                    trace["stop_reason"] = stop_reason.value
                    completed_extra = {"sources": sources} if sources_updated else {}
                    await save("completed", status="completed", content=final_content, error=None, expires_at=None, **completed_extra)
                    if has_auto_retake and hooks.record_auto_retake_fn is not None:
                        turn["auto_retake_cards_count"], _ = await hooks.record_auto_retake_fn(
                            ports.build_tool_session_factory(), session_id=turn["row"].id, message_id=message_id,
                        )
                    return stop_reason

            can_retry = index == 0 and max_calls == 2 and per_call_cap >= 256 and fuse.remaining_wall_seconds() >= 5
            error = result.error if isinstance(result.error, dict) and result.error else {"kind": "invalid_response"}
            err_kind = str(error.get("kind") or "invalid_response")
            err_status = error.get("status")
            call["error"] = err_kind
            if err_status is not None:
                call["http_status"] = err_status
            if err_kind == "configuration" or (
                err_kind == "http" and isinstance(err_status, int) and 400 <= err_status < 500 and err_status != 408
            ):
                call["outcome"] = "failed"
            streamed_answer = "first_visible_body_ms" in call
            if streamed_answer:
                call["fallback_blocked"] = "answer_started"
            elif can_retry and alternate and hooks.transient_failure_fn(error, meta.get("stream_error")):
                next_msgs, next_allow, next_tools = fit(alternate, instruction, _candidate_cap(alternate), use_tools=tools_enabled_for_call)
                if next_allow >= 256:
                    selected, messages, allowance, selected_tools = alternate, next_msgs, next_allow, next_tools
                    tools_enabled_for_call = selected_tools is not None
                    retry_kind = "transport_failover"
                    trace["reason"] += "；首档未完成回复，切换到另一可用档位"
                    await save("escalating")
                    continue

            trace["error_kind"] = call["error"]
            err_code, err_ctx, err_retry = classify_llm_error(
                error, cfg=cfg, upstream_error=getattr(result, "upstream_error", None), stream_error=meta.get("stream_error"),
            )
            err_obj = build_error_object(err_code, lang=language, context=err_ctx, retry_after=err_retry, request_id=current_correlation_id())
            turn["coach"]["error_detail"] = err_obj
            attach_prompt_debug(
                trace, messages=messages, call_tools=call_tools, selected=selected, call=call,
                turn=turn, allowance=allowance, fit_meta=fit_meta, tools_fallback_used=tools_fallback_used,
                react_outcome=None,
            )
            fail_content = strip_dsml_markup(repair_draft or ("".join(fragments) if streamed_answer else ""))[0]
            finalize_study_trajectory(turn, final_text=fail_content, fallback_stop_reason=str(trace.get("error_kind") or "failed"))
            stop_reason = classify_attempt_outcome(
                result=result, tools_active=False, tools_fallback_used=True, context_shrink_used=True,
                first_visible_emitted=streamed_answer, react_stop_reason=getattr(react_outcome, "stop_reason", None),
                react_failed=react_outcome is not None, meta=meta,
            )
            parts_v2 = timeline.parts_for_storage(final_content=fail_content)
            if parts_v2:
                coach["parts"], coach["parts_meta"] = parts_v2, timeline.summary_meta()
            trace["stop_reason"] = stop_reason.value
            await save("failed", status="failed", content=fail_content, error=err_obj["message"], expires_at=None)
            return stop_reason
    except InterruptedError:
        trace["stop_reason"] = TurnStopReason.CANCELLED_BY_LEASE.value
        raise
    return TurnStopReason.UPSTREAM_ERROR


__all__ = ["TurnDomainHooks", "run_turn"]
