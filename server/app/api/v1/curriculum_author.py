"""REST & SSE API for A2A Curriculum Authoring (`/api/v1/study/curriculum/author-*`).

Supports BOTH authenticated Web sessions and paired Edge Device Bearer tokens (`ib_dev_...`)
so CLI/MCP Pull-A2A agents and browser UI share one canonical API contract.
"""
from __future__ import annotations

import inspect
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.eval.curriculum_validator import (
    build_html_task_pack_markdown,
    build_task_pack_markdown,
)
from app.ai.packs import pack_allows_capability
from app.api.deps import get_workspace, require_auth
from app.db import get_session
from app.domains.devices.service import authenticate_device_token, is_device_token
from app.domains.study.curriculum.author_events import stream_author_task_events
from app.domains.study.curriculum.author_service import (
    cancel_author_task,
    claim_author_task,
    create_author_task,
    get_author_task,
    list_author_tasks,
    list_available_runners,
    submit_author_artifact,
)
from app.domains.study.curriculum.patch_service import (
    build_exam_gap_patch_plan,
    create_exam_gap_patch_task,
)
from app.models import Workspace

router = APIRouter(prefix="/study/curriculum", tags=["study-curriculum-author"])


class AuthorTaskCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    mode: Literal["create", "update", "concept_cloud"] = "create"
    content_format: Literal["markdown", "html_explorable"] | None = None
    topic: str = Field(default="", max_length=240)
    external_key: str | None = Field(default=None, max_length=120)
    note_id: int | None = Field(default=None, ge=1)
    session_id: int | None = Field(default=None, ge=1)
    project_id: int | None = Field(default=None, ge=1)
    domain_id: str | None = Field(default=None, max_length=64)
    topic_id: str | None = Field(default=None, max_length=80)
    order_no: int | None = Field(default=None, ge=0, le=9999)
    source_repo: str | None = Field(default=None, max_length=200)
    focus_paths: list[str] = Field(default_factory=list, max_length=24)
    user_instructions: str = Field(default="", max_length=4000)
    runner_type: Literal["builtin", "cli_adapter", "mcp_pull", "task_pack", "cloud_concept"] = "builtin"
    runner_id: str = Field(default="builtin", max_length=64)


class AuthorTaskClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    claimed_by: str = Field(default="external_agent", min_length=1, max_length=120)
    lease_seconds: int = Field(default=600, ge=60, le=3600)


class AuthorTaskSubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lesson: dict[str, Any]
    stale_memory_proposals: list[dict[str, Any]] = Field(default_factory=list, max_length=16)
    telemetry: dict[str, Any] = Field(default_factory=dict)
    submitted_by: str = Field(default="external_agent", max_length=120)


class PatchFromExamIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    exam_id: int | None = Field(default=None, ge=1)
    runner_type: Literal["builtin", "cli_adapter", "mcp_pull", "task_pack", "cloud_concept"] | None = None
    runner_id: str | None = Field(default=None, max_length=64)
    extra_instructions: str = Field(default="", max_length=1500)
    session_id: int | None = Field(default=None, ge=1)


async def _resolve_author_workspace(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    db: AsyncSession = Depends(get_session),
) -> tuple[Workspace, bool]:
    bearer = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
    if is_device_token(bearer):
        device = await authenticate_device_token(db, bearer, required_scope="cards:write")
        ws = await db.get(Workspace, device.workspace_id)
        if ws is None:
            raise HTTPException(404, "未找到设备关联的工作区。")
        return ws, False
    ws_override = request.app.dependency_overrides.get(get_workspace)
    if ws_override is not None:
        ws = await ws_override() if inspect.iscoroutinefunction(ws_override) else ws_override()
        return ws, False
    principal = await require_auth(request=request, authorization=authorization, x_api_token=x_api_token)
    ws = await get_workspace(request=request, session=db, _auth=principal, x_workspace=x_workspace)
    return ws, bool(getattr(principal, "is_owner", False))


@router.get("/author-runners")
async def get_author_runners(
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
) -> dict[str, Any]:
    ws, _ = ws_ctx
    return list_available_runners(ws.id, allow_repo_scan=pack_allows_capability(ws, "repo_scan"))


