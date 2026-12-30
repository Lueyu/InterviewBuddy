"""Layer 1: Deterministic signal classifiers, noise filters, and Dual-Track routing policy."""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from scripts.rsi.client import parse_iso_dt, safe_float, safe_int

_USER_CONFIG_ERROR_CODES = frozenset({
    "LLM_AUTH_INVALID", "LLM_NOT_CONFIGURED", "AUTH_BLOCKED", "PROJECT_ANALYSIS_AUTH_BLOCKED",
    "BUDGET_EXHAUSTED", "DAILY_BUDGET_EXHAUSTED", "PROJECT_ANALYSIS_BUDGET_EXHAUSTED",
    "PROJECT_ANALYSIS_DAILY_BUDGET_EXHAUSTED", "PODCAST_BUDGET_EXHAUSTED", "INSUFFICIENT_QUOTA",
    "UNAUTHORIZED", "FORBIDDEN", "API_KEY_INVALID", "DEV_TOKEN_REVOKED", "DEV_TOKEN_EXPIRED",
    "DEV_TOKEN_UNBOUND", "DEVELOPER_TIER_REQUIRED", "WORKSPACE_READ_ONLY", "DEVICE_OFFLINE",
    "DEVICE_REQUIRED", "DAEMON_UPGRADE_REQUIRED", "CLOUD_BYOK_STORAGE_DISABLED", "SINGLE_WORKSPACE_ONLY",
})

_EXTERNAL_NOISE_ERROR_CODES = frozenset({
    "RATE_LIMITED", "LLM_RATE_LIMIT", "UPSTREAM_429", "HTTP_429", "LLM_TIMEOUT", "UPSTREAM_TIMEOUT",
    "UPSTREAM_5XX", "UPSTREAM_UNAVAILABLE", "PROJECT_ANALYSIS_RATE_LIMITED",
    "PROJECT_ANALYSIS_PROVIDER_5XX", "PROJECT_ANALYSIS_OUTCOME_UNKNOWN", "PROJECT_ANALYSIS_WORKER_LOST",
    "NETWORK_ERROR", "NETWORK_OFFLINE", "TASK_INTERRUPTED_BY_RESTART", "EDGE_RPC_TIMEOUT",
})

_REAL_BUG_INTERNAL_CODES = frozenset({
    "INTERNAL_ERROR", "DATABASE_ERROR", "FRONTEND_RUNTIME_ERROR", "FRONTEND_UNHANDLED_REJECTION",
    "PODCAST_SCRIPT_FAILED", "PODCAST_AUDIO_FAILED", "EXAM_SCORING_FAILED", "EXAM_GENERATION_FAILED",
    "PROJECT_ANALYSIS_FAILED", "PROJECT_ANALYSIS_CONFIG_CHANGED", "PROJECT_ANALYSIS_VALIDATION_FAILED",
    "PROJECT_ANALYSIS_INTERNAL_ERROR", "EDGE_LLM_ERROR", "EDGE_RPC_ERROR", "VOICE_REPORT_INVALID_OUTPUT",
})

_SEVERITY_WEIGHT = {"critical": 4.0, "error": 3.0, "warning": 1.5, "info": 1.0}

_TOOL_EXPECTED_GUARD_CODES = frozenset({
    "DEVICE_OFFLINE", "DEVICE_REQUIRED", "DEVICE_CAPABILITY_REQUIRED", "SOURCE_DISCLOSURE_NOT_AUTHORIZED",
    "PATH_NOT_AUTHORIZED", "DIRECTORY_NOT_AUTHORIZED", "UNSAFE_COMMAND_BLOCKED", "UNSAFE_PATH_BLOCKED",
    "COMMAND_NOT_ALLOWED", "DEMO_READ_ONLY", "READONLY_FIELD", "PACK_FORBIDDEN", "OWNER_ONLY",
    "QUOTA_EXHAUSTED", "DAILY_MOCK_LIMIT_REACHED", "SESSION_READONLY", "SESSION_READONLY_LOCKED",
    "SECRET_FORM_REQUIRED", "RAW_SECRET_REJECTED", "READONLY_RELAX_CONFIRMATION_REQUIRED",
    "MISSING_CONFIRM_PHRASE", "BYOK_KEY_REQUIRED", "POLICY_DENY", "UNAUTHORIZED_NAVIGATE_TARGET",
    "NO_CODE_SOURCE", "WEB_SEARCH_RATE_LIMITED", "WEB_SEARCH_DAILY_QUOTA_EXCEEDED",
    "WEB_SEARCH_QUOTA_OR_AUTH_FAILED", "WEB_SEARCH_DISABLED_BY_USER", "TURN_CANCELLED", "BUDGET_EXHAUSTED", "DAILY_BUDGET_EXHAUSTED",
    "SOURCE_ANALYSIS_LOCAL_ONLY",
})

