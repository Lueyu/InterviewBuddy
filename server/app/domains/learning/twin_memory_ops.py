"""Twin fact correction and delivery habit dismissal ops with locking, poisoning, and revision guards."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.tools.generic.search_links import parse_positive_int
from app.ai.memory.long_term.taxonomy import is_policy_override_poisoning
from app.domains.learning.delivery_habits import dismiss_habit_observation
from app.domains.learning.memory import invalidate_memory_dependents
from app.ai.memory.long_term.consolidator import lock_project_memories
from app.models import MemoryItem, Workspace
from app.platform.workspace.authored_store import (
    AuthoredSecretRejectedError,
    ensure_no_authored_secrets,
)


def _validate_memory_id(val: Any) -> int:
    parsed = parse_positive_int(val)
    if parsed is None:
        raise ValueError("memory_id must be a positive integer")
    return parsed


PositiveMemoryId = Annotated[int, BeforeValidator(_validate_memory_id)]


class CorrectFactArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_id: PositiveMemoryId
    corrected_content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class DismissHabitArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_id: PositiveMemoryId


def _ws_id(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _principal_from_ctx(ctx: Any, ws: Workspace) -> PolicyPrincipal:
    raw_tier = str(getattr(ctx, "account_tier", "standard") or "standard")
    return PolicyPrincipal(
        is_owner=bool(getattr(ctx, "is_owner", False)),
        is_demo=bool(getattr(ctx, "is_demo", False) or getattr(ws, "is_demo", False) or ws.slug == "demo"),
        channel=str(getattr(ctx, "channel", "web") or "web"),
        account_id=getattr(ctx, "account_id", None),
        workspace_id=ws.id,
        auth_method=str(getattr(ctx, "auth_method", "pat") or "pat"),
        account_tier="developer" if raw_tier == "developer" else "standard",
    )


async def correct_fact_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    """Correct an active twin fact memory with locking, poisoning check, provenance trail, and undo."""
    args = params if isinstance(params, CorrectFactArgs) else CorrectFactArgs.model_validate(params)
    clean_content = args.corrected_content.strip()
    if not clean_content:
        return {"ok": False, "status": "error", "error_code": "INVALID_CONTENT", "message": "纠偏内容不能为空。"}
    try:
        ensure_no_authored_secrets(clean_content)
    except (AuthoredSecretRejectedError, ValueError) as exc:
        return {"ok": False, "status": "error", "error_code": "SECRET_REJECTED", "message": str(exc)}
    if is_policy_override_poisoning(clean_content):
        return {
            "ok": False,
            "status": "error",
            "error_code": "POLICY_OVERRIDE_REJECTED",
            "message": "拒绝写入可能覆盖评分或系统规则的纠偏内容。",
        }

    ws_id = _ws_id(ctx)
    await lock_project_memories(session, ws_id)
    old_mem = await session.scalar(
        select(MemoryItem)
        .where(MemoryItem.id == args.memory_id, MemoryItem.workspace_id == ws_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if old_mem is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "MEMORY_NOT_FOUND",
            "message": f"未找到记忆 #{args.memory_id} 或不属于当前工作区。",
        }
    if old_mem.status != MemoryItem.STATUS_ACTIVE:
        return {
            "ok": False,
            "status": "error",
            "error_code": "MEMORY_NOT_ACTIVE",
            "message": f"记忆 #{args.memory_id} 当前状态为 {old_mem.status}，仅活跃记忆支持纠偏。",
        }

    now = datetime.now(timezone.utc)
    new_mem = MemoryItem(
        workspace_id=ws_id,
        mtype=old_mem.mtype,
        content=clean_content,
        tier=old_mem.tier,
        slot_key=None,
        source="user_statement",
        source_ref=f"correction:{old_mem.id}",
        status=MemoryItem.STATUS_ACTIVE,
        supersedes_id=old_mem.id,
        meta={**(old_mem.meta or {}), "provenance": "user_statement", "corrected": True},
        confirmed_at=now,
        freshness="CURRENT",
        revision=1,
    )
    session.add(new_mem)
    await session.flush()

    prev_status = old_mem.status
    prev_freshness = str(old_mem.freshness or "CURRENT")
    old_mem.status = MemoryItem.STATUS_SUPERSEDED
    old_mem.superseded_by = new_mem.id
    old_mem.freshness = "OUTDATED"
    old_mem.revision = int(old_mem.revision or 1) + 1
    old_mem.updated_at = now
    await invalidate_memory_dependents(session, ws_id, old_mem.id, reason="user_fact_correction")
    await session.flush()

    return {
        "ok": True,
        "old_memory_id": int(old_mem.id),
        "new_memory_id": int(new_mem.id),
        "content": new_mem.content,
        "provenance": "user_statement",
        "target_ref": f"memory:{old_mem.id}",
        "before": {
            "old_memory_id": int(old_mem.id),
            "new_memory_id": int(new_mem.id),
            "prev_status": prev_status,
            "prev_freshness": prev_freshness,
            "old_applied_revision": int(old_mem.revision),
            "new_applied_revision": int(new_mem.revision or 1),
        },
        "after": {"old_memory_id": int(old_mem.id), "new_memory_id": int(new_mem.id), "content": new_mem.content},
        "summary": f"已纠偏记忆 #{old_mem.id} -> #{new_mem.id}。",
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_correct_fact_op(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id = _ws_id(ctx)
    old_id = parse_positive_int(before.get("old_memory_id"))
    new_id = parse_positive_int(before.get("new_memory_id"))
    old_expected_rev = before.get("old_applied_revision")
    new_expected_rev = before.get("new_applied_revision")
    await lock_project_memories(session, ws_id)

    new_row = None
    old_row = None
    if new_id is not None:
        new_row = await session.scalar(
            select(MemoryItem)
            .where(MemoryItem.id == new_id, MemoryItem.workspace_id == ws_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if new_row is not None and int(new_row.revision or 0) != int(new_expected_rev or -1):
            return {
                "ok": False,
                "status": "error",
                "error_code": "UNDO_CONFLICT",
                "message": "纠偏生成的新记忆已有后续修改，已跳过自动撤销。",
            }
    if old_id is not None:
        old_row = await session.scalar(
            select(MemoryItem)
            .where(MemoryItem.id == old_id, MemoryItem.workspace_id == ws_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if old_row is not None and int(old_row.revision or 0) != int(old_expected_rev or -1):
            return {
                "ok": False,
                "status": "error",
                "error_code": "UNDO_CONFLICT",
                "message": "原记忆在纠偏后已有后续修改，已跳过自动撤销。",
            }

    now = datetime.now(timezone.utc)
    if new_row is not None:
        new_row.status = MemoryItem.STATUS_DISMISSED
        new_row.freshness = "OUTDATED"
        new_row.revision = int(new_row.revision or 1) + 1
        new_row.updated_at = now
    if old_row is not None:
        old_row.status = str(before.get("prev_status") or MemoryItem.STATUS_ACTIVE)
        old_row.freshness = str(before.get("prev_freshness") or "CURRENT")
        old_row.superseded_by = None
        old_row.revision = int(old_row.revision or 1) + 1
        old_row.updated_at = now
    await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def dismiss_habit_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    """Dismiss a delivery habit observation under lock with revision-guarded undo support."""
    args = params if isinstance(params, DismissHabitArgs) else DismissHabitArgs.model_validate(params)
    ws_id = _ws_id(ctx)
    ws = await session.get(Workspace, ws_id)
    if ws is None:
        return {"ok": False, "status": "error", "error_code": "WORKSPACE_NOT_FOUND", "message": "工作区不存在。"}
    await lock_project_memories(session, ws_id)
    existing = await session.scalar(
        select(MemoryItem)
        .where(MemoryItem.id == args.memory_id, MemoryItem.workspace_id == ws_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if existing is None or (existing.meta or {}).get("category") != "delivery_habit":
        return {
            "ok": False,
            "status": "error",
            "error_code": "HABIT_NOT_FOUND",
            "message": f"未找到表达习惯观察 #{args.memory_id}。",
        }
    before_snap = {
        "memory_id": int(existing.id),
        "prev_status": existing.status,
        "prev_meta": dict(existing.meta or {}),
    }
    try:
        out = await dismiss_habit_observation(
            session,
            ws_id,
            args.memory_id,
            principal=_principal_from_ctx(ctx, ws),
            runtime=RuntimeCapabilities(),
            pack_id=str(getattr(ws, "pack_id", "") or "ai-engineering"),
            record_audit=False,
        )
    except PermissionError as exc:
        return {"ok": False, "status": "error", "error_code": "POLICY_DENIED", "message": str(exc)}
    before_snap["applied_revision"] = int(existing.revision or 1)
    return {
        "ok": True,
        **out,
        "target_ref": f"memory:{args.memory_id}",
        "before": before_snap,
        "after": out,
        "summary": f"已忽略表达习惯提醒 #{args.memory_id}。",
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_dismiss_habit_op(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id = _ws_id(ctx)
    mid = parse_positive_int(before.get("memory_id"))
    if mid is None:
        return {"ok": True, "client_effects": [{"type": "refresh_context"}]}
    await lock_project_memories(session, ws_id)
    row = await session.scalar(
        select(MemoryItem)
        .where(MemoryItem.id == mid, MemoryItem.workspace_id == ws_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is not None:
        if int(row.revision or 0) != int(before.get("applied_revision") or -1):
            return {
                "ok": False,
                "status": "error",
                "error_code": "UNDO_CONFLICT",
                "message": "该表达习惯记忆在忽略后已有后续修改，已跳过自动撤销。",
            }
        if isinstance(before.get("prev_meta"), dict):
            row.status = str(before.get("prev_status") or MemoryItem.STATUS_ACTIVE)
            row.meta = dict(before["prev_meta"])
            row.revision = int(row.revision or 1) + 1
            row.updated_at = datetime.now(timezone.utc)
            await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


__all__ = [
    "CorrectFactArgs",
    "DismissHabitArgs",
    "correct_fact_op",
    "dismiss_habit_op",
    "undo_correct_fact_op",
    "undo_dismiss_habit_op",
]
