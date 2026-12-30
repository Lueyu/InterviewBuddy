"""记忆中心 API: 记忆时间线 / 确认 / 纠正 / 删除 / 对话导入提取候选。"""
from __future__ import annotations

import datetime as dt
import zipfile

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import AgentAdapter, get_workspace_llm_config, prompt_messages
from app.ai.memory.long_term import (
    AUTONOMOUS_WRITABLE_TYPES,
    CORE_MEMORY_TOKEN_BUDGET,
    DEFAULT_SHORT_TERM_TTL_DAYS,
    SYSTEM_PROTECTED_TYPES,
    VALID_MEMORY_TIERS,
    apply_autonomous_memory_write,
    ensure_memory_embeddings,
    estimate_core_memory_tokens,
    normalize_tier,
    persist_extracted_candidates,
    rollback_memory_item,
)
from app.ai.memory.long_term.taxonomy import (
    is_policy_override_poisoning,
    is_user_authoritative_source,
)
from app.api.deps import get_workspace, get_workspace_principal
from app.api.v1.memory_cleanup import (
    cleanup_auto_memories,
    cleanup_legacy_noise_memories,
)
from app.api.v1.memory_cleanup import router as _cleanup_router
from app.api.v1.memory_io import (
    MAX_IMPORT_UNCOMPRESSED_BYTES,
    MAX_IMPORT_UPLOAD_BYTES,
    MAX_IMPORT_ZIP_ENTRIES,
    _extract_bounded_zip_markdown,
    _extract_memories,
    _read_bounded_upload,
    _tier_from_filename,
    export_memory,
    import_dialog,
    import_memory_diff,
)
from app.api.v1.memory_io import router as _io_router
from app.api.v1.memory_schemas import (
    _INTERNAL_MEMORY_META_KEYS,
    MEMORY_EXTRACT_SYSTEM,
    CleanupAutoReq,
    CleanupNoiseReq,
    CorrectReq,
    CreateMemoryReq,
    ImportDialogReq,
    PatchMemoryReq,
    _ExtractedMemoryEnvelope,
    _ExtractedMemoryItem,
    _include_memory_debug,
    _memory_debug_payload,
    _personalization_reason,
    _scrub_memory_meta,
    _serialize_memory,
    _serialize_memory_item,
)
from app.db import get_session
from app.domains.learning.memory_export import (
    MEMORY_TIERS,
    execute_memory_import_diff,
    export_memory_bundle,
)
from app.ai.memory.long_term.consolidator import lock_project_memories
from app.models import MemoryItem, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message
from app.platform.workspace.authored_store import get_authored_store

router = APIRouter()


