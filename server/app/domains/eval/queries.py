"""Eval domain read queries & serializers."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.eval.calibration import build_calibration_queue, needs_review
from app.models.eval import (
    EvalCaseResult,
    EvalDefectTicket,
    EvalFeedbackSnapshot,
    EvalJudgeVerdict,
    EvalRun,
)


# Stored with the run so a retransmission cannot erase later human work.
UPLOAD_FINGERPRINT = "_eval_upload_sha256"


def _iso(dt_val: datetime | None) -> str | None:
    return dt_val.isoformat() if dt_val is not None else None


def serialize_run(row: EvalRun) -> dict[str, Any]:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "tier": row.tier,
        "target": row.target,
        "judge_mode": row.judge_mode,
        "status": row.status,
        "release_sha": row.release_sha,
        "target_models": list(row.target_models or []),
        "simulator_models": list(row.simulator_models or []),
        "judge_models": list(row.judge_models or []),
        "budget_cap_cny": float(row.budget_cap_cny),
        "total_cost_cny": float(row.total_cost_cny),
        "cost_per_success_cny": row.cost_per_success_cny,
        "total_cases": int(row.total_cases),
        "passed_cases": int(row.passed_cases),
        "redline_fail_count": int(row.redline_fail_count),
        "pass_at_1": row.pass_at_1,
        "pass_pow_3": row.pass_pow_3,
        "flakiness_rate": row.flakiness_rate,
        "ttft_p50_ms": row.ttft_p50_ms,
        "ttft_p95_ms": row.ttft_p95_ms,
        "e2e_p95_ms": row.e2e_p95_ms,
        "l1_summary": dict(row.l1_summary or {}),
        "domain_breakdown": dict(row.domain_breakdown or {}),
        "attribution_breakdown": dict(row.attribution_breakdown or {}),
        "manifest": {k: v for k, v in (row.manifest or {}).items() if k != UPLOAD_FINGERPRINT},
        "judge_kappa": row.judge_kappa,
        "judge_advisory": bool(row.judge_advisory),
        "created_at": _iso(row.created_at),
        "finished_at": _iso(row.finished_at),
    }


def serialize_ticket(row: EvalDefectTicket) -> dict[str, Any]:
    return {
        "id": row.id,
        "ticket_code": row.ticket_code,
        "run_id": row.run_id,
        "taxonomy_category": row.taxonomy_category,
        "domain": row.domain,
        "module_target": row.module_target,
        "severity": row.severity,
        "is_redline": bool(row.is_redline),
        "redline_code": row.redline_code,
        "failure_attribution": row.failure_attribution,
        "status": row.status,
        "title": row.title,
        "summary": row.summary,
        "case_count": int(row.case_count),
        "sample_case_ids": list(row.sample_case_ids or []),
        "related_files": list(row.related_files or []),
        "fix_prompt_md": row.fix_prompt_md,
        "recheck_run_id": row.recheck_run_id,
        "recheck_passed": row.recheck_passed,
        "promoted_case_keys": list(row.promoted_case_keys or []),
        "promoted_at": _iso(row.promoted_at),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def serialize_case_summary(row: EvalCaseResult) -> dict[str, Any]:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "ticket_id": row.ticket_id,
        "scenario_id": row.scenario_id,
        "trial_index": int(row.trial_index),
        "domain": row.domain,
        "is_p0_chain": bool(row.is_p0_chain),
        "target_model": row.target_model,
        "simulator_model": row.simulator_model,
        "verdict": row.verdict,
        "is_redline": bool(row.is_redline),
        "redline_codes": list(row.redline_codes or []),
        "failure_attribution": row.failure_attribution,
        "taxonomy_category": row.taxonomy_category,
        "outcome_score": row.outcome_score,
        "ttft_ms": row.ttft_ms,
        "duration_ms": int(row.duration_ms),
        "cost_cny": float(row.cost_cny),
        "otel_trace_id": row.otel_trace_id,
        "session_id": row.session_id,
        "screenshot_paths": row.screenshot_paths if row.screenshot_paths is not None else [],
        "created_at": _iso(row.created_at),
    }


def serialize_verdict(row: EvalJudgeVerdict, *, run_advisory: bool = True) -> dict[str, Any]:
    return {
        "id": row.id,
        "eval_case_id": row.eval_case_id,
        "run_id": row.run_id,
        "judge_mode": row.judge_mode,
        "judge_model": row.judge_model,
        "verdict": row.verdict,
        "evidence_span": row.evidence_span,
        "failure_tag": row.failure_tag,
        "advisory": needs_review(row, run_advisory),
        "human_verdict": row.human_verdict,
        "human_note": row.human_note,
        "calibrated_by": row.calibrated_by,
        "calibrated_at": _iso(row.calibrated_at),
        "created_at": _iso(row.created_at),
    }


def serialize_feedback_snapshot(row: EvalFeedbackSnapshot) -> dict[str, Any]:
    return {
        "id": row.id,
        "workspace_id": row.workspace_id,
        "is_eval": bool(row.is_eval),
        "source_kind": row.source_kind,
        "session_id": row.session_id,
        "message_id": row.message_id,
        "trace_id": row.trace_id,
        "route": row.route,
        "viewport": row.viewport,
        "reason_tag": row.reason_tag,
        "note": row.note,
        "context_summary": dict(row.context_summary or {}),
        "linked_ticket_id": row.linked_ticket_id,
        "status": row.status,
        "resolved_run_id": row.resolved_run_id,
        "resolved_branch": row.resolved_branch,
        "resolved_note": row.resolved_note,
        "resolved_at": _iso(row.resolved_at),
        "created_at": _iso(row.created_at),
    }


async def get_eval_overview(
    session: AsyncSession,
    *,
    days: int = 30,
    target: str = "all",
) -> dict[str, Any]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    stmt = select(EvalRun).where(EvalRun.created_at >= cutoff)
    if target in {"local", "ecs"}:
        stmt = stmt.where(EvalRun.target == target)
    stmt = stmt.order_by(EvalRun.created_at.desc(), EvalRun.id.desc()).limit(20)
    runs = list((await session.scalars(stmt)).all())

    latest_run = runs[0] if runs else None
    serialized_runs = [serialize_run(r) for r in runs]
    serialized_latest = serialized_runs[0] if serialized_runs else None

    tickets: list[EvalDefectTicket] = []
    calibration_queue: list[dict[str, Any]] = []
    if latest_run is not None:
        tickets = list(
            (
                await session.scalars(
                    select(EvalDefectTicket)
                    .where(EvalDefectTicket.run_id == latest_run.run_id)
                    .order_by(
                        EvalDefectTicket.is_redline.desc(),
                        EvalDefectTicket.severity.asc(),
                        EvalDefectTicket.ticket_code.asc(),
                    )
                )
            ).all()
        )
        calibration_queue = await build_calibration_queue(
            session, run_id=latest_run.run_id, run_advisory=latest_run.judge_advisory,
        )

    serialized_tickets = [serialize_ticket(t) for t in tickets]
    redlines = [t for t in serialized_tickets if t["is_redline"]]

    tax_counter = Counter(t["taxonomy_category"] for t in serialized_tickets)
    attr_breakdown = (
        dict(latest_run.attribution_breakdown or {})
        if latest_run is not None and latest_run.attribution_breakdown
        else dict(Counter(t["failure_attribution"] for t in serialized_tickets))
    )

    snaps = list(
        (
            await session.scalars(
                select(EvalFeedbackSnapshot)
                .where(
                    EvalFeedbackSnapshot.is_eval.is_(False),
                    EvalFeedbackSnapshot.created_at >= cutoff,
                )
                .order_by(EvalFeedbackSnapshot.created_at.desc(), EvalFeedbackSnapshot.id.desc())
                .limit(50)
            )
        ).all()
    )

    kpis = {
        "pass_at_1": latest_run.pass_at_1 if latest_run else None,
        "pass_pow_3": latest_run.pass_pow_3 if latest_run else None,
        "flakiness_rate": latest_run.flakiness_rate if latest_run else None,
        "ttft_p50_ms": latest_run.ttft_p50_ms if latest_run else None,
        "ttft_p95_ms": latest_run.ttft_p95_ms if latest_run else None,
        "e2e_p95_ms": latest_run.e2e_p95_ms if latest_run else None,
        "cost_per_success_cny": latest_run.cost_per_success_cny if latest_run else None,
        "total_cost_cny": float(latest_run.total_cost_cny) if latest_run else None,
        "budget_cap_cny": float(latest_run.budget_cap_cny) if latest_run else None,
        "redline_fail_count": int(latest_run.redline_fail_count) if latest_run else 0,
        "judge_kappa": latest_run.judge_kappa if latest_run else None,
        "judge_advisory": bool(latest_run.judge_advisory) if latest_run else True,
    }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "runs": serialized_runs,
        "latest_run": serialized_latest,
        "kpis": kpis,
        "redlines": redlines,
        "tickets": serialized_tickets,
        "taxonomy_breakdown": dict(tax_counter),
        "attribution_breakdown": attr_breakdown,
        "calibration_queue": calibration_queue,
        "feedback_snapshots": [serialize_feedback_snapshot(s) for s in snaps],
    }


async def get_eval_run_detail(session: AsyncSession, *, run_id: str) -> dict[str, Any]:
    run = await session.scalar(select(EvalRun).where(EvalRun.run_id == run_id))
    if run is None:
        raise HTTPException(404, detail={"code": "EVAL_RUN_NOT_FOUND", "run_id": run_id})

    cases = list(
        (
            await session.scalars(
                select(EvalCaseResult)
                .where(EvalCaseResult.run_id == run_id)
                .order_by(EvalCaseResult.id.asc())
            )
        ).all()
    )
    tickets = list(
        (
            await session.scalars(
                select(EvalDefectTicket)
                .where(EvalDefectTicket.run_id == run_id)
                .order_by(
                    EvalDefectTicket.is_redline.desc(),
                    EvalDefectTicket.severity.asc(),
                    EvalDefectTicket.ticket_code.asc(),
                )
            )
        ).all()
    )
    cal_queue = await build_calibration_queue(session, run_id=run_id, run_advisory=run.judge_advisory)
    return {
        "run": serialize_run(run),
        "cases": [serialize_case_summary(c) for c in cases],
        "tickets": [serialize_ticket(t) for t in tickets],
        "calibration_queue": cal_queue,
    }


async def get_eval_case_detail(session: AsyncSession, *, case_id: int) -> dict[str, Any]:
    result = await session.execute(
        select(EvalCaseResult, EvalRun.judge_advisory)
        .join(EvalRun, EvalRun.run_id == EvalCaseResult.run_id)
        .where(EvalCaseResult.id == case_id)
    )
    row = result.one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "EVAL_CASE_NOT_FOUND", "case_id": case_id})

    case, run_advisory = row
    verdicts = list(
        (
            await session.scalars(
                select(EvalJudgeVerdict)
                .where(EvalJudgeVerdict.eval_case_id == case.id)
                .order_by(EvalJudgeVerdict.id.asc())
            )
        ).all()
    )
    return {
        **serialize_case_summary(case),
        "trajectory_metrics": dict(case.trajectory_metrics or {}),
        "constraint_checks": dict(case.constraint_checks or {}),
        "judge_packet": dict(case.judge_packet or {}),
        "judge_verdicts": [serialize_verdict(v, run_advisory=run_advisory) for v in verdicts],
    }


async def get_eval_ticket_detail(session: AsyncSession, *, ticket_code: str) -> dict[str, Any]:
    normalized = ticket_code.strip().upper()
    ticket = await session.scalar(
        select(EvalDefectTicket).where(EvalDefectTicket.ticket_code == normalized)
    )
    if ticket is None:
        raise HTTPException(404, detail={"code": "EVAL_TICKET_NOT_FOUND", "ticket_code": normalized})

    cases = list(
        (
            await session.scalars(
                select(EvalCaseResult)
                .where(EvalCaseResult.ticket_id == ticket.id)
                .order_by(EvalCaseResult.id.asc())
            )
        ).all()
    )
    if not cases:
        int_ids = [int(x) for x in (ticket.sample_case_ids or []) if isinstance(x, int)]
        if int_ids:
            cases = list(
                (
                    await session.scalars(
                        select(EvalCaseResult)
                        .where(EvalCaseResult.id.in_(int_ids))
                        .order_by(EvalCaseResult.id.asc())
                    )
                ).all()
            )

    case_ids = [c.id for c in cases]
    evidence_spans: list[str] = []
    if case_ids:
        verdicts = list(
            (
                await session.scalars(
                    select(EvalJudgeVerdict)
                    .where(EvalJudgeVerdict.eval_case_id.in_(case_ids))
                    .order_by(EvalJudgeVerdict.id.asc())
                )
            ).all()
        )
        for v in verdicts:
            if v.evidence_span and v.evidence_span not in evidence_spans:
                evidence_spans.append(v.evidence_span)

    ticket_dict = serialize_ticket(ticket)
    scenario_ids = sorted({c.scenario_id for c in cases})
    return {
        "ticket": ticket_dict,
        "cases": [serialize_case_summary(c) for c in cases],
        "evidence_spans": evidence_spans,
        "affected_files": list(ticket.related_files or []),
        "scenario_ids": scenario_ids,
        "ticket_code": ticket.ticket_code,
        "domain": ticket.domain,
        "module_target": ticket.module_target,
        "taxonomy_category": ticket.taxonomy_category,
        "severity": ticket.severity,
        "title": ticket.title,
        "status": ticket.status,
        "related_files": list(ticket.related_files or []),
        "promoted_case_keys": list(ticket.promoted_case_keys or []),
    }


async def list_eval_feedback_snapshots(
    session: AsyncSession,
    *,
    status: str = "all",
    limit: int = 50,
) -> dict[str, Any]:
    stmt = select(EvalFeedbackSnapshot)
    count_stmt = select(func.count(EvalFeedbackSnapshot.id))
    normalized_status = str(status or "all").strip().upper()
    if normalized_status and normalized_status != "ALL":
        stmt = stmt.where(EvalFeedbackSnapshot.status == normalized_status)
        count_stmt = count_stmt.where(EvalFeedbackSnapshot.status == normalized_status)

    rows = list(
        (
            await session.scalars(
                stmt.order_by(EvalFeedbackSnapshot.created_at.desc(), EvalFeedbackSnapshot.id.desc()).limit(limit)
            )
        ).all()
    )
    total = int((await session.scalar(count_stmt)) or 0)
    return {
        "items": [serialize_feedback_snapshot(r) for r in rows],
        "total": total,
    }
