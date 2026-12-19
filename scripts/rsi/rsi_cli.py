"""Thin backward-compatible facade & CLI entrypoint for the 4-layer InterviewBuddy RSI package.

Preserves 100% of historical `rsi_cli` symbols & subcommands (including direct `python scripts/rsi/rsi_cli.py`
execution and `importlib.util.spec_from_file_location` test loading) while delegating all logic to
modular Layer 0-4 packages under `scripts/rsi/`.
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.rsi.autopilot import render_daily_markdown, render_github_summary, run_daily_autopilot  # noqa: E402
from scripts.rsi.classifiers import (  # noqa: E402
    _EXTERNAL_NOISE_ERROR_CODES,
    _REAL_BUG_INTERNAL_CODES,
    _TERMINAL_FEEDBACK_DB_STATUSES,
    _TOOL_CONTRACT_FRICTION_CODES,
    _TOOL_EXPECTED_GUARD_CODES,
    _TOOL_LOOP_BUDGET_CODES,
    _TOOL_RUNTIME_BUG_CODES,
    _USER_CONFIG_ERROR_CODES,
    classify_error_cluster,
    classify_ship_track,
    classify_tool_call_cluster,
)
from scripts.rsi.cli import build_parser, main  # noqa: E402
from scripts.rsi.client import (  # noqa: E402
    DEFAULT_BLIND_DIR,
    DEFAULT_DEV_CASES_PATH,
    DEFAULT_ECS_CONFIG_PATH,
    DEFAULT_LEDGER_PATH,
    DEFAULT_RUNS_DIR,
    DEFAULT_SECRETS_ENV_PATH,
    REPO_ROOT,
    _http_json,
    _resolve_owner_token,
    _should_use_insecure_ip_tls,
    detect_remote_config,
    discover_base_url,
    load_local_secrets_env,
    redact_obj,
    redact_text,
)
from scripts.rsi.gates import (  # noqa: E402
    evaluate_track_a_bugfix_gate,
    promote_bad_cases,
    run_track_b_ai_quality_gate,
    verify_blind_holdout_integrity,
)
from scripts.rsi.ledger import (  # noqa: E402
    _load_today_gate_spend_cny,
    append_ledger_entry,
    compute_cooldown_domains,
    compute_feedback_ledger_state,
    compute_fingerprint_ledger_state,
    load_ledger,
    load_today_gate_spend_cny,
    mark_queue_item_completed,
    summarize_ledger,
)
from scripts.rsi.rollout import evaluate_experiment_rollout, evaluate_rollout_health  # noqa: E402
from scripts.rsi.signals import SignalEnvelope, ingest_pull_bundle  # noqa: E402
from scripts.rsi.triage import (  # noqa: E402
    TriageEngine,
    build_optimization_queue,
    pop_next_queue_item,
    triage_all,
    triage_error_clusters,
    triage_pull_bundle,
    triage_tool_call_clusters,
    triage_user_feedback,
)

__all__ = [
    "DEFAULT_BLIND_DIR",
    "DEFAULT_DEV_CASES_PATH",
    "DEFAULT_ECS_CONFIG_PATH",
    "DEFAULT_LEDGER_PATH",
    "DEFAULT_RUNS_DIR",
    "DEFAULT_SECRETS_ENV_PATH",
    "REPO_ROOT",
    "SignalEnvelope",
    "TriageEngine",
    "_EXTERNAL_NOISE_ERROR_CODES",
    "_REAL_BUG_INTERNAL_CODES",
    "_TERMINAL_FEEDBACK_DB_STATUSES",
    "_TOOL_CONTRACT_FRICTION_CODES",
    "_TOOL_EXPECTED_GUARD_CODES",
    "_TOOL_LOOP_BUDGET_CODES",
    "_TOOL_RUNTIME_BUG_CODES",
    "_USER_CONFIG_ERROR_CODES",
    "_http_json",
    "_load_today_gate_spend_cny",
    "_resolve_owner_token",
    "_should_use_insecure_ip_tls",
    "append_ledger_entry",
    "build_optimization_queue",
    "build_parser",
    "classify_error_cluster",
    "classify_ship_track",
    "classify_tool_call_cluster",
    "compute_cooldown_domains",
    "compute_feedback_ledger_state",
    "compute_fingerprint_ledger_state",
    "detect_remote_config",
    "discover_base_url",
    "evaluate_experiment_rollout",
    "evaluate_rollout_health",
    "evaluate_track_a_bugfix_gate",
    "ingest_pull_bundle",
    "load_ledger",
    "load_local_secrets_env",
    "load_today_gate_spend_cny",
    "main",
    "mark_queue_item_completed",
    "pop_next_queue_item",
    "promote_bad_cases",
    "redact_obj",
    "redact_text",
    "render_daily_markdown",
    "render_github_summary",
    "run_daily_autopilot",
    "run_track_b_ai_quality_gate",
    "summarize_ledger",
    "triage_all",
    "triage_error_clusters",
    "triage_pull_bundle",
    "triage_tool_call_clusters",
    "triage_user_feedback",
    "verify_blind_holdout_integrity",
]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
