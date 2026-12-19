"""InterviewBuddy 4-Layer Daily Self-Improvement (RSI) Flywheel Package.

Architecture:
- Layer 0 (`client`, `ledger`): zero-secret discovery, defensive redaction, Git experiment ledger.
- Layer 1 (`classifiers`, `signals`): deterministic noise/guard classifiers & canonical `SignalEnvelope`.
- Layer 2 (`triage_tracks`, `triage`): unified `TriageEngine` with cooldowns, dedup & Track A/B routing.
- Layer 3 (`gates`): Dual-Track verification gates (Track A bugfix vs Track B real-LLM blind holdout).
- Layer 4 (`rollout`): Canary/Soak lifecycle & Watchdog health evaluator.
- Orchestrator (`autopilot`, `cli`): Daily automated digest, GitHub Actions summary & CLI router.
"""
from __future__ import annotations

from scripts.rsi.autopilot import render_daily_markdown, render_github_summary, run_daily_autopilot
from scripts.rsi.classifiers import (
    _TERMINAL_FEEDBACK_DB_STATUSES,
    _TOOL_CONTRACT_FRICTION_CODES,
    _TOOL_EXPECTED_GUARD_CODES,
    _TOOL_LOOP_BUDGET_CODES,
    _TOOL_RUNTIME_BUG_CODES,
    classify_error_cluster,
    classify_ship_track,
    classify_tool_call_cluster,
    is_ai_quality_bad_case,
)
from scripts.rsi.client import (
    DEFAULT_BLIND_DIR,
    DEFAULT_DEV_CASES_PATH,
    DEFAULT_ECS_CONFIG_PATH,
    DEFAULT_LEDGER_PATH,
    DEFAULT_RUNS_DIR,
    DEFAULT_SECRETS_ENV_PATH,
    REPO_ROOT,
    detect_remote_config,
    discover_base_url,
    load_local_secrets_env,
    redact_obj,
    redact_text,
    resolve_workspace,
)
from scripts.rsi.gates import (
    evaluate_track_a_bugfix_gate,
    promote_bad_cases,
    run_track_b_ai_quality_gate,
    verify_blind_holdout_integrity,
)
from scripts.rsi.ledger import (
    append_ledger_entry,
    compute_cooldown_domains,
    compute_feedback_ledger_state,
    compute_fingerprint_ledger_state,
    load_ledger,
    load_today_gate_spend_cny,
    mark_queue_item_completed,
    summarize_ledger,
)
from scripts.rsi.rollout import evaluate_experiment_rollout, evaluate_rollout_health
from scripts.rsi.signals import SignalEnvelope, ingest_pull_bundle
from scripts.rsi.triage import (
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
    "_TERMINAL_FEEDBACK_DB_STATUSES",
    "_TOOL_CONTRACT_FRICTION_CODES",
    "_TOOL_EXPECTED_GUARD_CODES",
    "_TOOL_LOOP_BUDGET_CODES",
    "_TOOL_RUNTIME_BUG_CODES",
    "append_ledger_entry",
    "build_optimization_queue",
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
    "is_ai_quality_bad_case",
    "load_ledger",
    "load_local_secrets_env",
    "load_today_gate_spend_cny",
    "mark_queue_item_completed",
    "pop_next_queue_item",
    "promote_bad_cases",
    "redact_obj",
    "redact_text",
    "render_daily_markdown",
    "render_github_summary",
    "resolve_workspace",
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