_TOOL_CONTRACT_FRICTION_CODES = frozenset({
    "INVALID_WORKFLOW_PARAMS", "INVALID_OP_PARAMS", "INVALID_TOOL_ARGUMENTS", "MALFORMED_JSON_ARGUMENTS",
    "INVALID_ARGUMENT_TYPE", "INVALID_SETTING_VALUE", "UNKNOWN_SETTING_PATH", "UNKNOWN_WORKFLOW",
    "UNKNOWN_WORKFLOW_ACTION", "UNKNOWN_RESOURCE_KIND", "UNKNOWN_RESOURCE_OP", "UNKNOWN_OR_FORBIDDEN_TOOL",
    "UNKNOWN_SKILL", "INVALID_NAVIGATE_TARGET", "INVALID_VISUAL_SPEC", "INVALID_VISUAL_SCHEMA",
    "VISUAL_SCHEMA_RETRY_EXHAUSTED", "UNKNOWN_VISUAL_KIND", "VISUAL_VALIDATION_FAILED",
    "DISALLOWED_READONLY_COMMAND", "INVALID_CAPABILITY_SCOPE", "INVALID_CODE_PATH", "INVALID_SANDBOX_SPEC",
    "RESOURCE_NOT_FOUND", "SCAN_JOB_ID_REQUIRED",
})

_TOOL_RUNTIME_BUG_CODES = frozenset({
    "TOOL_EXECUTION_FAILED", "TOOL_TIMEOUT", "WALL_TIME_EXHAUSTED", "CODE_BRIDGE_INVALID_RESPONSE",
    "CODE_BRIDGE_ERROR", "EDGE_RPC_ERROR", "DEVICE_MAILBOX_UNAVAILABLE", "DEVICE_TASK_ENQUEUE_FAILED",
    "WEB_SEARCH_PROVIDER_FAILED", "EVIDENCE_FINALIZE_FAILED", "INVALID_DEEP_RESEARCH_JSON", "EDGE_RPC_TIMEOUT",
})

_TOOL_LOOP_BUDGET_CODES = frozenset({
    "TOOL_CALL_BUDGET_EXHAUSTED", "TOOL_REPEAT_CAP_REACHED", "WEB_SEARCH_TURN_CAP_REACHED",
})

_TOOL_CLASS_WEIGHT: dict[str, float] = {
    "TOOL_RUNTIME_BUG": 3.5,
    "TOOL_CONTRACT_FRICTION": 3.0,
    "TOOL_MODEL_DRIFT": 2.6,
    "TOOL_LOOP_OR_BUDGET": 2.4,
    "NEEDS_INVESTIGATION": 1.8,
}

_TERMINAL_FEEDBACK_DB_STATUSES = frozenset({"RESOLVED", "PROMOTED", "DISMISSED"})


def _safe_str_list(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(x).strip() for x in raw if str(x).strip()]


_HEX_CHARS = frozenset("0123456789abcdef")


def _is_hex_sha(value: str) -> bool:
    return 7 <= len(value) <= 40 and all(ch in _HEX_CHARS for ch in value)


def release_sha_matches(current_release_sha: str | None, shas: Sequence[str]) -> bool:
    """Match git release SHAs tolerating 7-char vs 8/12/40-char hex short-prefix variance."""
    cur = str(current_release_sha or "").strip().lower()
    if not cur:
        return False
    cur_is_hex = _is_hex_sha(cur)
    for raw in shas:
        s = str(raw or "").strip().lower()
        if not s:
            continue
        if s == cur:
            return True
        if cur_is_hex and _is_hex_sha(s) and (s.startswith(cur) or cur.startswith(s)):
            return True
    return False


