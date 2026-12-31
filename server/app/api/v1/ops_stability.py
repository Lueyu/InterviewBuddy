"""Owner-only System Stability, Concurrency, Queues, Channels & Security API (Tab 4)."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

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
from app.models.study_chat import StudyMessage, StudySession
from app.models.study_notes import StudyNoteJob
from app.models.system_diagnostic import SystemDiagnostic
from app.models.trace import Trace, TraceSpan
from app.models.workspace import Workspace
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
            PodcastEpisode.status.in_(("generating", "synthesizing")),
            PodcastEpisode.lease_until.is_not(None),
            PodcastEpisode.lease_until < func.now(),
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

    monitors, firing = [], 0
    try:
        async with session.begin_nested():
            now_utc = datetime.now(timezone.utc)
            mrows = (await session.execute(select(AlertCondition).order_by(AlertCondition.monitor.asc(), AlertCondition.observed_at.desc()))).scalars().all()
            seen_monitors: set[str] = set()
            for m in mrows:
                mon_key = str(m.monitor)
                if mon_key in seen_monitors:
                    continue
                seen_monitors.add(mon_key)
                obs_dt = m.observed_at.replace(tzinfo=timezone.utc) if (m.observed_at and m.observed_at.tzinfo is None) else m.observed_at
                stale_sec = int(getattr(m, "stale_after_seconds", 0) or 0)
                is_stale = bool(obs_dt is None or (stale_sec > 0 and (now_utc - obs_dt).total_seconds() > stale_sec))
                eff_obs = "UNKNOWN" if (is_stale and m.incident_state == "NORMAL") else m.observation
                if m.incident_state != "NORMAL":
                    firing += 1
                monitors.append({"monitor": mon_key, "scope": getattr(m, "scope", None), "observation": eff_obs, "stale": is_stale, "incident_state": m.incident_state, "reason": ("巡检已过期（可能未在运行）" if is_stale else m.reason), "observed_at": _iso(m.observed_at)})
    except Exception:
        pass

    return {"queues": queues, "worker": worker, "alerts": {"active_firing": firing, "total_monitors": len(monitors), "monitors": monitors}}


async def _collect_provider_resilience(session: AsyncSession, *, cutoff: datetime) -> list[dict[str, Any]]:
    # SQL GROUP BY + percentile_disc on 2C2G (avoids hydrating thousands of AgentMetric ORM rows)
    prov_col = func.coalesce(func.nullif(func.trim(AgentMetric.provider), ""), "unknown")
    agg_rows = (
        await session.execute(
            select(
                prov_col.label("prov"),
                func.count().label("calls"),
                func.sum(case((AgentMetric.ok.is_(True), 1), else_=0)).label("ok_cnt"),
                func.percentile_disc(0.95)
                .within_group(AgentMetric.ttft_ms)
                .filter(AgentMetric.stream.is_(True), AgentMetric.ttft_ms.is_not(None), AgentMetric.ttft_ms >= 0)
                .label("ttft_p95"),
            )
            .where(AgentMetric.is_eval.is_(False), AgentMetric.created_at >= cutoff)
            .group_by(prov_col)
            .order_by(func.count().desc())
            .limit(20)
        )
    ).all()
    if not agg_rows:
        return []

    model_rows = (
        await session.execute(
            select(prov_col, AgentMetric.model, func.count())
            .where(AgentMetric.is_eval.is_(False), AgentMetric.created_at >= cutoff, AgentMetric.model.is_not(None))
            .group_by(prov_col, AgentMetric.model)
            .order_by(func.count().desc())
            .limit(60)
        )
    ).all()
    models_by_prov: dict[str, list[str]] = defaultdict(list)
    for prov, mod, _cnt in model_rows:
        if mod and len(models_by_prov[str(prov)]) < 3:
            models_by_prov[str(prov)].append(str(mod))

    err_filter = or_(AgentMetric.ok.is_(False), AgentMetric.finish_reason.in_(("reasoning_exhausted", "length")))
    err_agg_rows = (
        await session.execute(
            select(prov_col.label("prov"), AgentMetric.ok, AgentMetric.error_kind, AgentMetric.finish_reason, func.count().label("cnt"))
            .where(AgentMetric.is_eval.is_(False), AgentMetric.created_at >= cutoff, err_filter)
            .group_by(prov_col, AgentMetric.ok, AgentMetric.error_kind, AgentMetric.finish_reason)
        )
    ).all()
    errs_by_prov: dict[str, Counter[str]] = defaultdict(Counter)
    for prov, ok, err_kind, fin_reason, cnt in err_agg_rows:
        p, n = str(prov), int(cnt or 0)
        if not ok:
            errs_by_prov[p][str(err_kind or "error")] += n
        if fin_reason in ("reasoning_exhausted", "length"):
            errs_by_prov[p][str(fin_reason)] += n

    ranked_err = (
        select(prov_col.label("prov"), AgentMetric.trace_id.label("tid"), func.row_number().over(partition_by=prov_col, order_by=AgentMetric.id.desc()).label("rn"))
        .where(AgentMetric.is_eval.is_(False), AgentMetric.created_at >= cutoff, AgentMetric.trace_id.is_not(None), func.trim(AgentMetric.trace_id) != "", err_filter)
        .subquery()
    )
    err_tids_by_prov: dict[str, list[str]] = defaultdict(list)
    for prov, tid in (await session.execute(select(ranked_err.c.prov, ranked_err.c.tid).where(ranked_err.c.rn <= 3))).all():
        if tid:
            err_tids_by_prov[str(prov)].append(str(tid))

    all_tids = {t for ts in err_tids_by_prov.values() for t in ts}
    tid_to_sc: dict[str, str] = {}
    if all_tids:
        matched = (
            await session.execute(
                select(Trace.otel_trace_id, Trace.short_code).where(
                    Trace.is_eval.is_(False),
                    or_(Trace.otel_trace_id.in_(all_tids), Trace.short_code.in_(all_tids)),
                )
            )
        ).all()
        for otel_id, sc in matched:
            if otel_id:
                tid_to_sc[str(otel_id)] = str(sc)
            if sc:
                tid_to_sc[str(sc)] = str(sc)

    out = []
    for prov, calls, ok_cnt, ttft_p95 in agg_rows:
        p = str(prov)
        c_int = int(calls or 0)
        sample_ref = next(
            (tid_to_sc.get(t) or (t if t.startswith("TR-") else None) for t in err_tids_by_prov.get(p, ())),
            None,
        )
        out.append(
            {
                "provider": p,
                "top_models": models_by_prov.get(p, []),
                "calls": c_int,
                "success_rate_pct": round(100.0 * int(ok_cnt or 0) / c_int, 1) if c_int > 0 else None,
                "ttft_p95_ms": int(ttft_p95) if ttft_p95 is not None else None,
                "errors": dict(errs_by_prov[p].most_common(6)),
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

    active_study = 0
    active_rate_buckets = 0
    try:
        async with session.begin_nested():
            active_study = int(
                await session.scalar(
                    select(func.count())
                    .select_from(StudyMessage)
                    .join(StudySession, StudyMessage.session_id == StudySession.id)
                    .join(Workspace, StudySession.workspace_id == Workspace.id)
                    .where(
                        Workspace.is_eval.is_(False),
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
    edge_preds = (
        SystemDiagnostic.is_eval.is_(False),
        SystemDiagnostic.category == "edge_daemon",
        SystemDiagnostic.created_at >= cutoff,
    )
    edge_err_total = int(await session.scalar(select(func.count()).select_from(SystemDiagnostic).where(*edge_preds)) or 0)
    edge_diags = (
        await session.execute(
            select(SystemDiagnostic).where(*edge_preds).order_by(SystemDiagnostic.created_at.desc()).limit(5)
        )
    ).scalars().all()
    edge_fleet["recent_error_count"] = edge_err_total
    edge_fleet["recent_errors"] = [
        {
            "id": d.id,
            "error_code": d.error_code,
            "headline": redact_telemetry_text(
                (d.summary or {}).get("headline") if isinstance(d.summary, dict) else d.error_code, max_len=140
            ),
            "created_at": _iso(d.created_at),
        }
        for d in edge_diags
    ]

    storage = {"retention_days": 90, "total_mb": 0.0, "tables": {}}
    try:
        storage = await collect_observability_table_stats(session)
    except Exception:
        pass

    spend_fuse: dict[str, Any] = {"spent_cny": None, "today_cny": None, "daily_limit_cny": None, "limit_cny": None, "tripped": None, "reason": "spend_fuse_query_failed", "degraded_features": []}
    try:
        async with session.begin_nested():
            sf = await get_spend_fuse_status(session)
            spend_fuse = sf.to_dict() if hasattr(sf, "to_dict") else dict(sf)
    except Exception:
        pass

    # Indexed Trace + TraceSpan lookup for `degraded_no_llm` (zero full-table TOAST scan on study_messages)
    degraded_no_llm_count = 0
    try:
        async with session.begin_nested():
            degraded_no_llm_count = int(
                await session.scalar(
                    select(func.count(func.distinct(Trace.id)))
                    .select_from(TraceSpan)
                    .join(Trace, TraceSpan.trace_id == Trace.id)
                    .join(Workspace, Trace.workspace_id == Workspace.id)
                    .where(
                        Trace.is_eval.is_(False),
                        Workspace.is_eval.is_(False),
                        Trace.started_at >= cutoff,
                        or_(
                            TraceSpan.detail["generation_mode"].astext == "degraded_no_llm",
                            TraceSpan.detail["tool_status"].astext == "degraded_no_llm",
                        ),
                    )
                )
                or 0
            )
    except Exception:
        pass

    conc_probes = probes.get("concurrency") or {}
    sec_probes = probes.get("security") or {}
    peak_active = max(active_study, int(probes.get("peak_active_study_turns") or 0))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": days,
        "http": http_stats,
        "concurrency": {
            "active_study_turns": active_study,
            "global_limit": int(settings.study_generation_global_limit),
            "workspace_limit": int(settings.study_generation_workspace_limit),
            "peak_active_study_turns": peak_active,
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
