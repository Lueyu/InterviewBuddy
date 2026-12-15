"""Device pairing, 6-digit ephemeral codes, scoped token auth, revocation, and workspace lookup."""
from __future__ import annotations

import secrets
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.devices.install_scripts import build_pairing_commands
from app.domains.devices.task_kinds import ACTIVE_TASK_STATUSES
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.models.auth import AuthThrottle
from app.models.device import Device, DevicePairingCode, DeviceTask
from app.platform.auth.security import auth_digest

DEVICE_TOKEN_PREFIX = "ib_dev_"
VALID_DEVICE_TOKEN_PREFIXES: tuple[str, ...] = ("ib_dev_", "ibd_")


def is_device_token(raw: str | None) -> bool:
    tok = (raw or "").strip()
    return bool(tok and tok.startswith(VALID_DEVICE_TOKEN_PREFIXES))
CAPTURE_WRITE_SCOPE = "capture:write"
EXTENSION_DEVICE_SCOPES: tuple[str, ...] = (CAPTURE_WRITE_SCOPE,)
BASE_DEVICE_SCOPES: tuple[str, ...] = ("tasks:pull", "tasks:report", "cards:write", "profile:write")
BYOK_READ_SCOPE = "byok:read"
PAIRING_TTL_MINUTES = 10
DEVICE_ONLINE_WINDOW_SECONDS = 60
_MAX_PAIR_FAILURES = 8
_PAIR_LOCK_MINUTES = 10


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _device_token_digest(raw: str) -> str:
    return auth_digest("device_token", raw.strip())


def _pair_code_digest(code: str) -> str:
    clean = "".join(ch for ch in str(code or "") if ch.isdigit())
    return auth_digest("device_pair", clean)


def is_device_online(device: Device, *, now: datetime | None = None) -> bool:
    if device.revoked_at is not None:
        return False
    hub = get_edge_ws_hub()
    if hub.is_connected(device.id):
        return True
    if hub.was_ws_disconnected(device.id):
        return False
    if device.last_seen_at is None:
        return False
    ref = now or utcnow()
    last = device.last_seen_at if device.last_seen_at.tzinfo else device.last_seen_at.replace(tzinfo=timezone.utc)
    return (ref - last) <= timedelta(seconds=DEVICE_ONLINE_WINDOW_SECONDS)


def serialize_device(device: Device, *, queued_count: int = 0) -> dict[str, Any]:
    # A recent mailbox heartbeat does not establish an interactive Edge connection.
    hub_meta = get_edge_ws_hub().get_device_telemetry(device.id)
    online = device.revoked_at is None and bool(hub_meta["online_wss"])
    return {
        "id": device.id,
        "workspace_id": device.workspace_id,
        "account_id": device.account_id,
        "name": device.name,
        "token_prefix": device.token_prefix,
        "scopes": list(device.scopes_json or ()),
        "capabilities": list(device.capabilities_json or ()),
        "repos": list(device.repos_json or ()),
        "byok_sync_consented": bool(device.byok_sync_consented),
        "online": online,
        "transport": "wss" if online else "offline",
        "rtt_ms": hub_meta["rtt_ms"] if online else None,
        "policy_mode": hub_meta["policy_mode"],
        "authorized_roots": hub_meta["authorized_roots"],
        "plugins_count": hub_meta["plugins_count"],
        "last_seen_at": device.last_seen_at.isoformat() if device.last_seen_at else None,
        "revoked_at": device.revoked_at.isoformat() if device.revoked_at else None,
        "created_at": device.created_at.isoformat() if device.created_at else None,
        "queued_tasks_count": int(queued_count),
    }


