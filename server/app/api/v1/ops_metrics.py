"""Core Ops metric aggregation blocks (business telemetry, agent metrics, quality, engine, trend)."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.agent_metrics import summarize_agent
from app.models import AgentMetric, StudyMessage, StudySession, TelemetryEvent, Trace, TraceSpan, Workspace
from app.platform.runtime.failure_signals import FailureCode, record_failure

_DAY = func.date_trunc("day", func.timezone("Asia/Shanghai", AgentMetric.created_at))


def _parent_attr(name: str, default: Any) -> Any:
    """Resolve an attribute on ``app.api.v1.ops`` at call time so monkeypatches propagate."""
    mod = sys.modules.get("app.api.v1.ops")
    return getattr(mod, name, default) if mod is not None else default


def _window_start(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


async def _telemetry_block(session: AsyncSession) -> dict:
    """业务指标: 用户/页面/功能/地域/设备/语言 (匿名, 去重 client_id)。"""
    window_start = _parent_attr("_window_start", _window_start)
    record_fail = _parent_attr("record_failure", record_failure)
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
                                TelemetryEvent.created_at >= window_start(days),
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
        record_fail(FailureCode.OPS_TELEMETRY)
    return summary


def _agent_query(days: int | None, model: str | None):
    window_start = _parent_attr("_window_start", _window_start)
    query = select(AgentMetric).where(
        AgentMetric.is_eval.is_(False),
        AgentMetric.provider.is_distinct_from("fixture") | AgentMetric.billing_call_id.is_not(None),
    )
    if days is not None:
        query = query.where(AgentMetric.created_at >= window_start(days))
    if model:
        if model == "unknown":
            query = query.where(func.coalesce(func.nullif(AgentMetric.model, ""), "unknown") == model)
        else:
            query = query.where(AgentMetric.model == model)
    return query.order_by(AgentMetric.id.desc())


async def _agent_block(session: AsyncSession, days: int = 14, model: str | None = None) -> dict:
    agent_query = _parent_attr("_agent_query", _agent_query)
    summarize = _parent_attr("summarize_agent", summarize_agent)
    record_fail = _parent_attr("record_failure", record_failure)
    limit = 5000
    try:
        async with session.begin_nested():
            rows = (await session.execute(agent_query(days, model).limit(limit + 1))).scalars().all()
    except Exception:
        record_fail(FailureCode.OPS_AGENT)
        return {**summarize([]), "unavailable": True}
    return summarize(rows[:limit], truncated=len(rows) > limit)


async def _quality_block(session: AsyncSession) -> dict:
    """回复质量: 会话/消息量, 中断/失败/重试率。"""
    record_fail = _parent_attr("record_failure", record_failure)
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
        record_fail(FailureCode.OPS_QUALITY)
    return out


async def _engine_block(session: AsyncSession) -> dict:
    """引擎运行成功率(最近 500 条 trace 与 span)。"""
    record_fail = _parent_attr("record_failure", record_failure)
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
        record_fail(FailureCode.OPS_ENGINE)
    return out


async def _trend_block(session: AsyncSession, days: int = 14) -> list[dict]:
    """统计窗口内: 调用数 + 成本 + 用户数(遥测)。"""
    window_start = _parent_attr("_window_start", _window_start)
    record_fail = _parent_attr("record_failure", record_failure)
    day_col = _parent_attr("_DAY", _DAY)
    try:
        async with session.begin_nested():
            rows = (
                await session.execute(
                    select(
                        day_col.label("day"),
                        func.count(AgentMetric.id),
                        func.sum(AgentMetric.cost_cny).filter(AgentMetric.cost_basis == "configured_price"),
                        func.count(AgentMetric.id).filter(
                            AgentMetric.cost_basis.not_in(("configured_price", "token_only", "replay_frozen"))
                        ),
                    )
                    .where(
                        AgentMetric.is_eval.is_(False),
                        AgentMetric.created_at >= window_start(days),
                        ((AgentMetric.provider.is_distinct_from("fixture")) | (AgentMetric.billing_call_id.is_not(None))),
                    )
                    .group_by(day_col)
                    .order_by(day_col)
                )
            ).all()
    except Exception:
        record_fail(FailureCode.OPS_TREND)
        return []
    by_day = {
        str(day)[:10]: {
            "date": str(day)[:10],
            "calls": int(calls),
            "cost_cny": round(float(cost or 0), 9) if not unknown else None,
            "configured_cost_cny": round(float(cost or 0), 9),
            "unknown_cost_calls": int(unknown),
            "users": 0,
        }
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
                        TelemetryEvent.created_at >= window_start(days),
                    )
                    .group_by(func.date_trunc("day", func.timezone("Asia/Shanghai", TelemetryEvent.created_at)))
                )
            ).all()
            for day, users in user_rows:
                key = str(day)[:10]
                if key in by_day:
                    by_day[key]["users"] = int(users)
    except Exception:
        record_fail(FailureCode.OPS_USERS)
    return list(by_day.values())
