"""HTTP API for device pairing, 9-kind DeviceTask mailbox, Plan C BYOK handoff & authored profile sync."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.api.deps import get_workspace, require_auth
from app.api.v1.devices_shared import (
    ApprovalDecisionBody,
    AuthoredPutBody,
    ByokConsentBody,
    CloudSourcePolicyPatchBody,
    CompletePairBody,
    CreateTaskBody,
    DeviceHeartbeatBody,
    DispatchEdgeRpcBody,
    PatchDevicePluginBody,
    StartPairBody,
    TaskCompleteBody,
    TaskFailBody,
    TaskProgressBody,
    TaskRejectBody,
    _authored_read_ws,
    _authored_write_ws,
    _ensure_not_demo,
    _extract_bearer,
    _require_device,
    _require_device_byok,
    _require_device_pull,
    _require_device_report,
    _resolve_authored_workspace,
    _resolve_server_origin,
)
from app.api.v1.devices_tasks import (
    cancel_device_task_endpoint,
    complete_device_task_endpoint,
    create_device_task_endpoint,
    device_heartbeat_endpoint,
    fail_device_task_endpoint,
    get_authored_doc_endpoint,
    get_device_byok_endpoint,
    get_device_task_endpoint,
    list_authored_docs_endpoint,
    list_device_tasks_endpoint,
    poll_next_device_task_endpoint,
    progress_device_task_endpoint,
    put_authored_doc_endpoint,
    reject_device_task_endpoint,
)
from app.api.v1.devices_tasks import router as _tasks_router
from app.api.v1.devices_ws import (
    device_outbound_ws_endpoint,
    dispatch_edge_rpc_endpoint,
    get_device_source_policy_endpoint,
    patch_device_source_policy_endpoint,
)
from app.api.v1.devices_ws import router as _ws_router
from app.db import get_session
from app.domains.devices.byok_handoff import export_device_byok_bundle
from app.domains.devices.service import (
    authenticate_device_token,
    complete_pairing,
    is_device_token,
    list_devices,
    revoke_device,
    set_device_byok_consent,
    start_pairing,
    utcnow,
)
from app.domains.devices.ws_hub import ensure_no_plugin_code_keys, get_edge_ws_hub
from app.models import Workspace
from app.models.device import Device
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.runtime.product_boundary import frozen
from app.platform.workspace.authored_store import get_authored_store

router = APIRouter(tags=["devices"])
logger = logging.getLogger(__name__)


@router.post("/devices/pair/start")
async def pair_start_endpoint(
    request: Request,
    body: StartPairBody | None = None,
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _ensure_not_demo(ws)
    req = body or StartPairBody()
    out = await start_pairing(
        session,
        workspace_id=ws.id,
        account_id=principal.account_id,
        byok_sync_consented=req.byok_sync_consented,
        server_origin=_resolve_server_origin(request),
    )
    await session.commit()
    return out


@router.post("/devices/pair/complete")
async def pair_complete_endpoint(
    request: Request,
    body: CompletePairBody,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if body.client_type == "extension":
        frozen("mv3_installation")
    client_key = request.client.host if request.client and request.client.host else "default"
    try:
        out = await complete_pairing(
            session,
            code=body.code,
            device_name=body.device_name,
            capabilities=body.capabilities,
            repos=body.repos,
            client_key=client_key,
            client_type=body.client_type,
        )
        await session.commit()
        return out
    except HTTPException:
        await session.commit()
        raise


@router.get("/devices")
async def list_devices_endpoint(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    from app.domains.devices.service import expire_stale_tasks

    await expire_stale_tasks(session, workspace_id=ws.id)
    data = await list_devices(session, workspace_id=ws.id)
    await session.commit()
    return data


@router.post("/devices/{device_id}/revoke")
async def revoke_device_endpoint(
    device_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _ensure_not_demo(ws)
    res = await revoke_device(session, workspace_id=ws.id, device_id=device_id)
    await session.commit()
    return res


@router.patch("/devices/{device_id}/byok-consent")
async def byok_consent_endpoint(
    device_id: int,
    body: ByokConsentBody,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _ensure_not_demo(ws)
    res = await set_device_byok_consent(session, workspace_id=ws.id, device_id=device_id, consented=body.consented)
    await session.commit()
    return res


@router.get("/devices/approvals/pending")
async def list_pending_approvals_endpoint(
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    items = get_edge_ws_hub().list_pending_approvals(ws.id)
    return {"items": items, "total_count": len(items)}


@router.post("/devices/approvals/{approval_id}/decide")
async def decide_approval_endpoint(
    approval_id: str,
    body: ApprovalDecisionBody,
    ws: Workspace = Depends(get_workspace),
    _principal: AuthenticatedPrincipal = Depends(require_auth),
) -> dict[str, Any]:
    _ensure_not_demo(ws)
    return await get_edge_ws_hub().decide_approval(
        workspace_id=ws.id,
        approval_id=approval_id,
        decision=body.decision,
    )


@router.get("/devices/{device_id}/plugins")
async def list_device_plugins_endpoint(
    device_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    row = await session.scalar(select(Device).where(Device.id == device_id, Device.workspace_id == ws.id))
    await session.commit()
    if row is None:
        raise HTTPException(status_code=404, detail="device not found")
    hub = get_edge_ws_hub()
    items = hub.list_device_plugins(device_id=device_id)
    return {
        "device_id": device_id,
        "online": hub.is_connected(device_id) and row.revoked_at is None,
        "items": items,
        "total_count": len(items),
    }


@router.patch("/devices/{device_id}/plugins/{plugin_id}")
async def patch_device_plugin_endpoint(
    device_id: int,
    plugin_id: str,
    request: Request,
    ws: Workspace = Depends(get_workspace),
    _principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _ensure_not_demo(ws)
    try:
        raw_json = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid JSON payload") from exc
    if not isinstance(raw_json, dict):
        raise HTTPException(status_code=422, detail="Expected JSON object payload")
    ensure_no_plugin_code_keys(raw_json)
    try:
        body = PatchDevicePluginBody.model_validate(raw_json)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc

    row = await session.scalar(
        select(Device).where(Device.id == device_id, Device.workspace_id == ws.id, Device.revoked_at.is_(None))
    )
    await session.commit()
    if row is None:
        raise HTTPException(status_code=404, detail="active device not found")

    return await get_edge_ws_hub().update_device_plugin_policy(
        device_id=device_id,
        plugin_id=plugin_id,
        enabled=body.enabled,
        workspace_scope=body.workspace_scope,
        approval_tier=body.approval_tier,
    )


router.include_router(_ws_router)
router.include_router(_tasks_router)

__all__ = [
    "router",
    "logger",
    "asyncio",
    "db",
    "authenticate_device_token",
    "export_device_byok_bundle",
    "is_device_token",
    "utcnow",
    "get_edge_ws_hub",
    "ensure_no_plugin_code_keys",
    "get_authored_store",
    "_ensure_not_demo",
    "_extract_bearer",
    "_require_device",
    "_require_device_pull",
    "_require_device_report",
    "_require_device_byok",
    "_resolve_authored_workspace",
    "_authored_read_ws",
    "_authored_write_ws",
    "_resolve_server_origin",
    "StartPairBody",
    "CompletePairBody",
    "ByokConsentBody",
    "CreateTaskBody",
    "TaskProgressBody",
    "TaskCompleteBody",
    "TaskFailBody",
    "TaskRejectBody",
    "DeviceHeartbeatBody",
    "AuthoredPutBody",
    "ApprovalDecisionBody",
    "PatchDevicePluginBody",
    "DispatchEdgeRpcBody",
    "CloudSourcePolicyPatchBody",
    "pair_start_endpoint",
    "pair_complete_endpoint",
    "list_devices_endpoint",
    "revoke_device_endpoint",
    "byok_consent_endpoint",
    "list_pending_approvals_endpoint",
    "decide_approval_endpoint",
    "list_device_plugins_endpoint",
    "patch_device_plugin_endpoint",
    "get_device_source_policy_endpoint",
    "patch_device_source_policy_endpoint",
    "dispatch_edge_rpc_endpoint",
    "device_outbound_ws_endpoint",
    "list_device_tasks_endpoint",
    "create_device_task_endpoint",
    "poll_next_device_task_endpoint",
    "get_device_task_endpoint",
    "cancel_device_task_endpoint",
    "progress_device_task_endpoint",
    "complete_device_task_endpoint",
    "fail_device_task_endpoint",
    "reject_device_task_endpoint",
    "device_heartbeat_endpoint",
    "get_device_byok_endpoint",
    "list_authored_docs_endpoint",
    "get_authored_doc_endpoint",
    "put_authored_doc_endpoint",
]
