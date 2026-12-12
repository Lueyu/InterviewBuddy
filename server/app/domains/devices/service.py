"""DeviceTask 9-kind mailbox lifecycle, 10m lease fencing, 24h TTL expiry & multi-device routing."""
from __future__ import annotations

import asyncio
import secrets
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import event, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.devices.pairing import (
    BASE_DEVICE_SCOPES,
    BYOK_READ_SCOPE,
    DEVICE_ONLINE_WINDOW_SECONDS,
    DEVICE_TOKEN_PREFIX,
    PAIRING_TTL_MINUTES,
    VALID_DEVICE_TOKEN_PREFIXES,
    authenticate_device_token,
    complete_pairing,
    is_device_online,
    is_device_token,
    list_devices,
    lookup_workspace_devices,
    revoke_device,
    serialize_device,
    set_device_byok_consent,
    start_pairing,
    update_device_heartbeat,
    utcnow,
)
from app.domains.devices.task_kinds import (
    ACTIVE_TASK_STATUSES,
    DeviceTaskKind,
    parse_task_kind,
    scrub_payload_secrets,
    validate_and_scrub_task_result,
    validate_task_params,
)
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.models.device import Device, DeviceTask
from app.platform.runtime.capabilities import resolve_runtime_capabilities

TASK_LEASE_MINUTES = 10
TASK_TTL_HOURS = 24


def serialize_task(task: DeviceTask) -> dict[str, Any]:
    return {
        "id": task.id,
        "workspace_id": task.workspace_id,
        "account_id": task.account_id,
        "device_id": task.device_id,
        "kind": task.kind,
        "params": dict(task.params_json or {}),
        "status": task.status,
        "attempt": int(task.attempt or 0),
        "fencing_token": int(task.fencing_token or 0),
        "lease_token": task.lease_token,
        "lease_until": task.lease_until.isoformat() if task.lease_until else None,
        "progress": task.progress_json,
        "result": task.result_json,
        "error_message": task.error_message,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "expires_at": task.expires_at.isoformat() if task.expires_at else None,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
    }


def _repo_matches_device(device: Device, repo_ref: str) -> bool:
    target = repo_ref.strip().lower()
    if not target:
        return False
    for entry in device.repos_json or ():
        if not isinstance(entry, Mapping):
            continue
        alias = str(entry.get("alias") or "").strip().lower()
        url = str(entry.get("repo_url") or "").strip().lower()
        if target == alias or (url and target in url):
            return True
    return False


def _select_target_device(
    devices: Sequence[Device],
    *,
    kind: DeviceTaskKind,
    params: Mapping[str, Any],
    explicit_device_id: int | None,
    now: datetime,
) -> Device:
    if explicit_device_id is not None:
        found = next((d for d in devices if d.id == explicit_device_id), None)
        if found is None:
            raise HTTPException(status_code=404, detail={"code": "DEVICE_NOT_FOUND", "message": "指定的设备不存在或已吊销。"})
        return found

    repo_ref = str(params.get("repo") or "").strip()
    if repo_ref:
        repo_matches = [d for d in devices if _repo_matches_device(d, repo_ref)]
        if repo_matches:
            online_match = next((d for d in repo_matches if is_device_online(d, now=now)), None)
            return online_match or repo_matches[0]

    required_cap = "docker" if kind in (DeviceTaskKind.SANDBOX_VERIFY_CODE, DeviceTaskKind.SANDBOX_RUN_REPO_TESTS) else None
    if required_cap:
        cap_devs = [d for d in devices if required_cap in (d.capabilities_json or ())]
        if cap_devs:
            online_cap = next((d for d in cap_devs if is_device_online(d, now=now)), None)
            return online_cap or cap_devs[0]

    online_any = next((d for d in devices if is_device_online(d, now=now)), None)
    return online_any or devices[0]


async def expire_stale_tasks(
    session: AsyncSession,
    *,
    workspace_id: int | None = None,
    now: datetime | None = None,
) -> int:
    ref = now or utcnow()
    stmt = select(DeviceTask).where(
        DeviceTask.status.in_(ACTIVE_TASK_STATUSES),
        or_(DeviceTask.expires_at <= ref, DeviceTask.lease_until <= ref),
    ).with_for_update(skip_locked=True).execution_options(populate_existing=True)
    if workspace_id is not None:
        stmt = stmt.where(DeviceTask.workspace_id == workspace_id)
    rows = (await session.scalars(stmt)).all()
    changed = 0
    for row in rows:
        exp = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
        if exp <= ref:
            row.status = "expired"
            row.lease_token = None
            row.lease_until = None
            row.updated_at = ref
            changed += 1
            continue
        if row.status in ("leased", "awaiting_local_approval", "awaiting_user_auth") and row.lease_until is not None:
            lu = row.lease_until if row.lease_until.tzinfo else row.lease_until.replace(tzinfo=timezone.utc)
            if lu <= ref:
                if row.kind in {"sandbox.verify_code", "sandbox.run_repo_tests"}:
                    # The host may have run the code before losing connectivity.
                    row.status = "failed"
                    row.error_message = "设备连接中断，执行结果未知。请先核对本机记录，不会自动重跑。"
                    row.result_json = {"ok": False, "status": "unknown", "code": "LEASE_EXPIRED"}
                else:
                    row.status = "queued"
                row.lease_token = None
                row.lease_until = None
                row.updated_at = ref
                changed += 1
    if changed:
        await session.flush()
    return changed


