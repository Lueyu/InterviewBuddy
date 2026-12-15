"""Apply one reviewed maintenance batch under the memory lock and record a complete undo."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.long_term.consolidator import apply_autonomous_memory_write, lock_project_memories
from app.ai.memory.long_term.dream_assessment import recent_gaps
from app.ai.memory.long_term.taxonomy import AUTONOMOUS_WRITABLE_TYPES, is_expired
from app.models import Evidence, Exam, LearningTask, MemoryItem


def _conflict() -> HTTPException:
    return HTTPException(409, "待整理的内容已变化，请刷新后重新整理。")


async def _reviewed_memory(session, workspace_id, prop, row_id, revision) -> MemoryItem:
    if type(row_id) is not int or type(revision) is not int:
        raise _conflict()
    row = await session.scalar(
        select(MemoryItem).where(MemoryItem.id == row_id, MemoryItem.workspace_id == workspace_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if (row is None or row.status != MemoryItem.STATUS_ACTIVE or row.freshness != "CURRENT"
            or row.mtype not in AUTONOMOUS_WRITABLE_TYPES or row.mtype != prop.get("mtype")
            or row.revision != revision):
        raise _conflict()
    return row


async def _retire_memory(session, workspace_id, prop) -> dict:
    action = prop["action"]
    old_id = prop.get("memory_id") or prop.get("remove_id") or prop.get("old_id")
    row = await _reviewed_memory(session, workspace_id, prop, old_id, prop.get("old_revision"))
    now = datetime.now(timezone.utc)
    before = {"memory_id": row.id, "prev_status": row.status, "prev_freshness": row.freshness}
    if action == "expire_memory":
        if row.tier != MemoryItem.TIER_SHORT_TERM or not is_expired(row, now=now):
            raise _conflict()
        row.status = MemoryItem.STATUS_EXPIRED
    else:
        keep_id = prop.get("keep_id") or prop.get("new_id")
        keep = await _reviewed_memory(session, workspace_id, prop, keep_id, prop.get("new_revision"))
        if keep.id == row.id or is_expired(keep, now=now) or keep.content[:160] != prop.get("content"):
            raise _conflict()
        row.superseded_by = keep.id
        row.status = MemoryItem.STATUS_SUPERSEDED
    row.freshness = "OUTDATED"
    row.revision += 1
    row.updated_at = now
    await session.flush()
    return {"kind": "delete", "before": {**before, "applied_revision": row.revision}}


async def _create_observation(session, workspace_id, prop) -> dict | None:
    content = " ".join(str(prop.get("content") or "").split())
    if prop.get("mtype") != "KnowledgeGapSignal" or not content:
        raise _conflict()
    # A user may have saved the same observation while the review card was open.
    if await session.scalar(select(MemoryItem.id).where(
        MemoryItem.workspace_id == workspace_id, MemoryItem.status == MemoryItem.STATUS_ACTIVE,
        MemoryItem.mtype == prop["mtype"], MemoryItem.content == content,
    ).limit(1)):
        return None
    result = await apply_autonomous_memory_write(
        session, workspace_id, mtype=prop["mtype"], content=content, tier=MemoryItem.TIER_LONG_TERM,
        source="AI_AUTO", source_ref=str(prop.get("source_ref") or "dreaming"),
        reason=str(prop.get("reason") or "测评复盘"), embed=False, independent_observation=True,
    )
    if result["status"] != "created":
        # Never grant deletion rights over an older row for a no-op, promotion or candidate.
        raise _conflict()
    item = result["item"]
    return {"kind": "create", "before": {"created_id": item.id, "applied_revision": item.revision}}


async def _schedule_retest(session, workspace_id, prop) -> dict | None:
    why_ref = str(prop.get("why_ref") or "")[:64]
    if not why_ref or not prop.get("due_date"):
        raise _conflict()
    for model, source_id in ((Exam, prop.get("source_exam_id")), (Evidence, prop.get("source_evidence_id"))):
        if source_id is not None and not await session.scalar(select(model.id).where(
            model.id == source_id, model.workspace_id == workspace_id,
        )):
            raise _conflict()
    due_date = date.fromisoformat(prop["due_date"])
    if await session.scalar(select(LearningTask.id).where(
        LearningTask.workspace_id == workspace_id, LearningTask.kind == LearningTask.KIND_RETEST,
        LearningTask.why_ref == why_ref, LearningTask.due_date == due_date,
    ).limit(1)):
        return None
    task = LearningTask(
        workspace_id=workspace_id, skill_id=prop.get("skill_id"), title=str(prop["title"])[:160],
        kind=LearningTask.KIND_RETEST, why=str(prop.get("why") or ""), why_ref=why_ref,
        source_exam_id=prop.get("source_exam_id"), source_evidence_id=prop.get("source_evidence_id"),
        source_exam_question_id=prop.get("source_exam_question_id"), source_criterion=prop.get("source_criterion"),
        content={"observation": prop["observation"]} if prop.get("observation") else {},
        due_date=due_date, est_minutes=int(prop.get("est_minutes") or 15), status=LearningTask.STATUS_PENDING,
    )
    session.add(task)
    await session.flush()
    return {"kind": "retest_task", "before": {"task_id": task.id, "expected_after": task.audit_snapshot()}}


async def apply_batch_and_audit(
    session: AsyncSession, ctx: Any, proposals: Sequence[Mapping[str, Any]], *, risk_tier: str, summary: str,
    target_ref: str, run_id: Any,
) -> tuple[int, int]:
    from app.ai.harness.tools.generic.errors import write_config_audit_log

    handlers = {
        "expire_memory": _retire_memory, "merge_memory": _retire_memory, "supersede_memory": _retire_memory,
        "create_memory": _create_observation, "create_retest_task": _schedule_retest,
    }
    await lock_project_memories(session, ctx.workspace_id)
    linked = [p for p in proposals if p.get("source_exam_question_id") is not None]
    if linked:
        latest = {s["source_exam_question_id"]: s for s in await recent_gaps(session, ctx.workspace_id)}
        for item in linked:
            spot = latest.get(item["source_exam_question_id"])
            if (not spot or item.get("source_exam_id") != spot["source_exam_id"]
                    or item.get("source_evidence_id") != spot["evidence_id"]
                    or item.get("source_criterion") != spot["source_criterion"]
                    or item.get("observation") != spot["observation"]
                    or spot["detail"] not in str(item.get("content") or item.get("why") or "")):
                raise _conflict()
    async with session.begin_nested():
        steps = []
        for prop in proposals:
            handler = handlers.get(prop.get("action")) if isinstance(prop, Mapping) else None
            if handler is None:
                raise _conflict()
            step = await handler(session, ctx.workspace_id, prop)
            if step is not None:
                steps.append(step)
        audit = await write_config_audit_log(
            session, ctx=ctx, domain="learning", action="memory.import_diff",
            summary=summary if len(steps) == len(proposals) else f"记忆整理已处理 {len(steps)} 项，跳过 {len(proposals) - len(steps)} 项重复内容。",
            risk_tier=risk_tier, target_ref=target_ref,
            before={"_undo_kind": "resource_op", "_resource_kind": "memory", "_undo_op": "import_diff",
                    "before": {"steps": steps}},
            after={"applied_count": len(steps), "run_id": run_id}, undo_supported=bool(steps),
        )
    return audit.id, len(steps)
