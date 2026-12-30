"""Ops trajectory efficiency and user feedback reward aggregation blocks."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.meta_eval import compute_implicit_feedback_rates
from app.ai.telemetry.agent_metrics import percentile
from app.ai.telemetry.trajectory_metrics import aggregate_trajectory_spans, summarize_rag_cache_snapshot
from app.api.v1.ops_metrics import _parent_attr, _window_start
from app.models import TelemetryEvent, Trace, TraceSpan, Workspace
from app.platform.runtime.failure_signals import FailureCode, record_failure


async def _trajectory_block(session: AsyncSession, days: int = 14) -> dict:
    """Agent 轨迹效率: 路由分层、RAG 召回/缓存、TurnFuse 终止归因、工具效率、子代理、自愈与 HITL 转化。"""
    window_start = _parent_attr("_window_start", _window_start)
    pct_fn = _parent_attr("percentile", percentile)
    record_fail = _parent_attr("record_failure", record_failure)
    out: dict = {
        "router_tiers": {},
        "clarification_rate": None,
        "rag": {
            "calls": 0, "empty_rate": None, "abstention_rate": None,
            "rewrite_rate": None, "avg_ms": None, "p95_ms": None,
            "latest_lineage": None, "cache": summarize_rag_cache_snapshot(),
        },
        "react": {
            "turns": 0, "avg_rounds": None, "avg_tool_calls": None,
            "budget_hit_rate": None, "fuse_interruption_rate": None,
            "stop_reasons": {}, "stop_reason_buckets": {},
        },
        "turn_outcomes": {
            "turns": 0, "fuse_interruption_rate": None,
            "stop_reasons": {}, "stop_reason_buckets": {},
        },
        "tools": [],
        "tool_efficiency": {
            "total_calls": 0, "duplicate_calls": 0, "duplicate_call_rate": None,
            "self_healed_tool_errors": 0, "estimated_retry_waste_tokens": 0,
        },
        "subagents": {
            "calls": 0, "child_spans": 0, "avg_queue_wait_ms": None, "p95_queue_wait_ms": None,
            "reserve_trigger_count": 0, "reserve_trigger_rate": None, "avg_cache_hit_rate": None,
            "total_prompt_tokens": 0, "total_cached_tokens": 0, "by_stop_reason": {},
        },
        "context_self_heal": {
            "turns": 0, "context_shrink_count": 0, "context_shrink_rate": None,
            "obs_masking_turns": 0, "obs_masking_trigger_rate": None,
            "headroom_tool_prune_count": 0, "headroom_tool_prune_rate": None, "compactions": 0,
        },
        "degradation": {"degraded_no_llm_count": 0, "degraded_no_llm_rate": None},
        "self_heal_count": 0,
        "self_heal_by_kind": {},
        "compactions": 0,
        "hitl": {"total": 0, "approval_rate": None, "by_status": {}},
    }
    cutoff = window_start(days)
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
            out.update(aggregate_trajectory_spans(spans, pct_fn=pct_fn))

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
        record_fail(FailureCode.OPS_ENGINE)
    return out


async def _feedback_block(session: AsyncSession, days: int = 14) -> dict:
    """用户显式赞/踩、隐式负反馈比率与正向采纳汇总（Reward Signal）。"""
    window_start = _parent_attr("_window_start", _window_start)
    record_fail = _parent_attr("record_failure", record_failure)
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
        "denominators": {
            "completed_assistant_turns": 0,
            "interrupted_assistant_turns": 0,
            "exams_in_window": 0,
        },
        "implicit_rates_pct": {
            "regenerate_rate_pct": None,
            "early_stop_rate_pct": None,
            "quick_reask_rate_pct": None,
            "mock_abandon_rate_pct": None,
        },
        "positive_adoption": {
            "total": 0,
            "adoption_rate_pct": None,
            "by_event": {
                "chat.copy": 0,
                "chat.citation_click": 0,
                "chat.apply_suggestion": 0,
                "chat.export": 0,
            },
        },
        "implicit_by_variant": {},
    }
    cutoff = window_start(days)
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

            out.update(
                await compute_implicit_feedback_rates(
                    session, cutoff=cutoff, implicit_counts=out["implicit_negative"],
                )
            )
    except Exception:
        record_fail(FailureCode.RSI_FEEDBACK)
    return out