def is_ai_quality_bad_case(bc: Mapping[str, Any]) -> bool:
    """Return True only for AI-quality bad cases (excludes system_error failures & user_feedback_down)."""
    src = str(bc.get("source") or "").strip().lower()
    if src == "online_judge":
        return True
    if src == "system_diagnostic":
        outcome = str(bc.get("outcome") or "").strip().lower()
        cat = str(bc.get("category") or "").strip().lower()
        return outcome != "failed" or cat in {"rag_miss", "routing_low_conf"}
    return False


def classify_error_cluster(
    cluster: Mapping[str, Any],
    *,
    current_release_sha: str | None = None,
) -> dict[str, Any]:
    """Deterministically separate genuine code bugs from external/user-config/stale noise."""
    cat = str(cluster.get("category") or "").strip().lower()
    code = str(cluster.get("error_code") or "").strip().upper()
    severity = str(cluster.get("severity") or "error").strip().lower()
    status_raw = cluster.get("http_status")
    http_status = safe_int(status_raw, -1)
    http_status_opt: int | None = http_status if http_status >= 0 else None
    occ = max(1, safe_int(cluster.get("occurrence_count"), 1))
    ws_cnt = max(0, safe_int(cluster.get("affected_workspace_count"), 0))
    msg = str(cluster.get("sample_message") or "")
    shas = _safe_str_list(cluster.get("release_shas"))
    seen_current = cluster.get("seen_on_current_release")
    if seen_current is None:
        seen_current = True if (not current_release_sha or not shas) else release_sha_matches(current_release_sha, shas)
    elif not seen_current and current_release_sha and shas and release_sha_matches(current_release_sha, shas):
        seen_current = True

    if not seen_current and current_release_sha and shas:
        return {
            "verdict_class": "STALE_RELEASE",
            "is_real_bug": False,
            "reason": f"Only observed on older release(s) {shas[:3]}, not on current `{current_release_sha}`.",
        }

    if code in _USER_CONFIG_ERROR_CODES or http_status_opt in {401, 403}:
        return {
            "verdict_class": "LIKELY_NOISE_USER_CONFIG",
            "is_real_bug": False,
            "reason": f"User configuration, credential, permission, or budget limit (`{code or http_status_opt}`).",
        }

    if code in _EXTERNAL_NOISE_ERROR_CODES or http_status_opt in {429, 502, 503, 504}:
        if code == "TASK_INTERRUPTED_BY_RESTART" and (occ >= 5 or ws_cnt >= 3):
            return {
                "verdict_class": "NEEDS_INVESTIGATION",
                "is_real_bug": False,
                "reason": f"Frequent restart interruptions ({occ}x across {ws_cnt} workspaces) may indicate crash/OOM loop.",
            }
        if occ >= 10 and ws_cnt >= 3:
            return {
                "verdict_class": "NEEDS_INVESTIGATION",
                "is_real_bug": False,
                "reason": f"Widespread upstream/transient failures ({occ}x across {ws_cnt} workspaces) warrant circuit-breaker/timeout audit.",
            }
        return {
            "verdict_class": "LIKELY_NOISE_EXTERNAL",
            "is_real_bug": False,
            "reason": f"External upstream transient/rate-limit/network condition (`{code or http_status_opt}`).",
        }

    is_5xx = (http_status_opt is not None and http_status_opt >= 500) or code.startswith("HTTP_5")
    is_runtime_crash = any(
        tok in msg for tok in ("TypeError", "ReferenceError", "Cannot read properties", "Traceback", "AttributeError", "KeyError")
    )
    if (
        is_5xx
        or code in _REAL_BUG_INTERNAL_CODES
        or code.startswith("FRONTEND_")
        or "INTERNAL" in code
        or "CRASH" in code
        or is_runtime_crash
    ):
        return {
            "verdict_class": "REAL_BUG_CANDIDATE",
            "is_real_bug": True,
            "reason": f"Deterministic server/frontend/worker failure (`{code}`, status={http_status_opt}, severity={severity}).",
        }

    if http_status_opt in {400, 404, 409, 422} and (ws_cnt >= 2 or occ >= 3):
        return {
            "verdict_class": "REAL_BUG_CANDIDATE",
            "is_real_bug": True,
            "reason": f"HTTP {http_status_opt} (`{code}`) reproduced {occ}x (workspaces={ws_cnt}) — likely API/UI contract bug.",
        }

    if severity in {"error", "critical"} and cat in {
        "api_error", "client_error", "project_analysis", "podcast",
        "exam_generation", "exam_scoring", "study_chat", "voice_mock", "edge_daemon",
    }:
        return {
            "verdict_class": "REAL_BUG_CANDIDATE",
            "is_real_bug": True,
            "reason": f"Unclassified `{severity}` failure in `{cat}` (`{code}`, {occ}x).",
        }

    if occ >= 5:
        return {
            "verdict_class": "NEEDS_INVESTIGATION",
            "is_real_bug": False,
            "reason": f"Repeated warning/4xx (`{code}`, {occ}x in {ws_cnt} workspace) — inspect before auto-patching.",
        }
    return {
        "verdict_class": "LIKELY_NOISE_USER_CONFIG",
        "is_real_bug": False,
        "reason": f"Low-volume single-workspace 4xx/warning (`{code}`, {occ}x).",
    }


