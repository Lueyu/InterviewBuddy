"""Layer 2: Unified Triage & Anti-Oscillation Engine across all 4 RSI signal tracks."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from scripts.rsi.classifiers import classify_ship_track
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
        self.daily_budget_cny = float(daily_budget_cny)
        self.spent_today_cny = round(max(0.0, float(spent_today_cny)), 4)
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

    def triage_all(self, bundle: Mapping[str, Any], *, top_k: int = 5) -> dict[str, Any]:
        """Unified 4-track triage separating Track A (deterministic auto-merge) vs Track B (AI quality + human gate)."""
        ingestion = ingest_pull_bundle(bundle)
        err_res = self.triage_errors(bundle, top_k=top_k, include_noise=False)
        tool_res = self.triage_tools(bundle, top_k=top_k, include_expected=False)
        fb_res = self.triage_feedback(bundle, top_k=top_k, include_resolved=False)
        bc_res = run_bad_case_triage(
            bundle,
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
            merged = {**item, **routing}
            if routing["track"] == "track_a_bugfix":
                track_a.append(merged)
            else:
                merged["budget_blocked"] = budget_exhausted
                track_b.append(merged)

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
                    "priority_score": float(b["priority_score"]),
                    "occurrence_count": int(b.get("occurrence_count") or 1),
                    "hypothesis": b.get("single_variable_hypothesis") or "",
                    "summary": f"{b.get('category')}/{b.get('error_code')} ({b.get('occurrence_count', 1)}x)",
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
                    "priority_score": float(t["priority_score"]),
                    "occurrence_count": int(t.get("occurrence_count") or 1),
                    "hypothesis": t.get("single_variable_hypothesis") or "",
                    "summary": f"{t.get('tool_target')} {t.get('error_code')} ({t.get('occurrence_count', 1)}x)",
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
                    "priority_score": float(f["priority_score"]),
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
                    "priority_score": float(c["weighted_score"]),
                    "occurrence_count": int(c["count"]),
                    "sample_case_keys": c.get("sample_case_keys") or [],
                    "hypothesis": c.get("single_variable_hypothesis") or "",
                    "summary": f"[{dom}] {sig} ({c['count']} bad cases)",
                },
                classify_ship_track(source="online_judge", domain=dom),
            )

        track_a.sort(key=lambda x: (-float(x["priority_score"]), -int(x["occurrence_count"]), str(x["candidate_id"])))
        track_b.sort(key=lambda x: (-float(x["priority_score"]), -int(x["occurrence_count"]), str(x["candidate_id"])))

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
            "track_a_bugfix": track_a[: max(1, int(top_k))],
            "track_b_ai_quality": track_b[: max(1, int(top_k))],
            "track_a_total": len(track_a),
            "track_b_total": len(track_b),
            "needs_investigation": (err_res["needs_investigation"] + tool_res["needs_investigation"])[: max(1, int(top_k))],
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
) -> dict[str, Any]:
    return TriageEngine(ledger_entries, daily_budget_cny=daily_budget_cny, spent_today_cny=spent_today_cny).triage_all(
        bundle, top_k=top_k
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
    tri = triage_pull_bundle(bundle, ledger_entries=ledger_entries, top_k=max(1, int(max_items)), distinct_domains=True)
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
        "daily_budget_cny": float(daily_budget_cny),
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
    budget_cap = float(queue_state.get("daily_budget_cny") or 200.0)
    remaining = round(max(0.0, budget_cap - float(spent_today_cny)), 4)
    if remaining <= 0.0:
        return {
            "status": "BUDGET_EXHAUSTED",
            "spent_today_cny": round(float(spent_today_cny), 4),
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
            "spent_today_cny": round(float(spent_today_cny), 4),
            "daily_budget_cny": budget_cap,
            "remaining_budget_cny": remaining,
            "item": item,
        }

    return {
        "status": "QUEUE_COMPLETED",
        "spent_today_cny": round(float(spent_today_cny), 4),
        "daily_budget_cny": budget_cap,
        "remaining_budget_cny": remaining,
        "item": None,
    }
