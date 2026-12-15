"""伴学回合全链路 OpenTelemetry GenAI Span 树与诊断快照落库器（K3/K5）。"""
from __future__ import annotations

import logging
import sys
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession


def _pkg():
    return sys.modules[__package__]


def _ms_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(round(float(value))))
    except (TypeError, ValueError):
        return default


def record_rag_pipeline_spans(
    session: AsyncSession,
    trace: Any,
    parent_span_id: str | None,
    rag_debug: Mapping[str, Any] | None,
    *,
    started_at: datetime | None = None,
) -> list[Any]:
    """Emit uniform Battle 1 RAG child spans (`A8`/`A9`) under `parent_span_id`."""
    if not isinstance(rag_debug, Mapping):
        return []
    from app.ai.telemetry.tracing import add_span
    from app.models import TraceSpan

    cursor = started_at or getattr(trace, "started_at", None) or datetime.now(timezone.utc)
    timings = rag_debug.get("stage_timings_ms") if isinstance(rag_debug.get("stage_timings_ms"), Mapping) else {}
    counts = rag_debug.get("stage_counts") if isinstance(rag_debug.get("stage_counts"), Mapping) else {}
    emitted: list[Any] = []

    parse_info = rag_debug.get("document_parse") if isinstance(rag_debug.get("document_parse"), Mapping) else None
    if parse_info is None and any(k in rag_debug for k in ("parser_engine", "format", "page_count", "char_count")):
        parse_info = rag_debug
    if parse_info is not None:
        dur = _ms_int(parse_info.get("duration_ms") or parse_info.get("latency_ms") or timings.get("parse_ms"), 1)
        attrs = {
            "rag.format": str(parse_info.get("format") or "unknown"),
            "rag.page_count": int(parse_info.get("page_count") or 0),
            "rag.char_count": int(parse_info.get("char_count") or 0),
            "rag.parser_engine": str(parse_info.get("parser_engine") or "default"),
        }
        emitted.append(add_span(
            session, trace, "rag.document_parse", duration_ms=dur, span_kind="RETRIEVAL",
            parent_span_id=parent_span_id, status=str(parse_info.get("status") or TraceSpan.STATUS_OK),
            started_at=cursor, ended_at=cursor + timedelta(milliseconds=dur),
            detail=dict(parse_info), attributes=attrs,
        ))
        cursor = cursor + timedelta(milliseconds=dur)

    rw_info = rag_debug.get("query_rewrite") if isinstance(rag_debug.get("query_rewrite"), Mapping) else None
    if rw_info is None and any(k in rag_debug for k in ("rewrite_triggered", "rewritten")):
        rw_info = {
            "rewritten": bool(rag_debug.get("rewrite_triggered", rag_debug.get("rewritten"))),
            "turn_count": int(rag_debug.get("turn_count") or 0),
            "latency_ms": timings.get("rewrite_ms", rag_debug.get("rewrite_latency_ms", 0)),
        }
    if rw_info is not None:
        lat = float(rw_info.get("latency_ms") or timings.get("rewrite_ms") or 0.0)
        dur = _ms_int(lat, 0)
        attrs = {
            "rag.rewritten": bool(rw_info.get("rewritten", rw_info.get("rewrite_triggered", False))),
            "rag.turn_count": int(rw_info.get("turn_count") or 0),
            "rag.latency_ms": round(lat, 3),
        }
        emitted.append(add_span(
            session, trace, "rag.query_rewrite", duration_ms=dur, span_kind="RETRIEVAL",
            parent_span_id=parent_span_id, status=str(rw_info.get("status") or TraceSpan.STATUS_OK),
            started_at=cursor, ended_at=cursor + timedelta(milliseconds=dur),
            detail=dict(rw_info), attributes=attrs,
        ))
        cursor = cursor + timedelta(milliseconds=dur)

    hr_info = rag_debug.get("hybrid_retrieve") if isinstance(rag_debug.get("hybrid_retrieve"), Mapping) else None
    if hr_info is None and any(
        k in rag_debug or k in counts
        for k in ("bm25_candidates", "bm25_hits", "dense_candidates", "dense_hits", "rrf_fused", "fused_docs")
    ):
        hr_info = {
            "bm25_hits": int(rag_debug.get("bm25_hits", rag_debug.get("bm25_candidates", counts.get("bm25_candidates", 0))) or 0),
            "dense_hits": int(rag_debug.get("dense_hits", rag_debug.get("dense_candidates", counts.get("dense_candidates", 0))) or 0),
            "fused_docs": int(rag_debug.get("fused_docs", rag_debug.get("rrf_fused", counts.get("rrf_fused", 0))) or 0),
            "iterative_scan": bool(rag_debug.get("iterative_scan", True)),
            "duration_ms": timings.get("hybrid_ms") or timings.get("retrieve_ms") or rag_debug.get("total_ms"),
            **({"rag_lineage": rag_debug["rag_lineage"]} if isinstance(rag_debug.get("rag_lineage"), Mapping) else {}),
        }
    if hr_info is not None:
        dur = _ms_int(hr_info.get("duration_ms") or hr_info.get("latency_ms"), 1)
        attrs = {
            "rag.bm25_hits": int(hr_info.get("bm25_hits") or 0),
            "rag.dense_hits": int(hr_info.get("dense_hits") or 0),
            "rag.fused_docs": int(hr_info.get("fused_docs") or 0),
            "rag.iterative_scan": bool(hr_info.get("iterative_scan", False)),
        }
        emitted.append(add_span(
            session, trace, "rag.hybrid_retrieve", duration_ms=dur, span_kind="RETRIEVAL",
            parent_span_id=parent_span_id, status=str(hr_info.get("status") or TraceSpan.STATUS_OK),
            started_at=cursor, ended_at=cursor + timedelta(milliseconds=dur),
            detail=dict(hr_info), attributes=attrs,
        ))
        cursor = cursor + timedelta(milliseconds=dur)

    ce_info = rag_debug.get("cross_encoder_rerank") if isinstance(rag_debug.get("cross_encoder_rerank"), Mapping) else None
    if ce_info is None and any(
        k in rag_debug or k in counts
        for k in ("rerank_passed", "kept_count", "rerank_model", "top_ce_score", "top_score")
    ):
        ce_info = {
            "model": str(rag_debug.get("rerank_model") or "BAAI/bge-reranker-base"),
            "candidates": int(rag_debug.get("rrf_fused", counts.get("rrf_fused", 0)) or 0),
            "kept_count": int(rag_debug.get("rerank_passed", counts.get("rerank_passed", 0)) or 0),
            "top_score": rag_debug.get("top_ce_score", rag_debug.get("top_score")),
            "duration_ms": timings.get("rerank_ms"),
        }
    if ce_info is not None:
        dur = _ms_int(ce_info.get("duration_ms") or ce_info.get("latency_ms") or timings.get("rerank_ms"), 1)
        top_score = ce_info.get("top_score", ce_info.get("top_ce_score"))
        attrs: dict[str, Any] = {
            "rag.rerank.model": str(ce_info.get("model") or "BAAI/bge-reranker-base"),
            "rag.rerank.candidates": int(ce_info.get("candidates") or 0),
            "rag.rerank.kept_count": int(ce_info.get("kept_count") or 0),
        }
        if top_score is not None:
            attrs["rag.rerank.top_score"] = round(float(top_score), 5)
        emitted.append(add_span(
            session, trace, "rag.cross_encoder_rerank", duration_ms=dur, span_kind="RETRIEVAL",
            parent_span_id=parent_span_id, status=str(ce_info.get("status") or TraceSpan.STATUS_OK),
            started_at=cursor, ended_at=cursor + timedelta(milliseconds=dur),
            detail=dict(ce_info), attributes=attrs,
        ))
    return emitted


