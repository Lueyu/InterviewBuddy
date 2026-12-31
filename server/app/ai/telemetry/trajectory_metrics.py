"""Pure-Python trajectory, TurnFuse taxonomy, tool efficiency, subagent & RAG cache aggregators."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from app.ai.rag.context_cache import get_rag_cache_stats
from app.ai.rsi.tool_error_taxonomy import classify_tool_error_code
from app.ai.telemetry.agent_metrics import percentile

FUSE_BUDGET_BUCKETS: frozenset[str] = frozenset({
    "fuse_wall_timeout",
    "fuse_idle_timeout",
    "fuse_token_or_budget_limit",
    "zero_progress_loop",
})

_STOP_REASON_BUCKET_MAP: dict[str, str] = {
    "completed": "completed",
    "hitl_paused": "completed",
    "cancelled": "user_cancelled",
    "cancelled_by_lease": "user_cancelled",
    "user_cancelled": "user_cancelled",
    "wall_time_exhausted": "fuse_wall_timeout",
    "timeout": "fuse_wall_timeout",
    "stream_idle_timeout": "fuse_idle_timeout",
    "token_budget_exhausted": "fuse_token_or_budget_limit",
    "tool_budget_exhausted": "fuse_token_or_budget_limit",
    "max_rounds_reached": "fuse_token_or_budget_limit",
    "budget_exhausted": "fuse_token_or_budget_limit",
    "tool_repeat_cap_reached": "zero_progress_loop",
    "plan_only_loop_detected": "zero_progress_loop",
    "duplicate_or_rejected_round": "zero_progress_loop",
    "visual_schema_retry_exhausted": "zero_progress_loop",
    "zero_progress": "zero_progress_loop",
    "stream_salvaged": "output_truncated",
}

_NON_ERROR_FALSE_OK_STATUSES = frozenset({"pending_approval", "queued", "deferred", "degraded_no_llm"})


def classify_stop_reason_bucket(stop_reason: str | None) -> str:
    """Classify any ReAct or Turn stop_reason into a normalized TurnFuse observability bucket."""
    norm = str(stop_reason or "").strip().lower()
    if not norm:
        return "other"
    return _STOP_REASON_BUCKET_MAP.get(norm, "other")


def is_fuse_interruption(stop_reason: str | None) -> bool:
    return classify_stop_reason_bucket(stop_reason) in FUSE_BUDGET_BUCKETS


def _pct_rate(num: int, den: int) -> float | None:
    if den <= 0:
        return None
    return round(100.0 * num / den, 1)


def _is_tool_span_error(status: str | None, det: Mapping[str, Any]) -> bool:
    t_st = str(det.get("tool_status") or "").strip().lower()
    return (
        status == "ERROR"
        or t_st in ("error", "failed", "evaluation_failed", "unknown")
        or (det.get("ok") is False and t_st not in _NON_ERROR_FALSE_OK_STATUSES)
    )


def summarize_rag_cache_snapshot() -> dict[str, Any]:
    """Return bounded in-process L1 query-embedding and L2 retrieval cache metrics with hit rates."""
    raw = get_rag_cache_stats()
    out: dict[str, Any] = {}
    for tier in ("l1_query_embed", "l2_retrieval"):
        st = raw.get(tier) if isinstance(raw, Mapping) else {}
        hits = max(0, int((st or {}).get("hits") or 0))
        misses = max(0, int((st or {}).get("misses") or 0))
        size = max(0, int((st or {}).get("size") or 0))
        maxsize = max(0, int((st or {}).get("maxsize") or 0))
        total = hits + misses
        out[tier] = {
            "size": size,
            "maxsize": maxsize,
            "hits": hits,
            "misses": misses,
            "hit_rate_pct": round(100.0 * hits / total, 1) if total > 0 else None,
        }
    return out


def _estimate_retry_waste_tokens(spans: Sequence[Any]) -> int:
    """Sum non-cached recovery-round tokens immediately following actionable tool errors per trace."""
    by_trace: dict[int, list[Any]] = defaultdict(list)
    for sp in spans:
        tid = getattr(sp, "trace_id", None)
        if tid is not None:
            by_trace[int(tid)].append(sp)

    waste_tokens = 0
    for trace_spans in by_trace.values():
        trace_spans.sort(key=lambda s: int(getattr(s, "id", 0) or 0))
        pending_tool_error = False
        for sp in trace_spans:
            det = sp.detail if isinstance(getattr(sp, "detail", None), Mapping) else {}
            kind = str(getattr(sp, "span_kind", "") or "")
            name = str(getattr(sp, "name", "") or "")
            if (kind == "TOOL" or name.startswith("tool.")) and not name.startswith("subagent."):
                if _is_tool_span_error(getattr(sp, "status", None), det):
                    if classify_tool_error_code(det.get("error_code")) != "expected_guard":
                        pending_tool_error = True
            elif kind == "LLM" and not name.startswith("subagent.") and pending_tool_error:
                p_tok = int(det.get("prompt_tokens") or 0)
                c_tok = int(det.get("completion_tokens") or 0)
                cached = int(det.get("cached_tokens") or 0)
                tot = int(det.get("total_tokens") or 0)
                if p_tok > 0 or c_tok > 0:
                    waste_tokens += max(0, p_tok - cached) + max(0, c_tok)
                elif tot > 0:
                    waste_tokens += tot
                pending_tool_error = False
    return waste_tokens


def aggregate_trajectory_spans(
    spans: Sequence[Any],
    *,
    pct_fn: Callable[[list[int], float], int | None] = percentile,
) -> dict[str, Any]:
    """Aggregate TraceSpan records into router, RAG, ReAct/TurnFuse, tools, subagents & self-heal stats."""
    router_tiers: Counter[str] = Counter()
    rag_durations: list[int] = []
    rag_empty = 0
    rag_abstained = 0
    rag_rewrites = 0
    rag_diag_seen = 0
    rag_latest_lineage: dict | None = None

    react_stops: Counter[str] = Counter()
    stop_buckets: Counter[str] = Counter()
    turn_stops: Counter[str] = Counter()
    turn_stop_buckets: Counter[str] = Counter()
    react_rounds: list[int] = []
    react_tool_counts: list[int] = []

    turn_trace_ids: set[int] = set()
    degraded_trace_ids: set[int] = set()
    shrink_turns = 0
    obs_masking_turns = 0
    headroom_prune_turns = 0

    tool_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "errors": 0, "truncated": 0, "duplicate_skipped": 0, "durs": []}
    )
    total_tool_calls = 0
    duplicate_tool_calls = 0
    self_healed_tool_errors = 0

    sub_calls = 0
    sub_waits: list[int] = []
    sub_reserve_triggers = 0
    sub_prompt_tokens = 0
    sub_cached_tokens = 0
    sub_stops: Counter[str] = Counter()
    sub_child_spans = 0

    self_heal_kinds: Counter[str] = Counter()
    compactions = 0

    for sp in spans:
        det = sp.detail if isinstance(getattr(sp, "detail", None), Mapping) else {}
        sp_name = str(getattr(sp, "name", "") or "")
        sp_kind = str(getattr(sp, "span_kind", "") or "")
        sp_status = getattr(sp, "status", None)
        sp_tid = getattr(sp, "trace_id", None)

        if sp_name == "router.hybrid" or sp_kind == "ROUTER":
            router_tiers[str(det.get("tier") or "unknown")] += 1
        elif sp_name == "rag.parallel_gather":
            rag_durations.append(int(getattr(sp, "duration_ms", 0) or 0))
            if int(det.get("source_count") or 0) <= 0:
                rag_empty += 1
            rdiag = det.get("rag_diagnostics")
            if isinstance(rdiag, Mapping):
                rag_diag_seen += 1
                if rdiag.get("abstained"):
                    rag_abstained += 1
                if rdiag.get("rewrite_triggered"):
                    rag_rewrites += 1
                if isinstance(rdiag.get("rag_lineage"), dict):
                    rag_latest_lineage = rdiag["rag_lineage"]
        elif sp_name == "turn.study_chat":
            if sp_tid is not None:
                turn_trace_ids.add(int(sp_tid))
            if str(det.get("generation_mode") or "").strip().lower() == "degraded_no_llm" and sp_tid is not None:
                degraded_trace_ids.add(int(sp_tid))
            if det.get("context_shrink_triggered"):
                shrink_turns += 1
            if int(det.get("obs_masking_count") or 0) > 0:
                obs_masking_turns += 1
            if det.get("headroom_tool_pruned"):
                headroom_prune_turns += 1
            sr = det.get("react_stop_reason")
            if sr:
                sr_str = str(sr)
                react_stops[sr_str] += 1
                stop_buckets[classify_stop_reason_bucket(sr_str)] += 1
            eff_turn_sr = sr or det.get("turn_stop_reason")
            if eff_turn_sr:
                tsr_str = str(eff_turn_sr)
                turn_stops[tsr_str] += 1
                turn_stop_buckets[classify_stop_reason_bucket(tsr_str)] += 1
            if det.get("react_rounds_used") is not None:
                react_rounds.append(int(det["react_rounds_used"]))
            if det.get("react_tool_calls") is not None:
                react_tool_counts.append(int(det["react_tool_calls"]))
        elif sp_kind in ("SUBAGENT_LLM", "SUBAGENT_TOOL") or sp_name.startswith("subagent."):
            sub_child_spans += 1
        elif sp_kind == "TOOL" or sp_name.startswith("tool."):
            tname = str(det.get("tool_name") or sp_name.removeprefix("tool.") or "unknown")
            tb = tool_stats[tname]
            tb["calls"] += 1
            total_tool_calls += 1
            t_status = str(det.get("tool_status") or "").strip().lower()
            if t_status == "degraded_no_llm" and sp_tid is not None:
                degraded_trace_ids.add(int(sp_tid))
            if t_status == "duplicate_skipped":
                tb["duplicate_skipped"] += 1
                duplicate_tool_calls += 1
            if _is_tool_span_error(sp_status, det):
                tb["errors"] += 1
                if det.get("tool_self_healed") is True:
                    self_healed_tool_errors += 1
            if det.get("truncated"):
                tb["truncated"] += 1
            tb["durs"].append(max(0, int(getattr(sp, "duration_ms", 0) or 0)))

            sub_det = det.get("subagent")
            if isinstance(sub_det, Mapping):
                sub_calls += 1
                sub_waits.append(max(0, int(round(float(sub_det.get("queue_wait_ms") or 0)))))
                if sub_det.get("reserve_triggered"):
                    sub_reserve_triggers += 1
                sub_prompt_tokens += max(0, int(sub_det.get("prompt_tokens") or 0))
                sub_cached_tokens += max(0, int(sub_det.get("cached_tokens") or 0))
                sub_stops[str(sub_det.get("stop_reason") or "completed")] += 1
        elif sp_name == "context.rolling_summary":
            compactions += 1

        if sp_status == "HEALED" or det.get("self_healed"):
            self_heal_kinds[str(det.get("retry_kind") or "healed")] += 1

    total_routed = sum(router_tiers.values())
    rag_calls = len(rag_durations)
    react_turns = sum(react_stops.values())
    react_cancelled = int(stop_buckets.get("user_cancelled") or 0)
    react_eff_turns = max(0, react_turns - react_cancelled)
    fuse_hits = sum(cnt for bkt, cnt in stop_buckets.items() if bkt in FUSE_BUDGET_BUCKETS)
    all_stop_turns = sum(turn_stops.values())
    all_turn_cancelled = int(turn_stop_buckets.get("user_cancelled") or 0)
    all_turn_eff = max(0, all_stop_turns - all_turn_cancelled)
    all_turn_fuse_hits = sum(cnt for bkt, cnt in turn_stop_buckets.items() if bkt in FUSE_BUDGET_BUCKETS)
    turn_count = len(turn_trace_ids)
    degraded_den = len(turn_trace_ids | degraded_trace_ids)
    degraded_count = len(degraded_trace_ids)
    retry_waste_tokens = _estimate_retry_waste_tokens(spans)

    tools_list = [
        {
            "tool": name,
            "calls": tb["calls"],
            "errors": tb["errors"],
            "error_rate": round(100.0 * tb["errors"] / tb["calls"], 1) if tb["calls"] else 0.0,
            "truncated_rate": round(100.0 * tb["truncated"] / tb["calls"], 1) if tb["calls"] else 0.0,
            "duplicate_skipped": tb["duplicate_skipped"],
            "duplicate_rate": round(100.0 * tb["duplicate_skipped"] / tb["calls"], 1) if tb["calls"] else 0.0,
            "avg_ms": int(sum(tb["durs"]) / tb["calls"]) if tb["calls"] else 0,
            "p95_ms": pct_fn(tb["durs"], 0.95) if tb["durs"] else 0,
        }
        for name, tb in sorted(tool_stats.items(), key=lambda kv: -kv[1]["calls"])[:12]
    ]

    return {
        "router_tiers": dict(router_tiers),
        "clarification_rate": _pct_rate(router_tiers.get("clarification_gate", 0), total_routed),
        "rag": {
            "calls": rag_calls,
            "empty_rate": _pct_rate(rag_empty, rag_calls),
            "abstention_rate": _pct_rate(rag_abstained, rag_diag_seen),
            "rewrite_rate": _pct_rate(rag_rewrites, rag_diag_seen),
            "avg_ms": int(sum(rag_durations) / rag_calls) if rag_calls else None,
            "p95_ms": pct_fn(rag_durations, 0.95) if rag_durations else None,
            "latest_lineage": rag_latest_lineage,
            "cache": summarize_rag_cache_snapshot(),
        },
        "react": {
            "turns": react_turns,
            "effective_turns": react_eff_turns,
            "avg_rounds": round(sum(react_rounds) / len(react_rounds), 2) if react_rounds else None,
            "avg_tool_calls": round(sum(react_tool_counts) / len(react_tool_counts), 2) if react_tool_counts else None,
            "budget_hit_rate": _pct_rate(fuse_hits, react_turns),
            "fuse_interruption_rate": _pct_rate(fuse_hits, react_turns),
            "stop_reasons": dict(react_stops),
            "stop_reason_buckets": dict(stop_buckets),
        },
        "turn_outcomes": {
            "turns": all_stop_turns,
            "effective_turns": all_turn_eff,
            "fuse_interruption_rate": _pct_rate(all_turn_fuse_hits, all_stop_turns),
            "stop_reasons": dict(turn_stops),
            "stop_reason_buckets": dict(turn_stop_buckets),
        },
        "tools": tools_list,
        "tool_efficiency": {
            "total_calls": total_tool_calls,
            "duplicate_calls": duplicate_tool_calls,
            "duplicate_call_rate": _pct_rate(duplicate_tool_calls, total_tool_calls),
            "self_healed_tool_errors": self_healed_tool_errors,
            "estimated_retry_waste_tokens": retry_waste_tokens,
        },
        "subagents": {
            "calls": sub_calls,
            "child_spans": sub_child_spans,
            "avg_queue_wait_ms": int(round(sum(sub_waits) / len(sub_waits))) if sub_waits else None,
            "p95_queue_wait_ms": pct_fn(sub_waits, 0.95) if sub_waits else None,
            "reserve_trigger_count": sub_reserve_triggers,
            "reserve_trigger_rate": _pct_rate(sub_reserve_triggers, sub_calls),
            "avg_cache_hit_rate": (
                round(min(1.0, sub_cached_tokens / sub_prompt_tokens), 4) if sub_prompt_tokens > 0 else None
            ),
            "total_prompt_tokens": sub_prompt_tokens,
            "total_cached_tokens": sub_cached_tokens,
            "by_stop_reason": dict(sub_stops),
        },
        "context_self_heal": {
            "turns": turn_count,
            "context_shrink_count": shrink_turns,
            "context_shrink_rate": _pct_rate(shrink_turns, turn_count),
            "obs_masking_turns": obs_masking_turns,
            "obs_masking_trigger_rate": _pct_rate(obs_masking_turns, turn_count),
            "headroom_tool_prune_count": headroom_prune_turns,
            "headroom_tool_prune_rate": _pct_rate(headroom_prune_turns, turn_count),
            "compactions": compactions,
        },
        "degradation": {
            "degraded_no_llm_count": degraded_count,
            "degraded_no_llm_rate": _pct_rate(degraded_count, degraded_den),
        },
        "self_heal_count": sum(self_heal_kinds.values()),
        "self_heal_by_kind": dict(self_heal_kinds),
        "compactions": compactions,
    }


__all__ = [
    "FUSE_BUDGET_BUCKETS",
    "aggregate_trajectory_spans",
    "classify_stop_reason_bucket",
    "is_fuse_interruption",
    "summarize_rag_cache_snapshot",
]
