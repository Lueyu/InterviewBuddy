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

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_local_owner
from app.db import get_session
from app.models import AgentMetric, StudyMessage, StudySession, TelemetryEvent, Trace, TraceSpan, Workspace
from app.platform.runtime.failure_signals import FailureCode, failure_snapshot, record_failure

router = APIRouter()

_DAY = func.date_trunc("day", func.timezone("Asia/Shanghai", AgentMetric.created_at))


def _percentile(values: list[int], ratio: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(ratio * (len(ordered) - 1)))))
    return int(ordered[index])


def _window_start(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


async def _telemetry_block(session: AsyncSession) -> dict:
    """业务指标: 用户/页面/功能/地域/设备/语言 (匿名, 去重 client_id)。"""
    summary: dict = {
        "users": {"total": 0, "active_1d": 0, "active_7d": 0, "active_30d": 0},
        "events_total": 0,
        "top_events": [],
        "top_pages": [],
        "devices": [],
        "regions": [],
        "locales": [],
    }
    try:
        async with session.begin_nested():
            summary["users"]["total"] = int(
                (
                    await session.execute(
                        select(func.count(func.distinct(TelemetryEvent.client_id))).where(
                            TelemetryEvent.is_eval.is_(False)
                        )
                    )
                ).scalar()
                or 0
            )
            for label, days in (("active_1d", 1), ("active_7d", 7), ("active_30d", 30)):
                summary["users"][label] = int(
                    (
                        await session.execute(
                            select(func.count(func.distinct(TelemetryEvent.client_id))).where(
                                TelemetryEvent.is_eval.is_(False),
                                TelemetryEvent.created_at >= _window_start(days),
                            )
                        )
                    ).scalar()
                    or 0
                )
            summary["events_total"] = int(
                (
                    await session.execute(
                        select(func.count(TelemetryEvent.id)).where(TelemetryEvent.is_eval.is_(False))
                    )
                ).scalar()
                or 0
            )

            def _top(rows, limit=12):
                return [{"name": name, "count": int(count)} for name, count in rows if name][:limit]

            events_rows = (
                await session.execute(
                    select(TelemetryEvent.event, func.count(TelemetryEvent.id))
                    .where(TelemetryEvent.is_eval.is_(False))
                    .group_by(TelemetryEvent.event)
                    .order_by(func.count(TelemetryEvent.id).desc())
                    .limit(12)
                )
            ).all()
            summary["top_events"] = _top(events_rows)
            pages_rows = (
                await session.execute(
                    select(TelemetryEvent.page, func.count(TelemetryEvent.id))
                    .where(
                        TelemetryEvent.is_eval.is_(False),
                        TelemetryEvent.event == "page_view",
                        TelemetryEvent.page.is_not(None),
                    )
                    .group_by(TelemetryEvent.page)
                    .order_by(func.count(TelemetryEvent.id).desc())
                    .limit(12)
                )
            ).all()
            summary["top_pages"] = _top(pages_rows)
            for field, column in (
                ("devices", TelemetryEvent.device),
                ("regions", TelemetryEvent.region),
                ("locales", TelemetryEvent.locale),
            ):
                rows = (
                    await session.execute(
                        select(column, func.count(TelemetryEvent.id))
                        .where(TelemetryEvent.is_eval.is_(False), column.is_not(None))
                        .group_by(column)
                        .order_by(func.count(TelemetryEvent.id).desc())
                        .limit(12)
                    )
                ).all()
                summary[field] = _top(rows)
    except Exception:  # 表缺失时降级(个人库未开遥测)
        record_failure(FailureCode.OPS_TELEMETRY)
    return summary


async def _agent_block(session: AsyncSession, days: int = 14) -> dict:
    """工程/质量/成本指标: AgentMetric 聚合。"""
    out: dict = {
        "calls": 0,
        "ok_rate": None,
        "errors": {},
        "latency_ms": {"p50": 0, "p95": 0, "p99": 0, "avg": 0},
        "ttft_ms": {"p50": None, "p95": None},
        "tokens": {"prompt": 0, "completion": 0, "total": 0},
        "cache": {"cached_tokens": 0, "cache_creation_tokens": 0, "hit_rate": None, "savings_cny": 0.0},
        "cache_hit_rate": None,
        "cache_savings_cny": 0.0,
        "cost_estimate_cny": None,
        "configured_cost_cny": 0.0, "unknown_cost_calls": 0, "cost_basis": "unknown",
        "by_model": [],
        "finish_reasons": [],
        "stream_share": None,
    }
    try:
        async with session.begin_nested():
            metrics = (
                await session.execute(
                    select(AgentMetric)
                    .where(
                        AgentMetric.is_eval.is_(False),
                        ((AgentMetric.provider.is_distinct_from("fixture")) | (AgentMetric.billing_call_id.is_not(None))),
                        AgentMetric.created_at >= _window_start(days),
                    )
                    .order_by(AgentMetric.id.desc()).limit(5000)
                )
            ).scalars().all()
    except Exception:
        record_failure(FailureCode.OPS_AGENT)
        return out
    total = len(metrics)
    if not total:
        return out
    ok = sum(1 for m in metrics if m.ok)
    durations = [int(m.duration_ms or 0) for m in metrics]
    ttfts = [int(m.ttft_ms) for m in metrics if m.ttft_ms is not None]
    out["calls"] = total
    out["ok_rate"] = round(100.0 * ok / total, 1)
    out["errors"] = dict(Counter(m.error_kind for m in metrics if m.error_kind).most_common(12))
    out["latency_ms"] = {
        "p50": _percentile(durations, 0.50),
        "p95": _percentile(durations, 0.95),
        "p99": _percentile(durations, 0.99),
        "avg": int(sum(durations) / total),
    }
    out["ttft_ms"] = {
        "p50": _percentile(ttfts, 0.50) if ttfts else None,
        "p95": _percentile(ttfts, 0.95) if ttfts else None,
    }
    prompt_sum = sum(int(m.prompt_tokens or 0) for m in metrics)
    cached_sum = sum(int(getattr(m, "cached_tokens", 0) or 0) for m in metrics)
    cache_create_sum = sum(int(getattr(m, "cache_creation_tokens", 0) or 0) for m in metrics)
    out["tokens"] = {
        "prompt": prompt_sum,
        "completion": sum(int(m.completion_tokens or 0) for m in metrics),
        "total": sum(int(m.total_tokens or 0) for m in metrics),
    }
    hit_rate = round(cached_sum / prompt_sum, 4) if prompt_sum > 0 else None
    savings_cny = round(
        sum(float(getattr(m, "cache_savings_cny", 0.0) or 0.0) for m in metrics), 9
    )
    out["cache"] = {
        "cached_tokens": cached_sum,
        "cache_creation_tokens": cache_create_sum,
        "hit_rate": hit_rate,
        "savings_cny": savings_cny,
    }
    out["cache_hit_rate"] = hit_rate
    out["cache_savings_cny"] = savings_cny
    out["configured_cost_cny"] = round(sum(float(m.cost_cny or 0) for m in metrics if m.cost_basis == "configured_price"), 9)
    out["unknown_cost_calls"] = sum(m.cost_basis not in ("configured_price", "token_only") for m in metrics)
    token_only_count = sum(m.cost_basis == "token_only" for m in metrics)
    if out["unknown_cost_calls"]:
        out["cost_basis"] = "unknown"
    elif token_only_count and out["configured_cost_cny"] == 0:
        out["cost_basis"] = "token_only"
    else:
        out["cost_basis"] = "configured_price"
    out["cost_estimate_cny"] = None if (out["unknown_cost_calls"] or out["cost_basis"] == "token_only") else out["configured_cost_cny"]
    out["finish_reasons"] = [
        {"name": name, "count": int(count)}
        for name, count in Counter(m.finish_reason for m in metrics if m.finish_reason).most_common(8)
    ]
    out["stream_share"] = round(100.0 * sum(1 for m in metrics if m.stream) / total, 1)
    by_model: dict = defaultdict(lambda: {"calls": 0, "errors": 0, "total_ms": 0, "ttfts": [], "tokens": 0, "prompt_tokens": 0, "cached_tokens": 0, "transports": Counter(), "cost": 0.0, "unknown_cost_calls": 0})
    by_transport: dict = defaultdict(lambda: {"calls": 0, "errors": 0, "total_ms": 0, "ttfts": [], "tokens": 0, "prompt_tokens": 0, "cached_tokens": 0})
    for m in metrics:
        tr = getattr(m, "transport", None) or "server_env"
        bucket = by_model[m.model or "unknown"]
        bucket["calls"] += 1
        if not m.ok:
            bucket["errors"] += 1
        bucket["total_ms"] += int(m.duration_ms or 0)
        if m.ttft_ms is not None:
            bucket["ttfts"].append(int(m.ttft_ms))
        bucket["tokens"] += int(m.total_tokens or 0)
        bucket["prompt_tokens"] += int(m.prompt_tokens or 0)
        bucket["cached_tokens"] += int(getattr(m, "cached_tokens", 0) or 0)
        bucket["transports"][tr] += 1
        if m.cost_basis == "configured_price":
            bucket["cost"] += float(m.cost_cny or 0)
        elif m.cost_basis != "token_only":
            bucket["unknown_cost_calls"] += 1

        tb = by_transport[tr]
        tb["calls"] += 1
        if not m.ok:
            tb["errors"] += 1
        tb["total_ms"] += int(m.duration_ms or 0)
        if m.ttft_ms is not None:
            tb["ttfts"].append(int(m.ttft_ms))
        tb["tokens"] += int(m.total_tokens or 0)
        tb["prompt_tokens"] += int(m.prompt_tokens or 0)
        tb["cached_tokens"] += int(getattr(m, "cached_tokens", 0) or 0)
    out["by_model"] = [
        {
            "model": name,
            "calls": b["calls"],
            "errors": b["errors"],
            "avg_ms": int(b["total_ms"] / b["calls"]) if b["calls"] else 0,
            "p95_ttft_ms": _percentile(b["ttfts"], 0.95) if b["ttfts"] else None,
            "tokens": b["tokens"],
            "avg_tokens": int(b["tokens"] / b["calls"]) if b["calls"] else 0,
            "cache_hit_rate": round(b["cached_tokens"] / b["prompt_tokens"], 4) if b["prompt_tokens"] > 0 else None,
            "primary_transport": b["transports"].most_common(1)[0][0] if b["transports"] else "server_env",
            "cost_cny": round(b["cost"], 9) if (not b["unknown_cost_calls"] and b["cost"] > 0) else None,
            "configured_cost_cny": round(b["cost"], 9), "unknown_cost_calls": b["unknown_cost_calls"],
        }
        for name, b in sorted(by_model.items(), key=lambda kv: -kv[1]["calls"])
    ][:10]
    out["by_transport"] = [
        {
            "transport": tr_name,
            "calls": tb["calls"],
            "errors": tb["errors"],
            "ok_rate": round(100.0 * (tb["calls"] - tb["errors"]) / tb["calls"], 1) if tb["calls"] else None,
            "avg_ms": int(tb["total_ms"] / tb["calls"]) if tb["calls"] else 0,
            "p95_ttft_ms": _percentile(tb["ttfts"], 0.95) if tb["ttfts"] else None,
            "tokens": tb["tokens"],
            "avg_tokens": int(tb["tokens"] / tb["calls"]) if tb["calls"] else 0,
            "cache_hit_rate": round(tb["cached_tokens"] / tb["prompt_tokens"], 4) if tb["prompt_tokens"] > 0 else None,
        }
        for tr_name, tb in sorted(by_transport.items(), key=lambda kv: -kv[1]["calls"])
    ]

    by_prompt: dict[str, dict] = defaultdict(lambda: {
        "calls": 0, "ok": 0, "durations": [], "ttfts": [], "prompt_tokens": 0, "cached_tokens": 0, "cost": 0.0,
    })
    by_release: dict[str, dict] = defaultdict(lambda: {
        "calls": 0, "ok": 0, "durations": [], "ttfts": [], "prompt_tokens": 0, "cached_tokens": 0, "cost": 0.0,
    })
    for m in metrics:
        for bucket_map, key_val in (
            (by_prompt, m.prompt_bundle_version or "unversioned"),
            (by_release, getattr(m, "release_sha", None) or "unknown"),
        ):
            bk = bucket_map[key_val]
            bk["calls"] += 1
            if m.ok:
                bk["ok"] += 1
            bk["durations"].append(int(m.duration_ms or 0))
            if m.ttft_ms is not None:
                bk["ttfts"].append(int(m.ttft_ms))
            bk["prompt_tokens"] += int(m.prompt_tokens or 0)
            bk["cached_tokens"] += int(getattr(m, "cached_tokens", 0) or 0)
            if m.cost_basis == "configured_price":
                bk["cost"] += float(m.cost_cny or 0.0)

    def _serialize_cohort(label_key: str, data_map: dict[str, dict], limit: int = 12) -> list[dict]:
        rows_out = []
        for k, bk in sorted(data_map.items(), key=lambda kv: -kv[1]["calls"])[:limit]:
            c = bk["calls"]
            rows_out.append({
                label_key: k,
                "calls": c,
                "ok_rate": round(100.0 * bk["ok"] / c, 1) if c else None,
                "avg_ms": int(sum(bk["durations"]) / c) if c else 0,
                "p95_ms": _percentile(bk["durations"], 0.95) if bk["durations"] else None,
                "ttft_p95_ms": _percentile(bk["ttfts"], 0.95) if bk["ttfts"] else None,
                "cache_hit_rate": round(bk["cached_tokens"] / bk["prompt_tokens"], 4) if bk["prompt_tokens"] > 0 else None,
                "configured_cost_cny": round(bk["cost"], 6),
            })
        return rows_out

    out["by_prompt_version"] = _serialize_cohort("prompt_bundle_version", by_prompt, 12)
    out["by_release_sha"] = _serialize_cohort("release_sha", by_release, 10)
    return out


async def _quality_block(session: AsyncSession) -> dict:
    """回复质量: 会话/消息量, 中断/失败/重试率。"""
    out: dict = {
        "sessions": 0,
        "messages": 0,
        "assistant": {"completed": 0, "failed": 0, "interrupted": 0, "generating": 0},
        "failure_rate": None,
        "retry_rate": None,
    }
    try:
        async with session.begin_nested():
            out["sessions"] = int(
                (
                    await session.execute(
                        select(func.count(StudySession.id))
                        .join(Workspace, StudySession.workspace_id == Workspace.id)
                        .where(Workspace.is_eval.is_(False))
                    )
                ).scalar()
                or 0
            )
            out["messages"] = int(
                (
                    await session.execute(
                        select(func.count(StudyMessage.id))
                        .join(StudySession, StudyMessage.session_id == StudySession.id)
                        .join(Workspace, StudySession.workspace_id == Workspace.id)
                        .where(Workspace.is_eval.is_(False))
                    )
                ).scalar()
                or 0
            )
            rows = (
                await session.execute(
                    select(StudyMessage.status, func.count(StudyMessage.id))
                    .join(StudySession, StudyMessage.session_id == StudySession.id)
                    .join(Workspace, StudySession.workspace_id == Workspace.id)
                    .where(Workspace.is_eval.is_(False), StudyMessage.role == "assistant")
                    .group_by(StudyMessage.status)
                )
            ).all()
            for status, count in rows:
                out["assistant"][status] = int(count)
            assist = out["assistant"]
            answered = assist["completed"] + assist["failed"] + assist["interrupted"]
            if answered:
                out["failure_rate"] = round(100.0 * assist["failed"] / answered, 1)
            retried = int(
                (
                    await session.execute(
                        select(func.count(StudyMessage.id))
                        .join(StudySession, StudyMessage.session_id == StudySession.id)
                        .join(Workspace, StudySession.workspace_id == Workspace.id)
                        .where(
                            Workspace.is_eval.is_(False),
                            StudyMessage.role == "assistant",
                            StudyMessage.attempt > 1,
                        )
                    )
                ).scalar()
                or 0
            )
            if answered:
                out["retry_rate"] = round(100.0 * retried / answered, 1)
    except Exception:
        record_failure(FailureCode.OPS_QUALITY)
    return out


async def _engine_block(session: AsyncSession) -> dict:
    """引擎运行成功率(最近 500 条 trace 与 span)。"""
    out: dict = {"traces": 0, "success_rate": None, "spans": 0, "span_error_rate": None}
    try:
        async with session.begin_nested():
            traces = (
                await session.execute(
                    select(Trace).where(Trace.is_eval.is_(False)).order_by(Trace.id.desc()).limit(500)
                )
            ).scalars().all()
            out["traces"] = len(traces)
            if traces:
                success = sum(1 for t in traces if t.status == "SUCCESS")
                out["success_rate"] = round(100.0 * success / len(traces), 1)
            spans = (
                await session.execute(
                    select(TraceSpan)
                    .join(Trace, TraceSpan.trace_id == Trace.id)
                    .where(Trace.is_eval.is_(False))
                    .order_by(TraceSpan.id.desc())
                    .limit(2000)
                )
            ).scalars().all()
            out["spans"] = len(spans)
            if spans:
                errors = sum(1 for s in spans if s.status == "ERROR")
                out["span_error_rate"] = round(100.0 * errors / len(spans), 1)
    except Exception:
        record_failure(FailureCode.OPS_ENGINE)
    return out


async def _trend_block(session: AsyncSession, days: int = 14) -> list[dict]:
    """统计窗口内: 调用数 + 成本 + 用户数(遥测)。"""
    try:
        async with session.begin_nested():
            rows = (
                await session.execute(
                    select(
                        _DAY.label("day"),
                        func.count(AgentMetric.id),
                        func.sum(AgentMetric.cost_cny).filter(AgentMetric.cost_basis == "configured_price"),
                        func.count(AgentMetric.id).filter(AgentMetric.cost_basis.not_in(("configured_price", "token_only", "replay_frozen"))),
                    )
                    .where(
                        AgentMetric.is_eval.is_(False),
                        AgentMetric.created_at >= _window_start(days),
                        ((AgentMetric.provider.is_distinct_from("fixture")) | (AgentMetric.billing_call_id.is_not(None))),
                    )
                    .group_by(_DAY)
                    .order_by(_DAY)
                )
            ).all()
    except Exception:
        record_failure(FailureCode.OPS_TREND)
        return []
    by_day = {
        str(day)[:10]: {"date": str(day)[:10], "calls": int(calls), "cost_cny": round(float(cost or 0), 9) if not unknown else None,
                        "configured_cost_cny": round(float(cost or 0), 9), "unknown_cost_calls": int(unknown), "users": 0}
        for day, calls, cost, unknown in rows
    }
    try:
        async with session.begin_nested():
            user_rows = (
                await session.execute(
                    select(
                        func.date_trunc("day", func.timezone("Asia/Shanghai", TelemetryEvent.created_at)).label("day"),
                        func.count(func.distinct(TelemetryEvent.client_id)),
                    )
                    .where(
                        TelemetryEvent.is_eval.is_(False),
                        TelemetryEvent.created_at >= _window_start(days),
                    )
                    .group_by(func.date_trunc("day", func.timezone("Asia/Shanghai", TelemetryEvent.created_at)))
                )
            ).all()
            for day, users in user_rows:
                key = str(day)[:10]
                if key in by_day:
                    by_day[key]["users"] = int(users)
    except Exception:
        record_failure(FailureCode.OPS_USERS)
    return list(by_day.values())


async def _trajectory_block(session: AsyncSession, days: int = 14) -> dict:
    """Agent 轨迹效率: 路由分层、RAG 召回质量、ReAct 终止归因、工具错误/截断、自愈重试、上下文压缩与 HITL 转化。"""
    out: dict = {
        "router_tiers": {},
        "clarification_rate": None,
        "rag": {
            "calls": 0, "empty_rate": None, "abstention_rate": None,
            "rewrite_rate": None, "avg_ms": None, "p95_ms": None,
        },
        "react": {
            "turns": 0, "avg_rounds": None, "avg_tool_calls": None,
            "budget_hit_rate": None, "stop_reasons": {},
        },
        "tools": [],
        "self_heal_count": 0,
        "self_heal_by_kind": {},
        "compactions": 0,
        "hitl": {"total": 0, "approval_rate": None, "by_status": {}},
    }
    cutoff = _window_start(days)
    try:
        async with session.begin_nested():
            spans = (
                await session.execute(
                    select(TraceSpan)
                    .join(Trace, TraceSpan.trace_id == Trace.id)
                    .where(Trace.is_eval.is_(False), Trace.started_at >= cutoff)
                    .order_by(TraceSpan.id.desc())
                    .limit(4000)
                )
            ).scalars().all()

            router_tiers: Counter[str] = Counter()
            rag_durations: list[int] = []
            rag_empty = 0
            rag_abstained = 0
            rag_rewrites = 0
            rag_diag_seen = 0
            rag_latest_lineage: dict | None = None
            react_stops: Counter[str] = Counter()
            react_rounds: list[int] = []
            react_tool_counts: list[int] = []
            tool_stats: dict[str, dict] = defaultdict(lambda: {"calls": 0, "errors": 0, "truncated": 0, "dur_sum": 0})
            self_heal_kinds: Counter[str] = Counter()
            compactions = 0

            for sp in spans:
                det = sp.detail if isinstance(sp.detail, dict) else {}
                if sp.name == "router.hybrid" or sp.span_kind == "ROUTER":
                    tier = str(det.get("tier") or "unknown")
                    router_tiers[tier] += 1
                elif sp.name == "rag.parallel_gather":
                    rag_durations.append(int(sp.duration_ms or 0))
                    if int(det.get("source_count") or 0) <= 0:
                        rag_empty += 1
                    rdiag = det.get("rag_diagnostics")
                    if isinstance(rdiag, dict):
                        rag_diag_seen += 1
                        if rdiag.get("abstained"):
                            rag_abstained += 1
                        if rdiag.get("rewrite_triggered"):
                            rag_rewrites += 1
                        if isinstance(rdiag.get("rag_lineage"), dict):
                            rag_latest_lineage = rdiag["rag_lineage"]
                elif sp.name == "turn.study_chat":
                    sr = det.get("react_stop_reason")
                    if sr:
                        react_stops[str(sr)] += 1
                    if det.get("react_rounds_used") is not None:
                        react_rounds.append(int(det["react_rounds_used"]))
                    if det.get("react_tool_calls") is not None:
                        react_tool_counts.append(int(det["react_tool_calls"]))
                elif sp.span_kind == "TOOL" or sp.name.startswith("tool."):
                    tname = str(det.get("tool_name") or sp.name.removeprefix("tool.") or "unknown")
                    tb = tool_stats[tname]
                    tb["calls"] += 1
                    if sp.status == TraceSpan.STATUS_ERROR or det.get("tool_status") == "error":
                        tb["errors"] += 1
                    if det.get("truncated"):
                        tb["truncated"] += 1
                    tb["dur_sum"] += int(sp.duration_ms or 0)
                elif sp.name == "context.rolling_summary":
                    compactions += 1

                if sp.status == TraceSpan.STATUS_HEALED or det.get("self_healed"):
                    rk = str(det.get("retry_kind") or "healed")
                    self_heal_kinds[rk] += 1

            total_routed = sum(router_tiers.values())
            out["router_tiers"] = dict(router_tiers)
            out["clarification_rate"] = (
                round(100.0 * router_tiers.get("clarification_gate", 0) / total_routed, 1)
                if total_routed else None
            )

            rag_calls = len(rag_durations)
            out["rag"] = {
                "calls": rag_calls,
                "empty_rate": round(100.0 * rag_empty / rag_calls, 1) if rag_calls else None,
                "abstention_rate": round(100.0 * rag_abstained / rag_diag_seen, 1) if rag_diag_seen else None,
                "rewrite_rate": round(100.0 * rag_rewrites / rag_diag_seen, 1) if rag_diag_seen else None,
                "avg_ms": int(sum(rag_durations) / rag_calls) if rag_calls else None,
                "p95_ms": _percentile(rag_durations, 0.95) if rag_durations else None,
                "latest_lineage": rag_latest_lineage,
            }

            react_turns = sum(react_stops.values())
            budget_hits = sum(cnt for sr, cnt in react_stops.items() if sr != "completed")
            out["react"] = {
                "turns": react_turns,
                "avg_rounds": round(sum(react_rounds) / len(react_rounds), 2) if react_rounds else None,
                "avg_tool_calls": round(sum(react_tool_counts) / len(react_tool_counts), 2) if react_tool_counts else None,
                "budget_hit_rate": round(100.0 * budget_hits / react_turns, 1) if react_turns else None,
                "stop_reasons": dict(react_stops),
            }
            out["tools"] = [
                {
                    "tool": name,
                    "calls": tb["calls"],
                    "errors": tb["errors"],
                    "error_rate": round(100.0 * tb["errors"] / tb["calls"], 1) if tb["calls"] else 0.0,
                    "truncated_rate": round(100.0 * tb["truncated"] / tb["calls"], 1) if tb["calls"] else 0.0,
                    "avg_ms": int(tb["dur_sum"] / tb["calls"]) if tb["calls"] else 0,
                }
                for name, tb in sorted(tool_stats.items(), key=lambda kv: -kv[1]["calls"])[:12]
            ]
            out["self_heal_count"] = sum(self_heal_kinds.values())
            out["self_heal_by_kind"] = dict(self_heal_kinds)
            out["compactions"] = compactions

            from app.models.tool_invocation import ToolInvocation

            inv_rows = (
                await session.execute(
                    select(ToolInvocation.status, func.count(ToolInvocation.id))
                    .join(Workspace, ToolInvocation.workspace_id == Workspace.id)
                    .where(Workspace.is_eval.is_(False), ToolInvocation.created_at >= cutoff)
                    .group_by(ToolInvocation.status)
                )
            ).all()
            by_st = {str(st): int(cnt) for st, cnt in inv_rows}
            inv_total = sum(by_st.values())
            approved_n = by_st.get("EXECUTED", 0) + by_st.get("APPROVED", 0)
            decided_n = approved_n + by_st.get("REJECTED", 0) + by_st.get("EXPIRED", 0)
            out["hitl"] = {
                "total": inv_total,
                "approval_rate": round(100.0 * approved_n / decided_n, 1) if decided_n else None,
                "by_status": by_st,
            }
    except Exception:
        record_failure(FailureCode.OPS_ENGINE)
    return out


async def _feedback_block(session: AsyncSession, days: int = 14) -> dict:
    """用户显式赞/踩与隐式负反馈汇总（Reward Signal）。"""
    out: dict = {
        "total": 0,
        "up": 0,
        "down": 0,
        "positive_rate": None,
        "top_reason_tags": [],
        "implicit_negative": {
            "chat.regenerate": 0,
            "chat.stop_stream": 0,
            "chat.quick_reask": 0,
            "mock.abandon": 0,
        },
    }
    cutoff = _window_start(days)
    try:
        from app.models.rsi import MessageFeedback

        async with session.begin_nested():
            rating_rows = (
                await session.execute(
                    select(MessageFeedback.rating, func.count(MessageFeedback.id))
                    .where(MessageFeedback.is_eval.is_(False), MessageFeedback.created_at >= cutoff)
                    .group_by(MessageFeedback.rating)
                )
            ).all()
            for rating, cnt in rating_rows:
                if rating in ("up", "down"):
                    out[rating] = int(cnt)
            out["total"] = out["up"] + out["down"]
            if out["total"] > 0:
                out["positive_rate"] = round(100.0 * out["up"] / out["total"], 1)

            tag_rows = (
                await session.execute(
                    select(MessageFeedback.reason_tag, func.count(MessageFeedback.id))
                    .where(
                        MessageFeedback.is_eval.is_(False),
                        MessageFeedback.created_at >= cutoff,
                        MessageFeedback.rating == "down",
                        MessageFeedback.reason_tag.is_not(None),
                    )
                    .group_by(MessageFeedback.reason_tag)
                    .order_by(func.count(MessageFeedback.id).desc())
                    .limit(8)
                )
            ).all()
            out["top_reason_tags"] = [{"tag": str(tag), "count": int(cnt)} for tag, cnt in tag_rows]

            imp_events = tuple(out["implicit_negative"].keys())
            imp_rows = (
                await session.execute(
                    select(TelemetryEvent.event, func.count(TelemetryEvent.id))
                    .where(
                        TelemetryEvent.is_eval.is_(False),
                        TelemetryEvent.created_at >= cutoff,
                        TelemetryEvent.event.in_(imp_events),
                    )
                    .group_by(TelemetryEvent.event)
                )
            ).all()
            for ev, cnt in imp_rows:
                if ev in out["implicit_negative"]:
                    out["implicit_negative"][ev] = int(cnt)
    except Exception:
        record_failure(FailureCode.RSI_FEEDBACK)
    return out


@router.get("/ops/metrics/summary")
async def ops_summary(
    days: int = Query(14, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """云服务指标汇总: 业务 / 工程 / 质量 / 成本 / 轨迹 / 反馈 / 趋势。仅本地所有者可见。"""
    business = await _telemetry_block(session)
    agent = await _agent_block(session, days)
    quality = await _quality_block(session)
    engine = await _engine_block(session)
    trajectory = await _trajectory_block(session, days)
    feedback = await _feedback_block(session, days)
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
        "trend": await _trend_block(session, days),
        "failure_signals": failure_snapshot(),
    }


@router.get("/ops/metrics/recent")
async def ops_recent(
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """最近调用明细(drill-down)。"""
    rows = (
        await session.execute(
            select(AgentMetric).where(
                AgentMetric.is_eval.is_(False),
                ((AgentMetric.provider.is_distinct_from("fixture")) | (AgentMetric.billing_call_id.is_not(None))),
            )
            .order_by(AgentMetric.id.desc()).limit(limit)
        )
    ).scalars().all()
    return {
        "items": [
            {
                "id": m.id,
                "kind": m.kind,
                "model": m.model,
                "provider": m.provider,
                "transport": getattr(m, "transport", None) or "server_env",
                "duration_ms": m.duration_ms,
                "ttft_ms": m.ttft_ms,
                "total_tokens": m.total_tokens,
                "cost_cny": m.cost_cny, "cost_basis": m.cost_basis,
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
    llm = {"configured": False, "model": None, "source": "none", "byok_mode": "local_only"}
    try:
        from app.ai.llm.adapter import get_llm_config
        from app.platform.runtime.profile import get_profile_defaults

        defaults = get_profile_defaults()
        cfg = await get_llm_config()
        has_key = bool(cfg and str(cfg.get("api_key") or "").strip() and str(cfg.get("source") or "none") != "none")
        llm = {
            "configured": has_key,
            "model": (cfg or {}).get("model") if has_key else None,
            "source": str((cfg or {}).get("source") or "none") if has_key else "none",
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

    rsi_judge: dict = {"configured": False, "source": "none", "tripped": False, "daily_tokens": 0, "daily_max_tokens": 2_000_000, "skipped_no_key_jobs": 0}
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

    return {
        "ok": db_ok,
        "database": db_ok,
        "llm": llm,
        "worker": worker,
        "edge_fleet": edge_fleet,
        "rsi_judge": rsi_judge,
        "failure_signals": failure_snapshot(),
    }


@router.get("/ops/http-errors")
async def http_errors(request: Request, _owner=Depends(require_local_owner)):
    """Only this app worker since startup. Not a durable fleet-wide error rate."""
    return request.app.state.http_error_counts.snapshot()


@router.get('/ops/alerts')
async def alert_status(scope: str = Query('default', pattern=r'^[a-zA-Z0-9_-]{1,48}$'),
                       session: AsyncSession = Depends(get_session), _owner=Depends(require_local_owner)):
    """Read durable safe status only. Never sends mail or accepts filesystem input."""
    from app.ai.telemetry.alerts.incidents import snapshot
    try:
        return await snapshot(session, scope)
    except Exception:
        record_failure(FailureCode.ALERT_STATE)
        raise HTTPException(503, detail={'code': 'ALERT_STATE_UNAVAILABLE'}) from None


@router.get("/ops/diagnostics/analytics")
async def ops_diagnostics_analytics(
    days: int = Query(14, ge=1, le=90),
    model: str | None = Query(None, max_length=120),
    category: str | None = Query(None, max_length=48),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only diagnostic analytics: exam funnel, failing fields, repairs, model matrix & Zero-LLM auto-insights."""
    from app.ai.telemetry.analytics import build_diagnostics_analytics

    return await build_diagnostics_analytics(session, days=days, model=model, category=category)


@router.get("/ops/diagnostics")
async def ops_diagnostics_list(
    days: int = Query(14, ge=1, le=90),
    category: str | None = Query(None, max_length=48),
    outcome: str | None = Query(None, max_length=32),
    error_code: str | None = Query(None, max_length=64),
    model: str | None = Query(None, max_length=120),
    search: str | None = Query(None, max_length=120),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=5000),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only paginated diagnostic stream (lightweight list omitting 64KB repro_payload)."""
    from app.ai.telemetry.analytics import list_diagnostics

    return await list_diagnostics(
        session,
        days=days,
        category=category,
        outcome=outcome,
        error_code=error_code,
        model=model,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.get("/ops/diagnostics/export")
async def ops_diagnostics_export(
    format: str = Query("markdown", pattern="^(markdown|json)$"),
    days: int = Query(14, ge=1, le=90),
    include: str | None = Query(None, max_length=200),
    template: str = Query("optimize_prompt", pattern="^(optimize_prompt|fix_bug|perf_review|billing_audit)$"),
    model: str | None = Query(None, max_length=120),
    category: str | None = Query(None, max_length=48),
    download: bool = Query(False),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only batch export of redacted telemetry & diagnostics for an external Coding Agent."""
    from app.ai.telemetry.analytics import export_diagnostics_bundle

    summary_snapshot = {
        "agent": await _agent_block(session, days),
        "quality": await _quality_block(session),
        "engine": await _engine_block(session),
        "trajectory": await _trajectory_block(session, days),
        "feedback": await _feedback_block(session, days),
    }
    content, media_type, filename = await export_diagnostics_bundle(
        session,
        ops_summary_data=summary_snapshot,
        fmt=format,
        days=days,
        include=include,
        template=template,
        model=model,
        category=category,
    )
    headers = {"Cache-Control": "no-store"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return Response(content=content, media_type=media_type, headers=headers)


@router.get("/ops/diagnostics/{diag_id}")
async def ops_diagnostic_detail(
    diag_id: int,
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only full 4-layer redacted diagnostic snapshot with deterministic attribution."""
    from app.ai.telemetry.analytics import get_diagnostic_detail

    detail = await get_diagnostic_detail(session, diag_id)
    if detail is None:
        raise HTTPException(404, detail={"code": "DIAGNOSTIC_NOT_FOUND", "id": diag_id})
    return detail


@router.get("/ops/diagnostics/{diag_id}/export")
async def ops_diagnostic_single_export(
    diag_id: int,
    format: str = Query("markdown", pattern="^(markdown|json|pytest)$"),
    layers: str | None = Query(None, max_length=120),
    include_similar: bool = Query(True),
    include_prompt: bool = Query(True),
    download: bool = Query(False),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only single-incident export as Agent-Ready Markdown, JSON, or pytest regression scaffold."""
    from app.ai.telemetry.analytics import export_single_diagnostic

    exported = await export_single_diagnostic(
        session,
        diag_id,
        fmt=format,
        layers=layers,
        include_similar=include_similar,
        include_prompt=include_prompt,
    )
    if exported is None:
        raise HTTPException(404, detail={"code": "DIAGNOSTIC_NOT_FOUND", "id": diag_id})
    content, media_type, filename = exported
    headers = {"Cache-Control": "no-store"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return Response(content=content, media_type=media_type, headers=headers)


# --- M3: Owner-only RSI Control Plane, Online Judge Overview & Antigravity Incremental Pull ---

from pydantic import BaseModel, ConfigDict, Field as PydanticField
from typing import Literal as TypingLiteral


class RsiExperimentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    slug: str = PydanticField(min_length=3, max_length=96, pattern=r"^[a-z0-9][a-z0-9._-]{2,95}$")
    tier: TypingLiteral["tier1_config", "tier2_release"] = "tier1_config"
    target_domain: TypingLiteral[
        "prompt", "react", "rag", "routing", "workflow", "scoring", "voice", "edge", "bugfix", "feedback"
    ]
    hypothesis: str = PydanticField(min_length=5, max_length=2000)
    ledger_run_id: str | None = PydanticField(default=None, max_length=64)
    override_payload: dict = PydanticField(default_factory=dict)
    release_sha: str | None = PydanticField(default=None, max_length=40)
    baseline_release_sha: str | None = PydanticField(default=None, max_length=40)
    prev_backup_dir: str | None = PydanticField(default=None, max_length=320)
    guardrails: dict = PydanticField(default_factory=dict)


class RsiExperimentTransition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    target_status: TypingLiteral[
        "DEV_ONLY", "CANARY_10", "CANARY_30", "FULL_100", "SOAK", "COMPLETED", "ROLLED_BACK"
    ]
    reason: str | None = PydanticField(default=None, max_length=500)


_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"DEV_ONLY", "CANARY_10", "SOAK", "ROLLED_BACK"},
    "DEV_ONLY": {"CANARY_10", "CANARY_30", "FULL_100", "COMPLETED", "ROLLED_BACK"},
    "CANARY_10": {"CANARY_30", "FULL_100", "COMPLETED", "ROLLED_BACK"},
    "CANARY_30": {"FULL_100", "COMPLETED", "ROLLED_BACK"},
    "FULL_100": {"COMPLETED", "ROLLED_BACK"},
    "SOAK": {"COMPLETED", "ROLLED_BACK"},
    "COMPLETED": set(),
    "ROLLED_BACK": set(),
}

_STATUS_TRAFFIC_PCT: dict[str, int] = {
    "DRAFT": 0,
    "DEV_ONLY": 0,
    "CANARY_10": 10,
    "CANARY_30": 30,
    "FULL_100": 100,
    "SOAK": 100,
    "COMPLETED": 100,
    "ROLLED_BACK": 0,
}


@router.get("/ops/rsi/overview")
async def ops_rsi_overview(
    days: int = Query(14, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only RSI Experiment Lab overview: Online Judge 4D trends, fuse, experiments & low-score queue."""
    from app.ai.rsi.attribution import build_rsi_overview

    return await build_rsi_overview(session, days=days)


@router.get("/ops/rsi/ledger")
async def ops_rsi_ledger(
    limit: int = Query(30, ge=1, le=100),
    _owner=Depends(require_local_owner),
):
    """Owner-only read of the Git RSI dual-ledger (`docs/rsi/ledger.jsonl`) and per-domain cooldown status."""
    import json
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    ledger_path = repo_root / "docs" / "rsi" / "ledger.jsonl"
    entries: list[dict] = []
    if ledger_path.is_file():
        for raw_line in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    entries.append(obj)
            except Exception:
                continue

    now_utc = datetime.now(timezone.utc)
    by_domain: dict[str, list[dict]] = defaultdict(list)
    normalized_entries: list[dict] = []
    for e in entries:
        dom = str(e.get("target_domain") or e.get("domain") or "unknown")
        verdict_val = str(e.get("verdict") or e.get("status") or "UNKNOWN").upper()
        delta_text = str(e.get("metric_delta") or e.get("delta") or "").strip()
        if not delta_text:
            notes_str = str(e.get("notes") or "").strip()
            if notes_str:
                delta_text = notes_str[:160]
            elif isinstance(e.get("metrics"), dict) and e["metrics"]:
                parts = [
                    f"{k}={v}"
                    for k, v in list(e["metrics"].items())[:4]
                    if k != "cost_cny"
                ]
                delta_text = " · ".join(parts)
        norm = {
            **e,
            "domain": dom,
            "target_domain": dom,
            "verdict": verdict_val,
            "metric_delta": delta_text or "--",
        }
        normalized_entries.append(norm)
        by_domain[dom].append(norm)

    domain_cooldowns: list[dict] = []
    for dom, d_runs in sorted(by_domain.items()):
        last = d_runs[-1]
        last_status = str(last.get("verdict") or "").upper()
        prev_status = str(d_runs[-2].get("verdict") or "").upper() if len(d_runs) >= 2 else ""
        raw_until = last.get("cooldown_until")
        cooldown_active = False
        if raw_until:
            try:
                until_dt = datetime.fromisoformat(str(raw_until).replace("Z", "+00:00"))
                if until_dt.tzinfo is None:
                    until_dt = until_dt.replace(tzinfo=timezone.utc)
                cooldown_active = until_dt > now_utc
            except Exception:
                cooldown_active = False
        else:
            cooldown_active = last_status == "ROLLED_BACK" or (
                last_status == "DISCARDED" and prev_status == "DISCARDED"
            )
        domain_cooldowns.append({
            "domain": dom,
            "total_runs": len(d_runs),
            "keep_count": sum(1 for r in d_runs if str(r.get("verdict") or "").upper() == "KEEP"),
            "last_run_id": str(last.get("run_id") or ""),
            "last_verdict": last_status or "UNKNOWN",
            "in_cooldown": cooldown_active,
            "cooldown_until": raw_until,
        })

    keep_total = sum(1 for r in normalized_entries if r["verdict"] == "KEEP")
    discarded_total = sum(1 for r in normalized_entries if r["verdict"] == "DISCARDED")
    rolled_back_total = sum(1 for r in normalized_entries if r["verdict"] == "ROLLED_BACK")
    recent_runs = list(reversed(normalized_entries))[:limit]
    return {
        "exists": ledger_path.is_file(),
        "total": len(normalized_entries),
        "summary": {
            "total": len(normalized_entries),
            "keep": keep_total,
            "discarded": discarded_total,
            "rolled_back": rolled_back_total,
            "cooldown_domains": sum(1 for d in domain_cooldowns if d["in_cooldown"]),
        },
        "domain_cooldowns": domain_cooldowns,
        "runs": recent_runs,
    }


@router.get("/ops/rsi/experiments")
async def ops_rsi_experiments_list(
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    from app.ai.rsi.attribution import compute_experiment_comparison, serialize_experiment
    from app.models.rsi import RsiExperiment

    rows = (
        await session.scalars(
            select(RsiExperiment).order_by(RsiExperiment.updated_at.desc(), RsiExperiment.id.desc()).limit(50)
        )
    ).all()
    items = [serialize_experiment(r, await compute_experiment_comparison(session, r)) for r in rows]
    return {"items": items}


@router.post("/ops/rsi/experiments", status_code=201)
async def ops_rsi_experiment_create(
    body: RsiExperimentCreate,
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    from app.ai.rsi.attribution import serialize_experiment
    from app.ai.rsi.context import get_release_sha
    from app.models.rsi import RsiExperiment, RsiExperimentEvent

    existing = await session.scalar(select(RsiExperiment.id).where(RsiExperiment.slug == body.slug))
    if existing is not None:
        raise HTTPException(409, detail={"code": "RSI_EXPERIMENT_SLUG_EXISTS", "slug": body.slug})

    exp = RsiExperiment(
        slug=body.slug,
        tier=body.tier,
        target_domain=body.target_domain,
        hypothesis=body.hypothesis,
        ledger_run_id=body.ledger_run_id,
        status=RsiExperiment.STATUS_DRAFT,
        traffic_pct=0,
        override_payload=body.override_payload,
        release_sha=body.release_sha or get_release_sha(),
        baseline_release_sha=body.baseline_release_sha,
        prev_backup_dir=body.prev_backup_dir,
        guardrails=body.guardrails,
    )
    session.add(exp)
    await session.flush()
    session.add(
        RsiExperimentEvent(
            experiment_id=exp.id,
            actor="owner",
            action="create",
            from_status=None,
            to_status=exp.status,
            detail={"tier": exp.tier, "target_domain": exp.target_domain},
        )
    )
    await session.commit()
    return serialize_experiment(exp)


@router.post("/ops/rsi/experiments/{exp_id}/transition")
async def ops_rsi_experiment_transition(
    exp_id: int,
    body: RsiExperimentTransition,
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    from app.ai.rsi.attribution import compute_experiment_comparison, serialize_experiment
    from app.ai.rsi.overrides import invalidate_override_cache
    from app.models.rsi import RsiExperiment, RsiExperimentEvent

    exp = await session.get(RsiExperiment, exp_id)
    if exp is None:
        raise HTTPException(404, detail={"code": "RSI_EXPERIMENT_NOT_FOUND", "id": exp_id})

    allowed = _ALLOWED_TRANSITIONS.get(exp.status, set())
    if body.target_status not in allowed:
        raise HTTPException(
            409,
            detail={
                "code": "RSI_INVALID_TRANSITION",
                "from": exp.status,
                "to": body.target_status,
                "allowed": sorted(allowed),
            },
        )
    prev = exp.status
    now = datetime.now(timezone.utc)
    exp.status = body.target_status
    exp.traffic_pct = _STATUS_TRAFFIC_PCT.get(body.target_status, exp.traffic_pct)
    if body.target_status == RsiExperiment.STATUS_SOAK and exp.soak_until is None:
        exp.soak_until = now + timedelta(hours=24)
    if body.target_status == RsiExperiment.STATUS_ROLLED_BACK:
        exp.rollback_reason = (body.reason or "manual_owner_rollback")[:500]
    exp.updated_at = now
    session.add(
        RsiExperimentEvent(
            experiment_id=exp.id,
            actor="owner",
            action="rollback" if body.target_status == RsiExperiment.STATUS_ROLLED_BACK else "transition",
            from_status=prev,
            to_status=body.target_status,
            detail={"reason": body.reason, "traffic_pct": exp.traffic_pct},
        )
    )
    await session.commit()
    invalidate_override_cache()
    comp = await compute_experiment_comparison(session, exp)
    return serialize_experiment(exp, comp)


@router.get("/ops/rsi/pull")
async def ops_rsi_pull(
    since: str | None = Query(None, max_length=64),
    days: int = Query(14, ge=1, le=90),
    limit: int = Query(50, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only incremental redacted pull bundle for local Antigravity RSI CLI."""
    from app.ai.rsi.bad_cases import build_rsi_pull_bundle

    summary_snapshot = {
        "agent": await _agent_block(session, days),
        "quality": await _quality_block(session),
        "engine": await _engine_block(session),
        "trajectory": await _trajectory_block(session, days),
        "feedback": await _feedback_block(session, days),
    }
    return await build_rsi_pull_bundle(
        session,
        ops_summary_data=summary_snapshot,
        since=since,
        days=days,
        limit=limit,
    )


@router.get("/ops/traces/{trace_ref}")
async def ops_trace_detail(
    trace_ref: str,
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only cross-account OTel Trace lookup by numeric Trace.id, otel_trace_id, or short_code."""
    from app.ai.telemetry.tracing import build_span_tree, derive_otel_trace_id, serialize_span_node

    ref = trace_ref.strip()
    if not ref:
        raise HTTPException(404, detail="trace not found")
    stmt = select(Trace).where(
        (Trace.otel_trace_id == ref) | (Trace.short_code == ref)
    )
    if ref.isdigit():
        stmt = select(Trace).where(
            (Trace.id == int(ref)) | (Trace.otel_trace_id == ref) | (Trace.short_code == ref)
        )
    t = (await session.execute(stmt.order_by(Trace.id.desc()).limit(1))).scalar_one_or_none()
    if t is None:
        raise HTTPException(404, detail="trace not found")
    redact = t.kind == "project_autopilot"
    trace_hex = getattr(t, "otel_trace_id", None) or derive_otel_trace_id(t.id or t.short_code)
    nodes = build_span_tree(
        [
            serialize_span_node(
                s,
                trace_started_at=t.started_at,
                fallback_trace_id=trace_hex,
                redact_cost=redact,
            )
            for s in sorted(t.spans, key=lambda x: x.id or 0)
        ]
    )
    return {
        "id": t.id,
        "short_code": t.short_code,
        "otel_trace_id": trace_hex,
        "kind": t.kind,
        "title": t.title,
        "status": t.status,
        "duration_ms": t.duration_ms,
        "started_at": t.started_at.isoformat() if t.started_at else None,
        "finished_at": t.finished_at.isoformat() if t.finished_at else None,
        "spans": nodes,
    }
