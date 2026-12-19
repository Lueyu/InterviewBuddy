"""项目 API：登记仓库、维护个人资料和读取历史记录。"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace
from app.api.v1.projects_ingest import (
    _import_repository_url,
    import_project_text,
    resync_project,
    scan_ephemeral_upload,
    scan_project_url,
)
from app.api.v1.projects_ingest import router as _ingest_router
from app.api.v1.projects_schemas import (
    _PROVIDERS,
    ProjectImportTextIn,
    ProjectIn,
    ProjectProfile,
    ProjectProfileIn,
    ProjectResyncIn,
    ProjectScanUrlIn,
    _detect_provider,
    _get_project,
    _parse_repo_url,
    _project_view,
    _scan_view,
    _upsert_scanned_project_and_memories,
)
from app.db import get_session
from app.domains.project.context import project_kind, project_profile
from app.domains.project.ephemeral_scanner import (
    MAX_UPLOAD_BYTES,
    enrich_dossier_with_llm,
    extract_text_from_upload_bytes,
    scan_ephemeral_upload_bytes,
    scan_external_project_url,
)
from app.domains.project.source_ingest import (
    enrich_multi_projects_with_llm,
    extract_projects_from_text,
)
from app.domains.project.static_analyzer import coverage_for_scan
from app.models.project import Project, ProjectFinding, ProjectScan
from app.models.project_resume import ProjectResumeDraft
from app.models.workspace import Workspace
from app.platform.i18n.core import message as localized_message

router = APIRouter()


@router.get("/projects")
async def list_projects(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    projects = (
        await session.execute(
            select(Project).where(Project.workspace_id == ws.id, Project.archived_at.is_(None)).order_by(Project.id)
        )
    ).scalars().all()
    draft_rows = await session.execute(
        select(ProjectResumeDraft.project_id, ProjectResumeDraft.updated_at).where(
            ProjectResumeDraft.workspace_id == ws.id,
        )
    )
    draft_dates = {project_id: updated_at for project_id, updated_at in draft_rows}
    items = []
    for p in projects:
        view = _project_view(p)
        draft_date = draft_dates.get(p.id)
        view["resume_draft_updated_at"] = draft_date.isoformat() if draft_date else None
        from app.api.v1.project_autopilot import autopilot_view

        view["autopilot"] = await autopilot_view(session, p)
        items.append(view)
    return {"items": items}


@router.post("/projects")
async def create_project(
    body: ProjectIn,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if body.kind == "manual":
        if not body.name.strip():
            raise HTTPException(422, localized_message("errors.enter_a_name_for_the_manual_project"))
        if body.repo_url or body.owner or body.repo:
            raise HTTPException(
                status_code=422,
                detail=localized_message("errors.for_repository_scanning_choose_a_repository_project_instead_of"),
            )
        owner, repo, provider = "", "", "manual"
    else:
        require_pack_capability(ws, "repo_scan")
        provider, owner, repo = _parse_repo_url(body)
        duplicate = await session.scalar(
            select(Project.id)
            .where(
                Project.workspace_id == ws.id,
                Project.owner == owner,
                Project.repo == repo,
                Project.archived_at.is_(None),
                func.coalesce(Project.meta["kind"].as_string(), "github") == provider,
                (Project.branch == body.branch.strip()) if body.branch else True,
            )
            .limit(1)
        )
        if duplicate is not None:
            raise HTTPException(409, detail=f"仓库 {owner}/{repo} 已导入(project {duplicate})")
        imported = await _import_repository_url(
            session,
            ws,
            body.repo_url or f"{_PROVIDERS[provider]['home']}/{owner}/{repo}",
            name=body.name or repo,
            creation=body,
        )
        return {**imported["project"], "run_id": None, "run_status": None}
    p = Project(
        workspace_id=ws.id,
        name=body.name.strip() or repo,
        repo_url="" if provider == "manual" else (body.repo_url or f"{_PROVIDERS[provider]['home']}/{owner}/{repo}"),
        owner=owner,
        repo=repo,
        branch="" if provider == "manual" else (body.branch or "").strip(),
        status="NEVER",
        meta={
            "description": body.description,
            "kind": provider,
            "profile": {key: value.strip() for key, value in body.profile.model_dump().items()},
            "profile_version": 1,
        },
    )
    session.add(p)
    await session.flush()
    run = None
    await session.commit()
    from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync

    schedule_workspace_asset_sync(ws.id)
    return {**_project_view(p), "run_id": run.id if run else None, "run_status": run.status if run else None}


@router.get("/projects/{project_id}")
async def get_project(
    project_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    p = await _get_project(session, ws, project_id)
    return _project_view(p)


@router.patch("/projects/{project_id}/profile")
async def update_project_profile(
    project_id: int,
    body: ProjectProfileIn,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    p = (
        await session.execute(
            select(Project)
            .where(
                Project.id == project_id,
                Project.workspace_id == ws.id,
                Project.archived_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if p is None:
        raise HTTPException(status_code=404, detail="项目不存在或已归档。")
    changes = {key: value.strip() for key, value in body.profile.model_dump(exclude_unset=True).items()}
    meta = p.meta or {}
    p.meta = {
        **meta,
        "profile": {**project_profile(p), **changes},
        "profile_version": int(meta.get("profile_version") or 0) + 1,
        "profile_updated_at": datetime.now(timezone.utc).isoformat(),
    }
    await session.flush()
    result = _project_view(p)
    await session.commit()
    from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync

    schedule_workspace_asset_sync(ws.id)
    return result


@router.delete("/projects/{project_id}")
async def delete_project(
    project_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.domains.project.import_persistence import archive_project

    if not await archive_project(session, ws.id, project_id):
        raise HTTPException(status_code=404, detail="项目不存在或已归档。")
    await session.commit()
    from app.ai.rag.asset_mirrors import mark_workspace_asset_sync_dirty

    mark_workspace_asset_sync_dirty(ws.id)
    return {"deleted": True, "id": project_id}


@router.get("/projects/{project_id}/scans")
async def list_scans(
    project_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    p = await _get_project(session, ws, project_id)
    scans = (
        await session.execute(
            select(ProjectScan).where(ProjectScan.project_id == p.id).order_by(ProjectScan.id.desc())
        )
    ).scalars().all()
    return {"items": [_scan_view(s) for s in scans]}


@router.get("/projects/{project_id}/findings")
async def list_findings(
    project_id: int,
    scan_id: int | None = None,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    p = await _get_project(session, ws, project_id)
    if scan_id is not None:
        sid = scan_id
    else:
        s = (
            await session.execute(
                select(ProjectScan)
                .where(ProjectScan.project_id == p.id, ProjectScan.status == "SUCCESS")
                .order_by(ProjectScan.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if not s:
            return {"items": [], "coverage": None, "stats": {}}
        sid = s.id
    scan = (
        await session.execute(
            select(ProjectScan).where(
                ProjectScan.id == sid,
                ProjectScan.project_id == p.id,
                ProjectScan.workspace_id == ws.id,
            )
        )
    ).scalar_one_or_none()
    if scan is None:
        raise HTTPException(status_code=404, detail="project scan not found")
    items = (
        await session.execute(
            select(ProjectFinding)
            .where(
                ProjectFinding.scan_id == sid,
                ProjectFinding.project_id == p.id,
                ProjectFinding.workspace_id == ws.id,
            )
            .order_by(ProjectFinding.id)
        )
    ).scalars().all()
    return {
        "items": [
            {
                "id": f.id,
                "domain": f.domain,
                "level": f.level,
                "title": f.title,
                "detail": f.detail,
                "file_path": f.file_path,
                "evidence_ref": f.evidence_ref,
            }
            for f in items
        ],
        "coverage": coverage_for_scan(scan.stats),
        "stats": (scan.stats or {}).get("stats", {}) if scan else {},
    }


# Flatten sub-router APIRoutes directly so `projects.router.routes` exposes concrete `.path` entries
# on FastAPI 0.13x+ (where `include_router` wraps sub-routers in `_IncludedRouter`).
router.routes.extend(_ingest_router.routes)

__all__ = [
    "MAX_UPLOAD_BYTES",
    "ProjectImportTextIn",
    "ProjectIn",
    "ProjectProfile",
    "ProjectProfileIn",
    "ProjectResyncIn",
    "ProjectScanUrlIn",
    "_PROVIDERS",
    "_detect_provider",
    "_get_project",
    "_import_repository_url",
    "_parse_repo_url",
    "_project_view",
    "_scan_view",
    "_upsert_scanned_project_and_memories",
    "coverage_for_scan",
    "create_project",
    "delete_project",
    "enrich_dossier_with_llm",
    "enrich_multi_projects_with_llm",
    "extract_projects_from_text",
    "extract_text_from_upload_bytes",
    "get_project",
    "import_project_text",
    "list_findings",
    "list_projects",
    "list_scans",
    "project_kind",
    "project_profile",
    "resync_project",
    "router",
    "scan_ephemeral_upload",
    "scan_ephemeral_upload_bytes",
    "scan_external_project_url",
    "scan_project_url",
    "update_project_profile",
]
