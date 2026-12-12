"""Declarative Tier-A CapabilityPlugin registration for the Project domain (`PROJECT_PLUGIN`)."""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, OpSpec, ResourceKind, WorkflowSpec
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.project.card_import import import_project_card
from app.domains.project.code_bridge import ProjectCodeSourceBridge
from app.domains.project.context import project_kind, project_profile
from app.domains.project.ephemeral_scanner import scan_external_project_url
from app.domains.project.import_persistence import upsert_scanned_project_and_memories
from app.domains.project.source_ingest import (
    classify_project_source_url,
    extract_projects_from_text,
    normalize_project_url_or_repo,
)
from app.models import Project, StudySession, Workspace
from app.platform.runtime.capabilities import resolve_runtime_capabilities

logger = logging.getLogger(__name__)


class ProjectItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    name: str
    repo_url: str = ""
    status: str = "NEVER"


class ProjectImportUrlArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=3, max_length=2048)
    name: str | None = Field(default=None, max_length=120)
    role_hint: str | None = Field(default=None, max_length=160)


class ProjectImportTextArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pasted_text: str = Field(min_length=10, max_length=60000)
    name: str | None = Field(default=None, max_length=120)
    source_platform: str = Field(default="pasted_text", max_length=40)
    role_hint: str | None = Field(default=None, max_length=160)
    split_multiple: bool = True


class ProjectUpdateDossierArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: int = Field(gt=0)
    description: str | None = Field(default=None, max_length=2000)
    profile: dict[str, str] = Field(default_factory=dict)


class DeepDiveStartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=800)
    project_id: int | None = Field(default=None, gt=0)
    entry_hint: str | None = Field(default=None, max_length=240)


def _ws_id(ctx: Any) -> int:
    return int(getattr(ctx, "workspace_id"))


def _serialize_project(p: Project) -> dict[str, Any]:
    meta = p.meta or {}
    tree = meta.get("file_tree_sample")
    return {
        "id": p.id,
        "name": p.name,
        "kind": project_kind(p),
        "repo_url": p.repo_url,
        "owner": p.owner,
        "repo": p.repo,
        "status": p.status,
        "description": meta.get("description"),
        "stack": list(meta.get("stack") or []),
        "profile": project_profile(p),
        "fetch_status": meta.get("fetch_status"),
        "fetch_warning": meta.get("fetch_warning") or "",
        "source_ready": bool(meta.get("source_ready", False)),
        "repo_alias": str(meta.get("repo_alias") or p.repo or p.name or ""),
        "file_tree_count": len(tree) if isinstance(tree, list) else 0,
    }


async def list_projects_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, **_kw: Any) -> list[dict[str, Any]]:
    f = filters or {}
    rows = (
        await session.scalars(
            select(Project)
            .where(Project.workspace_id == _ws_id(ctx), Project.archived_at.is_(None))
            .order_by(Project.id.desc())
            .limit(30)
        )
    ).all()
    q = str(f.get("query") or "").strip().lower()
    if q:
        rows = [p for p in rows if q in (p.name or "").lower() or q in (p.repo_url or "").lower() or q in str((p.meta or {}).get("description") or "").lower()]
    return [_serialize_project(p) for p in rows]


async def get_project_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    ws_id = _ws_id(ctx)
    stmt = select(Project).where(Project.workspace_id == ws_id, Project.archived_at.is_(None))
    if isinstance(resource_id, int) or (isinstance(resource_id, str) and resource_id.isdigit()):
        row = await session.scalar(stmt.where(Project.id == int(resource_id)))
    else:
        row = await session.scalar(stmt.where(Project.name == str(resource_id).strip()))
    return _serialize_project(row) if row is not None else None