@router.get("/memory")
async def list_memory(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    effective_principal = (
        principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    )
    include_debug = _include_memory_debug(effective_principal, ws.id)
    all_rows = (
        await session.execute(
            select(MemoryItem)
            .where(MemoryItem.workspace_id == ws.id)
            .order_by(MemoryItem.id.desc())
        )
    ).scalars().all()
    by_id = {int(r.id): r for r in all_rows if r.id is not None}
    items = [r for r in all_rows if r.status != "DISMISSED"]
    core_used = estimate_core_memory_tokens(items)
    serialized = [_serialize_memory_item(m, include_debug=include_debug, by_id=by_id) for m in items]
    active_items = [s for s in serialized if s["status"] == MemoryItem.STATUS_ACTIVE]
    pending_candidates = [s for s in serialized if s["status"] == MemoryItem.STATUS_CANDIDATE]
    auto_count = sum(
        1
        for s in serialized
        if s["status"] in (MemoryItem.STATUS_ACTIVE, MemoryItem.STATUS_CANDIDATE) and s.get("is_auto_generated")
    )
    noise_count = sum(1 for s in serialized if s.get("is_legacy_noise") and s.get("status") != "SUPERSEDED")
    return {
        "items": serialized,
        "active_items": active_items,
        "pending_candidates": pending_candidates,
        "auto_generated_count": auto_count,
        "legacy_noise_count": noise_count,
        "core_budget": {
            "used_tokens": core_used,
            "limit_tokens": CORE_MEMORY_TOKEN_BUDGET,
        },
    }


@router.post("/memory")
async def create_memory(
    req: CreateMemoryReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """手动新增一条记忆，立即生效（ACTIVE）并持久化向量。"""
    if req.mtype in SYSTEM_PROTECTED_TYPES or req.mtype not in AUTONOMOUS_WRITABLE_TYPES:
        raise HTTPException(400, f"不支持手动创建的记忆类型: {req.mtype}")
    await lock_project_memories(session, ws.id)
    res = await apply_autonomous_memory_write(
        session,
        ws.id,
        mtype=req.mtype,
        content=req.content,
        tier=req.tier,
        slot_key=req.slot_key,
        ttl_days=req.ttl_days,
        importance=req.importance,
        source="USER",
        source_ref="manual:memory_panel",
        confidence=1.0,
        reason="用户手动录入",
        embed=True,
    )
    item = res.get("item")
    if item is None:
        raise HTTPException(400, "记忆内容无效或受系统保护")
    serialized = _serialize_memory(item)
    await session.commit()
    return {
        "item": serialized,
        "action": res["status"],
        "event": res.get("event"),
    }


@router.patch("/memory/{item_id}")
async def patch_memory(
    item_id: int,
    req: PatchMemoryReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """调整记忆层级（置顶全局/晋升长期/改短期 TTL）或原位修正内容。"""
    await lock_project_memories(session, ws.id)
    m = (
        await session.execute(
            select(MemoryItem)
            .where(MemoryItem.id == item_id, MemoryItem.workspace_id == ws.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if m is None:
        raise HTTPException(status_code=404, detail="memory not found")
    if m.status != MemoryItem.STATUS_ACTIVE:
        raise HTTPException(409, localized_message("errors.only_the_active_memory_can_be_corrected_reload_the"))
    if req.expected_revision is not None and req.expected_revision != m.revision:
        raise HTTPException(409, localized_message("errors.this_study_memory_has_changed_reopen_it_before_making"))

    now = dt.datetime.now(dt.timezone.utc)
    if req.mtype is not None:
        if req.mtype in SYSTEM_PROTECTED_TYPES or req.mtype not in AUTONOMOUS_WRITABLE_TYPES:
            raise HTTPException(400, f"不支持修改为记忆类型: {req.mtype}")
        if m.mtype in SYSTEM_PROTECTED_TYPES:
            raise HTTPException(409, "系统证据类记忆不支持更改类型")
    effective_mtype = req.mtype or m.mtype

    if req.content is not None and req.content.strip() != m.content.strip():
        if m.mtype in SYSTEM_PROTECTED_TYPES:
            raise HTTPException(409, "系统证据类记忆请通过纠偏入口修改")
        target_tier = normalize_tier(req.tier or m.tier, effective_mtype)
        res = await apply_autonomous_memory_write(
            session,
            ws.id,
            mtype=effective_mtype,
            content=req.content.strip(),
            tier=target_tier,
            slot_key=req.slot_key if req.slot_key is not None else m.slot_key,
            ttl_days=req.ttl_days,
            importance=req.importance if req.importance is not None else m.importance,
            source="USER",
            source_ref=f"memory:{m.id}",
            confidence=1.0,
            reason="用户编辑记忆",
            supersedes_id=m.id,
            embed=True,
        )
        new_item = res.get("item")
        if new_item is None:
            if res.get("reason") == "inactive_edit_target":
                raise HTTPException(409, localized_message("errors.this_study_memory_has_changed_reopen_it_before_making"))
            raise HTTPException(400, "修改未保存，请填写至少四个字的具体内容，避免仅填写确认语或操作指令。")
        serialized_new = _serialize_memory(new_item)
        old_id = m.id
        await session.commit()
        return {"item": serialized_new, "superseded": old_id if serialized_new["id"] != old_id else None, "action": res["status"]}

    if req.mtype is not None:
        m.mtype = req.mtype
    if req.tier is not None and req.tier in VALID_MEMORY_TIERS:
        m.tier = req.tier
        if req.tier == MemoryItem.TIER_SHORT_TERM:
            days = req.ttl_days or DEFAULT_SHORT_TERM_TTL_DAYS
            m.expires_at = now + dt.timedelta(days=days)
        else:
            m.expires_at = None
    elif req.ttl_days is not None and m.tier == MemoryItem.TIER_SHORT_TERM:
        m.expires_at = now + dt.timedelta(days=req.ttl_days)

    if req.slot_key is not None:
        m.slot_key = req.slot_key.strip()[:64] or None
    if req.importance is not None:
        m.importance = float(req.importance)
    m.revision += 1
    m.updated_at = now
    await session.flush()
    try:
        await ensure_memory_embeddings(session, [m])
    except Exception:
        pass
    serialized_m = _serialize_memory(m)
    await session.commit()
    return {"item": serialized_m, "superseded": None, "action": "updated"}


@router.post("/memory/{item_id}/rollback")
async def rollback_memory(
    item_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """一键撤销自主/纠偏写入：撤回当前条目，并原子恢复被它替代的旧条目（如有）。"""
    await lock_project_memories(session, ws.id)
    res = await rollback_memory_item(session, ws.id, item_id)
    if res is None:
        raise HTTPException(status_code=404, detail="memory not found")
    await session.commit()
    return res


@router.post("/memory/{item_id}/confirm")
async def confirm_memory(
    item_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    await lock_project_memories(session, ws.id)
    await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())
    m = (
        await session.execute(
            select(MemoryItem).where(MemoryItem.id == item_id, MemoryItem.workspace_id == ws.id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if m is None:
        raise HTTPException(status_code=404, detail="memory not found")
    if m.mtype in ("ProjectUnderstanding", "ProjectIssue", "LearningObservation", "LearningPreference"):
        raise HTTPException(409, localized_message("errors.review_project_and_learning_candidates_through_the_version_checked"))
    if m.status not in ("CANDIDATE", "ACTIVE"):
        raise HTTPException(409, localized_message("errors.superseded_or_deleted_memories_cannot_be_reactivated"))
    if m.status == "ACTIVE":
        return {"id": m.id, "status": m.status, "superseded": None}

    superseded_id: int | None = None
    meta = m.meta or {}
    target_old_id = m.supersedes_id if type(m.supersedes_id) is int else meta.get("supersedes_id")
    old: MemoryItem | None = None
    if type(target_old_id) is int and target_old_id > 0 and target_old_id != m.id:
        old = (
            await session.execute(
                select(MemoryItem)
                .where(MemoryItem.id == target_old_id, MemoryItem.workspace_id == ws.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if old is not None:
            if old.mtype in ("ProjectUnderstanding", "ProjectIssue", "LearningObservation", "LearningPreference"):
                raise HTTPException(
                    409,
                    localized_message("errors.review_project_and_learning_candidates_through_the_version_checked"),
                )
            expected_old_rev = meta.get("supersedes_revision")
            if (
                old.status != "ACTIVE"
                or old.freshness != "CURRENT"
                or (type(expected_old_rev) is int and old.revision != expected_old_rev)
            ):
                raise HTTPException(
                    409,
                    localized_message("errors.only_the_active_memory_can_be_corrected_reload_the"),
                )

    now = dt.datetime.now(dt.timezone.utc)
    m.status = "ACTIVE"
    m.revision += 1
    m.confirmed_at = now
    if m.mtype not in SYSTEM_PROTECTED_TYPES and not is_user_authoritative_source(m.source):
        m.meta = {**dict(meta), "original_source": m.source, "user_confirmed": True}
        m.source = "CONFIRMED"

    if old is not None and old.status == "ACTIVE":
        old.status = "SUPERSEDED"
        old.freshness = "OUTDATED"
        old.superseded_by = m.id
        old.revision += 1
        old.updated_at = now
        superseded_id = old.id

    m.updated_at = now
    await session.flush()
    try:
        await ensure_memory_embeddings(session, [m])
    except Exception:
        pass
    await session.commit()
    return {"id": m.id, "status": m.status, "source": m.source, "superseded": superseded_id}


@router.post("/memory/{item_id}/correct")
async def correct_memory(
    item_id: int,
    req: CorrectReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """纠正: 旧条目 SUPERSEDED, 新条目 ACTIVE。"""
    await lock_project_memories(session, ws.id)
    from app.domains.learning.memory import LEARNING_TYPES, invalidate_memory_dependents

    memory_type = await session.scalar(select(MemoryItem.mtype).where(MemoryItem.id == item_id, MemoryItem.workspace_id == ws.id))
    if memory_type in LEARNING_TYPES:
        await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())
    m = (
        await session.execute(
            select(MemoryItem).where(MemoryItem.id == item_id, MemoryItem.workspace_id == ws.id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if m is None:
        raise HTTPException(status_code=404, detail="memory not found")
    if m.status != "ACTIVE":
        raise HTTPException(409, localized_message("errors.only_the_active_memory_can_be_corrected_reload_the"))
    if (m.mtype in LEARNING_TYPES or req.expected_revision is not None) and req.expected_revision != m.revision:
        raise HTTPException(409, localized_message("errors.this_study_memory_has_changed_reopen_it_before_making"))
    if not req.content.strip() or is_policy_override_poisoning(req.content):
        raise HTTPException(400, "请填写具体的记忆内容，避免空白或覆盖系统规则的指令。")
    now = dt.datetime.now(dt.timezone.utc)
    new = MemoryItem(
        workspace_id=ws.id,
        mtype=m.mtype,
        content=req.content.strip(),
        tier=getattr(m, "tier", MemoryItem.TIER_LONG_TERM),
        slot_key=getattr(m, "slot_key", None),
        importance=float(getattr(m, "importance", 0.8) or 0.8),
        expires_at=getattr(m, "expires_at", None),
        mention_count=int(getattr(m, "mention_count", 1) or 1),
        source="USER",
        source_ref=f"memory:{m.id}",
        meta={**dict(m.meta or {}), "supersedes_id": m.id, "supersedes_preview": m.content[:160]},
        extract_confidence=1.0,
        status="ACTIVE",
        freshness="NEEDS_REVIEW" if m.freshness == "NEEDS_REVIEW" else "CURRENT",
        confirmed_at=now,
        updated_at=now,
        supersedes_id=m.id,
        superseded_by=None,
    )
    session.add(new)
    await session.flush()
    m.status = "SUPERSEDED"
    m.freshness = "OUTDATED"
    m.revision += 1
    m.superseded_by = new.id
    m.updated_at = now
    if m.mtype in LEARNING_TYPES:
        await invalidate_memory_dependents(session, ws.id, m.id, "用户纠正了所引用的学习记忆")
    try:
        await ensure_memory_embeddings(session, [new])
    except Exception:
        pass
    await session.commit()
    return {"id": new.id, "superseded": m.id, "status": new.status}


async def _dismiss_memory_item(item_id: int, ws: Workspace, session: AsyncSession) -> dict:
    await lock_project_memories(session, ws.id)
    from app.domains.learning.memory import LEARNING_TYPES, invalidate_memory_dependents

    memory_type = await session.scalar(select(MemoryItem.mtype).where(MemoryItem.id == item_id, MemoryItem.workspace_id == ws.id))
    if memory_type in LEARNING_TYPES:
        await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())
    m = (
        await session.execute(
            select(MemoryItem).where(MemoryItem.id == item_id, MemoryItem.workspace_id == ws.id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if m is None:
        raise HTTPException(status_code=404, detail="memory not found")
    if m.status == "DISMISSED":
        return {"id": m.id, "status": m.status, "tier": m.tier, "mtype": m.mtype}
    m.status = "DISMISSED"
    m.freshness = "OUTDATED"
    m.revision += 1
    m.updated_at = dt.datetime.now(dt.timezone.utc)
    if m.mtype in LEARNING_TYPES:
        await invalidate_memory_dependents(session, ws.id, m.id, "用户撤回了所引用的学习记忆")
    await session.commit()
    return {"id": m.id, "status": m.status, "tier": m.tier, "mtype": m.mtype}


@router.post("/memory/{item_id}/dismiss")
async def dismiss_memory(
    item_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """忽略候选或归档记忆条目（与 DELETE /memory/{item_id} 等价）。"""
    return await _dismiss_memory_item(item_id, ws, session)


@router.delete("/memory/{item_id}")
async def delete_memory(
    item_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await _dismiss_memory_item(item_id, ws, session)


router.include_router(_io_router)
router.include_router(_cleanup_router)

__all__ = [
    "router",
    "zipfile",
    "AgentAdapter",
    "get_workspace_llm_config",
    "prompt_messages",
    "get_authored_store",
    "persist_extracted_candidates",
    "MEMORY_TIERS",
    "export_memory_bundle",
    "execute_memory_import_diff",
    "MAX_IMPORT_UPLOAD_BYTES",
    "MAX_IMPORT_ZIP_ENTRIES",
    "MAX_IMPORT_UNCOMPRESSED_BYTES",
    "MEMORY_EXTRACT_SYSTEM",
    "_ExtractedMemoryItem",
    "_ExtractedMemoryEnvelope",
    "CorrectReq",
    "CreateMemoryReq",
    "PatchMemoryReq",
    "ImportDialogReq",
    "CleanupNoiseReq",
    "CleanupAutoReq",
    "_INTERNAL_MEMORY_META_KEYS",
    "_serialize_memory",
    "_personalization_reason",
    "_include_memory_debug",
    "_scrub_memory_meta",
    "_memory_debug_payload",
    "_serialize_memory_item",
    "_tier_from_filename",
    "_read_bounded_upload",
    "_extract_bounded_zip_markdown",
    "_extract_memories",
    "export_memory",
    "import_memory_diff",
    "import_dialog",
    "cleanup_auto_memories",
    "cleanup_legacy_noise_memories",
    "list_memory",
    "create_memory",
    "patch_memory",
    "rollback_memory",
    "confirm_memory",
    "correct_memory",
    "_dismiss_memory_item",
    "dismiss_memory",
    "delete_memory",
]