def error_cluster_priority(cluster: Mapping[str, Any], *, now_utc: datetime) -> float:
    sev = _SEVERITY_WEIGHT.get(str(cluster.get("severity") or "error").lower(), 2.0)
    occ = max(1, safe_int(cluster.get("occurrence_count"), 1))
    ws_cnt = max(1, safe_int(cluster.get("affected_workspace_count"), 0))
    freq_factor = 1.0 + math.log2(occ)
    breadth_factor = 1.0 + 1.5 * ws_cnt
    last_dt = parse_iso_dt(cluster.get("last_seen_at"))
    recency_boost = 1.35 if (last_dt is not None and (now_utc - last_dt) <= timedelta(hours=24)) else 1.0
    actions = cluster.get("user_actions") if isinstance(cluster.get("user_actions"), Mapping) else {}
    pain_hits = safe_int(actions.get("retried")) + safe_int(actions.get("cleared")) + safe_int(actions.get("deleted"))
    pain_boost = 1.2 if pain_hits > 0 else 1.0
    return round(sev * freq_factor * breadth_factor * recency_boost * pain_boost, 2)


def resolve_tool_error_family(cluster: Mapping[str, Any]) -> str:
    fam = str(cluster.get("error_family") or "").strip().lower()
    if fam in {"expected_guard", "contract_friction", "runtime_bug", "loop_budget"}:
        return fam
    code = str(cluster.get("error_code") or "").strip().upper()
    if code in _TOOL_EXPECTED_GUARD_CODES:
        return "expected_guard"
    if code in _TOOL_CONTRACT_FRICTION_CODES:
        return "contract_friction"
    if code in _TOOL_RUNTIME_BUG_CODES:
        return "runtime_bug"
    if code in _TOOL_LOOP_BUDGET_CODES:
        return "loop_budget"
    return "unknown"


