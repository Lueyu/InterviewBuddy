"""Pure OpenTelemetry GenAI child-span builders for RAG and battle telemetry (zero ORM)."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from app.ai.telemetry.tracing import add_span

_SPAN_OK = "OK"


def _ms_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(round(float(value))))
    except (TypeError, ValueError):
        return default


def record_rag_pipeline_spans(
    session: Any,
    trace: Any,
    parent_span_id: str | None,
    rag_debug: Mapping[str, Any] | None,
    *,
    started_at: datetime | None = None,
) -> list[Any]:
    """Emit uniform Battle 1 RAG child spans (`A8`/`A9`) under `parent_span_id`."""
    if not isinstance(rag_debug, Mapping):
        return []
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
            parent_span_id=parent_span_id, status=str(parse_info.get("status") or _SPAN_OK),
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
            parent_span_id=parent_span_id, status=str(rw_info.get("status") or _SPAN_OK),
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
            parent_span_id=parent_span_id, status=str(hr_info.get("status") or _SPAN_OK),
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
        ce_attrs: dict[str, Any] = {
            "rag.rerank.model": str(ce_info.get("model") or "BAAI/bge-reranker-base"),
            "rag.rerank.candidates": int(ce_info.get("candidates") or 0),
            "rag.rerank.kept_count": int(ce_info.get("kept_count") or 0),
        }
        if top_score is not None:
            ce_attrs["rag.rerank.top_score"] = round(float(top_score), 5)
        emitted.append(add_span(
            session, trace, "rag.cross_encoder_rerank", duration_ms=dur, span_kind="RETRIEVAL",
            parent_span_id=parent_span_id, status=str(ce_info.get("status") or _SPAN_OK),
            started_at=cursor, ended_at=cursor + timedelta(milliseconds=dur),
            detail=dict(ce_info), attributes=ce_attrs,
        ))
    return emitted


def _first_mapping(source: Mapping[str, Any], *keys: str) -> Mapping[str, Any] | None:
    for key in keys:
        val = source.get(key)
        if isinstance(val, Mapping):
            return val
    return None


def record_battle_spans(
    session: Any,
    trace: Any,
    parent_span_id: str | None,
    battle_telemetry: Mapping[str, Any] | None,
    *,
    started_at: datetime | None = None,
    rag_parent_span_id: str | None = None,
    rag_started_at: datetime | None = None,
    router_parent_span_id: str | None = None,
    router_started_at: datetime | None = None,
) -> list[Any]:
    """Emit all present Battle 1-3 child spans (`A8`/`A9`/`B9`/`B10`/`C8`) with uniform OTel attributes."""
    if not isinstance(battle_telemetry, Mapping):
        return []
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
            session, trace, rag_parent_span_id or parent_span_id, rag_payload,
            started_at=rag_started_at or cursor,
        )
        emitted.extend(rag_spans)
        if rag_started_at is None:
            cursor = cursor + timedelta(milliseconds=sum(int(s.duration_ms or 0) for s in rag_spans))

    route_info = _first_mapping(battle_telemetry, "routing_hybrid_intent", "hybrid_router")
    if route_info is not None and any(k in route_info for k in ("tier_used", "route_mode", "confidence", "cache_hit")):
        dur = _ms_int(route_info.get("duration_ms") or route_info.get("elapsed_ms") or route_info.get("latency_ms"), 0)
        attrs: dict[str, Any] = {
            "routing.tier_used": str(route_info.get("tier_used") or "unknown"),
            "routing.route_mode": str(route_info.get("route_mode") or "deterministic"),
            "routing.cache_hit": bool(route_info.get("cache_hit", False)),
        }
        if route_info.get("confidence") is not None:
            attrs["routing.confidence"] = round(float(route_info["confidence"]), 4)
        r_at = router_started_at or cursor
        emitted.append(add_span(
            session, trace, "routing.hybrid_intent", duration_ms=dur, span_kind="ROUTER",
            parent_span_id=router_parent_span_id or parent_span_id, status=str(route_info.get("status") or _SPAN_OK),
            started_at=r_at, ended_at=r_at + timedelta(milliseconds=dur),
            detail=dict(route_info), attributes=attrs,
        ))
        if router_started_at is None:
            cursor = cursor + timedelta(milliseconds=dur)

    wf_info = _first_mapping(battle_telemetry, "workflow_semantic_eval", "conditional_state")
    if wf_info is not None and any(k in wf_info for k in ("signal_source", "transition", "core_mechanism_depth")):
        signals = wf_info.get("signals") if isinstance(wf_info.get("signals"), Mapping) else {}
        dur = _ms_int(wf_info.get("duration_ms") or wf_info.get("latency_ms"), 0)
        depth_val = wf_info.get("core_mechanism_depth", signals.get("core_mechanism_depth"))
        tradeoff_val = wf_info.get("tradeoff_awareness", signals.get("tradeoff_awareness"))
        wf_attrs = {
            "workflow.signal_source": str(wf_info.get("signal_source") or "unknown"),
            "workflow.transition": str(wf_info.get("transition") or "unknown"),
            **({"workflow.core_mechanism_depth": str(depth_val)} if depth_val is not None else {}),
            **({"workflow.tradeoff_awareness": str(tradeoff_val)} if tradeoff_val is not None else {}),
        }
        emitted.append(add_span(
            session, trace, "workflow.semantic_signal_eval", duration_ms=dur, span_kind="INTERNAL",
            parent_span_id=parent_span_id, status=str(wf_info.get("status") or _SPAN_OK),
            started_at=cursor, ended_at=cursor + timedelta(milliseconds=dur),
            detail=dict(wf_info), attributes=wf_attrs,
        ))
        cursor = cursor + timedelta(milliseconds=dur)

    mem_info = _first_mapping(battle_telemetry, "memory_async_extract_nli", "memory_nli")
    if mem_info is not None and any(k in mem_info for k in ("extracted_count", "nli_decisions")):
        dur = _ms_int(mem_info.get("duration_ms") or mem_info.get("latency_ms"), 0)
        mem_attrs = {
            "memory.extracted_count": int(mem_info.get("extracted_count") or 0),
            "memory.nli_decisions": mem_info.get("nli_decisions") if mem_info.get("nli_decisions") is not None else {},
        }
        emitted.append(add_span(
            session, trace, "memory.async_extract_nli", duration_ms=dur, span_kind="INTERNAL",
            parent_span_id=parent_span_id, status=str(mem_info.get("status") or _SPAN_OK),
            started_at=cursor, ended_at=cursor + timedelta(milliseconds=dur),
            detail=dict(mem_info), attributes=mem_attrs,
        ))
    return emitted


__all__ = [
    "_ms_int",
    "record_battle_spans",
    "record_rag_pipeline_spans",
]
