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
            "prompt": sum(r.prompt_tokens or 0 for r in rows),
            "completion": sum(r.completion_tokens or 0 for r in rows),
            "total": sum(r.total_tokens or 0 for r in rows),
        },
        "cache": {
            "cached_tokens": sum(r.cached_tokens or 0 for r in rows),
            "cache_creation_tokens": sum(r.cache_creation_tokens or 0 for r in rows),
            "hit_rate": rate, "savings_cny": saved,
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