def record_battle_spans(
    session: AsyncSession,
    trace: Any,
    parent_span_id: str | None,
    battle_telemetry: Mapping[str, Any] | None,
    *,
    started_at: datetime | None = None,
    rag_parent_span_id: str | None = None,
) -> list[Any]:
    """Emit all present Battle 1-3 child spans (`A8`/`A9`/`B9`/`B10`/`C8`) with uniform OTel attributes."""
    if not isinstance(battle_telemetry, Mapping):
        return []
    from app.ai.telemetry.tracing import add_span
    from app.models import TraceSpan

    cursor = started_at or getattr(trace, "started_at", None) or datetime.now(timezone.utc)
    emitted: list[Any] = []

    rag_payload: dict[str, Any] = {}
    if isinstance(battle_telemetry.get("rag_diagnostics"), Mapping):
        rag_payload.update(battle_telemetry["rag_diagnostics"])
    for key in ("document_parse", "query_rewrite", "hybrid_retrieve", "cross_encoder_rerank"):
        if isinstance(battle_telemetry.get(key), Mapping):
            rag_payload[key] = battle_telemetry[key]
    if rag_payload:
        rag_spans = record_rag_pipeline_spans(
            session, trace, rag_parent_span_id or parent_span_id, rag_payload, started_at=cursor,
        )
        emitted.extend(rag_spans)
        cursor = cursor + timedelta(milliseconds=sum(int(s.duration_ms or 0) for s in rag_spans))

    route_info = (
        battle_telemetry.get("routing_hybrid_intent")
        if isinstance(battle_telemetry.get("routing_hybrid_intent"), Mapping)
        else battle_telemetry.get("hybrid_router")
        if isinstance(battle_telemetry.get("hybrid_router"), Mapping)
        else None
    )
    if route_info is not None and any(k in route_info for k in ("tier_used", "route_mode", "confidence", "cache_hit")):
        dur = _ms_int(route_info.get("duration_ms") or route_info.get("elapsed_ms") or route_info.get("latency_ms"), 0)
        attrs: dict[str, Any] = {
            "routing.tier_used": str(route_info.get("tier_used") or "unknown"),
            "routing.route_mode": str(route_info.get("route_mode") or "deterministic"),
            "routing.cache_hit": bool(route_info.get("cache_hit", False)),
        }
        if route_info.get("confidence") is not None:
            attrs["routing.confidence"] = round(float(route_info["confidence"]), 4)
        emitted.append(add_span(
            session, trace, "routing.hybrid_intent", duration_ms=dur, span_kind="ROUTER",
            parent_span_id=parent_span_id, status=str(route_info.get("status") or TraceSpan.STATUS_OK),
            started_at=cursor, ended_at=cursor + timedelta(milliseconds=dur),
            detail=dict(route_info), attributes=attrs,
        ))
        cursor = cursor + timedelta(milliseconds=dur)

    wf_info = (
        battle_telemetry.get("workflow_semantic_eval")
        if isinstance(battle_telemetry.get("workflow_semantic_eval"), Mapping)
        else battle_telemetry.get("conditional_state")
        if isinstance(battle_telemetry.get("conditional_state"), Mapping)
        else None
    )
    if wf_info is not None and any(k in wf_info for k in ("signal_source", "transition", "core_mechanism_depth")):
        signals = wf_info.get("signals") if isinstance(wf_info.get("signals"), Mapping) else {}
        dur = _ms_int(wf_info.get("duration_ms") or wf_info.get("latency_ms"), 0)
        depth_val = wf_info.get("core_mechanism_depth", signals.get("core_mechanism_depth"))
        tradeoff_val = wf_info.get("tradeoff_awareness", signals.get("tradeoff_awareness"))
        attrs = {
            "workflow.signal_source": str(wf_info.get("signal_source") or "unknown"),
            "workflow.transition": str(wf_info.get("transition") or "unknown"),
            **({"workflow.core_mechanism_depth": str(depth_val)} if depth_val is not None else {}),
            **({"workflow.tradeoff_awareness": str(tradeoff_val)} if tradeoff_val is not None else {}),
        }
        emitted.append(add_span(
            session, trace, "workflow.semantic_signal_eval", duration_ms=dur, span_kind="INTERNAL",
            parent_span_id=parent_span_id, status=str(wf_info.get("status") or TraceSpan.STATUS_OK),
            started_at=cursor, ended_at=cursor + timedelta(milliseconds=dur),
            detail=dict(wf_info), attributes=attrs,
        ))
        cursor = cursor + timedelta(milliseconds=dur)

    mem_info = (
        battle_telemetry.get("memory_async_extract_nli")
        if isinstance(battle_telemetry.get("memory_async_extract_nli"), Mapping)
        else battle_telemetry.get("memory_nli")
        if isinstance(battle_telemetry.get("memory_nli"), Mapping)
        else None
    )
    if mem_info is not None and any(k in mem_info for k in ("extracted_count", "nli_decisions")):
        dur = _ms_int(mem_info.get("duration_ms") or mem_info.get("latency_ms"), 0)
        attrs = {
            "memory.extracted_count": int(mem_info.get("extracted_count") or 0),
            "memory.nli_decisions": mem_info.get("nli_decisions") if mem_info.get("nli_decisions") is not None else {},
        }
        emitted.append(add_span(
            session, trace, "memory.async_extract_nli", duration_ms=dur, span_kind="INTERNAL",
            parent_span_id=parent_span_id, status=str(mem_info.get("status") or TraceSpan.STATUS_OK),
            started_at=cursor, ended_at=cursor + timedelta(milliseconds=dur),
            detail=dict(mem_info), attributes=attrs,
        ))
    return emitted

