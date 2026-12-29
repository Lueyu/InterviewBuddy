"""Parallel OpenAI-compatible ReAct tool-calling loop with outer safety fuse."""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from typing import Any

import httpx

from interviewbuddy_cli.local_agent_llm import (
    _EDGE_TOOL_OBSERVATION_CHARS,
    _MAX_TOOL_OBSERVATION_CHARS,
    _TOOL_TIMEOUT_SECONDS,
    AgentBudgetFuse,
    LocalLlmCaller,
    LocalLlmResponse,
    LocalLlmToolCall,
    _compact_messages_if_needed,
    _extract_json_object,
    _format_observation,
    _resolve_caller,
    _summarize_tool_call,
    _visible_source_slices,
    _visible_structure,
)
from interviewbuddy_cli.local_agent_tools import (
    LOCAL_TOOL_REGISTRY,
    LocalAgentContext,
    execute_local_tool,
)
from interviewbuddy_cli.privacy_guard import scrub_outbound_payload
from interviewbuddy_cli.research_sources import ResearchSources


async def run_local_react_loop(
    ctx: LocalAgentContext,
    *,
    system_prompt: str,
    user_prompt: str,
    tool_names: Sequence[str],
    max_steps: int | None = 8,
    llm_caller: LocalLlmCaller | None = None,
    llm_http_client: httpx.Client | None = None,
    max_tokens: int = 8192,
    require_json_final: bool = False,
    repair_schema_hint: str | None = None,
    research_sources: ResearchSources | None = None,
    budget_fuse: AgentBudgetFuse | None = None,
    agent_label: str = "主代理",
    is_subagent: bool = False,
    max_observation_chars: int | None = None,
) -> dict[str, Any]:
    """Execute a real parallel OpenAI-compatible ReAct tool-calling loop with outer safety fuse."""
    t0 = time.perf_counter()
    allowed_specs = [LOCAL_TOOL_REGISTRY[n] for n in tool_names if n in LOCAL_TOOL_REGISTRY]
    openai_tools = [spec.to_openai_tool() for spec in allowed_specs]
    allowed_set = {spec.name for spec in allowed_specs}
    fuse = budget_fuse

    caller, resolved_model = _resolve_caller(
        ctx.ib_home,
        llm_caller=llm_caller,
        http_client=llm_http_client,
        max_tokens=max_tokens,
    )
    if caller is None:
        return {
            "ok": False,
            "generation_mode": "degraded_no_llm",
            "degraded": True,
            "llm_calls": 0,
            "tokens_used": 0,
            "model": "",
            "steps": 0,
            "actions_taken": [],
            "trace": [],
            "answer": "",
            "parsed_json": None,
            "error": "NO_LOCAL_BYOK_KEY",
            "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
        }

    async def _emit(stage: str, detail: str, extra: Mapping[str, Any] | None = None) -> None:
        if ctx.progress_callback is None:
            return
        payload: dict[str, Any] = {
            "stage": stage,
            "detail": detail,
            "agent": agent_label,
            **(fuse.telemetry() if fuse is not None else {}),
            **(dict(extra) if extra else {}),
        }
        with suppress(Exception):
            await ctx.progress_callback(payload)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    llm_calls = 0
    tokens_used = 0
    actions_taken: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    final_answer = ""
    last_model = resolved_model or ""
    seen_call_counts: dict[str, int] = {}
    stall_rounds = 0
    consecutive_plan_only_rounds = 0
    active_plan: dict[str, Any] | None = None
    latest_plan_msg_idx: int | None = None
    step_count = 0
    partial = False
    fuse_reason: str | None = None
    # When outer `budget_fuse` governs termination, do not impose an arbitrary tiny turn cap.
    step_ceiling = int(max_steps) if max_steps is not None else 200

    while step_count < max(1, step_ceiling):
        if fuse is not None:
            hit = fuse.exhausted_reason(is_subagent=is_subagent)
            if hit is not None:
                partial = True
                fuse_reason = hit
                await _emit("finalizing", f"[{agent_label}] 触及安全预算（{hit}），正在基于已获取证据优雅收口")
                break

        step_count += 1
        _compact_messages_if_needed(messages, keep_indices=({latest_plan_msg_idx} if latest_plan_msg_idx is not None else None))
        force_final_turn = (max_steps is not None and step_count >= step_ceiling)
        use_tools = [] if force_final_turn else openai_tools

        if step_count == 1:
            await _emit("exploring", f"[{agent_label}] 正在制定探索策略…", {"step": step_count})

        call_timeout = 120.0
        if fuse is not None:
            call_timeout = max(15.0, min(120.0, fuse.remaining_seconds() + 10.0))
        try:
            resp = await asyncio.wait_for(caller(messages, use_tools), timeout=call_timeout)
        except asyncio.TimeoutError:
            resp = LocalLlmResponse(ok=False, model=last_model, error=f"LLM call timed out after {call_timeout:.0f}s")

        if not resp.ok:
            # If we already collected real grounded slices, gracefully finalize instead of losing everything
            if llm_calls > 0 and fuse is not None and fuse.files_read:
                partial = True
                fuse_reason = "llm_error_partial"
                break
            return {
                "ok": False,
                "generation_mode": "degraded_no_llm" if llm_calls == 0 else "llm_react_error",
                "degraded": llm_calls == 0,
                "llm_calls": fuse.llm_calls if fuse is not None else llm_calls,
                "tokens_used": fuse.tokens_used if fuse is not None else tokens_used,
                "model": resp.model or last_model,
                "steps": step_count,
                "actions_taken": actions_taken,
                "trace": trace,
                "answer": final_answer,
                "parsed_json": None,
                "error": resp.error or "LLM call failed",
                "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
            }

        llm_calls += 1
        call_tokens = max(0, int(resp.tokens_used))
        tokens_used += call_tokens
        if fuse is not None:
            fuse.llm_calls += 1
            fuse.tokens_used += call_tokens
        if resp.model:
            last_model = resp.model

        if not resp.tool_calls:
            final_answer = resp.content.strip()
            trace.append({"step": step_count, "type": "final"})
            if research_sources is None:
                trace[-1]["content_preview"] = final_answer[:300]
            break

        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": resp.content or "",
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": json.dumps(tc.arguments, ensure_ascii=False)},
                }
                for tc in resp.tool_calls
            ],
        }
        messages.append(assistant_msg)

        summaries = [_summarize_tool_call(tc) for tc in resp.tool_calls[:4]]
        more = f" 等 {len(resp.tool_calls)} 项" if len(resp.tool_calls) > 4 else ""
        await _emit(
            "exploring",
            f"[{agent_label}] {'并发' if len(resp.tool_calls) > 1 else ''}{'、'.join(summaries)}{more}",
            {"step": step_count, "tool_count": len(resp.tool_calls), "model": last_model},
        )

        # Prepare per-call execution descriptors before launching concurrently via asyncio.gather
        call_plans: list[tuple[LocalLlmToolCall, str | None]] = []
        for tc in resp.tool_calls:
            sig = f"{tc.name}:{json.dumps(tc.arguments, ensure_ascii=False, sort_keys=True)}"
            seen_call_counts[sig] = seen_call_counts.get(sig, 0) + 1
            if tc.name not in allowed_set:
                call_plans.append((tc, "TOOL_NOT_ALLOWED_IN_MODE"))
            elif seen_call_counts[sig] >= 2:
                call_plans.append((tc, "DUPLICATE_CALL_GUARD"))
            else:
                call_plans.append((tc, None))

        async def _exec_one(tc: LocalLlmToolCall, block_code: str | None) -> dict[str, Any]:
            if block_code == "TOOL_NOT_ALLOWED_IN_MODE":
                return {
                    "ok": False,
                    "error_code": "TOOL_NOT_ALLOWED_IN_MODE",
                    "message": f"Tool {tc.name!r} is not available in this agent mode.",
                }
            if block_code == "DUPLICATE_CALL_GUARD":
                return {
                    "ok": False,
                    "error_code": "DUPLICATE_CALL_GUARD",
                    "message": "Duplicate identical tool call detected; analyze previous output or move to a different file/step.",
                }
            if tc.name == "explore_subagent":
                t_limit = max(10.0, fuse.remaining_seconds()) if fuse is not None else 300.0
            else:
                base_t = fuse.tool_timeout_seconds if fuse is not None else _TOOL_TIMEOUT_SECONDS
                t_limit = min(base_t, max(5.0, fuse.remaining_seconds())) if fuse is not None else base_t
            try:
                return await asyncio.wait_for(execute_local_tool(ctx, tc.name, tc.arguments), timeout=t_limit)
            except asyncio.TimeoutError:
                return {
                    "ok": False,
                    "error_code": "TOOL_TIMEOUT",
                    "message": f"Tool `{tc.name}` timed out after {t_limit:.0f}s; narrow path_prefix or move on.",
                }
            except Exception as exc:
                return {
                    "ok": False,
                    "error_code": "LOCAL_TOOL_EXECUTION_ERROR",
                    "message": scrub_outbound_payload(f"{type(exc).__name__}: {str(exc)[:260]}"),
                }

        raw_results = await asyncio.gather(*(_exec_one(tc, bc) for tc, bc in call_plans), return_exceptions=True)
        results = [
            (
                item
                if isinstance(item, Mapping)
                else {
                    "ok": False,
                    "error_code": "LOCAL_TOOL_EXECUTION_ERROR",
                    "message": scrub_outbound_payload(f"{type(item).__name__}: {str(item)[:260]}"),
                }
            )
            for item in raw_results
        ]

        made_progress = False
        round_plan_changed = False
        round_has_plan = False
        for (tc, _bc), raw_out in zip(call_plans, results):
            tool_out = dict(raw_out) if isinstance(raw_out, Mapping) else {"ok": False, "error_code": "INVALID_TOOL_OUT"}
            spec = LOCAL_TOOL_REGISTRY.get(tc.name)
            rec: dict[str, Any] = {
                "step": step_count,
                "tool": tc.name,
                "tier": spec.tier if spec is not None else "?",
                "ok": bool(tool_out.get("ok")),
                "error_code": tool_out.get("error_code"),
            }
            if tc.name == "update_plan":
                round_has_plan = True
                if rec["ok"] and isinstance(tool_out.get("plan"), Mapping):
                    new_plan = dict(tool_out["plan"])
                    if new_plan != active_plan:
                        round_plan_changed = True
                    active_plan = new_plan
                    latest_plan_msg_idx = len(messages)
                    await _emit("plan", str(tool_out.get("summary") or "计划已更新"), {"plan": active_plan})
            elif rec["ok"] and tc.name != "DUPLICATE_CALL_GUARD":
                made_progress = True
            obs_limit = (
                int(max_observation_chars)
                if max_observation_chars is not None
                else (_MAX_TOOL_OBSERVATION_CHARS if research_sources is not None else _EDGE_TOOL_OBSERVATION_CHARS)
            )
            if tc.name == "code_read_slices" and rec["ok"]:
                tool_out = _visible_source_slices(tool_out, max_chars=obs_limit)
                observation = json.dumps(tool_out, ensure_ascii=False)
                ranges = [
                    (item["path"], item["start_line"], item["end_line"])
                    for item in tool_out.get("slices", ())
                    if item.get("found") and item.get("content")
                ]
                rec["read_ranges"] = ranges
                if fuse is not None:
                    for p, lo, hi in ranges:
                        fuse.record_read_range(p, lo, hi)
            elif research_sources is not None and rec["ok"] and tc.name in {"code_read_skeletons", "code_search_text"}:
                tool_out = _visible_structure(tool_out, max_chars=obs_limit)
                observation = json.dumps(tool_out, ensure_ascii=False)
            else:
                observation = _format_observation(tool_out, max_chars=obs_limit)
            if research_sources is not None and rec["ok"]:
                research_sources.observe(tool_out, obs_limit)
            trace.append(rec)
            if spec is not None and spec.tier in ("T1", "T2"):
                actions_taken.append(
                    {
                        "tool": tc.name,
                        "tier": spec.tier,
                        "arguments": scrub_outbound_payload(tc.arguments),
                        "ok": bool(tool_out.get("ok")),
                        "error_code": tool_out.get("error_code"),
                        "summary": str(tool_out.get("message") or tool_out.get("action") or tool_out.get("reason") or "")[:200],
                    }
                )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "content": observation,
                }
            )

        if made_progress:
            stall_rounds = 0
            consecutive_plan_only_rounds = 0
        elif round_has_plan and round_plan_changed and consecutive_plan_only_rounds < 1:
            consecutive_plan_only_rounds += 1
        else:
            stall_rounds += 1
            if round_has_plan and consecutive_plan_only_rounds >= 1:
                partial = True
                fuse_reason = "plan_only_loop_detected"
                break
            if stall_rounds == 3:
                messages.append(
                    {
                        "role": "user",
                        "content": "Recent tool calls yielded no new progress. Stop repeating calls and synthesize your final answer strictly from the evidence already gathered.",
                    }
                )
            elif stall_rounds >= 4:
                partial = True
                fuse_reason = "stall_guard"
                break

    parsed_json = _extract_json_object(final_answer)
    finalize_error: str | None = None
    needs_graceful_finalize = (not final_answer and (partial or step_count >= step_ceiling)) or (
        require_json_final and parsed_json is None and llm_calls > 0
    )
    if needs_graceful_finalize and llm_calls > 0:
        _compact_messages_if_needed(messages, threshold=60_000, keep_tail=6, keep_indices=({latest_plan_msg_idx} if latest_plan_msg_idx is not None else None))
        if require_json_final:
            prompt_tail = (
                "Stop calling tools now and return ONLY a single valid JSON object matching the required schema "
                "using strictly the exact file paths and line ranges already observed in this session. No prose outside JSON."
            )
        else:
            prompt_tail = (
                "Stop calling tools now and return your concise final summary grounded strictly in the file paths "
                "and line ranges already observed in this session."
            )
        if isinstance(active_plan, Mapping):
            rem_steps = [
                f"[{s.get('status')}] {s.get('title')}"
                for s in (active_plan.get("steps") or ())
                if isinstance(s, Mapping) and s.get("status") in ("in_progress", "pending", "blocked")
            ]
            if rem_steps:
                prompt_tail += f"\n[ACTIVE_PLAN remaining]: {'; '.join(rem_steps[:6])}. Report honestly what was completed vs not completed."
        messages.append({"role": "user", "content": prompt_tail})
        finalize_timeout = fuse.resolve_finalize_timeout() if fuse is not None else 60.0
        finalize_t0 = time.monotonic()
        await _emit("finalizing", f"[{agent_label}] 正在综合已读源码生成最终结构化结论（超时上限 {int(finalize_timeout)}s）…")
        try:
            retry_resp = await asyncio.wait_for(caller(messages, []), timeout=finalize_timeout)
        except asyncio.TimeoutError:
            finalize_error = f"FINALIZE_TIMEOUT_{int(finalize_timeout)}s"
            await _emit("finalizing", f"[{agent_label}] 最终综合超时（>{int(finalize_timeout)}s）")
        else:
            if not retry_resp.ok:
                finalize_error = f"FINALIZE_LLM_ERROR: {retry_resp.error or 'unknown'}"
            else:
                llm_calls += 1
                rtok = max(0, int(retry_resp.tokens_used))
                tokens_used += rtok
                if fuse is not None:
                    fuse.llm_calls += 1
                    fuse.tokens_used += rtok
                final_answer = retry_resp.content.strip()
                parsed_json = _extract_json_object(final_answer)
                repair_budget = min(60.0, finalize_timeout - (time.monotonic() - finalize_t0)) if (fuse is not None and fuse.max_wall_seconds <= 90.0) else min(60.0, finalize_timeout)
                if require_json_final and parsed_json is None and final_answer and finalize_timeout >= 25.0 and repair_budget >= 5.0:
                    schema_hint = (repair_schema_hint or "").strip() or "(summary, modules, decisions, issues)"
                    messages.append({"role": "assistant", "content": final_answer[:12_000]})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Your previous reply was not valid JSON. Output ONLY a single strictly valid JSON object "
                                f"matching the required schema {schema_hint}. No markdown prose."
                            ),
                        }
                    )
                    try:
                        repair_resp = await asyncio.wait_for(caller(messages, []), timeout=repair_budget)
                    except asyncio.TimeoutError:
                        finalize_error = f"FINALIZE_JSON_REPAIR_TIMEOUT_{int(repair_budget)}s"
                    else:
                        if repair_resp.ok:
                            llm_calls += 1
                            rtok2 = max(0, int(repair_resp.tokens_used))
                            tokens_used += rtok2
                            if fuse is not None:
                                fuse.llm_calls += 1
                                fuse.tokens_used += rtok2
                            final_answer = repair_resp.content.strip()
                            parsed_json = _extract_json_object(final_answer)
                            if parsed_json is None:
                                finalize_error = "FINALIZE_JSON_PARSE_ERROR"
                        else:
                            finalize_error = f"FINALIZE_JSON_REPAIR_ERROR: {repair_resp.error or 'unknown'}"

    finalize_failed = bool(finalize_error) or (
        require_json_final and parsed_json is None and not (final_answer or "").strip()
    )
    out: dict[str, Any] = {
        "ok": not finalize_failed,
        "generation_mode": "llm_react_error" if finalize_failed else "llm_react",
        "degraded": False,
        "partial": partial,
        "fuse_reason": fuse_reason,
        "finalize_error": finalize_error,
        "llm_calls": fuse.llm_calls if fuse is not None else llm_calls,
        "tokens_used": fuse.tokens_used if fuse is not None else tokens_used,
        "model": last_model,
        "steps": step_count,
        "actions_taken": actions_taken,
        "trace": trace,
        "active_plan": active_plan,
        "answer": scrub_outbound_payload(final_answer),
        "parsed_json": scrub_outbound_payload(parsed_json) if parsed_json is not None else None,
        "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
    }
    if finalize_failed:
        out["error"] = finalize_error or "FINALIZE_EMPTY_OUTPUT"
    return out


__all__ = ["run_local_react_loop"]
