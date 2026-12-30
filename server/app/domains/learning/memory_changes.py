"""Apply reviewed memory changes atomically, with undo scoped to the resulting revisions."""
from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.long_term import (
    AUTONOMOUS_WRITABLE_TYPES,
    VALID_MEMORY_TIERS,
    apply_autonomous_memory_write,
    rollback_memory_item,
)
from app.ai.memory.long_term.taxonomy import MAX_MANUAL_MEMORY_CHARS
from app.ai.memory.long_term.consolidator import lock_project_memories
from app.domains.study.plugin_resources import undo_create_plan_task
from app.domains.learning.memory import LEARNING_TYPES, invalidate_memory_dependents
from app.models import MemoryItem


async def _current_row(session: AsyncSession, ws_id: int, row_id: int) -> MemoryItem:
    row = await session.scalar(
        select(MemoryItem).where(MemoryItem.workspace_id == ws_id, MemoryItem.id == row_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(409, "记忆已不存在，请重新核对。")
    return row


async def _reviewed_row(session: AsyncSession, ws_id: int, item: dict) -> MemoryItem:
    row = await _current_row(session, ws_id, int(item["memory_id"]))
    if row.mtype not in AUTONOMOUS_WRITABLE_TYPES or row.mtype != item.get("mtype"):
        raise HTTPException(403, "该条记忆的类型受保护或与审批内容不符。")
    if (row.status != MemoryItem.STATUS_ACTIVE
            or row.content != item.get("before_content", item.get("content"))
            or row.tier != item.get("before_tier", item.get("tier"))
            or row.revision != item.get("expected_revision", row.revision)):
        raise HTTPException(409, "记忆已变化，请重新导出后核对差异。")
    return row


def _validate_edit(item: dict) -> str:
    text = str(item.get("after_content", item.get("content")) or "").strip()
    if (not text or len(text) > MAX_MANUAL_MEMORY_CHARS or item.get("tier") not in VALID_MEMORY_TIERS
            or item.get("mtype") not in AUTONOMOUS_WRITABLE_TYPES):
        raise HTTPException(400, "记忆内容、类别或层级不符合导入要求。")
    return text


async def apply_memory_import_diff(session: AsyncSession, ws_id: int, diff: dict[str, Any]) -> dict[str, Any]:
    # Use the publication/undo lock before checking revisions or creating a savepoint.
    await lock_project_memories(session, ws_id)
    steps: list[dict[str, Any]] = []
    now = dt.datetime.now(dt.timezone.utc)
    async with session.begin_nested():
        for item in diff.get("modified") or ():
            row = await _reviewed_row(session, ws_id, item)
            text = _validate_edit(item)
            prev = {"old_id": row.id, "tier": row.tier, "new_id": None}
            if text != row.content.strip():
                res = await apply_autonomous_memory_write(
                    session, ws_id, mtype=row.mtype, content=text, tier=item["tier"],
                    slot_key=row.slot_key, source="USER", source_ref=f"memory:{row.id}",
                    confidence=1.0, reason="Markdown 差异导入更新", supersedes_id=row.id, embed=False,
                )
                saved = res.get("item")
                if saved is None or saved.supersedes_id != row.id or saved.id == row.id:
                    raise HTTPException(409, "未能按预览更新记忆，整批变更已取消。")
                prev["new_id"] = saved.id
            elif row.tier != item["tier"]:
                row.tier = item["tier"]
                row.updated_at = now
                row.revision += 1
                await session.flush()
                saved = row
            else:
                continue
            steps.append({"kind": "update", "before": {**prev, "applied_revision": saved.revision}})

        for item in diff.get("added") or ():
            text = _validate_edit(item)
            existing = await session.scalar(select(MemoryItem.id).where(
                MemoryItem.workspace_id == ws_id, MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.content == text, MemoryItem.mtype == item["mtype"], MemoryItem.tier == item["tier"],
            ).limit(1))
            if existing is not None:
                continue
            res = await apply_autonomous_memory_write(
                session, ws_id, mtype=item["mtype"], content=text, tier=item["tier"],
                source="USER", source_ref="memory:markdown_import", confidence=1.0, reason="Markdown 导入新增", embed=False,
            )
            created = res.get("item")
            if res["status"] != "created" or created is None:
                raise HTTPException(409, "新增内容无效或将覆盖已有记忆，请改为编辑原条目后重试。")
            steps.append({"kind": "create", "before": {"created_id": created.id, "applied_revision": created.revision}})

        for item in diff.get("removed") or ():
            row = await _reviewed_row(session, ws_id, item)
            previous = {"memory_id": row.id, "prev_status": row.status, "prev_freshness": row.freshness}
            row.status, row.freshness = MemoryItem.STATUS_DISMISSED, "OUTDATED"
            row.revision += 1
            row.updated_at = now
            if row.mtype in LEARNING_TYPES:
                await invalidate_memory_dependents(session, ws_id, row.id, "Markdown 导入移除")
            await session.flush()
            steps.append({"kind": "delete", "before": {**previous, "applied_revision": row.revision}})

    counts = {key: sum(s["kind"] == op for s in steps)
              for key, op in (("added", "create"), ("modified", "update"), ("removed", "delete"))}
    summary = f"应用 Markdown 记忆变更，新增 {counts['added']}、修改 {counts['modified']}、移除 {counts['removed']}"
    return {"steps": steps, "summary": summary, "counts": counts}


async def undo_memory_import_diff(
    session: AsyncSession, ctx: Any, before: dict[str, Any], *, expected_after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    steps = before.get("steps") or []
    if (expected_after or {}).get("run_id") and (
        len(steps) != expected_after.get("applied_count")
        or any(step.get("kind") != "retest_task" and "applied_revision" not in (step.get("before") or {}) for step in steps)
    ):
        raise HTTPException(409, "旧版整理记录缺少完整的撤销依据，未更改记忆和复测任务。")
    ws_id = int(ctx.workspace_id)
    await lock_project_memories(session, ws_id)
    async with session.begin_nested():
        for step in reversed(steps):
            kind, sb = step.get("kind"), step.get("before") or {}
            if kind == "retest_task":
                await undo_create_plan_task(session, ctx, sb, expected_after=sb.get("expected_after"))
                continue
            target_id = sb.get("created_id") or sb.get("new_id") or sb.get("old_id") or sb.get("memory_id")
            if not target_id or kind not in ("create", "update", "delete"):
                raise HTTPException(409, "缺少可核对的撤销记录。")
            row = await _current_row(session, ws_id, int(target_id))
            if row.revision != sb.get("applied_revision", row.revision):
                raise HTTPException(409, "记忆已更新，不能覆盖后续改动。")
            if kind == "create" or sb.get("new_id"):
                if row.status != MemoryItem.STATUS_ACTIVE:
                    raise HTTPException(409, "记忆已停用，不能重复撤销。")
                await rollback_memory_item(session, ws_id, row.id)
                continue
            if kind == "update":
                row.tier = sb["tier"]
            else:
                row.status = sb.get("prev_status") or MemoryItem.STATUS_ACTIVE
                row.freshness = sb.get("prev_freshness") or "CURRENT"
                row.superseded_by = None
            row.revision += 1
            row.updated_at = dt.datetime.now(dt.timezone.utc)
        await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}
