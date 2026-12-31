"""PostgreSQL native SQL aggregation for `_agent_block` (O(1) Python memory).

Why ``percentile_disc`` (discrete nearest-rank) instead of ``percentile_cont``:
``app.ai.telemetry.agent_metrics.percentile`` computes nearest-rank discrete
quantiles (``ordered[ceil(p * n) - 1]``), locked by ``server/tests/test_ops.py``
(e.g. ``[80, 90]`` -> p50=80, ``[300, 450, 1200]`` -> p95=1200). PostgreSQL's
ordered-set aggregate ``percentile_disc`` matches those exact semantics natively
without pulling thousands of ORM rows into Python memory.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import func, literal_column, select
from sqlalchemy.dialects.postgresql import ARRAY, DOUBLE_PRECISION
from sqlalchemy.dialects.postgresql import array as pg_array
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import cast

from app.ai.telemetry.agent_metrics import summarize_agent
from app.models import AgentMetric

_LATENCY_PROBS: tuple[float, ...] = (0.5, 0.95, 0.99)
_TTFT_PROBS: tuple[float, ...] = (0.5, 0.95)


def agent_where_clauses(
    days: int | None,
    model: str | None,
    *,
    window_start: Callable[[int], datetime],
) -> tuple[Any, ...]:
    """Shared filter predicates for ``_agent_query`` and SQL ``_agent_block``."""
    clauses: list[Any] = [
        AgentMetric.is_eval.is_(False),
        AgentMetric.provider.is_distinct_from("fixture") | AgentMetric.billing_call_id.is_not(None),
    ]
    if days is not None:
        clauses.append(AgentMetric.created_at >= window_start(days))
    if model:
        if model == "unknown":
            clauses.append(func.coalesce(func.nullif(AgentMetric.model, ""), "unknown") == model)
        else:
            clauses.append(AgentMetric.model == model)
    return tuple(clauses)


def _dur_expr():
    return func.coalesce(AgentMetric.duration_ms, 0)


def _ttft_filter():
    # Non-streaming rows store HTTP header timing in the same historical column.
    return AgentMetric.stream.is_(True) & AgentMetric.ttft_ms.is_not(None)


def _priced_filter():
    return (AgentMetric.cost_basis == "configured_price") & AgentMetric.cost_cny.is_not(None)


def _quantile_array(*ratios: float):
    return cast(pg_array(list(ratios)), ARRAY(DOUBLE_PRECISION))


def _unpack_quantiles(raw: Any, size: int) -> tuple[int | None, ...]:
    if raw is None:
        return (None,) * size
    items = list(raw)
    return tuple(int(items[i]) if i < len(items) and items[i] is not None else None for i in range(size))


def _opt_int(value: Any) -> int | None:
    return int(value) if value is not None else None


def _cache_rate(cached_tokens: int, prompt_tokens: int) -> float | None:
    return round(cached_tokens / prompt_tokens, 4) if prompt_tokens else None


def _finalize_cost(
    total: int,
    priced_count: int,
    priced_sum: float,
    token_only_count: int,
) -> tuple[float, int, str]:
    unknown = total - priced_count - token_only_count
    # A known subtotal must never be reported as the price of the whole sample.
    basis = "unknown"
    if total and priced_count == total:
        basis = "configured_price"
    elif total and token_only_count == total:
        basis = "token_only"
    return round(float(priced_sum or 0.0), 9), unknown, basis


def build_overview_query(filters: tuple[Any, ...]):
    dur = _dur_expr()
    ttft_f = _ttft_filter()
    priced_f = _priced_filter()
    warm_f = (
        AgentMetric.ok.is_(True)
        & AgentMetric.prompt_tokens.is_not(None)
        & (AgentMetric.prompt_tokens > 0)
        & AgentMetric.expected_cacheable_tokens.is_not(None)
        & (AgentMetric.expected_cacheable_tokens > 0)
    )
    reason_f = AgentMetric.reasoning_tokens.is_not(None) & (AgentMetric.reasoning_tokens > 0)
    fr_f = AgentMetric.stream.is_(True) & AgentMetric.first_reasoning_ms.is_not(None) & (AgentMetric.first_reasoning_ms >= 0)
    think_f = fr_f & AgentMetric.ttft_ms.is_not(None) & (AgentMetric.ttft_ms >= AgentMetric.first_reasoning_ms)
    first_decode_expr = func.least(
        AgentMetric.ttft_ms,
        func.coalesce(AgentMetric.first_reasoning_ms, AgentMetric.ttft_ms),
    )
    tps_f = (
        AgentMetric.stream.is_(True)
        & AgentMetric.ok.is_(True)
        & AgentMetric.completion_tokens.is_not(None)
        & (AgentMetric.completion_tokens > 0)
        & AgentMetric.ttft_ms.is_not(None)
        & ((dur - first_decode_expr) >= 50)
    )
    return select(
        func.count(AgentMetric.id).label("calls"),
        func.count(AgentMetric.id).filter(AgentMetric.ok.is_(True)).label("ok_count"),
        func.coalesce(func.sum(dur), 0).label("sum_duration_ms"),
        func.percentile_disc(_quantile_array(*_LATENCY_PROBS)).within_group(dur).label("latency_q"),
        func.percentile_disc(_quantile_array(*_TTFT_PROBS))
        .within_group(AgentMetric.ttft_ms)
        .filter(ttft_f)
        .label("ttft_q"),
        func.count(AgentMetric.ttft_ms).filter(ttft_f).label("ttft_count"),
        func.coalesce(func.sum(func.coalesce(AgentMetric.prompt_tokens, 0)), 0).label("prompt_tokens"),
        func.coalesce(func.sum(func.coalesce(AgentMetric.completion_tokens, 0)), 0).label("completion_tokens"),
        func.coalesce(func.sum(func.coalesce(AgentMetric.total_tokens, 0)), 0).label("total_tokens"),
        func.coalesce(func.sum(func.coalesce(AgentMetric.cached_tokens, 0)), 0).label("cached_tokens"),
        func.coalesce(func.sum(func.coalesce(AgentMetric.cache_creation_tokens, 0)), 0).label("cache_creation_tokens"),
        func.count(AgentMetric.id).filter(warm_f).label("warm_calls"),
        func.coalesce(func.sum(AgentMetric.expected_cacheable_tokens).filter(warm_f), 0).label("expected_cacheable_tokens"),
        func.coalesce(
            func.sum(func.least(func.greatest(func.coalesce(AgentMetric.cached_tokens, 0), 0), AgentMetric.expected_cacheable_tokens)).filter(warm_f),
            0,
        ).label("warm_cached_tokens"),
        func.count(AgentMetric.id).filter(reason_f).label("reasoning_calls"),
        func.coalesce(func.sum(AgentMetric.reasoning_tokens).filter(reason_f), 0).label("reasoning_tokens"),
        func.percentile_disc(0.95).within_group(AgentMetric.first_reasoning_ms).filter(fr_f).label("p95_first_reasoning_ms"),
        func.avg(AgentMetric.ttft_ms - AgentMetric.first_reasoning_ms).filter(think_f).label("avg_thinking_duration_ms"),
        func.avg(
            cast(AgentMetric.completion_tokens, DOUBLE_PRECISION)
            / (cast(dur - first_decode_expr, DOUBLE_PRECISION) / 1000.0)
        ).filter(tps_f).label("avg_output_tps"),
        func.coalesce(func.sum(func.coalesce(AgentMetric.cache_savings_cny, 0.0)), 0.0).label("cache_savings_cny"),
        func.count(AgentMetric.id).filter(priced_f).label("priced_count"),
        func.coalesce(func.sum(AgentMetric.cost_cny).filter(priced_f), 0.0).label("priced_sum"),
        func.count(AgentMetric.id).filter(AgentMetric.cost_basis.in_(("token_only", "replay_frozen"))).label("token_only_count"),
        func.count(AgentMetric.id).filter(AgentMetric.stream.is_(True)).label("stream_count"),
    ).where(*filters)


def build_prefix_break_zones_query(filters: tuple[Any, ...]):
    cnt = func.count(AgentMetric.id).label("cnt")
    return (
        select(AgentMetric.prefix_break_zone.label("zone"), cnt)
        .where(*filters, AgentMetric.prefix_break_zone.is_not(None), AgentMetric.prefix_break_zone != "")
        .group_by(AgentMetric.prefix_break_zone)
        .order_by(cnt.desc(), AgentMetric.prefix_break_zone.asc())
        .limit(10)
    )


def build_errors_query(filters: tuple[Any, ...]):
    cnt = func.count(AgentMetric.id).label("cnt")
    return (
        select(AgentMetric.error_kind.label("error_kind"), cnt)
        .where(*filters, AgentMetric.error_kind.is_not(None), AgentMetric.error_kind != "")
        .group_by(AgentMetric.error_kind)
        .order_by(cnt.desc(), AgentMetric.error_kind.asc())
        .limit(12)
    )


def build_finish_reasons_query(filters: tuple[Any, ...]):
    cnt = func.count(AgentMetric.id).label("cnt")
    return (
        select(AgentMetric.finish_reason.label("name"), cnt)
        .where(*filters, AgentMetric.finish_reason.is_not(None), AgentMetric.finish_reason != "")
        .group_by(AgentMetric.finish_reason)
        .order_by(cnt.desc(), AgentMetric.finish_reason.asc())
        .limit(8)
    )


def build_by_model_query(filters: tuple[Any, ...]):
    dur = _dur_expr()
    ttft_f = _ttft_filter()
    priced_f = _priced_filter()
    model_key = func.coalesce(func.nullif(AgentMetric.model, ""), "unknown").label("group_key")
    transport_expr = func.coalesce(func.nullif(AgentMetric.transport, ""), "server_env")
    calls = func.count(AgentMetric.id).label("calls")
    return (
        select(
            model_key,
            calls,
            func.count(AgentMetric.id).filter(func.coalesce(AgentMetric.ok, False).is_(False)).label("errors"),
            func.coalesce(func.sum(dur), 0).label("sum_duration_ms"),
            func.percentile_disc(0.95).within_group(AgentMetric.ttft_ms).filter(ttft_f).label("p95_ttft_ms"),
            func.count(AgentMetric.ttft_ms).filter(ttft_f).label("ttft_count"),
            func.coalesce(func.sum(func.coalesce(AgentMetric.total_tokens, 0)), 0).label("tokens"),
            func.coalesce(func.sum(func.coalesce(AgentMetric.prompt_tokens, 0)), 0).label("prompt_tokens"),
            func.coalesce(func.sum(func.coalesce(AgentMetric.cached_tokens, 0)), 0).label("cached_tokens"),
            func.mode().within_group(transport_expr).label("primary_transport"),
            func.count(AgentMetric.id).filter(priced_f).label("priced_count"),
            func.coalesce(func.sum(AgentMetric.cost_cny).filter(priced_f), 0.0).label("priced_sum"),
            func.count(AgentMetric.id).filter(AgentMetric.cost_basis.in_(("token_only", "replay_frozen"))).label("token_only_count"),
        )
        .where(*filters)
        .group_by(literal_column("group_key"))
        .order_by(calls.desc(), literal_column("group_key").asc())
        .limit(10)
    )


def build_by_transport_query(filters: tuple[Any, ...]):
    dur = _dur_expr()
    ttft_f = _ttft_filter()
    transport_key = func.coalesce(func.nullif(AgentMetric.transport, ""), "server_env").label("group_key")
    calls = func.count(AgentMetric.id).label("calls")
    return (
        select(
            transport_key,
            calls,
            func.count(AgentMetric.id).filter(AgentMetric.ok.is_(True)).label("ok_count"),
            func.count(AgentMetric.id).filter(func.coalesce(AgentMetric.ok, False).is_(False)).label("errors"),
            func.coalesce(func.sum(dur), 0).label("sum_duration_ms"),
            func.percentile_disc(0.95).within_group(AgentMetric.ttft_ms).filter(ttft_f).label("p95_ttft_ms"),
            func.count(AgentMetric.ttft_ms).filter(ttft_f).label("ttft_count"),
            func.coalesce(func.sum(func.coalesce(AgentMetric.total_tokens, 0)), 0).label("tokens"),
            func.coalesce(func.sum(func.coalesce(AgentMetric.prompt_tokens, 0)), 0).label("prompt_tokens"),
            func.coalesce(func.sum(func.coalesce(AgentMetric.cached_tokens, 0)), 0).label("cached_tokens"),
        )
        .where(*filters)
        .group_by(literal_column("group_key"))
        .order_by(calls.desc(), literal_column("group_key").asc())
    )


def build_cohort_query(filters: tuple[Any, ...], column: Any, default: str, limit: int):
    dur = _dur_expr()
    ttft_f = _ttft_filter()
    priced_f = _priced_filter()
    group_key = func.coalesce(func.nullif(column, ""), default).label("group_key")
    calls = func.count(AgentMetric.id).label("calls")
    return (
        select(
            group_key,
            calls,
            func.count(AgentMetric.id).filter(AgentMetric.ok.is_(True)).label("ok_count"),
            func.coalesce(func.sum(dur), 0).label("sum_duration_ms"),
            func.percentile_disc(0.95).within_group(dur).label("p95_ms"),
            func.percentile_disc(0.95).within_group(AgentMetric.ttft_ms).filter(ttft_f).label("ttft_p95_ms"),
            func.count(AgentMetric.ttft_ms).filter(ttft_f).label("ttft_count"),
            func.coalesce(func.sum(func.coalesce(AgentMetric.prompt_tokens, 0)), 0).label("prompt_tokens"),
            func.coalesce(func.sum(func.coalesce(AgentMetric.cached_tokens, 0)), 0).label("cached_tokens"),
            func.coalesce(func.sum(AgentMetric.cost_cny).filter(priced_f), 0.0).label("priced_sum"),
        )
        .where(*filters)
        .group_by(literal_column("group_key"))
        .order_by(calls.desc(), literal_column("group_key").asc())
        .limit(limit)
    )


def _format_by_model(rows: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        calls = int(row.calls)
        tokens = int(row.tokens or 0)
        price, unknown, basis = _finalize_cost(
            calls,
            int(row.priced_count or 0),
            float(row.priced_sum or 0.0),
            int(row.token_only_count or 0),
        )
        out.append(
            {
                "model": str(row.group_key),
                "calls": calls,
                "errors": int(row.errors or 0),
                "avg_ms": int(row.sum_duration_ms or 0) // calls,
                "p95_ttft_ms": _opt_int(row.p95_ttft_ms),
                "ttft_count": int(row.ttft_count or 0),
                "tokens": tokens,
                "avg_tokens": tokens // calls,
                "cache_hit_rate": _cache_rate(int(row.cached_tokens or 0), int(row.prompt_tokens or 0)),
                "primary_transport": str(row.primary_transport or "server_env"),
                "cost_cny": price if basis == "configured_price" else None,
                "configured_cost_cny": price,
                "unknown_cost_calls": unknown,
            }
        )
    return out


def _format_by_transport(rows: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        calls = int(row.calls)
        tokens = int(row.tokens or 0)
        out.append(
            {
                "transport": str(row.group_key),
                "calls": calls,
                "errors": int(row.errors or 0),
                "avg_ms": int(row.sum_duration_ms or 0) // calls,
                "p95_ttft_ms": _opt_int(row.p95_ttft_ms),
                "ttft_count": int(row.ttft_count or 0),
                "tokens": tokens,
                "avg_tokens": tokens // calls,
                "cache_hit_rate": _cache_rate(int(row.cached_tokens or 0), int(row.prompt_tokens or 0)),
                "ok_rate": round(100 * int(row.ok_count or 0) / calls, 1),
            }
        )
    return out


def _format_cohorts(rows: list[Any], key: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        calls = int(row.calls)
        out.append(
            {
                key: str(row.group_key),
                "calls": calls,
                "ok_rate": round(100 * int(row.ok_count or 0) / calls, 1),
                "avg_ms": int(row.sum_duration_ms or 0) // calls,
                "p95_ms": _opt_int(row.p95_ms),
                "ttft_p95_ms": _opt_int(row.ttft_p95_ms),
                "ttft_count": int(row.ttft_count or 0),
                "cache_hit_rate": _cache_rate(int(row.cached_tokens or 0), int(row.prompt_tokens or 0)),
                "configured_cost_cny": round(float(row.priced_sum or 0.0), 6),
            }
        )
    return out


async def aggregate_agent_metrics_sql(
    session: AsyncSession,
    *,
    days: int = 14,
    model: str | None = None,
    window_start: Callable[[int], datetime],
    empty_factory: Callable[..., dict[str, Any]] = summarize_agent,
) -> dict[str, Any]:
    """Run PostgreSQL native aggregate SQL matching ``summarize_agent`` schema 1:1."""
    filters = agent_where_clauses(days, model, window_start=window_start)
    overview = (await session.execute(build_overview_query(filters))).one()
    total = int(overview.calls or 0)
    if total == 0:
        return empty_factory([], truncated=False)

    error_rows = (await session.execute(build_errors_query(filters))).all()
    finish_rows = (await session.execute(build_finish_reasons_query(filters))).all()
    break_zone_rows = (await session.execute(build_prefix_break_zones_query(filters))).all()
    model_rows = (await session.execute(build_by_model_query(filters))).all()
    transport_rows = (await session.execute(build_by_transport_query(filters))).all()
    prompt_rows = (
        await session.execute(build_cohort_query(filters, AgentMetric.prompt_bundle_version, "unversioned", 12))
    ).all()
    release_rows = (
        await session.execute(build_cohort_query(filters, AgentMetric.release_sha, "unknown", 10))
    ).all()

    lat_p50, lat_p95, lat_p99 = _unpack_quantiles(overview.latency_q, 3)
    ttft_p50, ttft_p95 = _unpack_quantiles(overview.ttft_q, 2)
    prompt_tokens = int(overview.prompt_tokens or 0)
    comp_tokens = int(overview.completion_tokens or 0)
    cached_tokens = int(overview.cached_tokens or 0)
    cache_create_tokens = int(overview.cache_creation_tokens or 0)
    exp_cache_tokens = int(overview.expected_cacheable_tokens or 0)
    warm_cached_tokens = int(overview.warm_cached_tokens or 0)
    warm_calls = int(overview.warm_calls or 0)
    rate = _cache_rate(cached_tokens, prompt_tokens)
    eff_hit = round(min(1.0, warm_cached_tokens / exp_cache_tokens), 4) if exp_cache_tokens > 0 else None
    write_ratio = round(min(1.0, cache_create_tokens / prompt_tokens), 4) if prompt_tokens > 0 else None
    reason_calls = int(overview.reasoning_calls or 0)
    reason_tokens = int(overview.reasoning_tokens or 0)
    saved = round(float(overview.cache_savings_cny or 0.0), 9)
    price, unknown, basis = _finalize_cost(
        total,
        int(overview.priced_count or 0),
        float(overview.priced_sum or 0.0),
        int(overview.token_only_count or 0),
    )

    return {
        "calls": total,
        "truncated": False,
        "ok_rate": round(100 * int(overview.ok_count or 0) / total, 1),
        "errors": {str(kind): int(cnt) for kind, cnt in error_rows},
        "latency_ms": {
            "p50": lat_p50,
            "p95": lat_p95,
            "p99": lat_p99,
            "avg": int(overview.sum_duration_ms or 0) // total,
        },
        "ttft_ms": {
            "p50": ttft_p50,
            "p95": ttft_p95,
            "count": int(overview.ttft_count or 0),
        },
        "tokens": {
            "prompt": prompt_tokens,
            "completion": comp_tokens,
            "total": int(overview.total_tokens or 0),
        },
        "reasoning": {
            "calls": reason_calls,
            "total_tokens": reason_tokens,
            "avg_tokens": round(reason_tokens / reason_calls, 1) if reason_calls else None,
            "reasoning_ratio": round(min(1.0, reason_tokens / comp_tokens), 4) if comp_tokens > 0 and reason_tokens > 0 else None,
            "p95_first_reasoning_ms": _opt_int(overview.p95_first_reasoning_ms),
            "avg_thinking_duration_ms": (
                int(round(float(overview.avg_thinking_duration_ms)))
                if overview.avg_thinking_duration_ms is not None
                else None
            ),
            "avg_output_tps": (
                round(float(overview.avg_output_tps), 2)
                if overview.avg_output_tps is not None
                else None
            ),
        },
        "cache": {
            "cached_tokens": cached_tokens,
            "cache_creation_tokens": cache_create_tokens,
            "expected_cacheable_tokens": exp_cache_tokens,
            "warm_calls": warm_calls,
            "hit_rate": rate,
            "effective_hit_rate": eff_hit,
            "write_ratio": write_ratio,
            "savings_cny": saved,
            "prefix_break_zones": {str(z): int(cnt) for z, cnt in break_zone_rows},
        },
        "cache_hit_rate": rate,
        "cache_savings_cny": saved,
        "cost_estimate_cny": price if basis == "configured_price" else None,
        "configured_cost_cny": price,
        "unknown_cost_calls": unknown,
        "cost_basis": basis,
        "finish_reasons": [{"name": str(name), "count": int(cnt)} for name, cnt in finish_rows],
        "stream_share": round(100 * int(overview.stream_count or 0) / total, 1),
        "by_model": _format_by_model(model_rows),
        "by_transport": _format_by_transport(transport_rows),
        "by_prompt_version": _format_cohorts(prompt_rows, "prompt_bundle_version"),
        "by_release_sha": _format_cohorts(release_rows, "release_sha"),
    }
