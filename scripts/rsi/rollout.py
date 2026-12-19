"""Layer 4: Progressive Canary/Soak Rollout lifecycle & Watchdog health evaluator."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from scripts.rsi.client import _http_json, parse_iso_dt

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
    "max_error_rate_delta_pp": 8.0,
    "max_p95_ttft_ratio": 1.40,
    "max_judge_drop": 0.60,
    "min_judge_abs": 2.80,
    "max_cost_ratio": 1.35,
    "tool_error_min_samples": 15,
    "max_tool_error_rate_delta_pp": 12.0,
    "max_tool_error_rate_abs_pct": 35.0,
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


def evaluate_experiment_rollout(
    exp: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate one active experiment and recommend PROMOTE / HOLD / ROLLBACK / COMPLETE_SOAK."""
    cur = now or datetime.now(timezone.utc)
    status = str(exp.get("status") or "DRAFT").upper()
    tier = str(exp.get("tier") or "tier1_config")
    guardrails = {**DEFAULT_ROLLOUT_GUARDRAILS, **(exp.get("guardrails") if isinstance(exp.get("guardrails"), Mapping) else {})}
    comp = exp.get("comparison") if isinstance(exp.get("comparison"), Mapping) else {}
    canary = comp.get("canary") if isinstance(comp.get("canary"), Mapping) else {}
    deltas = comp.get("deltas") if isinstance(comp.get("deltas"), Mapping) else {}

    reasons: list[str] = []
    warnings: list[str] = []
    min_n = int(guardrails["quality_min_samples"])
    can_calls = int(canary.get("calls") or 0)

    if can_calls >= min_n:
        err_delta = deltas.get("error_rate_pp")
        if err_delta is not None and float(err_delta) > float(guardrails["max_error_rate_delta_pp"]):
            reasons.append(f"error_rate_delta:+{err_delta}pp>+{guardrails['max_error_rate_delta_pp']}pp")
        cost_ratio = deltas.get("avg_cost_ratio")
        if cost_ratio is not None and float(cost_ratio) > float(guardrails["max_cost_ratio"]):
            reasons.append(f"avg_cost_ratio:{cost_ratio}x>{guardrails['max_cost_ratio']}x")

    ttft_min = int(guardrails["ttft_min_samples"])
    can_ttft_n = int(canary["ttft_count"]) if canary.get("ttft_count") is not None else can_calls
    can_p95 = canary.get("p95_ttft_ms")
    ttft_ratio = deltas.get("p95_ttft_ratio")
    if (
        can_ttft_n >= ttft_min
        and can_p95 is not None
        and float(can_p95) > float(guardrails["min_p95_ttft_abs_ms"])
        and ttft_ratio is not None
        and float(ttft_ratio) > float(guardrails["max_p95_ttft_ratio"])
    ):
        reasons.append(f"p95_ttft_triple_gate:{can_p95}ms&{ttft_ratio}x>{guardrails['max_p95_ttft_ratio']}x")

    hetero_n = int(canary.get("judge_hetero_count") or 0)
    hetero_avg = deltas.get("aligned_canary_hetero_avg") if deltas.get("aligned_canary_hetero_avg") is not None else canary.get("judge_hetero_avg_score")
    hetero_delta = deltas.get("hetero_judge_score_delta")
    if deltas.get("rubric_incomparable"):
        warnings.append("rubric_version_incomparable")
        hetero_delta = None
    if hetero_n >= min_n and hetero_avg is not None:
        if float(hetero_avg) < float(guardrails["min_judge_abs"]):
            reasons.append(f"online_judge_abs:{hetero_avg}<{guardrails['min_judge_abs']}")
        if hetero_delta is not None and float(hetero_delta) < -float(guardrails["max_judge_drop"]):
            reasons.append(f"online_judge_drop:{hetero_delta}<-{guardrails['max_judge_drop']}")
    elif int(canary.get("judge_same_family_count") or 0) >= min_n:
        warnings.append("same_family_judge_advisory_only")

    tool_calls = int(canary.get("tool_calls") or 0)
    if tool_calls >= int(guardrails["tool_error_min_samples"]):
        tool_delta = deltas.get("tool_actionable_error_rate_pp")
        if tool_delta is not None and float(tool_delta) > float(guardrails["max_tool_error_rate_delta_pp"]):
            reasons.append(f"tool_error_rate_delta:+{tool_delta}pp>+{guardrails['max_tool_error_rate_delta_pp']}pp")
        tool_abs = canary.get("tool_actionable_error_rate_pct")
        if tool_abs is not None and float(tool_abs) > float(guardrails["max_tool_error_rate_abs_pct"]):
            reasons.append(f"tool_error_rate_abs:{tool_abs}%>{guardrails['max_tool_error_rate_abs_pct']}%")

    soak_until_dt = parse_iso_dt(exp.get("soak_until"))
    soak_expired = soak_until_dt is not None and cur >= soak_until_dt

    if reasons:
        recommendation = "ROLLBACK"
        next_stage = "ROLLED_BACK"
    elif status == "SOAK" and soak_expired:
        recommendation = "COMPLETE_SOAK"
        next_stage = "COMPLETED"
    elif status in {"DEV_ONLY", "CANARY_10", "CANARY_30", "FULL_100"} and can_calls >= min_n and not warnings:
        recommendation = "PROMOTE"
        next_stage = _NEXT_CANARY_STAGE.get(status, "COMPLETED")
    else:
        recommendation = "HOLD"
        next_stage = status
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
