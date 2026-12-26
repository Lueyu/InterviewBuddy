"""Layer 2 per-track triage evaluators (system errors, tool reliability, user feedback, online judge bad cases)."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from scripts.rsi.classifiers import (
    _TERMINAL_FEEDBACK_DB_STATUSES,
    case_severity_weight,
    classify_error_cluster,
    classify_tool_call_cluster,
    classify_user_feedback_item,
    error_cluster_priority,
    feedback_priority_score,
    infer_domain,
    tool_cluster_priority,
)
from scripts.rsi.client import parse_iso_dt, redact_obj, redact_text, safe_float, safe_int
from scripts.rsi.ledger import retrieve_domain_history
from scripts.rsi.signals import (
    synthesize_error_clusters_from_bad_cases,
    synthesize_tool_clusters_from_bad_cases,
    synthesize_user_feedback_from_bundle,
)


_PRIOR_RELEASE_GRACE_HOURS = 72
_INFRA_DIAG_CATEGORIES = frozenset({"api_error", "client_error", "online_eval", "edge_daemon", "podcast", "voice_mock"})


def _sort_dt_key(raw_ts: Any) -> float:
    dt = parse_iso_dt(raw_ts)
    return dt.timestamp() if dt is not None else 0.0


def _is_recent_unfixed_prior(
    cluster: Mapping[str, Any],
    fp_state: Mapping[str, Any] | None,
    *,
    now_utc: datetime,
) -> bool:
    last_dt = parse_iso_dt(cluster.get("last_seen_at"))
    if last_dt is None or (now_utc - last_dt) > timedelta(hours=_PRIOR_RELEASE_GRACE_HOURS):
        return False
    if fp_state and fp_state.get("in_cooldown"):
        return False
    if fp_state and fp_state.get("last_keep_ts"):
        keep_dt = parse_iso_dt(fp_state.get("last_keep_ts"))
        if keep_dt is not None and last_dt <= keep_dt:
            return False
    return True


def run_error_triage(
    bundle: Mapping[str, Any],
    *,
    fp_states: Mapping[str, Mapping[str, Any]],
    top_k: int = 5,
    include_noise: bool = False,
) -> dict[str, Any]:
    """Filter noise, check fingerprint cooldown/fixes, and rank real engineering bug candidates."""
    current_sha = str(bundle.get("current_release_sha") or "").strip() or None
    raw_clusters = bundle.get("error_clusters")
    bad_cases = bundle.get("bad_cases") if isinstance(bundle.get("bad_cases"), list) else []
    clusters = (
        [c for c in raw_clusters if isinstance(c, Mapping)]
        if (isinstance(raw_clusters, list) and raw_clusters)
        else synthesize_error_clusters_from_bad_cases(bad_cases, current_release_sha=current_sha)
    )
    now_utc = parse_iso_dt(bundle.get("pulled_at")) or datetime.now(timezone.utc)

    real_bugs: list[dict[str, Any]] = []
    needs_investigation: list[dict[str, Any]] = []
    filtered_noise: list[dict[str, Any]] = []
    stale_release: list[dict[str, Any]] = []
    recent_prior_release: list[dict[str, Any]] = []
    already_fixed: list[dict[str, Any]] = []
    skipped_cooldown: list[dict[str, Any]] = []

    for cluster in clusters:
        fp = str(cluster.get("fingerprint") or "").strip()
        cls = classify_error_cluster(cluster, current_release_sha=current_sha)
        score = error_cluster_priority(cluster, now_utc=now_utc)
        fp_state = fp_states.get(fp)
        enriched = redact_obj({
            **dict(cluster),
            "verdict_class": cls["verdict_class"],
            "classification_reason": cls["reason"],
            "priority_score": score,
            "ledger_state": fp_state,
        })
        if cls["verdict_class"] == "STALE_RELEASE":
            stale_release.append(enriched)
            if _is_recent_unfixed_prior(cluster, fp_state, now_utc=now_utc):
                prior_cls = classify_error_cluster({**dict(cluster), "seen_on_current_release": True}, current_release_sha=None)
                if prior_cls["verdict_class"] == "REAL_BUG_CANDIDATE":
                    recent_prior_release.append({**enriched, "prior_verdict_class": "REAL_BUG_CANDIDATE", "prior_reason": prior_cls["reason"]})
            continue
        if cls["verdict_class"] in {"LIKELY_NOISE_EXTERNAL", "LIKELY_NOISE_USER_CONFIG"}:
            filtered_noise.append(enriched)
            continue
        if fp_state and fp_state.get("in_cooldown"):
            skipped_cooldown.append(enriched)
            continue
        if fp_state and fp_state.get("last_keep_ts"):
            keep_dt = parse_iso_dt(fp_state.get("last_keep_ts"))
            last_dt = parse_iso_dt(cluster.get("last_seen_at"))
            if keep_dt is not None and (last_dt is None or last_dt <= keep_dt):
                already_fixed.append(enriched)
                continue
            enriched["is_regression_after_fix"] = True
            enriched["priority_score"] = round(score * 1.5, 2)

        if cls["verdict_class"] == "REAL_BUG_CANDIDATE":
            enriched["target_domain"] = "bugfix"
            enriched["recommended_tier"] = "tier2_bugfix"
            enriched["single_variable_hypothesis"] = redact_text(
                f"Fix real `{cluster.get('category')}` bug `{cluster.get('error_code')}` "
                f"(fp={fp}, {safe_int(cluster.get('occurrence_count'), 1)}x across "
                f"{safe_int(cluster.get('affected_workspace_count'), 0)} workspaces) with Red->Green regression test.",
                max_len=360,
            )
            real_bugs.append(enriched)
        else:
            needs_investigation.append(enriched)

    real_bugs.sort(key=lambda x: (-safe_float(x["priority_score"]), -safe_int(x.get("occurrence_count"), 1), str(x.get("fingerprint") or "")))
    needs_investigation.sort(key=lambda x: (-safe_float(x["priority_score"]), str(x.get("fingerprint") or "")))
    recent_prior_release.sort(key=lambda x: (-safe_float(x["priority_score"]), -safe_int(x.get("occurrence_count"), 1), str(x.get("fingerprint") or "")))
    noise_by_class = Counter(str(item.get("verdict_class") or "") for item in filtered_noise)

    return {
        "total_clusters": len(clusters),
        "current_release_sha": current_sha,
        "real_bug_count": len(real_bugs),
        "needs_investigation_count": len(needs_investigation),
        "filtered_noise_count": len(filtered_noise),
        "filtered_noise_by_class": dict(noise_by_class),
        "stale_release_count": len(stale_release),
        "recent_prior_release_count": len(recent_prior_release),
        "already_fixed_count": len(already_fixed),
        "skipped_cooldown_count": len(skipped_cooldown),
        "real_bugs": real_bugs[: max(1, safe_int(top_k, 5))],
        "needs_investigation": needs_investigation[: max(1, safe_int(top_k, 5))],
        "recent_prior_release": recent_prior_release[: max(1, safe_int(top_k, 5))],
        "skipped_by_cooldown": skipped_cooldown,
        "already_fixed": already_fixed,
        "stale_release": stale_release[:10],
        "filtered_noise": filtered_noise if include_noise else filtered_noise[:10],
    }


def run_tool_triage(
    bundle: Mapping[str, Any],
    *,
    fp_states: Mapping[str, Mapping[str, Any]],
    top_k: int = 5,
    include_expected: bool = False,
) -> dict[str, Any]:
    """Filter expected policy/offline guards, enforce fingerprint cooldowns, and rank actionable tool issues."""
    current_sha = str(bundle.get("current_release_sha") or "").strip() or None
    raw_clusters = bundle.get("tool_call_clusters")
    bad_cases = bundle.get("bad_cases") if isinstance(bundle.get("bad_cases"), list) else []
    clusters = (
        [c for c in raw_clusters if isinstance(c, Mapping)]
        if ("tool_call_clusters" in bundle and isinstance(raw_clusters, list))
        else synthesize_tool_clusters_from_bad_cases(bad_cases, current_release_sha=current_sha)
    )
    now_utc = parse_iso_dt(bundle.get("pulled_at")) or datetime.now(timezone.utc)

    actionable: list[dict[str, Any]] = []
    needs_investigation: list[dict[str, Any]] = []
    expected_guards: list[dict[str, Any]] = []
    stale_release: list[dict[str, Any]] = []
    recent_prior_release: list[dict[str, Any]] = []
    already_fixed: list[dict[str, Any]] = []
    skipped_cooldown: list[dict[str, Any]] = []

    for cluster in clusters:
        fp = str(cluster.get("fingerprint") or "").strip()
        cls = classify_tool_call_cluster(cluster, current_release_sha=current_sha)
        v_cls = str(cls["verdict_class"])
        score = tool_cluster_priority(cluster, verdict_class=v_cls, now_utc=now_utc)
        fp_state = fp_states.get(fp)
        enriched: dict[str, Any] = redact_obj({
            **dict(cluster),
            "verdict_class": v_cls,
            "classification_reason": cls["reason"],
            "priority_score": score,
            "ledger_state": fp_state,
        })
        if str(cluster.get("error_code") or "").strip().upper() in {"RAW_SECRET_REJECTED", "SECRET_FORM_REQUIRED"}:
            enriched.pop("sample_arguments_preview", None)
            enriched.pop("sample_result_preview", None)
        if cls.get("drifting_models"):
            enriched["drifting_models"] = cls["drifting_models"]
            enriched["healthy_reference_models"] = cls.get("healthy_reference_models") or []

        if v_cls == "STALE_RELEASE":
            stale_release.append(enriched)
            if _is_recent_unfixed_prior(cluster, fp_state, now_utc=now_utc):
                prior_cls = classify_tool_call_cluster({**dict(cluster), "seen_on_current_release": True}, current_release_sha=None)
                if prior_cls.get("actionable"):
                    p_cls = str(prior_cls["verdict_class"])
                    p_score = tool_cluster_priority(cluster, verdict_class=p_cls, now_utc=now_utc)
                    recent_prior_release.append({
                        **enriched,
                        "prior_verdict_class": p_cls,
                        "prior_reason": prior_cls["reason"],
                        "priority_score": p_score,
                    })
            continue
        if v_cls == "EXPECTED_GUARD_BLOCK":
            expected_guards.append(enriched)
            continue
        if fp_state and fp_state.get("in_cooldown"):
            skipped_cooldown.append(enriched)
            continue
        if fp_state and fp_state.get("last_keep_ts"):
            keep_dt = parse_iso_dt(fp_state.get("last_keep_ts"))
            last_dt = parse_iso_dt(cluster.get("last_seen_at"))
            if keep_dt is not None and (last_dt is None or last_dt <= keep_dt):
                already_fixed.append(enriched)
                continue
            enriched["is_regression_after_fix"] = True
            enriched["priority_score"] = round(score * 1.5, 2)

        if cls.get("actionable"):
            dom = str(cls.get("target_domain") or "workflow")
            tier = str(cls.get("recommended_tier") or "tier2_release")
            enriched["target_domain"] = dom
            enriched["recommended_tier"] = tier
            raw_fields = cluster.get("validation_fields")
            fields = [str(f) for f in raw_fields if str(f).strip()] if isinstance(raw_fields, (list, tuple)) else []
            field_suffix = f" fields={fields}" if fields else ""
            enriched["single_variable_hypothesis"] = redact_text(
                f"[{v_cls}] Fix `{cluster.get('tool_target')}` `{cluster.get('error_code')}`{field_suffix} "
                f"(fp={fp}, {safe_int(cluster.get('occurrence_count'), 1)}x, first_pass={cluster.get('target_first_pass_rate')}%)",
                max_len=360,
            )
            actionable.append(enriched)
        else:
            needs_investigation.append(enriched)

    actionable.sort(key=lambda x: (-safe_float(x["priority_score"]), -safe_int(x.get("occurrence_count"), 1), str(x.get("fingerprint") or "")))
    needs_investigation.sort(key=lambda x: (-safe_float(x["priority_score"]), str(x.get("fingerprint") or "")))
    recent_prior_release.sort(key=lambda x: (-safe_float(x["priority_score"]), -safe_int(x.get("occurrence_count"), 1), str(x.get("fingerprint") or "")))
    by_class = Counter(str(item.get("verdict_class") or "") for item in actionable)

    raw_tool_sum = bundle.get("tool_reliability_summary")
    return {
        "total_clusters": len(clusters),
        "current_release_sha": current_sha,
        "tool_reliability_summary": dict(raw_tool_sum) if isinstance(raw_tool_sum, Mapping) else {},
        "actionable_count": len(actionable),
        "actionable_by_class": dict(by_class),
        "needs_investigation_count": len(needs_investigation),
        "expected_guard_count": len(expected_guards),
        "stale_release_count": len(stale_release),
        "recent_prior_release_count": len(recent_prior_release),
        "already_fixed_count": len(already_fixed),
        "skipped_cooldown_count": len(skipped_cooldown),
        "actionable_clusters": actionable[: max(1, safe_int(top_k, 5))],
        "needs_investigation": needs_investigation[: max(1, safe_int(top_k, 5))],
        "recent_prior_release": recent_prior_release[: max(1, safe_int(top_k, 5))],
        "skipped_by_cooldown": skipped_cooldown,
        "already_fixed": already_fixed,
        "stale_release": stale_release[:10],
        "expected_guard_blocks": expected_guards if include_expected else expected_guards[:10],
    }


def run_feedback_triage(
    bundle: Mapping[str, Any],
    *,
    fb_states: Mapping[str, Mapping[str, Any]],
    top_k: int = 10,
    include_resolved: bool = False,
) -> dict[str, Any]:
    """Incrementally triage user suggestions & chat feedback, skipping already-resolved items."""
    raw_items = bundle.get("user_feedback")
    items = (
        [dict(x) for x in raw_items if isinstance(x, Mapping)]
        if (isinstance(raw_items, list) and raw_items)
        else synthesize_user_feedback_from_bundle(bundle)
    )
    now_utc = parse_iso_dt(bundle.get("pulled_at")) or datetime.now(timezone.utc)

    deduped: dict[str, dict[str, Any]] = {}
    for item in items:
        if str(item.get("reason_tag") or "").strip().lower() == "eval_smoke_probe" or bool(item.get("is_eval", False)):
            continue
        fb_key = str(item.get("feedback_key") or "").strip()
        if not fb_key:
            snap_id, msg_id = item.get("snapshot_id"), item.get("message_id")
            fb_key = f"fb:snap:{snap_id}" if snap_id is not None else (f"fb:msg:{msg_id}" if msg_id is not None else "")
        if not fb_key:
            continue
        if fb_key not in deduped:
            deduped[fb_key] = dict(item)
            deduped[fb_key]["feedback_key"] = fb_key
            raw_ids = deduped[fb_key].get("all_snapshot_ids")
            all_ids = list(raw_ids) if isinstance(raw_ids, list) else []
            if deduped[fb_key].get("snapshot_id") is not None and deduped[fb_key]["snapshot_id"] not in all_ids:
                all_ids.insert(0, deduped[fb_key]["snapshot_id"])
            deduped[fb_key]["all_snapshot_ids"] = all_ids
        else:
            snap_id = item.get("snapshot_id")
            if snap_id is not None and snap_id not in deduped[fb_key]["all_snapshot_ids"]:
                deduped[fb_key]["all_snapshot_ids"].append(snap_id)

    pending: list[dict[str, Any]] = []
    already_resolved: list[dict[str, Any]] = []
    skipped_cooldown: list[dict[str, Any]] = []

    for item in deduped.values():
        fb_key = item["feedback_key"]
        fp = str(item.get("content_fingerprint") or "").strip()
        db_status = str(item.get("status") or "NEW").strip().upper()
        ledger_state = fb_states.get(fb_key) or (fb_states.get(f"fp:{fp}") if fp else None) or (fb_states.get(fp) if fp else None)

        track, dom = classify_user_feedback_item(item)
        score = feedback_priority_score(item, now_utc=now_utc)
        enriched = redact_obj({
            **item,
            "status": db_status,
            "suggested_track": track,
            "suggested_domain": dom,
            "priority_score": score,
            "ledger_state": ledger_state,
        })
        db_resolved = db_status in _TERMINAL_FEEDBACK_DB_STATUSES
        ledger_resolved = bool(ledger_state and ledger_state.get("resolved_in_ledger"))
        if ledger_resolved and not db_resolved and item.get("source_kind") == "chat_dislike":
            item_dt = parse_iso_dt(item.get("created_at"))
            keep_dt = parse_iso_dt(ledger_state.get("last_keep_ts") if ledger_state else None)
            if item_dt is not None and keep_dt is not None and item_dt > keep_dt:
                ledger_resolved = False
                enriched["reopened_after_fix"] = True

        if db_resolved or ledger_resolved:
            resolved_source = "both" if (db_resolved and ledger_resolved) else ("db" if db_resolved else "ledger")
            enriched["triage_status"] = "ALREADY_RESOLVED"
            enriched["resolved_source"] = resolved_source
            if not enriched.get("resolved_run_id") and ledger_state:
                enriched["resolved_run_id"] = ledger_state.get("last_keep_run_id")
            if not enriched.get("resolved_branch") and ledger_state:
                enriched["resolved_branch"] = ledger_state.get("last_keep_branch")
            already_resolved.append(enriched)
            continue

        if ledger_state and ledger_state.get("in_cooldown"):
            enriched["triage_status"] = "COOLDOWN"
            enriched["cooldown_reason"] = ledger_state.get("cooldown_reason")
            skipped_cooldown.append(enriched)
            continue

        enriched["triage_status"] = "PENDING"
        pending.append(enriched)

    pending.sort(key=lambda x: (-safe_float(x["priority_score"]), -safe_int(x.get("snapshot_id")), str(x.get("feedback_key") or "")))
    already_resolved.sort(key=lambda x: _sort_dt_key(x.get("resolved_at") or x.get("created_at")), reverse=True)

    return {
        "total_items": len(deduped),
        "pending_count": len(pending),
        "already_resolved_count": len(already_resolved),
        "skipped_cooldown_count": len(skipped_cooldown),
        "positive_goldens_count": len(bundle.get("positive_goldens") or []),
        "pending_feedback": pending[: max(1, safe_int(top_k, 10))],
        "already_resolved": already_resolved if include_resolved else already_resolved[:10],
        "skipped_cooldown": skipped_cooldown,
    }


def run_bad_case_triage(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]],
    domain_cooldowns: Mapping[str, str],
    err_triage: Mapping[str, Any],
    tool_triage: Mapping[str, Any],
    fb_triage: Mapping[str, Any],
    top_k: int = 3,
    distinct_domains: bool = False,
) -> dict[str, Any]:
    """Deterministic failure clustering -> Top-K single-variable candidate hypotheses (cooldown-aware)."""
    bad_cases = bundle.get("bad_cases") if isinstance(bundle.get("bad_cases"), list) else []
    clusters: dict[tuple[str, str], dict[str, Any]] = {}

    for bc in bad_cases:
        if not isinstance(bc, Mapping):
            continue
        if (
            str(bc.get("source") or "").strip().lower() == "system_diagnostic"
            and str(bc.get("outcome") or "").strip().lower() == "failed"
            and str(bc.get("category") or "").strip().lower() in _INFRA_DIAG_CATEGORIES
        ):
            continue
        dom = infer_domain(bc)
        tags = bc.get("failure_tags")
        first_tag = str(tags[0]) if isinstance(tags, list) and tags and str(tags[0]).strip() else ""
        label = first_tag or str(bc.get("error_code") or bc.get("reason_tag") or bc.get("category") or bc.get("target_kind") or "general")
        entry = clusters.setdefault(
            (dom, label),
            {
                "target_domain": dom,
                "failure_signature": redact_text(label, max_len=120),
                "count": 0,
                "weighted_score": 0.0,
                "sample_case_keys": [],
                "recommended_tier": "tier1_config" if dom in {"prompt", "react", "rag"} else "tier2_release",
            },
        )
        entry["count"] += 1
        entry["weighted_score"] = round(entry["weighted_score"] + case_severity_weight(bc), 2)
        ck = str(bc.get("case_key") or "")
        if ck and len(entry["sample_case_keys"]) < 5:
            entry["sample_case_keys"].append(ck)

    ranked = sorted(clusters.values(), key=lambda x: (-x["weighted_score"], -x["count"], x["target_domain"]))
    candidates: list[dict[str, Any]] = []
    skipped_cooldown: list[dict[str, Any]] = []
    seen_domains: set[str] = set()

    for item in ranked:
        dom = item["target_domain"]
        history = redact_obj(retrieve_domain_history(ledger_entries, dom, item["failure_signature"]))
        if dom in domain_cooldowns:
            skipped_cooldown.append(redact_obj({**item, "cooldown_reason": domain_cooldowns[dom], "historical_attempts": history}))
            continue
        if distinct_domains and dom in seen_domains:
            continue
        if len(candidates) < top_k:
            seen_domains.add(dom)
            candidates.append(redact_obj({
                **item,
                "historical_attempts": history,
                "single_variable_hypothesis": (
                    f"Address `{item['failure_signature']}` in `{dom}` domain "
                    f"({item['count']} observed bad cases) via one focused {item['recommended_tier']} change."
                ),
            }))

    raw_ux = bundle.get("ux_feedback")
    ux_items = [item for item in raw_ux if isinstance(item, Mapping)] if isinstance(raw_ux, list) else []
    if not ux_items:
        ux_items = [
            bc for bc in bad_cases
            if isinstance(bc, Mapping)
            and bc.get("source") == "user_feedback_down"
            and (str(bc.get("reason_tag") or "") in {"context_lost", "ux_friction"} or bool(str(bc.get("note") or "").strip()))
        ]
    ux_by_tag: dict[str, int] = {}
    for ux in ux_items:
        tag = str(ux.get("reason_tag") or "note_only")
        ux_by_tag[tag] = ux_by_tag.get(tag, 0) + 1

    raw_tool_sum = bundle.get("tool_reliability_summary")
    tool_sum = dict(raw_tool_sum) if isinstance(raw_tool_sum, Mapping) else {}
    raw_friction = bundle.get("ux_friction_counts")
    friction_counts = dict(raw_friction) if isinstance(raw_friction, Mapping) else {}
    return {
        "total_bad_cases": len(bad_cases),
        "cooldown_domains": dict(domain_cooldowns),
        "skipped_by_cooldown": skipped_cooldown,
        "top_candidates": candidates,
        "error_bugfix_summary": {
            "total_clusters": err_triage["total_clusters"],
            "real_bug_count": err_triage["real_bug_count"],
            "needs_investigation_count": err_triage["needs_investigation_count"],
            "filtered_noise_count": err_triage["filtered_noise_count"],
            "top_real_bugs": [
                {k: b.get(k) for k in ("fingerprint", "category", "error_code", "occurrence_count", "affected_workspace_count", "priority_score", "request_path")}
                for b in err_triage["real_bugs"]
            ],
        },
        "tool_reliability_summary": {
            "total_calls": tool_sum.get("total_calls", 0),
            "actionable_first_pass_rate": tool_sum.get("actionable_first_pass_rate"),
            "total_clusters": tool_triage["total_clusters"],
            "actionable_count": tool_triage["actionable_count"],
            "actionable_by_class": tool_triage["actionable_by_class"],
            "expected_guard_count": tool_triage["expected_guard_count"],
            "top_actionable_tools": [
                {
                    **{k: t.get(k) for k in ("fingerprint", "verdict_class", "tool_target", "error_code", "occurrence_count", "target_first_pass_rate", "self_heal_rate", "target_domain", "priority_score")},
                    "validation_fields": t.get("validation_fields") or [],
                }
                for t in tool_triage["actionable_clusters"][:5]
            ],
        },
        "user_feedback_summary": {
            "total_items": fb_triage["total_items"],
            "pending_count": fb_triage["pending_count"],
            "already_resolved_count": fb_triage["already_resolved_count"],
            "skipped_cooldown_count": fb_triage["skipped_cooldown_count"],
            "top_pending": [
                {
                    **{k: f.get(k) for k in ("feedback_key", "snapshot_id", "source_kind", "route", "suggested_track", "priority_score")},
                    "note": redact_text(str(f.get("note") or ""), max_len=240),
                }
                for f in fb_triage["pending_feedback"][:5]
            ],
        },
        "ux_feedback_dossier": {
            "count": len(ux_items),
            "by_reason_tag": ux_by_tag,
            "friction_counts": friction_counts,
            "positive_golden_count": len(bundle.get("positive_goldens") or []),
            "samples": [
                {"case_key": u.get("case_key"), "reason_tag": u.get("reason_tag"), "note": redact_text(str(u.get("note") or ""), max_len=240)}
                for u in ux_items[:10]
            ],
        },
    }
