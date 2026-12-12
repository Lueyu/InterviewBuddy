"""Edge WSS daemon self-upgrade coordination & reconnect waiters (extracted from ws_hub.py)."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from app.domains.devices.install_scripts import get_edge_bundle_manifest
from app.domains.devices.ws_protocol import (
    EdgeWsConnection,
    daemon_upgrade_required_error,
    offline_error,
)

if TYPE_CHECKING:
    from app.domains.devices.ws_hub import EdgeWsHub


def safe_server_bundle_manifest() -> dict[str, Any] | None:
    try:
        return dict(get_edge_bundle_manifest())
    except Exception:
        return None


def apply_hello_upgrade_meta(conn: EdgeWsConnection, payload: Mapping[str, Any]) -> None:
    conn.cli_fingerprint = str(payload.get("cli_fingerprint") or "").strip()[:80]
    conn.codekit_fingerprint = str(payload.get("codekit_fingerprint") or "").strip()[:80]
    conn.combined_fingerprint = str(payload.get("combined_fingerprint") or "").strip()[:80]
    if "auto_upgrade" in payload:
        conn.auto_upgrade_enabled = bool(payload.get("auto_upgrade"))


def build_hello_ack_frame(
    *,
    device_id: int,
    policy_mode: str,
    plugins_count: int,
    plugin_policies: list[dict[str, Any]],
) -> dict[str, Any]:
    ack: dict[str, Any] = {
        "type": "hello_ack",
        "device_id": device_id,
        "policy_mode": policy_mode,
        "plugins_count": plugins_count,
        "plugin_policies": plugin_policies,
        "server_protocol_version": 2,
    }
    bundle = safe_server_bundle_manifest()
    if bundle is not None:
        ack["server_bundle"] = bundle
    return ack


async def wait_for_reconnected_hello(
    hub: EdgeWsHub,
    *,
    device_id: int,
    prev_conn_token: str,
    required_method: str | None = None,
    timeout_s: float = 35.0,
) -> EdgeWsConnection | None:
    deadline = time.monotonic() + max(0.5, timeout_s)
    ev = asyncio.Event()
    waiters = hub._hello_waiters.setdefault(device_id, [])
    waiters.append(ev)
    try:
        while time.monotonic() < deadline:
            curr = hub._connections.get(device_id)
            if curr is not None and curr.conn_token != prev_conn_token:
                if required_method is None or not curr.rpc_methods or required_method in curr.rpc_methods:
                    return curr
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=min(remaining, 0.5))
            except asyncio.TimeoutError:
                continue
        return None
    finally:
        if ev in waiters:
            waiters.remove(ev)
        if not waiters:
            hub._hello_waiters.pop(device_id, None)


async def auto_upgrade_device_and_wait(
    hub: EdgeWsHub,
    *,
    workspace_id: int,
    device_id: int,
    required_method: str | None = None,
    force: bool = False,
    wait_reconnect_s: float = 35.0,
    on_progress: Callable[[dict[str, Any]], Any] | None = None,
) -> dict[str, Any]:
    lock = hub._upgrade_locks.setdefault(device_id, asyncio.Lock())
    async with lock:
        conn = hub._connections.get(device_id)
        if conn is None or conn.workspace_id != workspace_id:
            return offline_error()
        if required_method and (not conn.rpc_methods or required_method in conn.rpc_methods):
            return {"ok": True, "already_supported": True, "device_id": device_id}
        if conn.rpc_methods and "self_upgrade" not in conn.rpc_methods:
            return daemon_upgrade_required_error(required_method or "self_upgrade", device_id)

        prev_token = conn.conn_token
        if on_progress is not None:
            try:
                on_progress({"stage": "auto_upgrading_daemon", "device_id": device_id, "required_method": required_method})
            except Exception:
                pass
        server_bundle = safe_server_bundle_manifest()
        upgrade_params: dict[str, Any] = {"force": force, "respawn": True}
        if server_bundle is not None:
            upgrade_params["server_bundle"] = server_bundle
        up_res = await hub.dispatch_rpc(
            workspace_id=workspace_id,
            device_id=device_id,
            method="self_upgrade",
            params=upgrade_params,
            timeout_ms=60_000,
            on_progress=on_progress,
            _allow_auto_upgrade=False,
        )
        if not up_res.get("ok"):
            return up_res
        res_body = up_res.get("result") if isinstance(up_res.get("result"), Mapping) else {}
        if not res_body.get("needs_restart"):
            return {"ok": True, "upgraded": bool(res_body.get("upgraded")), "reconnected": False, "result": dict(res_body)}
        reconn = await wait_for_reconnected_hello(
            hub,
            device_id=device_id,
            prev_conn_token=prev_token,
            required_method=required_method,
            timeout_s=wait_reconnect_s,
        )
        if reconn is None:
            return {
                "ok": False,
                "status": "error",
                "error_code": "DAEMON_UPGRADE_RECONNECT_TIMEOUT",
                "device_id": device_id,
                "message": "本地守护进程已完成自升级并触发重启，但等待新进程重连超时；请稍候几秒后重试或运行 `interviewbuddy daemon status`。",
                "ui_navigate": "/settings?tab=devices",
            }
        return {"ok": True, "upgraded": True, "reconnected": True, "device_id": device_id, "result": dict(res_body)}


async def try_auto_upgrade_and_retry_rpc(
    hub: EdgeWsHub,
    *,
    workspace_id: int,
    device_id: int,
    method: str,
    payload_params: dict[str, Any],
    timeout_ms: int | None,
    on_progress: Callable[[dict[str, Any]], Any] | None,
) -> dict[str, Any]:
    heal = await auto_upgrade_device_and_wait(
        hub,
        workspace_id=workspace_id,
        device_id=device_id,
        required_method=method,
        on_progress=on_progress,
    )
    if heal.get("ok"):
        return await hub.dispatch_rpc(
            workspace_id=workspace_id,
            method=method,  # type: ignore[arg-type]
            params=payload_params,
            device_id=device_id,
            timeout_ms=timeout_ms,
            on_progress=on_progress,
            _allow_auto_upgrade=False,
        )
    return heal


__all__ = [
    "auto_upgrade_device_and_wait",
    "safe_server_bundle_manifest",
    "try_auto_upgrade_and_retry_rpc",
    "wait_for_reconnected_hello",
]
