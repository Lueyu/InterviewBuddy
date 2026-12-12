"""In-process Edge-Cloud Outbound WebSocket Hub (`/api/v1/devices/ws`)."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from app.domains.devices.install_scripts import get_edge_bundle_manifest
from app.domains.devices.task_kinds import scrub_payload_secrets
from app.domains.devices.ws_protocol import (
    ASK_APPROVAL_TTL_SECONDS, FORBIDDEN_PLUGIN_CODE_KEYS, LEGACY_V1_RPC_METHODS,
    VALID_APPROVAL_DECISIONS, VALID_APPROVAL_TIERS, VALID_POLICY_MODES, VALID_RPC_METHODS,
    ApprovalDecision, ApprovalTier, EdgeWsConnection, PendingAskApproval, PendingRpc,
    PolicyMode, RpcMethod, clean_str_list, daemon_upgrade_required_error,
    default_rpc_timeout_ms, ensure_no_plugin_code_keys, offline_error,
    sanitize_tier_c_plugins, utcnow,
)


class EdgeWsHub:
    """Central coordinator for outbound Edge Daemon WebSocket sessions & RPC dispatch."""

    def __init__(self) -> None:
        self._connections: dict[int, EdgeWsConnection] = {}
        self._ws_disconnected_ids: set[int] = set()
        self._last_device_meta: dict[int, dict[str, Any]] = {}
        self._plugin_manifests: dict[int, dict[str, dict[str, Any]]] = {}
        self._plugin_overrides: dict[tuple[int, str], dict[str, Any]] = {}
        self._device_workspaces: dict[int, int] = {}
        self._pending_rpcs: dict[str, PendingRpc] = {}
        self._approvals: dict[str, PendingAskApproval] = {}
        self._hello_waiters: dict[int, list[asyncio.Event]] = {}
        self._upgrade_locks: dict[int, asyncio.Lock] = {}

    def clear(self) -> None:
        for rpc in list(self._pending_rpcs.values()):
            if not rpc.future.done():
                rpc.future.set_result(offline_error())
        self._connections.clear()
        self._ws_disconnected_ids.clear()
        self._last_device_meta.clear()
        self._plugin_manifests.clear()
        self._plugin_overrides.clear()
        self._device_workspaces.clear()
        self._pending_rpcs.clear()
        self._approvals.clear()
        for evs in self._hello_waiters.values():
            for ev in evs:
                ev.set()
        self._hello_waiters.clear()
        self._upgrade_locks.clear()

    @staticmethod
    def _safe_server_bundle_manifest() -> dict[str, Any] | None:
        try:
            return dict(get_edge_bundle_manifest())
        except Exception:
            return None

    def is_connected(self, device_id: int) -> bool:
        return device_id in self._connections

    def has_live_connection(self, workspace_id: int) -> bool:
        return any(c.workspace_id == workspace_id for c in self._connections.values())

    def get_workspace_live_telemetry(self, workspace_id: int) -> dict[str, Any]:
        conns = sorted(
            (c for c in self._connections.values() if c.workspace_id == workspace_id),
            key=lambda c: c.last_seen_at,
            reverse=True,
        )
        online_ids = [str(c.device_id) for c in conns]
        roots = list(dict.fromkeys(r for c in conns for r in c.authorized_roots))
        managed = list(dict.fromkeys(r for c in conns for r in c.managed_repos))
        methods = sorted({m for c in conns for m in c.rpc_methods})
        plugins = [
            {"plugin_id": p["plugin_id"], "name": p["name"], "enabled": p["enabled"], "tools": [t["name"] for t in p["tools"]]}
            for p in self.describe_workspace_local_plugins(workspace_id)
            if p.get("online") and p.get("enabled")
        ]
        return {
            "online_wss": bool(conns),
            "online_device_ids": online_ids,
            "policy_mode": conns[0].policy_mode if conns else "workspace",
            "authorized_roots": roots,
            "managed_repos": managed,
            "rpc_methods": methods,
            "local_plugins": plugins,
        }

    async def notify_drain_tasks(self, workspace_id: int, device_id: int | None = None) -> int:
        if device_id is not None:
            conn = self._connections.get(device_id)
            targets = [conn] if conn is not None and conn.workspace_id == workspace_id else []
        else:
            targets = [c for c in self._connections.values() if c.workspace_id == workspace_id]
        sent = 0
        for conn in targets:
            try:
                await conn.send_json({"type": "drain_tasks"})
                sent += 1
            except Exception:
                pass
        return sent

    def was_ws_disconnected(self, device_id: int) -> bool:
        return device_id in self._ws_disconnected_ids and device_id not in self._connections

    def clear_disconnected_marker(self, device_id: int) -> None:
        self._ws_disconnected_ids.discard(device_id)

    def get_device_telemetry(self, device_id: int) -> dict[str, Any]:
        conn = self._connections.get(device_id)
        plugins_count = len(self._plugin_manifests.get(device_id) or {})
        if conn is not None:
            return {
                "online_wss": True, "transport": "wss",
                "rtt_ms": conn.rtt_ms if conn.rtt_ms is not None else 0,
                "policy_mode": conn.policy_mode, "authorized_roots": list(conn.authorized_roots),
                "managed_repos": list(conn.managed_repos), "protocol_version": conn.protocol_version,
                "rpc_methods": list(conn.rpc_methods), "plugins_count": plugins_count,
                "cli_fingerprint": conn.cli_fingerprint, "combined_fingerprint": conn.combined_fingerprint,
                "auto_upgrade_enabled": conn.auto_upgrade_enabled,
            }
        cached = self._last_device_meta.get(device_id) or {}
        return {
            "online_wss": False, "transport": "offline", "rtt_ms": None,
            "policy_mode": str(cached.get("policy_mode") or "workspace"),
            "authorized_roots": list(cached.get("authorized_roots") or ()),
            "managed_repos": list(cached.get("managed_repos") or ()),
            "protocol_version": int(cached.get("protocol_version") or 1),
            "rpc_methods": list(cached.get("rpc_methods") or ()), "plugins_count": plugins_count,
            "cli_fingerprint": str(cached.get("cli_fingerprint") or ""),
            "combined_fingerprint": str(cached.get("combined_fingerprint") or ""),
            "auto_upgrade_enabled": bool(cached.get("auto_upgrade_enabled", True)),
        }

    async def register_connection(
        self, *, device_id: int, workspace_id: int, account_id: int | None, device_name: str,
        capabilities: Sequence[str] = (), send_json: Callable[[dict[str, Any]], Awaitable[None]],
        close_ws: Callable[[int, str], Awaitable[None]],
    ) -> EdgeWsConnection:
        prev = self._connections.pop(device_id, None)
        if prev is not None:
            self._fail_inflight_for_token(prev.conn_token, "Superseded by newer daemon WebSocket connection.")
            try:
                await prev.close_ws(1012, "Replaced by newer connection")
            except Exception:
                pass
        cached = self._last_device_meta.get(device_id) or {}
        conn = EdgeWsConnection(
            conn_token=f"ws_{uuid4().hex[:16]}", device_id=device_id, workspace_id=workspace_id,
            account_id=account_id, device_name=device_name, send_json=send_json, close_ws=close_ws,
            policy_mode=cached.get("policy_mode") if cached.get("policy_mode") in VALID_POLICY_MODES else "workspace",
            authorized_roots=list(cached.get("authorized_roots") or ()),
            capabilities=[str(c) for c in capabilities if c],
            protocol_version=int(cached.get("protocol_version") or 1),
            rpc_methods=list(cached.get("rpc_methods") or ()),
            managed_repos=list(cached.get("managed_repos") or ()),
        )
        self._connections[device_id] = conn
        self._device_workspaces[device_id] = workspace_id
        self._ws_disconnected_ids.discard(device_id)
        return conn

    def _fail_inflight_for_token(self, conn_token: str, reason: str) -> None:
        for req_id, pending in list(self._pending_rpcs.items()):
            if pending.conn_token == conn_token:
                self._pending_rpcs.pop(req_id, None)
                if not pending.future.done():
                    pending.future.set_result(offline_error(reason))

    def _snapshot_meta(self, conn: EdgeWsConnection) -> dict[str, Any]:
        return {
            "policy_mode": conn.policy_mode, "authorized_roots": list(conn.authorized_roots),
            "protocol_version": conn.protocol_version, "rpc_methods": list(conn.rpc_methods),
            "managed_repos": list(conn.managed_repos),
            "cli_fingerprint": conn.cli_fingerprint,
            "codekit_fingerprint": conn.codekit_fingerprint,
            "combined_fingerprint": conn.combined_fingerprint,
            "auto_upgrade_enabled": conn.auto_upgrade_enabled,
        }

    def unregister_connection(self, device_id: int, conn_token: str) -> bool:
        curr = self._connections.get(device_id)
        if curr is None or curr.conn_token != conn_token:
            return False
        self._connections.pop(device_id, None)
        self._ws_disconnected_ids.add(device_id)
        self._last_device_meta[device_id] = self._snapshot_meta(curr)
        self._fail_inflight_for_token(conn_token, "本地边缘守护进程连接已断开，自动切换至厚证据包降级模式。")
        for appr in self._approvals.values():
            if appr.device_id == device_id and appr.status == "pending":
                appr.status = "expired"
        return True

    async def disconnect_device(self, device_id: int, *, reason: str = "Device revoked") -> None:
        conn = self._connections.get(device_id)
        if conn is not None:
            self.unregister_connection(device_id, conn.conn_token)
            try:
                await conn.close_ws(4403, reason)
            except Exception:
                pass

    async def send_ping(self, device_id: int) -> None:
        conn = self._connections.get(device_id)
        if conn is None:
            return
        nonce = uuid4().hex[:12]
        if len(conn.pending_pings) > 16:
            conn.pending_pings.clear()
        conn.pending_pings[nonce] = time.perf_counter()
        await conn.send_json({"type": "ping", "nonce": nonce, "ts_ms": int(time.time() * 1000)})

    def handle_pong(self, device_id: int, payload: Mapping[str, Any]) -> int | None:
        conn = self._connections.get(device_id)
        if conn is None:
            return None
        conn.last_seen_at = utcnow()
        nonce = str(payload.get("nonce") or "")
        started = conn.pending_pings.pop(nonce, None) if nonce else None
        if started is not None:
            conn.rtt_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
        elif isinstance(payload.get("ts_ms"), (int, float)):
            conn.rtt_ms = max(0, int(time.time() * 1000 - float(payload["ts_ms"])))
        elif conn.rtt_ms is None:
            conn.rtt_ms = 0
        return conn.rtt_ms

    async def handle_hello(self, device_id: int, payload: Mapping[str, Any]) -> dict[str, Any]:
        conn = self._connections.get(device_id)
        if conn is None:
            raise RuntimeError("Device WebSocket is not registered")
        conn.last_seen_at = utcnow()
        raw_mode = str(payload.get("policy_mode") or "workspace").strip().lower()
        conn.policy_mode = raw_mode if raw_mode in VALID_POLICY_MODES else "workspace"  # type: ignore[assignment]
        conn.authorized_roots = clean_str_list(payload.get("authorized_roots"), max_items=64, max_len=260, scrub=True)
        conn.managed_repos = clean_str_list(payload.get("managed_repos"), max_items=100, max_len=200, scrub=True)
        raw_pv = payload.get("protocol_version")
        conn.protocol_version = max(1, int(raw_pv)) if isinstance(raw_pv, int) and not isinstance(raw_pv, bool) else 1
        raw_methods = payload.get("rpc_methods")
        if isinstance(raw_methods, list):
            conn.rpc_methods = [m for m in clean_str_list(raw_methods, max_items=64, max_len=80, scrub=False) if m in VALID_RPC_METHODS]
        else:
            conn.rpc_methods = list(LEGACY_V1_RPC_METHODS)
        conn.cli_fingerprint = str(payload.get("cli_fingerprint") or "").strip()[:80]
        conn.codekit_fingerprint = str(payload.get("codekit_fingerprint") or "").strip()[:80]
        conn.combined_fingerprint = str(payload.get("combined_fingerprint") or "").strip()[:80]
        if "auto_upgrade" in payload:
            conn.auto_upgrade_enabled = bool(payload.get("auto_upgrade"))
        raw_caps = payload.get("capabilities") or conn.capabilities
        caps = sorted({str(c).strip()[:64] for c in (raw_caps if isinstance(raw_caps, list) else []) if str(c).strip()})
        for builtin in ("codekit", "wss", "local_plugins"):
            if builtin not in caps:
                caps.append(builtin)
        conn.capabilities = caps[:32]

        cleaned_plugins = sanitize_tier_c_plugins(payload.get("plugins") if isinstance(payload.get("plugins"), list) else ())
        manifest_map: dict[str, dict[str, Any]] = {}
        overrides_out: list[dict[str, Any]] = []
        for item in cleaned_plugins:
            pid = item["plugin_id"]
            manifest_map[pid] = item
            ov = self._plugin_overrides.setdefault((device_id, pid), {"enabled": True, "workspace_scope": "*", "approval_tier": "workspace"})
            overrides_out.append({"plugin_id": pid, **ov})
        self._plugin_manifests[device_id] = manifest_map
        self._last_device_meta[device_id] = self._snapshot_meta(conn)
        server_bundle = self._safe_server_bundle_manifest()
        ack_frame: dict[str, Any] = {
            "type": "hello_ack",
            "device_id": device_id,
            "policy_mode": conn.policy_mode,
            "plugins_count": len(manifest_map),
            "plugin_policies": overrides_out,
            "server_protocol_version": 2,
        }
        if server_bundle is not None:
            ack_frame["server_bundle"] = server_bundle
        await conn.send_json(ack_frame)
        await self.send_ping(device_id)
        for ev in list(self._hello_waiters.get(device_id) or ()):
            ev.set()
        return {**self._snapshot_meta(conn), "capabilities": list(conn.capabilities), "plugins_count": len(manifest_map)}

    def handle_roots_sync(self, device_id: int, payload: Mapping[str, Any]) -> dict[str, Any]:
        conn = self._connections.get(device_id)
        if conn is None:
            return {}
        conn.last_seen_at = utcnow()
        if "authorized_roots" in payload:
            conn.authorized_roots = clean_str_list(payload.get("authorized_roots"), max_items=64, max_len=260, scrub=True)
        if "managed_repos" in payload:
            conn.managed_repos = clean_str_list(payload.get("managed_repos"), max_items=100, max_len=200, scrub=True)
        if "policy_mode" in payload:
            raw_mode = str(payload.get("policy_mode") or "").strip().lower()
            if raw_mode in VALID_POLICY_MODES:
                conn.policy_mode = raw_mode  # type: ignore[assignment]
        self._last_device_meta[device_id] = self._snapshot_meta(conn)
        return {"policy_mode": conn.policy_mode, "authorized_roots": list(conn.authorized_roots), "managed_repos": list(conn.managed_repos)}

    def handle_plugins_sync(self, device_id: int, raw_plugins: Sequence[Mapping[str, Any]] | None) -> int:
        cleaned = sanitize_tier_c_plugins(raw_plugins)
        manifest_map: dict[str, dict[str, Any]] = {}
        for item in cleaned:
            pid = item["plugin_id"]
            manifest_map[pid] = item
            self._plugin_overrides.setdefault((device_id, pid), {"enabled": True, "workspace_scope": "*", "approval_tier": "workspace"})
        self._plugin_manifests[device_id] = manifest_map
        return len(manifest_map)

    def handle_rpc_frame(self, device_id: int, frame: Mapping[str, Any]) -> None:
        conn = self._connections.get(device_id)
        if conn is not None:
            conn.last_seen_at = utcnow()
        req_id = str(frame.get("request_id") or "")
        pending = self._pending_rpcs.get(req_id)
        if pending is None or pending.device_id != device_id:
            return
        ftype = str(frame.get("type") or "")
        if ftype == "rpc_progress":
            if pending.on_progress is not None:
                try:
                    prog = scrub_payload_secrets(frame.get("progress") or {})
                    pending.on_progress(prog if isinstance(prog, dict) else {"detail": prog})
                except Exception:
                    pass
            return
        self._pending_rpcs.pop(req_id, None)
        if pending.future.done():
            return
        if ftype == "rpc_error":
            err_code = str(frame.get("error_code") or "EDGE_RPC_ERROR")[:80]
            err_msg = str(scrub_payload_secrets(str(frame.get("message") or "本地边缘节点拒绝或执行失败。")[:1000]))
            pending.future.set_result({"ok": False, "status": "error", "error_code": err_code, "message": err_msg, "device_id": device_id, "transport": "wss"})
            return
        raw_result = scrub_payload_secrets(frame.get("result"))
        result_dict = raw_result if isinstance(raw_result, dict) else {"value": raw_result}
        pending.future.set_result({"ok": True, "status": "ok", "device_id": device_id, "transport": "wss", "result": result_dict})

    def _select_online_connection(self, *, workspace_id: int, device_id: int | None = None, repo_hint: str | None = None) -> EdgeWsConnection | None:
        if device_id is not None:
            conn = self._connections.get(device_id)
            return conn if conn is not None and conn.workspace_id == workspace_id else None
        candidates = [c for c in self._connections.values() if c.workspace_id == workspace_id]
        if not candidates:
            return None
        if repo_hint:
            needle = repo_hint.strip().lower()
            for conn in candidates:
                if any(needle in root.lower() for root in conn.authorized_roots) or any(
                    needle == r.lower() or needle in r.lower() for r in conn.managed_repos
                ):
                    return conn
        candidates.sort(key=lambda c: c.last_seen_at, reverse=True)
        return candidates[0]

    async def _wait_for_reconnected_hello(
        self,
        *,
        device_id: int,
        prev_conn_token: str,
        required_method: str | None = None,
        timeout_s: float = 35.0,
    ) -> EdgeWsConnection | None:
        deadline = time.monotonic() + max(0.5, timeout_s)
        ev = asyncio.Event()
        waiters = self._hello_waiters.setdefault(device_id, [])
        waiters.append(ev)
        try:
            while time.monotonic() < deadline:
                curr = self._connections.get(device_id)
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
                self._hello_waiters.pop(device_id, None)

    async def auto_upgrade_device_and_wait(
        self,
        *,
        workspace_id: int,
        device_id: int,
        required_method: str | None = None,
        force: bool = False,
        wait_reconnect_s: float = 35.0,
        on_progress: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        lock = self._upgrade_locks.setdefault(device_id, asyncio.Lock())
        async with lock:
            conn = self._connections.get(device_id)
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
            server_bundle = self._safe_server_bundle_manifest()
            upgrade_params: dict[str, Any] = {"force": force, "respawn": True}
            if server_bundle is not None:
                upgrade_params["server_bundle"] = server_bundle
            up_res = await self.dispatch_rpc(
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
            reconn = await self._wait_for_reconnected_hello(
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

    async def dispatch_rpc(
        self, *, workspace_id: int, method: RpcMethod, params: Mapping[str, Any] | None = None,
        device_id: int | None = None, timeout_ms: int | None = None,
        on_progress: Callable[[dict[str, Any]], Any] | None = None,
        _allow_auto_upgrade: bool = True,
    ) -> dict[str, Any]:
        if method not in VALID_RPC_METHODS:
            raise ValueError(f"Unsupported Edge WSS RPC method: {method!r}")
        payload_params = dict(params or {})
        conn = self._select_online_connection(workspace_id=workspace_id, device_id=device_id, repo_hint=str(payload_params.get("repo") or "") or None)
        if conn is None:
            return offline_error()
        if conn.rpc_methods and method not in conn.rpc_methods:
            if _allow_auto_upgrade and method != "self_upgrade" and "self_upgrade" in conn.rpc_methods:
                heal = await self.auto_upgrade_device_and_wait(
                    workspace_id=workspace_id,
                    device_id=conn.device_id,
                    required_method=method,
                    on_progress=on_progress,
                )
                if heal.get("ok"):
                    return await self.dispatch_rpc(
                        workspace_id=workspace_id,
                        method=method,
                        params=payload_params,
                        device_id=conn.device_id,
                        timeout_ms=timeout_ms,
                        on_progress=on_progress,
                        _allow_auto_upgrade=False,
                    )
                return heal
            return daemon_upgrade_required_error(method, conn.device_id)

        eff_ms = int(timeout_ms) if timeout_ms is not None else default_rpc_timeout_ms(method)
        plugin_ov = self._plugin_overrides.get((conn.device_id, str(payload_params.get("plugin_id") or "").strip())) if method == "call_local_plugin" else None
        if (
            method == "run_local_command"
            or conn.policy_mode == "ask"
            or payload_params.get("approval_tier") == "ask"
            or (plugin_ov is not None and plugin_ov.get("approval_tier") == "ask")
        ):
            eff_ms = max(eff_ms, (ASK_APPROVAL_TTL_SECONDS + 5) * 1000)

        request_id = f"rpc_{uuid4().hex[:16]}"
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_rpcs[request_id] = PendingRpc(request_id=request_id, conn_token=conn.conn_token, device_id=conn.device_id, future=fut, on_progress=on_progress)
        started = time.perf_counter()
        try:
            await conn.send_json({"type": "rpc_request", "request_id": request_id, "method": method, "params": payload_params, "timeout_ms": eff_ms})
        except Exception:
            self._pending_rpcs.pop(request_id, None)
            self.unregister_connection(conn.device_id, conn.conn_token)
            return offline_error()

        try:
            outcome = await asyncio.wait_for(fut, timeout=eff_ms / 1000.0)
            elapsed_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
            return {**outcome, "request_id": request_id, "elapsed_ms": elapsed_ms, "rtt_ms": conn.rtt_ms}
        except asyncio.TimeoutError:
            self._pending_rpcs.pop(request_id, None)
            return {"ok": False, "status": "error", "error_code": "EDGE_RPC_TIMEOUT", "request_id": request_id, "device_id": conn.device_id, "message": f"本地边缘节点响应超时（>{eff_ms}ms）。"}

    def register_ask_approval(self, device_id: int, payload: Mapping[str, Any]) -> PendingAskApproval | None:
        conn = self._connections.get(device_id)
        if conn is None:
            return None
        now = utcnow()
        approval_id = str(payload.get("approval_id") or f"appr_{uuid4().hex[:16]}").strip()[:80]
        ttl_s = max(5, min(int(payload.get("expires_in_s") or ASK_APPROVAL_TTL_SECONDS), 300))
        record = PendingAskApproval(
            approval_id=approval_id, workspace_id=conn.workspace_id, device_id=device_id, device_name=conn.device_name,
            action_kind=str(payload.get("action_kind") or "local_read")[:80],
            target_summary=str(scrub_payload_secrets(str(payload.get("target_summary") or "")[:400])),
            scope_key=str(scrub_payload_secrets(str(payload.get("scope_key") or "")[:240])),
            request_id=str(payload.get("request_id") or "")[:80] or None,
            created_at=now, expires_at=now + timedelta(seconds=ttl_s),
        )
        self._approvals[approval_id] = record
        return record

    def _sweep_expired_approvals(self, now: datetime | None = None) -> None:
        ref = now or utcnow()
        for appr in self._approvals.values():
            if appr.status == "pending" and appr.expires_at <= ref:
                appr.status = "expired"

    def list_pending_approvals(self, workspace_id: int) -> list[dict[str, Any]]:
        self._sweep_expired_approvals()
        items = [a.serialize() for a in self._approvals.values() if a.workspace_id == workspace_id and a.status == "pending"]
        items.sort(key=lambda x: x["created_at"], reverse=True)
        return items

    async def decide_approval(self, *, workspace_id: int, approval_id: str, decision: ApprovalDecision) -> dict[str, Any]:
        if decision not in VALID_APPROVAL_DECISIONS:
            raise HTTPException(status_code=422, detail={"code": "INVALID_APPROVAL_DECISION"})
        self._sweep_expired_approvals()
        record = self._approvals.get(approval_id)
        if record is None or record.workspace_id != workspace_id:
            raise HTTPException(status_code=404, detail={"code": "APPROVAL_NOT_FOUND", "message": "未找到对应的跨端审批请求。"})
        if record.status != "pending":
            raise HTTPException(status_code=409, detail={"code": "APPROVAL_ALREADY_RESOLVED", "message": f"该审批请求已处于 {record.status} 状态。"})
        conn = self._connections.get(record.device_id)
        if conn is None:
            record.status = "expired"
            raise HTTPException(status_code=409, detail=offline_error())
        record.decision = decision
        record.status = "approved" if decision == "allow_once" else "denied"
        await conn.send_json({"type": "ask_approval_decision", "approval_id": record.approval_id, "decision": decision})
        return {"ok": True, **record.serialize()}

    def list_device_plugins(self, *, device_id: int) -> list[dict[str, Any]]:
        manifests = self._plugin_manifests.get(device_id) or {}
        out: list[dict[str, Any]] = []
        for pid, item in sorted(manifests.items()):
            ov = self._plugin_overrides.get((device_id, pid)) or {"enabled": True, "workspace_scope": "*", "approval_tier": "workspace"}
            cloud_enabled, local_enabled = bool(ov.get("enabled", True)), bool(item.get("local_enabled", True))
            out.append({
                "plugin_id": pid, "name": item["name"], "version": item["version"], "description": item["description"],
                "local_enabled": local_enabled, "cloud_enabled": cloud_enabled, "enabled": bool(local_enabled and cloud_enabled),
                "workspace_scope": str(ov.get("workspace_scope") or "*"), "approval_tier": str(ov.get("approval_tier") or "workspace"),
                "tools": list(item.get("tools") or ()),
            })
        return out

    async def update_device_plugin_policy(
        self, *, device_id: int, plugin_id: str, enabled: bool | None = None,
        workspace_scope: str | None = None, approval_tier: ApprovalTier | None = None,
    ) -> dict[str, Any]:
        manifests = self._plugin_manifests.get(device_id) or {}
        if plugin_id not in manifests:
            raise HTTPException(status_code=404, detail={"code": "LOCAL_PLUGIN_NOT_FOUND", "message": f"设备 #{device_id} 未上报本地插件 {plugin_id!r}。"})
        ov = dict(self._plugin_overrides.get((device_id, plugin_id)) or {"enabled": True, "workspace_scope": "*", "approval_tier": "workspace"})
        if enabled is not None:
            ov["enabled"] = bool(enabled)
        if workspace_scope is not None:
            ov["workspace_scope"] = str(workspace_scope).strip()[:300] or "*"
        if approval_tier is not None:
            if approval_tier not in VALID_APPROVAL_TIERS:
                raise HTTPException(status_code=422, detail={"code": "INVALID_APPROVAL_TIER"})
            ov["approval_tier"] = approval_tier
        self._plugin_overrides[(device_id, plugin_id)] = ov

        conn = self._connections.get(device_id)
        if conn is not None:
            try:
                await conn.send_json({"type": "plugin_policy_update", "plugin_id": plugin_id, **ov})
            except Exception:
                pass
        return next(p for p in self.list_device_plugins(device_id=device_id) if p["plugin_id"] == plugin_id)

    def describe_workspace_local_plugins(self, workspace_id: int, *, query: str | None = None) -> list[dict[str, Any]]:
        q = (query or "").strip().lower()
        device_ids = {dev_id for dev_id, ws_id in self._device_workspaces.items() if ws_id == workspace_id} | {
            c.device_id for c in self._connections.values() if c.workspace_id == workspace_id
        }
        items: list[dict[str, Any]] = []
        for dev_id in sorted(device_ids):
            conn = self._connections.get(dev_id)
            for p in self.list_device_plugins(device_id=dev_id):
                if q:
                    hay = " ".join([p["plugin_id"], p["name"], p["description"], *(t["name"] + " " + t["description"] for t in p["tools"])]).lower()
                    if q not in hay:
                        continue
                items.append({"device_id": dev_id, "device_name": conn.device_name if conn is not None else f"Device #{dev_id}", "online": conn is not None, **p})
        return items

    async def invoke_workspace_local_plugin(
        self, *, workspace_id: int, plugin_id: str, tool_name: str,
        arguments: Mapping[str, Any] | None = None, device_id: int | None = None,
    ) -> dict[str, Any]:
        candidate_devices = [dev_id for dev_id, ws_id in self._device_workspaces.items() if ws_id == workspace_id and (device_id is None or dev_id == device_id)]
        matched_dev: int | None = None
        matched_plugin: dict[str, Any] | None = None
        for dev_id in candidate_devices:
            for p in self.list_device_plugins(device_id=dev_id):
                if p["plugin_id"] == plugin_id:
                    matched_dev, matched_plugin = dev_id, p
                    if self.is_connected(dev_id):
                        break
            if matched_dev is not None and self.is_connected(matched_dev):
                break
        if matched_plugin is None or matched_dev is None:
            if not self.has_live_connection(workspace_id):
                return offline_error()
            return {"ok": False, "status": "error", "error_code": "LOCAL_PLUGIN_NOT_FOUND", "message": f"未找到已同步的本地 Tier-C 插件：{plugin_id!r}。请先通过 describe_capabilities(scope='local_plugins') 查询。"}
        if not matched_plugin["enabled"]:
            return {"ok": False, "status": "error", "error_code": "LOCAL_PLUGIN_DISABLED", "plugin_id": plugin_id, "message": f"本地 Tier-C 插件 {plugin_id!r} 当前已被禁用。"}
        tool_names = {t["name"] for t in matched_plugin["tools"]}
        if tool_name not in tool_names:
            return {"ok": False, "status": "error", "error_code": "LOCAL_PLUGIN_TOOL_NOT_FOUND", "plugin_id": plugin_id, "available_tools": sorted(tool_names), "message": f"插件 {plugin_id!r} 未声明工具 {tool_name!r}（可用：{sorted(tool_names)}）。"}
        if not self.is_connected(matched_dev):
            return offline_error()
        rpc_out = await self.dispatch_rpc(
            workspace_id=workspace_id, device_id=matched_dev, method="call_local_plugin",
            params={"plugin_id": plugin_id, "tool_name": tool_name, "arguments": dict(arguments or {}), "approval_tier": matched_plugin["approval_tier"], "workspace_scope": matched_plugin["workspace_scope"]},
        )
        if not rpc_out.get("ok"):
            return rpc_out
        return {
            "ok": True, "status": "ok", "plugin_id": plugin_id, "tool_name": tool_name, "device_id": matched_dev,
            "transport": "wss", "approval_tier": matched_plugin["approval_tier"], "elapsed_ms": rpc_out.get("elapsed_ms", 0), "result": rpc_out.get("result"),
        }


_DEFAULT_EDGE_WS_HUB = EdgeWsHub()


def get_edge_ws_hub() -> EdgeWsHub:
    return _DEFAULT_EDGE_WS_HUB


__all__ = [
    "ASK_APPROVAL_TTL_SECONDS", "ApprovalDecision", "ApprovalTier", "EdgeWsConnection", "EdgeWsHub",
    "FORBIDDEN_PLUGIN_CODE_KEYS", "PendingAskApproval", "PolicyMode", "RpcMethod",
    "VALID_APPROVAL_DECISIONS", "VALID_APPROVAL_TIERS", "VALID_POLICY_MODES", "VALID_RPC_METHODS",
    "ensure_no_plugin_code_keys", "get_edge_ws_hub", "sanitize_tier_c_plugins",
]
