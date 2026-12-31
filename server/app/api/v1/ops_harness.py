"""Owner-only Harness Triage API (Tab 1: North Star SLO, Tools/MCP, 4-Zone/Routing, TurnFuse/Subagents)."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.cache_metrics import summarize_cache_and_reasoning
from app.ai.rsi.meta_eval import compute_agent_usability_slo
from app.ai.rsi.tool_reliability import collect_tool_call_clusters
from app.ai.telemetry.agent_metrics import percentile
from app.ai.telemetry.trajectory_metrics import (
    aggregate_trajectory_spans,
    classify_stop_reason_bucket,
    is_fuse_interruption,
)
from app.api.deps import require_local_owner
from app.db import get_session
from app.models.checkpoint import AgentCheckpoint
from app.models.metric import AgentMetric
from app.models.project_analysis import WorkerHeartbeat
from app.models.system_diagnostic import SystemDiagnostic
from app.models.trace import Trace, TraceSpan
from app.models.workspace import Workspace
from app.platform.db.observability_retention import collect_observability_table_stats
from app.platform.runtime.runtime_probes import runtime_probes_snapshot
from app.platform.security.chat_secret_guard import redact_telemetry_text

router = APIRouter()
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{1,40}$")


def _cutoff(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


async def _health_bar(session: AsyncSession) -> dict[str, Any]:
    db_ok = True
    try:
        async with session.begin_nested():
            await session.execute(select(1))
    except Exception:
        db_ok = False

    worker = {"alive": False, "age_seconds": None}
    try:
        async with session.begin_nested():
            beat = (
                await session.execute(select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_seen_at.desc()).limit(1))
            ).scalar_one_or_none()
            if beat and beat.last_seen_at:
                seen = beat.last_seen_at if beat.last_seen_at.tzinfo else beat.last_seen_at.replace(tzinfo=timezone.utc)
                age = max(0, int((datetime.now(timezone.utc) - seen).total_seconds()))
                worker = {"alive": age < 120, "age_seconds": age}
    except Exception:
        pass

    edge = {"online_devices": 0, "avg_rtt_ms": None, "pending_rpcs": 0}
    try:
        from app.domains.devices.ws_hub import get_edge_ws_hub
        from app.domains.devices.ws_telemetry import build_edge_fleet_summary

        ef = build_edge_fleet_summary(get_edge_ws_hub())
        edge = {
            "online_devices": int(ef.get("online_devices") or 0),
            "avg_rtt_ms": ef.get("avg_rtt_ms"),
            "pending_rpcs": int(ef.get("pending_rpcs") or 0),
        }
    except Exception:
        pass

    judge = {"configured": False, "tripped": False, "model": None}
    try:
        from app.ai.rsi.online_judge import check_judge_safety_fuse

        async with session.begin_nested():
            fuse = await check_judge_safety_fuse(session)
        judge = {
            "configured": bool(fuse.get("judge_configured")),
            "tripped": bool(fuse.get("tripped")),
            "model": fuse.get("judge_model") or fuse.get("judge_source"),
        }
    except Exception:
        pass

    storage = {"total_mb": 0.0, "top_table": None, "top_table_pct": 0.0}
    try:
        st = await collect_observability_table_stats(session)
        total_mb = float(st.get("total_mb") or 0.0)
        tables = st.get("tables") if isinstance(st.get("tables"), dict) else {}
        top_name, top_mb = None, 0.0
        for name, info in tables.items():
            mb = float((info or {}).get("total_mb") or 0.0) if isinstance(info, dict) else 0.0
            if mb > top_mb:
                top_name, top_mb = name, mb
        storage = {
            "total_mb": round(total_mb, 2),
            "top_table": top_name,
            "top_table_pct": round(100.0 * top_mb / total_mb, 1) if total_mb > 0 else 0.0,
        }
    except Exception:
        pass

    active_alerts = 0
    try:
        from app.models.alert import AlertCondition

        async with session.begin_nested():
            await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            active_alerts = int(
                await session.scalar(
                    select(func.count()).select_from(AlertCondition).where(AlertCondition.incident_state != "NORMAL")
                )
                or 0
            )
    except Exception:
        pass

    probes = runtime_probes_snapshot()
    return {
        "db_ok": db_ok,
        "worker": worker,
        "edge_fleet": edge,
        "judge": judge,
        "storage": storage,
        "active_alerts": active_alerts,
        "process_rss_mb": probes.get("process_rss_mb"),
    }


async def _collect_four_zone_breaks(
    session: AsyncSession,
    *,
    cutoff: datetime,
    model: str | None,
    release_sha: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], list[str]]:
    non_fixture = or_(AgentMetric.provider.is_distinct_from("fixture"), AgentMetric.billing_call_id.is_not(None))
    avail_rows = (
        await session.execute(
            select(AgentMetric.model)
            .where(
                AgentMetric.is_eval.is_(False),
                AgentMetric.created_at >= cutoff,
                non_fixture,
                AgentMetric.model.is_not(None),
                func.trim(AgentMetric.model) != "",
            )
            .distinct()
            .order_by(AgentMetric.model.asc())
            .limit(80)
        )
    ).scalars().all()
    available_models = [str(m).strip() for m in avail_rows if m and str(m).strip()]

    conds = [AgentMetric.is_eval.is_(False), AgentMetric.created_at >= cutoff, non_fixture]
    if model:
        if model.strip().lower() == "unknown":
            conds.append(func.coalesce(func.nullif(func.trim(AgentMetric.model), ""), "unknown") == "unknown")
        else:
            conds.append(AgentMetric.model == model)
    safe_sha = (release_sha or "").strip()
    if safe_sha and _HEX_SHA_RE.fullmatch(safe_sha):
        conds.append(AgentMetric.release_sha.startswith(safe_sha[:12], autoescape=True))
    metrics = list(
        (
            await session.execute(
                select(AgentMetric).where(*conds).order_by(AgentMetric.created_at.desc()).limit(2000)
            )
        )
        .scalars()
        .all()
    )
    cache_summary = summarize_cache_and_reasoning(metrics)
    stream_ttfts = [int(m.ttft_ms) for m in metrics if m.stream and isinstance(m.ttft_ms, int) and m.ttft_ms >= 0]
    reasoning_share = None
    total_comp = sum(max(0, int(m.completion_tokens or 0)) for m in metrics)
    total_reas = sum(max(0, int(m.reasoning_tokens or 0)) for m in metrics)
    denom = max(total_comp, total_reas)
    if denom > 0:
        reasoning_share = round(100.0 * min(1.0, total_reas / denom), 1)
    stream_stats = {
        "ttft_p50_ms": percentile(stream_ttfts, 0.50),
        "ttft_p95_ms": percentile(stream_ttfts, 0.95),
        "avg_output_tps": cache_summary.get("avg_output_tps"),
        "reasoning_token_share_pct": reasoning_share,
    }

    break_rows = [
        m for m in metrics if m.prefix_break_zone and m.prefix_break_zone not in ("none", "cold_start")
    ][:25]
    trace_refs_by_tid: dict[str, str] = {}
    tids = {str(m.trace_id).strip() for m in break_rows if m.trace_id}
    if tids:
        matched = (
            await session.execute(
                select(Trace.otel_trace_id, Trace.short_code).where(
                    Trace.is_eval.is_(False),
                    or_(Trace.otel_trace_id.in_(tids), Trace.short_code.in_(tids)),
                )
            )
        ).all()
        for otel_id, sc in matched:
            if otel_id:
                trace_refs_by_tid[str(otel_id)] = str(sc)
            if sc:
                trace_refs_by_tid[str(sc)] = str(sc)

    samples: list[dict[str, Any]] = []
    for m in break_rows[:12]:
        raw_tid = str(m.trace_id or "").strip()
        tr_ref = trace_refs_by_tid.get(raw_tid) or (raw_tid if raw_tid.startswith("TR-") else None)
        exp_tok = int(m.expected_cacheable_tokens or 0)
        cached_tok = int(m.cached_tokens or 0)
        lost_tok = max(0, exp_tok - cached_tok) if exp_tok > 0 else 0
        samples.append(
            {
                "metric_id": m.id,
                "zone": m.prefix_break_zone,
                "model": m.model,
                "expected_cacheable_tokens": exp_tok,
                "cached_tokens": cached_tok,
                "lost_cache_tokens": lost_tok,
                "cache_hit_rate": m.cache_hit_rate,
                "trace_ref": tr_ref,
                "created_at": _iso(m.created_at),
            }
        )
    return cache_summary, samples, stream_stats, available_models


async def _collect_routing_and_checkpoints(
    session: AsyncSession,
    *,
    cutoff: datetime,
    model: str | None = None,
) -> tuple[dict[str, Any], dict[str, int]]:
    # Scope strictly to canonical `router.hybrid` spans (avoid double-counting sibling `routing.hybrid_intent`)
    router_rows = (
        await session.execute(
            select(TraceSpan.detail, TraceSpan.duration_ms)
            .join(Trace, TraceSpan.trace_id == Trace.id)
            .join(Workspace, Trace.workspace_id == Workspace.id)
            .where(
                Trace.is_eval.is_(False),
                Workspace.is_eval.is_(False),
                Trace.started_at >= cutoff,
                TraceSpan.name == "router.hybrid",
            )
            .order_by(TraceSpan.id.desc())
            .limit(1000)
        )
    ).all()
    mode_counts: Counter[str] = Counter()
    router_durs: list[int] = []
    for det, dur in router_rows:
        if isinstance(dur, int) and dur >= 0:
            router_durs.append(dur)
        d = det if isinstance(det, dict) else {}
        tier = str(d.get("tier") or d.get("tier_used") or "rule").strip().lower()
        if "clarification" in tier:
            mode_counts["clarification_gate"] += 1
        elif "llm" in tier or "flash" in tier or "tier2" in tier or "tier3" in tier:
            mode_counts["llm_fallback"] += 1
        elif "proto" in tier:
            mode_counts["prototype"] += 1
        else:
            mode_counts["fast_rule"] += 1

    low_conf_preds: list[Any] = [
        SystemDiagnostic.is_eval.is_(False),
        SystemDiagnostic.category == SystemDiagnostic.CATEGORY_ROUTING_LOW_CONF,
        SystemDiagnostic.created_at >= cutoff,
    ]
    if model:
        low_conf_preds.append(SystemDiagnostic.model == model)
    low_conf_total = int(
        await session.scalar(select(func.count()).select_from(SystemDiagnostic).where(*low_conf_preds)) or 0
    )
    low_conf_rows = (
        await session.execute(
            select(SystemDiagnostic).where(*low_conf_preds).order_by(SystemDiagnostic.created_at.desc()).limit(8)
        )
    ).scalars().all()
    diag_otel_ids = {
        str(row.summary.get("otel_trace_id")).strip()
        for row in low_conf_rows
        if isinstance(row.summary, dict) and row.summary.get("otel_trace_id")
    }
    diag_trace_map: dict[str, str] = {}
    if diag_otel_ids:
        tr_matches = (
            await session.execute(
                select(Trace.otel_trace_id, Trace.short_code).where(
                    Trace.is_eval.is_(False),
                    or_(Trace.otel_trace_id.in_(diag_otel_ids), Trace.short_code.in_(diag_otel_ids)),
                )
            )
        ).all()
        for otel_id, sc in tr_matches:
            if otel_id:
                diag_trace_map[str(otel_id)] = str(sc)
            if sc:
                diag_trace_map[str(sc)] = str(sc)
    low_conf_samples = []
    for row in low_conf_rows:
        s = row.summary if isinstance(row.summary, dict) else {}
        rp = row.repro_payload if isinstance(row.repro_payload, dict) else {}
        ctx_rp = rp.get("context") if isinstance(rp.get("context"), dict) else {}
        cands = ctx_rp.get("candidates") if isinstance(ctx_rp.get("candidates"), list) else []
        chosen = s.get("candidate") or (cands[0] if cands else None) or s.get("route") or s.get("chosen")
        headline = s.get("headline") or (f"路由澄清 · {chosen}" if chosen else row.error_code or "低置信路由")
        raw_tid = str(s.get("otel_trace_id") or "").strip()
        resolved_ref = s.get("trace_ref") or s.get("short_code") or (diag_trace_map.get(raw_tid) if raw_tid else None)
        low_conf_samples.append(
            {
                "id": row.id,
                "headline": redact_telemetry_text(headline, max_len=140),
                "confidence": s.get("confidence"),
                "chosen_route": chosen,
                "trace_ref": resolved_ref,
                "created_at": _iso(row.created_at),
            }
        )

    routing = {
        "total_calls": len(router_rows),
        "fast_rule_calls": mode_counts["fast_rule"],
        "prototype_calls": mode_counts["prototype"],
        "clarification_calls": mode_counts["clarification_gate"],
        "llm_fallback_calls": mode_counts["llm_fallback"],
        "p95_ms": percentile(router_durs, 0.95),
        "low_conf_count": low_conf_total,
        "low_conf_samples": low_conf_samples,
    }

    cp_counts: dict[str, int] = {
        "ACTIVE": 0,
        "WAITING_APPROVAL": 0,
        "COMPLETED": 0,
        "INTERRUPTED": 0,
        "FORKED": 0,
    }
    try:
        async with session.begin_nested():
            rows = (
                await session.execute(
                    select(AgentCheckpoint.status, func.count())
                    .join(Workspace, AgentCheckpoint.workspace_id == Workspace.id)
                    .where(Workspace.is_eval.is_(False), AgentCheckpoint.created_at >= cutoff)
                    .group_by(AgentCheckpoint.status)
                )
            ).all()
            for st, cnt in rows:
                cp_counts[str(st)] = int(cnt or 0)
    except Exception:
        pass
    return routing, cp_counts


@router.get("/ops/harness/triage")
async def ops_harness_triage(
    days: int = Query(14, ge=1, le=90),
    model: str | None = Query(None, max_length=120),
    release_sha: str | None = Query(None, max_length=40),
    include_expected_guard: bool = Query(False),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only Tab 1 Harness Triage aggregate across SLO, tools/MCP, 4-zone/routing & TurnFuse."""
    cutoff = _cutoff(days)
    safe_sha = (release_sha or "").strip()
    valid_sha = safe_sha if (safe_sha and _HEX_SHA_RE.fullmatch(safe_sha)) else None
    health = await _health_bar(session)

    slo: dict[str, Any] = {
        "total_turns": 0,
        "effective_successful_turns": 0,
        "effective_turn_success_rate_pct": None,
        "study_chat_cost_cny": 0.0,
        "cost_per_successful_turn_cny": None,
        "failure_breakdown": {},
    }
    try:
        async with session.begin_nested():
            slo = await compute_agent_usability_slo(session, cutoff=cutoff)
    except Exception:
        pass

    cache_summary, break_samples, stream_stats, available_models = await _collect_four_zone_breaks(
        session, cutoff=cutoff, model=model, release_sha=valid_sha
    )

    clusters, tool_stats = await collect_tool_call_clusters(
        session, cutoff=cutoff, limit=30, current_sha=valid_sha, model=model
    )
    visible_clusters = (
        clusters if include_expected_guard else [c for c in clusters if c.get("error_family") != "expected_guard"]
    )

    # Bounded direct TraceSpan query (avoids hydrating 800 Trace ORM objects with lazy="selectin" on 2C2G)
    span_rows = (
        await session.execute(
            select(TraceSpan, Trace.short_code, Trace.title, Trace.duration_ms, Trace.started_at)
            .join(Trace, TraceSpan.trace_id == Trace.id)
            .join(Workspace, Trace.workspace_id == Workspace.id)
            .where(Trace.is_eval.is_(False), Workspace.is_eval.is_(False), Trace.started_at >= cutoff)
            .order_by(TraceSpan.id.desc())
            .limit(3000)
        )
    ).all()
    if model:
        model_norm = model.strip().lower()
        trace_models: dict[int, set[str]] = {}
        for sp, *_rest in span_rows:
            det = sp.detail if isinstance(sp.detail, dict) else {}
            attrs = sp.attributes if isinstance(sp.attributes, dict) else {}
            m_val = det.get("reported_model") or det.get("requested_model") or det.get("model") or attrs.get("gen_ai.request.model")
            if m_val:
                trace_models.setdefault(int(sp.trace_id), set()).add(str(m_val).strip().lower())
        span_rows = [
            row for row in span_rows
            if (model_norm == "unknown" and int(row[0].trace_id) not in trace_models)
            or (model_norm in trace_models.get(int(row[0].trace_id), set()))
        ]
    span_list = [row[0] for row in span_rows]
    traj_metrics = aggregate_trajectory_spans(span_list)
    tool_eff = traj_metrics.get("tool_efficiency") or {}
    ctx_heal = traj_metrics.get("context_self_heal") or {}
    turn_out = traj_metrics.get("turn_outcomes") or {}
    turn_eff = int(turn_out.get("effective_turns") if turn_out.get("effective_turns") is not None else (turn_out.get("turns") or 0))
    zpl_cnt = int((turn_out.get("stop_reason_buckets") or {}).get("zero_progress_loop") or 0)
    zpl_rate = round(100.0 * zpl_cnt / turn_eff, 1) if turn_eff > 0 else None

    fuse_samples: list[dict[str, Any]] = []
    seen_fuse_refs: set[str] = set()
    for span, sc, title, dur_ms, started_at in span_rows:
        if sc in seen_fuse_refs:
            continue
        det = span.detail if isinstance(span.detail, dict) else {}
        raw_sr = det.get("react_stop_reason") or det.get("turn_stop_reason") or det.get("stop_reason")
        if raw_sr and is_fuse_interruption(str(raw_sr)):
            seen_fuse_refs.add(sc)
            fuse_samples.append(
                {
                    "trace_ref": sc,
                    "title": redact_telemetry_text(title, max_len=100),
                    "stop_reason": classify_stop_reason_bucket(str(raw_sr)),
                    "raw_stop_reason": str(raw_sr),
                    "duration_ms": dur_ms,
                    "started_at": _iso(started_at),
                }
            )
            if len(fuse_samples) >= 10:
                break

    routing, checkpoints = await _collect_routing_and_checkpoints(session, cutoff=cutoff, model=model)
    probes = runtime_probes_snapshot()

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": days,
        "available_models": available_models,
        "filters": {"model": model, "release_sha": valid_sha, "include_expected_guard": include_expected_guard},
        "health_bar": health,
        "north_star": {
            "slo": slo,
            "cache": cache_summary,
            "stream": stream_stats,
            "tools": {
                "total_calls": tool_stats.get("total_calls", 0),
                "actionable_errors": tool_stats.get("actionable_errors", 0),
                "expected_guard_blocks": tool_stats.get("expected_guard_blocks", 0),
                "self_healed_errors": tool_stats.get("self_healed_errors", 0),
                "duplicate_call_rate": tool_stats.get("duplicate_call_rate"),
                "retry_waste_tokens": int(tool_eff.get("estimated_retry_waste_tokens") or 0),
            },
            "zero_progress_loop_rate_pct": zpl_rate,
        },
        "tool_triage": {
            "stats": tool_stats,
            "expected_guard_hidden_count": int(tool_stats.get("expected_guard_blocks") or 0),
            "clusters": visible_clusters[:20],
            "mcp_breakers": probes.get("mcp_breakers") or [],
        },
        "context_and_routing": {
            "cache": cache_summary,
            "break_samples": break_samples,
            "self_heal": {
                "context_shrink_rate_pct": ctx_heal.get("context_shrink_rate"),
                "observation_mask_rate_pct": ctx_heal.get("obs_masking_trigger_rate"),
                "tool_headroom_prune_rate_pct": ctx_heal.get("headroom_tool_prune_rate"),
            },
            "routing": routing,
        },
        "turn_fuse_and_subagents": {
            "trajectory": traj_metrics,
            "samples": fuse_samples,
            "checkpoints": checkpoints,
        },
    }
