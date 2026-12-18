"""HTTP API for device pairing, 9-kind DeviceTask mailbox, Plan C BYOK handoff & authored profile sync."""
from __future__ import annotations

from app.platform.runtime.product_boundary import frozen

import asyncio
import json
import logging
import time
from contextlib import suppress
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.api.deps import get_workspace, require_auth
from app.config import get_settings
from app.db import get_session
from app.domains.devices.byok_handoff import export_device_byok_bundle
from app.domains.devices.service import (
    authenticate_device_token,
    cancel_device_task,
    claim_next_task,
    complete_pairing,
    complete_task,
    enqueue_device_task,
    fail_task,
    get_device_task,
    is_device_token,
    list_device_tasks,
    list_devices,
    progress_task,
    reject_task,
    revoke_device,
    set_device_byok_consent,
    start_pairing,
    update_device_heartbeat,
    utcnow,
)
from app.domains.devices.task_kinds import DeviceTaskKind
from app.domains.devices.ws_hub import (
    ApprovalDecision,
    ApprovalTier,
    RpcMethod,
    ensure_no_plugin_code_keys,
    get_edge_ws_hub,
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

router = APIRouter(tags=["devices"])
logger = logging.getLogger(__name__)


def _ensure_not_demo(ws: Workspace) -> None:
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"},
        )


def _extract_bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


async def _require_device(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
    *,
    required_scope: str | None = None,
) -> Device:
    token = _extract_bearer(authorization)
    return await authenticate_device_token(session, token, required_scope=required_scope)


