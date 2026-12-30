"""工业级 agent 观测 API: 云服务指标汇总(仅本地所有者可见, 不对普通用户体现)。

数据源:
- telemetry_events   业务/地域/设备/页面(匿名, 无 PII)
- agent_metrics      每次 LLM 调用的工程/质量/成本指标
- study_sessions / study_messages   业务量与回复质量(中断/失败/重试)
- trace_spans        引擎运行成功率与成本

设计: 全局聚合(跨工作空间), 不隶属某个 workspace; 由 owner token 访问,
仅挂个人/主应用 app.main。
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.agent_metrics import percentile, summarize_agent
from app.api.deps import require_local_owner
from app.api.v1.ops_cognitive import router as _cognitive_router
from app.api.v1.ops_diagnostics import (
    ops_diagnostic_detail,
    ops_diagnostic_single_export,
    ops_diagnostics_analytics,
    ops_diagnostics_export,
    ops_diagnostics_list,
)
from app.api.v1.ops_diagnostics import router as _diagnostics_router
from app.api.v1.ops_harness import router as _harness_router
from app.api.v1.ops_metrics import (
    _DAY,
    _agent_block,
    _agent_query,
    _engine_block,
    _quality_block,
    _telemetry_block,
    _trend_block,
    _window_start,
)
from app.api.v1.ops_rsi import (
    _ALLOWED_TRANSITIONS,
    _STATUS_TRAFFIC_PCT,
    RsiExperimentCreate,
    RsiExperimentTransition,
    ops_rsi_experiment_create,
    ops_rsi_experiment_transition,
    ops_rsi_experiments_list,
    ops_rsi_ledger,
    ops_rsi_overview,
    ops_rsi_pull,
    ops_trace_detail,
)
from app.api.v1.ops_rsi import router as _rsi_router
from app.api.v1.ops_stability import router as _stability_router
from app.api.v1.ops_traces import router as _traces_router
from app.api.v1.ops_trajectory import _feedback_block, _trajectory_block
from app.db import get_session
from app.platform.runtime.failure_signals import FailureCode, failure_snapshot, record_failure

router = APIRouter()


@router.get("/ops/metrics/summary")
async def ops_summary(
    model: str | None = Query(None, max_length=120),
    days: int = Query(14, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """云服务指标汇总: 业务 / 工程 / 质量 / 成本 / 轨迹 / 反馈 / 趋势。仅本地所有者可见。"""
    business = await _telemetry_block(session)
    agent = await _agent_block(session, days, model)
    quality = await _quality_block(session)
    engine = await _engine_block(session)
    trajectory = await _trajectory_block(session, days)
    feedback = await _feedback_block(session, days)
    slo: dict = {
        "total_turns": 0,
        "effective_successful_turns": 0,
        "effective_turn_success_rate_pct": None,
        "study_chat_cost_cny": 0.0,
        "cost_per_successful_turn_cny": None,
        "failure_breakdown": {
            "failed_or_interrupted": 0,
            "fuse_or_loop_truncated": 0,
            "degraded_no_llm": 0,
            "unhealed_tool_error": 0,
            "user_thumbs_down": 0,
            "low_judge_score": 0,
        },
    }
    try:
        from app.ai.rsi.meta_eval import compute_agent_usability_slo

        async with session.begin_nested():
            slo = await compute_agent_usability_slo(session, cutoff=_window_start(days))
    except Exception:
        record_failure(FailureCode.OPS_QUALITY)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": days,
        "sample_count": agent["calls"],
        "agent_denominator": "每次模型调用",
        "quality_denominator": "每条助手回复",
        "business": business,
        "agent": agent,
        "quality": quality,
        "engine": engine,
        "trajectory": trajectory,
        "feedback": feedback,
        "slo": slo,
        "trend": await _trend_block(session, days),
        "failure_signals": failure_snapshot(),
    }


@router.get("/ops/metrics/recent")
async def ops_recent(
    model: str | None = Query(None, max_length=120),
    days: int | None = Query(None, ge=1, le=90),
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """最近调用明细(drill-down)。"""
    rows = (await session.execute(_agent_query(days, model).limit(limit))).scalars().all()
    return {
        "items": [
            {
                "id": m.id,
                "kind": m.kind,
                "model": m.model,
                "provider": m.provider,
                "transport": getattr(m, "transport", None) or "server_env",
                "duration_ms": m.duration_ms,
                "ttft_ms": m.ttft_ms if m.stream else None,
                "first_reasoning_ms": getattr(m, "first_reasoning_ms", None) if m.stream else None,
                "response_headers_ms": None if m.stream else m.ttft_ms,
                "total_tokens": m.total_tokens,
                "reasoning_tokens": getattr(m, "reasoning_tokens", None),
                "cached_tokens": m.cached_tokens,
                "expected_cacheable_tokens": getattr(m, "expected_cacheable_tokens", None),
                "prefix_break_zone": getattr(m, "prefix_break_zone", None),
                "cost_cny": m.cost_cny,
                "cost_basis": m.cost_basis,
                "billing_call_id": m.billing_call_id,
                "ok": m.ok,
                "error_kind": m.error_kind,
                "finish_reason": m.finish_reason,
                "stream": m.stream,
                "trace_id": m.trace_id,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in rows
        ]
    }


@router.get("/ops/health")
async def ops_health(
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """服务健康: 数据库 / 模型配置 / 工作进程心跳。"""
    db_ok = True
    try:
        async with session.begin_nested():
            await session.execute(select(1))
    except Exception:
        record_failure(FailureCode.OPS_DATABASE)
        db_ok = False
    worker = {"last_seen": None, "age_seconds": None, "alive": False}
    try:
        async with session.begin_nested():
            from app.models.project_analysis import WorkerHeartbeat

            beat = (
                await session.execute(select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_seen_at.desc()).limit(1))
            ).scalar_one_or_none()
            if beat is not None and beat.last_seen_at is not None:
                seen = beat.last_seen_at
                if seen.tzinfo is None:
                    seen = seen.replace(tzinfo=timezone.utc)
                age = int((datetime.now(timezone.utc) - seen).total_seconds())
                worker = {"last_seen": seen.isoformat(), "age_seconds": age, "alive": age < 120}
    except Exception:
        record_failure(FailureCode.OPS_WORKER)
    llm = {
        "configured": False,
        "status": "unconfigured",
        "connectivity_verified": False,
        "verified_at": None,
        "last_test_ok": None,
        "last_test_latency_ms": None,
        "missing_fields": ["source", "api_key", "model", "base_url"],
        "model": None,
        "provider": None,
        "source": "none",
        "byok_mode": "local_only",
    }
    try:
        from app.ai.llm.adapter import get_llm_config, inspect_llm_health
        from app.platform.runtime.profile import get_profile_defaults

        defaults = get_profile_defaults()
        cfg = await get_llm_config()
        health_info = await inspect_llm_health(cfg, scope="global", session=session)
        llm = {
            **health_info,
            "byok_mode": "self_hosted_db" if defaults.allows_cloud_byok_persistence else "local_only",
        }
    except Exception:
        record_failure(FailureCode.OPS_CONFIG)

    edge_fleet: dict = {"online_devices": 0, "total_local_models": 0, "avg_rtt_ms": None, "pending_rpcs": 0, "devices": []}
    try:
        from app.domains.devices.ws_hub import get_edge_ws_hub
        from app.domains.devices.ws_telemetry import build_edge_fleet_summary

        edge_fleet = build_edge_fleet_summary(get_edge_ws_hub())
    except Exception:
        pass

    rsi_judge: dict = {
        "configured": False,
        "source": "none",
        "tripped": False,
        "daily_tokens": 0,
        "daily_max_tokens": 2_000_000,
        "skipped_no_key_jobs": 0,
    }
    try:
        from app.ai.rsi.online_judge import check_judge_safety_fuse

        fuse = await check_judge_safety_fuse(session)
        rsi_judge = {
            "configured": bool(fuse.get("judge_configured")),
            "source": str(fuse.get("judge_source") or "none"),
            "tripped": bool(fuse.get("tripped")),
            "reason": fuse.get("reason"),
            "daily_tokens": int(fuse.get("daily_tokens") or 0),
            "daily_max_tokens": int(fuse.get("daily_max_tokens") or 2_000_000),
            "skipped_no_key_jobs": int(fuse.get("skipped_no_key_jobs") or 0),
        }
    except Exception:
        pass

    observability_storage: dict = {"retention_days": 90, "total_mb": 0.0, "tables": {}}
    try:
        from app.platform.db.observability_retention import collect_observability_table_stats

        observability_storage = await collect_observability_table_stats(session)
    except Exception:
        pass

    return {
        "ok": db_ok,
        "database": db_ok,
        "llm": llm,
        "worker": worker,
        "edge_fleet": edge_fleet,
        "rsi_judge": rsi_judge,
        "observability_storage": observability_storage,
        "failure_signals": failure_snapshot(),
    }


@router.get("/ops/http-errors")
async def http_errors(request: Request, _owner=Depends(require_local_owner)):
    """Only this app worker since startup. Not a durable fleet-wide error rate."""
    return request.app.state.http_error_counts.snapshot()


@router.get("/ops/alerts")
async def alert_status(
    scope: str = Query("default", pattern=r"^[a-zA-Z0-9_-]{1,48}$"),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Read durable safe status only. Never sends mail or accepts filesystem input."""
    from app.ai.telemetry.alerts.incidents import snapshot

    try:
        return await snapshot(session, scope)
    except Exception:
        record_failure(FailureCode.ALERT_STATE)
        raise HTTPException(503, detail={"code": "ALERT_STATE_UNAVAILABLE"}) from None


router.include_router(_diagnostics_router)
router.include_router(_rsi_router)
router.include_router(_harness_router)
router.include_router(_cognitive_router)
router.include_router(_stability_router)
router.include_router(_traces_router)

__all__ = [
    "router",
    "_DAY",
    "_window_start",
    "_telemetry_block",
    "_agent_query",
    "_agent_block",
    "_quality_block",
    "_engine_block",
    "_trend_block",
    "_trajectory_block",
    "_feedback_block",
    "percentile",
    "summarize_agent",
    "ops_summary",
    "ops_recent",
    "ops_health",
    "http_errors",
    "alert_status",
    "ops_diagnostics_analytics",
    "ops_diagnostics_list",
    "ops_diagnostics_export",
    "ops_diagnostic_detail",
    "ops_diagnostic_single_export",
    "RsiExperimentCreate",
    "RsiExperimentTransition",
    "_ALLOWED_TRANSITIONS",
    "_STATUS_TRAFFIC_PCT",
    "ops_rsi_overview",
    "ops_rsi_ledger",
    "ops_rsi_experiments_list",
    "ops_rsi_experiment_create",
    "ops_rsi_experiment_transition",
    "ops_rsi_pull",
    "ops_trace_detail",
]
