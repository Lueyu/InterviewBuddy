"""Persisted side-question child session routes (Fork-on-Read isolated sub-threads)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import Field
from sqlalchemy import func, select

from app.api.v1.study_chat_helpers import _parent_attr, owned
from app.api.v1.study_chat_schemas import Db, Input, Owner, PositiveId
from app.domains.study.chat import interrupt_content, notify_stream
from app.domains.study.chat.capacity import generation_event
from app.models.study_chat import StudyMessage, StudySession

router = APIRouter()

_MAX_SNAPSHOT_TURNS = 6
_MAX_SNAPSHOT_EXCERPT_CHARS = 600


class CreateSideThreadRequest(Input):
    anchor_message_id: PositiveId | None = None
    quoted_text: str = Field(min_length=1, max_length=1200)
    title: str | None = Field(default=None, min_length=1, max_length=160)


def _compact_title(quoted_text: str, explicit_title: str | None = None) -> str:
    if explicit_title and explicit_title.strip():
        return explicit_title.strip()[:160]
    cleaned = " ".join(quoted_text.split()).strip()
    if len(cleaned) <= 64:
        return cleaned or "侧边追问"
    return cleaned[:63].rstrip() + "…"


def _serialize_side_thread(
    row: StudySession,
    *,
    message_count: int = 0,
    turn_count: int = 0,
    is_generating: bool = False,
    generating_stage: str | None = None,
) -> dict[str, Any]:
    ctx = row.context if isinstance(row.context, dict) else {}
    sq = ctx.get("side_question") if isinstance(ctx.get("side_question"), dict) else {}
    return {
        "id": row.id,
        "parent_session_id": row.parent_session_id,
        "title": row.title,
        "status": row.status,
        "anchor_message_id": sq.get("anchor_message_id"),
        "anchor_role": sq.get("anchor_role") or "assistant",
        "quoted_text": str(sq.get("quoted_text") or ""),
        "message_count": int(message_count),
        "turn_count": int(turn_count),
        "is_generating": bool(is_generating),
        "generating_stage": generating_stage,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _guard_demo_write(ws: Any) -> None:
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, "演示工作区为只读模式，无法创建或删除侧边追问。")


@router.get("/{session_id}/side-threads")
async def list_side_threads(session_id: int, session: Db, ws: Owner):
    owned_fn = _parent_attr("owned", owned)
    parent = await owned_fn(session, ws.id, session_id, lock=False)
    if parent.parent_session_id is not None:
        return {"items": [], "total": 0}
    rows = (
        await session.scalars(
            select(StudySession)
            .where(
                StudySession.workspace_id == ws.id,
                StudySession.parent_session_id == parent.id,
                StudySession.hidden_at.is_(None),
            )
            .order_by(StudySession.updated_at.desc(), StudySession.id.desc())
            .limit(50)
        )
    ).all()
    if not rows:
        return {"items": [], "total": 0}
    sids = [r.id for r in rows]
    msg_counts: dict[int, int] = {}
    turn_counts: dict[int, int] = {}
    count_rows = (
        await session.execute(
            select(StudyMessage.session_id, StudyMessage.role, StudyMessage.status, func.count(StudyMessage.id))
            .where(StudyMessage.session_id.in_(sids))
            .group_by(StudyMessage.session_id, StudyMessage.role, StudyMessage.status)
        )
    ).all()
    for sid, role, status, cnt in count_rows:
        sid_i = int(sid)
        msg_counts[sid_i] = msg_counts.get(sid_i, 0) + int(cnt or 0)
        if role == "assistant" and status == "completed":
            turn_counts[sid_i] = turn_counts.get(sid_i, 0) + int(cnt or 0)

    active_by_sid: dict[int, str | None] = {}
    gen_rows = (
        await session.execute(
            select(StudyMessage.session_id, StudyMessage.coach).where(
                StudyMessage.session_id.in_(sids),
                StudyMessage.role == "assistant",
                StudyMessage.status == "generating",
                StudyMessage.expires_at > func.now(),
            )
        )
    ).all()
    for sid, coach_blob in gen_rows:
        stage = ((coach_blob or {}).get("trace") or {}).get("stage") if isinstance(coach_blob, dict) else None
        active_by_sid[int(sid)] = str(stage) if isinstance(stage, str) and stage else "generating"

    items = [
        _serialize_side_thread(
            r,
            message_count=msg_counts.get(r.id, 0),
            turn_count=turn_counts.get(r.id, 0),
            is_generating=r.id in active_by_sid,
            generating_stage=active_by_sid.get(r.id),
        )
        for r in rows
    ]
    return {"items": items, "total": len(items)}


@router.post("/{session_id}/side-threads", status_code=201)
async def create_side_thread(session_id: int, body: CreateSideThreadRequest, session: Db, ws: Owner):
    _guard_demo_write(ws)
    owned_fn = _parent_attr("owned", owned)
    parent = await owned_fn(session, ws.id, session_id, lock=False)
    if parent.parent_session_id is not None:
        raise HTTPException(422, "不支持在侧边追问中再次嵌套创建侧边追问。")

    anchor_role = "assistant"
    anchor_id: int | None = body.anchor_message_id
    if anchor_id is not None:
        anchor_msg = await session.scalar(
            select(StudyMessage).where(
                StudyMessage.id == anchor_id,
                StudyMessage.session_id == parent.id,
            )
        )
        if anchor_msg is None:
            raise HTTPException(404, "所引用的主对话消息不存在或不属于当前会话。")
        anchor_role = anchor_msg.role

    snap_query = select(StudyMessage).where(
        StudyMessage.session_id == parent.id,
        StudyMessage.status == "completed",
    )
    if anchor_id is not None:
        snap_query = snap_query.where(StudyMessage.id <= anchor_id)
    snap_rows = list(
        reversed(
            (await session.scalars(snap_query.order_by(StudyMessage.id.desc()).limit(_MAX_SNAPSHOT_TURNS))).all()
        )
    )
    snapshot = [
        {
            "id": m.id,
            "role": m.role,
            "excerpt": (m.content or "").strip()[:_MAX_SNAPSHOT_EXCERPT_CHARS],
        }
        for m in snap_rows
        if (m.content or "").strip()
    ]

    parent_ctx = parent.context if isinstance(parent.context, dict) else {}
    quoted_clean = body.quoted_text.strip()[:1200]
    child_ctx: dict[str, Any] = {
        "mode": parent_ctx.get("mode", "auto"),
        "project_id": parent_ctx.get("project_id"),
        "topic": f"侧边追问：{quoted_clean[:160]}",
        "sources": [],
        "side_question": {
            "parent_session_id": parent.id,
            "anchor_message_id": anchor_id,
            "anchor_role": anchor_role,
            "quoted_text": quoted_clean,
            "parent_context_snapshot": snapshot,
        },
    }
    if isinstance(parent_ctx.get("pinned_pack_id"), str) and parent_ctx["pinned_pack_id"]:
        child_ctx["pinned_pack_id"] = parent_ctx["pinned_pack_id"]
    if isinstance(parent_ctx.get("active_model_id"), str) and parent_ctx["active_model_id"].strip():
        child_ctx["active_model_id"] = parent_ctx["active_model_id"].strip()

    child = StudySession(
        workspace_id=ws.id,
        parent_session_id=parent.id,
        title=_compact_title(quoted_clean, body.title),
        status="active",
        active_mode="free",
        context=child_ctx,
    )
    session.add(child)
    await session.commit()
    await session.refresh(child)
    return _serialize_side_thread(child)


@router.delete("/{session_id}/side-threads/{side_session_id}")
async def delete_side_thread(session_id: int, side_session_id: int, session: Db, ws: Owner):
    _guard_demo_write(ws)
    owned_fn = _parent_attr("owned", owned)
    await owned_fn(session, ws.id, session_id, lock=False)

    child = await session.scalar(
        select(StudySession)
        .where(
            StudySession.id == side_session_id,
            StudySession.workspace_id == ws.id,
            StudySession.parent_session_id == session_id,
            StudySession.hidden_at.is_(None),
        )
        .with_for_update()
    )
    if child is None:
        raise HTTPException(404, "未找到该侧边追问记录。")

    now = datetime.now(timezone.utc)
    child.hidden_at = now
    child.status = "ended"

    interrupt_fn = _parent_attr("interrupt_content", interrupt_content)
    gen_event_fn = _parent_attr("generation_event", generation_event)
    notify_fn = _parent_attr("notify_stream", notify_stream)

    generating_rows = (
        await session.scalars(
            select(StudyMessage)
            .where(StudyMessage.session_id == child.id, StudyMessage.status == "generating")
            .order_by(StudyMessage.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    for reply in generating_rows:
        prev_coach = dict(reply.coach or {})
        next_ver = int(prev_coach.get("accept_version") or 0) + 1
        reply.content = interrupt_fn(reply)
        prev_trace = prev_coach.get("trace")
        trace_dict = dict(prev_trace) if isinstance(prev_trace, dict) else {}
        reply.coach = {
            **prev_coach,
            "accept_version": next_ver,
            "cancelled": True,
            "trace": {**trace_dict, "stage": "interrupted", "error_kind": "cancelled"},
        }
        gen_event_fn(reply.coach["trace"], "cancelled", reply.attempt)
        reply.status = "interrupted"
        reply.expires_at = None
        reply.error = "侧边追问已移除"

    await session.commit()
    for reply in generating_rows:
        notify_fn(reply)
    return {"id": child.id, "parent_session_id": session_id}
