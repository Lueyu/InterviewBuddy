"""DB-only permanent regression promotion for verified EV-xx defect tickets.

Strictly DB-only: NEVER imports `server/acceptance/` or `scripts/` and NEVER writes files on disk.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.diagnostics import redact_sensitive_payload
from app.models.eval import EvalDefectTicket


def _extract_case_key(ticket_code: str, item: dict[str, Any], idx: int) -> str:
    safe_item = redact_sensitive_payload(item, max_str_bytes=512)
    if isinstance(safe_item, dict):
        explicit = str(safe_item.get("case_key") or "").strip()
        if explicit:
            return explicit[:128]
        inp = safe_item.get("input") if isinstance(safe_item.get("input"), dict) else {}
        scenario_id = str(safe_item.get("scenario_id") or inp.get("scenario_id") or "").strip()
        if scenario_id:
            return f"eval-{ticket_code.lower()}-{scenario_id.lower()}"[:128]
    return f"eval-{ticket_code.lower()}-case-{idx}"[:128]


async def promote_ticket_to_regression(
    session: AsyncSession,
    *,
    ticket_code: str,
    recheck_run_id: str,
    recheck_passed: bool,
    regression_cases: list[dict[str, Any]],
) -> EvalDefectTicket:
    """Record DB-only regression promotion on `EvalDefectTicket`, gating strictly on `recheck_passed is True`."""
    normalized_code = ticket_code.strip().upper()
    ticket = await session.scalar(
        select(EvalDefectTicket).where(EvalDefectTicket.ticket_code == normalized_code).with_for_update()
    )
    if ticket is None:
        raise HTTPException(404, detail={"code": "EVAL_TICKET_NOT_FOUND", "ticket_code": normalized_code})

    if recheck_passed is not True:
        raise HTTPException(
            409,
            detail={
                "code": "RECHECK_REQUIRED",
                "message": "Ticket cannot be promoted until `recheck <EV-id>` passes with zero redlines.",
                "ticket_code": normalized_code,
            },
        )

    existing_keys = [str(k) for k in (ticket.promoted_case_keys or []) if str(k).strip()]
    merged_keys = list(existing_keys)
    seen = set(existing_keys)
    for idx, item in enumerate(regression_cases or [], start=1):
        if not isinstance(item, dict):
            continue
        key = _extract_case_key(normalized_code, item, idx)
        if key not in seen:
            seen.add(key)
            merged_keys.append(key)

    if not merged_keys:
        merged_keys.append(f"eval-{normalized_code.lower()}-recheck")

    now_utc = datetime.now(timezone.utc)
    ticket.recheck_run_id = str(recheck_run_id).strip()[:64]
    ticket.recheck_passed = True
    ticket.promoted_case_keys = merged_keys
    ticket.status = "PROMOTED"
    ticket.promoted_at = now_utc
    ticket.updated_at = now_utc

    await session.commit()
    await session.refresh(ticket)
    return ticket
