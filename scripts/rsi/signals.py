"""Layer 1: Unified Signal Ingestion — canonical redacted SignalEnvelope across all 4 RSI telemetry sources."""
from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.rsi.classifiers import (
    case_severity_weight,
    classify_error_cluster,
    classify_tool_call_cluster,
    classify_user_feedback_item,
    error_cluster_priority,
    feedback_priority_score,
    infer_domain,
    is_ai_quality_bad_case,
    release_sha_matches,
    resolve_tool_error_family,
    tool_cluster_priority,
)
from scripts.rsi.client import parse_iso_dt, redact_obj, redact_text, safe_int


@dataclass(frozen=True)
class SignalEnvelope:
    """Normalized, defensively redacted telemetry signal from any of the 4 RSI sources."""

    signal_id: str
    source: str  # online_judge | tool_reliability | system_error | user_feedback
    domain: str
    verdict_class: str
    severity: str
    actionable: bool
    is_noise: bool
    priority_score: float
    summary: str
    occurrence_count: int = 1
    affected_workspace_count: int = 1
    fingerprint: str | None = None
    feedback_key: str | None = None
    release_shas: tuple[str, ...] = ()
    seen_on_current_release: bool = True
    last_seen_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "source": self.source,
            "domain": self.domain,
            "verdict_class": self.verdict_class,
            "severity": self.severity,
            "actionable": self.actionable,
            "is_noise": self.is_noise,
            "priority_score": self.priority_score,
            "summary": self.summary,
            "occurrence_count": self.occurrence_count,
            "affected_workspace_count": self.affected_workspace_count,
            "fingerprint": self.fingerprint,
            "feedback_key": self.feedback_key,
            "release_shas": list(self.release_shas),
            "seen_on_current_release": self.seen_on_current_release,
            "last_seen_at": self.last_seen_at,
            "metadata": self.metadata,
        }


def resolve_latest_pull_bundle(input_path: Path | None, runs_dir: Path) -> Path:
    if input_path is not None:
        return input_path
    pulls_dir = runs_dir / "pulls"
    files = sorted(pulls_dir.glob("pull-*.json")) if pulls_dir.is_dir() else []
    if not files:
        raise SystemExit("No pull bundle found. Run `rsi_cli.py pull` first or pass --input.")
    return files[-1]


def _update_time_bounds(entry: dict[str, Any], raw_ts: Any) -> None:
    created_dt = parse_iso_dt(raw_ts)
    if created_dt is not None:
        cur_first = parse_iso_dt(entry.get("first_seen_at"))
        cur_last = parse_iso_dt(entry.get("last_seen_at"))
        if cur_first is None or created_dt < cur_first:
            entry["first_seen_at"] = created_dt.isoformat()
        if cur_last is None or created_dt > cur_last:
            entry["last_seen_at"] = created_dt.isoformat()
    elif isinstance(raw_ts, str) and raw_ts.strip():
        if not entry.get("first_seen_at"):
            entry["first_seen_at"] = raw_ts.strip()
        if not entry.get("last_seen_at"):
            entry["last_seen_at"] = raw_ts.strip()


