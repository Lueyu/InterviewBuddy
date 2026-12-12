"""Passive device version metadata and fail-closed legacy maintenance shims."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from app.domains.devices.install_scripts import get_edge_bundle_manifest
from app.domains.devices.ws_protocol import (
    EdgeWsConnection,
    local_action_required_error,
    daemon_upgrade_required_error,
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
    conn.auto_upgrade_enabled = False


async def reject_unsafe_legacy_hello(hub: EdgeWsHub, conn: EdgeWsConnection, payload: Mapping[str, Any]) -> dict[str, Any] | None:
    # #259 clients restart on any hello_ack, even without bundle metadata.
    # Reject before ACK; only a user-run local upgrade can replace them.
    advertised = list(payload.get("rpc_methods") or ()) + list(payload.get("capabilities") or ())
    if "self_upgrade" not in advertised:
        return None
    error = {**local_action_required_error(), "type": "error",
             "message": "This daemon supports unsafe remote maintenance. Run `interviewbuddy daemon stop` locally, then run `interviewbuddy daemon upgrade --force` in a trusted local terminal and restart it. Automatic reconnect cannot upgrade this client.",
             "capabilities": []}
    await conn.send_json(error)
    await hub.disconnect_device(conn.device_id, reason="LOCAL_ACTION_REQUIRED: upgrade manually in a trusted local terminal")
    return error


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
    # No update metadata: legacy daemons must never receive an installation trigger.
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
    return local_action_required_error()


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
    return daemon_upgrade_required_error(method, device_id)


__all__ = [
    "auto_upgrade_device_and_wait",
    "safe_server_bundle_manifest",
    "try_auto_upgrade_and_retry_rpc",
    "wait_for_reconnected_hello",
]
