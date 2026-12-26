"""TraceSpan-backed Tool Call Reliability aggregator for the RSI pull bundle (zero new tables)."""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.context import release_sha_matches
from app.models.trace import Trace, TraceSpan
from app.models.workspace import Workspace
from app.platform.security.chat_secret_guard import SECRET_ERROR_CODES, redact_telemetry_text

# Expected policy/security/offline/quota/cancel fail-closed blocks: NEVER treat as tool bugs.
EXPECTED_GUARD_ERROR_CODES: frozenset[str] = frozenset({
    "DEVICE_OFFLINE",
    "DEVICE_REQUIRED",
    "DEVICE_CAPABILITY_REQUIRED",
    "SOURCE_DISCLOSURE_NOT_AUTHORIZED",
    "PATH_NOT_AUTHORIZED",
    "DIRECTORY_NOT_AUTHORIZED",
    "UNSAFE_COMMAND_BLOCKED",
    "UNSAFE_PATH_BLOCKED",
    "COMMAND_NOT_ALLOWED",
    "DEMO_READ_ONLY",
    "READONLY_FIELD",
    "PACK_FORBIDDEN",
    "OWNER_ONLY",
    "QUOTA_EXHAUSTED",
    "DAILY_MOCK_LIMIT_REACHED",
    "SESSION_READONLY",
    "SESSION_READONLY_LOCKED",
    "SECRET_FORM_REQUIRED",
    "RAW_SECRET_REJECTED",
    "READONLY_RELAX_CONFIRMATION_REQUIRED",
    "MISSING_CONFIRM_PHRASE",
    "BYOK_KEY_REQUIRED",
    "POLICY_DENY",
    "UNAUTHORIZED_NAVIGATE_TARGET",
    "NO_CODE_SOURCE",
    "WEB_SEARCH_RATE_LIMITED",
    "WEB_SEARCH_DAILY_QUOTA_EXCEEDED",
    "WEB_SEARCH_QUOTA_OR_AUTH_FAILED",
    "TURN_CANCELLED",
    "BUDGET_EXHAUSTED",
    "DAILY_BUDGET_EXHAUSTED",
    "SOURCE_ANALYSIS_LOCAL_ONLY",
})

# Schema, parameter, discovery, or validation friction: typically fixed in tool contracts/schemas/hints.
CONTRACT_FRICTION_ERROR_CODES: frozenset[str] = frozenset({
    "INVALID_WORKFLOW_PARAMS",
    "INVALID_OP_PARAMS",
    "INVALID_TOOL_ARGUMENTS",
    "MALFORMED_JSON_ARGUMENTS",
    "INVALID_ARGUMENT_TYPE",
    "INVALID_SETTING_VALUE",
    "UNKNOWN_SETTING_PATH",
    "UNKNOWN_WORKFLOW",
    "UNKNOWN_WORKFLOW_ACTION",
    "UNKNOWN_RESOURCE_KIND",
    "UNKNOWN_RESOURCE_OP",
    "UNKNOWN_OR_FORBIDDEN_TOOL",
    "UNKNOWN_SKILL",
    "INVALID_NAVIGATE_TARGET",
    "INVALID_VISUAL_SPEC",
    "INVALID_VISUAL_SCHEMA",
    "VISUAL_SCHEMA_RETRY_EXHAUSTED",
    "UNKNOWN_VISUAL_KIND",
    "VISUAL_VALIDATION_FAILED",
    "DISALLOWED_READONLY_COMMAND",
    "INVALID_CAPABILITY_SCOPE",
    "INVALID_CODE_PATH",
    "INVALID_SANDBOX_SPEC",
    "RESOURCE_NOT_FOUND",
    "SCAN_JOB_ID_REQUIRED",
})

# Execution crashes, timeouts, or broken bridges: route to Mode C bugfix (Red -> Green).
RUNTIME_BUG_ERROR_CODES: frozenset[str] = frozenset({
    "TOOL_EXECUTION_FAILED",
    "TOOL_TIMEOUT",
    "WALL_TIME_EXHAUSTED",
    "CODE_BRIDGE_INVALID_RESPONSE",
    "CODE_BRIDGE_ERROR",
    "EDGE_RPC_ERROR",
    "DEVICE_MAILBOX_UNAVAILABLE",
    "DEVICE_TASK_ENQUEUE_FAILED",
    "WEB_SEARCH_PROVIDER_FAILED",
    "EVIDENCE_FINALIZE_FAILED",
    "INVALID_DEEP_RESEARCH_JSON",
    "EDGE_RPC_TIMEOUT",
})

