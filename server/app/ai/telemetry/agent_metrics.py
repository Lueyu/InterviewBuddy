"""One definition of streaming latency and volume for owner reports and RSI."""

import math
from collections import Counter, defaultdict
from collections.abc import Sequence

from app.models.metric import AgentMetric


def percentile(values: list[int], ratio: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(ratio * len(ordered)) - 1))]


def stream_ttfts(rows: Sequence[AgentMetric]) -> list[int]:
    # Non-streaming rows store HTTP header timing in the same historical column.
    return [int(row.ttft_ms) for row in rows if row.stream and row.ttft_ms is not None]


def _cache_rate(rows):
    prompt = sum(r.prompt_tokens or 0 for r in rows)
    return round(sum(r.cached_tokens or 0 for r in rows) / prompt, 4) if prompt else None


def _by(rows, key, default, limit=None):
    groups = defaultdict(list)
    for row in rows:
        groups[getattr(row, key) or default].append(row)
    return sorted(groups.items(), key=lambda item: -len(item[1]))[:limit]


def _cost(rows):
    priced = [float(r.cost_cny) for r in rows if r.cost_basis == "configured_price" and r.cost_cny is not None]
    usage_only = sum(r.cost_basis == "token_only" for r in rows)
    unknown = len(rows) - len(priced) - usage_only
    # A known subtotal must never be reported as the price of the whole sample.
    basis = "unknown"
    if rows and len(priced) == len(rows):
        basis = "configured_price"
    elif rows and usage_only == len(rows):
        basis = "token_only"
    return round(sum(priced), 9), unknown, basis


def _volume(rows):
    count = len(rows)
    tokens = sum(r.total_tokens or 0 for r in rows)
    ttfts = stream_ttfts(rows)
    return {
        "calls": count,
        "errors": sum(not r.ok for r in rows),
        "avg_ms": sum(r.duration_ms or 0 for r in rows) // count,
        "p95_ttft_ms": percentile(ttfts, 0.95),
        "ttft_count": len(ttfts),
        "tokens": tokens,
        "avg_tokens": tokens // count,
        "cache_hit_rate": _cache_rate(rows),
    }


def _models(rows):
    for name, group in _by(rows, "model", "unknown", 10):
        price, unknown, basis = _cost(group)
        transports = Counter(r.transport or "server_env" for r in group)
        yield {
            "model": name,
            **_volume(group),
            "primary_transport": transports.most_common(1)[0][0],
            "cost_cny": price if basis == "configured_price" else None,
            "configured_cost_cny": price,
            "unknown_cost_calls": unknown,
        }


def _cohorts(rows, key, default, limit):
    for value, group in _by(rows, key, default, limit):
        durations = [r.duration_ms or 0 for r in group]
        ttfts = stream_ttfts(group)
        yield {
            key: value,
            "calls": len(group),
            "ok_rate": round(100 * sum(bool(r.ok) for r in group) / len(group), 1),
            "avg_ms": sum(durations) // len(group),
            "p95_ms": percentile(durations, 0.95),
            "ttft_p95_ms": percentile(ttfts, 0.95),
            "ttft_count": len(ttfts),
            "cache_hit_rate": _cache_rate(group),
            "configured_cost_cny": round(_cost(group)[0], 6),
        }


