"""Owner-only Cognitive Health API (Tab 2: 3-Tier Memory System & Hybrid RAG Retrieval/Rerank)."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.agent_metrics import percentile
from app.ai.telemetry.trajectory_metrics import summarize_rag_cache_snapshot
from app.api.deps import require_local_owner
from app.db import get_session
from app.models.knowledge import KnowledgeDocument
from app.models.memory import MemoryItem
from app.models.metric import AgentMetric
from app.models.search_chunk import SearchChunk
from app.models.system_diagnostic import SystemDiagnostic
from app.models.trace import Event, Trace, TraceSpan
from app.models.workspace import Workspace
from app.platform.runtime.runtime_probes import runtime_probes_snapshot
from app.platform.security.chat_secret_guard import redact_telemetry_text

router = APIRouter()

_MEMORY_PIPELINE_KINDS: tuple[str, ...] = (
    "memory.extract_structured",
    "memory.nli_resolve",
    "context.epoch_compaction_v2",
    "context.pinned_facts_extract",
    "context.rolling_summary",
)
_MEMORY_SPAN_NAMES: tuple[str, ...] = (
    *_MEMORY_PIPELINE_KINDS,
    "memory.async_extract_nli",
)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _active_embedding_model_id() -> str:
    try:
        from app.ai.rag.providers.registry import get_embedding_provider

        provider = get_embedding_provider()
        return str(getattr(provider, "model_id", "") or "").strip()
    except Exception:
        return ""


async def _collect_memory_health(session: AsyncSession, *, cutoff: datetime) -> dict[str, Any]:
    # 1. 3-Tier distribution & lifecycle status (non-eval workspaces)
    tier_rows = (
        await session.execute(
            select(MemoryItem.tier, MemoryItem.status, func.count())
            .join(Workspace, MemoryItem.workspace_id == Workspace.id)
            .where(Workspace.is_eval.is_(False))
            .group_by(MemoryItem.tier, MemoryItem.status)
        )
    ).all()

    tiers: dict[str, dict[str, int]] = {
        MemoryItem.TIER_CORE: {"total": 0, "ACTIVE": 0, "CANDIDATE": 0, "SUPERSEDED": 0, "EXPIRED": 0, "DISMISSED": 0},
        MemoryItem.TIER_LONG_TERM: {"total": 0, "ACTIVE": 0, "CANDIDATE": 0, "SUPERSEDED": 0, "EXPIRED": 0, "DISMISSED": 0},
        MemoryItem.TIER_SHORT_TERM: {"total": 0, "ACTIVE": 0, "CANDIDATE": 0, "SUPERSEDED": 0, "EXPIRED": 0, "DISMISSED": 0},
    }
    total_items = 0
    active_items = 0
    for tier, status, cnt in tier_rows:
        t_key = str(tier or MemoryItem.TIER_LONG_TERM)
        s_key = str(status or MemoryItem.STATUS_ACTIVE)
        c = int(cnt or 0)
        total_items += c
        if s_key == MemoryItem.STATUS_ACTIVE:
            active_items += c
        bucket = tiers.setdefault(t_key, {"total": 0})
        bucket["total"] = bucket.get("total", 0) + c
        bucket[s_key] = bucket.get(s_key, 0) + c

    # 2. 14d active recall coverage
    accessed_active = int(
        await session.scalar(
            select(func.count())
            .select_from(MemoryItem)
            .join(Workspace, MemoryItem.workspace_id == Workspace.id)
            .where(
                Workspace.is_eval.is_(False),
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.last_accessed_at >= cutoff,
            )
        )
        or 0
    )
    active_recall_pct = round(100.0 * accessed_active / active_items, 1) if active_items > 0 else None

    # 3. Embedding model alignment across ACTIVE long_term/short_term items
    active_emb_model = _active_embedding_model_id()
    emb_rows = (
        await session.execute(
            select(MemoryItem.embedding_model, func.count())
            .join(Workspace, MemoryItem.workspace_id == Workspace.id)
            .where(
                Workspace.is_eval.is_(False),
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.tier != MemoryItem.TIER_CORE,
            )
            .group_by(MemoryItem.embedding_model)
        )
    ).all()
    emb_models: dict[str, int] = {}
    embedded_count = 0
    mismatch_count = 0
    for model_name, cnt in emb_rows:
        m_str = str(model_name or "").strip()
        c = int(cnt or 0)
        emb_models[m_str or "unembedded"] = c
        if m_str:
            embedded_count += c
            if active_emb_model and m_str != active_emb_model:
                mismatch_count += c

    # 4. Pipeline metrics: production memory/compaction calls write `span_name` into `AgentMetric.kind`,
    #    while `memory.async_extract_nli` / `context.rolling_summary` also emit `TraceSpan` rows.
    by_pipe: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "errors": 0, "durs": [], "sample_tid": None, "error_tid": None}
    )
    metric_rows = (
        await session.execute(
            select(AgentMetric.kind, AgentMetric.ok, AgentMetric.duration_ms, AgentMetric.trace_id)
            .where(
                AgentMetric.is_eval.is_(False),
                AgentMetric.created_at >= cutoff,
                AgentMetric.kind.in_(_MEMORY_PIPELINE_KINDS),
            )
            .order_by(AgentMetric.id.desc())
            .limit(2000)
        )
    ).all()
    tids_to_resolve: set[str] = set()
    for kind, ok, dur, tid in metric_rows:
        b = by_pipe[str(kind)]
        b["calls"] += 1
        if isinstance(dur, int) and dur >= 0:
            b["durs"].append(dur)
        t_str = str(tid or "").strip() or None
        if t_str and b["sample_tid"] is None:
            b["sample_tid"] = t_str
            tids_to_resolve.add(t_str)
        if not ok:
            b["errors"] += 1
            if t_str and b["error_tid"] is None:
                b["error_tid"] = t_str
                tids_to_resolve.add(t_str)

    # Supplement with TraceSpan rows (e.g. `memory.async_extract_nli` or explicit traced spans)
    span_rows = (
        await session.execute(
            select(TraceSpan.name, TraceSpan.status, TraceSpan.duration_ms, Trace.short_code, TraceSpan.detail)
            .join(Trace, TraceSpan.trace_id == Trace.id)
            .join(Workspace, Trace.workspace_id == Workspace.id)
            .where(
                Trace.is_eval.is_(False),
                Workspace.is_eval.is_(False),
                Trace.started_at >= cutoff,
                TraceSpan.name.in_(_MEMORY_SPAN_NAMES),
            )
            .order_by(TraceSpan.id.desc())
            .limit(1000)
        )
    ).all()
    metric_backed = {k for k, v in by_pipe.items() if v["calls"] > 0}
    span_trace_by_pipe: dict[str, str] = {}
    span_err_trace_by_pipe: dict[str, str] = {}
    for name, st, dur, sc, det in span_rows:
        det_d = det if isinstance(det, dict) else {}
        comp_mode = str(det_d.get("compaction_mode") or "").lower()
        if name == "context.rolling_summary" and comp_mode.startswith("llm_unified"):
            target = "context.epoch_compaction_v2"
        elif name == "memory.async_extract_nli":
            target = "memory.nli_resolve"
        else:
            target = str(name)
        b = by_pipe[target]
        if target not in metric_backed:
            b["calls"] += 1
            if isinstance(dur, int) and dur > 0:
                b["durs"].append(dur)
            if st == TraceSpan.STATUS_ERROR:
                b["errors"] += 1
        if sc:
            if target not in span_trace_by_pipe:
                span_trace_by_pipe[target] = str(sc)
            if st == TraceSpan.STATUS_ERROR and target not in span_err_trace_by_pipe:
                span_err_trace_by_pipe[target] = str(sc)

    tid_to_sc: dict[str, str] = {}
    if tids_to_resolve:
        matched = (
            await session.execute(
                select(Trace.otel_trace_id, Trace.short_code).where(
                    Trace.is_eval.is_(False),
                    or_(Trace.otel_trace_id.in_(tids_to_resolve), Trace.short_code.in_(tids_to_resolve)),
                )
            )
        ).all()
        for otel_id, sc in matched:
            if otel_id:
                tid_to_sc[str(otel_id)] = str(sc)
            if sc:
                tid_to_sc[str(sc)] = str(sc)

    ev_rows = (
        await session.execute(
            select(Event.kind, func.count())
            .join(Workspace, Event.workspace_id == Workspace.id)
            .where(Workspace.is_eval.is_(False), Event.created_at >= cutoff, Event.kind.like("memory.%"))
            .group_by(Event.kind)
        )
    ).all()
    event_counts = {str(k): int(c or 0) for k, c in ev_rows}
    probe_mem = runtime_probes_snapshot().get("memory") or {}

    pipelines = []
    for pname in _MEMORY_PIPELINE_KINDS:
        b = by_pipe[pname]
        degraded = 0
        if pname == "memory.nli_resolve":
            degraded = int(probe_mem.get("nli_degraded_no_supersede") or 0) + int(probe_mem.get("nli_lexical_fallback") or 0)
        elif pname == "context.epoch_compaction_v2":
            degraded = int(probe_mem.get("epoch_llm_fail_open") or 0)
        raw_tid = b["error_tid"] or b["sample_tid"]
        sample_ref = (
            (tid_to_sc.get(raw_tid) or (raw_tid if raw_tid and raw_tid.startswith("TR-") else None))
            or span_err_trace_by_pipe.get(pname)
            or span_trace_by_pipe.get(pname)
        )
        pipelines.append(
            {
                "name": pname,
                "calls": b["calls"],
                "errors": b["errors"],
                "degraded_fallbacks": degraded,
                "p95_ms": percentile(b["durs"], 0.95),
                "sample_trace_ref": sample_ref,
            }
        )
    pipelines.sort(
        key=lambda p: (
            -(1 if p["errors"] > 0 else 0),
            -(1 if p["degraded_fallbacks"] > 0 else 0),
            -p["errors"],
            -p["degraded_fallbacks"],
            -p["calls"],
        )
    )

    return {
        "total_items": total_items,
        "active_items": active_items,
        "accessed_active_in_window": accessed_active,
        "active_recall_pct": active_recall_pct,
        "tiers": tiers,
        "embedding_alignment": {
            "active_model": active_emb_model or None,
            "embedded_active_items": embedded_count,
            "mismatch_count": mismatch_count,
            "by_model": emb_models,
        },
        "nli_summary": {
            "total_resolutions": by_pipe["memory.nli_resolve"]["calls"],
            "degraded_no_supersede": int(probe_mem.get("nli_degraded_no_supersede") or 0),
            "lexical_fallback": int(probe_mem.get("nli_lexical_fallback") or 0),
            "epoch_fail_open": int(probe_mem.get("epoch_llm_fail_open") or 0),
            "events": event_counts,
        },
        "pipelines": pipelines,
    }


async def _collect_rag_health(session: AsyncSession, *, cutoff: datetime) -> dict[str, Any]:
    # Reuse canonical `summarize_rag_cache_snapshot` reading `l1_query_embed` & `l2_retrieval`
    cache_snap = summarize_rag_cache_snapshot()
    l1 = cache_snap.get("l1_query_embed") or {}
    l2 = cache_snap.get("l2_retrieval") or {}
    l1_hits, l1_misses = int(l1.get("hits") or 0), int(l1.get("misses") or 0)
    l2_hits, l2_misses = int(l2.get("hits") or 0), int(l2.get("misses") or 0)
    l1_total = l1_hits + l1_misses
    l2_total = l2_hits + l2_misses
    req_denom = max(l2_total, l1_total)
    combined_hit_pct = round(100.0 * min(1.0, (l2_hits + l1_hits) / req_denom), 1) if req_denom > 0 else None

    # Scope end-to-end RAG latency to parent `rag.parallel_gather` spans (fallback to `rag.%` only if none exist)
    rag_spans = (
        await session.execute(
            select(TraceSpan.duration_ms, TraceSpan.status)
            .join(Trace, TraceSpan.trace_id == Trace.id)
            .join(Workspace, Trace.workspace_id == Workspace.id)
            .where(
                Trace.is_eval.is_(False),
                Workspace.is_eval.is_(False),
                Trace.started_at >= cutoff,
                TraceSpan.name == "rag.parallel_gather",
            )
            .order_by(TraceSpan.id.desc())
            .limit(2000)
        )
    ).all()
    if not rag_spans:
        rag_spans = (
            await session.execute(
                select(TraceSpan.duration_ms, TraceSpan.status)
                .join(Trace, TraceSpan.trace_id == Trace.id)
                .join(Workspace, Trace.workspace_id == Workspace.id)
                .where(
                    Trace.is_eval.is_(False),
                    Workspace.is_eval.is_(False),
                    Trace.started_at >= cutoff,
                    TraceSpan.name.like("rag.%"),
                )
                .order_by(TraceSpan.id.desc())
                .limit(2000)
            )
        ).all()
    rag_durs = [int(d) for d, _ in rag_spans if isinstance(d, int) and d >= 0]
    rag_errors = sum(1 for _, st in rag_spans if st == TraceSpan.STATUS_ERROR)

    # Chunk & KnowledgeDocument vector coverage (keep public workspace_id IS NULL while excluding eval workspaces)
    non_eval_chunk = or_(SearchChunk.workspace_id.is_(None), Workspace.is_eval.is_(False))
    total_chunks = int(
        await session.scalar(
            select(func.count())
            .select_from(SearchChunk)
            .outerjoin(Workspace, SearchChunk.workspace_id == Workspace.id)
            .where(non_eval_chunk)
        )
        or 0
    )
    embedded_chunks = int(
        await session.scalar(
            select(func.count())
            .select_from(SearchChunk)
            .outerjoin(Workspace, SearchChunk.workspace_id == Workspace.id)
            .where(non_eval_chunk, SearchChunk.embedding_json.is_not(None), SearchChunk.embedding_model != "")
        )
        or 0
    )
    vector_cov_pct = round(100.0 * embedded_chunks / total_chunks, 1) if total_chunks > 0 else None

    doc_rows = (
        await session.execute(
            select(KnowledgeDocument.status, func.count())
            .outerjoin(Workspace, KnowledgeDocument.workspace_id == Workspace.id)
            .where(or_(KnowledgeDocument.workspace_id.is_(None), Workspace.is_eval.is_(False)))
            .group_by(KnowledgeDocument.status)
        )
    ).all()
    doc_status = {str(st): int(cnt or 0) for st, cnt in doc_rows}
    pending_index_docs = sum(doc_status.get(k, 0) for k in ("UPLOADED", "PARSING", "INDEXING"))

    rerank_raw = dict(runtime_probes_snapshot().get("rag_rerank") or {})
    rr_total = sum(int(v or 0) for v in rerank_raw.values())
    degraded_rr = int(rerank_raw.get("degraded_bm25") or 0) + int(rerank_raw.get("degraded_rrf") or 0)
    degraded_rr_pct = round(100.0 * degraded_rr / rr_total, 1) if rr_total > 0 else None
    refused_pct = round(100.0 * int(rerank_raw.get("refused") or 0) / rr_total, 1) if rr_total > 0 else None

    miss_preds = (
        SystemDiagnostic.is_eval.is_(False),
        SystemDiagnostic.category == SystemDiagnostic.CATEGORY_RAG_MISS,
        SystemDiagnostic.created_at >= cutoff,
    )
    miss_total = int(await session.scalar(select(func.count()).select_from(SystemDiagnostic).where(*miss_preds)) or 0)
    miss_rows = (
        await session.execute(
            select(SystemDiagnostic).where(*miss_preds).order_by(SystemDiagnostic.created_at.desc()).limit(15)
        )
    ).scalars().all()
    miss_otel_ids = {
        str(row.summary.get("otel_trace_id")).strip()
        for row in miss_rows
        if isinstance(row.summary, dict) and row.summary.get("otel_trace_id")
    }
    miss_trace_map: dict[str, str] = {}
    if miss_otel_ids:
        tr_matches = (
            await session.execute(
                select(Trace.otel_trace_id, Trace.short_code).where(
                    Trace.is_eval.is_(False),
                    or_(Trace.otel_trace_id.in_(miss_otel_ids), Trace.short_code.in_(miss_otel_ids)),
                )
            )
        ).all()
        for otel_id, sc in tr_matches:
            if otel_id:
                miss_trace_map[str(otel_id)] = str(sc)
            if sc:
                miss_trace_map[str(sc)] = str(sc)
    miss_samples = []
    for row in miss_rows:
        s = row.summary if isinstance(row.summary, dict) else {}
        rp = row.repro_payload if isinstance(row.repro_payload, dict) else {}
        rp_in = rp.get("input") if isinstance(rp.get("input"), dict) else {}
        src_kinds = rp_in.get("source_kinds") if isinstance(rp_in.get("source_kinds"), list) else []
        raw_q = rp_in.get("query") or s.get("query") or s.get("headline") or "知识库未命中"
        score_val = s["top_ce_score"] if s.get("top_ce_score") is not None else s.get("best_score")
        if score_val is None:
            score_val = s.get("term_coverage")
        docs_ret = s["documents_returned"] if s.get("documents_returned") is not None else s.get("chunks_returned", 0)
        if s.get("rerank_unavailable"):
            rr_mode = "rerank_unavailable"
        elif s.get("abstained"):
            rr_mode = "refused"
        else:
            rr_mode = str(s.get("rerank_status") or s.get("mode") or "bm25_degraded")
        reason_txt = (
            "Cross-Encoder 不可用退化 BM25"
            if s.get("rerank_unavailable")
            else "召回分低于阈值触发拒答"
            if s.get("abstained")
            else str(s.get("reason") or row.error_code or "召回低于阈值")
        )
        raw_tid = str(s.get("otel_trace_id") or "").strip()
        resolved_ref = s.get("trace_ref") or s.get("short_code") or (miss_trace_map.get(raw_tid) if raw_tid else None)
        miss_samples.append(
            {
                "id": row.id,
                "query_preview": redact_telemetry_text(raw_q, max_len=120),
                "domain": " / ".join(str(k) for k in src_kinds[:2]) if src_kinds else str(s.get("domain") or "知识库"),
                "rerank_mode": rr_mode,
                "chunks_returned": int(docs_ret or 0),
                "coverage_or_score": float(score_val) if score_val is not None else None,
                "duration_ms": row.duration_ms or (int(s["total_ms"]) if s.get("total_ms") is not None else None),
                "reason": redact_telemetry_text(reason_txt, max_len=140),
                "trace_ref": resolved_ref,
                "created_at": _iso(row.created_at),
            }
        )

    return {
        "caches": {"l1": l1, "l2": l2, "combined_hit_rate_pct": combined_hit_pct},
        "retrieval": {"calls": len(rag_spans), "errors": rag_errors, "p95_ms": percentile(rag_durs, 0.95)},
        "rerank": {
            "counts": rerank_raw,
            "total": rr_total,
            "degraded_rate_pct": degraded_rr_pct,
            "refused_rate_pct": refused_pct,
        },
        "index_coverage": {
            "total_chunks": total_chunks,
            "embedded_chunks": embedded_chunks,
            "vector_coverage_pct": vector_cov_pct,
            "documents_by_status": doc_status,
            "pending_index_docs": pending_index_docs,
            "failed_index_docs": doc_status.get("FAILED", 0),
        },
        "miss_count": miss_total,
        "miss_samples": miss_samples,
    }


@router.get("/ops/cognitive/health")
async def ops_cognitive_health(
    days: int = Query(14, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only Tab 2 Cognitive Health: 3-Tier Memory lifecycle/pipelines & Hybrid RAG retrieval/rerank."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    memory = await _collect_memory_health(session, cutoff=cutoff)
    rag = await _collect_rag_health(session, cutoff=cutoff)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": days,
        "memory": memory,
        "rag": rag,
    }