# ReAct loop / repeat caps: route to ReAct/prompt tuning.
LOOP_BUDGET_ERROR_CODES: frozenset[str] = frozenset({
    "TOOL_CALL_BUDGET_EXHAUSTED",
    "TOOL_REPEAT_CAP_REACHED",
    "WEB_SEARCH_TURN_CAP_REACHED",
})

_OK_TOOL_STATUSES = frozenset({"ok", "rendered", "pending_approval", "applied"})
_NON_ERROR_FALSE_OK_STATUSES = frozenset({"pending_approval", "queued", "deferred", "degraded_no_llm"})


def _is_span_error(span_status: str | None, det: Mapping[str, Any]) -> bool:
    t_st = str(det.get("tool_status") or "").strip().lower()
    return (
        span_status == TraceSpan.STATUS_ERROR
        or t_st in ("error", "failed", "evaluation_failed", "unknown")
        or (det.get("ok") is False and t_st not in _NON_ERROR_FALSE_OK_STATUSES)
    )


def classify_tool_error_code(error_code: str | None) -> str:
    """Classify a tool error code into expected_guard | contract_friction | runtime_bug | loop_budget | unknown."""
    norm = str(error_code or "").strip().upper()
    if not norm:
        return "unknown"
    if norm in EXPECTED_GUARD_ERROR_CODES:
        return "expected_guard"
    if norm in CONTRACT_FRICTION_ERROR_CODES:
        return "contract_friction"
    if norm in RUNTIME_BUG_ERROR_CODES:
        return "runtime_bug"
    if norm in LOOP_BUDGET_ERROR_CODES:
        return "loop_budget"
    return "unknown"


def compute_tool_error_fingerprint(
    tool_target: str,
    error_code: str | None,
    validation_fields: Sequence[str] = (),
) -> str:
    """Compute a release-independent `tool:<16-hex>` fingerprint for ledger cooldown & regression tracking."""
    norm_target = str(tool_target or "unknown").strip().lower()[:120]
    norm_code = str(error_code or "TOOL_ERROR").strip().upper()[:64]
    norm_fields = sorted({str(f).strip().lower()[:64] for f in validation_fields if str(f).strip()})[:6]
    raw = f"{norm_target}|{norm_code}|{','.join(norm_fields)}"
    return "tool:" + hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    norm = _to_utc(dt)
    return norm.isoformat() if norm is not None else None