def synthesize_error_clusters_from_bad_cases(
    bad_cases: Sequence[Mapping[str, Any]],
    *,
    current_release_sha: str | None = None,
) -> list[dict[str, Any]]:
    """Fallback cluster builder for older pull bundles without `error_clusters`."""
    clusters: dict[str, dict[str, Any]] = {}
    for bc in bad_cases:
        if not isinstance(bc, Mapping) or bc.get("source") != "system_diagnostic":
            continue
        if str(bc.get("outcome") or "") != "failed":
            continue
        cat = str(bc.get("category") or "api_error")
        if cat in {"online_eval", "rag_miss", "routing_low_conf"}:
            continue
        code = str(bc.get("error_code") or f"{cat.upper()}_FAILED")
        summ = bc.get("summary") if isinstance(bc.get("summary"), Mapping) else {}
        repro = bc.get("repro_excerpt") if isinstance(bc.get("repro_excerpt"), Mapping) else {}
        path = str(summ.get("request_path") or "")
        status = summ.get("http_status")
        sha = str(bc.get("release_sha") or "") or None
        fp = str(bc.get("fingerprint") or summ.get("fingerprint") or "").strip()
        if not fp:
            raw = f"{cat}|{code}|{status or ''}|{path}|{sha or ''}"
            fp = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]
        entry = clusters.get(fp)
        if entry is None:
            entry = {
                "fingerprint": fp,
                "category": cat,
                "error_code": code,
                "severity": str(bc.get("severity") or "error"),
                "http_status": status,
                "request_path": path or None,
                "http_method": summ.get("http_method"),
                "client_page": summ.get("client_page"),
                "stage": summ.get("stage") or summ.get("error_category"),
                "occurrence_count": 0,
                "affected_workspace_count": 0,
                "first_seen_at": None,
                "last_seen_at": None,
                "release_shas": [],
                "seen_on_current_release": True,
                "user_actions": {},
                "sample_message": summ.get("message"),
                "sample_error": repro.get("error") or repro.get("client_error"),
                "sample_correlation_ids": [],
                "sample_task_ids": [],
                "sample_diagnostic_ids": [],
            }
            clusters[fp] = entry
        occ_inc = max(1, safe_int(bc.get("occurrence_count") or summ.get("occurrence_count"), 1))
        ws_val = safe_int(bc.get("affected_workspace_count") or summ.get("affected_workspace_count"), 1)
        entry["occurrence_count"] += occ_inc
        entry["affected_workspace_count"] = max(safe_int(entry["affected_workspace_count"]), ws_val)
        if sha and sha not in entry["release_shas"]:
            entry["release_shas"].append(sha)
        _update_time_bounds(entry, bc.get("created_at"))
        if bc.get("diagnostic_id") is not None:
            entry["sample_diagnostic_ids"].append(bc["diagnostic_id"])
    for entry in clusters.values():
        shas = entry["release_shas"]
        entry["seen_on_current_release"] = (
            True if (not current_release_sha or not shas) else release_sha_matches(current_release_sha, shas)
        )
    return list(clusters.values())


def synthesize_tool_clusters_from_bad_cases(
    bad_cases: Sequence[Mapping[str, Any]],
    *,
    current_release_sha: str | None = None,
) -> list[dict[str, Any]]:
    """Fallback extractor for older pull bundles without `tool_call_clusters`."""
    clusters: dict[str, dict[str, Any]] = {}
    for bc in bad_cases:
        if not isinstance(bc, Mapping) or bc.get("source") != "system_diagnostic":
            continue
        if str(bc.get("category") or "") != "study_chat":
            continue
        repro = bc.get("repro_excerpt") if isinstance(bc.get("repro_excerpt"), Mapping) else {}
        vals = repro.get("validation") if isinstance(repro.get("validation"), list) else []
        sha = str(bc.get("release_sha") or "").strip() or None
        created = str(bc.get("created_at") or "").strip() or None
        for v in vals:
            if not isinstance(v, Mapping) or v.get("passed", True):
                continue
            t_name = str(v.get("tool") or "unknown")[:64]
            t_target = str(v.get("tool_target") or t_name).strip()[:120]
            code = str(v.get("error_code") or "TOOL_ERROR").strip().upper()[:64]
            raw_fields = v.get("validation_fields")
            norm_fields = (
                sorted({str(f).strip().lower()[:64] for f in raw_fields if str(f).strip()})[:6]
                if isinstance(raw_fields, (list, tuple))
                else []
            )
            raw_fp = f"{t_target.lower()}|{code}|{','.join(norm_fields)}"
            fp = "tool:" + hashlib.sha256(raw_fp.encode("utf-8", errors="ignore")).hexdigest()[:16]
            ent = clusters.setdefault(
                fp,
                {
                    "fingerprint": fp,
                    "tool_name": t_name,
                    "tool_target": t_target,
                    "error_code": code,
                    "error_family": resolve_tool_error_family({"error_code": code}),
                    "validation_fields": norm_fields,
                    "occurrence_count": 0,
                    "target_total_calls": 0,
                    "cluster_error_rate": 0.0,
                    "target_first_pass_rate": None,
                    "self_healed_count": 0,
                    "self_heal_rate": 0.0,
                    "affected_workspace_count": 1,
                    "affected_trace_count": 0,
                    "models": [],
                    "release_shas": [],
                    "seen_on_current_release": True,
                    "first_seen_at": None,
                    "last_seen_at": None,
                },
            )
            ent["occurrence_count"] += 1
            ent["affected_trace_count"] += 1
            _update_time_bounds(ent, created)
            if sha and sha not in ent["release_shas"]:
                ent["release_shas"].append(sha)
            if current_release_sha and ent["release_shas"]:
                ent["seen_on_current_release"] = release_sha_matches(current_release_sha, ent["release_shas"])
    return list(clusters.values())