@router.get("/author-tasks")
async def get_author_tasks(
    status: str | None = Query(default=None, max_length=24),
    limit: int = Query(default=30, ge=1, le=100),
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ws, _ = ws_ctx
    items = await list_author_tasks(db, ws.id, status=status, limit=limit)
    return {"items": items}


@router.post("/author-tasks", status_code=201)
async def post_author_task(
    body: AuthorTaskCreateIn,
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ws, is_owner = ws_ctx
    return await create_author_task(
        db,
        ws,
        mode=body.mode,
        content_format=body.content_format,
        topic=body.topic,
        external_key=body.external_key,
        note_id=body.note_id,
        session_id=body.session_id,
        project_id=body.project_id,
        domain_id=body.domain_id,
        topic_id=body.topic_id,
        order_no=body.order_no,
        source_repo=body.source_repo,
        focus_paths=body.focus_paths,
        user_instructions=body.user_instructions,
        runner_type=body.runner_type,
        runner_id=body.runner_id,
        is_owner=is_owner,
    )


@router.get("/author-tasks/{task_id}")
async def get_author_task_detail(
    task_id: int,
    include_snapshot: bool = Query(default=False),
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ws, _ = ws_ctx
    return await get_author_task(db, ws.id, task_id, include_snapshot=include_snapshot)


@router.get("/author-tasks/{task_id}/events")
async def stream_author_task_sse(
    task_id: int,
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
    db: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    ws, _ = ws_ctx
    initial = await get_author_task(db, ws.id, task_id)
    # Release DB connection BEFORE entering long-lived StreamingResponse to avoid pool exhaustion on 2C2G ECS.
    await db.close()
    return StreamingResponse(
        stream_author_task_events(initial, workspace_id=ws.id, task_id=task_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/author-tasks/{task_id}/claim")
async def post_claim_author_task(
    task_id: int,
    body: AuthorTaskClaimIn,
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ws, _ = ws_ctx
    return await claim_author_task(
        db, ws, task_id, claimed_by=body.claimed_by, lease_seconds=body.lease_seconds
    )


@router.post("/author-tasks/{task_id}/submit")
async def post_submit_author_task(
    task_id: int,
    body: AuthorTaskSubmitIn,
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ws, _ = ws_ctx
    return await submit_author_artifact(
        db,
        ws,
        task_id,
        lesson_payload=body.lesson,
        stale_memory_proposals=body.stale_memory_proposals,
        telemetry=body.telemetry,
        submitted_by=body.submitted_by,
    )


@router.get("/author-tasks/{task_id}/pack")
async def get_author_task_pack(
    task_id: int,
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    from app.domains.study.curriculum.author_service import _load_existing_lesson_dict

    ws, _ = ws_ctx
    task = await get_author_task(db, ws.id, task_id, include_snapshot=True)
    if task.get("mode") == "update":
        _, ex_lesson = await _load_existing_lesson_dict(
            db, ws.id, note_id=task.get("note_id"), external_key=task.get("external_key")
        )
        if ex_lesson is not None:
            task = {**task, "existing_lesson": ex_lesson}
    pack_md = (
        build_html_task_pack_markdown(task)
        if task.get("content_format") == "html_explorable"
        else build_task_pack_markdown(task)
    )
    return {"task_id": task_id, "task_pack_markdown": pack_md}


@router.post("/author-tasks/{task_id}/cancel")
async def post_cancel_author_task(
    task_id: int,
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ws, _ = ws_ctx
    return await cancel_author_task(db, ws, task_id)


@router.get("/notes/{note_id}/patch-plan")
async def get_note_exam_patch_plan(
    note_id: int,
    exam_id: int | None = Query(default=None, ge=1),
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ws, _ = ws_ctx
    return await build_exam_gap_patch_plan(db, ws.id, note_id, exam_id=exam_id)


@router.post("/notes/{note_id}/patch-from-exam", status_code=201)
async def post_note_patch_from_exam(
    note_id: int,
    body: PatchFromExamIn = Body(default_factory=PatchFromExamIn),
    ws_ctx: tuple[Workspace, bool] = Depends(_resolve_author_workspace),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ws, is_owner = ws_ctx
    return await create_exam_gap_patch_task(
        db,
        ws,
        note_id,
        exam_id=body.exam_id,
        runner_type=body.runner_type,
        runner_id=body.runner_id,
        extra_instructions=body.extra_instructions,
        session_id=body.session_id,
        is_owner=is_owner,
    )


__all__ = ["router"]