async def import_url_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, ProjectImportUrlArgs) else ProjectImportUrlArgs.model_validate(params)
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        raise ValueError("工作区不存在。")
    target_url = normalize_project_url_or_repo(args.url.strip())
    parsed = classify_project_source_url(target_url)

    if parsed.get("category") == "code_repo":
        hub = get_edge_ws_hub()
        if not hub.has_live_connection(ws.id):
            caps = await resolve_runtime_capabilities(
                session, workspace_id=ws.id, account_id=getattr(ctx, "account_id", None)
            )
            err_code = "DEVICE_OFFLINE" if caps.paired_devices else "DEVICE_REQUIRED"
            msg = (
                "已配对的本地设备当前离线，无法拉取代码仓库（零源码上云约束：云端禁止直接抓取代码仓库）。"
                if err_code == "DEVICE_OFFLINE"
                else "尚未配对并启动本地边缘设备，无法导入代码仓库（零源码上云约束：代码仅在本地设备拉取与分析）。"
            )
            return {
                "ok": False,
                "status": "error",
                "error_code": err_code,
                "source_ready": False,
                "message": msg,
                "suggestions": [
                    "在本地终端运行 `interviewbuddy daemon start` 后重试",
                    "前往 `/settings?tab=devices` 配对或检查本地设备连接状态",
                ],
                "ui_navigate": "/settings?tab=devices",
            }

        rpc_res = await hub.dispatch_rpc(
            workspace_id=ws.id,
            method="repo_resolve_or_fetch",
            params={"url": target_url, "branch": parsed.get("branch") or "", "name": args.name or ""},
            timeout_ms=150_000,
        )
        if not rpc_res.get("ok"):
            return {
                "ok": False,
                "status": "error",
                "error_code": str(rpc_res.get("error_code") or "DEVICE_REPO_FETCH_FAILED"),
                "source_ready": False,
                "message": str(rpc_res.get("message") or "本地设备拉取仓库失败，未创建项目档案。"),
                "suggestions": list(
                    rpc_res.get("suggestions")
                    or ["检查本地 Git 凭据与仓库地址后重试", "在本地终端执行 `interviewbuddy daemon status` 检查状态"]
                ),
                "ui_navigate": str(rpc_res.get("ui_navigate") or "/settings?tab=devices"),
            }

        res_data = rpc_res.get("result") if isinstance(rpc_res.get("result"), dict) else {}
        file_tree = [str(p) for p in (res_data.get("file_tree") or []) if isinstance(p, str) and p.strip()]
        stack_hints = [str(s) for s in (res_data.get("stack_hints") or res_data.get("stack") or []) if str(s).strip()]
        repo_alias = str(res_data.get("repo_alias") or parsed.get("repo") or args.name or "repo").strip()
        source_origin = str(res_data.get("source_origin") or "edge_managed_clone").strip()
        commit_sha = str(res_data.get("commit_sha") or "").strip()
        provider = str(parsed.get("provider") or "github")
        summary_text = str(
            res_data.get("summary") or f"已通过本地边缘设备同步仓库 {repo_alias}（共 {len(file_tree)} 个源码文件）。"
        ).strip()
        dossier = {
            "name": (args.name or "").strip() or str(res_data.get("name") or parsed.get("repo") or repo_alias),
            "provider": provider,
            "platform_label": str(parsed.get("platform_label") or provider),
            "repo_url": target_url,
            "owner": str(parsed.get("owner") or ""),
            "repo": str(parsed.get("repo") or repo_alias),
            "default_branch": str(res_data.get("branch") or parsed.get("branch") or "main"),
            "summary": summary_text,
            "stack": stack_hints,
            "file_tree_sample": file_tree[:200],
            "source_kind": "edge_wss_repo",
            "file_kind": provider,
            "fetch_mode": "edge_wss_local",
            "fetch_status": "live_edge",
            "source_ready": True,
            "repo_alias": repo_alias,
            "source_origin": source_origin,
            "commit_sha": commit_sha,
            "profile": dict(res_data.get("profile") or {}),
            "key_highlights": list(res_data.get("key_highlights") or []),
            "interview_probes": list(res_data.get("interview_probes") or []),
            "memories": list(res_data.get("memories") or []),
        }
        project, mems = await upsert_scanned_project_and_memories(
            session,
            ws,
            dossier,
            repo_url=target_url,
            owner=dossier["owner"],
            repo=dossier["repo"],
            kind=provider,
            name_override=args.name,
        )
        proj_id = int(project.id)
        after_payload = {**_serialize_project(project), "memories_count": len(mems)}

        raw_card = res_data.get("project_card")
        if isinstance(raw_card, dict):
            try:
                target_proj = await session.get(Project, proj_id)
                async with session.begin_nested():
                    await import_project_card(
                        session,
                        ws,
                        raw_card,
                        device_id=rpc_res.get("device_id"),
                        project=target_proj or project,
                        commit=False,
                    )
                if target_proj is not None:
                    after_payload = {**_serialize_project(target_proj), "memories_count": len(mems)}
            except Exception as exc:
                logger.warning(
                    "import_url_op project_card import failed for project=%s (%s): %s",
                    proj_id,
                    type(exc).__name__,
                    exc,
                )

        sess_id = getattr(ctx, "session_id", None)
        if sess_id is not None:
            study_sess = await session.get(StudySession, int(sess_id))
            if study_sess is not None and study_sess.workspace_id == ws.id:
                study_sess.context = {
                    **(study_sess.context or {}),
                    "project_id": proj_id,
                    "last_imported_project_id": proj_id,
                }
                await session.flush()

        return {
            "ok": True,
            "project_id": proj_id,
            "repo_alias": repo_alias,
            "source_ready": True,
            "source_origin": source_origin,
            "file_count": len(file_tree),
            "file_tree_sample": file_tree[:40],
            "stack": stack_hints,
            "commit_sha": commit_sha,
            "summary": summary_text,
            "target_ref": f"project:{proj_id}",
            "before": {"project_ids": [proj_id]},
            "after": after_payload,
            "client_effects": [{"type": "refresh_context"}],
        }

    dossier = await scan_external_project_url(
        target_url,
        role_hint=(args.role_hint or ws.target_role),
        workspace_id=ws.id,
        account_id=getattr(ctx, "account_id", None),
        is_owner=bool(getattr(ctx, "is_owner", False)),
    )
    fetch_status = str(dossier.get("fetch_status") or "")
    if fetch_status != "live":
        return {
            "ok": False,
            "status": "error",
            "error_code": fetch_status or "fetch_failed",
            "source_ready": False,
            "message": str(dossier.get("fetch_warning") or "外部网页抓取失败，未能提取有效内容。"),
            "suggestions": list(dossier.get("fallback_actions") or ["请直接粘贴正文或使用浏览器插件导入"]),
        }
    provider = str(dossier.get("provider") or "portfolio")
    project, mems = await upsert_scanned_project_and_memories(
        session,
        ws,
        dossier,
        repo_url=str(dossier.get("repo_url") or target_url),
        owner=str(dossier.get("owner") or ""),
        repo=str(dossier.get("repo") or ""),
        kind=provider,
        name_override=args.name,
    )
    await session.flush()
    return {
        "ok": True,
        "project_id": project.id,
        "summary": f"已导入项目档案：{project.name}",
        "target_ref": f"project:{project.id}",
        "before": {"project_ids": [project.id]},
        "after": {**_serialize_project(project), "memories_count": len(mems)},
        "client_effects": [{"type": "refresh_context"}],
    }


