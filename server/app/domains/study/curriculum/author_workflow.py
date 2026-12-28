"""Unified A2A Curriculum Authoring Workflow (`run_workflow("curriculum_author", ...)`).

Exposes curriculum generation, incremental updating, runner discovery, Pull-A2A MCP
task claim/submit, and Task Pack export to BOTH Web Chat Agent and remote `/mcp`
Streamable HTTP with zero top-level tool schema bloat (100% constant Prefix KV-Cache).
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.eval.curriculum_validator import (
    build_html_task_pack_markdown,
    build_task_pack_markdown,
)
from app.ai.harness.contracts import OpSpec, WorkflowSpec
from app.domains.study.curriculum.author_service import (
    claim_author_task,
    create_author_task,
    get_author_task,
    list_author_tasks,
    list_available_runners,
    submit_author_artifact,
)
from app.models import Workspace


class AuthorEmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AuthorCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    topic: str = Field(min_length=1, max_length=240)
    external_key: str | None = Field(default=None, max_length=120)
    mode: Literal["create", "concept_cloud"] = "create"
    content_format: Literal["markdown", "html_explorable"] = "markdown"
    domain_id: str | None = Field(default=None, max_length=64)
    topic_id: str | None = Field(default=None, max_length=80)
    order_no: int | None = Field(default=None, ge=0, le=9999)
    source_repo: str | None = Field(default=None, max_length=200)
    focus_paths: list[str] = Field(default_factory=list, max_length=24)
    user_instructions: str = Field(default="", max_length=4000)
    runner_type: Literal["builtin", "cli_adapter", "mcp_pull", "task_pack", "cloud_concept"] = "builtin"
    runner_id: str = Field(default="builtin", max_length=64)


class AuthorUpdateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    note_id: int | None = Field(default=None, ge=1)
    external_key: str | None = Field(default=None, max_length=120)
    topic: str = Field(default="", max_length=240)
    content_format: Literal["markdown", "html_explorable"] | None = None
    source_repo: str | None = Field(default=None, max_length=200)
    focus_paths: list[str] = Field(default_factory=list, max_length=24)
    user_instructions: str = Field(default="", max_length=4000)
    runner_type: Literal["builtin", "cli_adapter", "mcp_pull", "task_pack", "cloud_concept"] = "builtin"
    runner_id: str = Field(default="builtin", max_length=64)


class AuthorTaskIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: int = Field(ge=1)


class AuthorListTasksArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str | None = Field(default=None, max_length=24)
    limit: int = Field(default=20, ge=1, le=50)


class AuthorClaimArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    task_id: int = Field(ge=1)
    claimed_by: str = Field(default="mcp_agent", min_length=1, max_length=120)
    lease_seconds: int = Field(default=600, ge=60, le=3600)


class AuthorSubmitArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: int = Field(ge=1)
    lesson: dict[str, Any]
    stale_memory_proposals: list[dict[str, Any]] = Field(default_factory=list, max_length=16)
    submitted_by: str = Field(default="mcp_agent", max_length=120)


async def _load_ws(db: AsyncSession, ctx: Any) -> Workspace:
    ws = await db.get(Workspace, int(ctx.workspace_id))
    if ws is None:
        raise ValueError(f"工作区 #{ctx.workspace_id} 不存在。")
    return ws


def _is_owner(ctx: Any) -> bool:
    principal = getattr(ctx, "principal", None)
    return bool(getattr(principal, "is_owner", False) or getattr(ctx, "is_owner", False))


def _translate_http_err(exc: HTTPException) -> dict[str, Any]:
    detail = exc.detail
    if isinstance(detail, dict):
        return {
            "ok": False,
            "error_code": str(detail.get("code") or f"HTTP_{exc.status_code}"),
            "message": str(detail.get("message") or detail),
            **{k: v for k, v in detail.items() if k not in {"code", "message"}},
        }
    return {"ok": False, "error_code": f"HTTP_{exc.status_code}", "message": str(detail)}


async def _wf_list_runners(db: AsyncSession, ctx: Any, _params: Any) -> dict[str, Any]:
    return {"ok": True, **list_available_runners(int(ctx.workspace_id))}


async def _wf_create(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorCreateArgs) else AuthorCreateArgs.model_validate(params)
    ws = await _load_ws(db, ctx)
    try:
        res = await create_author_task(
            db,
            ws,
            mode=args.mode,
            content_format=args.content_format,
            topic=args.topic,
            external_key=args.external_key,
            session_id=getattr(ctx, "session_id", None),
            domain_id=args.domain_id,
            topic_id=args.topic_id,
            order_no=args.order_no,
            source_repo=args.source_repo,
            focus_paths=args.focus_paths,
            user_instructions=args.user_instructions,
            runner_type=args.runner_type,
            runner_id=args.runner_id,
            is_owner=_is_owner(ctx),
        )
    except HTTPException as exc:
        return _translate_http_err(exc)
    return {**res, "client_effects": [{"type": "refresh_curriculum"}]}


async def _wf_update(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorUpdateArgs) else AuthorUpdateArgs.model_validate(params)
    if args.note_id is None and not args.external_key:
        return {"ok": False, "error_code": "MISSING_TARGET", "message": "更新精讲必须提供 `note_id` 或 `external_key`。"}
    ws = await _load_ws(db, ctx)
    try:
        res = await create_author_task(
            db,
            ws,
            mode="update",
            content_format=args.content_format,
            topic=args.topic,
            external_key=args.external_key,
            note_id=args.note_id,
            session_id=getattr(ctx, "session_id", None),
            source_repo=args.source_repo,
            focus_paths=args.focus_paths,
            user_instructions=args.user_instructions,
            runner_type=args.runner_type,
            runner_id=args.runner_id,
            is_owner=_is_owner(ctx),
        )
    except HTTPException as exc:
        return _translate_http_err(exc)
    return {**res, "client_effects": [{"type": "refresh_curriculum"}]}


async def _wf_status(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorTaskIdArgs) else AuthorTaskIdArgs.model_validate(params)
    try:
        task = await get_author_task(db, int(ctx.workspace_id), args.task_id)
    except HTTPException as exc:
        return _translate_http_err(exc)
    return {"ok": True, "task": task}


async def _wf_list_tasks(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorListTasksArgs) else AuthorListTasksArgs.model_validate(params or {})
    items = await list_author_tasks(db, int(ctx.workspace_id), status=args.status, limit=args.limit)
    return {"ok": True, "items": items}


async def _wf_claim_task(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorClaimArgs) else AuthorClaimArgs.model_validate(params)
    ws = await _load_ws(db, ctx)
    try:
        return await claim_author_task(db, ws, args.task_id, claimed_by=args.claimed_by, lease_seconds=args.lease_seconds)
    except HTTPException as exc:
        return _translate_http_err(exc)


async def _wf_submit_artifact(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorSubmitArgs) else AuthorSubmitArgs.model_validate(params)
    ws = await _load_ws(db, ctx)
    try:
        res = await submit_author_artifact(
            db,
            ws,
            args.task_id,
            lesson_payload=args.lesson,
            stale_memory_proposals=args.stale_memory_proposals,
            submitted_by=args.submitted_by,
        )
    except HTTPException as exc:
        return _translate_http_err(exc)
    return {**res, "client_effects": [{"type": "refresh_curriculum"}]}


async def _wf_export_pack(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorTaskIdArgs) else AuthorTaskIdArgs.model_validate(params)
    try:
        task = await get_author_task(db, int(ctx.workspace_id), args.task_id, include_snapshot=True)
    except HTTPException as exc:
        return _translate_http_err(exc)
    pack_md = (
        build_html_task_pack_markdown(task)
        if task.get("content_format") == "html_explorable"
        else build_task_pack_markdown(task)
    )
    return {"ok": True, "task_id": args.task_id, "task_pack_markdown": pack_md}


CURRICULUM_AUTHOR_WORKFLOW_SPEC = WorkflowSpec(
    name="curriculum_author",
    description=(
        "个性化项目精讲讲义生成与增量更新工作流（A2A 统一任务信封：支持内置 Edge 精讲引擎、"
        "本机 CLI Agent、外部 IDE MCP 认领提交、任务包导出与云端知识库纯概念模式；结合个人画像、记忆与弱项）。"
    ),
    actions={
        "list_runners": OpSpec(
            name="list_runners",
            args_model=AuthorEmptyArgs,
            risk="T0",
            handler=_wf_list_runners,
            description="查询当前工作区可用的精讲执行器（Edge 内置 / 本机白名单 CLI / MCP 协作 / 任务包 / 云端知识库）。",
        ),
        "create": OpSpec(
            name="create",
            args_model=AuthorCreateArgs,
            risk="T1",
            handler=_wf_create,
            description="创建并派发新的个性化精讲讲义生成任务（支持源码模式与云端概念模式）。",
        ),
        "update": OpSpec(
            name="update",
            args_model=AuthorUpdateArgs,
            risk="T1",
            handler=_wf_update,
            description="按最新磁盘源码与个人记忆/弱项对已有精讲讲义做最小增量更新（保留全部 SRS 进度与个人批注）。",
        ),
        "status": OpSpec(
            name="status",
            args_model=AuthorTaskIdArgs,
            risk="T0",
            handler=_wf_status,
            description="查询指定精讲生成/更新任务的实时进度、验真结果与过期记忆修正提案。",
        ),
        "list_tasks": OpSpec(
            name="list_tasks",
            args_model=AuthorListTasksArgs,
            risk="T0",
            handler=_wf_list_tasks,
            description="列出工作区精讲生成/更新任务列表（支持 Pull-A2A 外部 Agent 按状态筛选）。",
        ),
        "claim_task": OpSpec(
            name="claim_task",
            args_model=AuthorClaimArgs,
            risk="T1",
            handler=_wf_claim_task,
            description="外部 MCP/IDE Agent 原子认领待执行精讲任务，获取完整 4 层个性化画像与旧讲义快照。",
        ),
        "submit_artifact": OpSpec(
            name="submit_artifact",
            args_model=AuthorSubmitArgs,
            risk="T1",
            handler=_wf_submit_artifact,
            description="提交外部/内置 Agent 生成的精讲 JSON，经 L1 校验与隐私脱敏后幂等入库并生成 T2 记忆修正提案。",
        ),
        "export_pack": OpSpec(
            name="export_pack",
            args_model=AuthorTaskIdArgs,
            risk="T0",
            handler=_wf_export_pack,
            description="导出零耦合任务包 Markdown，供粘贴到豆包或任意外部对话应用生成后回贴导入。",
        ),
    },
)

__all__ = ["CURRICULUM_AUTHOR_WORKFLOW_SPEC"]
