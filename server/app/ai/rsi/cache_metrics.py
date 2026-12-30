"""Cohort KV-Cache, 4-Zone prefix break, and reasoning/thinking metrics for RSI attribution & Watchdog."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from app.models.metric import AgentMetric


def summarize_cache_and_reasoning(metrics: Sequence[AgentMetric]) -> dict[str, Any]:
    """Summarize effective KV-cache hit rate, cache churn, 4-zone break causes & thinking metrics."""
    prompt_sum = 0
    cached_sum = 0
    cache_create_sum = 0
    savings_sum = 0.0
    warm_calls = 0
    warm_cached_sum = 0
    expected_cacheable_sum = 0
    break_zones: Counter[str] = Counter()

    reasoning_calls = 0
    reasoning_tokens_sum = 0
    thinking_durations: list[int] = []
    tps_samples: list[float] = []

    for m in metrics:
        p_tok = int(m.prompt_tokens or 0)
        c_tok = int(m.cached_tokens or 0)
        cc_tok = int(m.cache_creation_tokens or 0)
        prompt_sum += max(0, p_tok)
        cached_sum += max(0, c_tok)
        cache_create_sum += max(0, cc_tok)
        savings_sum += float(m.cache_savings_cny or 0.0)

        exp_tok = m.expected_cacheable_tokens
        if m.ok and p_tok > 0 and isinstance(exp_tok, int) and exp_tok > 0:
            warm_calls += 1
            expected_cacheable_sum += exp_tok
            warm_cached_sum += min(max(0, c_tok), exp_tok)

        pbz = m.prefix_break_zone
        if isinstance(pbz, str) and pbz.strip():
            break_zones[pbz.strip()] += 1

        r_tok = m.reasoning_tokens
        if isinstance(r_tok, int) and r_tok > 0:
            reasoning_calls += 1
            reasoning_tokens_sum += r_tok

        fr_ms = m.first_reasoning_ms
        if (
            m.stream
            and isinstance(fr_ms, int)
            and isinstance(m.ttft_ms, int)
            and m.ttft_ms >= fr_ms >= 0
        ):
            thinking_durations.append(m.ttft_ms - fr_ms)

        if (
            m.stream
            and m.ok
            and isinstance(m.completion_tokens, int)
            and m.completion_tokens > 0
            and isinstance(m.duration_ms, int)
            and isinstance(m.ttft_ms, int)
        ):
            first_decode = min(m.ttft_ms, fr_ms) if isinstance(fr_ms, int) and fr_ms >= 0 else m.ttft_ms
            gen_ms = m.duration_ms - first_decode
            if gen_ms >= 50:
                tps_samples.append(m.completion_tokens / (gen_ms / 1000.0))

    raw_hit_rate = round(min(1.0, cached_sum / prompt_sum), 4) if prompt_sum > 0 else None
    effective_hit_rate = (
        round(min(1.0, warm_cached_sum / expected_cacheable_sum), 4)
        if expected_cacheable_sum > 0
        else None
    )
    cache_write_ratio = round(min(1.0, cache_create_sum / prompt_sum), 4) if prompt_sum > 0 else None

    return {
        "cached_tokens": cached_sum,
        "cache_creation_tokens": cache_create_sum,
        "expected_cacheable_tokens": expected_cacheable_sum,
        "warm_cache_calls": warm_calls,
        "raw_cache_hit_rate": raw_hit_rate,
        "effective_cache_hit_rate": effective_hit_rate,
        "cache_write_ratio": cache_write_ratio,
        "cache_savings_cny": round(savings_sum, 6),
        "prefix_break_zones": dict(break_zones),
        "reasoning_calls": reasoning_calls,
        "avg_reasoning_tokens": round(reasoning_tokens_sum / reasoning_calls, 1) if reasoning_calls else None,
        "avg_thinking_duration_ms": (
            int(round(sum(thinking_durations) / len(thinking_durations))) if thinking_durations else None
        ),
        "avg_output_tps": round(sum(tps_samples) / len(tps_samples), 2) if tps_samples else None,
    }


def compute_cache_and_reasoning_deltas(
    control: Mapping[str, Any],
    canary: Mapping[str, Any],
) -> dict[str, Any]:
    """Compute Control-vs-Canary percentage-point deltas for cache hit rate, churn, and reasoning tokens."""
    def _pp_delta(ctrl_val: Any, can_val: Any) -> float | None:
        if ctrl_val is None or can_val is None:
            return None
        return round((float(can_val) - float(ctrl_val)) * 100.0, 2)

    ctrl_rt = control.get("avg_reasoning_tokens")
    can_rt = canary.get("avg_reasoning_tokens")
    return {
        "effective_cache_hit_rate_pp": _pp_delta(
            control.get("effective_cache_hit_rate"),
            canary.get("effective_cache_hit_rate"),
        ),
        "raw_cache_hit_rate_pp": _pp_delta(
            control.get("raw_cache_hit_rate"),
            canary.get("raw_cache_hit_rate"),
        ),
        "cache_write_ratio_pp": _pp_delta(
            control.get("cache_write_ratio"),
            canary.get("cache_write_ratio"),
        ),
        "reasoning_tokens_ratio": (
            round(float(can_rt) / float(ctrl_rt), 3)
            if ctrl_rt and can_rt and float(ctrl_rt) > 0
            else None
        ),
    }


def evaluate_cache_guardrails(
    canary: Mapping[str, Any],
    deltas: Mapping[str, Any],
    *,
    control: Mapping[str, Any] | None = None,
    cfg: Mapping[str, Any],
    ws_diversity_blocked: bool,
) -> tuple[list[str], list[str]]:
    """Evaluate Watchdog KV-Cache regression, churn & Zone-1 stability guardrails."""
    reasons: list[str] = []
    warnings: list[str] = []

    min_warm = max(1, int(cfg.get("cache_min_samples", 20)))
    max_drop_pp = float(cfg.get("max_effective_cache_drop_pp", 20.0))
    warm_calls = int(canary.get("warm_cache_calls") or 0)
    ctrl_warm = int((control or {}).get("warm_cache_calls") or 0) if control is not None else min_warm
    eff_delta_pp = deltas.get("effective_cache_hit_rate_pp")

    if (
        warm_calls >= min_warm
        and ctrl_warm >= min_warm
        and eff_delta_pp is not None
        and float(eff_delta_pp) < -max_drop_pp
    ):
        if not ws_diversity_blocked:
            reasons.append(f"effective_cache_hit_drop:{eff_delta_pp}pp<-{max_drop_pp}pp")
        else:
            warnings.append(f"effective_cache_hit_drop_held_by_low_ws:{eff_delta_pp}pp")

    # Advisory Cache Churn alert: high cache creation with low effective read hit rate
    write_ratio = canary.get("cache_write_ratio")
    eff_hit = canary.get("effective_cache_hit_rate")
    max_write_pct = float(cfg.get("max_cache_write_ratio_pct", 50.0))
    break_zones = canary.get("prefix_break_zones") if isinstance(canary.get("prefix_break_zones"), Mapping) else {}
    non_cold_calls = sum(
        int(cnt or 0) for z, cnt in break_zones.items() if str(z) != "cold_start"
    )
    eff_eval_n = max(warm_calls, non_cold_calls)
    if (
        eff_eval_n >= min_warm
        and write_ratio is not None
        and float(write_ratio) * 100.0 > max_write_pct
        and (eff_hit is None or float(eff_hit) < 0.20)
    ):
        warnings.append(f"cache_churn_detected:write={round(float(write_ratio) * 100.0, 1)}%,eff_hit={eff_hit}")

    # Zone-1 prefix break spike (static system prompt / tool schema instability)
    z1_breaks = int(break_zones.get("z1_system_or_tools") or 0)
    if eff_eval_n >= min_warm and z1_breaks >= max(3, int(eff_eval_n * 0.25)):
        if z1_breaks * 2 >= eff_eval_n and not ws_diversity_blocked:
            reasons.append(f"z1_prefix_instability:{z1_breaks}/{eff_eval_n}")
        else:
            warnings.append(f"z1_prefix_instability:{z1_breaks}/{eff_eval_n}")

    return reasons, warnings


__all__ = [
    "compute_cache_and_reasoning_deltas",
    "evaluate_cache_guardrails",
    "summarize_cache_and_reasoning",
]
