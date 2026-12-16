"""伴学单次流式生成尝试（SSE 实时推送 + 脏草稿异步落库）与有界 ReAct 多轮续写执行器。"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
import time

from sqlalchemy import func, select

from app.ai.harness.loop import BoundedReActBudget, run_bounded_react_loop
from app.ai.harness.loop.budget_guard import make_db_turn_cancel_check
from app.ai.harness.tools import AgentToolContext
from app.ai.llm.adapter import LLMCallResult, is_context_length_result
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.stream import DsmlStreamFilter, strip_dsml_markup
from app.ai.memory.short_term import compact_react_messages_for_retry
from app.config import MAX_STUDY_TIMEOUT_SECONDS
from app.domains.study.chat.channels import STREAM_LIVE_PUSH_SECONDS, _messages_tokens
from app.models.study_chat import StudyMessage

def _pkg():
    return sys.modules[__package__]


_COMPLETE_STUDY_FENCE_RE = re.compile(
    r"(?:^|\r?\n)[ \t]*```study-blocks[ \t]*\r?\n[\s\S]*?\r?\n[ \t]*```[ \t]*"
)
_OPEN_STUDY_FENCE_RE = re.compile(
    r"(?:^|\r?\n)[ \t]*```study-blocks[ \t]*(?:\r?\n|$)"
)


def _visible_stream_text(raw_body: str) -> str:
    """Strip DSML markup and hide/strip study-blocks fences from live SSE/draft text."""
    if not raw_body:
        return ""
    text = strip_dsml_markup(raw_body)[0] if "DSML" in raw_body else raw_body
    for _ in range(4):
        match = _COMPLETE_STUDY_FENCE_RE.search(text)
        if not match:
            break
        before = text[: match.start()].rstrip()
        after = text[match.end() :].lstrip(" \t\r\n")
        if before and after:
            text = f"{before}\n\n{after}".rstrip()
        else:
            text = before or after.strip()
    fence = _OPEN_STUDY_FENCE_RE.search(text)
    if fence is not None:
        text = text[: fence.start()].rstrip()
    # Hold back an incomplete opening ```study-blocks header at the tail while streaming.
    last_nl = text.rfind("\n")
    tail_line_start = last_nl + 1 if last_nl >= 0 else 0
    tail = text[tail_line_start:].lstrip(" \t")
    if tail.startswith("`") and "```study-blocks".startswith(tail):
        text = text[: last_nl if last_nl >= 0 else 0].rstrip()
    return text

async def run_stream_attempt(
    adapter, cfg, model, messages, allowance, call, remaining,
    first_content_timeout, *, turn, artifact, message_id, attempt, trace, save,
    tools=None, tool_choice=None, outer_deadline: float | None = None, live_prefix: str = "",
):
        fragments = []
        reasoning_parts = []
        attempt_meta: dict = {}
        dsml_filter = DsmlStreamFilter()
        started = time.monotonic()
        if outer_deadline is not None and outer_deadline <= started:
            return LLMCallResult(ok=False, error={"kind": "timeout"}, meta=attempt_meta), []
        last_activity_at = started
        last_db_check = started
        outer_remaining = (
            max(1.0, outer_deadline - started)
            if outer_deadline is not None
            else float(remaining) + 120.0
        )
        extended_cap = max(
            1.0,
            min(outer_remaining, float(remaining) + 120.0, float(MAX_STUDY_TIMEOUT_SECONDS)),
        )
        hard_deadline = started + extended_cap
        idle_grace = min(30.0, max(0.05, float(remaining)))
        last_publish = last_push = float("-inf")
        dirty_draft: list[str | None] = [None]
        flush_signal = asyncio.Event()
        flush_stopped = False
        flusher_interrupted = False
        operation: asyncio.Task | None = None

        def _merged_visible() -> str:
            vis = "" if artifact else _visible_stream_text("".join(fragments))
            if not artifact and live_prefix:
                if vis and live_prefix[:80] not in vis:
                    return f"{live_prefix}\n\n{vis}"
                return vis or live_prefix
            return vis

        def live_snapshot():
            return {"id": message_id, "status": "generating", "content": _merged_visible(),
                    "model": model, "attempt": attempt, "error": None, "stage": "generating",
                    "reasoning": "".join(reasoning_parts) or None}

        def push_live(now):
            nonlocal last_push
            if now - last_push >= STREAM_LIVE_PUSH_SECONDS:
                _pkg()._publish_live(message_id, live_snapshot())
                last_push = now

        async def _draft_flusher():
            nonlocal last_publish, flusher_interrupted
            while not flush_stopped:
                await flush_signal.wait()
                flush_signal.clear()
                if flush_stopped:
                    break
                wait_for = _pkg().STREAM_POLL_SECONDS - (time.monotonic() - last_publish)
                if wait_for > 0:
                    try:
                        await asyncio.sleep(wait_for)
                    except asyncio.CancelledError:
                        break
                    if flush_stopped:
                        break
                snapshot = dirty_draft[0]
                if snapshot is None:
                    continue
                dirty_draft[0] = None
                try:
                    await save("generating", content=snapshot)
                    last_publish = time.monotonic()
                except InterruptedError:
                    flusher_interrupted = True
                    if operation is not None and not operation.done():
                        operation.cancel()
                    return
                except Exception:
                    logging.getLogger(__name__).warning("study draft flush skipped for message %s", message_id)

        async def partial(text):
            nonlocal last_publish, last_push, last_activity_at
            last_activity_at = time.monotonic()
            cleaned_chunk = dsml_filter.feed(text)
            if not cleaned_chunk:
                return
            fragments.append(cleaned_chunk)
            if artifact:
                return
            now = time.monotonic()
            visible = _merged_visible()
            first_body = False
            if "first_visible_body_ms" not in call and visible.strip():
                first_body = True
            if first_body:
                call["first_visible_body_ms"] = round((now - started) * 1000, 2)
                timing = trace["latency"]
                timing.setdefault("first_visible_body_ms", round((now - turn["submitted_at"]) * 1000, 2))
                timing.setdefault("body_release_stage", "stream")
                _pkg()._publish_live(message_id, live_snapshot())
                last_push = now
                await save("generating", content=visible)
                last_publish = time.monotonic()
            else:
                push_live(now)
                if "first_visible_body_ms" in call:
                    dirty_draft[0] = visible
                    flush_signal.set()

        async def thinking(text):
            nonlocal last_activity_at
            # Reasoning 只用于实时展示, 不落库、不进 trace, 进程重启后由数据库最终状态收敛。
            last_activity_at = time.monotonic()
            reasoning_parts.append(text)
            push_live(last_activity_at)

        call["provider_start_ms"] = round((started - turn["submitted_at"]) * 1000, 2)
        trace["latency"].setdefault("provider_start_ms", call["provider_start_ms"])
        prefix_key = f"cp:study:{turn['row'].workspace_id}:{turn['row'].id}"
        flusher_task = asyncio.create_task(_draft_flusher())
        operation = asyncio.create_task(
            adapter.complete(
                messages,
                cfg={**cfg, "output_limit": allowance, "report_usage": True},
                tools=tools,
                tool_choice=tool_choice,
                stream=True,
                on_content=partial,
                on_reasoning=thinking,
                timeout=remaining,
                total_timeout=extended_cap,
                first_content_timeout=first_content_timeout,
                billing_scope=BillingScope(turn["row"].workspace_id, f"study_message:{message_id}:attempt:{attempt}"),
                meta_sink=attempt_meta,
                prompt_cache_key=prefix_key,
            )
        )
        timed_out = False
        try:
            while not operation.done():
                now = time.monotonic()
                if now >= hard_deadline:
                    raise TimeoutError
                if (now - started) >= float(remaining) and (now - last_activity_at) >= idle_grace:
                    raise TimeoutError
                wait_slice = min(1.0, max(0.01, hard_deadline - now))
                if (now - started) < float(remaining):
                    wait_slice = min(wait_slice, max(0.01, float(remaining) - (now - started)))
                else:
                    wait_slice = min(wait_slice, max(0.01, idle_grace - (now - last_activity_at)))
                done, _ = await asyncio.wait({operation}, timeout=wait_slice)
                if not done:
                    now = time.monotonic()
                    if now >= hard_deadline:
                        raise TimeoutError
                    if (now - started) >= float(remaining) and (now - last_activity_at) >= idle_grace:
                        raise TimeoutError
                    if (now - last_db_check) >= 1.0:
                        last_db_check = now
                        async with _pkg().SessionLocal() as checking:
                            active = await checking.scalar(select(StudyMessage.id).where(StudyMessage.id == message_id,
                                StudyMessage.status == "generating", StudyMessage.attempt == attempt,
                                StudyMessage.expires_at > func.now()))
                        if not active:
                            raise InterruptedError
            if flusher_interrupted:
                raise InterruptedError
            result = operation.result()
        except asyncio.CancelledError:
            if flusher_interrupted:
                raise InterruptedError from None
            raise
        except BudgetPolicyError as exc:
            exc_meta = getattr(exc, "request_meta", None) or attempt_meta
            call.update(error=exc.code, billing_phase=exc.phase,
                        billing_call_id=exc.billing_call_id or exc_meta.get("billing_call_id"),
                        usage=getattr(exc, "usage", None), cost=None, cost_basis="unknown",
                        outcome="denied" if exc.phase == "admission" else "unknown")
            raise
        except TimeoutError:
            result = None
            timed_out = True
        finally:
            ended = time.monotonic()
            call["elapsed_ms"] = int((ended - started) * 1000)
            call["provider_end_ms"] = round((ended - turn["submitted_at"]) * 1000, 2)
            if not operation.done():
                operation.cancel()
                await asyncio.gather(operation, return_exceptions=True)
            flush_stopped = True
            flush_signal.set()
            flusher_task.cancel()
            await asyncio.gather(flusher_task, return_exceptions=True)
        if flusher_interrupted:
            raise InterruptedError
        tail_chunk = dsml_filter.flush()
        if tail_chunk:
            fragments.append(tail_chunk)
        if dsml_filter.stripped:
            attempt_meta["dsml_stripped"] = True
            if result is not None and isinstance(getattr(result, "meta", None), dict):
                result.meta.setdefault("dsml_stripped", True)
        if timed_out or result is None:
            # Adapter cancellation cleanup records cancellation; the outer deadline owns the reason.
            result = LLMCallResult(ok=False, error={"kind": "timeout"}, meta=attempt_meta)
        else:
            from app.domains.study.chat.capacity import salvage_truncated_stream_result

            row_ctx = getattr(turn.get("row"), "context", None)
            turn_lang = (
                turn.get("language")
                or (row_ctx.get("language") if isinstance(row_ctx, dict) else None)
                or "zh-CN"
            )
            result = salvage_truncated_stream_result(
                result,
                fragments,
                artifact=artifact,
                language=str(turn_lang),
            )
        return result, fragments

def record_call_telemetry(trace_dict: dict, target_call: dict, res: LLMCallResult) -> None:
        res_meta = res.meta or {}
        target_call.update(
            cost=res_meta.get("cost_cny"),
            cost_basis=res_meta.get("cost_basis", "unknown"),
            billing_call_id=res_meta.get("billing_call_id"),
            usage=res.usage,
            reported_model=res_meta.get("reported_model"),
            first_reasoning_ms=res_meta.get("first_reasoning_ms"),
            first_token_ms=res_meta.get("first_content_ms"),
            first_nonwhitespace_content_ms=res_meta.get("first_nonwhitespace_content_ms"),
            cached_tokens=res_meta.get("cached_tokens", 0),
            cache_creation_tokens=res_meta.get("cache_creation_tokens", 0),
            cache_hit_rate=res_meta.get("cache_hit_rate"),
            cache_savings_cny=res_meta.get("cache_savings_cny"),
            cache_control_applied=bool(res_meta.get("cache_control_applied")),
            finish_reason=res.finish_reason,
            error_kind=(res.error or {}).get("kind") if isinstance(res.error, dict) else None,
        )
        calls_list = trace_dict.get("calls") or []
        prompt_sum = sum(int(((c.get("usage") or {}).get("prompt_tokens")) or 0) for c in calls_list)
        cached_sum = sum(int(c.get("cached_tokens") or 0) for c in calls_list)
        savings_sum = round(sum(float(c.get("cache_savings_cny") or 0.0) for c in calls_list), 9)
        trace_dict["prefix_cache"] = {
            "prompt_tokens": prompt_sum,
            "cached_tokens": cached_sum,
            "cache_hit_rate": round(cached_sum / prompt_sum, 4) if prompt_sum > 0 else None,
            "cache_savings_cny": savings_sum,
        }

async def execute_study_react_turn(
    *, turn, result, messages, call_tools, sources, text_only_request, message_id, attempt,
    index, selected, cfg, model, allowance, missing, deadline, settings, adapter, trace, save, budget_ref: list[int],
    trajectory_capture=None,
):
    artifact = turn["artifact"]
    raw_skill_ids = (turn.get("request_data") or {}).get("skill_ids") or []
    p_meta = (turn.get("coach") or {}).get("_principal") if isinstance(turn.get("coach"), dict) else None
    p_dict = p_meta if isinstance(p_meta, dict) else {}
    tool_ctx = AgentToolContext(
        workspace_id=turn["row"].workspace_id, session_id=turn["row"].id, message_id=message_id,
        project_id=turn.get("project_id"),
        pack_id=turn.get("pack_id"),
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

    turn_cancel_check = make_db_turn_cancel_check(
        getattr(_pkg(), "SessionLocal", None), message_id=message_id, attempt=attempt,
    )

    async def _react_llm_caller(react_messages, react_tools, react_tool_choice, round_no):
        if await turn_cancel_check():
            raise InterruptedError
        rem_follow = deadline - time.monotonic()
        if budget_ref[0] < 128 or rem_follow < 3.0 or rem_follow <= 0.0:
            return LLMCallResult(ok=False, error={"kind": "budget_or_deadline_exhausted"})
        fu_prompt_tokens = _messages_tokens(
            react_messages,
            tools=react_tools,
            provider=cfg.get("provider"),
            model=cfg.get("model"),
        )
        fu_available = selected.context - fu_prompt_tokens - 64
        fu_output = min(budget_ref[0], fu_available, selected.output_tokens)
        if fu_output < 128:
            return LLMCallResult(ok=False, error={"kind": "context_budget_exhausted"})
        fu_call = dict(
            provider=cfg["provider"], requested_model=model, reported_model=None,
            usage=None, cost=None, outcome="unknown", attempt=attempt, generation=index + 1,
            escalation=0, elapsed_ms=None, error=None, tier=selected.tier,
            retry_kind="tool_followup" if round_no == 1 else f"react_round_{round_no + 1}",
            output_limit=fu_output, capability_gaps=missing,
        )
        if "thinking" in cfg:
            fu_call["thinking_mode"] = cfg["thinking"]
        trace["calls"].append(fu_call)
        stream_prefix = "\n\n".join(prior_visual_stream) if prior_visual_stream else ""
        fu_result, _fu_frags = await run_stream_attempt(
            adapter, cfg, model, react_messages, fu_output, fu_call,
            min(rem_follow, float(settings.study_attempt_timeout_seconds)),
            min(float(settings.study_first_content_timeout_seconds), rem_follow),
            turn=turn, artifact=artifact, message_id=message_id, attempt=attempt, trace=trace, save=save,
            tools=react_tools,
            tool_choice=react_tool_choice if react_tools else None,
            outer_deadline=deadline,
            live_prefix=stream_prefix,
        )
        record_call_telemetry(trace, fu_call, fu_result)
        if not fu_result.ok and is_context_length_result(fu_result) and (deadline - time.monotonic()) > 2.0:
            fu_call["error"] = (fu_result.error or {}).get("kind", "http")
            if "status" in (fu_result.error or {}):
                fu_call["http_status"] = fu_result.error["status"]
            fu_call["outcome"] = "failed"
            shrunk_react = compact_react_messages_for_retry(react_messages)
            sh_fu_tokens = _messages_tokens(
                shrunk_react,
                tools=react_tools,
                provider=cfg.get("provider"),
                model=cfg.get("model"),
            )
            sh_fu_output = min(budget_ref[0], selected.context - sh_fu_tokens - 64, selected.output_tokens)
            if sh_fu_output >= 128:
                fu_call = dict(
                    provider=cfg["provider"], requested_model=model, reported_model=None,
                    usage=None, cost=None, outcome="unknown", attempt=attempt, generation=index + 1,
                    escalation=0, elapsed_ms=None, error=None, tier=selected.tier,
                    retry_kind="context_shrink",
                    output_limit=sh_fu_output, capability_gaps=missing,
                )
                if "thinking" in cfg:
                    fu_call["thinking_mode"] = cfg["thinking"]
                trace["calls"].append(fu_call)
                trace.setdefault("context_shrink_retry", {})["react_round"] = round_no
                rem_shrink = deadline - time.monotonic()
                if rem_shrink <= 0.0 or await turn_cancel_check():
                    return LLMCallResult(ok=False, error={"kind": "budget_or_deadline_exhausted"})
                fu_result, _fu_frags = await run_stream_attempt(
                    adapter, cfg, model, shrunk_react, sh_fu_output, fu_call,
                    min(rem_shrink, float(settings.study_attempt_timeout_seconds)),
                    min(float(settings.study_first_content_timeout_seconds), rem_shrink),
                    turn=turn, artifact=artifact, message_id=message_id, attempt=attempt, trace=trace, save=save,
                    tools=react_tools,
                    tool_choice=react_tool_choice if react_tools else None,
                    outer_deadline=deadline,
                    live_prefix=stream_prefix,
                )
                record_call_telemetry(trace, fu_call, fu_result)
                fu_output = sh_fu_output
        fu_used = (fu_result.usage or {}).get("completion_tokens")
        budget_ref[0] -= fu_used if type(fu_used) is int and fu_used >= 0 else fu_output
        clean_fu_content, _ = strip_dsml_markup(fu_result.content or "")
        vis_fu_content = _visible_stream_text(clean_fu_content)
        if vis_fu_content:
            if prior_visual_stream and prior_visual_stream[-1][:80] not in vis_fu_content:
                live_content_state[0] = "\n\n".join([*prior_visual_stream, vis_fu_content])
            else:
                live_content_state[0] = vis_fu_content
            if fu_result.tool_calls and all(tc.name == "render_visual" or tc.name.startswith("render_") for tc in fu_result.tool_calls):
                if vis_fu_content.strip():
                    prior_visual_stream.append(vis_fu_content.strip())
        if fu_result.ok and (bool(clean_fu_content.strip()) or bool(fu_result.tool_calls)):
            fu_call["outcome"] = "completed"
        else:
            fu_err = fu_result.error or {"kind": "followup_empty"}
            fu_call["error"] = fu_err.get("kind", "followup_empty")
            if "status" in fu_err:
                fu_call["http_status"] = fu_err["status"]
            fu_call["outcome"] = "failed"
        return fu_result

    base_react_budget = BoundedReActBudget(
        max_rounds=10,
        max_tool_calls=24,
        max_total_tokens=max(48_000, min(128_000, selected.context)),
        per_tool_timeout_seconds=20.0,
        min_remaining_wall_seconds=3.0,
        max_same_tool_calls_per_turn=8,
        max_web_search_calls_per_turn=int(getattr(settings, "web_search_max_calls_per_turn", 2) or 2),
        max_visual_schema_retries=2,
    )
    try:
        from app.ai.rsi.overrides import resolve_react_budget

        effective_react_budget, _ = resolve_react_budget(
            base_react_budget,
            workspace_id=tool_ctx.workspace_id,
        )
    except Exception:
        effective_react_budget = base_react_budget

    live_tool_steps: list[dict] = []
    live_content_state = [_visible_stream_text(strip_dsml_markup(result.content or "")[0])]
    has_visual_initial = bool(result.tool_calls) and all(tc.name == "render_visual" or tc.name.startswith("render_") for tc in result.tool_calls)
    prior_visual_stream = [live_content_state[0].strip()] if (has_visual_initial and live_content_state[0].strip()) else []

    def _publish_tool_step(step_rec) -> None:
        live_tool_steps.append(
            {
                "tool": step_rec.tool_name,
                "status": step_rec.status,
                "round": step_rec.round_no,
                "elapsed_ms": step_rec.elapsed_ms,
            }
        )
        streams = getattr(_pkg(), "_STREAMS", None)
        channel = streams.get(message_id) if isinstance(streams, dict) else None
        prev = channel.latest if channel is not None else None
        preserved_content = live_content_state[0]
        preserved_reasoning = None
        if isinstance(prev, dict) and prev.get("attempt") == attempt:
            if isinstance(prev.get("content"), str) and prev["content"]:
                preserved_content = _visible_stream_text(strip_dsml_markup(prev["content"])[0])
                live_content_state[0] = preserved_content
            preserved_reasoning = prev.get("reasoning")
        _pkg()._publish_live(
            message_id,
            {
                "id": message_id,
                "status": "generating",
                "content": preserved_content,
                "model": model,
                "attempt": attempt,
                "error": None,
                "stage": "generating",
                "reasoning": preserved_reasoning,
                "tool_steps": list(live_tool_steps),
            },
        )

    react_outcome = await run_bounded_react_loop(
        initial_result=result,
        base_messages=messages,
        tools=call_tools,
        llm_caller=_react_llm_caller,
        session_factory=_pkg().SessionLocal,
        ctx=tool_ctx,
        sources=sources,
        allow_visual_tools=not text_only_request,
        budget=effective_react_budget,
        wall_deadline=deadline,
        cancel_check=turn_cancel_check,
        on_step=_publish_tool_step,
        trajectory_capture=trajectory_capture,
    )
    if react_outcome.stop_reason == "cancelled":
        raise InterruptedError
    tool_blocks = [] if text_only_request else react_outcome.visual_blocks
    proposal_blocks = react_outcome.proposal_blocks
    tool_warnings = react_outcome.visual_warnings
    raw_text = react_outcome.final_text
    trace["agent_react"] = {
        "rounds_used": react_outcome.rounds_used,
        "tool_calls_executed": react_outcome.tool_calls_executed,
        "non_visual_tool_calls_executed": react_outcome.non_visual_tool_calls_executed,
        "total_tokens_used": react_outcome.total_tokens_used,
        "stop_reason": react_outcome.stop_reason,
        "steps": [
            {
                "round": s.round_no,
                "tool": s.tool_name,
                "side_effect_level": s.side_effect_level,
                "status": s.status,
                "elapsed_ms": s.elapsed_ms,
                "truncated": s.truncated,
                "error_code": s.error_code,
            }
            for s in react_outcome.steps
        ],
    }
    return react_outcome, tool_blocks, proposal_blocks, tool_warnings, raw_text
