"""Layer 4: Progressive Canary/Soak Rollout lifecycle & Watchdog health evaluator (M5 parity)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from scripts.rsi.client import _http_json, parse_iso_dt, safe_float, safe_int

ACTIVE_ROLLOUT_STATUSES = frozenset({"DEV_ONLY", "CANARY_10", "CANARY_30", "FULL_100", "SOAK"})
_NEXT_CANARY_STAGE: dict[str, str] = {
    "DEV_ONLY": "CANARY_10",
    "CANARY_10": "CANARY_30",
    "CANARY_30": "FULL_100",
    "FULL_100": "COMPLETED",
    "SOAK": "COMPLETED",
}

DEFAULT_ROLLOUT_GUARDRAILS: dict[str, Any] = {
    "quality_min_samples": 10,
    "ttft_min_samples": 30,
    "min_p95_ttft_abs_ms": 1500.0,
    "stratified_bucket_min_samples": 10,
    "min_distinct_workspaces": 3,
    "min_distinct_sessions_single_ws": 5,
    "max_error_rate_delta_pp": 8.0,
    "max_p95_ttft_ratio": 1.40,
    "max_judge_drop": 0.60,
    "min_judge_abs": 2.80,
    "max_tokens_ratio": 1.45,
    "max_cost_ratio": 1.35,
    "tool_error_min_samples": 15,
    "max_tool_error_rate_delta_pp": 12.0,
    "max_tool_error_rate_abs_pct": 35.0,
    "cache_min_samples": 20,
    "max_effective_cache_drop_pp": 20.0,
    "max_cache_write_ratio_pct": 50.0,
    "full_100_max_abs_error_rate_pct": 5.0,
}


def list_experiments(*, base_url: str, token: str | None, workspace: str | None = None) -> dict[str, Any]:
    return _http_json("GET", f"{base_url}/api/v1/ops/rsi/experiments", token=token, workspace=workspace)


def create_experiment(
    payload: Mapping[str, Any],
    *,
    base_url: str,
    token: str | None,
    workspace: str | None = None,
) -> dict[str, Any]:
    return _http_json("POST", f"{base_url}/api/v1/ops/rsi/experiments", token=token, workspace=workspace, body=payload)


def transition_experiment(
    exp_id: int,
    target_status: str,
    *,
    reason: str | None = None,
    confirm: bool = False,
    base_url: str,
    token: str | None,
    workspace: str | None = None,
) -> dict[str, Any]:
    if not confirm:
        raise SystemExit("Refusing experiment transition without --confirm flag.")
    body: dict[str, Any] = {"target_status": target_status}
    if reason:
        body["reason"] = reason
    return _http_json(
        "POST",
        f"{base_url}/api/v1/ops/rsi/experiments/{int(exp_id)}/transition",
        token=token,
        workspace=workspace,
        body=body,
    )


def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    out = safe_float(val, float("nan"))
    return None if out != out else out


def evaluate_experiment_rollout(
    exp: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate one active experiment with full M5 Watchdog statistical parity."""
    cur = now or datetime.now(timezone.utc)
    status = str(exp.get("status") or "DRAFT").upper()
    tier = str(exp.get("tier") or "tier1_config")
    cfg = {**DEFAULT_ROLLOUT_GUARDRAILS, **(exp.get("guardrails") if isinstance(exp.get("guardrails"), Mapping) else {})}
    comp = exp.get("comparison") if isinstance(exp.get("comparison"), Mapping) else {}
    control = comp.get("control") if isinstance(comp.get("control"), Mapping) else {}
    canary = comp.get("canary") if isinstance(comp.get("canary"), Mapping) else {}
    deltas = comp.get("deltas") if isinstance(comp.get("deltas"), Mapping) else {}
    stratified_ttft = comp.get("stratified_ttft") if isinstance(comp.get("stratified_ttft"), Mapping) else {}

    reasons: list[str] = []
    warnings: list[str] = []

    # 1. Causality workspace-diversity guard for Tier 1 non-fatal cohort rollbacks
    min_ws = safe_int(cfg.get("min_distinct_workspaces"), 3)
    min_sess = safe_int(cfg.get("min_distinct_sessions_single_ws"), 5)
    can_ws_raw = canary.get("distinct_workspaces")
    can_ws = safe_int(can_ws_raw, -1) if can_ws_raw is not None else None
    can_sess = safe_int(canary.get("distinct_sessions"), 0)
    ws_diversity_blocked = bool(
        tier == "tier1_config"
        and min_ws > 1
        and can_ws is not None
        and 0 < can_ws < min_ws
        and not (can_ws == 1 and can_sess >= min_sess)
    )
    if ws_diversity_blocked:
        warnings.append(f"low_workspace_diversity:{can_ws}<{min_ws}")

    # 2. Error rate, token ratio & cost ratio checks
    min_n = max(1, safe_int(cfg.get("quality_min_samples"), 10))
    can_calls = safe_int(canary.get("calls"), 0)
    ctrl_calls = safe_int(control.get("calls"), 0)

    if can_calls >= min_n:
        err_delta = _opt_float(deltas.get("error_rate_pp"))
        max_err_pp = safe_float(cfg.get("max_error_rate_delta_pp"), 8.0)
        if err_delta is not None and err_delta > max_err_pp:
            if (not ws_diversity_blocked) or err_delta >= 25.0:
                reasons.append(f"error_rate_delta:+{err_delta}pp>+{max_err_pp}pp")
            else:
                warnings.append(f"error_rate_delta_held_by_low_ws:+{err_delta}pp")

        tokens_ratio = _opt_float(deltas.get("avg_tokens_ratio"))
        max_tok_ratio = safe_float(cfg.get("max_tokens_ratio"), 1.45)
        if tokens_ratio is not None and tokens_ratio > max_tok_ratio:
            if not ws_diversity_blocked:
                reasons.append(f"avg_tokens_ratio:{tokens_ratio}x>{max_tok_ratio}x")
            else:
                warnings.append(f"avg_tokens_ratio_held_by_low_ws:{tokens_ratio}x")

        cost_ratio = _opt_float(deltas.get("avg_cost_ratio"))
        max_cost = safe_float(cfg.get("max_cost_ratio"), 1.35)
        if cost_ratio is not None and cost_ratio > max_cost:
            if not ws_diversity_blocked:
                reasons.append(f"avg_cost_ratio:{cost_ratio}x>{max_cost}x")
            else:
                warnings.append(f"avg_cost_ratio_held_by_low_ws:{cost_ratio}x")

    # 3. TTFT Triple-Gate + Stratified Simpson's Paradox Guard
    ttft_min = max(1, safe_int(cfg.get("ttft_min_samples"), 30))
    ttft_abs_floor = safe_float(cfg.get("min_p95_ttft_abs_ms"), 1500.0)
    max_ttft_ratio = safe_float(cfg.get("max_p95_ttft_ratio"), 1.40)
    can_ttft_n = safe_int(canary.get("ttft_count"), can_calls) if canary.get("ttft_count") is not None else can_calls
    can_p95 = _opt_float(canary.get("p95_ttft_ms"))
    ttft_ratio = _opt_float(deltas.get("p95_ttft_ratio"))
    if can_ttft_n >= ttft_min and can_p95 is not None and can_p95 > ttft_abs_floor and ttft_ratio is not None and ttft_ratio > max_ttft_ratio:
        bucket_min = max(1, safe_int(cfg.get("stratified_bucket_min_samples"), 10))
        eligible_strata = [
            (b_name, b_info)
            for b_name, b_info in stratified_ttft.items()
            if isinstance(b_info, Mapping)
            and safe_int(b_info.get("canary_ttft_count"), 0) >= bucket_min
            and safe_int(b_info.get("control_ttft_count"), 0) >= bucket_min
            and _opt_float(b_info.get("p95_ttft_ratio")) is not None
            and _opt_float(b_info.get("canary_p95_ttft_ms")) is not None
        ]
        if eligible_strata:
            breached_strata = [
                b_name
                for b_name, b_info in eligible_strata
                if safe_float(b_info.get("canary_p95_ttft_ms")) > ttft_abs_floor
                and safe_float(b_info.get("p95_ttft_ratio")) > max_ttft_ratio
            ]
            if len(breached_strata) * 2 <= len(eligible_strata):
                warnings.append(f"stratified_ttft_disagreement:{len(breached_strata)}/{len(eligible_strata)}_strata_breached")
            elif not ws_diversity_blocked:
                reasons.append(
                    f"p95_ttft_triple_gate:{can_p95}ms>{int(ttft_abs_floor)}ms&{ttft_ratio}x>{max_ttft_ratio}x"
                    f"(strata={len(breached_strata)}/{len(eligible_strata)})"
                )
            else:
                warnings.append(f"p95_ttft_held_by_low_ws:{can_p95}ms")
        elif not ws_diversity_blocked:
            reasons.append(f"p95_ttft_triple_gate:{can_p95}ms>{int(ttft_abs_floor)}ms&{ttft_ratio}x>{max_ttft_ratio}x")
        else:
            warnings.append(f"p95_ttft_held_by_low_ws:{can_p95}ms")

    # 4. Heterogeneous-only & rubric-aligned Online Judge rollback check
    hetero_n = safe_int(canary.get("judge_hetero_count"), 0)
    hetero_avg = _opt_float(deltas.get("aligned_canary_hetero_avg"))
    if hetero_avg is None:
        hetero_avg = _opt_float(canary.get("judge_hetero_avg_score"))
    hetero_delta = _opt_float(deltas.get("hetero_judge_score_delta"))
    if deltas.get("rubric_incomparable"):
        warnings.append("rubric_version_incomparable")
        hetero_delta = None
    if hetero_n >= min_n and hetero_avg is not None:
        min_judge = safe_float(cfg.get("min_judge_abs"), 2.80)
        max_drop = safe_float(cfg.get("max_judge_drop"), 0.60)
        if hetero_avg < min_judge:
            if not ws_diversity_blocked:
                reasons.append(f"online_judge_abs:{hetero_avg}<{min_judge}")
            else:
                warnings.append(f"online_judge_abs_held_by_low_ws:{hetero_avg}")
        if hetero_delta is not None and hetero_delta < -max_drop:
            if not ws_diversity_blocked:
                reasons.append(f"online_judge_drop:{hetero_delta}<-{max_drop}")
            else:
                warnings.append(f"online_judge_drop_held_by_low_ws:{hetero_delta}")
    elif safe_int(canary.get("judge_same_family_count"), 0) >= min_n:
        warnings.append("same_family_judge_advisory_only")

    # 5. Actionable tool error rate guardrail
    tool_calls = safe_int(canary.get("tool_calls"), 0)
    if tool_calls >= max(1, safe_int(cfg.get("tool_error_min_samples"), 15)):
        tool_delta = _opt_float(deltas.get("tool_actionable_error_rate_pp"))
        max_td = safe_float(cfg.get("max_tool_error_rate_delta_pp"), 12.0)
        if tool_delta is not None and tool_delta > max_td:
            if (not ws_diversity_blocked) or tool_delta >= 25.0:
                reasons.append(f"tool_error_rate_delta:+{tool_delta}pp>+{max_td}pp")
            else:
                warnings.append(f"tool_error_rate_delta_held_by_low_ws:+{tool_delta}pp")
        tool_abs = _opt_float(canary.get("tool_actionable_error_rate_pct"))
        max_ta = safe_float(cfg.get("max_tool_error_rate_abs_pct"), 35.0)
        if tool_abs is not None and tool_abs > max_ta:
            if (not ws_diversity_blocked) or tool_abs >= 60.0:
                reasons.append(f"tool_error_rate_abs:{tool_abs}%>{max_ta}%")
            else:
                warnings.append(f"tool_error_rate_abs_held_by_low_ws:{tool_abs}%")

    # 5b. Effective KV-Cache regression & churn guardrails (M5 parity with watchdog.py)
    warm_calls = safe_int(canary.get("warm_cache_calls"), 0)
    ctrl_warm = safe_int(control.get("warm_cache_calls"), 0)
    min_warm = max(1, safe_int(cfg.get("cache_min_samples"), 20))
    eff_drop = _opt_float(deltas.get("effective_cache_hit_rate_pp"))
    max_cache_drop = safe_float(cfg.get("max_effective_cache_drop_pp"), 20.0)
    if warm_calls >= min_warm and ctrl_warm >= min_warm and eff_drop is not None and eff_drop < -max_cache_drop:
        if not ws_diversity_blocked:
            reasons.append(f"effective_cache_hit_drop:{eff_drop}pp<-{max_cache_drop}pp")
        else:
            warnings.append(f"effective_cache_hit_drop_held_by_low_ws:{eff_drop}pp")
    bz = canary.get("prefix_break_zones") if isinstance(canary.get("prefix_break_zones"), Mapping) else {}
    non_cold_calls = sum(safe_int(cnt, 0) for z, cnt in bz.items() if str(z) != "cold_start")
    eff_eval_n = max(warm_calls, non_cold_calls)
    write_ratio = _opt_float(canary.get("cache_write_ratio"))
    eff_hit = _opt_float(canary.get("effective_cache_hit_rate"))
    if eff_eval_n >= min_warm and write_ratio is not None and write_ratio * 100.0 > safe_float(cfg.get("max_cache_write_ratio_pct"), 50.0) and (eff_hit is None or eff_hit < 0.20):
        warnings.append(f"cache_churn_detected:write={round(write_ratio * 100.0, 1)}%,eff_hit={eff_hit}")
    z1_breaks = safe_int(bz.get("z1_system_or_tools"), 0)
    if eff_eval_n >= min_warm and z1_breaks >= max(3, int(eff_eval_n * 0.25)):
        if z1_breaks * 2 >= eff_eval_n and not ws_diversity_blocked:
            reasons.append(f"z1_prefix_instability:{z1_breaks}/{eff_eval_n}")
        else:
            warnings.append(f"z1_prefix_instability:{z1_breaks}/{eff_eval_n}")

    # 6. FULL_100 safety guard: prevent blind completion when control is empty and canary error rate is elevated
    can_err_rate = _opt_float(canary.get("error_rate_pct"))
    max_full100_abs = safe_float(cfg.get("full_100_max_abs_error_rate_pct"), 5.0)
    if status == "FULL_100" and ctrl_calls == 0 and can_err_rate is not None and can_err_rate > max_full100_abs:
        warnings.append(f"full_100_no_control_baseline_elevated_error:{can_err_rate}%>{max_full100_abs}%")

    soak_until_dt = parse_iso_dt(exp.get("soak_until"))
    soak_expired = soak_until_dt is not None and cur >= soak_until_dt

    if reasons:
        recommendation, next_stage = "ROLLBACK", "ROLLED_BACK"
    elif status == "SOAK" and soak_expired and not warnings:
        recommendation, next_stage = "COMPLETE_SOAK", "COMPLETED"
    elif status in {"DEV_ONLY", "CANARY_10", "CANARY_30", "FULL_100"} and can_calls >= min_n and not warnings:
        recommendation = "PROMOTE"
        next_stage = _NEXT_CANARY_STAGE.get(status, "COMPLETED")
    else:
        recommendation, next_stage = "HOLD", status
        if can_calls < min_n:
            warnings.append(f"insufficient_samples:{can_calls}<{min_n}")

    return {
        "experiment_id": exp.get("id"),
        "slug": exp.get("slug"),
        "tier": tier,
        "target_domain": exp.get("target_domain"),
        "status": status,
        "traffic_pct": exp.get("traffic_pct"),
        "canary_calls": can_calls,
        "recommendation": recommendation,
        "recommended_next_status": next_stage,
        "breached": bool(reasons),
        "reasons": reasons,
        "warnings": warnings,
        "soak_until": exp.get("soak_until"),
    }


