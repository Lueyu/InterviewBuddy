"""Redacted incremental Bad Case & Telemetry pull bundle builder for Antigravity RSI CLI (M3)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.attribution import build_rsi_overview
from app.ai.rsi.context import get_release_sha
from app.ai.rsi.context import release_sha_matches as _release_sha_matches
from app.ai.rsi.tool_reliability import collect_tool_call_clusters
from app.ai.rsi.user_feedback import collect_user_feedback_items
from app.ai.telemetry.diagnostics import compute_error_fingerprint, redact_sensitive_payload
from app.models import TelemetryEvent, Workspace
from app.models.background_task import BackgroundTask
from app.models.podcast import PodcastEpisode
from app.models.project_analysis import ProjectAnalysis
from app.models.rsi import MessageFeedback, RsiEvalJob, RsiOnlineEval
from app.models.system_diagnostic import SystemDiagnostic

_SEVERITY_RANK = {"info": 1, "warning": 2, "error": 3, "critical": 4}
_ERROR_CLUSTER_EXCLUDED_CATEGORIES = frozenset({
    SystemDiagnostic.CATEGORY_ONLINE_EVAL,
    SystemDiagnostic.CATEGORY_RAG_MISS,
    SystemDiagnostic.CATEGORY_ROUTING_LOW_CONF,
})

_UX_REASON_TAGS = frozenset({"context_lost", "ux_friction"})
_UX_FRICTION_EVENT_NAMES = (
    "ux_report_chat_bounce",
    "ux_report_question_ask",
    "ux_unlinked_exam_review",
    "ux_code_ide_session",
)


def _parse_since(since: str | None, days: int) -> datetime:
    if since:
        try:
            dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            pass
    return datetime.now(timezone.utc) - timedelta(days=days)


def _merge_cluster_entry(
    clusters: dict[str, dict[str, Any]],
    *,
    fingerprint: str,
    category: str,
    error_code: str,
    severity: str,
    summary: dict[str, Any],
    repro_payload: dict[str, Any],
    workspace_ids: list[int],
    occurrence_count: int,
    first_seen_at: str | None,
    last_seen_at: str | None,
    release_sha: str | None,
    correlation_ids: list[str],
    task_ids: list[str],
    diagnostic_id: int | None,
    user_actions: dict[str, int],
    from_fallback_table: bool = False,
) -> None:
    entry = clusters.get(fingerprint)
    err_obj = repro_payload.get("error") if isinstance(repro_payload, dict) else None
    client_err = repro_payload.get("client_error") if isinstance(repro_payload, dict) else None
    msg = summary.get("message")
    if not msg and isinstance(err_obj, dict):
        msg = err_obj.get("message") or err_obj.get("detail")
    elif not msg and isinstance(err_obj, str):
        msg = err_obj

    if entry is None:
        entry = {
            "fingerprint": fingerprint,
            "category": category,
            "error_code": error_code,
            "severity": severity,
            "http_status": summary.get("http_status") or (err_obj.get("status") if isinstance(err_obj, dict) else None),
            "request_path": summary.get("request_path") or (client_err.get("path") if isinstance(client_err, dict) else None),
            "http_method": summary.get("http_method") or (client_err.get("method") if isinstance(client_err, dict) else None),
            "client_page": summary.get("client_page") or summary.get("page"),
            "stage": summary.get("stage") or summary.get("error_category"),
            "occurrence_count": 0,
            "_workspace_ids": set(),
            "first_seen_at": first_seen_at,
            "last_seen_at": last_seen_at,
            "release_shas": [],
            "user_actions": {},
            "sample_message": str(msg)[:400] if msg else None,
            "sample_error": err_obj if err_obj is not None else client_err,
            "sample_correlation_ids": [],
            "sample_task_ids": [],
            "sample_diagnostic_ids": [],
            "from_fallback_table": from_fallback_table,
        }
        clusters[fingerprint] = entry

    entry["occurrence_count"] += max(1, int(occurrence_count or 1))
    if _SEVERITY_RANK.get(severity, 1) > _SEVERITY_RANK.get(entry["severity"], 1):
        entry["severity"] = severity
    for ws_id in workspace_ids:
        if isinstance(ws_id, int):
            entry["_workspace_ids"].add(ws_id)
    if first_seen_at and (not entry["first_seen_at"] or first_seen_at < entry["first_seen_at"]):
        entry["first_seen_at"] = first_seen_at
    if last_seen_at and (not entry["last_seen_at"] or last_seen_at > entry["last_seen_at"]):
        entry["last_seen_at"] = last_seen_at
    if release_sha and release_sha not in entry["release_shas"]:
        entry["release_shas"].append(release_sha)
    for act, cnt in user_actions.items():
        entry["user_actions"][act] = int(entry["user_actions"].get(act) or 0) + int(cnt or 0)
    for cid in correlation_ids:
        if cid and cid not in entry["sample_correlation_ids"] and len(entry["sample_correlation_ids"]) < 5:
            entry["sample_correlation_ids"].append(cid)
    for tid in task_ids:
        if tid and tid not in entry["sample_task_ids"] and len(entry["sample_task_ids"]) < 10:
            entry["sample_task_ids"].append(tid)
    if diagnostic_id is not None and diagnostic_id not in entry["sample_diagnostic_ids"] and len(entry["sample_diagnostic_ids"]) < 10:
        entry["sample_diagnostic_ids"].append(diagnostic_id)
    if not entry["sample_message"] and msg:
        entry["sample_message"] = str(msg)[:400]
    if entry["sample_error"] is None and (err_obj is not None or client_err is not None):
        entry["sample_error"] = err_obj if err_obj is not None else client_err
    if not from_fallback_table:
        entry["from_fallback_table"] = False


async def build_rsi_pull_bundle(
    session: AsyncSession,
    *,
    ops_summary_data: dict[str, Any],
    since: str | None = None,
    days: int = 14,
    limit: int = 50,
) -> dict[str, Any]:
    """Build a cursor-based, defensively redacted telemetry + bad-case + error-cluster bundle for Antigravity CLI."""
    now = datetime.now(timezone.utc)
    cutoff = _parse_since(since, days)
    capped_limit = max(1, min(int(limit), 100))
    current_sha = get_release_sha()

    overview = await build_rsi_overview(session, days=days)

    diag_scan_limit = max(capped_limit, 500)
    all_diag_rows = (
        await session.scalars(
            select(SystemDiagnostic)
            .where(
                SystemDiagnostic.is_eval.is_(False),
                SystemDiagnostic.created_at >= cutoff,
                SystemDiagnostic.outcome.in_(
                    (SystemDiagnostic.OUTCOME_FAILED, SystemDiagnostic.OUTCOME_BANK_FALLBACK_PASS, SystemDiagnostic.OUTCOME_OVERRUN)
                ),
            )
            .order_by(SystemDiagnostic.created_at.desc(), SystemDiagnostic.id.desc())
            .limit(diag_scan_limit)
        )
    ).all()
    diag_rows = all_diag_rows[:capped_limit]

    # Build deduplicated cross-user error clusters from system_diagnostics + fallback scan of unarchived task failures
    error_cluster_map: dict[str, dict[str, Any]] = {}
    covered_task_ids: set[str] = set()
    for d in all_diag_rows:
        summ = d.summary if isinstance(d.summary, dict) else {}
        repro = d.repro_payload if isinstance(d.repro_payload, dict) else {}
        if d.source_task_id:
            covered_task_ids.add(d.source_task_id)
        for tid in summ.get("sample_task_ids") or []:
            if isinstance(tid, str) and tid:
                covered_task_ids.add(tid)
        if d.outcome != SystemDiagnostic.OUTCOME_FAILED or d.category in _ERROR_CLUSTER_EXCLUDED_CATEGORIES:
            continue
        fp = str(summ.get("fingerprint") or "").strip() or compute_error_fingerprint(
            category=d.category,
            error_code=d.error_code,
            summary=summ,
            repro_payload=repro,
            release_sha=d.release_sha,
        )
        ws_ids = [w for w in (summ.get("affected_workspace_ids") or []) if isinstance(w, int)]
        if d.workspace_id is not None and d.workspace_id not in ws_ids:
            ws_ids.append(d.workspace_id)
        corr_ids = [c for c in (summ.get("sample_correlation_ids") or []) if isinstance(c, str) and c]
        if d.correlation_id and d.correlation_id not in corr_ids:
            corr_ids.insert(0, d.correlation_id)
        task_ids = [t for t in (summ.get("sample_task_ids") or []) if isinstance(t, str) and t]
        if d.source_task_id and d.source_task_id not in task_ids:
            task_ids.insert(0, d.source_task_id)
        action_counts = dict(summ.get("user_action_counts") or {})
        if d.user_action and d.user_action not in action_counts:
            action_counts[d.user_action] = 1
        created_iso = d.created_at.isoformat() if d.created_at else None
        _merge_cluster_entry(
            error_cluster_map,
            fingerprint=fp,
            category=d.category,
            error_code=str(d.error_code or f"{d.category.upper()}_FAILED"),
            severity=str(d.severity or "error"),
            summary=summ,
            repro_payload=repro,
            workspace_ids=ws_ids,
            occurrence_count=max(1, int(summ.get("occurrence_count") or 1)),
            first_seen_at=str(summ.get("first_seen_at") or created_iso or "") or None,
            last_seen_at=str(summ.get("last_seen_at") or created_iso or "") or None,
            release_sha=d.release_sha,
            correlation_ids=corr_ids,
            task_ids=task_ids,
            diagnostic_id=d.id,
            user_actions=action_counts,
        )

    # Safety-net scan of live task tables for historical failures created before real-time hooks shipped
    eval_ws_ids = select(Workspace.id).where(Workspace.is_eval.is_(True))
    fallback_bg = (
        await session.scalars(
            select(BackgroundTask)
            .where(
                BackgroundTask.status == BackgroundTask.STATUS_FAILED,
                BackgroundTask.updated_at >= cutoff,
                BackgroundTask.workspace_id.not_in(eval_ws_ids),
            )
            .order_by(BackgroundTask.updated_at.desc())
            .limit(30)
        )
    ).all()
    for bg in fallback_bg:
        if bg.id in covered_task_ids:
            continue
        err = bg.error_detail if isinstance(bg.error_detail, dict) else {}
        err_code = str(err.get("code") or "EXAM_GENERATION_FAILED")
        summ = {"title": bg.title, "message": err.get("message")}
        repro = {"error": err}
        fp = compute_error_fingerprint(
            category=SystemDiagnostic.CATEGORY_EXAM_GENERATION,
            error_code=err_code,
            summary=summ,
            repro_payload=repro,
            release_sha=None,
        )
        ts_iso = (bg.finished_at or bg.updated_at or bg.created_at).isoformat() if (bg.finished_at or bg.updated_at or bg.created_at) else None
        _merge_cluster_entry(
            error_cluster_map,
            fingerprint=fp,
            category=SystemDiagnostic.CATEGORY_EXAM_GENERATION,
            error_code=err_code,
            severity="error",
            summary=summ,
            repro_payload=repro,
            workspace_ids=[bg.workspace_id],
            occurrence_count=1,
            first_seen_at=ts_iso,
            last_seen_at=ts_iso,
            release_sha=None,
            correlation_ids=[str(err.get("request_id"))] if err.get("request_id") else [],
            task_ids=[bg.id],
            diagnostic_id=None,
            user_actions={},
            from_fallback_table=True,
        )

    fallback_pa = (
        await session.scalars(
            select(ProjectAnalysis)
            .where(
                ProjectAnalysis.status.in_(("BLOCKED", "FAILED", "FAILED_FINAL", "PAUSED_BUDGET")),
                ProjectAnalysis.updated_at >= cutoff,
                ProjectAnalysis.workspace_id.not_in(eval_ws_ids),
            )
            .order_by(ProjectAnalysis.updated_at.desc())
            .limit(30)
        )
    ).all()
    for pa in fallback_pa:
        tid = f"project_analysis:{pa.id}"
        if tid in covered_task_ids:
            continue
        meta_cat = str((pa.result_meta or {}).get("error_category") or ("BUDGET_EXHAUSTED" if pa.status == "PAUSED_BUDGET" else "FAILED")).upper()
        err_code = f"PROJECT_ANALYSIS_{meta_cat}"
        summ = {"project_id": pa.project_id, "run_id": pa.id, "error_category": meta_cat, "message": pa.error}
        repro = {"error": {"category": meta_cat, "message": pa.error}}
        fp = compute_error_fingerprint(
            category=SystemDiagnostic.CATEGORY_PROJECT_ANALYSIS,
            error_code=err_code,
            summary=summ,
            repro_payload=repro,
            release_sha=None,
        )
        ts_iso = (pa.finished_at or pa.updated_at or pa.created_at).isoformat() if (pa.finished_at or pa.updated_at or pa.created_at) else None
        _merge_cluster_entry(
            error_cluster_map,
            fingerprint=fp,
            category=SystemDiagnostic.CATEGORY_PROJECT_ANALYSIS,
            error_code=err_code,
            severity="warning" if pa.status == "PAUSED_BUDGET" else "error",
            summary=summ,
            repro_payload=repro,
            workspace_ids=[pa.workspace_id],
            occurrence_count=1,
            first_seen_at=ts_iso,
            last_seen_at=ts_iso,
            release_sha=None,
            correlation_ids=[str((pa.result_meta or {}).get("correlation_id"))] if (pa.result_meta or {}).get("correlation_id") else [],
            task_ids=[tid],
            diagnostic_id=None,
            user_actions={},
            from_fallback_table=True,
        )

    fallback_pod = (
        await session.scalars(
            select(PodcastEpisode)
            .where(
                PodcastEpisode.status.in_(("script_failed", "audio_failed")),
                PodcastEpisode.workspace_id.not_in(eval_ws_ids),
            )
            .order_by(PodcastEpisode.id.desc())
            .limit(30)
        )
    ).all()
    for ep in fallback_pod:
        tid = f"podcast:{ep.id}"
        if tid in covered_task_ids:
            continue
        err_code = f"PODCAST_{str(ep.status).upper()}"
        summ = {"episode_id": ep.id, "title": ep.title, "message": ep.error}
        repro = {"error": {"status": ep.status, "message": ep.error}}
        fp = compute_error_fingerprint(
            category=SystemDiagnostic.CATEGORY_PODCAST,
            error_code=err_code,
            summary=summ,
            repro_payload=repro,
            release_sha=None,
        )
        _merge_cluster_entry(
            error_cluster_map,
            fingerprint=fp,
            category=SystemDiagnostic.CATEGORY_PODCAST,
            error_code=err_code,
            severity="error",
            summary=summ,
            repro_payload=repro,
            workspace_ids=[ep.workspace_id],
            occurrence_count=1,
            first_seen_at=None,
            last_seen_at=None,
            release_sha=None,
            correlation_ids=[],
            task_ids=[tid],
            diagnostic_id=None,
            user_actions={},
            from_fallback_table=True,
        )

    error_clusters: list[dict[str, Any]] = []
    for entry in error_cluster_map.values():
        ws_set = entry.pop("_workspace_ids", set())
        shas = entry["release_shas"]
        seen_on_current = (
            True
            if (not current_sha or not shas)
            else _release_sha_matches(current_sha, shas)
        )
        entry["affected_workspace_count"] = len(ws_set)
        entry["seen_on_current_release"] = seen_on_current
        error_clusters.append(entry)
    error_clusters.sort(
        key=lambda c: (
            -int(bool(c.get("seen_on_current_release"))),
            -_SEVERITY_RANK.get(str(c.get("severity") or "info"), 1),
            -int(c.get("affected_workspace_count") or 0),
            -int(c.get("occurrence_count") or 1),
            str(c.get("fingerprint") or ""),
        )
    )

    low_eval_rows = (
        await session.execute(
            select(RsiOnlineEval, RsiEvalJob.payload_snapshot)
            .join(RsiEvalJob, RsiOnlineEval.job_id == RsiEvalJob.id)
            .where(
                RsiOnlineEval.is_eval.is_(False),
                RsiEvalJob.is_eval.is_(False),
                RsiOnlineEval.created_at >= cutoff,
                RsiOnlineEval.overall_score <= 3.0,
            )
            .order_by(RsiOnlineEval.created_at.desc(), RsiOnlineEval.id.desc())
            .limit(capped_limit)
        )
    ).all()

    down_fb_rows = (
        await session.scalars(
            select(MessageFeedback)
            .where(
                MessageFeedback.is_eval.is_(False),
                MessageFeedback.created_at >= cutoff,
                MessageFeedback.rating == "down",
            )
            .order_by(MessageFeedback.created_at.desc(), MessageFeedback.id.desc())
            .limit(capped_limit)
        )
    ).all()

    up_fb_rows = (
        await session.scalars(
            select(MessageFeedback)
            .where(
                MessageFeedback.is_eval.is_(False),
                MessageFeedback.created_at >= cutoff,
                MessageFeedback.rating == "up",
                (MessageFeedback.note.is_not(None)) | (MessageFeedback.reason_tag.is_not(None)),
            )
            .order_by(MessageFeedback.created_at.desc(), MessageFeedback.id.desc())
            .limit(capped_limit)
        )
    ).all()

    friction_counts_rows = (
        await session.execute(
            select(TelemetryEvent.event, func.count(TelemetryEvent.id))
            .where(
                TelemetryEvent.is_eval.is_(False),
                TelemetryEvent.created_at >= cutoff,
                TelemetryEvent.event.in_(_UX_FRICTION_EVENT_NAMES),
            )
            .group_by(TelemetryEvent.event)
        )
    ).all()
    ux_friction_counts = {str(event): int(cnt) for event, cnt in friction_counts_rows}

    user_feedback, ux_feedback = await collect_user_feedback_items(session, cutoff=cutoff, limit=capped_limit, down_fb_rows=down_fb_rows)
    tool_call_clusters, tool_reliability_summary = await collect_tool_call_clusters(session, cutoff=cutoff, limit=capped_limit, current_sha=current_sha)

    bad_cases: list[dict[str, Any]] = []
    positive_goldens: list[dict[str, Any]] = []
    for ev, snap in low_eval_rows:
        bad_cases.append({
            "source": "online_judge",
            "case_key": f"judge:{ev.target_kind}:{ev.target_id}",
            "target_kind": ev.target_kind,
            "target_id": ev.target_id,
            "overall_score": ev.overall_score,
            "dimension_scores": ev.dimension_scores or {},
            "failure_tags": ev.failure_tags or [],
            "rationale": ev.rationale,
            "release_sha": ev.release_sha,
            "experiment_id": ev.experiment_id,
            "variant": ev.variant,
            "snapshot": snap or {},
            "created_at": ev.created_at.isoformat() if ev.created_at else None,
        })
    for d in diag_rows:
        summ = d.summary if isinstance(d.summary, dict) else {}
        repro = d.repro_payload if isinstance(d.repro_payload, dict) else {}
        bad_cases.append({
            "source": "system_diagnostic",
            "case_key": f"diag:{d.category}:{d.id}",
            "diagnostic_id": d.id,
            "category": d.category,
            "outcome": d.outcome,
            "severity": d.severity,
            "error_code": d.error_code,
            "correlation_id": d.correlation_id,
            "source_task_id": d.source_task_id,
            "user_action": d.user_action,
            "fingerprint": summ.get("fingerprint"),
            "occurrence_count": max(1, int(summ.get("occurrence_count") or 1)),
            "affected_workspace_count": int(
                summ.get("affected_workspace_count") or (1 if d.workspace_id is not None else 0)
            ),
            "model": d.model,
            "release_sha": d.release_sha,
            "experiment_id": d.experiment_id,
            "variant": d.variant,
            "summary": summ,
            "repro_excerpt": {
                "input": repro.get("input"),
                "validation": (repro.get("validation") or [])[:4],
                "context": repro.get("context"),
                "error": repro.get("error"),
                "client_error": repro.get("client_error"),
            },
            "created_at": d.created_at.isoformat() if d.created_at else None,
        })
    for fb in down_fb_rows:
        item = {
            "source": "user_feedback_down",
            "case_key": f"feedback:msg:{fb.message_id}",
            "message_id": fb.message_id,
            "session_id": fb.session_id,
            "reason_tag": fb.reason_tag,
            "note": fb.note,
            "release_sha": fb.release_sha,
            "experiment_id": fb.experiment_id,
            "variant": fb.variant,
            "created_at": fb.created_at.isoformat() if fb.created_at else None,
        }
        bad_cases.append(item)
        if (fb.reason_tag in _UX_REASON_TAGS) or bool((fb.note or "").strip()):
            ux_feedback.append({
                **item,
                "track": "ux_product" if fb.reason_tag in _UX_REASON_TAGS else "agent_with_note",
            })

    for fb in up_fb_rows:
        positive_goldens.append({
            "source": "user_feedback_up",
            "case_key": f"golden:msg:{fb.message_id}",
            "message_id": fb.message_id,
            "session_id": fb.session_id,
            "reason_tag": fb.reason_tag,
            "note": fb.note,
            "release_sha": fb.release_sha,
            "experiment_id": fb.experiment_id,
            "variant": fb.variant,
            "created_at": fb.created_at.isoformat() if fb.created_at else None,
        })

    bundle = {
        "schema": "interviewbuddy.rsi_pull_bundle.v1",
        "pulled_at": now.isoformat(),
        "since": cutoff.isoformat(),
        "next_cursor": now.isoformat(),
        "current_release_sha": current_sha,
        "redacted": True,
        "summary": ops_summary_data,
        "rsi_overview": overview,
        "bad_cases": bad_cases[:capped_limit * 2],
        "error_clusters": error_clusters[:50],
        "tool_call_clusters": tool_call_clusters[:50],
        "tool_reliability_summary": tool_reliability_summary,
        "user_feedback": user_feedback,
        "ux_feedback": ux_feedback[:capped_limit],
        "ux_friction_counts": ux_friction_counts,
        "positive_goldens": positive_goldens[:capped_limit],
    }
    return redact_sensitive_payload(bundle, max_str_bytes=8192)
