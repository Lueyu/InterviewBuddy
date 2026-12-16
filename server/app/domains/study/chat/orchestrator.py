"""伴学双轨制生成主控：模型档位选择、工具拒绝降级、D6 缩容重试、产物修复与并发准入。"""
from __future__ import annotations
import asyncio
import logging
import sys
import time
from contextlib import suppress
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.platform.i18n.generation import generation_message
from app.platform.i18n.core import Locale
from app.platform.i18n.core import message as localized_message
from app.models.study_chat import StudyMessage
from app.ai.telemetry.http_middleware import bind_correlation_context, current_correlation_id, current_trace_id
from app.platform.errors import build_error_object, classify_llm_error
from app.ai.llm.adapter import LLMCallResult, is_context_length_result
from app.ai.llm.stream import strip_dsml_markup
from app.domains.study.chat.capacity import generation_event
from app.domains.study.routing_policy import transient_failure, tutoring_profiles
from app.domains.study.chat.channels import _messages_tokens, execution_slots, fit_messages
from app.domains.study.chat.prompt_composer import attempt_deadline, resolve_turn_tool_gating
from app.domains.study.chat.tool_fit import attach_prompt_debug, fit_candidate_with_tools, new_fit_meta
from app.domains.study.chat.streaming import execute_study_react_turn, record_call_telemetry, run_stream_attempt
from app.domains.study.chat.visual_dedup import (
    _VISUAL_PRIORITY,
    _dedup_and_order_blocks,
    _normalize_block_title,
    _recover_block_summary_prose,
    assemble_study_blocks_and_prose,
    filter_non_visual_tools,
)

def _pkg():
    return sys.modules[__package__]