def detect_tool_model_drift(cluster: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Return `(drifting_models, healthy_reference_models)` when errors isolate to specific model(s)."""
    raw_models = cluster.get("models")
    models = [m for m in raw_models if isinstance(m, Mapping)] if isinstance(raw_models, list) else []
    if len(models) < 2:
        return [], []
    healthy: list[str] = []
    drifting: list[str] = []
    drifting_errs = 0
    total_errs = max(1, safe_int(cluster.get("occurrence_count"), 0))
    for m in models:
        name = str(m.get("model") or "").strip()
        if not name or name == "unknown":
            continue
        calls = safe_int(m.get("target_calls"), 0)
        c_errs = safe_int(m.get("cluster_errors"), 0)
        fpr = m.get("target_first_pass_rate")
        if calls >= 3 and fpr is not None and safe_float(fpr, -1.0) >= 90.0 and c_errs == 0:
            healthy.append(name)
        elif calls >= 3 and c_errs >= 3 and (100.0 * c_errs / calls) >= 25.0:
            drifting.append(name)
            drifting_errs += c_errs
    if healthy and drifting and drifting_errs >= 0.8 * total_errs:
        return drifting, healthy
    return [], []


def classify_tool_call_cluster(
    cluster: Mapping[str, Any],
    *,
    current_release_sha: str | None = None,
) -> dict[str, Any]:
    """Classify a `tool_call_clusters` entry into contract friction, runtime bug, model drift, or expected guard."""
    target = str(cluster.get("tool_target") or cluster.get("tool_name") or "unknown")
    code = str(cluster.get("error_code") or "TOOL_ERROR").strip().upper()
    occ = max(1, safe_int(cluster.get("occurrence_count"), 1))
    shas = _safe_str_list(cluster.get("release_shas"))

    if current_release_sha:
        sha_match = release_sha_matches(current_release_sha, shas) if shas else None
        if (cluster.get("seen_on_current_release") is False and sha_match is not True) or (shas and not sha_match):
            return {
                "verdict_class": "STALE_RELEASE",
                "actionable": False,
                "reason": f"Only observed on older release(s) {shas[:3]}, not on current `{current_release_sha}`.",
            }

    family = resolve_tool_error_family(cluster)
    if family == "expected_guard":
        return {
            "verdict_class": "EXPECTED_GUARD_BLOCK",
            "actionable": False,
            "reason": f"Expected fail-closed policy/offline/quota guard `{code}` on `{target}` ({occ}x) — do not relax.",
        }

    if family == "runtime_bug":
        return {
            "verdict_class": "TOOL_RUNTIME_BUG",
            "actionable": True,
            "target_domain": "bugfix",
            "recommended_tier": "tier2_bugfix",
            "reason": f"Runtime failure `{code}` on `{target}` ({occ}x) — fix engineering defect with Red->Green test.",
        }

    if family in {"contract_friction", "loop_budget"}:
        drifting, healthy = detect_tool_model_drift(cluster)
        if drifting and healthy:
            return {
                "verdict_class": "TOOL_MODEL_DRIFT",
                "actionable": True,
                "target_domain": "react",
                "recommended_tier": "tier1_config",
                "drifting_models": drifting,
                "healthy_reference_models": healthy,
                "reason": (
                    f"Model-specific `{code}` on `{target}` ({occ}x): isolated to {drifting[:3]} "
                    f"while {healthy[:3]} maintain >=90% first-pass rate."
                ),
            }

    if family == "contract_friction":
        fields = _safe_str_list(cluster.get("validation_fields"))
        field_hint = f" (fields: {', '.join(fields)})" if fields else ""
        return {
            "verdict_class": "TOOL_CONTRACT_FRICTION",
            "actionable": True,
            "target_domain": "workflow",
            "recommended_tier": "tier2_release",
            "reason": (
                f"Schema/parameter friction `{code}` on `{target}`{field_hint} ({occ}x) — "
                f"clarify tool contract/output hints or add safe parameter fallback."
            ),
        }

    if family == "loop_budget":
        return {
            "verdict_class": "TOOL_LOOP_OR_BUDGET",
            "actionable": True,
            "target_domain": "react",
            "recommended_tier": "tier1_config",
            "reason": f"ReAct repeat/budget cap `{code}` on `{target}` ({occ}x) — tune ReAct loop/guidance.",
        }

    return {
        "verdict_class": "NEEDS_INVESTIGATION",
        "actionable": False,
        "reason": f"Unclassified tool error `{code}` on `{target}` ({occ}x) — inspect sample trace before patching.",
    }


def tool_cluster_priority(
    cluster: Mapping[str, Any],
    *,
    verdict_class: str,
    now_utc: datetime,
) -> float:
    base = _TOOL_CLASS_WEIGHT.get(verdict_class, 1.5)
    occ = max(1, safe_int(cluster.get("occurrence_count"), 1))
    ws_cnt = max(1, safe_int(cluster.get("affected_workspace_count"), 1))
    err_rate = max(0.0, min(100.0, safe_float(cluster.get("cluster_error_rate"), 0.0)))
    heal_rate = max(0.0, min(100.0, safe_float(cluster.get("self_heal_rate"), 0.0)))
    freq_factor = 1.0 + math.log2(occ)
    breadth_factor = 1.0 + 1.5 * ws_cnt
    rate_factor = 1.0 + (err_rate / 100.0)
    unhealed_boost = 1.25 if heal_rate < 50.0 else 1.0
    last_dt = parse_iso_dt(cluster.get("last_seen_at"))
    recency_boost = 1.35 if (last_dt is not None and (now_utc - last_dt) <= timedelta(hours=24)) else 1.0
    return round(base * freq_factor * breadth_factor * rate_factor * unhealed_boost * recency_boost, 2)


def infer_domain(bc: Mapping[str, Any]) -> str:
    src = str(bc.get("source") or "")
    cat = str(bc.get("category") or "")
    kind = str(bc.get("target_kind") or "")
    tags = [t.lower() for t in _safe_str_list(bc.get("failure_tags"))]
    reason_tag = str(bc.get("reason_tag") or "").lower()

    if cat == "rag_miss" or any("hallucinat" in t or "faithfulness" in t or "citation" in t for t in tags):
        return "rag"
    if cat == "routing_low_conf" or any("route" in t or "intent" in t for t in tags):
        return "routing"
    if cat == "exam_scoring" or kind == "exam_scoring":
        return "scoring"
    if any("tool" in t or "loop" in t or "budget" in t for t in tags):
        return "react"
    if kind == "exam_generation" or cat in {"exam_gen", "exam_generation"}:
        return "prompt"
    if reason_tag in {"inaccurate", "off_topic", "too_verbose", "missing_context"}:
        return "prompt"
    if cat == "study_chat" or src == "online_judge":
        return "prompt"
    return "workflow"


def case_severity_weight(bc: Mapping[str, Any]) -> float:
    src = str(bc.get("source") or "")
    if src == "system_diagnostic":
        outcome = str(bc.get("outcome") or "")
        return 3.0 if outcome == "failed" else 2.0
    if src == "online_judge":
        raw_score = bc.get("overall_score")
        score = safe_float(raw_score, 3.0) if raw_score is not None else 3.0
        return 3.0 if score <= 2.0 else 2.0
    if src == "user_feedback_down":
        return 2.5
    return 1.5


def classify_user_feedback_item(item: Mapping[str, Any]) -> tuple[str, str]:
    """Return `(suggested_track, suggested_domain)` for one user feedback item."""
    kind = str(item.get("source_kind") or "").strip().lower()
    note = str(item.get("note") or "").lower()
    route = str(item.get("route") or "").lower()
    reason_tag = str(item.get("reason_tag") or "").lower()

    if kind == "exam_ambiguity":
        return ("exam_ambiguity", "scoring")
    if kind == "global_feedback":
        if any(tok in note for tok in ("卡住", "报错", "不可用", "无法", "失败", "静默", "bug", "error", "401", "403", "500", "截断")):
            return ("product_bug_or_ux", "feedback")
        return ("product_feature_or_ux", "feedback")
    if reason_tag in {"ux_friction"} or any(tok in note for tok in ("截断", "按钮", "卡住", "不可用", "界面", "卡片", "样式", "流式")):
        return ("ux_and_agent", "feedback")
    if any(tok in note for tok in ("ttft", "延迟", "太慢", "耗时")):
        return ("performance_and_agent", "routing")
    if any(tok in note for tok in ("个人背景", "项目内容", "上下文", "记忆", "资料库")):
        return ("context_and_rag", "rag")
    if route.startswith("/library"):
        return ("product_feature_or_ux", "feedback")
    return ("agent_quality", "prompt")


def feedback_priority_score(item: Mapping[str, Any], *, now_utc: datetime) -> float:
    kind = str(item.get("source_kind") or "").strip().lower()
    base = 3.5 if kind == "global_feedback" else (2.5 if kind == "exam_ambiguity" else 2.2)
    note = str(item.get("note") or "").strip()
    detail_boost = 1.3 if len(note) >= 40 else (1.15 if note else 0.8)
    dt = parse_iso_dt(item.get("created_at"))
    recency_boost = 1.35 if (dt is not None and (now_utc - dt) <= timedelta(hours=48)) else 1.0
    return round(base * detail_boost * recency_boost, 2)


def classify_ship_track(
    *,
    source: str,
    domain: str,
    verdict_class: str = "",
    suggested_track: str = "",
) -> dict[str, Any]:
    """Split actionable work cleanly into Track A (deterministic auto-merge) vs Track B (AI quality + human gate)."""
    is_track_a = (
        source == "system_error"
        or verdict_class in {"REAL_BUG_CANDIDATE", "TOOL_RUNTIME_BUG", "TOOL_CONTRACT_FRICTION"}
        or (source == "user_feedback" and suggested_track == "product_bug_or_ux")
    )
    if is_track_a:
        return {
            "track": "track_a_bugfix",
            "gate_type": "bugfix_gate",
            "auto_merge_eligible": True,
            "requires_human_signoff": False,
        }
    return {
        "track": "track_b_ai_quality",
        "gate_type": "real_llm_holdout_gate",
        "auto_merge_eligible": False,
        "requires_human_signoff": True,
    }
