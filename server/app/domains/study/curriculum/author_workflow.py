"""Unified A2A Curriculum Authoring Workflow (`run_workflow("curriculum_author", ...)`).

Exposes curriculum generation, incremental updating, runner discovery, Pull-A2A MCP
task claim/submit, and Task Pack export to BOTH Web Chat Agent and remote `/mcp`
Streamable HTTP with zero top-level tool schema bloat (100% constant Prefix KV-Cache).
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.eval.curriculum_validator import (
    build_html_task_pack_markdown,
    build_task_pack_markdown,
)
from app.ai.harness.contracts import OpSpec, WorkflowSpec
from app.ai.packs import pack_allows_capability
from app.domains.study.curriculum.author_service import (
    _load_existing_lesson_dict,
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


class AuthorEmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _coerce_title_alias_to_topic(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    out = dict(data)
    if "title" in out:
        raw_title = out.pop("title")
        if not str(out.get("topic") or "").strip() and isinstance(raw_title, str) and raw_title.strip():
            out["topic"] = raw_title.strip()
    for alias_key in ("outline", "instructions", "content_outline"):
        if alias_key in out:
            raw_inst = out[alias_key]
            normalized_inst: str | None = None
            if isinstance(raw_inst, str):
                normalized_inst = raw_inst.strip()
            elif isinstance(raw_inst, list) and all(isinstance(x, str) for x in raw_inst):
                normalized_inst = "\n".join(x.strip() for x in raw_inst if x.strip())
            if normalized_inst is not None:
                out.pop(alias_key)
                if not str(out.get("user_instructions") or "").strip() and normalized_inst:
                    out["user_instructions"] = normalized_inst
    if "repo" in out:
        raw_repo = out.pop("repo")
        if not str(out.get("source_repo") or "").strip() and isinstance(raw_repo, str) and raw_repo.strip():
            out["source_repo"] = raw_repo.strip()
    return out


class AuthorCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @model_validator(mode="before")
    @classmethod
    def _accept_title_alias(cls, data: Any) -> Any:
        return _coerce_title_alias_to_topic(data)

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

    @model_validator(mode="before")
    @classmethod
    def _accept_title_alias(cls, data: Any) -> Any:
        return _coerce_title_alias_to_topic(data)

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


class AuthorPatchPlanArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    note_id: int = Field(ge=1)
    exam_id: int | None = Field(default=None, ge=1)
    extra_instructions: str = Field(default="", max_length=1200)


class AuthorPatchFromExamArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    note_id: int = Field(ge=1)
    exam_id: int | None = Field(default=None, ge=1)
    runner_type: Literal["builtin", "cli_adapter", "mcp_pull", "task_pack", "cloud_concept"] | None = None
    runner_id: str | None = Field(default=None, max_length=64)
    extra_instructions: str = Field(default="", max_length=1200)


def _refresh_curriculum_effect(res: dict[str, Any], *, action: str, phase: str = "queued") -> list[dict[str, Any]]:
    task_obj = res.get("task") if isinstance(res.get("task"), dict) else {}
    eff: dict[str, Any] = {"type": "refresh_curriculum", "action": action, "phase": phase}
    if isinstance(task_obj.get("task_id"), int):
        eff["task_id"] = task_obj["task_id"]
    note_id = task_obj.get("note_id")
    if not isinstance(note_id, int):
        imp = task_obj.get("result", {}).get("import_result", {}) if isinstance(task_obj.get("result"), dict) else {}
        note_id = imp.get("note_id") if isinstance(imp, dict) else None
    if isinstance(note_id, int):
        eff["note_id"] = note_id
    return [eff]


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
    ws = await _load_ws(db, ctx)
    return {"ok": True, **list_available_runners(int(ctx.workspace_id), allow_repo_scan=pack_allows_capability(ws, "repo_scan"))}


def _normalize_runner_for_pack(
    ws: Workspace, *, runner_type: str, runner_id: str, source_repo: str | None, focus_paths: list[str]
) -> tuple[str, str, dict[str, Any] | None]:
    if pack_allows_capability(ws, "repo_scan"):
        return runner_type, runner_id, None
    if source_repo or focus_paths or runner_type not in {"builtin", "cloud_concept", "task_pack"}:
        return runner_type, runner_id, {
            "ok": False, "error_code": "PACK_CAPABILITY_DISABLED",
            "message": "当前职业方向不支持本地代码仓或外部 IDE 读码精讲，请使用云端概念精讲（cloud_concept）或任务包（task_pack）。",
            "suggestions": ["改传 runner_type='cloud_concept', runner_id='cloud_concept'，且不传 source_repo。"],
        }
    if runner_type == "builtin":
        return "cloud_concept", "cloud_concept", None
    return runner_type, runner_id, None


async def _prepare_create_proposal(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorCreateArgs) else AuthorCreateArgs.model_validate(params)
    ws = await _load_ws(db, ctx)
    eff_rt, eff_rid, err = _normalize_runner_for_pack(
        ws, runner_type=args.runner_type, runner_id=args.runner_id, source_repo=args.source_repo, focus_paths=args.focus_paths
    )
    if err is not None:
        return err
    eff_mode = "concept_cloud" if eff_rt == "cloud_concept" else args.mode
    eff_repo = None if eff_rt == "cloud_concept" else args.source_repo
    enriched = {**args.model_dump(mode="json"), "mode": eff_mode, "runner_type": eff_rt, "runner_id": eff_rid, "source_repo": eff_repo}
    diff_fields = [
        {"label": "讲义主题", "before": "—", "after": args.topic},
        {"label": "呈现形式", "before": "—", "after": args.content_format},
        {"label": "执行引擎", "before": "—", "after": eff_rt},
    ]
    if eff_repo:
        diff_fields.append({"label": "关联代码仓", "before": "—", "after": eff_repo})
    return {"ok": True, "params": enriched, "title": f"curriculum_author.create · {args.topic[:60]}", "diff_fields": diff_fields}


async def _wf_create(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorCreateArgs) else AuthorCreateArgs.model_validate(params)
    ws = await _load_ws(db, ctx)
    eff_rt, eff_rid, err = _normalize_runner_for_pack(
        ws, runner_type=args.runner_type, runner_id=args.runner_id, source_repo=args.source_repo, focus_paths=args.focus_paths
    )
    if err is not None:
        return err
    eff_mode = "concept_cloud" if eff_rt == "cloud_concept" else args.mode
    eff_repo = None if eff_rt == "cloud_concept" else args.source_repo
    try:
        res = await create_author_task(
            db, ws, mode=eff_mode, content_format=args.content_format, topic=args.topic, external_key=args.external_key,
            session_id=getattr(ctx, "session_id", None), domain_id=args.domain_id, topic_id=args.topic_id, order_no=args.order_no,
            source_repo=eff_repo, focus_paths=args.focus_paths, user_instructions=args.user_instructions,
            runner_type=eff_rt, runner_id=eff_rid, is_owner=_is_owner(ctx), commit=False,
        )
    except HTTPException as exc:
        return _translate_http_err(exc)
    if not res.get("ok"):
        return res
    return {**res, "client_effects": _refresh_curriculum_effect(res, action="create", phase="queued")}


async def _prepare_update_proposal(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorUpdateArgs) else AuthorUpdateArgs.model_validate(params)
    if args.note_id is None and not args.external_key:
        return {
            "ok": False,
            "error_code": "MISSING_TARGET",
            "message": "更新精讲必须提供 `note_id` 或 `external_key`。",
            "suggestions": ["先通过 `query_resources(kind='note')` 确认目标讲义 `note_id`，或直接使用当前右侧打开讲义的 `note_id`。"],
        }
    existing_note, existing_lesson = await _load_existing_lesson_dict(
        db,
        int(ctx.workspace_id),
        note_id=args.note_id,
        external_key=args.external_key,
    )
    if existing_note is None:
        return {
            "ok": False,
            "error_code": "NOTE_NOT_FOUND",
            "message": f"未找到要更新的精讲讲义（note_id={args.note_id!r}, external_key={args.external_key!r}）。",
            "suggestions": ["先通过 `query_resources(kind='note')` 确认当前工作区内的 `note_id` 后重试。"],
        }
    ws = await _load_ws(db, ctx)
    eff_rt, eff_rid, cap_err = _normalize_runner_for_pack(
        ws, runner_type=args.runner_type, runner_id=args.runner_id, source_repo=args.source_repo, focus_paths=args.focus_paths
    )
    if cap_err is not None:
        return cap_err
    if eff_rt == "cloud_concept" and existing_note.source_repo:
        return {
            "ok": False,
            "error_code": "CLOUD_CONCEPT_INCOMPATIBLE_WITH_REPO_LESSON",
            "message": (
                f"讲义 #{existing_note.id}《{existing_note.title}》关联代码仓 `{existing_note.source_repo}`，"
                "云端纯概念模式（cloud_concept）无法增量更新源码讲义；请改选 `builtin`、`cli_adapter`、`mcp_pull` 或 `task_pack` 后重新提交。"
            ),
            "suggestions": ["改传 runner_type='builtin', runner_id='builtin'（本机在线时）或 'mcp_pull' / 'task_pack'。"],
        }
    resolved_topic = (args.topic or existing_note.title or existing_note.external_key or f"note_{existing_note.id}").strip()[:240]
    resolved_ek = (args.external_key or existing_note.external_key or None)
    resolved_fmt = args.content_format or (
        str(existing_lesson.get("content_format") or "markdown") if existing_lesson else "markdown"
    )
    resolved_repo = None if eff_rt == "cloud_concept" else (args.source_repo or existing_note.source_repo or None)
    enriched_params = {
        **args.model_dump(mode="json"),
        "note_id": existing_note.id, "external_key": resolved_ek, "topic": resolved_topic,
        "content_format": resolved_fmt, "source_repo": resolved_repo, "runner_type": eff_rt, "runner_id": eff_rid,
    }
    diff_fields = [{"label": "目标讲义", "before": "—", "after": f"#{existing_note.id} · {resolved_topic}"}]
    if resolved_fmt:
        diff_fields.append({"label": "呈现形式", "before": "—", "after": resolved_fmt})
    if eff_rt:
        diff_fields.append({"label": "执行引擎", "before": "—", "after": eff_rt})
    if resolved_repo:
        diff_fields.append({"label": "关联代码仓", "before": "—", "after": resolved_repo})
    if args.user_instructions:
        diff_fields.append({"label": "精修要点", "before": "—", "after": args.user_instructions[:400]})
    return {
        "ok": True, "params": enriched_params, "title": f"curriculum_author.update · #{existing_note.id}",
        "diff_fields": diff_fields, "extra_meta": {"target_note_id": existing_note.id, "target_note_title": resolved_topic},
    }


async def _wf_update(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorUpdateArgs) else AuthorUpdateArgs.model_validate(params)
    if args.note_id is None and not args.external_key:
        return {"ok": False, "error_code": "MISSING_TARGET", "message": "更新精讲必须提供 `note_id` 或 `external_key`。"}
    ws = await _load_ws(db, ctx)
    eff_rt, eff_rid, err = _normalize_runner_for_pack(
        ws, runner_type=args.runner_type, runner_id=args.runner_id, source_repo=args.source_repo, focus_paths=args.focus_paths
    )
    if err is not None:
        return err
    eff_repo = None if eff_rt == "cloud_concept" else args.source_repo
    try:
        res = await create_author_task(
            db, ws, mode="update", content_format=args.content_format, topic=args.topic, external_key=args.external_key,
            note_id=args.note_id, session_id=getattr(ctx, "session_id", None), source_repo=eff_repo, focus_paths=args.focus_paths,
            user_instructions=args.user_instructions, runner_type=eff_rt, runner_id=eff_rid, is_owner=_is_owner(ctx), commit=False,
        )
    except HTTPException as exc:
        return _translate_http_err(exc)
    if not res.get("ok"):
        return res
    return {**res, "client_effects": _refresh_curriculum_effect(res, action="update", phase="queued")}


async def _wf_patch_plan(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorPatchPlanArgs) else AuthorPatchPlanArgs.model_validate(params)
    try:
        plan = await build_exam_gap_patch_plan(
            db,
            int(ctx.workspace_id),
            args.note_id,
            exam_id=args.exam_id,
            extra_instructions=args.extra_instructions,
        )
    except HTTPException as exc:
        return _translate_http_err(exc)
    return {"ok": True, "plan": plan}


async def _wf_patch_from_exam(db: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, AuthorPatchFromExamArgs) else AuthorPatchFromExamArgs.model_validate(params)
    ws = await _load_ws(db, ctx)
    try:
        out = await create_exam_gap_patch_task(
            db,
            ws,
            args.note_id,
            exam_id=args.exam_id,
            runner_type=args.runner_type,
            runner_id=args.runner_id,
            extra_instructions=args.extra_instructions,
            session_id=getattr(ctx, "session_id", None),
            is_owner=_is_owner(ctx),
            commit=False,
        )
    except HTTPException as exc:
        return _translate_http_err(exc)
    task_res = out.get("task") if isinstance(out.get("task"), dict) else {}
    merged = {
        **task_res,
        "ok": bool(task_res and task_res.get("ok", True)),
        "patch_plan": out.get("patch_plan"),
    }
    if not merged["ok"]:
        return merged
    return {**merged, "client_effects": _refresh_curriculum_effect(merged, action="patch_from_exam", phase="queued")}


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
    return {**res, "client_effects": _refresh_curriculum_effect(res, action="submit_artifact", phase="completed")}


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
            risk="T2",
            quota_gated=True,
            handler=_wf_create,
            prepare_proposal=_prepare_create_proposal,
            description="提议生成新的个性化精讲讲义（支持可交互 HTML 与源码/云端概念模式；需用户在网页卡片批准后执行）。",
        ),
        "update": OpSpec(
            name="update",
            args_model=AuthorUpdateArgs,
            risk="T2",
            quota_gated=True,
            handler=_wf_update,
            prepare_proposal=_prepare_update_proposal,
            description="提议对已有精讲讲义做最小增量更新（保留原 SRS 进度与个人批注；需用户在网页卡片批准后执行）。",
        ),
        "patch_plan": OpSpec(
            name="patch_plan",
            args_model=AuthorPatchPlanArgs,
            risk="T0",
            readonly=True,
            handler=_wf_patch_plan,
            description="只读零成本预检讲义最近一次正式考试的失分洞、0 分漏块与推荐补洞引擎。",
        ),
        "patch_from_exam": OpSpec(
            name="patch_from_exam",
            args_model=AuthorPatchFromExamArgs,
            risk="T2",
            quota_gated=True,
            handler=_wf_patch_from_exam,
            description="提议按最近正式考试暴露的失分项给讲义打增量补丁（需用户在网页卡片批准后执行）。",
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