async def _generate(turn, settings, deadline, trace, save, fail, language: Locale):
    """Run the selected profile and at most one pre-publication retry."""
    from app.ai.harness.loop.trajectory import finalize_study_trajectory, record_study_step0
    from app.ai.harness.tools import AGENT_TOOLS_VERSION
    from app.domains.study.blocks import TEXT_ONLY, extract_blocks, teaching_diagram_fallback
    from app.domains.study.teaching_tools import MAX_VISUAL_BLOCKS
    timing = trace["latency"]
    from app.domains.study.chat.turn_model_config import resolve_turn_runtime_prefs

    base = await _pkg().resolve_turn_llm_config(_pkg(), turn, deadline)
    rt_prefs = await resolve_turn_runtime_prefs(_pkg(), turn, settings)
    budget = max(0, min(int(rt_prefs.get("effective_max_output_tokens") or settings.study_output_budget), 64000))
    rt_thinking = rt_prefs.get("thinking_mode")
    if rt_thinking in ("enabled", "disabled"):
        base = {**base, "thinking_override": rt_thinking}
    if rt_prefs.get("override_active"):
        trace["llm_runtime"] = {k: rt_prefs.get(k) for k in ("thinking_mode", "output_budget_preset", "effective_max_output_tokens")}
    mode = turn["mode"]
    intent = turn["intent"]
    artifact = turn["artifact"]
    question = turn["question"]
    sources = turn["sources"]
    prior = turn["prior"]
    coach = turn["coach"]
    request_data = turn["request_data"]
    output_language = generation_message("study_chat.output_language", language)
    instruction = f"{turn['instruction']}\n\n{output_language}"
    proactive_diagram = turn["proactive_diagram"]
    message_id = turn["message_id"]
    attempt = turn["attempt"]
    profiles, skipped = tutoring_profiles(base, settings, mode, intent)
    trace.update(profile_skips=skipped, max_output_tokens=budget)

    text_only_request = bool(TEXT_ONLY.search(question))
    clarification_active, _is_grill_active, allow_native_tools = resolve_turn_tool_gating(turn, question)

    fit_meta = new_fit_meta()

    def fit(
        candidate,
        system,
        remaining_budget,
        *,
        use_tools: bool = allow_native_tools,
        shrink_ratio: float | None = None,
        target_prompt_limit: int | None = None,
    ):
        return fit_candidate_with_tools(
            candidate,
            system,
            remaining_budget,
            turn=turn,
            request_data=request_data,
            question=question,
            coach=coach,
            artifact=artifact,
            proactive_diagram=proactive_diagram,
            text_only_request=text_only_request,
            language=language,
            use_tools=use_tools,
            fit_meta=fit_meta,
            shrink_ratio=shrink_ratio,
            target_prompt_limit=target_prompt_limit,
            tool_filter=filter_non_visual_tools if text_only_request else None,
            tool_filter_reason="text_only_visual_suppressed" if text_only_request else None,
            fit_messages_fn=fit_messages,
            messages_tokens_fn=_messages_tokens,
        )

    options = []
    for candidate in profiles:
        messages, allowance, active_tools = fit(candidate, instruction, budget)
        if allowance >= 128:
            options.append((candidate, messages, allowance, active_tools))
        else:
            skipped[candidate.tier] = "budget"
    if not options:
        timing["routing_finished_ms"] = round((time.monotonic() - turn["submitted_at"]) * 1000, 2)
        if profiles:
            await fail("budget", localized_message("study.error.budget"))
        elif "capability" in skipped.values():
            await fail("capability", localized_message("study.error.capability"))
        else:
            await fail("unavailable", localized_message("study.error.unavailable"))
        return

    selected, messages, allowance, selected_tools = options[0]
    alternate = next((candidate for candidate, _, _, _ in options[1:]
                      if candidate.identity != selected.identity and not (
                          settings.study_relay_same_upstream and candidate.config["model"] == selected.config["model"]
                      )), None)
    if len(options) > 1 and alternate is None:
        skipped[options[1][0].tier] = "same_endpoint_and_model"
    preferred = trace["preferred_tier"]
    if selected.tier != preferred:
        explanation = {
            "unavailable": "偏好档位未配置",
            "capability": "偏好档位缺少文本流式能力",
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
    repair_draft = None
    retry_kind = None
    tools_fallback_used = False
    context_shrink_used = False
    for index in range(max_calls):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        cfg = selected.config
        model = str(cfg["model"])[:200]
        missing = sorted(intent.specialties - selected.capabilities)
        adapter = _pkg().AgentAdapter()
        call = dict(provider=cfg["provider"], requested_model=model, reported_model=None,
                    usage=None, cost=None, outcome="unknown", attempt=attempt, generation=index + 1,
                    escalation=int(bool(index) and selected.tier == "strong" and trace["initial_tier"] == "flash"),
                    elapsed_ms=None, error=None, tier=selected.tier,
                    retry_kind=retry_kind, output_limit=allowance, capability_gaps=missing)
        if "thinking" in cfg:
            call["thinking_mode"] = cfg["thinking"]
        trace.update(tier=selected.tier, capabilities=sorted(selected.capabilities), capability_gaps=missing)
        if missing and not index and mode == "auto":
            trace["reason"] += "；配置中缺少本轮偏好的专长，使用可用档位尝试"
        trace["calls"].append(call)
        await save("generating", model=model, content="")
        remaining = attempt_deadline(deadline - time.monotonic(), max_calls, settings)
        if remaining <= 0:
            raise TimeoutError
        first_content_timeout = min(float(settings.study_first_content_timeout_seconds), remaining)
        call_tools = selected_tools if tools_enabled_for_call else None
        result, fragments = await run_stream_attempt(
            adapter, cfg, model, messages, allowance, call, remaining,
            first_content_timeout,
            turn=turn, artifact=artifact, message_id=message_id, attempt=attempt, trace=trace, save=save,
            tools=call_tools, tool_choice="auto" if call_tools else None,
            outer_deadline=deadline,
        )
        record_call_telemetry(trace, call, result)
        # If an upstream relay rejects OpenAI `tools` with HTTP 400/404/422 before emitting text,
        # preserve the failed call audit entry and fall back cleanly with a separate fb_call.
        if (
            not result.ok
            and call_tools is not None
            and not tools_fallback_used
            and "first_visible_body_ms" not in call
            and (result.error or {}).get("kind") == "http"
            and (result.error or {}).get("tools_rejected") is True
        ):
            call["error"] = (result.error or {}).get("kind", "http")
            call["http_status"] = (result.error or {}).get("status")
            call["outcome"] = "failed"
            tools_fallback_used = True
            tools_enabled_for_call = False
            selected_tools = None
            trace["visual_tools_fallback"] = "provider_rejected_tools"
            fb_messages, fb_allowance, _ = fit(selected, instruction, budget, use_tools=False)
            remaining_fb = attempt_deadline(deadline - time.monotonic(), max_calls, settings)
            if fb_allowance >= 128 and remaining_fb > 2.0:
                messages, allowance = fb_messages, fb_allowance
                call = dict(
                    provider=cfg["provider"], requested_model=model, reported_model=None,
                    usage=None, cost=None, outcome="unknown", attempt=attempt, generation=index + 1,
                    escalation=0, elapsed_ms=None, error=None, tier=selected.tier,
                    retry_kind="tools_fallback", output_limit=allowance, capability_gaps=missing,
                )
                if "thinking" in cfg:
                    call["thinking_mode"] = cfg["thinking"]
                trace["calls"].append(call)
                call_tools = None
                result, fragments = await run_stream_attempt(
                    adapter, cfg, model, messages, allowance, call, remaining_fb,
                    min(float(settings.study_first_content_timeout_seconds), remaining_fb),
                    turn=turn, artifact=artifact, message_id=message_id, attempt=attempt, trace=trace, save=save,
                    outer_deadline=deadline,
                )
                record_call_telemetry(trace, call, result)
        # D6: If provider rejects prompt due to context length before streaming visible text,
        # refit once with aggressive material/turn trimming while preserving Pinned Facts.
        if (
            not result.ok
            and not context_shrink_used
            and "first_visible_body_ms" not in call
            and is_context_length_result(result)
        ):
            before_tokens = _messages_tokens(
                messages,
                tools=call_tools,
                provider=cfg.get("provider"),
                model=cfg.get("model"),
            )
            shrunk_target = max(192, int(before_tokens * 0.55))
            shrunk_msgs, shrunk_allow, shrunk_tools = fit(
                selected,
                instruction,
                budget,
                use_tools=tools_enabled_for_call,
                shrink_ratio=0.55,
                target_prompt_limit=shrunk_target,
            )
            remaining_shrink = attempt_deadline(deadline - time.monotonic(), max_calls, settings)
            if shrunk_allow >= 128 and remaining_shrink > 2.0:
                call["error"] = (result.error or {}).get("kind", "http")
                if "status" in (result.error or {}):
                    call["http_status"] = result.error["status"]
                call["outcome"] = "failed"
                context_shrink_used = True
                after_tokens = _messages_tokens(
                    shrunk_msgs,
                    tools=shrunk_tools,
                    provider=cfg.get("provider"),
                    model=cfg.get("model"),
                )
                trace["context_shrink_retry"] = {
                    "triggered": True,
                    "before_tokens": before_tokens,
                    "after_tokens": after_tokens,
                }
                messages, allowance, selected_tools = shrunk_msgs, shrunk_allow, shrunk_tools
                tools_enabled_for_call = selected_tools is not None
                call_tools = selected_tools if tools_enabled_for_call else None
                sh_call = dict(
                    provider=cfg["provider"],
                    requested_model=model,
                    reported_model=None,
                    usage=None,
                    cost=None,
                    outcome="unknown",
                    attempt=attempt,
                    generation=index + 1,
                    escalation=0,
                    elapsed_ms=None,
                    error=None,
                    tier=selected.tier,
                    retry_kind="context_shrink",
                    output_limit=allowance,
                    capability_gaps=missing,
                )
                if "thinking" in cfg:
                    sh_call["thinking_mode"] = cfg["thinking"]
                trace["calls"].append(sh_call)
                call = sh_call
                result, fragments = await run_stream_attempt(
                    adapter, cfg, model, messages, allowance, call, remaining_shrink,
                    min(float(settings.study_first_content_timeout_seconds), remaining_shrink),
                    turn=turn, artifact=artifact, message_id=message_id, attempt=attempt, trace=trace, save=save,
                    tools=call_tools, tool_choice="auto" if call_tools else None,
                    outer_deadline=deadline,
                )
                record_call_telemetry(trace, call, result)
        trajectory_capture = record_study_step0(turn, messages=messages, tools=call_tools, result=result, model=model, provider=cfg.get("provider"))
        meta = result.meta or {}
        used = (result.usage or {}).get("completion_tokens")
        budget -= used if type(used) is int and used >= 0 else allowance
        has_tool_calls = bool(result.tool_calls)
        clean_initial_content, initial_dsml_stripped = strip_dsml_markup(result.content or "")
        has_content = bool(clean_initial_content.strip())
        if result.ok and (has_content or has_tool_calls):
            tool_blocks: list[dict] = []
            proposal_blocks: list[dict] = []
            tool_warnings: list[str] = []
            raw_text = clean_initial_content
            react_outcome = None

            if has_tool_calls:
                budget_ref = [budget]
                react_outcome, tool_blocks, proposal_blocks, tool_warnings, raw_text = await execute_study_react_turn(
                    turn=turn, result=result, messages=messages, call_tools=call_tools, sources=sources,
                    text_only_request=text_only_request, message_id=message_id, attempt=attempt, index=index,
                    selected=selected, cfg=cfg, model=model, allowance=allowance, missing=missing,
                    deadline=deadline, settings=settings, adapter=adapter, trace=trace, save=save, budget_ref=budget_ref, trajectory_capture=trajectory_capture,
                )
                budget = budget_ref[0]

            if tool_warnings:
                trace["visual_tool_warnings"] = tool_warnings
                logging.getLogger(__name__).warning(
                    "visual teaching tool validation warnings for message %s: %s", message_id, tool_warnings
                )

            raw_text, content, blocks = assemble_study_blocks_and_prose(
                raw_text=raw_text,
                sources=sources,
                tool_blocks=tool_blocks,
                proposal_blocks=proposal_blocks,
                text_only_request=text_only_request or clarification_active,
                max_blocks=MAX_VISUAL_BLOCKS,
                extract_blocks_fn=extract_blocks,
                strip_dsml_fn=strip_dsml_markup,
                trace=trace,
                initial_dsml_stripped=initial_dsml_stripped,
                meta=meta,
                react_outcome=react_outcome,
            )
            can_retry = index == 0 and max_calls == 2 and budget >= 256 and deadline - time.monotonic() >= 5
            react_failed = (
                react_outcome is not None
                and react_outcome.tool_calls_executed > 0
                and react_outcome.stop_reason in ("llm_error", "wall_time_exhausted")
                and not raw_text.strip()
            )
            if react_failed or (not content.strip() and not blocks and not proposal_blocks):
                # Propagate genuine ReAct synthesis failure (timeout/HTTP) for alternate failover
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
                if proactive_diagram and not clarification_active and not any(block['type'] == 'diagram' for block in blocks):
                    # The optional teaching example may supplement a plain answer.
                    # It must never stand in for an artifact or a failed tool, or evict a real block.
                    can_supplement = not (artifact or has_tool_calls or blocks) and content.strip()
                    fallback = teaching_diagram_fallback(question, language) if can_supplement else None
                    if fallback:
                        blocks = _dedup_and_order_blocks([fallback], [], max_blocks=MAX_VISUAL_BLOCKS)
                        trace['diagram_result'] = 'teaching_fallback'
                    else:
                        trace["diagram_result"] = "text_only"
                if artifact and not any(
                    block["type"] == artifact or (artifact == "demo" and block["type"] == "interactive_lab")
                    for block in blocks
                ):
                    call["error"] = "invalid_artifact"
                    repair_draft = content
                    if can_retry:
                        repair = generation_message("study_chat.artifact_repair", language)
                        repair_instruction = f"{turn['instruction']}\n{repair}\n\n{output_language}"
                        next_messages, next_allowance, next_tools = fit(
                            selected, repair_instruction, budget, use_tools=tools_enabled_for_call
                        )
                        if next_allowance >= 256:
                            call["saved_output"] = repair_draft[:16000]
                            instruction, messages, allowance, selected_tools = (
                                repair_instruction, next_messages, next_allowance, next_tools
                            )
                            retry_kind = "artifact_repair"
                            trace["reason"] += "；首版教学产物未通过校验，尝试修复一次"
                            await save("repairing")
                            continue
                    trace["error_kind"] = "invalid_artifact"
                    await save("failed", status="failed", content=strip_dsml_markup(repair_draft)[0],
                               error=localized_message("study.error.diagram"), expires_at=None)
                    return
                for block in blocks:
                    block["version_message_id"] = message_id
                    block["parent_message_id"] = coach.get("revision_of") or (prior.id if prior else None)
                coach["blocks"] = blocks
                has_auto_retake = any((b.get("type") or b.get("card_type")) == "coach_retake_card" and not b.get("force_retake") for b in blocks)
                if proposal_blocks:
                    coach["tool_proposals"] = proposal_blocks
                if react_outcome is not None and getattr(react_outcome, "memory_events", None):
                    coach["memory_events"] = list(react_outcome.memory_events)
                if react_outcome is not None and getattr(react_outcome, "project_import", None):
                    coach["project_import"] = dict(react_outcome.project_import)
                if react_outcome is not None and getattr(react_outcome, "config_cards", None):
                    coach["config_cards"] = list(react_outcome.config_cards)
                if react_outcome is not None and getattr(react_outcome, "client_effects", None):
                    coach["client_effects"] = list(react_outcome.client_effects)
                final_content = strip_dsml_markup(content)[0]
                turn["final_content"] = final_content
                finalize_study_trajectory(turn, final_text=final_content, react_outcome=react_outcome)
                attach_prompt_debug(
                    trace, messages=messages, call_tools=call_tools, selected=selected, call=call,
                    turn=turn, allowance=allowance, fit_meta=fit_meta,
                    tools_fallback_used=tools_fallback_used, react_outcome=react_outcome,
                )
                await save("completed", status="completed", content=final_content,
                           error=None, expires_at=None)
                if has_auto_retake:
                    from app.domains.study.coach_contract import record_persisted_auto_retake_card
                    turn["auto_retake_cards_count"], _ = await record_persisted_auto_retake_card(
                        _pkg().SessionLocal, session_id=turn["row"].id, message_id=message_id
                    )
                return
        can_retry = index == 0 and max_calls == 2 and budget >= 256 and deadline - time.monotonic() >= 5
        error = result.error or {"kind": "invalid_response"}
        call["error"] = error["kind"]
        if "status" in error:
            call["http_status"] = error["status"]
        if error["kind"] == "configuration" or (
            error["kind"] == "http" and 400 <= error["status"] < 500 and error["status"] != 408
        ):
            call["outcome"] = "failed"
        streamed_answer = "first_visible_body_ms" in call
        if streamed_answer:
            call["fallback_blocked"] = "answer_started"
        elif can_retry and alternate and transient_failure(error, meta.get("stream_error")):
            next_messages, next_allowance, next_tools = fit(
                alternate, instruction, budget, use_tools=tools_enabled_for_call
            )
            if next_allowance >= 256:
                selected, messages, allowance, selected_tools = alternate, next_messages, next_allowance, next_tools
                tools_enabled_for_call = selected_tools is not None
                retry_kind = "transport_failover"
                trace["reason"] += "；首档未完成回复，切换到另一可用档位"
                await save("escalating")
                continue
        trace["error_kind"] = call["error"]
        err_code, err_ctx, err_retry = classify_llm_error(
            error,
            cfg=cfg,
            upstream_error=getattr(result, "upstream_error", None),
            stream_error=meta.get("stream_error"),
        )
        err_obj = build_error_object(err_code, lang=language, context=err_ctx, retry_after=err_retry, request_id=current_correlation_id())
        turn["coach"]["error_detail"] = err_obj
        attach_prompt_debug(
            trace, messages=messages, call_tools=call_tools, selected=selected, call=call,
            turn=turn, allowance=allowance, fit_meta=fit_meta,
            tools_fallback_used=tools_fallback_used, react_outcome=None,
        )
        fail_content = strip_dsml_markup(repair_draft or ("".join(fragments) if streamed_answer else ""))[0]
        finalize_study_trajectory(turn, final_text=fail_content, fallback_stop_reason=str(trace.get("error_kind") or "failed"))
        await save("failed", status="failed", content=fail_content,
                   error=err_obj["message"], expires_at=None)
        return


async def _keep_generation_lease(message_id: int, attempt: int, stop_at: float):
    """Renew only this attempt, including when the provider is quiet."""
    while (started := time.monotonic()) < stop_at:
        remaining = stop_at - started
        extension = timedelta(seconds=min(remaining, _pkg().GENERATION_LEASE_SECONDS))
        try:
            async with asyncio.timeout(min(remaining, _pkg().GENERATION_HEARTBEAT_SECONDS)):
                if not await _pkg().publish(message_id, attempt, expires_at=func.statement_timestamp() + extension):
                    return
        except (SQLAlchemyError, TimeoutError) as exc:
            logging.getLogger(__name__).warning(
                "study lease renewal failed for message %s attempt %s (%s)", message_id, attempt, type(exc).__name__)
        await asyncio.sleep(max(0, started + _pkg().GENERATION_HEARTBEAT_SECONDS - time.monotonic()))


async def generate_reply(
    message_id: int,
    attempt: int,
    *,
    submitted_at=None,
    accepted_at=None,
    correlation_id: str | None = None,
    trace_id: str | None = None,
):
    current_task = asyncio.current_task()
    if current_task is not None:
        _pkg()._ACTIVE_GENERATIONS.add(current_task)
    try:
        async with _pkg().SessionLocal() as session:
            reply = await session.scalar(select(StudyMessage).where(
                StudyMessage.id == message_id, StudyMessage.attempt == attempt,
                StudyMessage.status == "generating", StudyMessage.expires_at > func.clock_timestamp(),
            ))
        if reply is None:
            return
        saved_trace = (reply.coach or {}).get("trace") or {}
        resolved_corr = correlation_id or saved_trace.get("correlation_id") or current_correlation_id()
        resolved_trace = trace_id if trace_id is not None else (saved_trace.get("trace_id") or current_trace_id())
        with bind_correlation_context(resolved_corr, resolved_trace):
            slots = execution_slots()
            remaining = (reply.expires_at - datetime.now(timezone.utc)).total_seconds()
            try:
                settings = _pkg().get_settings()
                if _pkg()._WAITING_GENERATIONS >= settings.study_generation_global_limit:
                    raise TimeoutError
                _pkg()._WAITING_GENERATIONS += 1
                try:
                    await asyncio.wait_for(slots.acquire(), min(settings.study_generation_wait_seconds, max(0, remaining)))
                finally:
                    _pkg()._WAITING_GENERATIONS -= 1
            except (TimeoutError, asyncio.CancelledError) as exc:
                coach = {**reply.coach, "trace": dict((reply.coach or {}).get("trace") or {})}
                cancelled = isinstance(exc, asyncio.CancelledError)
                trace = coach["trace"]
                trace.update(stage="interrupted" if cancelled else "failed", error_kind="cancelled" if cancelled else "capacity")
                generation_event(trace, "cancelled" if cancelled else "failed", attempt)
                with suppress(Exception):
                    async with asyncio.timeout(2):
                        await _pkg().publish(
                            message_id,
                            attempt,
                            coach=coach,
                            status="interrupted" if cancelled else "failed",
                            expires_at=None,
                            error=localized_message(
                                "study.error.interrupted" if cancelled else "study.error.failed",
                                coach.get("response_language", "zh-CN"),
                            ),
                        )
                if cancelled:
                    raise
                return
            try:
                await _pkg()._execute_reply(message_id, attempt, submitted_at=submitted_at, accepted_at=accepted_at)
            finally:
                slots.release()
    finally:
        if current_task is not None:
            _pkg()._ACTIVE_GENERATIONS.discard(current_task)