def evaluate_rollout_health(
    overview: Mapping[str, Any] | None = None,
    *,
    experiments: Sequence[Mapping[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate active rollout fleet + Online Judge safety fuse -> HEALTHY / WARNING / BREACHED / IDLE."""
    ov = overview if isinstance(overview, Mapping) else {}
    raw_exps = experiments if experiments is not None else (ov.get("experiments") or [])
    active_exps = [
        e for e in raw_exps
        if isinstance(e, Mapping) and str(e.get("status") or "").upper() in ACTIVE_ROLLOUT_STATUSES
    ]

    evaluations = [evaluate_experiment_rollout(e, now=now) for e in active_exps]
    breached = [ev for ev in evaluations if ev["breached"]]
    ready_to_promote = [ev for ev in evaluations if ev["recommendation"] in {"PROMOTE", "COMPLETE_SOAK"}]
    with_warnings = [ev for ev in evaluations if ev["warnings"]]

    online_judge = ov.get("online_judge") if isinstance(ov.get("online_judge"), Mapping) else {}
    safety_fuse = online_judge.get("safety_fuse") if isinstance(online_judge.get("safety_fuse"), Mapping) else {}
    fuse_tripped = bool(safety_fuse.get("tripped"))

    upstream_stage4 = (
        (ov.get("flywheel_stages") or {}).get("stage4_rollout")
        if isinstance(ov.get("flywheel_stages"), Mapping)
        else None
    )
    upstream_status = str((upstream_stage4 or {}).get("watchdog_status") or "").upper()

    global_warnings: list[str] = []
    if fuse_tripped:
        global_warnings.append(f"online_judge_safety_fuse_tripped:{safety_fuse.get('reason') or 'unknown'}")

    if breached or upstream_status == "BREACHED":
        watchdog_status = "BREACHED"
    elif fuse_tripped or with_warnings or upstream_status == "WARNING":
        watchdog_status = "WARNING"
    elif active_exps:
        watchdog_status = "HEALTHY"
    else:
        watchdog_status = "IDLE"

    return {
        "schema": "interviewbuddy.rsi_rollout_health.v1",
        "watchdog_status": watchdog_status,
        "active_experiments_count": len(active_exps),
        "breached_count": len(breached),
        "ready_to_promote_count": len(ready_to_promote),
        "safety_fuse_tripped": fuse_tripped,
        "global_warnings": global_warnings,
        "evaluations": evaluations,
        "breached_experiments": breached,
        "ready_to_promote": ready_to_promote,
    }