def _clean_repos(raw_repos: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in (raw_repos or ())[:100]:
        if not isinstance(item, Mapping):
            continue
        alias = str(item.get("alias") or item.get("name") or "").strip()[:120]
        if not alias or alias in seen:
            continue
        seen.add(alias)
        cleaned.append(
            {
                "alias": alias,
                "repo_url": str(item.get("repo_url") or "")[:300],
                "commit_sha": str(item.get("commit_sha") or "")[:64],
            }
        )
    return cleaned


async def _check_pair_throttle(session: AsyncSession, client_key: str, *, now: datetime) -> None:
    key = auth_digest("pair_throttle", client_key)[:64]
    row = await session.get(AuthThrottle, key)
    if row is not None and row.expires_at > now and row.attempts >= _MAX_PAIR_FAILURES:
        raise HTTPException(
            status_code=429,
            detail={"code": "PAIRING_RATE_LIMITED", "message": "配对尝试过于频繁，请稍后再试。"},
        )


async def _record_pair_failure(session: AsyncSession, client_key: str, *, now: datetime) -> None:
    key = auth_digest("pair_throttle", client_key)[:64]
    row = await session.get(AuthThrottle, key, with_for_update=True)
    exp = now + timedelta(minutes=_PAIR_LOCK_MINUTES)
    if row is None or row.expires_at <= now:
        if row is None:
            session.add(AuthThrottle(key=key, attempts=1, expires_at=exp))
        else:
            row.attempts = 1
            row.expires_at = exp
    else:
        row.attempts = int(row.attempts) + 1
        row.expires_at = exp
    await session.flush()


async def start_pairing(
    session: AsyncSession,
    *,
    workspace_id: int,
    account_id: int | None,
    byok_sync_consented: bool = False,
    server_origin: str | None = None,
) -> dict[str, Any]:
    now = utcnow()
    scopes = list(BASE_DEVICE_SCOPES)
    if byok_sync_consented:
        scopes.append(BYOK_READ_SCOPE)
    for _ in range(5):
        code = f"{secrets.randbelow(900_000) + 100_000}"
        digest = _pair_code_digest(code)
        exists = await session.scalar(select(DevicePairingCode.id).where(DevicePairingCode.code_hash == digest))
        if exists is None:
            expires_at = now + timedelta(minutes=PAIRING_TTL_MINUTES)
            row = DevicePairingCode(
                account_id=account_id,
                workspace_id=workspace_id,
                code_hash=digest,
                byok_sync_consented=bool(byok_sync_consented),
                scopes_json=scopes,
                expires_at=expires_at,
            )
            session.add(row)
            await session.flush()
            cmd_bundle = build_pairing_commands(pairing_code=code, server_origin=server_origin)
            return {
                "pairing_code": code,
                "expires_at": expires_at.isoformat(),
                "expires_in_seconds": PAIRING_TTL_MINUTES * 60,
                "byok_sync_consented": bool(byok_sync_consented),
                "scopes": scopes,
                **cmd_bundle,
            }
    raise HTTPException(status_code=503, detail="无法生成配对码，请重试。")


async def complete_pairing(
    session: AsyncSession,
    *,
    code: str,
    device_name: str,
    capabilities: Sequence[str] = (),
    repos: Sequence[Mapping[str, Any]] = (),
    client_key: str = "default",
    client_type: Literal["cli", "extension"] = "cli",
) -> dict[str, Any]:
    now = utcnow()
    await _check_pair_throttle(session, client_key, now=now)
    clean_code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(clean_code) != 6:
        await _record_pair_failure(session, client_key, now=now)
        raise HTTPException(status_code=400, detail={"code": "INVALID_PAIRING_CODE", "message": "无效的 6 位配对码。"})

    pair_row = await session.scalar(
        select(DevicePairingCode)
        .where(DevicePairingCode.code_hash == _pair_code_digest(clean_code))
        .with_for_update()
    )
    if pair_row is None or pair_row.consumed_at is not None or pair_row.expires_at <= now:
        await _record_pair_failure(session, client_key, now=now)
        raise HTTPException(
            status_code=403,
            detail={"code": "PAIRING_CODE_EXPIRED_OR_USED", "message": "配对码无效、已使用或已过期，请在设置页重新生成。"},
        )

    raw_token = f"{DEVICE_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    clean_caps = sorted({str(c).strip()[:64] for c in capabilities if str(c).strip()})[:32]
    if client_type == "extension":
        if "browser_extension" not in clean_caps:
            clean_caps.insert(0, "browser_extension")
        # Browser extensions receive capture:write ONLY — never byok:read or tasks:pull.
        scopes = list(EXTENSION_DEVICE_SCOPES)
        byok_consented = False
        cleaned_repos: list[dict[str, Any]] = []
        default_name = "Browser Extension"
    else:
        if "codekit" not in clean_caps:
            clean_caps.insert(0, "codekit")
        scopes = list(pair_row.scopes_json or BASE_DEVICE_SCOPES)
        byok_consented = bool(pair_row.byok_sync_consented and BYOK_READ_SCOPE in scopes)
        cleaned_repos = _clean_repos(repos)
        default_name = "Local Device"

    device = Device(
        account_id=pair_row.account_id,
        workspace_id=pair_row.workspace_id,
        name=(device_name or default_name).strip()[:120] or default_name,
        token_hash=_device_token_digest(raw_token),
        token_prefix=raw_token[:14],
        scopes_json=scopes,
        capabilities_json=clean_caps,
        repos_json=cleaned_repos,
        byok_sync_consented=byok_consented,
        last_seen_at=None,
    )
    session.add(device)
    await session.flush()
    pair_row.consumed_at = now
    pair_row.device_id = device.id
    await session.flush()
    return {
        "device_id": device.id,
        "workspace_id": device.workspace_id,
        "account_id": device.account_id,
        "name": device.name,
        "client_type": client_type,
        "device_token": raw_token,
        "scopes": scopes,
        "capabilities": clean_caps,
        "repos": list(device.repos_json or ()),
        "byok_sync_consented": device.byok_sync_consented,
    }


async def authenticate_device_token(
    session: AsyncSession,
    raw_token: str | None,
    *,
    required_scope: str | None = None,
    touch_seen: bool = True,
) -> Device:
    token = (raw_token or "").strip()
    if not is_device_token(token) or len(token) > 256:
        raise HTTPException(status_code=401, detail={"code": "DEVICE_TOKEN_INVALID", "message": "无效设备令牌。"})

    row = await session.scalar(select(Device).where(Device.token_hash == _device_token_digest(token)))
    if row is None:
        raise HTTPException(status_code=401, detail={"code": "DEVICE_TOKEN_INVALID", "message": "无效设备令牌。"})
    if row.revoked_at is not None:
        raise HTTPException(status_code=403, detail={"code": "DEVICE_REVOKED", "message": "该设备已被吊销，请重新配对。"})
    if required_scope and required_scope not in set(row.scopes_json or ()):
        raise HTTPException(
            status_code=403,
            detail={"code": "DEVICE_SCOPE_REQUIRED", "message": f"设备令牌缺少权限范围：{required_scope}"},
        )
    if touch_seen:
        row.last_seen_at = utcnow()
        await session.flush()
    return row


async def list_devices(session: AsyncSession, *, workspace_id: int) -> dict[str, Any]:
    now = utcnow()
    rows = (
        await session.scalars(
            select(Device).where(Device.workspace_id == workspace_id).order_by(Device.revoked_at.is_(None).desc(), Device.id.desc())
        )
    ).all()
    q_rows = (
        await session.execute(
            select(DeviceTask.device_id, func.count(DeviceTask.id))
            .where(DeviceTask.workspace_id == workspace_id, DeviceTask.status.in_(ACTIVE_TASK_STATUSES), DeviceTask.expires_at > now)
            .group_by(DeviceTask.device_id)
        )
    ).all()
    counts_by_dev = {dev_id: int(cnt) for dev_id, cnt in q_rows}
    active_rows = [d for d in rows if d.revoked_at is None]
    items = [serialize_device(d, queued_count=counts_by_dev.get(d.id, 0)) for d in rows]
    return {
        "items": items,
        "total_count": len(active_rows),
        "online_count": sum(item["online"] for item in items),
        "queued_tasks_count": sum(counts_by_dev.values()),
    }


async def revoke_device(session: AsyncSession, *, workspace_id: int, device_id: int) -> dict[str, Any]:
    now = utcnow()
    row = await session.scalar(
        select(Device).where(Device.id == device_id, Device.workspace_id == workspace_id).with_for_update()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="device not found")
    if row.revoked_at is None:
        row.revoked_at = now
    row.byok_sync_consented = False
    row.scopes_json = [s for s in (row.scopes_json or ()) if s != BYOK_READ_SCOPE]
    leased_rows = (
        await session.scalars(
            select(DeviceTask)
            .where(DeviceTask.device_id == row.id, DeviceTask.status.in_(("leased", "awaiting_local_approval", "awaiting_user_auth")))
            .with_for_update()
        )
    ).all()
    for t in leased_rows:
        t.status = "failed"
        t.lease_token = None
        t.lease_until = None
        t.error_message = "Device revoked while task was active"
    await session.flush()
    await get_edge_ws_hub().disconnect_device(row.id, reason="DEVICE_REVOKED")
    return serialize_device(row)


async def set_device_byok_consent(
    session: AsyncSession, *, workspace_id: int, device_id: int, consented: bool
) -> dict[str, Any]:
    row = await session.scalar(
        select(Device).where(Device.id == device_id, Device.workspace_id == workspace_id, Device.revoked_at.is_(None)).with_for_update()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="active device not found")
    scopes = [s for s in (row.scopes_json or ()) if s != BYOK_READ_SCOPE]
    if consented:
        scopes.append(BYOK_READ_SCOPE)
    row.scopes_json = scopes
    row.byok_sync_consented = bool(consented)
    await session.flush()
    return serialize_device(row)


async def update_device_heartbeat(
    session: AsyncSession,
    device: Device,
    *,
    capabilities: Sequence[str] | None = None,
    repos: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    now = utcnow()
    get_edge_ws_hub().clear_disconnected_marker(device.id)
    device.last_seen_at = now
    if capabilities is not None:
        device.capabilities_json = sorted({str(c).strip()[:64] for c in capabilities if str(c).strip()})[:32]
    if repos is not None:
        device.repos_json = _clean_repos(repos)
    await session.flush()
    return serialize_device(device, now=now)


async def lookup_workspace_devices(
    session: AsyncSession | None,
    workspace_id: int | None,
    account_id: int | None,
) -> dict[str, Any]:
    if session is None or (workspace_id is None and account_id is None):
        return {"paired_devices": (), "online_devices": (), "device_capabilities": frozenset(), "devices": []}
    stmt = select(Device).where(Device.revoked_at.is_(None))
    if workspace_id is not None:
        stmt = stmt.where(Device.workspace_id == workspace_id)
    elif account_id is not None:
        stmt = stmt.where(Device.account_id == account_id)
    all_rows = (await session.scalars(stmt.order_by(Device.id.asc()))).all()
    rows = [d for d in all_rows if set(d.scopes_json or ()) != {CAPTURE_WRITE_SCOPE}]
    now = utcnow()
    paired = tuple(str(d.id) for d in rows)
    online = tuple(str(d.id) for d in rows if is_device_online(d, now=now))
    cap_source = [d for d in rows if is_device_online(d, now=now)] or list(rows)
    caps = frozenset(str(c) for d in cap_source for c in (d.capabilities_json or ()) if c)
    return {
        "paired_devices": paired,
        "online_devices": online,
        "device_capabilities": caps,
        "devices": [serialize_device(d) for d in rows],
    }


__all__ = [
    "BASE_DEVICE_SCOPES",
    "BYOK_READ_SCOPE",
    "CAPTURE_WRITE_SCOPE",
    "DEVICE_ONLINE_WINDOW_SECONDS",
    "DEVICE_TOKEN_PREFIX",
    "EXTENSION_DEVICE_SCOPES",
    "PAIRING_TTL_MINUTES",
    "VALID_DEVICE_TOKEN_PREFIXES",
    "authenticate_device_token",
    "complete_pairing",
    "is_device_online",
    "is_device_token",
    "list_devices",
    "lookup_workspace_devices",
    "revoke_device",
    "serialize_device",
    "set_device_byok_consent",
    "start_pairing",
    "update_device_heartbeat",
    "utcnow",
]