async def import_text_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, ProjectImportTextArgs) else ProjectImportTextArgs.model_validate(params)
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        raise ValueError("工作区不存在。")
    dossiers = extract_projects_from_text(
        args.pasted_text,
        source_platform=args.source_platform,
        role_hint=(args.role_hint or ws.target_role),
        name_override=args.name,
        split_multiple=args.split_multiple,
    )
    created_ids: list[int] = []
    views: list[dict[str, Any]] = []
    for d in dossiers:
        proj, _mems = await upsert_scanned_project_and_memories(
            session,
            ws,
            d,
            repo_url="",
            kind=str(d.get("provider") or args.source_platform),
            name_override=args.name if len(dossiers) == 1 else None,
        )
        created_ids.append(proj.id)
        views.append(_serialize_project(proj))
    await session.flush()
    return {
        "ok": True,
        "project_id": created_ids[0],
        "summary": f"已导入 {len(views)} 个项目档案：{views[0]['name']}",
        "target_ref": f"project:{created_ids[0]}",
        "before": {"project_ids": created_ids},
        "after": {"projects": views},
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_import_project(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id = _ws_id(ctx)
    now = datetime.now(timezone.utc)
    for pid in before.get("project_ids") or []:
        row = await session.scalar(select(Project).where(Project.id == int(pid), Project.workspace_id == ws_id))
        if row is not None:
            row.archived_at = now
    await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def update_dossier_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, ProjectUpdateDossierArgs) else ProjectUpdateDossierArgs.model_validate(params)
    row = await session.scalar(
        select(Project).where(Project.id == args.project_id, Project.workspace_id == _ws_id(ctx), Project.archived_at.is_(None)).with_for_update()
    )
    if row is None:
        raise ValueError(f"项目 #{args.project_id} 不存在。")
    prev_meta = dict(row.meta or {})
    next_meta = dict(prev_meta)
    if args.description is not None:
        next_meta["description"] = args.description.strip()
    if args.profile:
        next_meta["profile"] = {**project_profile(row), **{str(k): str(v).strip() for k, v in args.profile.items()}}
    row.meta = next_meta
    await session.flush()
    return {
        "ok": True,
        "summary": f"已更新项目档案：{row.name}",
        "target_ref": f"project:{row.id}",
        "before": {"project_id": row.id, "meta": prev_meta},
        "after": _serialize_project(row),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_update_dossier(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    pid = before.get("project_id")
    if pid and isinstance(before.get("meta"), dict):
        row = await session.scalar(select(Project).where(Project.id == int(pid), Project.workspace_id == _ws_id(ctx)))
        if row is not None:
            row.meta = dict(before["meta"])
            await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def deep_dive_start_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    from app.ai.harness.subagents.project_deep_dive import (
        _ACTIVE_SUBAGENT_SESSION_FACTORY,
        run_project_deep_dive_subagent,
    )
    from app.ai.harness.tools.registry import AgentToolContext

    args = params if isinstance(params, DeepDiveStartArgs) else DeepDiveStartArgs.model_validate(params)
    sf = _ACTIVE_SUBAGENT_SESSION_FACTORY.get()
    if sf is None:
        from app.db import SessionLocal

        sf = SessionLocal
    agent_ctx = ctx if isinstance(ctx, AgentToolContext) else AgentToolContext(
        workspace_id=_ws_id(ctx),
        session_id=getattr(ctx, "session_id", None),
        message_id=getattr(ctx, "message_id", None),
        project_id=getattr(ctx, "project_id", None),
        is_owner=bool(getattr(ctx, "is_owner", False)),
        account_id=getattr(ctx, "account_id", None),
    )
    summary = await run_project_deep_dive_subagent(
        session_factory=sf,
        ctx=agent_ctx,
        question=args.question,
        project_id=args.project_id,
        entry_hint=args.entry_hint,
    )
    return {"ok": summary.status in ("ok", "partial"), **summary.model_dump(mode="json")}


from app.domains.project.debrief_workflow import INTERVIEW_DEBRIEF_WORKFLOW_SPEC
from app.domains.project.intake_workflow import PROJECT_INTAKE_WORKFLOW_SPEC

PROJECT_PLUGIN = CapabilityPlugin(
    id="project",
    description="Project dossiers, SSRF-guarded URL/text import, deep-dive code subagent, and CodeSourceBridge.",
    resources=(
        ResourceKind(
            kind="project",
            description="代码仓库与完整项目技术档案（仅在用户明确要求导入仓库 URL 或将多段落项目经历入库项目列表时使用；简短“帮我记下来/我做过…”优先写入 memory 资源）。",
            item_model=ProjectItemModel,
            list_handler=list_projects_res,
            get_handler=get_project_res,
            ops={
                "import_url": OpSpec(
                    name="import_url",
                    args_model=ProjectImportUrlArgs,
                    risk="T1",
                    handler=import_url_op,
                    undo=undo_import_project,
                    description="从外部仓库或个人主页 URL 抓取并导入项目档案（SSRF 受保护）。",
                ),
                "import_text": OpSpec(
                    name="import_text",
                    args_model=ProjectImportTextArgs,
                    risk="T1",
                    handler=import_text_op,
                    undo=undo_import_project,
                    description="从粘贴的项目描述或简历文本解析并导入项目档案。",
                ),
                "update_dossier": OpSpec(
                    name="update_dossier",
                    args_model=ProjectUpdateDossierArgs,
                    risk="T1",
                    handler=update_dossier_op,
                    undo=undo_update_dossier,
                    description="补充或修正项目背景、职责、决策与结果档案。",
                ),
            },
        ),
    ),
    workflows=(
        WorkflowSpec(
            name="project_deep_dive",
            description="只读多文件项目源码调用链深挖子代理（start）。",
            actions={
                "start": OpSpec(
                    name="start",
                    args_model=DeepDiveStartArgs,
                    risk="T0",
                    handler=deep_dive_start_wf,
                    quota_gated=True,
                    readonly=True,
                    description="启动只读项目源码调用链深挖分析。",
                ),
            },
        ),
        PROJECT_INTAKE_WORKFLOW_SPEC,
        INTERVIEW_DEBRIEF_WORKFLOW_SPEC,
    ),
    code_bridge=ProjectCodeSourceBridge(),
)
