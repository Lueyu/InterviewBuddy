"""Device task mailbox, heartbeat, BYOK deprecation, and authored docs sync sub-router."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace, require_auth
from app.api.v1.devices_shared import (
    AuthoredPutBody,
    CreateTaskBody,
    DeviceHeartbeatBody,
    TaskCompleteBody,
    TaskFailBody,
    TaskProgressBody,
    TaskRejectBody,
    _authored_read_ws,
    _authored_write_ws,
    _ensure_not_demo,
    _parent_attr,
    _require_device_byok,
    _require_device_pull,
    _require_device_report,
)
from app.db import get_session
from app.domains.devices.service import (
    cancel_device_task,
    claim_next_task,
    complete_task,
    enqueue_device_task,
    fail_task,
    get_device_task,
    list_device_tasks,
    progress_task,
    reject_task,
    update_device_heartbeat,
)
from app.models import Workspace
from app.models.device import Device
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.workspace.authored_store import (
    AuthoredSecretRejectedError,
    ensure_no_authored_secrets,
    get_authored_store,
    validate_authored_path,
)

router = APIRouter()

_REPO_SCAN_TASK_KINDS = frozenset({
    "project.scan",
    "project.refresh_card",
    "project.deep_dive",
    "project.git_digest",
    "source.import_url",
})
_SANDBOX_TASK_KINDS = frozenset({
    "sandbox.verify_code",
    "sandbox.run_repo_tests",
})
_CODE_KNOWLEDGE_OPS = frozenset({
    "list_tree",
    "read_skeletons",
    "read_slices",
    "search_text",
})


@router.get("/devices/tasks")
async def list_device_tasks_endpoint(
    status: str | None = None,
    device_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    items = await list_device_tasks(session, workspace_id=ws.id, status=status, device_id=device_id, limit=limit)
    await session.commit()
    return {"items": items}


@router.post("/devices/tasks")
async def create_device_task_endpoint(
    body: CreateTaskBody,
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _ensure_not_demo(ws)
    if body.kind in _SANDBOX_TASK_KINDS:
        require_pack_capability(ws, "sandbox")
    elif body.kind in _REPO_SCAN_TASK_KINDS or (
        body.kind == "knowledge.search"
        and isinstance(body.params, dict)
        and str(body.params.get("op") or "") in _CODE_KNOWLEDGE_OPS
    ):
        require_pack_capability(ws, "repo_scan")
    try:
        row = await enqueue_device_task(
            session,
            workspace_id=ws.id,
            account_id=principal.account_id,
            kind=body.kind,
            params=body.params,
            device_id=body.device_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await session.commit()
    await session.refresh(row)
    return {
        "id": row.id,
        "workspace_id": row.workspace_id,
        "device_id": row.device_id,
        "kind": row.kind,
        "params": row.params_json,
        "status": row.status,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/devices/tasks/next")
async def poll_next_device_task_endpoint(
    wait: int = Query(default=0, ge=0, le=0),
    device: Device = Depends(_require_device_pull),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    task = await claim_next_task(session, device)
    await session.commit()
    return {"task": task}


@router.get("/devices/tasks/{task_id}")
async def get_device_task_endpoint(
    task_id: str,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    item = await get_device_task(session, workspace_id=ws.id, task_id=task_id)
    await session.commit()
    if item is None:
        raise HTTPException(status_code=404, detail="device task not found")
    return item


@router.post("/devices/tasks/{task_id}/cancel")
async def cancel_device_task_endpoint(
    task_id: str,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _ensure_not_demo(ws)
    item = await cancel_device_task(session, workspace_id=ws.id, task_id=task_id)
    await session.commit()
    return item


@router.post("/devices/tasks/{task_id}/progress")
async def progress_device_task_endpoint(
    task_id: str,
    body: TaskProgressBody,
    device: Device = Depends(_require_device_report),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    res = await progress_task(
        session,
        device=device,
        task_id=task_id,
        lease_token=body.lease_token,
        fencing_token=body.fencing_token,
        status=body.status,
        progress=body.progress,
    )
    await session.commit()
    return res


@router.post("/devices/tasks/{task_id}/complete")
async def complete_device_task_endpoint(
    task_id: str,
    body: TaskCompleteBody,
    device: Device = Depends(_require_device_report),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        res = await complete_task(
            session,
            device=device,
            task_id=task_id,
            lease_token=body.lease_token,
            fencing_token=body.fencing_token,
            result=body.result,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await session.commit()
    return res


@router.post("/devices/tasks/{task_id}/fail")
async def fail_device_task_endpoint(
    task_id: str,
    body: TaskFailBody,
    device: Device = Depends(_require_device_report),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    res = await fail_task(
        session,
        device=device,
        task_id=task_id,
        lease_token=body.lease_token,
        fencing_token=body.fencing_token,
        error_message=body.error_message,
    )
    await session.commit()
    return res


@router.post("/devices/tasks/{task_id}/reject")
async def reject_device_task_endpoint(
    task_id: str,
    body: TaskRejectBody,
    device: Device = Depends(_require_device_report),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    res = await reject_task(
        session,
        device=device,
        task_id=task_id,
        lease_token=body.lease_token,
        fencing_token=body.fencing_token,
        reason=body.reason,
    )
    await session.commit()
    return res


@router.post("/devices/heartbeat")
async def device_heartbeat_endpoint(
    body: DeviceHeartbeatBody | None = None,
    device: Device = Depends(_require_device_pull),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    req = body or DeviceHeartbeatBody()
    res = await update_device_heartbeat(session, device, capabilities=req.capabilities, repos=req.repos)
    await session.commit()
    return res


@router.get("/devices/byok")
async def get_device_byok_endpoint(
    response: Response,
    device: Device = Depends(_require_device_byok),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {
        "sync_enabled": False,
        "providers": [],
        "deprecated": True,
        "message": "BYOK 密钥仅存于本机，不再从云端下发；请直接在本机终端运行 `interviewbuddy model setup`。",
    }


@router.get("/authored")
async def list_authored_docs_endpoint(
    prefix: str = "",
    ws: Workspace = Depends(_authored_read_ws),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    store = _parent_attr("get_authored_store", get_authored_store)(session)
    try:
        paths = await store.list_paths(ws.id, prefix=prefix)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    items: list[dict[str, Any]] = []
    for p in paths:
        doc = await store.get(ws.id, p)
        if doc is not None:
            items.append(
                {
                    "path": doc.path,
                    "version": doc.version,
                    "content_sha256": doc.content_sha256,
                    "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
                }
            )
    return {"items": items}


@router.get("/authored/{doc_path:path}")
async def get_authored_doc_endpoint(
    doc_path: str,
    ws: Workspace = Depends(_authored_read_ws),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    store = _parent_attr("get_authored_store", get_authored_store)(session)
    try:
        norm = validate_authored_path(doc_path)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    doc = await store.get(ws.id, norm)
    if doc is None:
        raise HTTPException(status_code=404, detail="authored document not found")
    return {
        "path": doc.path,
        "content": doc.content,
        "version": doc.version,
        "content_sha256": doc.content_sha256,
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
    }


@router.put("/authored/{doc_path:path}")
async def put_authored_doc_endpoint(
    doc_path: str,
    body: AuthoredPutBody,
    ws: Workspace = Depends(_authored_write_ws),
    session: AsyncSession = Depends(get_session),
) -> Response:
    from fastapi.responses import JSONResponse as _JSONResponse

    from app.ai.harness.registry import ensure_plugins_bootstrapped
    from app.ai.harness.tools import AgentToolContext
    from app.ai.harness.tools.generic import ProposeResourceChangeArgs, propose_resource_change_tool
    from app.domains.authoring.validators import AuthoringValidationError, validate_profile_doc_payload

    store = _parent_attr("get_authored_store", get_authored_store)(session)
    try:
        norm = validate_authored_path(doc_path)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if norm.startswith(("skills/", "packs/")):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "WEB_HITL_APPROVAL_REQUIRED",
                "message": "skills/* 与 packs/* 需经由聊天工作区创作并由 Web 端审批批准。",
            },
        )
    try:
        ensure_no_authored_secrets(body.content)
        validate_profile_doc_payload(file_path=norm, content=body.content)
    except AuthoredSecretRejectedError as exc:
        raise HTTPException(status_code=422, detail={"code": "RAW_SECRET_REJECTED", "message": str(exc)}) from exc
    except AuthoringValidationError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.error_code, "message": str(exc)}) from exc

    before_doc = await store.get(ws.id, norm)
    actual_ver = before_doc.version if before_doc is not None else 0
    if body.base_version is not None and body.base_version != actual_ver:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "VERSION_CONFLICT",
                "message": f"Version conflict on {norm!r}: expected {body.base_version}, actual {actual_ver}",
                "path": norm,
                "expected_version": body.base_version,
                "actual_version": actual_ver,
            },
        )
    ensure_plugins_bootstrapped()
    op = "create" if before_doc is None else "update"
    ctx = AgentToolContext(workspace_id=ws.id, is_owner=False, is_demo=bool(ws.is_demo), channel="cli")
    prop = await propose_resource_change_tool(
        session,
        ctx,
        ProposeResourceChangeArgs(kind="profile_doc", op=op, params={"file_path": norm, "content": body.content}),
    )
    if not prop.get("ok"):
        code = str(prop.get("error_code") or "POLICY_DENIED")
        status_code = 403 if code in {"DEMO_READONLY", "POLICY_DENIED", "READONLY_SESSION"} else 422
        raise HTTPException(status_code=status_code, detail={"code": code, "message": str(prop.get("error") or code)})
    await session.commit()
    return _JSONResponse(
        status_code=202,
        content={
            "status": "pending_approval",
            "invocation_id": prop.get("invocation_id"),
            "path": norm,
            "base_version": actual_ver,
            "pending_version": actual_ver + 1,
            "message": "变更提案已进入 PolicyEngine 审批队列，请在 Web 端批准生效。",
        },
    )