async def _persist_study_chat_otel_trace(
    turn: dict | None,
    trace: dict,
    *,
    status: str,
) -> None:
    """Persist an OpenTelemetry GenAI hierarchical Span Tree for a finished study_chat turn."""
    if turn is None or trace.get("trace_db_id"):
        return
    row = turn.get("row")
    message_id = turn.get("message_id")
    if row is None or message_id is None:
        return

    from sqlalchemy import text as sql_text

    from app.models import DecisionRecord, TraceSpan
    from app.ai.telemetry.tracing import add_span, build_span_tree, finish_trace, serialize_span_node, start_trace

    try:
        async with _pkg().SessionLocal() as otel_session:
            await otel_session.execute(sql_text("SET LOCAL lock_timeout = '1s'"))
            latency = trace.get("latency") or {}
            calls = [c for c in (trace.get("calls") or []) if isinstance(c, dict)]
            total_ms = max(
                1,
                int(
                    round(
                        float(
                            latency.get("finalizing_ms")
                            or sum(float(c.get("elapsed_ms") or 0) for c in calls)
                            or 1
                        )
                    )
                ),
            )
            total_cost = round(sum(float(c.get("cost") or 0.0) for c in calls), 9)
            trace_status = "SUCCESS" if status == "completed" else "FAILED"
            title_q = str(turn.get("question") or "").strip().replace("\n", " ")[:48]
            otel_trace = await start_trace(
                otel_session,
                row.workspace_id,
                "study_chat",
                f"AI 教练：{title_q or f'#{message_id}'}",
                trigger="study_chat",
                trigger_ref=f"session:{row.id}:msg:{message_id}",
            )
            base_dt = otel_trace.started_at or datetime.now(timezone.utc)
            emitted: list[TraceSpan] = []

            react_info = trace.get("agent_react") if isinstance(trace.get("agent_react"), dict) else {}
            root_span = add_span(
                otel_session,
                otel_trace,
                "turn.study_chat",
                duration_ms=total_ms,
                cost_cny=total_cost,
                span_kind="SERVER",
                status=TraceSpan.STATUS_OK if status == "completed" else TraceSpan.STATUS_ERROR,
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
                    "react_rounds_used": react_info.get("rounds_used"),
                    "react_tool_calls": react_info.get("tool_calls_executed"),
                    "react_total_tokens": react_info.get("total_tokens_used"),
                },
            )
            emitted.append(root_span)

            cursor_ms = 0
            hr = trace.get("hybrid_router")
            if isinstance(hr, dict):
                router_ms = max(0, int(round(float(latency.get("hybrid_router_ms") or 0))))
                r_start = base_dt + timedelta(milliseconds=cursor_ms)
                r_span = add_span(
                    otel_session,
                    otel_trace,
                    "router.hybrid",
                    duration_ms=router_ms,
                    span_kind="ROUTER",
                    parent_span_id=root_span.otel_span_id,
                    status=TraceSpan.STATUS_OK,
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
                emitted.append(r_span)
                cursor_ms += router_ms
                dec_id = hr.get("decision_record_id")
                if isinstance(dec_id, int):
                    await otel_session.execute(
                        update(DecisionRecord)
                        .where(DecisionRecord.id == dec_id, DecisionRecord.workspace_id == row.workspace_id)
                        .values(trace_id=otel_trace.id)
                    )

            gather_ms = int(round(float(latency.get("gather_sources_ms") or 0)))
            branches = trace.get("gather_branches") if isinstance(trace.get("gather_branches"), dict) else {}
            rag_span = None
            if gather_ms > 0 or branches:
                sources = turn.get("sources") or []
                rag_start = base_dt + timedelta(milliseconds=cursor_ms)
                from app.ai.rag.context_cache import enrich_rag_lineage_for_trace
                rag_diag = enrich_rag_lineage_for_trace(trace.get("rag_diagnostics"), trace)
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
                    span_kind="RETRIEVAL", parent_span_id=root_span.otel_span_id, status=TraceSpan.STATUS_OK,
                    started_at=rag_start, ended_at=rag_start + timedelta(milliseconds=max(1, gather_ms)), detail=rag_detail,
                )
                emitted.append(rag_span)
                branch_names = {"memory": "rag.memory_context", "project": "rag.project_evidence", "jd": "rag.jd_query"}
                for b_key, b_ms in branches.items():
                    b_dur = _ms_int(b_ms, 0)
                    emitted.append(add_span(
                        otel_session, otel_trace, branch_names.get(b_key, f"rag.{b_key}"), duration_ms=b_dur,
                        span_kind="RETRIEVAL", parent_span_id=rag_span.otel_span_id, status=TraceSpan.STATUS_OK,
                        started_at=rag_start, ended_at=rag_start + timedelta(milliseconds=b_dur), detail={"branch": b_key},
                    ))
                cursor_ms += max(1, gather_ms)

            coach_wf = (turn.get("coach") or {}).get("workflow")
            wf_cond = coach_wf.get("conditional_state") if isinstance(coach_wf, Mapping) else None
            battle_payload: dict[str, Any] = {
                bk: trace[bk]
                for bk in ("rag_diagnostics", "document_parse", "query_rewrite", "hybrid_retrieve", "cross_encoder_rerank", "workflow_semantic_eval", "memory_nli", "memory_async_extract_nli")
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
                ))

            ctx_tel = trace.get("context_memory") or {}
            if isinstance(ctx_tel, dict) and ctx_tel.get("epoch_compacted"):
                c_usage = ctx_tel.get("compaction_usage") or {}
                emitted.append(add_span(
                    otel_session, otel_trace, "context.rolling_summary", duration_ms=0, span_kind="INTERNAL",
                    parent_span_id=root_span.otel_span_id, status=TraceSpan.STATUS_OK,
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

            round_parent_spans: dict[int, str] = {}
            react_steps = ((trace.get("agent_react") or {}).get("steps")) or []
            steps_by_round: dict[int, list[dict]] = {}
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
                span_status = (
                    TraceSpan.STATUS_HEALED
                    if is_healed_retry
                    else (TraceSpan.STATUS_ERROR if is_err else TraceSpan.STATUS_OK)
                )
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
                label = f"gen_ai.chat · {rk}" if rk else (f"gen_ai.chat · Round {call_idx + 1}" if len(calls) > 1 else "gen_ai.chat")
                usage = c.get("usage") if isinstance(c.get("usage"), dict) else {}
                c_span = add_span(
                    otel_session,
                    otel_trace,
                    label,
                    duration_ms=c_dur,
                    cost_cny=float(c.get("cost") or 0.0),
                    span_kind="LLM",
                    parent_span_id=root_span.otel_span_id,
                    status=span_status,
                    started_at=c_start,
                    ended_at=c_start + timedelta(milliseconds=c_dur),
                    detail={
                        "provider": c.get("provider"),
                        "model": c.get("reported_model") or c.get("requested_model"),
                        "prompt_tokens": usage.get("prompt_tokens"),
                        "completion_tokens": usage.get("completion_tokens"),
                        "total_tokens": usage.get("total_tokens"),
                        "cached_tokens": c.get("cached_tokens"),
                        "cache_savings_cny": c.get("cache_savings_cny"),
                        "finish_reason": c.get("finish_reason"),
                        "retry_kind": rk,
                        "self_healed": is_healed_retry,
                        "error_kind": c.get("error_kind") or c.get("error"),
                    },
                )
                emitted.append(c_span)
                if not is_err or rk in ("tool_followup", None, "context_shrink") or (isinstance(rk, str) and rk.startswith("react_round_")):
                    # Map ReAct steps from round `r` under the LLM call that produced those tool calls.
                    if round_num not in round_parent_spans or outcome == "completed" or rk == "tool_followup" or (isinstance(rk, str) and rk.startswith("react_round_")):
                        round_parent_spans[round_num] = c_span.otel_span_id
                cursor_ms += c_dur

                # Emit tool calls executed right after round `round_num`
                tool_round_idx = round_num
                if not is_err and tool_round_idx in steps_by_round:
                    for st in steps_by_round.pop(tool_round_idx):
                        t_dur = _ms_int(st.get("elapsed_ms"), 0)
                        t_start = base_dt + timedelta(milliseconds=cursor_ms)
                        t_name = str(st.get("tool") or "unknown")
                        emitted.append(add_span(
                            otel_session, otel_trace, f"tool.{t_name}", duration_ms=t_dur, span_kind="TOOL",
                            parent_span_id=c_span.otel_span_id,
                            status=TraceSpan.STATUS_OK if st.get("status") != "error" else TraceSpan.STATUS_ERROR,
                            started_at=t_start, ended_at=t_start + timedelta(milliseconds=t_dur),
                            detail={
                                "tool_name": t_name, "tool_status": st.get("status"),
                                "side_effect_level": st.get("side_effect_level"), "round": st.get("round"),
                                "truncated": st.get("truncated"), "error_code": st.get("error_code"),
                            },
                        ))
                        cursor_ms += t_dur

            for leftover_steps in steps_by_round.values():
                for st in leftover_steps:
                    t_dur = _ms_int(st.get("elapsed_ms"), 0)
                    t_name = str(st.get("tool") or "unknown")
                    t_parent = round_parent_spans.get(int(st.get("round") or 1), root_span.otel_span_id)
                    emitted.append(add_span(
                        otel_session, otel_trace, f"tool.{t_name}", duration_ms=t_dur, span_kind="TOOL",
                        parent_span_id=t_parent,
                        status=TraceSpan.STATUS_ERROR if st.get("status") == "error" else TraceSpan.STATUS_OK,
                        started_at=base_dt + timedelta(milliseconds=cursor_ms),
                        ended_at=base_dt + timedelta(milliseconds=cursor_ms + t_dur),
                        detail={"tool_name": t_name, "tool_status": st.get("status"), "round": st.get("round"), "error_code": st.get("error_code")},
                    ))

            await finish_trace(otel_session, otel_trace, status=trace_status, duration_ms=total_ms, cost_cny=total_cost, fail_reason=trace.get("error_kind"))
            from app.ai.harness.loop.trajectory import persist_study_chat_trajectory_safe

            persisted_traj_id, persisted_traj_code = await persist_study_chat_trajectory_safe(
                otel_session, turn, otel_trace=otel_trace, row=row, message_id=message_id, status=status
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