def _rate_pct(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(100.0 * numerator / denominator, 1)


async def collect_tool_call_clusters(
    session: AsyncSession,
    *,
    cutoff: datetime,
    limit: int = 50,
    current_sha: str | None = None,
    max_spans: int = 5000,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Aggregate non-eval `TraceSpan(span_kind='TOOL')` into reliability stats & deduplicated error clusters."""
    utc_cutoff = _to_utc(cutoff) or datetime.now(timezone.utc)
    rows = (
        await session.execute(
            select(
                TraceSpan,
                Trace.workspace_id,
                Trace.release_sha,
                Trace.started_at,
                Trace.short_code,
                Trace.trigger_ref,
            )
            .join(Trace, TraceSpan.trace_id == Trace.id)
            .join(Workspace, Trace.workspace_id == Workspace.id)
            .where(
                Trace.is_eval.is_(False),
                Workspace.is_eval.is_(False),
                Trace.started_at >= utc_cutoff,
                or_(TraceSpan.span_kind == "TOOL", TraceSpan.name.like("tool.%")),
            )
            .order_by(TraceSpan.id.desc())
            .limit(max(1, int(max_spans)))
        )
    ).all()

    if not rows:
        return [], {
            "total_calls": 0,
            "total_errors": 0,
            "actionable_errors": 0,
            "expected_guard_blocks": 0,
            "self_healed_errors": 0,
            "raw_first_pass_rate": None,
            "actionable_first_pass_rate": None,
            "by_error_family": {},
            "top_failing_targets": [],
        }

    # Backfill model names from sibling LLM spans for historical TOOL spans that lacked `detail.model`.
    trace_ids_needing_model: set[int] = set()
    for span, *_rest in rows:
        det = span.detail if isinstance(span.detail, Mapping) else {}
        if not det.get("model"):
            trace_ids_needing_model.add(int(span.trace_id))

    fallback_trace_models: dict[int, str] = {}
    if trace_ids_needing_model:
        llm_rows = (
            await session.execute(
                select(TraceSpan.trace_id, TraceSpan.detail)
                .where(
                    TraceSpan.trace_id.in_(sorted(trace_ids_needing_model, reverse=True)[:500]),
                    TraceSpan.span_kind == "LLM",
                )
                .order_by(TraceSpan.id.desc())
            )
        ).all()
        for tid, ldet in llm_rows:
            if int(tid) in fallback_trace_models:
                continue
            if isinstance(ldet, Mapping) and ldet.get("model"):
                fallback_trace_models[int(tid)] = str(ldet["model"])[:120]

    # Pre-group spans chronologically per trace to infer `tool_self_healed` on historical spans.
    spans_by_trace: dict[int, list[TraceSpan]] = defaultdict(list)
    for span, *_rest in rows:
        spans_by_trace[int(span.trace_id)].append(span)
    inferred_healed: dict[int, bool] = {}
    for trace_spans in spans_by_trace.values():
        trace_spans.sort(key=lambda s: int(s.id or 0))
        for idx, sp in enumerate(trace_spans):
            det = sp.detail if isinstance(sp.detail, Mapping) else {}
            is_err = _is_span_error(sp.status, det)
            if not is_err:
                continue
            explicit = det.get("tool_self_healed")
            if isinstance(explicit, bool):
                inferred_healed[int(sp.id)] = explicit
                continue
            t_name = str(det.get("tool_name") or sp.name.removeprefix("tool.") or "unknown")
            t_target = str(det.get("tool_target") or t_name)
            healed = False
            for later in trace_spans[idx + 1:]:
                ldet = later.detail if isinstance(later.detail, Mapping) else {}
                l_status = str(ldet.get("tool_status") or "").strip().lower()
                l_ok = (l_status in _OK_TOOL_STATUSES) or (not l_status and later.status == TraceSpan.STATUS_OK)
                if not l_ok:
                    continue
                l_name = str(ldet.get("tool_name") or later.name.removeprefix("tool.") or "unknown")
                l_target = str(ldet.get("tool_target") or l_name)
                both_sub = (":" in t_target) and (":" in l_target)
                if (l_target == t_target) if both_sub else (l_target == t_target or l_name == t_name):
                    healed = True
                    break
            inferred_healed[int(sp.id)] = healed

    total_calls = 0
    total_errors = 0
    actionable_errors = 0
    expected_guard_blocks = 0
    self_healed_errors = 0
    family_counter: Counter[str] = Counter()

    target_totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"calls": 0, "errors": 0, "actionable_errors": 0, "expected_guard_blocks": 0}
    )
    target_model_totals: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: {"calls": 0, "errors": 0, "actionable_errors": 0}
    )
    clusters: dict[str, dict[str, Any]] = {}

    for span, ws_id, release_sha, trace_started, trace_code, trigger_ref in rows:
        det = span.detail if isinstance(span.detail, Mapping) else {}
        t_name = str(det.get("tool_name") or span.name.removeprefix("tool.") or "unknown")[:64]
        t_target = str(det.get("tool_target") or t_name)[:120]
        model = str(det.get("model") or fallback_trace_models.get(int(span.trace_id)) or "unknown")[:120]
        is_err = _is_span_error(span.status, det)

        total_calls += 1
        tt = target_totals[t_target]
        tt["calls"] += 1
        tm = target_model_totals[(t_target, model)]
        tm["calls"] += 1

        if not is_err:
            continue

        err_code = str(det.get("error_code") or "TOOL_ERROR").strip().upper()[:64]
        err_family = classify_tool_error_code(err_code)
        raw_vf = det.get("validation_fields")
        v_fields = (
            sorted({str(f).strip()[:64] for f in raw_vf if str(f).strip()})[:6]
            if isinstance(raw_vf, Sequence) and not isinstance(raw_vf, (str, bytes))
            else []
        )
        healed = bool(inferred_healed.get(int(span.id), False))

        total_errors += 1
        tt["errors"] += 1
        tm["errors"] += 1
        family_counter[err_family] += 1
        if err_family == "expected_guard":
            expected_guard_blocks += 1
            tt["expected_guard_blocks"] += 1
        else:
            actionable_errors += 1
            tt["actionable_errors"] += 1
            tm["actionable_errors"] += 1
        if healed:
            self_healed_errors += 1

        fp = compute_tool_error_fingerprint(t_target, err_code, v_fields)
        ts_dt = _to_utc(span.started_at or trace_started)
        entry = clusters.get(fp)
        if entry is None:
            entry = {
                "fingerprint": fp,
                "tool_name": t_name,
                "tool_target": t_target,
                "error_code": err_code,
                "error_family": err_family,
                "validation_fields": v_fields,
                "occurrence_count": 0,
                "self_healed_count": 0,
                "_elapsed_sum": 0,
                "_workspace_ids": set(),
                "_trace_ids": set(),
                "_model_errors": Counter(),
                "_first_dt": ts_dt,
                "_last_dt": ts_dt,
                "release_shas": [],
                "first_seen_at": _iso(ts_dt),
                "last_seen_at": _iso(ts_dt),
                "sample_trace_codes": [],
                "sample_trigger_refs": [],
                "sample_arguments_preview": None,
                "sample_result_preview": None,
            }
            clusters[fp] = entry

        entry["occurrence_count"] += 1
        if healed:
            entry["self_healed_count"] += 1
        entry["_elapsed_sum"] += max(0, int(span.duration_ms or 0))
        if isinstance(ws_id, int):
            entry["_workspace_ids"].add(ws_id)
        entry["_trace_ids"].add(int(span.trace_id))
        entry["_model_errors"][model] += 1
        if release_sha and release_sha not in entry["release_shas"]:
            entry["release_shas"].append(str(release_sha))
        if ts_dt is not None:
            if entry["_first_dt"] is None or ts_dt < entry["_first_dt"]:
                entry["_first_dt"] = ts_dt
                entry["first_seen_at"] = ts_dt.isoformat()
            if entry["_last_dt"] is None or ts_dt > entry["_last_dt"]:
                entry["_last_dt"] = ts_dt
                entry["last_seen_at"] = ts_dt.isoformat()
        if trace_code and trace_code not in entry["sample_trace_codes"] and len(entry["sample_trace_codes"]) < 5:
            entry["sample_trace_codes"].append(str(trace_code))
        if trigger_ref and trigger_ref not in entry["sample_trigger_refs"] and len(entry["sample_trigger_refs"]) < 5:
            entry["sample_trigger_refs"].append(str(trigger_ref))
        if err_code not in SECRET_ERROR_CODES:
            if not entry["sample_arguments_preview"] and det.get("arguments_preview"):
                entry["sample_arguments_preview"] = redact_telemetry_text(det["arguments_preview"], max_len=180) or None
            if not entry["sample_result_preview"] and det.get("result_preview"):
                entry["sample_result_preview"] = redact_telemetry_text(det["result_preview"], max_len=240) or None

    out_clusters: list[dict[str, Any]] = []
    for entry in clusters.values():
        t_target = entry["tool_target"]
        tt = target_totals[t_target]
        occ = entry["occurrence_count"]
        ws_set = entry.pop("_workspace_ids")
        trace_set = entry.pop("_trace_ids")
        model_errs: Counter[str] = entry.pop("_model_errors")
        elapsed_sum = entry.pop("_elapsed_sum")
        entry.pop("_first_dt", None)
        entry.pop("_last_dt", None)

        # Include every observed model on this tool_target (even 0-error models) for cross-model drift detection.
        target_models_list: list[dict[str, Any]] = []
        for (tgt, m_name), m_stat in target_model_totals.items():
            if tgt != t_target:
                continue
            m_calls = m_stat["calls"]
            m_act = m_stat["actionable_errors"]
            target_models_list.append({
                "model": m_name,
                "cluster_errors": int(model_errs.get(m_name, 0)),
                "target_calls": m_calls,
                "target_errors": m_stat["errors"],
                "target_actionable_errors": m_act,
                "target_first_pass_rate": _rate_pct(m_calls - m_act, m_calls),
            })
        target_models_list.sort(key=lambda m: (-m["cluster_errors"], -m["target_calls"], m["model"]))

        shas = entry["release_shas"]
        entry["target_total_calls"] = tt["calls"]
        entry["cluster_error_rate"] = _rate_pct(occ, tt["calls"]) or 0.0
        entry["target_first_pass_rate"] = _rate_pct(tt["calls"] - tt["actionable_errors"], tt["calls"])
        entry["self_heal_rate"] = _rate_pct(entry["self_healed_count"], occ) or 0.0
        entry["avg_elapsed_ms"] = int(round(elapsed_sum / occ)) if occ else 0
        entry["affected_workspace_count"] = len(ws_set)
        entry["affected_trace_count"] = len(trace_set)
        entry["models"] = target_models_list[:10]
        entry["seen_on_current_release"] = True if (not current_sha or not shas) else release_sha_matches(current_sha, shas)
        out_clusters.append(entry)

    out_clusters.sort(
        key=lambda c: (
            -int(bool(c.get("seen_on_current_release"))),
            -int(c.get("error_family") != "expected_guard"),
            -int(c.get("affected_workspace_count") or 0),
            -int(c.get("occurrence_count") or 0),
            str(c.get("fingerprint") or ""),
        )
    )

    top_failing_targets = [
        {
            "tool_target": tgt,
            "calls": st["calls"],
            "errors": st["errors"],
            "actionable_errors": st["actionable_errors"],
            "expected_guard_blocks": st["expected_guard_blocks"],
            "first_pass_rate": _rate_pct(st["calls"] - st["actionable_errors"], st["calls"]),
        }
        for tgt, st in target_totals.items()
        if st["actionable_errors"] > 0
    ]
    top_failing_targets.sort(
        key=lambda x: (
            -x["actionable_errors"],
            100.0 if x["first_pass_rate"] is None else float(x["first_pass_rate"]),
            x["tool_target"],
        )
    )

    summary = {
        "total_calls": total_calls,
        "total_errors": total_errors,
        "actionable_errors": actionable_errors,
        "expected_guard_blocks": expected_guard_blocks,
        "self_healed_errors": self_healed_errors,
        "raw_first_pass_rate": _rate_pct(total_calls - total_errors, total_calls),
        "actionable_first_pass_rate": _rate_pct(total_calls - actionable_errors, total_calls),
        "by_error_family": dict(family_counter),
        "top_failing_targets": top_failing_targets[:10],
    }
    capped = max(1, min(int(limit), 100))
    return out_clusters[:capped], summary


async def summarize_tool_spans_for_cohort(
    session: AsyncSession,
    *,
    since: datetime,
    experiment_id: int | None = None,
    variant: str | None = None,
    release_sha: str | None = None,
    max_spans: int = 4000,
) -> dict[str, Any]:
    """Summarize actionable tool-call error rates for a Tier 1 experiment variant or Tier 2 release SHA."""
    empty = {
        "tool_calls": 0,
        "tool_errors": 0,
        "tool_actionable_errors": 0,
        "tool_expected_guard_blocks": 0,
        "tool_actionable_error_rate_pct": None,
        "tool_actionable_first_pass_rate_pct": None,
    }
    if experiment_id is None and not (release_sha and str(release_sha).strip()):
        return empty
    utc_since = _to_utc(since) or datetime.now(timezone.utc)
    conds = [
        Trace.is_eval.is_(False),
        Workspace.is_eval.is_(False),
        Trace.started_at >= utc_since,
        or_(TraceSpan.span_kind == "TOOL", TraceSpan.name.like("tool.%")),
    ]
    if experiment_id is not None:
        conds.append(Trace.experiment_id == int(experiment_id))
        if variant is not None:
            conds.append(Trace.variant == str(variant))
    else:
        conds.append(Trace.release_sha == str(release_sha).strip())

    rows = (
        await session.execute(
            select(TraceSpan.status, TraceSpan.detail)
            .join(Trace, TraceSpan.trace_id == Trace.id)
            .join(Workspace, Trace.workspace_id == Workspace.id)
            .where(*conds)
            .order_by(TraceSpan.id.desc())
            .limit(max(1, int(max_spans)))
        )
    ).all()
    if not rows:
        return empty

    total_calls = 0
    total_errors = 0
    actionable_errors = 0
    expected_guards = 0
    for status, det in rows:
        d = det if isinstance(det, Mapping) else {}
        total_calls += 1
        is_err = _is_span_error(status, d)
        if not is_err:
            continue
        total_errors += 1
        if classify_tool_error_code(d.get("error_code")) == "expected_guard":
            expected_guards += 1
        else:
            actionable_errors += 1

    return {
        "tool_calls": total_calls,
        "tool_errors": total_errors,
        "tool_actionable_errors": actionable_errors,
        "tool_expected_guard_blocks": expected_guards,
        "tool_actionable_error_rate_pct": _rate_pct(actionable_errors, total_calls),
        "tool_actionable_first_pass_rate_pct": _rate_pct(total_calls - actionable_errors, total_calls),
    }


__all__ = [
    "CONTRACT_FRICTION_ERROR_CODES",
    "EXPECTED_GUARD_ERROR_CODES",
    "LOOP_BUDGET_ERROR_CODES",
    "RUNTIME_BUG_ERROR_CODES",
    "classify_tool_error_code",
    "collect_tool_call_clusters",
    "compute_tool_error_fingerprint",
    "summarize_tool_spans_for_cohort",
]
