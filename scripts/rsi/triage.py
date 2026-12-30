"""Layer 2: Unified Triage & Anti-Oscillation Engine across all 4 RSI signal tracks."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from scripts.rsi.classifiers import classify_ship_track, is_ai_quality_bad_case
from scripts.rsi.client import redact_text, safe_float, safe_int
from scripts.rsi.ledger import (
    compute_cooldown_domains,
    compute_feedback_ledger_state,
    compute_fingerprint_ledger_state,
)
from scripts.rsi.signals import ingest_pull_bundle
from scripts.rsi.triage_tracks import (
    run_bad_case_triage,
    run_error_triage,
    run_feedback_triage,
    run_tool_triage,
)


class TriageEngine:
    """Unified anti-oscillation triage across online_judge, tool_reliability, system_error, and user_feedback."""

    def __init__(
        self,
        ledger_entries: Sequence[Mapping[str, Any]] = (),
        *,
        daily_budget_cny: float = 200.0,
        spent_today_cny: float = 0.0,
    ) -> None:
        self.ledger_entries = list(ledger_entries)
        self.daily_budget_cny = safe_float(daily_budget_cny, 200.0)
        self.spent_today_cny = round(max(0.0, safe_float(spent_today_cny, 0.0)), 4)
        self.domain_cooldowns = compute_cooldown_domains(self.ledger_entries)
        self.fp_states = compute_fingerprint_ledger_state(self.ledger_entries)
        self.fb_states = compute_feedback_ledger_state(self.ledger_entries)

    def triage_errors(self, bundle: Mapping[str, Any], *, top_k: int = 5, include_noise: bool = False) -> dict[str, Any]:
        return run_error_triage(bundle, fp_states=self.fp_states, top_k=top_k, include_noise=include_noise)

    def triage_tools(self, bundle: Mapping[str, Any], *, top_k: int = 5, include_expected: bool = False) -> dict[str, Any]:
        return run_tool_triage(bundle, fp_states=self.fp_states, top_k=top_k, include_expected=include_expected)

    def triage_feedback(self, bundle: Mapping[str, Any], *, top_k: int = 10, include_resolved: bool = False) -> dict[str, Any]:
        return run_feedback_triage(bundle, fb_states=self.fb_states, top_k=top_k, include_resolved=include_resolved)

    def triage_bad_cases(self, bundle: Mapping[str, Any], *, top_k: int = 3, distinct_domains: bool = False) -> dict[str, Any]:
        err_triage = self.triage_errors(bundle, top_k=3, include_noise=False)
        tool_triage = self.triage_tools(bundle, top_k=5, include_expected=False)
        fb_triage = self.triage_feedback(bundle, top_k=5, include_resolved=False)
        return run_bad_case_triage(
            bundle,
            ledger_entries=self.ledger_entries,
            domain_cooldowns=self.domain_cooldowns,
            err_triage=err_triage,
            tool_triage=tool_triage,
            fb_triage=fb_triage,
            top_k=top_k,
            distinct_domains=distinct_domains,
        )

    def triage_all(
        self,
        bundle: Mapping[str, Any],
        *,
        top_k: int = 5,
        blind_verified: bool = True,
    ) -> dict[str, Any]:
        """Unified 4-track triage separating Track A (deterministic auto-merge) vs Track B (AI quality + human gate)."""
        ingestion = ingest_pull_bundle(bundle)
        err_res = self.triage_errors(bundle, top_k=top_k, include_noise=False)
        tool_res = self.triage_tools(bundle, top_k=top_k, include_expected=False)
        fb_res = self.triage_feedback(bundle, top_k=top_k, include_resolved=False)

        # Prevent real `/pull` bundles (which place system_diagnostic + user_feedback_down inside `bad_cases`)
        # from double-ingesting noise, Track A bugs, or resolved feedback into Track B.
        raw_bcs = bundle.get("bad_cases")
        ai_bad_cases = (
            [bc for bc in raw_bcs if isinstance(bc, Mapping) and is_ai_quality_bad_case(bc)]
            if isinstance(raw_bcs, list)
            else []
        )
        bc_res = run_bad_case_triage(
            {**dict(bundle), "bad_cases": ai_bad_cases},
            ledger_entries=self.ledger_entries,
            domain_cooldowns=self.domain_cooldowns,
            err_triage=err_res,
            tool_triage=tool_res,
            fb_triage=fb_res,
            top_k=top_k,
            distinct_domains=True,
        )

        remaining = round(max(0.0, self.daily_budget_cny - self.spent_today_cny), 4)
        budget_exhausted = remaining <= 0.0

        track_a: list[dict[str, Any]] = []
        track_b: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        def _append_item(item: dict[str, Any], routing: dict[str, Any]) -> None:
            cid = str(item["candidate_id"])
            if cid in seen_ids:
                return
            seen_ids.add(cid)
            sanitized = {
                **item,
                "hypothesis": redact_text(str(item.get("hypothesis") or ""), max_len=360),
                "summary": redact_text(str(item.get("summary") or ""), max_len=240),
                **routing,
            }
            if routing["track"] == "track_a_bugfix":
                track_a.append(sanitized)
            else:
                sanitized["budget_blocked"] = budget_exhausted
                sanitized["blind_blocked"] = not blind_verified
                sanitized["eligible"] = (not budget_exhausted) and bool(blind_verified)
                track_b.append(sanitized)

        for b in err_res["real_bugs"]:
            fp = str(b.get("fingerprint") or "")
            _append_item(
                {
                    "candidate_id": f"err:{fp}",
                    "source": "system_error",
                    "target_domain": "bugfix",
                    "recommended_tier": "tier2_bugfix",
                    "verdict_class": b["verdict_class"],
                    "fingerprint": fp,
                    "priority_score": safe_float(b["priority_score"]),
                    "occurrence_count": max(1, safe_int(b.get("occurrence_count"), 1)),
                    "hypothesis": b.get("single_variable_hypothesis") or "",
                    "summary": f"{b.get('category')}/{b.get('error_code')} ({safe_int(b.get('occurrence_count'), 1)}x)",
                },
                classify_ship_track(source="system_error", domain="bugfix", verdict_class=b["verdict_class"]),
            )

        for t in tool_res["actionable_clusters"]:
            fp = str(t.get("fingerprint") or "")
            dom = str(t.get("target_domain") or "workflow")
            v_cls = str(t.get("verdict_class") or "")
            if dom in self.domain_cooldowns and v_cls in {"TOOL_MODEL_DRIFT", "TOOL_LOOP_OR_BUDGET"}:
                continue
            _append_item(
                {
                    "candidate_id": fp if fp.startswith("tool:") else f"tool:{fp}",
                    "source": "tool_reliability",
                    "target_domain": dom,
                    "recommended_tier": str(t.get("recommended_tier") or "tier2_release"),
                    "verdict_class": v_cls,
                    "fingerprint": fp,
                    "priority_score": safe_float(t["priority_score"]),
                    "occurrence_count": max(1, safe_int(t.get("occurrence_count"), 1)),
                    "hypothesis": t.get("single_variable_hypothesis") or "",
                    "summary": f"{t.get('tool_target')} {t.get('error_code')} ({safe_int(t.get('occurrence_count'), 1)}x)",
                },
                classify_ship_track(source="tool_reliability", domain=dom, verdict_class=v_cls),
            )

        for f in fb_res["pending_feedback"]:
            fb_key = str(f.get("feedback_key") or "")
            dom = str(f.get("suggested_domain") or "feedback")
            sug_track = str(f.get("suggested_track") or "")
            _append_item(
                {
                    "candidate_id": fb_key,
                    "source": "user_feedback",
                    "target_domain": dom,
                    "recommended_tier": "tier2_feedback",
                    "verdict_class": "USER_FEEDBACK_PENDING",
                    "feedback_key": fb_key,
                    "snapshot_id": f.get("snapshot_id"),
                    "priority_score": safe_float(f["priority_score"]),
                    "occurrence_count": len(f.get("all_snapshot_ids") or []) or 1,
                    "hypothesis": f"Resolve user feedback {fb_key} ({sug_track}) on `{f.get('route') or '/'}`.",
                    "summary": str(f.get("note") or f.get("reason_tag") or fb_key)[:180],
                },
                classify_ship_track(source="user_feedback", domain=dom, suggested_track=sug_track),
            )

        for c in bc_res["top_candidates"]:
            dom, sig = str(c["target_domain"]), str(c["failure_signature"])
            _append_item(
                {
                    "candidate_id": f"judge:{dom}:{sig}",
                    "source": "online_judge",
                    "target_domain": dom,
                    "recommended_tier": c["recommended_tier"],
                    "verdict_class": "ONLINE_JUDGE_CLUSTER",
                    "priority_score": safe_float(c["weighted_score"]),
                    "occurrence_count": safe_int(c["count"], 1),
                    "sample_case_keys": c.get("sample_case_keys") or [],
                    "hypothesis": c.get("single_variable_hypothesis") or "",
                    "summary": f"[{dom}] {sig} ({c['count']} bad cases)",
                },
                classify_ship_track(source="online_judge", domain=dom),
            )

        for env in ingestion["envelopes"]:
            if env.source != "cache_regression" or not env.actionable:
                continue
            if env.domain in self.domain_cooldowns:
                continue
            _append_item(
                {
                    "candidate_id": env.signal_id,
                    "source": "cache_regression",
                    "target_domain": env.domain,
                    "recommended_tier": "tier1_config",
                    "verdict_class": env.verdict_class,
                    "priority_score": safe_float(env.priority_score),
                    "occurrence_count": env.occurrence_count,
                    "hypothesis": f"Restore 4-zone prefix stability ({env.verdict_class}): {env.summary}",
                    "summary": env.summary,
                },
                classify_ship_track(source="online_judge", domain=env.domain),
            )

        track_a.sort(key=lambda x: (-safe_float(x["priority_score"]), -safe_int(x["occurrence_count"], 1), str(x["candidate_id"])))
        track_b.sort(key=lambda x: (-safe_float(x["priority_score"]), -safe_int(x["occurrence_count"], 1), str(x["candidate_id"])))
        cap_k = max(1, safe_int(top_k, 5))

        recent_prior: list[dict[str, Any]] = []
        for b in err_res.get("recent_prior_release") or []:
            fp = str(b.get("fingerprint") or "")
            recent_prior.append({
                "candidate_id": f"err:{fp}",
                "source": "system_error",
                "fingerprint": fp,
                "verdict_class": str(b.get("prior_verdict_class") or "REAL_BUG_CANDIDATE"),
                "priority_score": safe_float(b.get("priority_score")),
                "occurrence_count": max(1, safe_int(b.get("occurrence_count"), 1)),
                "release_shas": list(b.get("release_shas") or [])[:3],
                "last_seen_at": b.get("last_seen_at"),
                "summary": redact_text(
                    f"{b.get('category')}/{b.get('error_code')} {b.get('request_path') or ''} ({safe_int(b.get('occurrence_count'), 1)}x)".strip(),
                    max_len=180,
                ),
            })
        for t in tool_res.get("recent_prior_release") or []:
            fp = str(t.get("fingerprint") or "")
            recent_prior.append({
                "candidate_id": fp if fp.startswith("tool:") else f"tool:{fp}",
                "source": "tool_reliability",
                "fingerprint": fp,
                "verdict_class": str(t.get("prior_verdict_class") or "TOOL_CONTRACT_FRICTION"),
                "priority_score": safe_float(t.get("priority_score")),
                "occurrence_count": max(1, safe_int(t.get("occurrence_count"), 1)),
                "release_shas": list(t.get("release_shas") or [])[:3],
                "last_seen_at": t.get("last_seen_at"),
                "summary": redact_text(
                    f"{t.get('tool_target')} {t.get('error_code')} ({safe_int(t.get('occurrence_count'), 1)}x)".strip(),
                    max_len=180,
                ),
            })
        recent_prior.sort(key=lambda x: (-safe_float(x["priority_score"]), -safe_int(x["occurrence_count"], 1), str(x["candidate_id"])))

        return {
            "schema": "interviewbuddy.rsi_unified_triage.v1",
            "current_release_sha": bundle.get("current_release_sha"),
            "ingestion": {
                "total_signals": ingestion["total_signals"],
                "actionable_signals": ingestion["actionable_signals"],
                "filtered_noise_signals": ingestion["filtered_noise_signals"],
                "by_source": ingestion["by_source"],
                "actionable_by_source": ingestion["actionable_by_source"],
                "noise_by_source": ingestion["noise_by_source"],
            },
            "budget": {
                "daily_budget_cny": self.daily_budget_cny,
                "spent_today_cny": self.spent_today_cny,
                "remaining_budget_cny": remaining,
                "budget_exhausted": budget_exhausted,
            },
            "cooldowns": {
                "domains": self.domain_cooldowns,
                "fingerprints_in_cooldown": [fp for fp, st in self.fp_states.items() if st.get("in_cooldown")],
                "feedback_in_cooldown": [k for k, st in self.fb_states.items() if st.get("in_cooldown")],
            },
            "track_a_bugfix": track_a[:cap_k],
            "track_b_ai_quality": track_b[:cap_k],
            "track_a_total": len(track_a),
            "track_b_total": len(track_b),
            "recent_prior_release": recent_prior[:cap_k],
            "recent_prior_release_total": len(recent_prior),
            "needs_investigation": (err_res["needs_investigation"] + tool_res["needs_investigation"])[:cap_k],
            "tracks": {"errors": err_res, "tools": tool_res, "feedback": fb_res, "bad_cases": bc_res},
        }


def triage_error_clusters(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    top_k: int = 5,
    include_noise: bool = False,
) -> dict[str, Any]:
    return TriageEngine(ledger_entries).triage_errors(bundle, top_k=top_k, include_noise=include_noise)


def triage_tool_call_clusters(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    top_k: int = 5,
    include_expected: bool = False,
) -> dict[str, Any]:
    return TriageEngine(ledger_entries).triage_tools(bundle, top_k=top_k, include_expected=include_expected)


def triage_user_feedback(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    top_k: int = 10,
    include_resolved: bool = False,
) -> dict[str, Any]:
    return TriageEngine(ledger_entries).triage_feedback(bundle, top_k=top_k, include_resolved=include_resolved)


def triage_pull_bundle(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    top_k: int = 3,
    distinct_domains: bool = False,
) -> dict[str, Any]:
    return TriageEngine(ledger_entries).triage_bad_cases(bundle, top_k=top_k, distinct_domains=distinct_domains)


def triage_all(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    top_k: int = 5,
    daily_budget_cny: float = 200.0,
    spent_today_cny: float = 0.0,
    blind_verified: bool = True,
) -> dict[str, Any]:
    return TriageEngine(ledger_entries, daily_budget_cny=daily_budget_cny, spent_today_cny=spent_today_cny).triage_all(
        bundle, top_k=top_k, blind_verified=blind_verified
    )


def build_optimization_queue(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    max_items: int = 5,
    daily_budget_cny: float = 200.0,
    source_bundle: str = "",
) -> dict[str, Any]:
    """Create a deterministic serial optimization queue (at most 1 item per distinct domain)."""
    tri = triage_pull_bundle(bundle, ledger_entries=ledger_entries, top_k=max(1, safe_int(max_items, 5)), distinct_domains=True)
    batch_id = datetime.now(timezone.utc).strftime("batch-%Y%m%d-%H%M%S")
    items = [
        {
            "index": idx,
            "status": "PENDING",
            "target_domain": cand["target_domain"],
            "failure_signature": cand["failure_signature"],
            "recommended_tier": cand["recommended_tier"],
            "count": cand["count"],
            "weighted_score": cand["weighted_score"],
            "sample_case_keys": cand["sample_case_keys"],
            "single_variable_hypothesis": cand["single_variable_hypothesis"],
            "historical_attempts": cand.get("historical_attempts") or [],
            "verdict": None,
            "branch": None,
            "report_path": None,
            "cost_cny": 0.0,
            "notes": "",
        }
        for idx, cand in enumerate(tri["top_candidates"], start=1)
    ]
    return {
        "schema": "interviewbuddy.rsi_batch_queue.v1",
        "batch_id": batch_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_bundle": source_bundle,
        "daily_budget_cny": safe_float(daily_budget_cny, 200.0),
        "cooldown_domains": tri["cooldown_domains"],
        "skipped_by_cooldown": tri["skipped_by_cooldown"],
        "items": items,
    }


def pop_next_queue_item(
    queue_state: dict[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    spent_today_cny: float = 0.0,
) -> dict[str, Any]:
    """Return the next eligible PENDING item in order, auto-skipping newly cooled domains & pausing on budget."""
    budget_cap = safe_float(queue_state.get("daily_budget_cny"), 200.0)
    spent = safe_float(spent_today_cny, 0.0)
    remaining = round(max(0.0, budget_cap - spent), 4)
    if remaining <= 0.0:
        return {
            "status": "BUDGET_EXHAUSTED",
            "spent_today_cny": round(spent, 4),
            "daily_budget_cny": budget_cap,
            "remaining_budget_cny": 0.0,
            "item": None,
        }

    cooldowns = compute_cooldown_domains(ledger_entries)
    for item in queue_state.get("items") or []:
        if item.get("status") != "PENDING":
            continue
        dom = str(item.get("target_domain") or "").strip().lower()
        if dom in cooldowns:
            item["status"] = "SKIPPED_COOLDOWN"
            item["notes"] = f"auto_skipped:{cooldowns[dom]}"
            continue
        item["status"] = "IN_PROGRESS"
        item["started_at"] = datetime.now(timezone.utc).isoformat()
        return {
            "status": "READY",
            "spent_today_cny": round(spent, 4),
            "daily_budget_cny": budget_cap,
            "remaining_budget_cny": remaining,
            "item": item,
        }

    return {
        "status": "QUEUE_COMPLETED",
        "spent_today_cny": round(spent, 4),
        "daily_budget_cny": budget_cap,
        "remaining_budget_cny": remaining,
        "item": None,
    }
