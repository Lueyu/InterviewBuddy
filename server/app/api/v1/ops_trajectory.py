"""Ops trajectory efficiency and user feedback reward aggregation blocks."""
from __future__ import annotations

from collections import Counter, defaultdict

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.agent_metrics import percentile
from app.api.v1.ops_metrics import _parent_attr, _window_start
from app.models import TelemetryEvent, Trace, TraceSpan, Workspace
from app.platform.runtime.failure_signals import FailureCode, record_failure


async def _trajectory_block(session: AsyncSession, days: int = 14) -> dict:
    """Agent 轨迹效率: 路由分层、RAG 召回质量、ReAct 终止归因、工具错误/截断、自愈重试、上下文压缩与 HITL 转化。"""
    window_start = _parent_attr("_window_start", _window_start)
    pct_fn = _parent_attr("percentile", percentile)
    record_fail = _parent_attr("record_failure", record_failure)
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
                "p95_ms": pct_fn(rag_durations, 0.95) if rag_durations else None,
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
        record_fail(FailureCode.OPS_ENGINE)
    return out


async def _feedback_block(session: AsyncSession, days: int = 14) -> dict:
    """用户显式赞/踩与隐式负反馈汇总（Reward Signal）。"""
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
    except Exception:
        record_fail(FailureCode.RSI_FEEDBACK)
    return out
