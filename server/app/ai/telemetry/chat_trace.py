"""ORM-free OpenTelemetry GenAI hierarchical Span Tree persistence via `TraceSinkPort`."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from app.ai.telemetry.chat_span_builders import _ms_int, record_battle_spans
from app.ai.telemetry.tracing import add_span, build_span_tree, finish_trace, serialize_span_node, start_trace
from app.platform.security.chat_secret_guard import SECRET_ERROR_CODES, redact_telemetry_text

_SPAN_OK = "OK"
_SPAN_ERROR = "ERROR"
_SPAN_HEALED = "HEALED"


_HEALED_SUCCESS_STATUSES = frozenset({"ok", "rendered", "pending_approval", "applied"})
_NON_ERROR_FALSE_OK_STATUSES = frozenset({"pending_approval", "queued", "deferred", "degraded_no_llm"})


def _is_step_error(st: Mapping[str, Any]) -> bool:
    status = str(st.get("status") or "").strip().lower()
    return status == "error" or (st.get("ok") is False and status not in _NON_ERROR_FALSE_OK_STATUSES)


def _annotate_tool_self_healing(react_steps: list[Any]) -> dict[int, tuple[bool, int | None]]:
    """Detect whether each failed tool step recovered via a later successful call to the same target."""
    dict_steps = [st for st in react_steps if isinstance(st, dict)]
    out: dict[int, tuple[bool, int | None]] = {}
    for idx, st in enumerate(dict_steps):
        if not _is_step_error(st):
            continue
        t_name = str(st.get("tool") or "unknown")
        t_target = str(st.get("tool_target") or t_name)
        healed_round: int | None = None
        for later in dict_steps[idx + 1:]:
            if str(later.get("status") or "") not in _HEALED_SUCCESS_STATUSES:
                continue
            later_name = str(later.get("tool") or "unknown")
            later_target = str(later.get("tool_target") or later_name)
            both_subtargeted = (":" in t_target) and (":" in later_target)
            matched = (later_target == t_target) if both_subtargeted else (later_target == t_target or later_name == t_name)
            if matched:
                healed_round = int(later.get("round") or 1)
                break
        out[id(st)] = (healed_round is not None, healed_round)
    return out


def _build_tool_span_detail(
    st: Mapping[str, Any],
    *,
    model: str | None,
    healed_info: tuple[bool, int | None],
) -> dict[str, Any]:
    t_name = str(st.get("tool") or "unknown")
    t_target = str(st.get("tool_target") or t_name)
    is_err = _is_step_error(st)
    detail: dict[str, Any] = {
        "tool_name": t_name,
        "tool_target": t_target,
        "tool_status": st.get("status"),
        **({"ok": st.get("ok")} if "ok" in st else {}),
        "side_effect_level": st.get("side_effect_level"),
        "round": st.get("round"),
        "truncated": st.get("truncated"),
        "error_code": st.get("error_code"),
        "model": model,
    }
    if is_err:
        vf = [str(f)[:64] for f in (st.get("validation_fields") or ()) if str(f).strip()][:6]
        if vf:
            detail["validation_fields"] = vf
        self_healed, healed_round = healed_info
        detail["tool_self_healed"] = self_healed
        if healed_round is not None:
            detail["healed_in_round"] = healed_round
        if str(st.get("error_code") or "").strip().upper() not in SECRET_ERROR_CODES:
            arg_prev = redact_telemetry_text(st.get("arguments_preview"), max_len=180)
            res_prev = redact_telemetry_text(st.get("result_preview"), max_len=240)
            if arg_prev:
                detail["arguments_preview"] = arg_prev
            if res_prev:
                detail["result_preview"] = res_prev
    sub_meta = st.get("subagent_meta")
    if isinstance(sub_meta, Mapping):
        detail["subagent"] = {k: v for k, v in sub_meta.items() if k != "child_steps"}
    return detail


def _has_headroom_tool_prune(trace: Mapping[str, Any]) -> bool:
    p_dbg = trace.get("prompt_debug")
    if isinstance(p_dbg, Mapping):
        if p_dbg.get("headroom_guard_triggered"):
            return True
        cs = p_dbg.get("call_summary")
        if isinstance(cs, Mapping) and cs.get("headroom_guard_triggered"):
            return True
    p_snap = trace.get("prompt_assembly_snapshot")
    if isinstance(p_snap, Mapping):
        skipped = p_snap.get("skipped_blocks")
        if isinstance(skipped, list):
            return any(isinstance(b, Mapping) and b.get("kind") == "pruned_tools" for b in skipped)
    return False


def _emit_subagent_child_spans(
    otel_session: Any,
    otel_trace: Any,
    *,
    parent_span_id: str,
    tool_started_at: datetime,
    sub_meta: Mapping[str, Any] | None,
) -> list[Any]:
    if not isinstance(sub_meta, Mapping):
        return []
    raw_steps = sub_meta.get("child_steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return []
    out: list[Any] = []
    sub_cursor = max(0, int(round(float(sub_meta.get("queue_wait_ms") or 0))))
    sub_name = str(sub_meta.get("subagent") or "subagent")
    for cs in raw_steps[:16]:
        if not isinstance(cs, Mapping):
            continue
        cs_kind = str(cs.get("kind") or "tool")
        cs_name = str(cs.get("name") or "step")[:64]
        cs_dur = _ms_int(cs.get("elapsed_ms"), 0)
        cs_start = tool_started_at + timedelta(milliseconds=sub_cursor)
        cs_status = _SPAN_ERROR if str(cs.get("status") or "").lower() == "error" else _SPAN_OK
        span_name = "subagent.llm" if cs_kind == "llm" else f"subagent.tool.{cs_name}"
        span_kind = "SUBAGENT_LLM" if cs_kind == "llm" else "SUBAGENT_TOOL"
        detail = {
            "subagent": sub_name,
            "step_kind": cs_kind,
            "step_name": cs_name,
            "round": cs.get("round"),
            "status": cs.get("status"),
            **({"model": cs.get("model")} if cs.get("model") else {}),
            **({"prompt_tokens": cs.get("prompt_tokens")} if cs.get("prompt_tokens") is not None else {}),
            **({"completion_tokens": cs.get("completion_tokens")} if cs.get("completion_tokens") is not None else {}),
            **({"cached_tokens": cs.get("cached_tokens")} if cs.get("cached_tokens") is not None else {}),
            **({"truncated": cs.get("truncated")} if cs.get("truncated") is not None else {}),
            **({"error_code": cs.get("error_code")} if cs.get("error_code") else {}),
        }
        out.append(add_span(
            otel_session, otel_trace, span_name, duration_ms=cs_dur, span_kind=span_kind,
            parent_span_id=parent_span_id, status=cs_status,
            started_at=cs_start, ended_at=cs_start + timedelta(milliseconds=cs_dur), detail=detail,
        ))
        sub_cursor += cs_dur
    return out


def _emit_llm_and_tool_spans(
    otel_session: Any,
    otel_trace: Any,
    *,
    root_span_id: str,
    base_dt: datetime,
    cursor_ms: int,
    calls: list[dict[str, Any]],
    react_steps: list[Any],
) -> list[Any]:
    emitted: list[Any] = []
    round_parent_spans: dict[int, str] = {}
    round_models: dict[int, str | None] = {}
    steps_by_round: dict[int, list[dict[str, Any]]] = {}
    healed_map = _annotate_tool_self_healing(react_steps)
    fallback_model = next(
        (str(c.get("reported_model") or c.get("requested_model")) for c in reversed(calls) if c.get("reported_model") or c.get("requested_model")),
        None,
    )
    for st in react_steps:
        if isinstance(st, dict):
            steps_by_round.setdefault(int(st.get("round") or 1), []).append(st)

    primary_round = 1
    active_round = primary_round
    for call_idx, c in enumerate(calls):
        c_dur = max(1, int(round(float(c.get("elapsed_ms") or 1))))
        c_start = base_dt + timedelta(milliseconds=cursor_ms)
        rk = c.get("retry_kind")
        outcome = c.get("outcome")
        is_healed_retry = (
            rk in ("tools_fallback", "context_shrink", "artifact_repair", "transport_failover")
            and outcome == "completed"
        )
        is_err = outcome in ("failed", "denied") or bool(c.get("error"))
        span_status = _SPAN_HEALED if is_healed_retry else (_SPAN_ERROR if is_err else _SPAN_OK)
        if rk == "tool_followup":
            active_round = 2
        elif isinstance(rk, str) and rk.startswith("react_round_"):
            try:
                active_round = int(rk.rsplit("_", 1)[-1])
            except ValueError:
                active_round = len(round_parent_spans) + 1
        elif rk in (None, "tools_fallback", "transport_failover"):
            active_round = primary_round
        round_num = active_round
        call_model = str(c.get("reported_model") or c.get("requested_model") or "") or fallback_model
        label = f"gen_ai.chat · {rk}" if rk else (f"gen_ai.chat · Round {call_idx + 1}" if len(calls) > 1 else "gen_ai.chat")
        usage = c.get("usage") if isinstance(c.get("usage"), dict) else {}
        c_span = add_span(
            otel_session,
            otel_trace,
            label,
            duration_ms=c_dur,
            cost_cny=float(c.get("cost") or 0.0),
            span_kind="LLM",
            parent_span_id=root_span_id,
            status=span_status,
            started_at=c_start,
            ended_at=c_start + timedelta(milliseconds=c_dur),
            detail={
                "provider": c.get("provider"),
                "model": call_model,
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "reasoning_tokens": c.get("reasoning_tokens"),
                "total_tokens": usage.get("total_tokens"),
                "cached_tokens": c.get("cached_tokens"),
                "cache_creation_tokens": c.get("cache_creation_tokens"),
                "cache_hit_rate": c.get("cache_hit_rate"),
                "expected_cacheable_tokens": c.get("expected_cacheable_tokens"),
                "prefix_break_zone": c.get("prefix_break_zone"),
                "cache_savings_cny": c.get("cache_savings_cny"),
                "ttft_ms": c.get("first_visible_body_ms") if c.get("first_visible_body_ms") is not None else c.get("first_token_ms"),
                "first_reasoning_ms": c.get("first_reasoning_ms"),
                "prompt_bundle_version": c.get("prompt_bundle_version"),
                "prompt_sha256": c.get("prompt_sha256"),
                "tool_schema_sha256": c.get("tool_schema_sha256"),
                **({"four_zone": c["four_zone"]} if isinstance(c.get("four_zone"), dict) else {}),
                "finish_reason": c.get("finish_reason"),
                "retry_kind": rk,
                "self_healed": is_healed_retry,
                "error_kind": c.get("error_kind") or c.get("error"),
            },
        )
        emitted.append(c_span)
        if not is_err or rk in ("tool_followup", None, "context_shrink") or (isinstance(rk, str) and rk.startswith("react_round_")):
            if round_num not in round_parent_spans or outcome == "completed" or rk == "tool_followup" or (isinstance(rk, str) and rk.startswith("react_round_")):
                round_parent_spans[round_num] = c_span.otel_span_id
                round_models[round_num] = call_model
        cursor_ms += c_dur

        if not is_err and round_num in steps_by_round:
            for st in steps_by_round.pop(round_num):
                t_dur = _ms_int(st.get("elapsed_ms"), 0)
                t_start = base_dt + timedelta(milliseconds=cursor_ms)
                t_name = str(st.get("tool") or "unknown")
                t_span = add_span(
                    otel_session, otel_trace, f"tool.{t_name}", duration_ms=t_dur, span_kind="TOOL",
                    parent_span_id=c_span.otel_span_id,
                    status=_SPAN_ERROR if _is_step_error(st) else _SPAN_OK,
                    started_at=t_start, ended_at=t_start + timedelta(milliseconds=t_dur),
                    detail=_build_tool_span_detail(st, model=call_model, healed_info=healed_map.get(id(st), (False, None))),
                )
                emitted.append(t_span)
                emitted.extend(_emit_subagent_child_spans(
                    otel_session, otel_trace, parent_span_id=t_span.otel_span_id,
                    tool_started_at=t_start, sub_meta=st.get("subagent_meta"),
                ))
                cursor_ms += t_dur

    for leftover_steps in steps_by_round.values():
        for st in leftover_steps:
            t_dur = _ms_int(st.get("elapsed_ms"), 0)
            t_name = str(st.get("tool") or "unknown")
            st_round = int(st.get("round") or 1)
            t_parent = round_parent_spans.get(st_round, root_span_id)
            t_start = base_dt + timedelta(milliseconds=cursor_ms)
            t_span = add_span(
                otel_session, otel_trace, f"tool.{t_name}", duration_ms=t_dur, span_kind="TOOL",
                parent_span_id=t_parent,
                status=_SPAN_ERROR if _is_step_error(st) else _SPAN_OK,
                started_at=t_start, ended_at=t_start + timedelta(milliseconds=t_dur),
                detail=_build_tool_span_detail(
                    st,
                    model=round_models.get(st_round) or fallback_model,
                    healed_info=healed_map.get(id(st), (False, None)),
                ),
            )
            emitted.append(t_span)
            emitted.extend(_emit_subagent_child_spans(
                otel_session, otel_trace, parent_span_id=t_span.otel_span_id,
                tool_started_at=t_start, sub_meta=st.get("subagent_meta"),
            ))
            cursor_ms += t_dur
    return emitted


async def persist_chat_otel_trace(
    turn: dict[str, Any] | None,
    trace: dict[str, Any],
    *,
    status: str,
    trace_sink: Any,
    enrich_rag_lineage_fn: Callable[[Any, dict[str, Any]], Any] | None = None,
    persist_trajectory_fn: Callable[..., Awaitable[tuple[Any, Any]]] | None = None,
    link_decision_trace_fn: Callable[..., Awaitable[None]] | None = None,
) -> None:
    """Persist an OpenTelemetry GenAI hierarchical Span Tree for a finished chat turn."""
    if turn is None or trace.get("trace_db_id"):
        return
    row = turn.get("row")
    message_id = turn.get("message_id")
    if row is None or message_id is None:
        return

    try:
        async with trace_sink.open_session() as otel_session:
            latency = trace.get("latency") or {}
            calls = [c for c in (trace.get("calls") or []) if isinstance(c, dict)]
            total_ms = max(
                1,
                int(round(float(
                    latency.get("finalizing_ms")
                    or sum(float(c.get("elapsed_ms") or 0) for c in calls)
                    or 1
                ))),
            )
            total_cost = round(sum(float(c.get("cost") or 0.0) for c in calls), 9)
            trace_status = "SUCCESS" if status == "completed" else "FAILED"
            title_q = str(turn.get("question") or "").strip().replace("\n", " ")[:48]
            ended_dt = datetime.now(timezone.utc)
            base_dt = ended_dt - timedelta(milliseconds=total_ms)
            from app.ai.telemetry.http_middleware import current_trace_id

            bound_otel_id = str(trace.get("otel_trace_id") or trace.get("trace_id") or current_trace_id() or "").strip() or None
            otel_trace = await start_trace(
                otel_session,
                row.workspace_id,
                "study_chat",
                f"AI 教练：{title_q or f'#{message_id}'}",
                trigger="study_chat",
                trigger_ref=f"session:{row.id}:msg:{message_id}",
                otel_trace_id=bound_otel_id,
                started_at=base_dt,
            )
            emitted: list[Any] = []

            react_info = trace.get("agent_react") if isinstance(trace.get("agent_react"), dict) else {}
            root_span = add_span(
                otel_session,
                otel_trace,
                "turn.study_chat",
                duration_ms=total_ms,
                cost_cny=total_cost,
                span_kind="SERVER",
                status=_SPAN_OK if status == "completed" else _SPAN_ERROR,
                started_at=base_dt,
                ended_at=base_dt + timedelta(milliseconds=total_ms),
                detail={
                    "session_id": row.id,
                    "message_id": message_id,
                    "attempt": turn.get("attempt"),
                    "action": turn.get("action"),
                    "mode": (turn.get("coach") or {}).get("mode"),
                    "error_kind": trace.get("error_kind"),
                    "react_stop_reason": react_info.get("stop_reason"),
                    "turn_stop_reason": trace.get("stop_reason"),
                    "react_rounds_used": react_info.get("rounds_used"),
                    "react_tool_calls": react_info.get("tool_calls_executed"),
                    "react_total_tokens": react_info.get("total_tokens_used"),
                    "context_shrink_triggered": any(c.get("retry_kind") == "context_shrink" for c in calls) or bool(trace.get("context_shrink_retry")),
                    "obs_masking_count": int(react_info.get("obs_masking_count") or 0),
                    "headroom_tool_pruned": _has_headroom_tool_prune(trace),
                    **({"generation_mode": trace.get("generation_mode")} if trace.get("generation_mode") else {}),
                    **({"four_zone": trace["four_zone"]} if isinstance(trace.get("four_zone"), dict) else {}),
                    **({"prefix_cache": trace["prefix_cache"]} if isinstance(trace.get("prefix_cache"), dict) else {}),
                },
            )
            emitted.append(root_span)

            cursor_ms = 0
            doc_parse = trace.get("document_parse")
            if isinstance(doc_parse, Mapping):
                from app.ai.telemetry.chat_span_builders import record_rag_pipeline_spans

                doc_spans = record_rag_pipeline_spans(
                    otel_session, otel_trace, root_span.otel_span_id, {"document_parse": doc_parse},
                    started_at=base_dt + timedelta(milliseconds=cursor_ms),
                )
                emitted.extend(doc_spans)
                cursor_ms += sum(int(s.duration_ms or 0) for s in doc_spans)

            hr = trace.get("hybrid_router")
            router_span = None
            r_start = None
            linker = link_decision_trace_fn or getattr(trace_sink, "link_decision_trace", None)
            if isinstance(hr, dict):
                router_ms = max(0, int(round(float(latency.get("hybrid_router_ms") or 0))))
                r_start = base_dt + timedelta(milliseconds=cursor_ms)
                router_span = add_span(
                    otel_session,
                    otel_trace,
                    "router.hybrid",
                    duration_ms=router_ms,
                    span_kind="ROUTER",
                    parent_span_id=root_span.otel_span_id,
                    status=_SPAN_OK,
                    started_at=r_start,
                    ended_at=r_start + timedelta(milliseconds=router_ms),
                    detail={
                        "tier": hr.get("tier_used"),
                        "role": hr.get("role"),
                        "action": hr.get("action"),
                        "confidence": hr.get("confidence"),
                        "matched_rule_id": hr.get("matched_rule_id"),
                        "decision_record_id": hr.get("decision_record_id"),
                    },
                )
                emitted.append(router_span)
                cursor_ms += router_ms
                dec_id = hr.get("decision_record_id")
                if isinstance(dec_id, int) and linker is not None:
                    await linker(
                        otel_session,
                        decision_record_id=dec_id,
                        workspace_id=row.workspace_id,
                        trace_id=otel_trace.id,
                    )

            gather_ms = int(round(float(latency.get("gather_sources_ms") or 0)))
            branches = trace.get("gather_branches") if isinstance(trace.get("gather_branches"), dict) else {}
            rag_span = None
            rag_start = None
            if gather_ms > 0 or branches:
                sources = turn.get("sources") or []
                rag_start = base_dt + timedelta(milliseconds=cursor_ms)
                rag_diag = (
                    enrich_rag_lineage_fn(trace.get("rag_diagnostics"), trace)
                    if enrich_rag_lineage_fn is not None
                    else trace.get("rag_diagnostics")
                )
                if rag_diag:
                    trace["rag_diagnostics"] = rag_diag
                rag_detail: dict[str, Any] = {
                    "gather_mode": trace.get("gather_mode", "single"),
                    "source_count": len(sources),
                    "chunk_ids": [f"src:{s.get('kind')}:{s.get('id')}" for s in sources if s.get("id") is not None][:32],
                }
                if rag_diag:
                    rag_detail["rag_diagnostics"] = rag_diag
                rag_span = add_span(
                    otel_session, otel_trace, "rag.parallel_gather", duration_ms=max(1, gather_ms),
                    span_kind="RETRIEVAL", parent_span_id=root_span.otel_span_id, status=_SPAN_OK,
                    started_at=rag_start, ended_at=rag_start + timedelta(milliseconds=max(1, gather_ms)), detail=rag_detail,
                )
                emitted.append(rag_span)
                branch_names = {"memory": "rag.memory_context", "project": "rag.project_evidence", "jd": "rag.jd_query"}
                for b_key, b_ms in branches.items():
                    b_dur = _ms_int(b_ms, 0)
                    emitted.append(add_span(
                        otel_session, otel_trace, branch_names.get(b_key, f"rag.{b_key}"), duration_ms=b_dur,
                        span_kind="RETRIEVAL", parent_span_id=rag_span.otel_span_id, status=_SPAN_OK,
                        started_at=rag_start, ended_at=rag_start + timedelta(milliseconds=b_dur), detail={"branch": b_key},
                    ))
                cursor_ms += max(1, gather_ms)

            coach_wf = (turn.get("coach") or {}).get("workflow")
            wf_cond = coach_wf.get("conditional_state") if isinstance(coach_wf, Mapping) else None
            battle_payload: dict[str, Any] = {
                bk: trace[bk]
                for bk in ("rag_diagnostics", "query_rewrite", "hybrid_retrieve", "cross_encoder_rerank", "workflow_semantic_eval", "memory_nli", "memory_async_extract_nli")
                if isinstance(trace.get(bk), Mapping)
            }
            if isinstance(hr, Mapping):
                battle_payload["routing_hybrid_intent"] = {**hr, "duration_ms": latency.get("hybrid_router_ms", hr.get("elapsed_ms", 0))}
            if isinstance(wf_cond, Mapping) and "workflow_semantic_eval" not in battle_payload:
                battle_payload["conditional_state"] = wf_cond
            if battle_payload:
                emitted.extend(record_battle_spans(
                    otel_session, otel_trace, root_span.otel_span_id, battle_payload,
                    started_at=base_dt + timedelta(milliseconds=cursor_ms),
                    rag_parent_span_id=rag_span.otel_span_id if rag_span is not None else root_span.otel_span_id,
                    rag_started_at=rag_start,
                    router_parent_span_id=router_span.otel_span_id if router_span is not None else root_span.otel_span_id,
                    router_started_at=r_start,
                ))

            ctx_tel = trace.get("context_memory") or {}
            if isinstance(ctx_tel, dict) and ctx_tel.get("epoch_compacted"):
                c_usage = ctx_tel.get("compaction_usage") or {}
                emitted.append(add_span(
                    otel_session, otel_trace, "context.rolling_summary", duration_ms=0, span_kind="INTERNAL",
                    parent_span_id=root_span.otel_span_id, status=_SPAN_OK,
                    started_at=base_dt + timedelta(milliseconds=cursor_ms),
                    ended_at=base_dt + timedelta(milliseconds=cursor_ms),
                    detail={
                        "compaction_mode": ctx_tel.get("compaction_mode"),
                        "newly_compacted_turns": ctx_tel.get("newly_compacted_turns"),
                        "covered_until_message_id": ctx_tel.get("covered_until_message_id"),
                        "prompt_tokens": c_usage.get("prompt_tokens"),
                        "completion_tokens": c_usage.get("completion_tokens"),
                    },
                ))

            emitted.extend(_emit_llm_and_tool_spans(
                otel_session,
                otel_trace,
                root_span_id=root_span.otel_span_id,
                base_dt=base_dt,
                cursor_ms=cursor_ms,
                calls=calls,
                react_steps=react_info.get("steps") or [],
            ))

            await finish_trace(
                otel_session,
                otel_trace,
                status=trace_status,
                duration_ms=total_ms,
                cost_cny=total_cost,
                fail_reason=trace.get("error_kind"),
                finished_at=ended_dt,
            )
            persisted_traj_id, persisted_traj_code = (
                await persist_trajectory_fn(otel_session, turn, otel_trace=otel_trace, row=row, message_id=message_id, status=status)
                if persist_trajectory_fn is not None
                else (None, None)
            )
            await otel_session.commit()

            trace["trace_db_id"] = otel_trace.id
            trace["trace_short_code"] = otel_trace.short_code
            trace["otel_trace_id"] = otel_trace.otel_trace_id
            if persisted_traj_id is not None:
                trace["trajectory_id"] = persisted_traj_id
                trace["trajectory_short_code"] = persisted_traj_code
            trace["spans"] = build_span_tree([
                serialize_span_node(sp, trace_started_at=otel_trace.started_at, fallback_trace_id=otel_trace.otel_trace_id)
                for sp in emitted
            ])
    except Exception as exc:
        logging.getLogger(__name__).warning("study_chat otel trace persistence skipped (%s)", type(exc).__name__)


__all__ = ["persist_chat_otel_trace"]
