"""Project ingestion sub-router: ephemeral upload scan, text import, URL scan, and resync."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace
from app.api.v1.projects_schemas import (
    ProjectImportTextIn,
    ProjectIn,
    ProjectResyncIn,
    ProjectScanUrlIn,
    _get_project,
    _parent_attr,
    _project_view,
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
from app.models.workspace import Workspace

router = APIRouter()


@router.post("/projects/scan-ephemeral-upload")
async def scan_ephemeral_upload(
    file: UploadFile = File(...),
    role_hint: str | None = Form(default=None),
    project_id: int | None = Form(default=None),
    source_platform: str | None = Form(default=None),
    split_multiple: bool = Form(default=True),
    allow_external_model: bool = Form(default=False),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    # Server parsing and external-model processing are separate per-request grants.
    raw_name = (file.filename or "").strip().lower()
    if raw_name.endswith((".zip", ".tar", ".gz", ".tgz", ".7z", ".rar")):
        require_pack_capability(ws, "repo_scan")
    external_allowed = allow_external_model is True
    max_upload_bytes = _parent_attr("MAX_UPLOAD_BYTES", MAX_UPLOAD_BYTES)
    extract_text_fn = _parent_attr("extract_text_from_upload_bytes", extract_text_from_upload_bytes)
    scan_upload_fn = _parent_attr("scan_ephemeral_upload_bytes", scan_ephemeral_upload_bytes)
    extract_projects_fn = _parent_attr("extract_projects_from_text", extract_projects_from_text)
    enrich_multi_fn = _parent_attr("enrich_multi_projects_with_llm", enrich_multi_projects_with_llm)
    enrich_single_fn = _parent_attr("enrich_dossier_with_llm", enrich_dossier_with_llm)
    upsert_fn = _parent_attr("_upsert_scanned_project_and_memories", _upsert_scanned_project_and_memories)
    project_view_fn = _parent_attr("_project_view", _project_view)

    raw_buf: bytearray | None = None
    excerpt_for_llm = ""
    raw_extracted_text = ""
    file_kind = "text"
    try:
        raw_buf = bytearray()
        chunk_size = 64 * 1024
        while True:
            remaining = max_upload_bytes - len(raw_buf)
            chunk = await file.read(min(chunk_size, remaining + 1))
            if not chunk:
                break
            if len(raw_buf) + len(chunk) > max_upload_bytes:
                raise HTTPException(
                    status_code=413,
                    detail={
                        "code": "PAYLOAD_TOO_LARGE",
                        "message": f"上传文件体积超过上限（最大 {max(1, max_upload_bytes // (1024 * 1024))} MB）。",
                    },
                )
            raw_buf.extend(chunk)
        if not raw_name.endswith((".pptx", ".docx", ".xlsx")) and bytes(raw_buf[:4]) in (
            b"PK\x03\x04",
            b"PK\x05\x06",
            b"PK\x07\x08",
        ):
            require_pack_capability(ws, "repo_scan")
        raw_extracted_text, _tree, file_kind = extract_text_fn(
            file.filename or "upload.txt",
            bytes(raw_buf),
        )
        if file_kind == "zip":
            require_pack_capability(ws, "repo_scan")
        dossier = scan_upload_fn(
            file.filename or "upload.txt",
            bytes(raw_buf),
            role_hint=role_hint or ws.target_role,
            workspace_id=ws.id,
        )
        excerpt_for_llm = "\n".join(
            [
                str(dossier.get("summary") or ""),
                *(str(h) for h in (dossier.get("key_highlights") or [])),
                *(str(p) for p in (dossier.get("file_tree_sample") or [])[:30]),
            ]
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        if raw_buf is not None:
            if len(raw_buf):
                raw_buf[:] = b"\x00" * len(raw_buf)
            raw_buf.clear()
        await file.close()

    eff_role = role_hint or ws.target_role
    multi_dossiers: list[dict] = []
    if project_id is None and split_multiple and file_kind != "zip" and len(raw_extracted_text.strip()) >= 80:
        try:
            candidate_dossiers = extract_projects_fn(
                raw_extracted_text,
                source_platform=(source_platform or "resume"),
                role_hint=eff_role,
                split_multiple=True,
            )
            if len(candidate_dossiers) >= 2 or (external_allowed and source_platform == "resume"):
                multi_dossiers = (
                    await enrich_multi_fn(
                        raw_extracted_text,
                        candidate_dossiers,
                        workspace_id=ws.id,
                        source_platform=(source_platform or "resume"),
                        role_hint=eff_role,
                        split_multiple=True,
                    )
                    if external_allowed
                    else candidate_dossiers
                )
        except ValueError:
            multi_dossiers = []

    if multi_dossiers:
        imported_projects: list[dict] = []
        all_memories: list[dict] = []
        for item_dossier in multi_dossiers:
            item_dossier["source_kind"] = "ephemeral_upload"
            item_dossier["source_filename"] = dossier.get("source_filename")
            item_dossier["file_kind"] = file_kind
            proj, mems = await upsert_fn(
                session,
                ws,
                item_dossier,
                kind=(source_platform or "ephemeral_upload"),
            )
            imported_projects.append(project_view_fn(proj))
            all_memories.extend(mems)
        return {
            "imported": True,
            "project": imported_projects[0],
            "projects": imported_projects,
            "dossier": multi_dossiers[0],
            "dossiers": multi_dossiers,
            "memories_updated": all_memories,
            "raw_file_persisted": False,
            "external_model_allowed": external_allowed,
        }

    if external_allowed:
        dossier = await enrich_single_fn(
            dossier, excerpt_for_llm, workspace_id=ws.id, role_hint=eff_role
        )
    if source_platform:
        dossier["provider"] = source_platform
    project, memories_updated = await upsert_fn(
        session, ws, dossier, project_id=project_id, kind=(source_platform or "ephemeral_upload"),
    )
    pv = project_view_fn(project)
    return {
        "imported": True,
        "project": pv,
        "projects": [pv],
        "dossier": dossier,
        "dossiers": [dossier],
        "memories_updated": memories_updated,
        "raw_file_persisted": False,
        "external_model_allowed": external_allowed,
    }


@router.post("/projects/import-text")
async def import_project_text(
    body: ProjectImportTextIn,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    extract_projects_fn = _parent_attr("extract_projects_from_text", extract_projects_from_text)
    enrich_multi_fn = _parent_attr("enrich_multi_projects_with_llm", enrich_multi_projects_with_llm)
    upsert_fn = _parent_attr("_upsert_scanned_project_and_memories", _upsert_scanned_project_and_memories)
    project_view_fn = _parent_attr("_project_view", _project_view)

    eff_role = body.role_hint or ws.target_role
    try:
        base_dossiers = extract_projects_fn(
            body.text,
            source_platform=body.source_platform,
            role_hint=eff_role,
            name_override=body.name,
            source_url=(body.source_url or "").strip() or None,
            split_multiple=body.split_multiple,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    dossiers = (
        await enrich_multi_fn(
            body.text,
            base_dossiers,
            workspace_id=ws.id,
            source_platform=body.source_platform,
            role_hint=eff_role,
            source_url=(body.source_url or "").strip() or None,
            split_multiple=body.split_multiple and not (body.name or "").strip(),
        )
        if body.allow_external_model
        else base_dossiers
    )
    if not dossiers:
        raise HTTPException(status_code=422, detail="No project material was parsed; nothing was saved.")
    imported_projects: list[dict] = []
    all_memories: list[dict] = []
    for item_dossier in dossiers:
        prov = str(item_dossier.get("provider") or body.source_platform or "pasted_text")
        proj, mems = await upsert_fn(
            session,
            ws,
            item_dossier,
            repo_url=(body.source_url or "").strip() if len(dossiers) == 1 else "",
            kind=prov,
            name_override=body.name if len(dossiers) == 1 else None,
        )
        imported_projects.append(project_view_fn(proj))
        all_memories.extend(mems)
    return {
        "imported": True,
        "source_platform": body.source_platform,
        "external_model_allowed": body.allow_external_model,
        "project": imported_projects[0],
        "projects": imported_projects,
        "dossier": dossiers[0],
        "dossiers": dossiers,
        "memories_updated": all_memories,
    }


async def _import_repository_url(
    session,
    ws,
    url,
    *,
    name=None,
    role_hint=None,
    project_id=None,
    creation: ProjectIn | None = None,
):
    from types import SimpleNamespace

    from app.domains.project.plugin import import_url_op

    require_pack_capability(ws, "repo_scan")
    get_project_fn = _parent_attr("_get_project", _get_project)
    project_profile_fn = _parent_attr("project_profile", project_profile)
    project_view_fn = _parent_attr("_project_view", _project_view)

    result = await import_url_op(
        session,
        SimpleNamespace(workspace_id=ws.id, target_import_project_id=project_id),
        {"url": url, "name": name, "role_hint": role_hint},
        commit=False,
    )
    if not result.get("ok"):
        code = str(result.get("error_code") or "IMPORT_FAILED")
        raise HTTPException(status_code=403 if code == "DEVICE_REQUIRED" else 409, detail={**result, "code": code})
    project = await get_project_fn(session, ws, int(result["project_id"]))
    if creation is not None:
        profile = {**project_profile_fn(project), **creation.profile.model_dump(exclude_unset=True)}
        project.meta = {**(project.meta or {}), "profile": profile}
        if creation.description is not None:
            project.meta = {**project.meta, "description": creation.description}
    view = project_view_fn(project)
    await session.commit()
    return {
        "imported": True,
        "project": view,
        "projects": [view],
        "dossier": result,
        "memories_updated": [],
        "deep_scan_run_id": None,
        "autopilot": None,
        "fetch_status": "live_edge",
    }


@router.post("/projects/scan-url")
async def scan_project_url(
    body: ProjectScanUrlIn,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.domains.project.source_ingest import classify_project_source_url

    import_repo_fn = _parent_attr("_import_repository_url", _import_repository_url)
    scan_url_fn = _parent_attr("scan_external_project_url", scan_external_project_url)
    enrich_single_fn = _parent_attr("enrich_dossier_with_llm", enrich_dossier_with_llm)
    upsert_fn = _parent_attr("_upsert_scanned_project_and_memories", _upsert_scanned_project_and_memories)
    project_view_fn = _parent_attr("_project_view", _project_view)

    try:
        parsed = classify_project_source_url(body.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if str(parsed.get("category") or "").startswith("code"):
        return await import_repo_fn(session, ws, body.url, name=body.name, role_hint=body.role_hint)
    try:
        dossier = await scan_url_fn(
            body.url,
            role_hint=body.role_hint or ws.target_role,
            workspace_id=ws.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    provider = str(dossier.get("provider") or "portfolio")
    fetch_status = str(dossier.get("fetch_status") or ("live" if dossier.get("fetch_mode") == "live" else "fetch_failed"))

    # Never pollute the workspace with fake empty records when LinkedIn / CN job sites hit auth-wall or anti-bot WAF.
    if fetch_status != "live":
        return {
            "imported": False,
            "project": None,
            "projects": [],
            "dossier": dossier,
            "memories_updated": [],
            "deep_scan_run_id": None,
            "autopilot": None,
            "fetch_status": fetch_status,
            "fetch_warning": str(dossier.get("fetch_warning") or ""),
            "platform_guidance": str(dossier.get("platform_guidance") or ""),
            "fallback_actions": list(dossier.get("fallback_actions") or ["paste_text", "upload_resume"]),
        }

    if fetch_status == "live":
        excerpt = str(dossier.get("raw_excerpt") or "").strip() or "\n".join(
            [str(dossier.get("summary") or ""), *(str(h) for h in (dossier.get("key_highlights") or []))]
        )
        dossier = await enrich_single_fn(
            dossier,
            excerpt,
            workspace_id=ws.id,
            role_hint=body.role_hint or ws.target_role,
        )

    project, memories_updated = await upsert_fn(
        session,
        ws,
        dossier,
        repo_url=dossier.get("repo_url") or body.url.strip(),
        owner=dossier.get("owner") or "",
        repo=dossier.get("repo") or "",
        kind=provider,
        name_override=body.name,
    )
    from app.api.v1.project_autopilot import autopilot_view

    autopilot = await autopilot_view(session, project)
    proj_view = {**project_view_fn(project), "autopilot": autopilot}
    return {
        "imported": True,
        "project": proj_view,
        "projects": [proj_view],
        "dossier": dossier,
        "memories_updated": memories_updated,
        "deep_scan_run_id": None,
        "autopilot": autopilot,
        "fetch_status": fetch_status,
        "fetch_warning": str(dossier.get("fetch_warning") or ""),
        "platform_guidance": str(dossier.get("platform_guidance") or ""),
        "fallback_actions": list(dossier.get("fallback_actions") or []),
    }


@router.post("/projects/{project_id}/resync")
async def resync_project(
    project_id: int,
    body: ProjectResyncIn | None = Body(default=None),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    get_project_fn = _parent_attr("_get_project", _get_project)
    import_repo_fn = _parent_attr("_import_repository_url", _import_repository_url)
    scan_url_fn = _parent_attr("scan_external_project_url", scan_external_project_url)
    enrich_single_fn = _parent_attr("enrich_dossier_with_llm", enrich_dossier_with_llm)
    upsert_fn = _parent_attr("_upsert_scanned_project_and_memories", _upsert_scanned_project_and_memories)
    project_kind_fn = _parent_attr("project_kind", project_kind)
    project_view_fn = _parent_attr("_project_view", _project_view)

    p = await get_project_fn(session, ws, project_id)
    source_url = (p.repo_url or (p.meta or {}).get("source_url") or "").strip()
    if not source_url:
        raise HTTPException(status_code=422, detail="该项目未绑定在线链接，无法执行同步")
    from app.domains.project.source_ingest import classify_project_source_url

    if str(classify_project_source_url(source_url).get("category") or "").startswith("code"):
        return await import_repo_fn(session, ws, source_url, name=p.name, role_hint=ws.target_role, project_id=p.id)
    try:
        dossier = await scan_url_fn(
            source_url,
            role_hint=ws.target_role,
            workspace_id=ws.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    fetch_status = str(dossier.get("fetch_status") or ("live" if dossier.get("fetch_mode") == "live" else "fetch_failed"))
    if fetch_status == "live":
        excerpt = str(dossier.get("raw_excerpt") or "").strip() or "\n".join(
            [str(dossier.get("summary") or ""), *(str(h) for h in (dossier.get("key_highlights") or []))]
        )
        dossier = await enrich_single_fn(
            dossier,
            excerpt,
            workspace_id=ws.id,
            role_hint=ws.target_role,
        )

    if fetch_status != "live":
        raise HTTPException(
            status_code=422,
            detail={"code": "FETCH_FAILED", "message": str(dossier.get("fetch_warning") or "同步失败，保留已有项目和记忆")},
        )

    project, memories_updated = await upsert_fn(
        session,
        ws,
        dossier,
        project_id=p.id,
        repo_url=dossier.get("repo_url") or source_url,
        owner=dossier.get("owner") or p.owner,
        repo=dossier.get("repo") or p.repo,
        kind=dossier.get("provider") or project_kind_fn(p),
        name_override=p.name,
    )
    from app.api.v1.project_autopilot import autopilot_view

    autopilot = await autopilot_view(session, project)
    proj_view = {**project_view_fn(project), "autopilot": autopilot}
    return {
        "project": proj_view,
        "dossier": dossier,
        "memories_updated": memories_updated,
        "deep_scan_run_id": None,
        "autopilot": autopilot,
        "fetch_status": fetch_status,
        "fetch_warning": str(dossier.get("fetch_warning") or ""),
        "platform_guidance": str(dossier.get("platform_guidance") or ""),
        "fallback_actions": list(dossier.get("fallback_actions") or []),
    }


__all__ = [
    "_import_repository_url",
    "import_project_text",
    "resync_project",
    "router",
    "scan_ephemeral_upload",
    "scan_project_url",
]