async def _require_device_pull(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Device:
    return await _require_device(authorization, session, required_scope="tasks:pull")


async def _require_device_report(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Device:
    return await _require_device(authorization, session, required_scope="tasks:report")


async def _require_device_byok(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Device:
    return await _require_device(authorization, session, required_scope="byok:read")


async def _resolve_authored_workspace(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
    *,
    write: bool = False,
) -> Workspace:
    bearer = _extract_bearer(authorization)
    if is_device_token(bearer):
        scope_needed = "profile:write" if write else None
        dev = await authenticate_device_token(session, bearer, required_scope=scope_needed)
        if not write and not ({"profile:write", "tasks:pull"} & set(dev.scopes_json or ())):
            raise HTTPException(status_code=403, detail={"code": "DEVICE_SCOPE_REQUIRED"})
        ws = await session.get(Workspace, dev.workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        if write:
            _ensure_not_demo(ws)
        return ws
    principal = await require_auth(request=request, authorization=authorization, x_api_token=x_api_token)
    ws = await get_workspace(request=request, session=session, _auth=principal, x_workspace=x_workspace)
    if write:
        _ensure_not_demo(ws)
    return ws


async def _authored_read_ws(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Workspace:
    return await _resolve_authored_workspace(
        request, authorization=authorization, x_api_token=x_api_token, x_workspace=x_workspace, session=session, write=False
    )


async def _authored_write_ws(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Workspace:
    return await _resolve_authored_workspace(
        request, authorization=authorization, x_api_token=x_api_token, x_workspace=x_workspace, session=session, write=True
    )


class StartPairBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    byok_sync_consented: bool = False


class CompletePairBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=6, max_length=12)
    device_name: str = Field(default="Local Device", min_length=1, max_length=120)
    client_type: Literal["cli", "extension"] = "cli"
    capabilities: list[str] = Field(default_factory=list, max_length=32)
    repos: list[dict[str, Any]] = Field(default_factory=list, max_length=100)


class ByokConsentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consented: bool


class CreateTaskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: DeviceTaskKind
    params: dict[str, Any] = Field(default_factory=dict)
    device_id: int | None = Field(default=None, gt=0)


class TaskProgressBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=8, max_length=128)
    fencing_token: int = Field(ge=1)
    status: Literal["leased", "awaiting_local_approval", "awaiting_user_auth"] | None = None
    progress: dict[str, Any] | None = None


class TaskCompleteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=8, max_length=128)
    fencing_token: int = Field(ge=1)
    result: dict[str, Any] = Field(default_factory=dict)


class TaskFailBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=8, max_length=128)
    fencing_token: int = Field(ge=1)
    error_message: str = Field(default="Task failed", max_length=2000)


class TaskRejectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=8, max_length=128)
    fencing_token: int = Field(ge=1)
    reason: str = Field(default="Rejected by local device policy", max_length=2000)


class DeviceHeartbeatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capabilities: list[str] | None = Field(default=None, max_length=32)
    repos: list[dict[str, Any]] | None = Field(default=None, max_length=100)


class AuthoredPutBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(max_length=512_000)
    base_version: int | None = Field(default=None, ge=0)


class ApprovalDecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: ApprovalDecision


class PatchDevicePluginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    workspace_scope: str | None = Field(default=None, max_length=300)
    approval_tier: ApprovalTier | None = None


class DispatchEdgeRpcBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: RpcMethod
    params: dict[str, Any] = Field(default_factory=dict)
    device_id: int | None = Field(default=None, gt=0)
    timeout_ms: int | None = Field(default=None, ge=50, le=120_000)


def _resolve_server_origin(request: Request) -> str:
    configured = (get_settings().auth_public_origin or "").strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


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
    body = PatchDevicePluginBody.model_validate(raw_json)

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


class CloudSourcePolicyPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_cloud_source_transfer: bool


@router.get("/devices/source-policy")
async def get_device_source_policy_endpoint(
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    from app.domains.config_control.cloud_source_policy import serialize_cloud_source_policy

    return serialize_cloud_source_policy(ws)


@router.patch("/devices/source-policy")
async def patch_device_source_policy_endpoint(
    body: CloudSourcePolicyPatchBody,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
    _principal: AuthenticatedPrincipal = Depends(require_auth),
) -> dict[str, Any]:
    from app.domains.config_control.cloud_source_policy import apply_cloud_source_transfer_setting

    _ensure_not_demo(ws)
    row = await session.get(Workspace, ws.id)
    if row is None:
        raise HTTPException(status_code=404, detail="工作区不存在。")
    try:
        result = apply_cloud_source_transfer_setting(row, body.allow_cloud_source_transfer)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    await session.commit()
    return result


@router.post("/devices/rpc")
async def dispatch_edge_rpc_endpoint(
    body: DispatchEdgeRpcBody,
    ws: Workspace = Depends(get_workspace),
    _principal: AuthenticatedPrincipal = Depends(require_auth),
) -> dict[str, Any]:
    from app.domains.config_control.cloud_source_policy import get_cloud_source_transfer_setting

    _ensure_not_demo(ws)
    return await get_edge_ws_hub().dispatch_rpc(
        workspace_id=ws.id,
        method=body.method,
        params=body.params,
        device_id=body.device_id,
        timeout_ms=body.timeout_ms,
        allow_cloud_source_opt_in=get_cloud_source_transfer_setting(ws),
    )


@router.websocket("/devices/ws")
async def device_outbound_ws_endpoint(websocket: WebSocket) -> None:
    auth_header = websocket.headers.get("authorization")
    raw_token = _extract_bearer(auth_header) or websocket.query_params.get("token")
    try:
        async with db.SessionLocal() as session:
            dev = await authenticate_device_token(session, raw_token, required_scope="tasks:pull", touch_seen=True)
            dev_id = int(dev.id)
            ws_id = int(dev.workspace_id)
            acct_id = dev.account_id
            dev_name = str(dev.name)
            dev_caps = list(dev.capabilities_json or ())
            await session.commit()
    except HTTPException as exc:
        close_code = 4401 if exc.status_code == 401 else 4403
        await websocket.accept()
        with suppress(Exception):
            await websocket.send_json(
                {
                    "type": "error",
                    "error_code": exc.detail.get("code") if isinstance(exc.detail, dict) else "DEVICE_AUTH_FAILED",
                    "message": exc.detail.get("message") if isinstance(exc.detail, dict) else str(exc.detail),
                }
            )
            await websocket.close(code=close_code)
        return

    await websocket.accept()
    hub = get_edge_ws_hub()
    send_lock = asyncio.Lock()

    async def _send_json(payload: dict[str, Any]) -> None:
        async with send_lock:
            await websocket.send_json(payload)

    async def _close_ws(code: int, reason: str) -> None:
        with suppress(Exception):
            await websocket.close(code=code, reason=reason[:120])

    conn = await hub.register_connection(
        device_id=dev_id,
        workspace_id=ws_id,
        account_id=acct_id,
        device_name=dev_name,
        capabilities=dev_caps,
        send_json=_send_json,
        close_ws=_close_ws,
    )

    async def _ping_loop() -> None:
        while True:
            await asyncio.sleep(20.0)
            if not hub.is_connected(dev_id, conn.conn_token):
                return
            try:
                await hub.send_ping(dev_id)
            except Exception:
                return

    ping_task = asyncio.create_task(_ping_loop())
    try:
        await _send_json(
            {
                "type": "welcome",
                "device_id": dev_id,
                "workspace_id": ws_id,
                "connection_epoch": conn.connection_epoch,
                "server_ts_ms": int(time.time() * 1000),
            }
        )
        await hub.send_ping(dev_id)

        while True:
            raw_text = await websocket.receive_text()
            if not hub.is_connected(dev_id, conn.conn_token):
                break
            if len(raw_text) > 1_048_576:
                await _send_json({"type": "error", "error_code": "FRAME_TOO_LARGE"})
                continue
            try:
                msg = json.loads(raw_text)
            except ValueError:
                await _send_json({"type": "error", "error_code": "INVALID_JSON"})
                continue
            if not isinstance(msg, dict):
                continue

            mtype = str(msg.get("type") or "")
            if mtype == "hello":
                try:
                    meta = await hub.handle_hello(dev_id, msg)
                    if meta.get("ok") is False:
                        break
                except HTTPException as exc:
                    await _send_json(
                        {
                            "type": "error",
                            "error_code": exc.detail.get("code") if isinstance(exc.detail, dict) else "INVALID_HELLO",
                            "message": exc.detail.get("message") if isinstance(exc.detail, dict) else str(exc.detail),
                        }
                    )
                    continue
                async with db.SessionLocal() as s:
                    row = await s.get(Device, dev_id)
                    if row is not None and row.revoked_at is None:
                        row.last_seen_at = utcnow()
                        row.capabilities_json = meta["capabilities"]
                        await s.commit()
            elif mtype == "ping":
                if isinstance(msg.get("client_rtt_ms"), (int, float)):
                    conn.rtt_ms = max(0, int(msg["client_rtt_ms"]))
                await _send_json(
                    {
                        "type": "pong",
                        "nonce": msg.get("nonce"),
                        "ts_ms": msg.get("ts_ms"),
                        "server_ts_ms": int(time.time() * 1000),
                    }
                )
            elif mtype == "pong":
                hub.handle_pong(dev_id, msg)
            elif mtype in ("rpc_progress", "rpc_stream", "rpc_result", "rpc_error"):
                hub.handle_rpc_frame(dev_id, msg)
            elif mtype == "models_sync":
                cnt = hub.handle_models_sync(
                    dev_id,
                    msg.get("local_models") if isinstance(msg.get("local_models"), list) else (),
                )
                await _send_json({"type": "models_sync_ack", "models_count": cnt})
            elif mtype == "ask_approval_request":
                hub.register_ask_approval(dev_id, msg)
            elif mtype == "ask_approval_ack":
                hub.handle_approval_ack(dev_id, msg)
            elif mtype == "ask_approval_executed":
                hub.handle_approval_executed(dev_id, msg)
            elif mtype == "plugins_sync":
                try:
                    cnt = hub.handle_plugins_sync(
                        dev_id,
                        msg.get("plugins") if isinstance(msg.get("plugins"), list) else (),
                    )
                    await _send_json({"type": "plugins_sync_ack", "plugins_count": cnt})
                except HTTPException as exc:
                    await _send_json(
                        {
                            "type": "error",
                            "error_code": exc.detail.get("code") if isinstance(exc.detail, dict) else "INVALID_PLUGINS",
                        }
                    )
            elif mtype == "roots_sync":
                synced = hub.handle_roots_sync(dev_id, msg)
                await _send_json({"type": "roots_sync_ack", **synced})
            elif mtype == "scan_job_progress":
                from app.domains.project.edge_deep_scan import get_edge_scan_job_store

                get_edge_scan_job_store().record_progress(
                    str(msg.get("job_id") or ""),
                    dev_id,
                    msg.get("progress") if isinstance(msg.get("progress"), dict) else {},
                    workspace_id=ws_id,
                )
            elif mtype == "scan_job_completed":
                from app.domains.project.edge_deep_scan import get_edge_scan_job_store

                job_id = str(msg.get("job_id") or "")
                try:
                    async with db.SessionLocal() as s:
                        done = await get_edge_scan_job_store().record_completion(
                            s,
                            job_id=job_id,
                            device_id=dev_id,
                            workspace_id=ws_id,
                            status=str(msg.get("status") or "failed"),
                            result=msg.get("result") if isinstance(msg.get("result"), dict) else {},
                        )
                        if done and done.get("status") == "completed":
                            await s.commit()
                        else:
                            await s.rollback()
                except Exception as exc:
                    logger.warning("scan_job_completed persistence error job=%s dev=%s: %s", job_id, dev_id, exc)
                await _send_json({"type": "scan_job_ack", "job_id": job_id})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        ping_task.cancel()
        with suppress(Exception, asyncio.CancelledError):
            await ping_task
        if hub.unregister_connection(dev_id, conn.conn_token):
            with suppress(Exception):
                async with db.SessionLocal() as s:
                    row = await s.get(Device, dev_id)
                    if row is not None:
                        row.last_seen_at = utcnow() - timedelta(seconds=120)
                        await s.commit()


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
    store = get_authored_store(session)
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
    store = get_authored_store(session)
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

    store = get_authored_store(session)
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
