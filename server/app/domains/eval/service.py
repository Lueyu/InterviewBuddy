"""Eval domain service: run upsert, workspace reset/model wrappers, and ticket status updates."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.diagnostics import redact_sensitive_payload, redact_sensitive_text
from app.domains.eval.clustering import build_or_normalize_tickets
from app.domains.eval.queries import (
    UPLOAD_FINGERPRINT,
    get_eval_case_detail,
    get_eval_overview,
    get_eval_run_detail,
    get_eval_ticket_detail,
    list_eval_feedback_snapshots,
    serialize_case_summary,
    serialize_feedback_snapshot,
    serialize_run,
    serialize_ticket,
    serialize_verdict,
)
from app.domains.eval.workspace_reset import reset_eval_workspace, set_eval_workspace_model
from app.models.eval import (
    EvalCaseResult,
    EvalDefectTicket,
    EvalFeedbackSnapshot,
    EvalJudgeVerdict,
    EvalRun,
)

__all__ = [
    "get_eval_case_detail",
    "get_eval_overview",
    "get_eval_run_detail",
    "get_eval_ticket_detail",
    "list_eval_feedback_snapshots",
    "patch_eval_feedback_snapshot_status",
    "patch_eval_ticket_status",
    "reset_workspace_for_eval",
    "serialize_case_summary",
    "serialize_feedback_snapshot",
    "serialize_run",
    "serialize_ticket",
    "serialize_verdict",
    "switch_eval_workspace_model",
    "upsert_eval_run",
]

_EV_NUM_RE = re.compile(r"^EV-(\d+)$", re.IGNORECASE)


def _parse_dt(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    if isinstance(val, str) and val.strip():
        s = val.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(s)
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


async def reset_workspace_for_eval(
    session: AsyncSession,
    *,
    seed_version: str = "v1",
    target_model: str | None = None,
) -> dict[str, Any]:
    res = await reset_eval_workspace(
        session,
        seed_version=seed_version,
        target_model=target_model,
    )
    return {
        **res,
        "seeded": res.get("counts") or {},
        "target_model": (res.get("model_routing") or {}).get("target_model") or target_model,
    }


async def switch_eval_workspace_model(
    session: AsyncSession,
    *,
    target_model: str,
) -> dict[str, Any]:
    try:
        res = await set_eval_workspace_model(session, target_model=target_model)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_TARGET_MODEL", "message": str(exc)}) from exc
    await session.commit()
    return {
        "workspace_slug": res["workspace_slug"],
        "target_model": res["target_model"],
        "workspace_id": res["workspace_id"],
        "default_model_id": res.get("default_model_id"),
    }


async def upsert_eval_run(
    session: AsyncSession,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Idempotently upsert an EvalRun + cases + judge verdicts + clustered EV-xx tickets."""
    run_in = dict(payload.get("run") or {})
    cases_in = [dict(c) for c in payload.get("cases") or []]
    tickets_in = payload.get("tickets")

    run_id = str(run_in.get("run_id") or "").strip()
    if not run_id:
        raise HTTPException(422, detail={"code": "RUN_ID_REQUIRED", "message": "run.run_id is required"})

    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    existing_run = await session.scalar(select(EvalRun).where(EvalRun.run_id == run_id).with_for_update())
    created = existing_run is None
    if existing_run is not None:
        if (existing_run.manifest or {}).get(UPLOAD_FINGERPRINT) == fingerprint:
            return {
                "run_id": run_id,
                "reused": True,
                "tickets_created": 0,
                "judge_verdicts_saved": 0,
                "judge_kappa": existing_run.judge_kappa,
                "judge_advisory": existing_run.judge_advisory,
            }, False
        reviewed = await session.scalar(
            select(EvalJudgeVerdict.id).where(
                EvalJudgeVerdict.run_id == run_id, EvalJudgeVerdict.human_verdict.is_not(None),
            ).limit(1)
        )
        # Serialize replacement with ticket status changes and promotion.
        tickets = await session.scalars(
            select(EvalDefectTicket).where(EvalDefectTicket.run_id == run_id).with_for_update()
        )
        if reviewed is not None or any(
            t.status != "OPEN" or t.recheck_run_id is not None or t.promoted_at is not None for t in tickets
        ):
            raise HTTPException(409, detail={
                "code": "EVAL_RUN_REVIEWED", "message": "该批次已有复核或处理记录，请使用新的评测批次。"
            })

    safe_manifest = redact_sensitive_payload(dict(run_in.get("manifest") or {}), max_str_bytes=4096)
    safe_l1 = redact_sensitive_payload(dict(run_in.get("l1_summary") or {}), max_str_bytes=4096)
    safe_dom = redact_sensitive_payload(dict(run_in.get("domain_breakdown") or {}), max_str_bytes=2048)
    safe_attr = redact_sensitive_payload(dict(run_in.get("attribution_breakdown") or {}), max_str_bytes=1024)

    created_dt = _parse_dt(run_in.get("created_at")) or datetime.now(timezone.utc)
    finished_dt = _parse_dt(run_in.get("finished_at"))

    counts = {
        "total_cases": len(cases_in),
        "passed_cases": sum(c["verdict"] == "PASS" for c in cases_in),
        "redline_fail_count": sum(bool(c.get("is_redline")) or c["verdict"] == "REDLINE_FAIL" for c in cases_in),
    }
    for field, measured in counts.items():
        reported = run_in.get(field)
        if reported is None:
            continue
        if cases_in and reported != measured:
            raise HTTPException(422, detail={"code": "EVAL_CASE_COUNT_MISMATCH", "field": field})
        counts[field] = int(reported)
    if counts["passed_cases"] + counts["redline_fail_count"] > counts["total_cases"]:
        raise HTTPException(422, detail={"code": "EVAL_CASE_COUNT_MISMATCH", "field": "total_cases"})

    if existing_run is None:
        run = EvalRun(run_id=run_id, created_at=created_dt)
        session.add(run)
    else:
        run = existing_run
        await session.execute(delete(EvalJudgeVerdict).where(EvalJudgeVerdict.run_id == run_id))
        await session.execute(delete(EvalCaseResult).where(EvalCaseResult.run_id == run_id))
        await session.execute(delete(EvalDefectTicket).where(EvalDefectTicket.run_id == run_id))

    run.tier = str(run_in["tier"])
    run.target = str(run_in["target"])
    run.judge_mode = str(run_in["judge_mode"])
    run.status = str(run_in.get("status") or "COMPLETED")
    run.release_sha = str(run_in["release_sha"])[:40] if run_in.get("release_sha") else None
    run.target_models = list(run_in.get("target_models") or [])
    run.simulator_models = list(run_in.get("simulator_models") or [])
    run.judge_models = list(run_in.get("judge_models") or [])
    run.budget_cap_cny = float(run_in.get("budget_cap_cny") or 0.0)
    run.total_cost_cny = float(run_in.get("total_cost_cny") or 0.0)
    run.cost_per_success_cny = run_in.get("cost_per_success_cny")
    run.total_cases = counts["total_cases"]
    run.passed_cases = counts["passed_cases"]
    run.redline_fail_count = counts["redline_fail_count"]
    run.pass_at_1 = run_in.get("pass_at_1")
    run.pass_pow_3 = run_in.get("pass_pow_3")
    run.flakiness_rate = run_in.get("flakiness_rate")
    run.ttft_p50_ms = run_in.get("ttft_p50_ms")
    run.ttft_p95_ms = run_in.get("ttft_p95_ms")
    run.e2e_p95_ms = run_in.get("e2e_p95_ms")
    run.l1_summary = safe_l1 if isinstance(safe_l1, dict) else {}
    run.domain_breakdown = safe_dom if isinstance(safe_dom, dict) else {}
    run.attribution_breakdown = safe_attr if isinstance(safe_attr, dict) else {}
    run.manifest = {**safe_manifest, UPLOAD_FINGERPRINT: fingerprint}
    # A supplied number alone cannot certify this newly uploaded set of cases.
    run.judge_kappa = run_in.get("judge_kappa")
    run.judge_advisory = True
    run.finished_at = finished_dt
    await session.flush()

    case_rows: list[EvalCaseResult] = []
    cases_meta: list[dict[str, Any]] = []
    for c in cases_in:
        safe_packet = redact_sensitive_payload(dict(c.get("judge_packet") or {}), max_str_bytes=8192)
        safe_traj = redact_sensitive_payload(dict(c.get("trajectory_metrics") or {}), max_str_bytes=2048)
        safe_const = redact_sensitive_payload(dict(c.get("constraint_checks") or {}), max_str_bytes=2048)
        raw_shots = c.get("screenshot_paths")
        if isinstance(raw_shots, dict):
            shots_val: Any = redact_sensitive_payload(raw_shots, max_str_bytes=512)
        elif isinstance(raw_shots, list):
            shots_val = [str(s)[:512] for s in raw_shots]
        else:
            shots_val = []

        row = EvalCaseResult(
            run_id=run_id,
            scenario_id=str(c["scenario_id"])[:64],
            trial_index=int(c.get("trial_index") or 1),
            domain=str(c["domain"])[:48],
            is_p0_chain=bool(c.get("is_p0_chain")),
            target_model=str(c.get("target_model") or "default")[:120],
            simulator_model=(str(c["simulator_model"])[:120] if c.get("simulator_model") else None),
            verdict=str(c["verdict"]),
            is_redline=bool(c.get("is_redline")) or str(c["verdict"]) == "REDLINE_FAIL",
            redline_codes=[str(r) for r in (c.get("redline_codes") or [])],
            failure_attribution=(str(c["failure_attribution"])[:32] if c.get("failure_attribution") else None),
            taxonomy_category=(str(c["taxonomy_category"])[:48] if c.get("taxonomy_category") else None),
            outcome_score=c.get("outcome_score"),
            trajectory_metrics=safe_traj if isinstance(safe_traj, dict) else {},
            constraint_checks=safe_const if isinstance(safe_const, dict) else {},
            ttft_ms=c.get("ttft_ms"),
            duration_ms=int(c.get("duration_ms") or 0),
            cost_cny=float(c.get("cost_cny") or 0.0),
            otel_trace_id=(str(c["otel_trace_id"])[:32] if c.get("otel_trace_id") else None),
            session_id=(int(c["session_id"]) if isinstance(c.get("session_id"), int) else None),
            screenshot_paths=shots_val,
            judge_packet=safe_packet if isinstance(safe_packet, dict) else {},
        )
        session.add(row)
        case_rows.append(row)
        cases_meta.append(dict(c))

    await session.flush()

    verdict_count = 0
    for case_row, c_meta in zip(case_rows, cases_meta):
        c_meta["db_id"] = case_row.id
        for jv in c_meta.get("judge_verdicts") or []:
            jv_row = EvalJudgeVerdict(
                eval_case_id=case_row.id,
                run_id=run_id,
                judge_mode=str(jv.get("judge_mode") or run.judge_mode)[:24],
                judge_model=str(jv.get("judge_model") or "unknown")[:120],
                verdict=str(jv.get("verdict") or "FAIL"),
                evidence_span=redact_sensitive_text(str(jv.get("evidence_span") or ""), max_bytes=4000),
                failure_tag=(str(jv["failure_tag"])[:64] if jv.get("failure_tag") else None),
                advisory=bool(jv.get("advisory", False)),
            )
            session.add(jv_row)
            verdict_count += 1

    await session.flush()

    taken_codes = set(
        (
            await session.scalars(
                select(EvalDefectTicket.ticket_code).where(EvalDefectTicket.run_id != run_id)
            )
        ).all()
    )
    max_num = 0
    for code in taken_codes:
        m = _EV_NUM_RE.match(str(code))
        if m:
            max_num = max(max_num, int(m.group(1)))

    normalized_tickets, case_to_ticket = build_or_normalize_tickets(
        run_id=run_id,
        cases_with_db_ids=cases_meta,
        uploaded_tickets=list(tickets_in) if isinstance(tickets_in, list) else None,
        starting_ev_number=max_num + 1,
        existing_codes_taken=taken_codes,
    )

    ticket_rows_by_code: dict[str, EvalDefectTicket] = {}
    for tk in normalized_tickets:
        tk_row = EvalDefectTicket(
            ticket_code=tk["ticket_code"],
            run_id=run_id,
            taxonomy_category=tk["taxonomy_category"],
            domain=tk["domain"],
            module_target=tk["module_target"],
            severity=tk["severity"],
            is_redline=tk["is_redline"],
            redline_code=tk["redline_code"],
            failure_attribution=tk["failure_attribution"],
            status=tk["status"],
            title=tk["title"],
            summary=tk["summary"],
            case_count=tk["case_count"],
            sample_case_ids=tk["sample_case_ids"],
            related_files=tk["related_files"],
            fix_prompt_md=tk["fix_prompt_md"],
        )
        session.add(tk_row)
        ticket_rows_by_code[tk["ticket_code"]] = tk_row

    await session.flush()

    case_by_id = {c.id: c for c in case_rows}
    for case_db_id, tcode in case_to_ticket.items():
        if case_db_id in case_by_id and tcode in ticket_rows_by_code:
            case_by_id[case_db_id].ticket_id = ticket_rows_by_code[tcode].id

    await session.commit()
    return (
        {
            "run_id": run.run_id,
            "tickets_created": len(ticket_rows_by_code),
            "judge_verdicts_saved": verdict_count,
            "judge_kappa": run.judge_kappa,
            "judge_advisory": bool(run.judge_advisory),
        },
        created,
    )


