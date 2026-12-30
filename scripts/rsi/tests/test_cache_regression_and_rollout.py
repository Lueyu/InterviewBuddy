"""Slice 1 RSI CLI tests: KV-Cache regression signal ingestion, triage routing, and M5 rollout guardrail parity."""
from __future__ import annotations

from datetime import datetime, timezone

from scripts.rsi.rollout import evaluate_experiment_rollout
from scripts.rsi.signals import ingest_pull_bundle
from scripts.rsi.triage import TriageEngine


def test_rollout_parity_for_effective_cache_regression_and_churn():
    exp = {
        "id": 42,
        "slug": "prompt-prefix-test",
        "tier": "tier1_config",
        "status": "CANARY_10",
        "comparison": {
            "control": {"calls": 25, "warm_cache_calls": 25, "effective_cache_hit_rate": 0.82},
            "canary": {
                "calls": 25,
                "warm_cache_calls": 25,
                "distinct_workspaces": 4,
                "effective_cache_hit_rate": 0.12,
                "cache_write_ratio": 0.62,
                "prefix_break_zones": {"z1_system_or_tools": 9, "none": 16},
            },
            "deltas": {"effective_cache_hit_rate_pp": -70.0},
            "stratified_ttft": {},
        },
    }
    res = evaluate_experiment_rollout(exp)
    assert res["recommendation"] == "ROLLBACK"
    assert any("effective_cache_hit_drop" in r for r in res["reasons"])
    assert any("cache_churn_detected" in w for w in res["warnings"])
    assert any("z1_prefix_instability" in w for w in res["warnings"])

    # 1-sample noisy control baseline must NOT trigger relative cache-drop rollback
    noisy_ctrl_exp = {
        **exp,
        "comparison": {
            "control": {"calls": 1, "warm_cache_calls": 1, "effective_cache_hit_rate": 1.0},
            "canary": {
                "calls": 25,
                "warm_cache_calls": 25,
                "distinct_workspaces": 4,
                "effective_cache_hit_rate": 0.75,
                "prefix_break_zones": {"none": 25},
            },
            "deltas": {"effective_cache_hit_rate_pp": -25.0},
            "stratified_ttft": {},
        },
    }
    res_noisy = evaluate_experiment_rollout(noisy_ctrl_exp)
    assert res_noisy["recommendation"] != "ROLLBACK"

    # 100% Z1 break must trigger ROLLBACK even if warm_cache_calls were 0
    z1_100_exp = {
        **exp,
        "comparison": {
            "control": {"calls": 25, "warm_cache_calls": 25, "effective_cache_hit_rate": 0.8},
            "canary": {
                "calls": 25,
                "warm_cache_calls": 0,
                "distinct_workspaces": 4,
                "effective_cache_hit_rate": None,
                "prefix_break_zones": {"z1_system_or_tools": 25},
            },
            "deltas": {"effective_cache_hit_rate_pp": None},
            "stratified_ttft": {},
        },
    }
    res_z1 = evaluate_experiment_rollout(z1_100_exp)
    assert res_z1["recommendation"] == "ROLLBACK"
    assert any("z1_prefix_instability" in r for r in res_z1["reasons"])


def test_signals_and_triage_ingest_cache_regression_without_affecting_healthy_bundles():
    now = datetime.now(timezone.utc).isoformat()
    unhealthy_bundle = {
        "pulled_at": now,
        "current_release_sha": "abc1234",
        "summary": {
            "agent": {
                "cache": {
                    "warm_calls": 25,
                    "effective_hit_rate": 0.14,
                    "write_ratio": 0.55,
                    "prefix_break_zones": {"z1_system_or_tools": 7, "none": 18},
                }
            }
        },
        "bad_cases": [],
        "error_clusters": [],
        "tool_call_clusters": [],
        "user_feedback": [],
    }
    ing = ingest_pull_bundle(unhealthy_bundle)
    assert ing["by_source"].get("cache_regression") == 1
    tri = TriageEngine().triage_all(unhealthy_bundle, blind_verified=True)
    assert any(item["source"] == "cache_regression" for item in tri["track_b_ai_quality"])

    healthy_bundle = {
        **unhealthy_bundle,
        "summary": {
            "agent": {
                "cache": {
                    "warm_calls": 25,
                    "effective_hit_rate": 0.78,
                    "write_ratio": 0.10,
                    "prefix_break_zones": {"none": 25},
                }
            }
        },
    }
    ing_ok = ingest_pull_bundle(healthy_bundle)
    assert "cache_regression" not in ing_ok["by_source"]