def _queue_post_commit_drain(session: AsyncSession, workspace_id: int, device_id: int) -> None:
    pending = session.info.setdefault("_pending_device_drain_notifications", set())
    pending.add((int(workspace_id), int(device_id)))
    if session.info.get("_device_drain_hooks_attached"):
        return
    session.info["_device_drain_hooks_attached"] = True
    sync_sess = session.sync_session

    def _on_after_commit(s: Any) -> None:
        targets = list(s.info.pop("_pending_device_drain_notifications", ()) or ())
        if not targets:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        hub = get_edge_ws_hub()
        for ws_id, dev_id in targets:
            if hub.has_live_connection(ws_id):
                loop.create_task(hub.notify_drain_tasks(ws_id, device_id=dev_id))

    def _on_after_rollback(s: Any) -> None:
        s.info.pop("_pending_device_drain_notifications", None)

    event.listen(sync_sess, "after_commit", _on_after_commit)
    event.listen(sync_sess, "after_rollback", _on_after_rollback)


async def enqueue_device_task(
    session: AsyncSession,
    *,
    workspace_id: int,
    account_id: int | None,
    kind: str | DeviceTaskKind,
    params: Mapping[str, Any] | None = None,
    device_id: int | None = None,
) -> DeviceTask:
    parsed_kind = parse_task_kind(kind)
    clean_params = validate_task_params(parsed_kind, params)
    now = utcnow()
    active_devices = (
        await session.scalars(
            select(Device).where(Device.workspace_id == workspace_id, Device.revoked_at.is_(None)).order_by(Device.id.asc())
        )
    ).all()
    if not active_devices:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "DEVICE_REQUIRED",
                "device_required": True,
                "message": "请先配对至少一台本地设备后再下发设备任务。",
                "ui_navigate": "/settings?tab=devices",
            },
        )
    target = _select_target_device(
        active_devices,
        kind=parsed_kind,
        params=clean_params,
        explicit_device_id=device_id,
        now=now,
    )
    row = DeviceTask(
        id=f"dt_{uuid4().hex[:24]}",
        account_id=account_id,
        workspace_id=workspace_id,
        device_id=target.id,
        kind=parsed_kind.value,
        params_json=clean_params,
        status="queued",
        attempt=0,
        fencing_token=0,
        expires_at=now + timedelta(hours=TASK_TTL_HOURS),
    )
    session.add(row)
    await session.flush()
    try:
        _queue_post_commit_drain(session, workspace_id, target.id)
    except Exception:
        pass
    return row


