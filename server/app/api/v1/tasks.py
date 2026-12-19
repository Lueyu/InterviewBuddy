"""Unified Task & Message Center API + Async Streaming AI Live Exam endpoints."""
from __future__ import annotations

from collections import defaultdict
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace
from app.ai.telemetry.diagnostics import record_client_error_batch
from app.db import get_session
from app.models import Workspace
from app.models.background_task import BackgroundTask
from app.domains.assessment.exams import InterviewExamConfig
from app.domains.assessment.live_tasks import cancel_live_exam_task, clear_workspace_task_errors, create_live_exam_task, delete_or_dismiss_task, list_unified_workspace_tasks, retry_live_exam_task, serialize_background_task, stream_task_events
from app.domains.project.edge_deep_scan import get_edge_scan_job_store
from app.platform.i18n.core import request_language

router = APIRouter(prefix="/tasks", tags=["tasks"])


class CreateLiveExamTaskReq(BaseModel):
    question_count: int = Field(default=5, ge=1, le=20)
    duration_minutes: int | None = Field(default=None, ge=1, le=240)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)
    interview_agent: InterviewExamConfig


@router.post("/live-exam", status_code=202)
async def start_live_exam_task(
    req: CreateLiveExamTaskReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await create_live_exam_task(
        session,
        ws,
        config=req.interview_agent,
        question_count=req.question_count,
        duration_minutes=req.duration_minutes,
        idempotency_key=req.idempotency_key,
    )


@router.get("")
async def list_tasks(
    limit: int = Query(default=40, ge=1, le=100),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await list_unified_workspace_tasks(session, ws.id, limit=limit)


@router.get("/{task_id}")
async def get_task(
    task_id: str,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if task_id.startswith("scan_"):
        store = get_edge_scan_job_store()
        rec = store.get_job(task_id, workspace_id=ws.id)
        if rec is not None:
            return store.serialize_task(rec, english=request_language() == "en")
    row = await session.scalar(
        select(BackgroundTask).where(BackgroundTask.id == task_id, BackgroundTask.workspace_id == ws.id)
    )
    if row is None:
        raise HTTPException(404, "Background task not found")
    return serialize_background_task(row)


@router.get("/{task_id}/stream")
async def stream_task(
    task_id: str,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if task_id.startswith("scan_"):
        store = get_edge_scan_job_store()
        rec = store.get_job(task_id, workspace_id=ws.id)
        if rec is not None:
            english = request_language() == "en"
            await session.close()
            return StreamingResponse(
                store.stream_job_events(ws.id, task_id, english=english),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache, no-transform",
                    "X-Accel-Buffering": "no",
                },
            )
    row = await session.scalar(
        select(BackgroundTask.id).where(BackgroundTask.id == task_id, BackgroundTask.workspace_id == ws.id)
    )
    if row is None:
        raise HTTPException(404, "Background task not found")
    # Release request-scoped DB session before entering long-lived SSE stream (prevents IDLE IN TRANSACTION pool leak)
    await session.close()
    return StreamingResponse(
        stream_task_events(ws.id, task_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await cancel_live_exam_task(session, ws.id, task_id)


_CLIENT_ERROR_REPORT_RATE: dict[int, list[float]] = defaultdict(list)
_CLIENT_ERROR_RATE_MAX = 30
_CLIENT_ERROR_RATE_WINDOW = 60.0


def _client_error_rate_limited(workspace_id: int) -> bool:
    now = time.monotonic()
    bucket = [ts for ts in _CLIENT_ERROR_REPORT_RATE[workspace_id] if now - ts < _CLIENT_ERROR_RATE_WINDOW]
    _CLIENT_ERROR_REPORT_RATE[workspace_id] = bucket
    if len(bucket) >= _CLIENT_ERROR_RATE_MAX:
        return True
    bucket.append(now)
    return False


class ClientErrorReportItem(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    message: str | None = Field(default=None, max_length=500)
    status: int | None = Field(default=None, ge=0, le=599)
    path: str | None = Field(default=None, max_length=200)
    method: str | None = Field(default=None, max_length=16)
    page: str | None = Field(default=None, max_length=200)
    request_id: str | None = Field(default=None, max_length=128)
    task_id: str | None = Field(default=None, max_length=64)
    source: str | None = Field(default="message_center", max_length=32)
    detail: str | None = Field(default=None, max_length=1200)
    stack: str | None = Field(default=None, max_length=2000)
    occurrences: int = Field(default=1, ge=1, le=50)


class ReportTaskErrorsReq(BaseModel):
    errors: list[ClientErrorReportItem] = Field(min_length=1, max_length=20)


@router.post("/errors/report", status_code=202)
async def report_task_errors(
    req: ReportTaskErrorsReq,
    ws: Workspace = Depends(get_workspace),
):
    """Silently ingest deduplicated real-time client/Message-Center errors into system_diagnostics."""
    if _client_error_rate_limited(ws.id):
        return {"ok": True, "recorded": 0, "deduplicated": 0, "rate_limited": True}
    result = await record_client_error_batch(
        ws.id,
        [item.model_dump() for item in req.errors],
    )
    return {"ok": True, **result}


class ClearTaskErrorsReq(BaseModel):
    client_errors: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


@router.post("/errors/clear")
async def clear_task_errors(
    req: ClearTaskErrorsReq | None = None,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await clear_workspace_task_errors(
        session,
        ws.id,
        client_errors=req.client_errors if req is not None else [],
    )


@router.delete("/{task_id}")
async def delete_task(
    task_id: str,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if task_id.startswith("scan_"):
        store = get_edge_scan_job_store()
        rec = store.get_job(task_id, workspace_id=ws.id)
        if rec is None:
            raise HTTPException(404, "Background task not found")
        if rec.get("status") == "running":
            raise HTTPException(409, "Cannot delete an active deep scan task")
        store.discard_job(task_id)
        return {"ok": True, "id": task_id, "task_id": task_id, "mode": "discarded", "deleted": True}
    result = await delete_or_dismiss_task(session, ws.id, task_id)
    if isinstance(result, dict):
        return {
            **result,
            "id": result.get("id") or result.get("deleted_id") or task_id,
            "deleted": result.get("deleted", True),
        }
    return result


@router.post("/{task_id}/retry", status_code=202)
async def retry_task(
    task_id: str,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await retry_live_exam_task(session, ws, task_id)
