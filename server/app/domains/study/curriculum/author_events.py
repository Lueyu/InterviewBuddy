"""Serialization & in-process SSE event streaming for CurriculumAuthorTask."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
from typing import Any

from app.models.curriculum_author import CurriculumAuthorTask

_SUBSCRIBERS: dict[int, set[asyncio.Queue[dict[str, Any] | None]]] = {}


def serialize_author_task(task: CurriculumAuthorTask, *, include_snapshot: bool = False) -> dict[str, Any]:
    prog = dict(task.progress_json or {})
    out: dict[str, Any] = {
        "task_id": task.id,
        "workspace_id": task.workspace_id,
        "note_id": task.note_id,
        "session_id": task.session_id,
        "project_id": task.project_id,
        "mode": task.mode,
        "content_format": getattr(task, "content_format", "markdown") or "markdown",
        "runner_type": task.runner_type,
        "runner_id": task.runner_id,
        "status": task.status,
        "external_key": task.external_key,
        "topic": task.topic,
        "domain_id": task.domain_id,
        "topic_id": task.topic_id,
        "order_no": task.order_no,
        "source_repo": task.source_repo,
        "focus_paths": list(task.focus_paths_json or []),
        "user_instructions": task.user_instructions or "",
        "stage": str(prog.get("stage") or task.status.lower()),
        "message": str(prog.get("message") or ""),
        "progress_pct": int(prog.get("progress_pct") or (100 if task.status == CurriculumAuthorTask.STATUS_COMPLETED else 0)),
        "logs": list(prog.get("logs") or [])[-40:],
        "validation": task.validation_json,
        "stale_memory_proposals": list(task.stale_memory_proposals_json or []),
        "result": task.result_json,
        "claimed_by": task.claimed_by,
        "lease_until": task.lease_until.isoformat() if task.lease_until else None,
        "error_code": task.error_code,
        "error_message": task.error_message,
        "created_at": task.created_at.isoformat() if task.__dict__.get("created_at") else None,
        "started_at": task.started_at.isoformat() if task.__dict__.get("started_at") else None,
        "updated_at": task.updated_at.isoformat() if task.__dict__.get("updated_at") else None,
        "finished_at": task.finished_at.isoformat() if task.__dict__.get("finished_at") else None,
    }
    if include_snapshot:
        out["personalization_packet"] = dict(task.personalization_snapshot_json or {})
    return out


def publish_author_task_event(task_id: int, event_type: str, payload: dict[str, Any]) -> None:
    queues = list(_SUBSCRIBERS.get(task_id) or ())
    if not queues:
        return
    frame = {"event": event_type, "data": payload}
    is_terminal = event_type in {"completed", "failed", "cancelled"}
    for q in queues:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(frame)
        except asyncio.QueueFull:
            pass
        if is_terminal:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass


async def _poll_latest_task_snapshot(workspace_id: int, task_id: int) -> dict[str, Any] | None:
    from sqlalchemy import select
    from app import db as _app_db

    try:
        async with _app_db.SessionLocal() as db:
            row = await db.scalar(
                select(CurriculumAuthorTask).where(
                    CurriculumAuthorTask.id == task_id,
                    CurriculumAuthorTask.workspace_id == workspace_id,
                )
            )
            return serialize_author_task(row) if row is not None else None
    except Exception:
        return None


async def stream_author_task_events(
    initial_payload: dict[str, Any],
    *,
    task_id: int,
    workspace_id: int | None = None,
    heartbeat_seconds: float = 15.0,
    max_stream_seconds: float = 900.0,
) -> AsyncIterator[str]:
    """Yield SSE frames for live CurriculumAuthorTask progress with race-safe DB reconciliation."""
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=64)
    _SUBSCRIBERS.setdefault(task_id, set()).add(queue)
    try:
        # Subscribe FIRST, then check latest DB state so completions between initial read & subscribe are never missed.
        latest = (
            await _poll_latest_task_snapshot(workspace_id, task_id)
            if workspace_id is not None
            else None
        ) or initial_payload
        yield f"event: snapshot\ndata: {json.dumps(latest, ensure_ascii=False)}\n\n"
        if str(latest.get("status") or "") in CurriculumAuthorTask.TERMINAL_STATUSES:
            return

        loop = asyncio.get_running_loop()
        deadline = loop.time() + max_stream_seconds
        while loop.time() < deadline:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
            except TimeoutError:
                if workspace_id is not None:
                    refreshed = await _poll_latest_task_snapshot(workspace_id, task_id)
                    if refreshed and str(refreshed.get("status") or "") in CurriculumAuthorTask.TERMINAL_STATUSES:
                        ev_name = str(refreshed.get("status") or "").lower()
                        yield f"event: {ev_name}\ndata: {json.dumps(refreshed, ensure_ascii=False)}\n\n"
                        break
                yield ": keepalive\n\n"
                continue
            if item is None:
                break
            ev = item.get("event") or "progress"
            data = item.get("data") or {}
            yield f"event: {ev}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            if str(data.get("status") or "") in CurriculumAuthorTask.TERMINAL_STATUSES:
                break
    finally:
        subs = _SUBSCRIBERS.get(task_id)
        if subs is not None:
            subs.discard(queue)
            if not subs:
                _SUBSCRIBERS.pop(task_id, None)


__all__ = [
    "publish_author_task_event",
    "serialize_author_task",
    "stream_author_task_events",
]