async def list_device_tasks(
    session: AsyncSession,
    *,
    workspace_id: int,
    status: str | None = None,
    device_id: int | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    await expire_stale_tasks(session, workspace_id=workspace_id)
    stmt = select(DeviceTask).where(DeviceTask.workspace_id == workspace_id)
    if status:
        stmt = stmt.where(DeviceTask.status == status.strip())
    if device_id is not None:
        stmt = stmt.where(DeviceTask.device_id == device_id)
    rows = (
        await session.scalars(stmt.order_by(DeviceTask.created_at.desc(), DeviceTask.id.desc()).limit(max(1, min(limit, 100))))
    ).all()
    return [serialize_task(r) for r in rows]


async def get_device_task(session: AsyncSession, *, workspace_id: int, task_id: str) -> dict[str, Any] | None:
    await expire_stale_tasks(session, workspace_id=workspace_id)
    row = await session.scalar(select(DeviceTask).where(DeviceTask.id == task_id, DeviceTask.workspace_id == workspace_id))
    return serialize_task(row) if row is not None else None


async def cancel_device_task(session: AsyncSession, *, workspace_id: int, task_id: str) -> dict[str, Any]:
    now = utcnow()
    row = await session.scalar(
        select(DeviceTask).where(DeviceTask.id == task_id, DeviceTask.workspace_id == workspace_id).with_for_update()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="device task not found")
    if row.status in ("done", "failed", "rejected", "expired"):
        return serialize_task(row)
    row.status = "rejected"
    row.lease_token = None
    row.lease_until = None
    row.error_message = "Cancelled by user"
    row.updated_at = now
    await session.flush()
    return serialize_task(row)


async def claim_next_task(session: AsyncSession, device: Device) -> dict[str, Any] | None:
    now = utcnow()
    ws_id = int(device.workspace_id)
    dev_id = int(device.id)
    device.last_seen_at = now
    await expire_stale_tasks(session, workspace_id=ws_id, now=now)
    row = await session.scalar(
        select(DeviceTask)
        .where(
            DeviceTask.workspace_id == ws_id,
            or_(DeviceTask.device_id == dev_id, DeviceTask.device_id.is_(None)),
            DeviceTask.status == "queued",
            DeviceTask.expires_at > now,
        )
        .order_by(DeviceTask.created_at.asc(), DeviceTask.id.asc())
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if row is None:
        await session.flush()
        return None
    row.device_id = dev_id
    row.status = "leased"
    row.attempt = int(row.attempt or 0) + 1
    row.fencing_token = int(row.fencing_token or 0) + 1
    row.lease_token = secrets.token_urlsafe(24)
    row.lease_until = now + timedelta(minutes=TASK_LEASE_MINUTES)
    row.updated_at = now
    await session.flush()
    return serialize_task(row)


async def _load_fenced_task(
    session: AsyncSession,
    *,
    device: Device,
    task_id: str,
    lease_token: str,
    fencing_token: int,
) -> DeviceTask:
    now = utcnow()
    device.last_seen_at = now
    row = await session.scalar(
        select(DeviceTask)
        .where(DeviceTask.id == task_id, DeviceTask.workspace_id == device.workspace_id)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="device task not found")
    if row.device_id != device.id:
        raise HTTPException(status_code=403, detail={"code": "TASK_DEVICE_MISMATCH", "message": "任务不属于当前设备。"})
    exp = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    if exp <= now or row.status == "expired":
        row.status = "expired"
        row.lease_token = None
        row.lease_until = None
        await session.flush()
        raise HTTPException(status_code=410, detail={"code": "TASK_EXPIRED", "message": "设备任务已过期。"})
    if row.status not in ("leased", "awaiting_local_approval", "awaiting_user_auth"):
        raise HTTPException(status_code=409, detail={"code": "TASK_NOT_LEASED", "message": f"任务状态为 {row.status}，无法上报。"})
    if (row.lease_until is None or row.lease_until <= now or row.lease_token != lease_token
            or int(row.fencing_token or 0) != int(fencing_token)):
        raise HTTPException(
            status_code=409,
            detail={"code": "STALE_FENCING_TOKEN", "message": "租约令牌或围栏版本已过期，请放弃旧租约。"},
        )
    return row


async def progress_task(
    session: AsyncSession,
    *,
    device: Device,
    task_id: str,
    lease_token: str,
    fencing_token: int,
    status: str | None = None,
    progress: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    row = await _load_fenced_task(
        session, device=device, task_id=task_id, lease_token=lease_token, fencing_token=fencing_token
    )
    if status is not None:
        if status not in ("leased", "awaiting_local_approval", "awaiting_user_auth"):
            raise HTTPException(status_code=422, detail=f"Unsupported progress status: {status!r}")
        row.status = status
    if progress is not None:
        row.progress_json = scrub_payload_secrets(dict(progress))
    now = utcnow()
    row.lease_until = now + timedelta(minutes=TASK_LEASE_MINUTES)
    row.updated_at = now
    await session.flush()
    return serialize_task(row)


async def complete_task(
    session: AsyncSession,
    *,
    device: Device,
    task_id: str,
    lease_token: str,
    fencing_token: int,
    result: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    row = await _load_fenced_task(
        session, device=device, task_id=task_id, lease_token=lease_token, fencing_token=fencing_token
    )
    scrubbed_result, _detected = validate_and_scrub_task_result(row.kind, result)
    row.result_json = scrubbed_result
    row.status = "done"
    row.lease_token = None
    row.lease_until = None
    row.updated_at = utcnow()
    await session.flush()
    return serialize_task(row)


async def fail_task(
    session: AsyncSession,
    *,
    device: Device,
    task_id: str,
    lease_token: str,
    fencing_token: int,
    error_message: str,
) -> dict[str, Any]:
    row = await _load_fenced_task(
        session, device=device, task_id=task_id, lease_token=lease_token, fencing_token=fencing_token
    )
    row.error_message = str(scrub_payload_secrets(str(error_message or "Task failed")))[:2000]
    row.status = "failed"
    row.lease_token = None
    row.lease_until = None
    row.updated_at = utcnow()
    await session.flush()
    return serialize_task(row)


async def reject_task(
    session: AsyncSession,
    *,
    device: Device,
    task_id: str,
    lease_token: str,
    fencing_token: int,
    reason: str,
) -> dict[str, Any]:
    row = await _load_fenced_task(
        session, device=device, task_id=task_id, lease_token=lease_token, fencing_token=fencing_token
    )
    row.error_message = str(scrub_payload_secrets(str(reason or "Rejected by local device policy")))[:2000]
    row.status = "rejected"
    row.lease_token = None
    row.lease_until = None
    row.updated_at = utcnow()
    await session.flush()
    return serialize_task(row)


async def load_turn_device_context(
    session: AsyncSession,
    *,
    workspace_id: int,
    account_id: int | None,
    is_demo: bool,
    sess_ctx: Mapping[str, Any],
) -> dict[str, Any]:
    """Read-only snapshot of paired/online devices, live WSS telemetry, capabilities, spend fuse, and queued task count."""
    fallback_paired = tuple(str(d) for d in (sess_ctx.get("paired_devices") or []) if d)
    try:
        live_telem = get_edge_ws_hub().get_workspace_live_telemetry(workspace_id)
    except Exception:
        live_telem = {
            "online_wss": False,
            "online_device_ids": [],
            "policy_mode": "workspace",
            "authorized_roots": [],
            "managed_repos": [],
            "rpc_methods": [],
            "local_plugins": [],
        }
    live_ids = tuple(str(d) for d in (live_telem.get("online_device_ids") or ()) if d)
    telem_fields = {
        "online_wss": bool(live_telem.get("online_wss", False)),
        "authorized_roots": list(live_telem.get("authorized_roots") or ()),
        "managed_repos": list(live_telem.get("managed_repos") or ()),
        "policy_mode": str(live_telem.get("policy_mode") or "workspace"),
        "rpc_methods": list(live_telem.get("rpc_methods") or ()),
        "local_plugins": list(live_telem.get("local_plugins") or ()),
    }
    try:
        caps = await resolve_runtime_capabilities(
            session, workspace_id=workspace_id, account_id=account_id, is_demo=is_demo
        )
        paired = tuple(dict.fromkeys([*caps.paired_devices, *fallback_paired, *live_ids]))
        if caps.paired_devices or live_ids:
            online: tuple[str, ...] | None = tuple(dict.fromkeys([*(caps.online_devices or ()), *live_ids]))
        elif "online_devices" in sess_ctx:
            online = tuple(str(d) for d in (sess_ctx.get("online_devices") or []) if d)
        else:
            online = None
        now = utcnow()
        queued_count = int(
            (
                await session.scalar(
                    select(func.count(DeviceTask.id)).where(
                        DeviceTask.workspace_id == workspace_id,
                        DeviceTask.status.in_(ACTIVE_TASK_STATUSES),
                        DeviceTask.expires_at > now,
                    )
                )
            )
            or 0
        )
        return {
            "paired_devices": paired,
            "online_devices": online,
            "device_capabilities": caps.device_capabilities,
            "devices_snapshot": caps.devices,
            "queued_device_tasks_count": queued_count,
            "spend_fuse_tripped": caps.spend_fuse_tripped,
            **telem_fields,
        }
    except Exception:
        return {
            "paired_devices": tuple(dict.fromkeys([*fallback_paired, *live_ids])),
            "online_devices": live_ids if live_ids else None,
            "device_capabilities": frozenset(),
            "devices_snapshot": (),
            "queued_device_tasks_count": 0,
            "spend_fuse_tripped": False,
            **telem_fields,
        }


__all__ = [
    "BASE_DEVICE_SCOPES",
    "BYOK_READ_SCOPE",
    "DEVICE_ONLINE_WINDOW_SECONDS",
    "DEVICE_TOKEN_PREFIX",
    "PAIRING_TTL_MINUTES",
    "TASK_LEASE_MINUTES",
    "TASK_TTL_HOURS",
    "VALID_DEVICE_TOKEN_PREFIXES",
    "authenticate_device_token",
    "cancel_device_task",
    "claim_next_task",
    "complete_pairing",
    "complete_task",
    "enqueue_device_task",
    "expire_stale_tasks",
    "fail_task",
    "get_device_task",
    "is_device_online",
    "is_device_token",
    "list_device_tasks",
    "list_devices",
    "load_turn_device_context",
    "lookup_workspace_devices",
    "progress_task",
    "reject_task",
    "revoke_device",
    "serialize_device",
    "serialize_task",
    "set_device_byok_consent",
    "start_pairing",
    "update_device_heartbeat",
]
