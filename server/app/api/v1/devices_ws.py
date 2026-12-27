"""Edge WSS outbound tunnel, RPC dispatch, and cloud source policy sub-router."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import suppress
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace, require_auth
from app.api.v1.devices_shared import (
    CloudSourcePolicyPatchBody,
    DispatchEdgeRpcBody,
    _ensure_not_demo,
    _extract_bearer,
    _parent_attr,
)
from app.db import get_session
from app.domains.devices.service import authenticate_device_token, utcnow
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.models import Workspace
from app.models.device import Device
from app.platform.auth.local_credentials import AuthenticatedPrincipal

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/devices/source-policy")
async def get_device_source_policy_endpoint(
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    from app.domains.config_control.cloud_source_policy import serialize_cloud_source_policy

    require_pack_capability(ws, "repo_scan")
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
    require_pack_capability(ws, "repo_scan")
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
    if body.method == "llm_complete":
        pass
    elif body.method == "sandbox_run":
        require_pack_capability(ws, "sandbox")
    else:
        require_pack_capability(ws, "repo_scan")
    hub = _parent_attr("get_edge_ws_hub", get_edge_ws_hub)()
    return await hub.dispatch_rpc(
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
    db_mod = _parent_attr("db", db)
    auth_fn = _parent_attr("authenticate_device_token", authenticate_device_token)
    try:
        async with db_mod.SessionLocal() as session:
            dev = await auth_fn(session, raw_token, required_scope="tasks:pull", touch_seen=True)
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
    hub = _parent_attr("get_edge_ws_hub", get_edge_ws_hub)()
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
        last_persisted_seen = conn.last_seen_at
        while True:
            await _parent_attr("asyncio", asyncio).sleep(20.0)
            if not hub.is_connected(dev_id, conn.conn_token):
                return
            try:
                await hub.send_ping(dev_id)
            except Exception:
                return
            seen_at = conn.last_seen_at
            if seen_at > last_persisted_seen:
                with suppress(Exception):
                    async with db_mod.SessionLocal() as s:
                        await s.execute(
                            update(Device)
                            .where(
                                Device.id == dev_id,
                                Device.revoked_at.is_(None),
                                or_(Device.last_seen_at.is_(None), Device.last_seen_at < seen_at),
                            )
                            .values(last_seen_at=seen_at)
                        )
                        await s.commit()
                    last_persisted_seen = seen_at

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
                async with db_mod.SessionLocal() as s:
                    row = await s.get(Device, dev_id)
                    if row is not None and row.revoked_at is None:
                        row.last_seen_at = _parent_attr("utcnow", utcnow)()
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
                    async with db_mod.SessionLocal() as s:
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
            elif mtype == "curriculum_author_progress":
                from app.domains.study.curriculum.author_service import handle_edge_author_progress_frame

                with suppress(Exception):
                    await handle_edge_author_progress_frame(ws_id, msg)
            elif mtype == "curriculum_author_completed":
                from app.domains.study.curriculum.author_service import handle_edge_author_completed_frame

                try:
                    await handle_edge_author_completed_frame(ws_id, msg)
                except Exception as exc:
                    logger.warning("curriculum_author_completed error dev=%s: %s", dev_id, exc)
                await _send_json({"type": "curriculum_author_ack", "task_id": msg.get("task_id")})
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
                if not hub.is_connected(dev_id):
                    offline_ts = _parent_attr("utcnow", utcnow)() - timedelta(seconds=120)
                    async with db_mod.SessionLocal() as s:
                        await s.execute(
                            update(Device)
                            .where(
                                Device.id == dev_id,
                                or_(Device.last_seen_at.is_(None), Device.last_seen_at <= conn.last_seen_at),
                            )
                            .values(last_seen_at=offline_ts)
                        )
                        await s.commit()