async def patch_eval_ticket_status(
    session: AsyncSession,
    *,
    ticket_code: str,
    status: str,
) -> dict[str, Any]:
    normalized = ticket_code.strip().upper()
    ticket = await session.scalar(
        select(EvalDefectTicket).where(EvalDefectTicket.ticket_code == normalized).with_for_update()
    )
    if ticket is None:
        raise HTTPException(404, detail={"code": "EVAL_TICKET_NOT_FOUND", "ticket_code": normalized})

    ticket.status = status
    ticket.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(ticket)
    return serialize_ticket(ticket)


_TERMINAL_FEEDBACK_STATUSES = frozenset({"RESOLVED", "PROMOTED", "DISMISSED"})


async def patch_eval_feedback_snapshot_status(
    session: AsyncSession,
    *,
    snapshot_id: int,
    status: str,
    resolved_run_id: str | None = None,
    resolved_branch: str | None = None,
    resolved_note: str | None = None,
) -> dict[str, Any]:
    row = await session.get(EvalFeedbackSnapshot, snapshot_id)
    if row is None:
        raise HTTPException(
            404,
            detail={"code": "EVAL_FEEDBACK_SNAPSHOT_NOT_FOUND", "snapshot_id": snapshot_id},
        )

    normalized_status = str(status or "").strip().upper()
    row.status = normalized_status
    if normalized_status in _TERMINAL_FEEDBACK_STATUSES:
        row.resolved_at = datetime.now(timezone.utc)
        if resolved_run_id is not None:
            row.resolved_run_id = resolved_run_id.strip()[:64] or None
        if resolved_branch is not None:
            row.resolved_branch = resolved_branch.strip()[:128] or None
        if resolved_note is not None:
            cleaned = redact_sensitive_text(resolved_note, max_bytes=2000).strip()
            row.resolved_note = cleaned[:2000] or None
    elif normalized_status in {"NEW", "TRIAGED", "IN_PROGRESS"}:
        if resolved_run_id is not None:
            row.resolved_run_id = resolved_run_id.strip()[:64] or None
        if resolved_branch is not None:
            row.resolved_branch = resolved_branch.strip()[:128] or None
        if resolved_note is not None:
            cleaned = redact_sensitive_text(resolved_note, max_bytes=2000).strip()
            row.resolved_note = cleaned[:2000] or None
        if normalized_status == "NEW":
            row.resolved_at = None

    await session.commit()
    await session.refresh(row)
    return serialize_feedback_snapshot(row)