def summarize_agent(rows: Sequence[AgentMetric], *, truncated: bool = False) -> dict:
    total = len(rows)
    durations = [r.duration_ms or 0 for r in rows]
    ttfts = stream_ttfts(rows)
    price, unknown, basis = _cost(rows)
    saved = round(sum(float(r.cache_savings_cny or 0) for r in rows), 9)
    rate = _cache_rate(rows)
    prompt_sum = sum(r.prompt_tokens or 0 for r in rows)
    comp_sum = sum(r.completion_tokens or 0 for r in rows)
    cached_sum = sum(r.cached_tokens or 0 for r in rows)
    cache_create_sum = sum(r.cache_creation_tokens or 0 for r in rows)
    warm_rows = [
        r for r in rows
        if r.ok and (r.prompt_tokens or 0) > 0 and (r.expected_cacheable_tokens or 0) > 0
    ]
    exp_cache_sum = sum(int(r.expected_cacheable_tokens or 0) for r in warm_rows)
    warm_cached_sum = sum(
        min(max(0, int(r.cached_tokens or 0)), int(r.expected_cacheable_tokens or 0))
        for r in warm_rows
    )
    eff_hit = round(min(1.0, warm_cached_sum / exp_cache_sum), 4) if exp_cache_sum > 0 else None
    write_ratio = round(min(1.0, cache_create_sum / prompt_sum), 4) if prompt_sum > 0 else None
    break_zones = dict(
        Counter(
            r.prefix_break_zone.strip()
            for r in rows
            if isinstance(r.prefix_break_zone, str) and r.prefix_break_zone.strip()
        ).most_common(10)
    )
    reason_vals = [
        int(r.reasoning_tokens)
        for r in rows
        if isinstance(r.reasoning_tokens, int) and r.reasoning_tokens > 0
    ]
    fr_vals = [
        int(r.first_reasoning_ms)
        for r in rows
        if r.stream and isinstance(r.first_reasoning_ms, int) and r.first_reasoning_ms >= 0
    ]
    think_durs = [
        int(r.ttft_ms) - int(r.first_reasoning_ms)
        for r in rows
        if r.stream
        and isinstance(r.first_reasoning_ms, int)
        and isinstance(r.ttft_ms, int)
        and r.ttft_ms >= r.first_reasoning_ms >= 0
    ]
    tps_vals: list[float] = []
    for r in rows:
        if not (r.stream and r.ok and (r.completion_tokens or 0) > 0 and r.ttft_ms is not None):
            continue
        first_decode = (
            min(int(r.ttft_ms), int(r.first_reasoning_ms))
            if isinstance(r.first_reasoning_ms, int) and r.first_reasoning_ms >= 0
            else int(r.ttft_ms)
        )
        gen_ms = int(r.duration_ms or 0) - first_decode
        if gen_ms >= 50:
            tps_vals.append(int(r.completion_tokens) / (gen_ms / 1000.0))
    reason_sum = sum(reason_vals)
    return {
        "calls": total,
        "truncated": truncated,
        "ok_rate": round(100 * sum(bool(r.ok) for r in rows) / total, 1) if total else None,
        "errors": dict(Counter(r.error_kind for r in rows if r.error_kind).most_common(12)),
        "latency_ms": {
            "p50": percentile(durations, 0.5), "p95": percentile(durations, 0.95),
            "p99": percentile(durations, 0.99), "avg": sum(durations) // total if total else None,
        },
        "ttft_ms": {"p50": percentile(ttfts, 0.5), "p95": percentile(ttfts, 0.95), "count": len(ttfts)},
        "tokens": {
            "prompt": prompt_sum,
            "completion": comp_sum,
            "total": sum(r.total_tokens or 0 for r in rows),
        },
        "reasoning": {
            "calls": len(reason_vals),
            "total_tokens": reason_sum,
            "avg_tokens": round(reason_sum / len(reason_vals), 1) if reason_vals else None,
            "reasoning_ratio": round(min(1.0, reason_sum / comp_sum), 4) if comp_sum > 0 and reason_sum > 0 else None,
            "p95_first_reasoning_ms": percentile(fr_vals, 0.95),
            "avg_thinking_duration_ms": int(round(sum(think_durs) / len(think_durs))) if think_durs else None,
            "avg_output_tps": round(sum(tps_vals) / len(tps_vals), 2) if tps_vals else None,
        },
        "cache": {
            "cached_tokens": cached_sum,
            "cache_creation_tokens": cache_create_sum,
            "expected_cacheable_tokens": exp_cache_sum,
            "warm_calls": len(warm_rows),
            "hit_rate": rate,
            "effective_hit_rate": eff_hit,
            "write_ratio": write_ratio,
            "savings_cny": saved,
            "prefix_break_zones": break_zones,
        },
        "cache_hit_rate": rate, "cache_savings_cny": saved,
        "cost_estimate_cny": price if basis == "configured_price" else None,
        "configured_cost_cny": price, "unknown_cost_calls": unknown, "cost_basis": basis,
        "finish_reasons": [
            {"name": name, "count": n}
            for name, n in Counter(r.finish_reason for r in rows if r.finish_reason).most_common(8)
        ],
        "stream_share": round(100 * sum(bool(r.stream) for r in rows) / total, 1) if total else None,
        "by_model": list(_models(rows)),
        "by_transport": [
            {"transport": name, **_volume(group), "ok_rate": round(100 * sum(bool(r.ok) for r in group) / len(group), 1)}
            for name, group in _by(rows, "transport", "server_env")
        ],
        "by_prompt_version": list(_cohorts(rows, "prompt_bundle_version", "unversioned", 12)),
        "by_release_sha": list(_cohorts(rows, "release_sha", "unknown", 10)),
    }
