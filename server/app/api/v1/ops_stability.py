"""Owner-only System Stability, Concurrency, Queues, Channels & Security API (Tab 4)."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.agent_metrics import percentile
from app.ai.telemetry.metrics import HTTP_REQUEST_DURATION_SECONDS, HTTP_REQUESTS_TOTAL
from app.api.deps import require_local_owner
from app.config import get_settings
from app.db import engine, get_session
from app.models.alert import AlertCondition
from app.models.api_rate_limit import ApiRateBucket
from app.models.assessment import ScoringStep
from app.models.metric import AgentMetric
from app.models.podcast import PodcastEpisode
from app.models.project_analysis import AnalysisStep, WorkerHeartbeat
from app.models.rsi import RsiEvalJob
from app.models.study_chat import StudyMessage
from app.models.study_notes import StudyNoteJob
from app.models.system_diagnostic import SystemDiagnostic
from app.models.trace import Trace
from app.platform.db.observability_retention import collect_observability_table_stats
from app.platform.runtime.runtime_probes import runtime_probes_snapshot
from app.platform.runtime.spend_fuse import get_spend_fuse_status
from app.platform.security.chat_secret_guard import redact_telemetry_text

router = APIRouter()


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _histogram_quantile_ms(buckets: list[tuple[float, float]], q: float) -> int | None:
    """Compute approximate quantile (ms) from cumulative Prometheus histogram buckets."""
    if not buckets:
        return None
    ordered = sorted(buckets, key=lambda x: x[0])
    total = ordered[-1][1]
    if total <= 0:
        return None
    target = total * q
    prev_bound, prev_count = 0.0, 0.0
    for bound, count in ordered:
        if count >= target:
            if bound == float("inf"):
                return int(round(prev_bound * 1000.0))
            span = max(1e-9, count - prev_count)
            frac = max(0.0, min(1.0, (target - prev_count) / span))
            sec = prev_bound + (bound - prev_bound) * frac
            return int(round(sec * 1000.0))
        prev_bound, prev_count = bound, count
    return None


def _collect_http_stability(request: Request) -> dict[str, Any]:
    total_req = 0
    count_4xx = 0
    count_5xx = 0
    count_403 = 0
    count_429 = 0
    for metric in HTTP_REQUESTS_TOTAL.collect():
        for sample in metric.samples:
            if not sample.name.endswith("_total"):
                continue
            val = int(sample.value or 0)
            total_req += val
            st = str(sample.labels.get("status") or "")
            if st.startswith("5"):
                count_5xx += val
            elif st.startswith("4"):
                count_4xx += val
                if st == "403":
                    count_403 += val
                elif st == "429":
                    count_429 += val

    overall_buckets: dict[float, float] = defaultdict(float)
    route_buckets: dict[str, dict[float, float]] = defaultdict(lambda: defaultdict(float))
    route_counts: dict[str, int] = defaultdict(int)
    for metric in HTTP_REQUEST_DURATION_SECONDS.collect():
        for sample in metric.samples:
            route = f"{sample.labels.get('method', '')} {sample.labels.get('path', '')}".strip()
            if sample.name.endswith("_bucket"):
                le_raw = sample.labels.get("le", "+Inf")
                le = float("inf") if le_raw == "+Inf" else float(le_raw)
                overall_buckets[le] += float(sample.value or 0.0)
                route_buckets[route][le] += float(sample.value or 0.0)
            elif sample.name.endswith("_count"):
                route_counts[route] += int(sample.value or 0)

    slow_routes = []
    for route, bmap in route_buckets.items():
        p95 = _histogram_quantile_ms(list(bmap.items()), 0.95)
        if p95 is not None and route_counts.get(route, 0) > 0:
            slow_routes.append({"route": route, "requests": route_counts[route], "p95_ms": p95})
    slow_routes.sort(key=lambda r: (r["p95_ms"], r["requests"]), reverse=True)

    err_snap = {}
    if hasattr(request.app.state, "http_error_counts"):
        try:
            err_snap = request.app.state.http_error_counts.snapshot()
        except Exception:
            err_snap = {}

    avail_pct = round(100.0 * (total_req - count_5xx) / total_req, 2) if total_req > 0 else None
    return {
        "total_requests": total_req,
        "count_4xx": count_4xx,
        "count_5xx": count_5xx,
        "count_403": count_403,
        "count_429": count_429,
        "availability_pct": avail_pct,
        "p95_ms": _histogram_quantile_ms(list(overall_buckets.items()), 0.95),
        "p99_ms": _histogram_quantile_ms(list(overall_buckets.items()), 0.99),
        "slowest_routes": slow_routes[:5],
        "error_snapshot": err_snap,
    }


async def _collect_db_pool_and_locks(session: AsyncSession) -> dict[str, Any]:
    pool = getattr(engine, "pool", None)
    size = pool.size() if pool is not None and callable(getattr(pool, "size", None)) else None
    checkedout = pool.checkedout() if pool is not None and callable(getattr(pool, "checkedout", None)) else None
    checkedin = pool.checkedin() if pool is not None and callable(getattr(pool, "checkedin", None)) else None
    overflow = pool.overflow() if pool is not None and callable(getattr(pool, "overflow", None)) else None

    pg_active = None
    pg_idle = None
    pg_lock_waits = 0
    try:
        async with session.begin_nested():
            await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            rows = (
                await session.execute(
                    text(
                        "SELECT coalesce(state, 'other'), "
                        "sum(CASE WHEN wait_event_type = 'Lock' THEN 1 ELSE 0 END), count(*) "
                        "FROM pg_stat_activity WHERE datname = current_database() GROUP BY 1"
                    )
                )
            ).all()
            pg_active, pg_idle, pg_lock_waits = 0, 0, 0
            for st, locks, cnt in rows:
                pg_lock_waits += int(locks or 0)
                if st == "active":
                    pg_active += int(cnt or 0)
                elif st in ("idle", "idle in transaction"):
                    pg_idle += int(cnt or 0)
    except Exception:
        pass

    return {
        "pool_size": size,
        "checked_out": checkedout,
        "checked_in": checkedin,
        "overflow": overflow,
        "pg_active_conns": pg_active,
        "pg_idle_conns": pg_idle,
        "lock_waits": pg_lock_waits,
    }


async def _collect_queues_and_alerts(session: AsyncSession) -> dict[str, Any]:
    queues: dict[str, dict[str, Any]] = {}

    async def _query_queue(name: str, stmt, age_stmt) -> None:
        try:
            async with session.begin_nested():
                await session.execute(text("SET LOCAL lock_timeout = '1s'"))
                rows = (await session.execute(stmt)).all()
                counts = {str(st): int(cnt or 0) for st, cnt in rows}
                oldest = await session.scalar(age_stmt)
                queues[name] = {
                    "counts": counts,
                    "oldest_pending_seconds": max(0, int(oldest)) if oldest is not None else 0,
                }
        except Exception:
            queues[name] = {"counts": {}, "oldest_pending_seconds": 0}

    await _query_queue(
        "rsi_eval_jobs",
        select(RsiEvalJob.status, func.count())
        .where(RsiEvalJob.is_eval.is_(False), RsiEvalJob.status.in_(("QUEUED", "RUNNING", "FAILED", "SKIPPED_FUSE", "SKIPPED_NO_KEY")))
        .group_by(RsiEvalJob.status),
        select(func.extract("epoch", func.now() - func.min(RsiEvalJob.created_at))).where(
            RsiEvalJob.is_eval.is_(False), RsiEvalJob.status.in_(("QUEUED", "RUNNING"))
        ),
    )
    await _query_queue(
        "assessment_scoring",
        select(ScoringStep.status, func.count())
        .where(ScoringStep.status.in_(("QUEUED", "RUNNING", "RETRY_WAIT", "FAILED")))
        .group_by(ScoringStep.status),
        select(func.extract("epoch", func.now() - func.min(ScoringStep.created_at))).where(
            ScoringStep.status.in_(("QUEUED", "RUNNING", "RETRY_WAIT"))
        ),
    )
    await _query_queue(
        "project_analysis",
        select(AnalysisStep.status, func.count())
        .where(AnalysisStep.status.in_(("QUEUED", "RUNNING", "RETRY_WAIT", "FAILED")))
        .group_by(AnalysisStep.status),
        select(func.extract("epoch", func.now() - func.min(AnalysisStep.updated_at))).where(
            AnalysisStep.status.in_(("QUEUED", "RUNNING", "RETRY_WAIT"))
        ),
    )
    await _query_queue(
        "study_note_jobs",
        select(StudyNoteJob.status, func.count())
        .where(StudyNoteJob.status.in_(("QUEUED", "RUNNING", "FAILED")))
        .group_by(StudyNoteJob.status),
        select(func.extract("epoch", func.now() - func.min(StudyNoteJob.created_at))).where(
            StudyNoteJob.status.in_(("QUEUED", "RUNNING"))
        ),
    )
    await _query_queue(
        "podcast_episodes",
        select(PodcastEpisode.status, func.count())
        .where(PodcastEpisode.status.in_(("generating", "synthesizing", "script_failed", "audio_failed")))
        .group_by(PodcastEpisode.status),
        select(func.extract("epoch", func.now() - func.min(PodcastEpisode.lease_until))).where(
            PodcastEpisode.status.in_(("generating", "synthesizing")), PodcastEpisode.lease_until.is_not(None)
        ),
    )

    worker = {"alive": False, "age_seconds": None, "last_seen": None}
    try:
        async with session.begin_nested():
            beat = (
                await session.execute(select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_seen_at.desc()).limit(1))
            ).scalar_one_or_none()
            if beat and beat.last_seen_at:
                seen = beat.last_seen_at if beat.last_seen_at.tzinfo else beat.last_seen_at.replace(tzinfo=timezone.utc)
                age = max(0, int((datetime.now(timezone.utc) - seen).total_seconds()))
                worker = {"alive": age < 120, "age_seconds": age, "last_seen": seen.isoformat()}
    except Exception:
        pass

    monitors: list[dict[str, Any]] = []
    firing = 0
    try:
        async with session.begin_nested():
            mrows = (await session.execute(select(AlertCondition).order_by(AlertCondition.monitor.asc()))).scalars().all()
            for m in mrows:
                if m.incident_state != "NORMAL":
                    firing += 1
                monitors.append(
                    {
                        "monitor": m.monitor,
                        "observation": m.observation,
                        "incident_state": m.incident_state,
                        "reason": m.reason,
                        "observed_at": _iso(m.observed_at),
                    }
                )
    except Exception:
        pass

    return {"queues": queues, "worker": worker, "alerts": {"active_firing": firing, "total_monitors": len(monitors), "monitors": monitors}}


async def _collect_provider_resilience(session: AsyncSession, *, cutoff: datetime) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(AgentMetric)
            .where(AgentMetric.is_eval.is_(False), AgentMetric.created_at >= cutoff)
            .order_by(AgentMetric.created_at.desc())
            .limit(4000)
        )
    ).scalars().all()

    by_prov: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "ok": 0, "ttfts": [], "errors": Counter(), "models": Counter(), "err_tids": []}
    )
    for m in rows:
        p = str(m.provider or "unknown").strip()
        b = by_prov[p]
        b["calls"] += 1
        if m.model:
            b["models"][str(m.model)] += 1
        if m.ok:
            b["ok"] += 1
        else:
            b["errors"][str(m.error_kind or "error")] += 1
            if m.trace_id and len(b["err_tids"]) < 3:
                b["err_tids"].append(str(m.trace_id))
        if m.finish_reason in ("reasoning_exhausted", "length"):
            b["errors"][str(m.finish_reason)] += 1
        if m.stream and isinstance(m.ttft_ms, int) and m.ttft_ms >= 0:
            b["ttfts"].append(m.ttft_ms)

    all_tids = {tid for b in by_prov.values() for tid in b["err_tids"]}
    tid_to_sc: dict[str, str] = {}
    if all_tids:
        matched = (
            await session.execute(
                select(Trace.otel_trace_id, Trace.short_code).where(
                    or_(Trace.otel_trace_id.in_(all_tids), Trace.short_code.in_(all_tids))
                )
            )
        ).all()
        for otel_id, sc in matched:
            if otel_id:
                tid_to_sc[str(otel_id)] = str(sc)
            if sc:
                tid_to_sc[str(sc)] = str(sc)

    out = []
    for prov, b in sorted(by_prov.items(), key=lambda kv: (-kv[1]["calls"], kv[0])):
        sample_ref = next((tid_to_sc.get(t) or (t if t.startswith("TR-") else None) for t in b["err_tids"]), None)
        out.append(
            {
                "provider": prov,
                "top_models": [m for m, _ in b["models"].most_common(3)],
                "calls": b["calls"],
                "success_rate_pct": round(100.0 * b["ok"] / b["calls"], 1) if b["calls"] > 0 else None,
                "ttft_p95_ms": percentile(b["ttfts"], 0.95),
                "errors": dict(b["errors"].most_common(6)),
                "sample_trace_ref": sample_ref,
            }
        )
    return out


@router.get("/ops/system/stability")
async def ops_system_stability(
    request: Request,
    days: int = Query(14, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only Tab 4 System Stability, Concurrency, DB Pool, Queues, Channels & Security."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    settings = get_settings()
    probes = runtime_probes_snapshot()
    http_stats = _collect_http_stability(request)

    # Live study concurrency slots + ApiRateBucket heat
    active_study = 0
    active_rate_buckets = 0
    try:
        async with session.begin_nested():
            active_study = int(
                await session.scalar(
                    select(func.count())
                    .select_from(StudyMessage)
                    .where(
                        StudyMessage.role == "assistant",
                        StudyMessage.status == "generating",
                        StudyMessage.expires_at > func.clock_timestamp(),
                    )
                )
                or 0
            )
            active_rate_buckets = int(
                await session.scalar(
                    select(func.count()).select_from(ApiRateBucket).where(ApiRateBucket.expires_at > func.clock_timestamp())
                )
                or 0
            )
    except Exception:
        pass

    db_pool = await _collect_db_pool_and_locks(session)
    queues_alerts = await _collect_queues_and_alerts(session)
    providers = await _collect_provider_resilience(session, cutoff=cutoff)

    edge_fleet: dict[str, Any] = {"online_devices": 0, "avg_rtt_ms": None, "pending_rpcs": 0, "devices": []}
    try:
        from app.domains.devices.ws_hub import get_edge_ws_hub
        from app.domains.devices.ws_telemetry import build_edge_fleet_summary

        edge_fleet = build_edge_fleet_summary(get_edge_ws_hub())
    except Exception:
        pass
    edge_diags = (
        await session.execute(
            select(SystemDiagnostic)
            .where(
                SystemDiagnostic.is_eval.is_(False),
                SystemDiagnostic.category == "edge_daemon",
                SystemDiagnostic.created_at >= cutoff,
            )
            .order_by(SystemDiagnostic.created_at.desc())
            .limit(8)
        )
    ).scalars().all()
    edge_fleet["recent_error_count"] = len(edge_diags)
    edge_fleet["recent_errors"] = [
        {
            "id": d.id,
            "error_code": d.error_code,
            "headline": redact_telemetry_text((d.summary or {}).get("headline") if isinstance(d.summary, dict) else d.error_code, max_len=140),
            "created_at": _iso(d.created_at),
        }
        for d in edge_diags[:5]
    ]

    storage = {"retention_days": 90, "total_mb": 0.0, "tables": {}}
    try:
        storage = await collect_observability_table_stats(session)
    except Exception:
        pass

    spend_fuse: dict[str, Any] = {"today_cny": 0.0, "limit_cny": 40.0, "tripped": False, "degraded_features": []}
    try:
        async with session.begin_nested():
            sf = await get_spend_fuse_status(session)
            spend_fuse = sf.to_dict() if hasattr(sf, "to_dict") else dict(sf)
    except Exception:
        pass

    # Silent degraded_no_llm zero-tolerance audit over window
    degraded_no_llm_count = 0
    try:
        async with session.begin_nested():
            degraded_no_llm_count = int(
                await session.scalar(
                    select(func.count())
                    .select_from(StudyMessage)
                    .where(
                        StudyMessage.role == "assistant",
                        StudyMessage.created_at >= cutoff,
                        StudyMessage.coach["trace"]["generation_mode"].astext == "degraded_no_llm",
                    )
                )
                or 0
            )
    except Exception:
        pass

    conc_probes = probes.get("concurrency") or {}
    sec_probes = probes.get("security") or {}
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": days,
        "http": http_stats,
        "concurrency": {
            "active_study_turns": active_study,
            "global_limit": int(settings.study_generation_global_limit),
            "workspace_limit": int(settings.study_generation_workspace_limit),
            "peak_active_study_turns": int(conc_probes.get("peak_active_study_turns") or active_study),
            "study_capacity_429": int(conc_probes.get("study_capacity_429") or 0),
            "rate_limit_429": {
                "read": int(conc_probes.get("rate_limit_read_429") or 0),
                "write": int(conc_probes.get("rate_limit_write_429") or 0),
                "llm": int(conc_probes.get("rate_limit_llm_429") or 0),
            },
            "active_rate_buckets": active_rate_buckets,
        },
        "database": db_pool,
        "host": {
            "process_rss_mb": probes.get("process_rss_mb"),
            "host_ram_budget_mb": 2048,
            "uptime_seconds": probes.get("uptime_seconds"),
            "event_loop_lag": probes.get("event_loop_lag"),
        },
        "queues_and_alerts": queues_alerts,
        "edge_fleet": edge_fleet,
        "providers": providers,
        "mcp_breakers": probes.get("mcp_breakers") or [],
        "storage": storage,
        "spend_fuse": spend_fuse,
        "security_guardrails": {
            "degraded_no_llm_count": degraded_no_llm_count,
            "secret_redacted_count": int(sec_probes.get("secret_redacted") or 0),
            "outbound_blocked_count": int(sec_probes.get("outbound_blocked") or 0),
            "budget_blocked_count": int(sec_probes.get("budget_blocked") or 0),
            "http_403_count": http_stats.get("count_403", 0),
        },
    }
