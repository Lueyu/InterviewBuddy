"""Resource handlers (`note`, `plan_task`, `competency`) for STUDY_PLUGIN."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.knowledge_indexer import delete_knowledge_document_index
from app.domains.config_control.benchmark_targets import inspect_benchmark_state
from app.domains.study import note_store
from app.domains.study.curriculum.sections import slice_section_by_id
from app.models import (
    Exam,
    KnowledgeDocument,
    LearningTask,
    Skill,
    StudyMessage,
    StudyNote,
    StudyNoteJob,
    StudyNoteVersion,
    StudySession,
    Workspace,
)

_LOCAL_TZ = timezone(timedelta(hours=8))


def _ctx_ws(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _ctx_sid(ctx: Any) -> int | None:
    sid = getattr(ctx, "session_id", None)
    return int(sid) if sid is not None else None


class NoteItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    title: str
    version_id: int | None = None
    updated_at: str | None = None


class NoteProposeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=160)
    body_markdown: str = Field(min_length=10, max_length=12_000)
    tags: list[str] = Field(default_factory=list, max_length=8)


class PlanTaskItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    title: str
    kind: str
    status: str
    est_minutes: int
    due_date: str | None = None


class PlanTaskCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=200)
    kind: Literal["UNDERSTAND", "PRACTICE", "RETEST"] = "PRACTICE"
    skill_key: str | None = Field(default=None, max_length=64)
    why: str | None = Field(default=None, max_length=500)
    est_minutes: int = Field(default=25, ge=5, le=240)
    due_in_days: int = Field(default=2, ge=0, le=90)
    acceptance: str | None = Field(default=None, max_length=500)


class PlanTaskUpdateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: int = Field(gt=0)
    title: str | None = Field(default=None, min_length=2, max_length=200)
    kind: Literal["UNDERSTAND", "PRACTICE", "RETEST"] | None = None
    est_minutes: int | None = Field(default=None, ge=5, le=240)
    why: str | None = Field(default=None, max_length=500)
    due_date: str | None = Field(default=None, max_length=32)
    acceptance: str | None = Field(default=None, max_length=500)
    status: Literal["PENDING", "IN_PROGRESS", "DONE"] | None = None


class PlanTaskCompleteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: int = Field(gt=0)


class CompetencyItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    name: str
    weight_pct: int
    target_level: float
    measured_level: float | None = None
    evidence_coverage: int = 0
    measured_status: str = "UNKNOWN"


async def list_notes_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, **_kw: Any) -> list[dict[str, Any]]:
    f = filters or {}
    q = str(f.get("query") or f.get("q") or "")
    raw_kind = str(f.get("kind") or "").strip().lower()
    kind_arg = "curriculum" if raw_kind in ("curriculum", "curriculum_chapter", "lesson") else (
        "session_note" if raw_kind == "session_note" else None
    )
    res = await note_store.list_notes(session, _ctx_ws(ctx), q=q, kind=kind_arg)
    return [
        {
            "id": it["id"],
            "title": it["title"],
            "kind": it.get("kind", "session_note"),
            "external_key": it.get("external_key"),
            "topic_id": it.get("topic_id"),
            "order_no": it.get("order_no"),
            "mastery_status": it.get("mastery_status"),
            "version_id": it["version_id"],
            "session_ids": it["session_ids"],
            "updated_at": it["updated_at"].isoformat() if it.get("updated_at") else None,
        }
        for it in res.get("items", [])
    ]


async def get_note_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    raw_id = str(resource_id or "").strip()
    section_id: str | None = None
    if "#" in raw_id:
        id_part, sec_part = raw_id.split("#", 1)
        raw_id = id_part.strip()
        section_id = sec_part.strip() or None
    try:
        nid = int(raw_id)
    except (TypeError, ValueError):
        return None
    try:
        data = await note_store.get_note(session, _ctx_ws(ctx), nid)
    except Exception:
        return None
    body = str(data.get("body") or "")
    sections = data.get("sections") or []
    if section_id:
        sliced = slice_section_by_id(body, section_id)
        if sliced is None:
            return {
                "id": data["id"],
                "title": data["title"],
                "kind": data.get("kind", "session_note"),
                "section_not_found": section_id,
                "sections": [{"section_id": s["section_id"], "title": s["title"]} for s in sections[:24]],
            }
        return {
            "id": data["id"],
            "title": data["title"],
            "kind": data.get("kind", "session_note"),
            "version_id": data["version_id"],
            "section_id": sliced["section_id"],
            "section_title": sliced["title"],
            "body": sliced["body"],
            "prev_section_id": sliced["prev_section_id"],
            "next_section_id": sliced["next_section_id"],
            "toc": sliced["toc"],
        }
    if len(body) > 3000 and sections:
        return {
            "id": data["id"],
            "title": data["title"],
            "kind": data.get("kind", "session_note"),
            "version_id": data["version_id"],
            "source_repo": data.get("source_repo"),
            "truncated": True,
            "sections": [{"section_id": s["section_id"], "title": s["title"], "char_count": s["char_count"]} for s in sections[:24]],
            "excerpt_head": body[:2400],
            "hint": f"正文较长，请按 id='{data['id']}#<section_id>' 按需读取目标小节。",
            "updated_at": data["updated_at"].isoformat() if data.get("updated_at") else None,
        }
    return {
        "id": data["id"],
        "title": data["title"],
        "kind": data.get("kind", "session_note"),
        "version_id": data["version_id"],
        "source_repo": data.get("source_repo"),
        "body": body,
        "sections": [{"section_id": s["section_id"], "title": s["title"]} for s in sections[:24]],
        "updated_at": data["updated_at"].isoformat() if data.get("updated_at") else None,
    }


async def propose_note_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, NoteProposeArgs) else NoteProposeArgs.model_validate(params)
    ws_id = _ctx_ws(ctx)
    now = datetime.now(timezone.utc)
    origin_sid = _ctx_sid(ctx)
    lineage: list[int] = [origin_sid] if origin_sid else []
    if origin_sid is not None:
        origin = await session.scalar(
            select(StudySession.id)
            .where(StudySession.id == origin_sid, StudySession.workspace_id == ws_id)
            .with_for_update()
        )
        if origin is None:
            raise HTTPException(404, "未找到笔记所属对话。")
        occupied = await session.scalar(
            select(StudyNote.id).where(StudyNote.workspace_id == ws_id, StudyNote.origin_session_id == origin_sid)
        )
        if occupied is not None:
            origin_sid = None
    if origin_sid is None:
        anchor = StudySession(
            workspace_id=ws_id,
            title=args.title[:80],
            hidden_at=now,
            context={"origin": "plugin_note_proposal", "parent_session_id": _ctx_sid(ctx)},
        )
        session.add(anchor)
        await session.flush()
        origin_sid = anchor.id
        if not lineage:
            lineage.append(origin_sid)
    note = StudyNote(workspace_id=ws_id, origin_session_id=origin_sid, title=args.title, updated_at=now)
    session.add(note)
    await session.flush()
    body = args.body_markdown
    if args.tags:
        body = f"{body}\n\n---\nTags: " + ", ".join(f"`{t}`" for t in args.tags)
    ver = StudyNoteVersion(
        note_id=note.id, title=args.title, body=body, author="HITL_APPROVED", model="plugin",
        sources=[], session_ids=lineage, coverage=[],
    )
    session.add(ver)
    await session.flush()
    note.current_version_id = ver.id
    await session.flush()
    return {
        "ok": True,
        "summary": f"已保存学习笔记《{note.title}》",
        "target_ref": f"note:{note.id}",
        "before": {"note_id": note.id, "version_id": ver.id},
        "after": {"note_id": note.id, "version_id": ver.id, "title": note.title},
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_note_propose(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    # Session identifiers are redacted in persisted audits. Derive ownership from the note.
    ws_id = _ctx_ws(ctx)
    if type(before.get("note_id")) is not int:
        raise HTTPException(409, "缺少原笔记记录，无法撤销。")
    note = await note_store.own_note(session, ws_id, before["note_id"], lock=True)
    versions = (await session.scalars(
        select(StudyNoteVersion).where(StudyNoteVersion.note_id == note.id).limit(2).with_for_update()
    )).all()
    if (
        len(versions) != 1 or versions[0].author != "HITL_APPROVED" or versions[0].model != "plugin"
        or versions[0].id != note.current_version_id or versions[0].cards_generated
        or before.get("version_id", versions[0].id) != versions[0].id
        or await session.scalar(select(StudyNoteJob.id).where(StudyNoteJob.note_id == note.id).limit(1))
    ):
        raise HTTPException(409, "笔记已有更新或关联学习记录，无法撤销创建。")
    mirrors = await session.scalars(select(KnowledgeDocument).where(
        KnowledgeDocument.workspace_id == ws_id, KnowledgeDocument.external_ref_id == str(note.id),
        KnowledgeDocument.source_kind.in_(("library_note", "study_note")),
    ).with_for_update())
    for doc in mirrors.all():
        await delete_knowledge_document_index(session, doc)
    anchor = await session.scalar(
        select(StudySession).where(
            StudySession.id == note.origin_session_id, StudySession.workspace_id == ws_id,
            StudySession.hidden_at.is_not(None),
        ).with_for_update()
    )
    await session.delete(note)
    await session.flush()
    if (
        anchor and anchor.id != _ctx_sid(ctx)
        and (anchor.context or {}).get("origin") == "plugin_note_proposal"
        and not await session.scalar(select(StudyMessage.id).where(StudyMessage.session_id == anchor.id).limit(1))
    ):
        await session.delete(anchor)
        await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def list_plan_tasks(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, **_kw: Any) -> list[dict[str, Any]]:
    f = filters or {}
    stmt = select(LearningTask).where(LearningTask.workspace_id == _ctx_ws(ctx))
    if f.get("status"):
        stmt = stmt.where(LearningTask.status == str(f["status"]).upper())
    if f.get("kind"):
        stmt = stmt.where(LearningTask.kind == str(f["kind"]).upper())
    rows = (await session.scalars(stmt.order_by(LearningTask.id.desc()).limit(50))).all()
    return [r.audit_snapshot() for r in rows]


async def get_plan_task(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    try:
        tid = int(resource_id)
    except (TypeError, ValueError):
        return None
    row = await session.scalar(select(LearningTask).where(LearningTask.id == tid, LearningTask.workspace_id == _ctx_ws(ctx)))
    return row.audit_snapshot() if row is not None else None


async def create_plan_task_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, PlanTaskCreateArgs) else PlanTaskCreateArgs.model_validate(params)
    ws_id = _ctx_ws(ctx)
    skill_id: int | None = None
    if args.skill_key:
        skill_id = await session.scalar(select(Skill.id).where(Skill.key == args.skill_key.strip()).limit(1))
    due_dt = (datetime.now(_LOCAL_TZ) + timedelta(days=args.due_in_days)).date()
    row = LearningTask(
        workspace_id=ws_id,
        skill_id=skill_id,
        title=args.title,
        kind=args.kind,
        why=args.why,
        est_minutes=args.est_minutes,
        due_date=due_dt,
        acceptance=args.acceptance or "完成训练并记录复盘结论。",
        status=LearningTask.STATUS_PENDING,
    )
    session.add(row)
    await session.flush()
    return {
        "ok": True,
        "summary": f"新增学习任务：{row.title}",
        "target_ref": f"plan_task:{row.id}",
        "before": {"op": "create", "task_id": row.id},
        "after": row.audit_snapshot(),
        "client_effects": [{"type": "refresh_context"}],
    }


async def _lock_task(session: AsyncSession, ctx: Any, task_id: int) -> LearningTask | None:
    return await session.scalar(
        select(LearningTask)
        .where(LearningTask.id == task_id, LearningTask.workspace_id == _ctx_ws(ctx))
        .with_for_update(of=LearningTask).execution_options(populate_existing=True)
    )


async def _unchanged_task(
    session: AsyncSession, ctx: Any, before: dict[str, Any], expected: dict[str, Any] | None,
) -> LearningTask:
    task_id = before.get("task_id")
    row = await _lock_task(session, ctx, task_id) if type(task_id) is int else None
    if row is None:
        raise HTTPException(404, "找不到该学习任务，无法撤销。")
    if not expected or row.audit_snapshot() != expected:
        raise HTTPException(409, "任务已有其他更改，请先撤销后续操作或查看最新计划。")
    return row


async def undo_create_plan_task(
    session: AsyncSession, ctx: Any, before: dict[str, Any], *, expected_after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row = await _unchanged_task(session, ctx, before, expected_after)
    if (
        await session.scalar(select(LearningTask.id).where(LearningTask.retest_of == row.id).limit(1))
        or await session.scalar(select(Exam.id).where(Exam.retest_task_id == row.id).limit(1))
    ):
        raise HTTPException(409, "该任务已关联复测记录，不能撤销创建。")
    await session.delete(row)
    await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def update_plan_task_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, PlanTaskUpdateArgs) else PlanTaskUpdateArgs.model_validate(params)
    row = await _lock_task(session, ctx, args.task_id)
    if row is None:
        raise ValueError("未找到该学习任务，请刷新计划再试。")
    before = row.audit_snapshot()
    before["task_id"] = before.pop("id")
    if args.title is not None:
        row.title = args.title
    if args.kind is not None:
        row.kind = args.kind
    if args.est_minutes is not None:
        row.est_minutes = args.est_minutes
    if args.why is not None:
        row.why = args.why
    if args.due_date is not None:
        row.due_date = date.fromisoformat(args.due_date)
    if args.acceptance is not None:
        row.acceptance = args.acceptance
    if args.status is not None and row.status != args.status:
        row.status = args.status
        row.completed_at = datetime.now(timezone.utc) if args.status == LearningTask.STATUS_DONE else None
    await session.flush()
    return {
        "ok": True,
        "summary": f"更新学习任务：{row.title}",
        "target_ref": f"plan_task:{row.id}",
        "before": before,
        "after": row.audit_snapshot(),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_update_plan_task(
    session: AsyncSession, ctx: Any, before: dict[str, Any], *, expected_after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row = await _unchanged_task(session, ctx, before, expected_after)
    if (
        (before.get("status") == LearningTask.STATUS_DONE and "completed_at" not in before)
        or any(key not in before for key in ("title", "kind", "est_minutes", "why", "due_date", "acceptance", "status"))
        or any("[REDACTED]" in str(v) for v in before.values())
    ):
        raise HTTPException(409, "缺少完整的原任务记录，无法安全撤销。")
    row.title = before["title"]
    row.kind = before["kind"]
    row.est_minutes = before["est_minutes"]
    row.why = before["why"]
    row.due_date = date.fromisoformat(before["due_date"]) if before["due_date"] else None
    row.acceptance = before["acceptance"]
    row.status = before["status"]
    row.completed_at = datetime.fromisoformat(before["completed_at"]) if before.get("completed_at") else None
    await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def complete_plan_task_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, PlanTaskCompleteArgs) else PlanTaskCompleteArgs.model_validate(params)
    row = await _lock_task(session, ctx, args.task_id)
    if row is None:
        raise ValueError("未找到该学习任务，请刷新计划再试。")
    before = {
        "task_id": row.id,
        "prev_status": row.status,
        "prev_completed_at": row.completed_at.isoformat() if row.completed_at else None,
    }
    row.status = LearningTask.STATUS_DONE
    row.completed_at = datetime.now(timezone.utc)
    await session.flush()
    return {
        "ok": True,
        "summary": f"已完成学习任务：{row.title}",
        "target_ref": f"plan_task:{row.id}",
        "before": before,
        "after": row.audit_snapshot(),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_complete_plan_task(
    session: AsyncSession, ctx: Any, before: dict[str, Any], *, expected_after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row = await _unchanged_task(session, ctx, before, expected_after)
    if not before.get("prev_status") or "prev_completed_at" not in before:
        raise HTTPException(409, "缺少原完成记录，无法安全撤销。")
    row.status = before["prev_status"]
    prev_ts = before["prev_completed_at"]
    row.completed_at = datetime.fromisoformat(prev_ts) if prev_ts else None
    await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def list_competency_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, **_kw: Any) -> list[dict[str, Any]]:
    del filters
    ws = await session.get(Workspace, _ctx_ws(ctx))
    if ws is None:
        return []
    bm = await inspect_benchmark_state(session, ws)
    return list(bm.get("skills") or [])


async def get_competency_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    items = await list_competency_res(session, ctx)
    key = str(resource_id or "").strip().lower()
    return next((it for it in items if str(it.get("key") or "").lower() == key), None)
