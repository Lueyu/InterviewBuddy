"""Memory auto-written and legacy noise cleanup sub-router."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.long_term import SYSTEM_PROTECTED_TYPES
from app.ai.memory.long_term.taxonomy import (
    USER_AUTHORITATIVE_SOURCES,
    detect_legacy_noise_memory,
    is_auto_generated_source,
    is_user_authoritative_source,
)
from app.api.deps import get_workspace
from app.api.v1.memory_schemas import CleanupAutoReq, CleanupNoiseReq
from app.db import get_session
from app.ai.memory.long_term.consolidator import lock_project_memories
from app.models import MemoryItem, Workspace

router = APIRouter()


@router.post("/memory/cleanup-auto")
async def cleanup_auto_memories(
    req: CleanupAutoReq | None = None,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Archive AI auto-written & noise memories while strictly preserving USER/MANUAL/CONFIRMED & system facts."""
    dry_run = bool(req.dry_run) if req is not None else False
    if req is not None and req.include_sources is not None:
        protected_sources = USER_AUTHORITATIVE_SOURCES | {"SYSTEM"}
        target_sources = {
            s.strip().upper()
            for s in req.include_sources
            if isinstance(s, str) and s.strip() and s.strip().upper() not in protected_sources
        }
    else:
        target_sources = {"AI_AUTO"}

    if not dry_run:
        await lock_project_memories(session, ws.id)

    stmt = (
        select(MemoryItem)
        .where(
            MemoryItem.workspace_id == ws.id,
            MemoryItem.status.notin_((MemoryItem.STATUS_DISMISSED, MemoryItem.STATUS_SUPERSEDED)),
        )
        .order_by(MemoryItem.id.desc())
    )
    if not dry_run:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    rows = (await session.execute(stmt)).scalars().all()

    matched_rows: list[MemoryItem] = []
    preview_items: list[dict] = []
    for row in rows:
        raw_meta = row.meta if isinstance(row.meta, dict) else {}
        is_noise, noise_reason = detect_legacy_noise_memory(
            row.mtype, row.content, source=row.source, meta=raw_meta
        )
        norm_source = (row.source or "").strip().upper()
        is_user_confirmed = is_user_authoritative_source(norm_source) or bool(raw_meta.get("user_confirmed"))
        is_system_evidenced = (row.mtype in SYSTEM_PROTECTED_TYPES) or (norm_source == "SYSTEM")

        match_reason: str | None = None
        if is_noise:
            match_reason = noise_reason or "低价值或无效噪音记忆"
        elif not is_user_confirmed and not is_system_evidenced and norm_source in target_sources:
            match_reason = "自动写入记忆（未经手动确认）"

        if match_reason is None:
            continue
        matched_rows.append(row)
        if len(preview_items) < 100:
            preview_items.append(
                {
                    "id": row.id,
                    "mtype": row.mtype,
                    "tier": getattr(row, "tier", MemoryItem.TIER_LONG_TERM),
                    "status": row.status,
                    "source": row.source,
                    "content": (row.content or "")[:240],
                    "is_auto_generated": is_auto_generated_source(row.source) and not bool(raw_meta.get("user_confirmed")),
                    "is_legacy_noise": is_noise,
                    "reason": match_reason,
                }
            )

    matched_ids = {r.id for r in matched_rows}
    if dry_run:
        remaining_active = sum(
            1 for r in rows if r.status == MemoryItem.STATUS_ACTIVE and r.id not in matched_ids
        )
        return {
            "dry_run": True,
            "matched_count": len(matched_rows),
            "archived_count": 0,
            "archived_ids": [],
            "preview_items": preview_items,
            "remaining_active_count": remaining_active,
        }

    now = dt.datetime.now(dt.timezone.utc)
    archived_ids: list[int] = []
    for row in matched_rows:
        row.status = MemoryItem.STATUS_DISMISSED
        row.freshness = "OUTDATED"
        row.revision = (row.revision or 1) + 1
        row.updated_at = now
        archived_ids.append(row.id)
    await session.commit()
    remaining_active = sum(1 for r in rows if r.status == MemoryItem.STATUS_ACTIVE)
    return {
        "dry_run": False,
        "matched_count": len(matched_rows),
        "archived_count": len(archived_ids),
        "archived_ids": archived_ids,
        "preview_items": preview_items,
        "remaining_active_count": remaining_active,
    }


@router.post("/memory/cleanup-noise")
async def cleanup_legacy_noise_memories(
    req: CleanupNoiseReq | None = None,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Soft-archive legacy low-value noise memories (activity logs, blank feedback, README copies)."""
    await lock_project_memories(session, ws.id)
    target_ids = set(int(i) for i in (req.ids or []) if isinstance(i, int) and i > 0) if req else set()
    rows = (
        await session.execute(
            select(MemoryItem)
            .where(MemoryItem.workspace_id == ws.id, MemoryItem.status != "DISMISSED")
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    archived_ids: list[int] = []
    for row in rows:
        is_noise, _ = detect_legacy_noise_memory(
            row.mtype, row.content, source=row.source, meta=row.meta if isinstance(row.meta, dict) else None
        )
        if not is_noise:
            continue
        if target_ids and row.id not in target_ids:
            continue
        row.status = "DISMISSED"
        row.freshness = "OUTDATED"
        row.revision = (row.revision or 1) + 1
        archived_ids.append(row.id)
    await session.commit()
    return {"archived_count": len(archived_ids), "archived_ids": archived_ids}