def synthesize_user_feedback_from_bundle(bundle: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Fallback user feedback extractor for older pull bundles without `user_feedback`."""
    items: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for src_list in (bundle.get("ux_feedback") or [], bundle.get("bad_cases") or []):
        if not isinstance(src_list, list):
            continue
        for row in src_list:
            if not isinstance(row, Mapping):
                continue
            src = str(row.get("source") or "")
            if src not in {"user_feedback_down", "product_feedback", "exam_ambiguity"}:
                continue
            note = str(row.get("note") or "").strip()
            reason_tag = row.get("reason_tag")
            if not note and not reason_tag:
                continue
            msg_id, snap_id = row.get("message_id"), row.get("snapshot_id")
            if src == "user_feedback_down" and msg_id is not None:
                fb_key, source_kind = f"fb:msg:{msg_id}", "chat_dislike"
            elif snap_id is not None:
                fb_key = f"fb:snap:{snap_id}"
                source_kind = "global_feedback" if src == "product_feedback" else src
            else:
                fb_key = str(row.get("case_key") or f"fb:legacy:{len(items)}")
                source_kind = "global_feedback" if src == "product_feedback" else "chat_dislike"
            if fb_key in seen_keys:
                continue
            seen_keys.add(fb_key)
            route = str(row.get("route") or (f"/chat/{row.get('session_id')}" if row.get("session_id") else "/"))
            raw = f"{source_kind}|{route}|{' '.join(note.lower().split())}"
            items.append({
                "feedback_key": fb_key,
                "snapshot_id": snap_id,
                "all_snapshot_ids": [snap_id] if snap_id is not None else [],
                "source_kind": source_kind,
                "status": str(row.get("status") or "NEW").upper(),
                "workspace_id": row.get("workspace_id"),
                "session_id": row.get("session_id"),
                "message_id": msg_id,
                "trace_id": row.get("trace_id"),
                "route": route,
                "viewport": row.get("viewport"),
                "reason_tag": reason_tag,
                "note": note,
                "context_summary": dict(row.get("context_summary") or {}) if isinstance(row.get("context_summary"), Mapping) else {},
                "content_fingerprint": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16],
                "resolved_run_id": row.get("resolved_run_id"),
                "resolved_branch": row.get("resolved_branch"),
                "resolved_note": row.get("resolved_note"),
                "resolved_at": row.get("resolved_at"),
                "created_at": row.get("created_at"),
            })
    return items


def ingest_pull_bundle(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Layer 1 unified ingestion: normalize all 4 signal sources into deduplicated redacted SignalEnvelopes."""
    current_sha = str(bundle.get("current_release_sha") or "").strip() or None
    now_utc = parse_iso_dt(bundle.get("pulled_at")) or datetime.now(timezone.utc)
    envelopes: dict[str, SignalEnvelope] = {}
    bad_cases_raw = bundle.get("bad_cases")
    bad_cases = bad_cases_raw if isinstance(bad_cases_raw, list) else []

    for idx, bc in enumerate(bad_cases):
        if not isinstance(bc, Mapping) or not is_ai_quality_bad_case(bc):
            continue
        ck = str(bc.get("case_key") or f"badcase:{idx}").strip()
        sig_id = f"judge:{ck}"
        if sig_id in envelopes:
            continue
        dom, w = infer_domain(bc), case_severity_weight(bc)
        sha = str(bc.get("release_sha") or "").strip()
        tags = bc.get("failure_tags") if isinstance(bc.get("failure_tags"), list) else []
        envelopes[sig_id] = SignalEnvelope(
            signal_id=sig_id,
            source="online_judge",
            domain=dom,
            verdict_class="ONLINE_JUDGE_BAD_CASE",
            severity="high" if w >= 2.5 else "medium",
            actionable=True,
            is_noise=False,
            priority_score=round(w, 2),
            summary=redact_text(str(bc.get("rationale") or bc.get("note") or bc.get("error_code") or ck), max_len=280),
            release_shas=(sha,) if sha else (),
            seen_on_current_release=(not current_sha or not sha or release_sha_matches(current_sha, (sha,))),
            last_seen_at=str(bc.get("created_at") or "") or None,
            metadata=redact_obj({"case_key": ck, "failure_tags": tags, "raw_source": bc.get("source")}),
        )

    raw_errs = bundle.get("error_clusters")
    err_clusters = (
        [c for c in raw_errs if isinstance(c, Mapping)]
        if (isinstance(raw_errs, list) and raw_errs)
        else synthesize_error_clusters_from_bad_cases(bad_cases, current_release_sha=current_sha)
    )
    for cl in err_clusters:
        fp = str(cl.get("fingerprint") or "").strip()
        if not fp or f"err:{fp}" in envelopes:
            continue
        cls = classify_error_cluster(cl, current_release_sha=current_sha)
        v_cls = str(cls["verdict_class"])
        shas_raw = cl.get("release_shas")
        shas = tuple(str(s).strip() for s in shas_raw if str(s).strip()) if isinstance(shas_raw, (list, tuple)) else ()
        envelopes[f"err:{fp}"] = SignalEnvelope(
            signal_id=f"err:{fp}",
            source="system_error",
            domain="bugfix",
            verdict_class=v_cls,
            severity=str(cl.get("severity") or "error").lower(),
            actionable=bool(cls["is_real_bug"]),
            is_noise=v_cls in {"STALE_RELEASE", "LIKELY_NOISE_EXTERNAL", "LIKELY_NOISE_USER_CONFIG"},
            priority_score=error_cluster_priority(cl, now_utc=now_utc),
            summary=redact_text(str(cl.get("sample_message") or cls["reason"]), max_len=280),
            occurrence_count=max(1, safe_int(cl.get("occurrence_count"), 1)),
            affected_workspace_count=max(0, safe_int(cl.get("affected_workspace_count"), 0)),
            fingerprint=fp,
            release_shas=shas,
            seen_on_current_release=(v_cls != "STALE_RELEASE"),
            last_seen_at=str(cl.get("last_seen_at") or "") or None,
            metadata=redact_obj({"category": cl.get("category"), "error_code": cl.get("error_code"), "request_path": cl.get("request_path")}),
        )

    raw_tools = bundle.get("tool_call_clusters")
    tool_clusters = (
        [c for c in raw_tools if isinstance(c, Mapping)]
        if ("tool_call_clusters" in bundle and isinstance(raw_tools, list))
        else synthesize_tool_clusters_from_bad_cases(bad_cases, current_release_sha=current_sha)
    )
    for cl in tool_clusters:
        fp = str(cl.get("fingerprint") or "").strip()
        sig_id = fp if fp.startswith("tool:") else f"tool:{fp}"
        if not fp or sig_id in envelopes:
            continue
        cls = classify_tool_call_cluster(cl, current_release_sha=current_sha)
        v_cls = str(cls["verdict_class"])
        shas_raw = cl.get("release_shas")
        shas = tuple(str(s).strip() for s in shas_raw if str(s).strip()) if isinstance(shas_raw, (list, tuple)) else ()
        envelopes[sig_id] = SignalEnvelope(
            signal_id=sig_id,
            source="tool_reliability",
            domain=str(cls.get("target_domain") or "workflow"),
            verdict_class=v_cls,
            severity="high" if v_cls in {"TOOL_RUNTIME_BUG", "TOOL_CONTRACT_FRICTION"} else "medium",
            actionable=bool(cls.get("actionable")),
            is_noise=v_cls in {"EXPECTED_GUARD_BLOCK", "STALE_RELEASE"},
            priority_score=tool_cluster_priority(cl, verdict_class=v_cls, now_utc=now_utc),
            summary=redact_text(str(cls["reason"]), max_len=280),
            occurrence_count=max(1, safe_int(cl.get("occurrence_count"), 1)),
            affected_workspace_count=max(1, safe_int(cl.get("affected_workspace_count"), 1)),
            fingerprint=fp,
            release_shas=shas,
            seen_on_current_release=(v_cls != "STALE_RELEASE"),
            last_seen_at=str(cl.get("last_seen_at") or "") or None,
            metadata=redact_obj({
                "tool_target": cl.get("tool_target"),
                "error_code": cl.get("error_code"),
                "validation_fields": cl.get("validation_fields") if isinstance(cl.get("validation_fields"), list) else [],
            }),
        )

    raw_fb = bundle.get("user_feedback")
    fb_items = [dict(x) for x in raw_fb if isinstance(x, Mapping)] if (isinstance(raw_fb, list) and raw_fb) else synthesize_user_feedback_from_bundle(bundle)
    for item in fb_items:
        if str(item.get("reason_tag") or "").strip().lower() == "eval_smoke_probe" or bool(item.get("is_eval", False)):
            continue
        fb_key = str(item.get("feedback_key") or "").strip()
        if not fb_key:
            snap_id, msg_id = item.get("snapshot_id"), item.get("message_id")
            fb_key = f"fb:snap:{snap_id}" if snap_id is not None else (f"fb:msg:{msg_id}" if msg_id is not None else "")
        if not fb_key or fb_key in envelopes:
            continue
        track, dom = classify_user_feedback_item(item)
        db_status = str(item.get("status") or "NEW").strip().upper()
        envelopes[fb_key] = SignalEnvelope(
            signal_id=fb_key,
            source="user_feedback",
            domain=dom,
            verdict_class=f"FEEDBACK_{db_status}",
            severity="high" if str(item.get("source_kind") or "") == "global_feedback" else "medium",
            actionable=db_status not in {"RESOLVED", "PROMOTED", "DISMISSED"},
            is_noise=db_status == "DISMISSED",
            priority_score=feedback_priority_score(item, now_utc=now_utc),
            summary=redact_text(str(item.get("note") or item.get("reason_tag") or fb_key), max_len=280),
            feedback_key=fb_key,
            last_seen_at=str(item.get("created_at") or "") or None,
            metadata=redact_obj({"source_kind": item.get("source_kind"), "route": item.get("route"), "suggested_track": track}),
        )

    # 5th signal source: Prefix KV-Cache regression / Zone-1 static prefix instability
    agent_sum = (bundle.get("summary") or {}).get("agent") if isinstance(bundle.get("summary"), Mapping) else None
    cache_sum = agent_sum.get("cache") if isinstance(agent_sum, Mapping) and isinstance(agent_sum.get("cache"), Mapping) else None
    if cache_sum is not None:
        warm_n = safe_int(cache_sum.get("warm_calls"), 0)
        eff_hit = cache_sum.get("effective_hit_rate")
        bz = cache_sum.get("prefix_break_zones") if isinstance(cache_sum.get("prefix_break_zones"), Mapping) else {}
        z1_breaks = safe_int(bz.get("z1_system_or_tools"), 0)
        low_eff = warm_n >= 20 and isinstance(eff_hit, (int, float)) and float(eff_hit) < 0.35
        z1_unstable = z1_breaks >= 5
        if low_eff or z1_unstable:
            sig_id = f"cache:prefix_regression:{current_sha or 'current'}"
            envelopes[sig_id] = SignalEnvelope(
                signal_id=sig_id,
                source="cache_regression",
                domain="prompt",
                verdict_class="CACHE_Z1_INSTABILITY" if z1_unstable else "CACHE_LOW_EFFECTIVE_HIT",
                severity="high" if z1_unstable else "medium",
                actionable=True,
                is_noise=False,
                priority_score=round(65.0 + min(30.0, z1_breaks * 2.0 + max(0.0, 0.35 - float(eff_hit or 0.0)) * 50.0), 2),
                summary=redact_text(
                    f"KV-Cache effective_hit_rate={eff_hit} (warm={warm_n}), z1_breaks={z1_breaks}",
                    max_len=240,
                ),
                occurrence_count=max(1, z1_breaks or warm_n),
                release_shas=(current_sha,) if current_sha else (),
                seen_on_current_release=True,
                last_seen_at=str(bundle.get("pulled_at") or "") or None,
                metadata=redact_obj({
                    "warm_calls": warm_n,
                    "effective_hit_rate": eff_hit,
                    "write_ratio": cache_sum.get("write_ratio"),
                    "prefix_break_zones": dict(bz),
                }),
            )

    items_list = list(envelopes.values())
    return {
        "schema": "interviewbuddy.rsi_signal_ingestion.v1",
        "current_release_sha": current_sha,
        "total_signals": len(items_list),
        "actionable_signals": sum(1 for e in items_list if e.actionable),
        "filtered_noise_signals": sum(1 for e in items_list if e.is_noise),
        "by_source": dict(Counter(e.source for e in items_list)),
        "actionable_by_source": dict(Counter(e.source for e in items_list if e.actionable)),
        "noise_by_source": dict(Counter(e.source for e in items_list if e.is_noise)),
        "envelopes": items_list,
    }
