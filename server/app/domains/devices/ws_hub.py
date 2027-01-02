"""In-process Edge-Cloud Outbound WebSocket Hub (`/api/v1/devices/ws`)."""
from __future__ import annotations
import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from app.platform.runtime.source_policy import can_dispatch_source_rpc, requires_source_grant

from app.domains.devices.task_kinds import scrub_payload_secrets
from app.domains.devices.ws_approval_state import ApprovalStateStore
from app.domains.devices.ws_llm_dispatch import register_hub_with_llm_bridge, sanitize_edge_local_models
from app.domains.devices.ws_upgrade import (
    apply_hello_upgrade_meta as _apply_hello_upgrade_meta,
    auto_upgrade_device_and_wait as _auto_upgrade_device_and_wait,
    build_hello_ack_frame as _build_hello_ack_frame,
    reject_unsafe_legacy_hello as _reject_unsafe_legacy_hello,
)
from app.domains.devices.ws_protocol import (
    ASK_APPROVAL_TTL_SECONDS, FORBIDDEN_PLUGIN_CODE_KEYS, LEGACY_V1_RPC_METHODS, REMOTE_LOCAL_ONLY_METHODS,
    VALID_APPROVAL_DECISIONS, VALID_APPROVAL_TIERS, VALID_POLICY_MODES, VALID_RPC_METHODS,
    ApprovalDecision, ApprovalStatus, ApprovalTier, EdgeWsConnection, PendingAskApproval, PendingRpc,
    PolicyMode, RpcMethod, clean_str_list, daemon_upgrade_required_error,
    default_rpc_timeout_ms, ensure_no_plugin_code_keys, local_action_required_error, offline_error,
    sanitize_local_author_runners, sanitize_tier_c_plugins, send_rpc_cancel, snapshot_meta, utcnow,
)

class EdgeWsHub:
    """Central coordinator for outbound Edge Daemon WebSocket sessions & RPC dispatch."""

    def __init__(self) -> None:
        self._connections: dict[int, EdgeWsConnection] = {}
        self._device_epochs: dict[int, int] = {}
        self._last_device_meta: dict[int, dict[str, Any]] = {}
        self._plugin_manifests: dict[int, dict[str, dict[str, Any]]] = {}
        self._plugin_overrides: dict[tuple[int, str], dict[str, Any]] = {}
        self._device_workspaces: dict[int, int] = {}
        self._pending_rpcs: dict[str, PendingRpc] = {}
        self._approval_store = ApprovalStateStore()
        self._approvals = self._approval_store.records
        self._hello_waiters: dict[int, list[asyncio.Event]] = {}
        self._upgrade_locks: dict[int, asyncio.Lock] = {}

    def clear(self) -> None:
        for rpc in list(self._pending_rpcs.values()):
            if not rpc.future.done():
                rpc.future.set_result(offline_error())
        self._connections.clear()
        self._device_epochs.clear()
        self._last_device_meta.clear()
        self._plugin_manifests.clear()
        self._plugin_overrides.clear()
        self._device_workspaces.clear()
        self._pending_rpcs.clear()
        self._approval_store.clear()
        for ev in [e for evs in self._hello_waiters.values() for e in evs]:
            ev.set()
        self._hello_waiters.clear()
        self._upgrade_locks.clear()

    def is_connected(self, device_id: int, conn_token: str | None = None) -> bool:
        current = self._connections.get(device_id)
        return current is not None and (conn_token is None or current.conn_token == conn_token)

    def has_live_connection(self, workspace_id: int) -> bool:
        return any(c.workspace_id == workspace_id for c in self._connections.values())

    def connected_device_ids(self) -> list[int]:
        return list(self._connections.keys())

    def find_online_device_with_capability(
        self, *, workspace_id: int, capability: str, required_method: str | None = None
    ) -> EdgeWsConnection | None:
        matches = [
            c
            for c in self._connections.values()
            if c.workspace_id == workspace_id
            and capability in (c.capabilities or ())
            and (required_method is None or not c.rpc_methods or required_method in c.rpc_methods)
        ]
        if not matches:
            return None
        matches.sort(key=lambda c: c.last_seen_at, reverse=True)
        return matches[0]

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
            "local_author_runners": [r for c in conns for r in c.local_author_runners],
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

    def get_device_telemetry(self, device_id: int) -> dict[str, Any]:
        conn = self._connections.get(device_id)
        plugins_count = len(self._plugin_manifests.get(device_id) or {})
        if conn is not None:
            return {
                "online_wss": True, "transport": "wss", "rtt_ms": conn.rtt_ms if conn.rtt_ms is not None else 0,
                "plugins_count": plugins_count, **snapshot_meta(conn),
            }
        cached = self._last_device_meta.get(device_id) or {}
        return {
            "online_wss": False, "transport": "offline", "rtt_ms": None, "plugins_count": plugins_count,
            "policy_mode": str(cached.get("policy_mode") or "workspace"),
            "authorized_roots": list(cached.get("authorized_roots") or ()),
            "managed_repos": list(cached.get("managed_repos") or ()),
            "protocol_version": int(cached.get("protocol_version") or 1),
            "rpc_methods": list(cached.get("rpc_methods") or ()),
            "cli_fingerprint": str(cached.get("cli_fingerprint") or ""),
            "combined_fingerprint": str(cached.get("combined_fingerprint") or ""),
            "auto_upgrade_enabled": False,
        }

    async def register_connection(
        self, *, device_id: int, workspace_id: int, account_id: int | None, device_name: str,
        capabilities: Sequence[str] = (), send_json: Callable[[dict[str, Any]], Awaitable[None]],
        close_ws: Callable[[int, str], Awaitable[None]],
    ) -> EdgeWsConnection:
        prev = self._connections.get(device_id)
        cached = self._last_device_meta.get(device_id) or {}
        next_epoch = self._device_epochs.get(device_id, 0) + 1
        self._device_epochs[device_id] = next_epoch
        conn = EdgeWsConnection(
            conn_token=f"ws_{uuid4().hex[:16]}", device_id=device_id, workspace_id=workspace_id,
            account_id=account_id, device_name=device_name, send_json=send_json, close_ws=close_ws,
            connection_epoch=next_epoch,
            policy_mode=cached.get("policy_mode") if cached.get("policy_mode") in VALID_POLICY_MODES else "workspace",
            authorized_roots=list(cached.get("authorized_roots") or ()),
            capabilities=[str(c) for c in capabilities if c],
            protocol_version=int(cached.get("protocol_version") or 1),
            rpc_methods=list(cached.get("rpc_methods") or ()),
            managed_repos=list(cached.get("managed_repos") or ()),
        )
        self._connections[device_id] = conn
        self._device_workspaces[device_id] = workspace_id
        # Publish first. A third concurrent reconnect must supersede this one.
        if prev is not None:
            self._fail_inflight_for_token(prev.conn_token, "Superseded by newer daemon WebSocket connection.")
            self._approval_store.invalidate_for_disconnect(device_id=device_id, connection_epoch=prev.connection_epoch, conn_token=prev.conn_token)
            try:
                await prev.close_ws(1012, "Replaced by newer connection")
            except Exception:
                pass
        return conn

    def _fail_inflight_for_token(self, conn_token: str, reason: str) -> None:
        for req_id, pending in list(self._pending_rpcs.items()):
            if pending.conn_token == conn_token:
                self._pending_rpcs.pop(req_id, None)
                if not pending.future.done():
                    pending.future.set_result(offline_error(reason))

    def unregister_connection(self, device_id: int, conn_token: str) -> bool:
        curr = self._connections.get(device_id)
        if curr is None or curr.conn_token != conn_token:
            self._approval_store.invalidate_for_disconnect(device_id=device_id, conn_token=conn_token)
            return False
        self._connections.pop(device_id, None)
        self._last_device_meta[device_id] = snapshot_meta(curr)
        self._fail_inflight_for_token(conn_token, "电脑已断开连接，本次请求的结果未知。")
        self._approval_store.invalidate_for_disconnect(device_id=device_id, connection_epoch=curr.connection_epoch, conn_token=conn_token)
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
        rejected = await _reject_unsafe_legacy_hello(self, conn, payload)
        if rejected is not None:
            return rejected
        conn.last_seen_at = utcnow()
        raw_mode = str(payload.get("policy_mode") or "workspace").strip().lower()
        conn.policy_mode = raw_mode if raw_mode in VALID_POLICY_MODES else "workspace"  # type: ignore[assignment]
        conn.authorized_roots = clean_str_list(payload.get("authorized_roots"), max_items=64, max_len=260, scrub=True)
        conn.managed_repos = clean_str_list(payload.get("managed_repos"), max_items=100, max_len=200, scrub=True)
        raw_pv = payload.get("protocol_version")
        conn.protocol_version = max(1, int(raw_pv)) if isinstance(raw_pv, int) and not isinstance(raw_pv, bool) else 1
        raw_methods = payload.get("rpc_methods")
        if isinstance(raw_methods, list):
            conn.rpc_methods = [m for m in clean_str_list(raw_methods, max_items=64, max_len=80, scrub=False) if m in VALID_RPC_METHODS and m not in REMOTE_LOCAL_ONLY_METHODS]
        else:
            conn.rpc_methods = list(LEGACY_V1_RPC_METHODS)
        _apply_hello_upgrade_meta(conn, payload)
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
        if isinstance(payload.get("local_models"), list):
            conn.local_models = sanitize_edge_local_models(payload.get("local_models"), device_id=device_id, device_name=conn.device_name)
        conn.local_author_runners = sanitize_local_author_runners(payload.get("local_author_runners"))
        self._last_device_meta[device_id] = snapshot_meta(conn)
        ack_frame = _build_hello_ack_frame(device_id=device_id, policy_mode=conn.policy_mode, plugins_count=len(manifest_map), plugin_policies=overrides_out)
        ack_frame["connection_epoch"] = conn.connection_epoch
        await conn.send_json(ack_frame)
        await self.send_ping(device_id)
        for ev in list(self._hello_waiters.get(device_id) or ()):
            ev.set()
        return {**snapshot_meta(conn), "capabilities": list(conn.capabilities), "plugins_count": len(manifest_map)}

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
        self._last_device_meta[device_id] = snapshot_meta(conn)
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

    def handle_models_sync(self, device_id: int, raw_models: Sequence[Mapping[str, Any]] | None) -> int:
        conn = self._connections.get(device_id)
        if conn is None:
            return 0
        conn.last_seen_at = utcnow()
        conn.local_models = sanitize_edge_local_models(raw_models, device_id=device_id, device_name=conn.device_name)
        return len(conn.local_models)

    def handle_rpc_frame(self, device_id: int, frame: Mapping[str, Any]) -> None:
        conn = self._connections.get(device_id)
        if conn is not None:
            conn.last_seen_at = utcnow()
        req_id = str(frame.get("request_id") or "")
        pending = self._pending_rpcs.get(req_id)
        if (pending is None or pending.device_id != device_id or conn is None
                or pending.conn_token != conn.conn_token or pending.connection_epoch != conn.connection_epoch):
            return
        raw_epoch = frame.get("connection_epoch")
        if raw_epoch is not None and (isinstance(raw_epoch, bool) or raw_epoch != conn.connection_epoch):
            return
        ftype = str(frame.get("type") or "")
        if ftype == "rpc_stream":
            if pending.on_stream is not None:
                try:
                    delta = frame.get("delta")
                    pending.on_stream(delta if isinstance(delta, dict) else {})
                except Exception:
                    pass
            return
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
        self._approval_store.mark_executed(conn, request_id=req_id)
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

    async def auto_upgrade_device_and_wait(
        self, *, workspace_id: int, device_id: int, required_method: str | None = None,
        force: bool = False, wait_reconnect_s: float = 35.0,
        on_progress: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        return await _auto_upgrade_device_and_wait(
            self, workspace_id=workspace_id, device_id=device_id, required_method=required_method,
            force=force, wait_reconnect_s=wait_reconnect_s, on_progress=on_progress,
        )

    async def dispatch_rpc(
        self, *, workspace_id: int, method: RpcMethod, params: Mapping[str, Any] | None = None,
        device_id: int | None = None, timeout_ms: int | None = None,
        on_progress: Callable[[dict[str, Any]], Any] | None = None, _allow_auto_upgrade: bool = True,
        allow_cloud_source_opt_in: bool | None = None,
    ) -> dict[str, Any]:
        if not can_dispatch_source_rpc(method, params or {}, allow_cloud_opt_in=allow_cloud_source_opt_in):
            return {"ok": False, "status": "error", "error_code": "SOURCE_ANALYSIS_LOCAL_ONLY", "message": "Cloud accepts evidence cards only; source-bearing RPC requires a self-hosted session or explicit workspace opt-in."}
        if method == "call_local_plugin":
            return {"ok": False, "status": "error", "error_code": "FEATURE_FROZEN", "message": "Tier-C dynamic execution is frozen."}
        if method in REMOTE_LOCAL_ONLY_METHODS:
            return local_action_required_error()
        if method not in VALID_RPC_METHODS:
            raise ValueError(f"Unsupported Edge WSS RPC method: {method!r}")
        payload_params = dict(params or {})
        conn = self._select_online_connection(workspace_id=workspace_id, device_id=device_id, repo_hint=str(payload_params.get("repo") or "") or None)
        if conn is None:
            return offline_error()
        if (requires_source_grant(method, payload_params) and "source_disclosure_v1" not in conn.capabilities) or (conn.rpc_methods and method not in conn.rpc_methods):
            return daemon_upgrade_required_error(method, conn.device_id)

        eff_ms = int(timeout_ms) if timeout_ms is not None else default_rpc_timeout_ms(method)
        if method == "run_local_command" or conn.policy_mode == "ask" or payload_params.get("approval_tier") == "ask":
            eff_ms = max(eff_ms, (ASK_APPROVAL_TTL_SECONDS + 5) * 1000)

        request_id = f"rpc_{uuid4().hex[:16]}"
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_rpcs[request_id] = PendingRpc(
            request_id=request_id, conn_token=conn.conn_token, device_id=conn.device_id,
            future=fut, connection_epoch=conn.connection_epoch, on_progress=on_progress,
        )
        started = time.perf_counter()
        try:
            await conn.send_json({
                "type": "rpc_request", "request_id": request_id, "method": method,
                "params": payload_params, "timeout_ms": eff_ms, "connection_epoch": conn.connection_epoch,
            })
        except asyncio.CancelledError:
            self._pending_rpcs.pop(request_id, None)
            raise
        except Exception:
            self._pending_rpcs.pop(request_id, None)
            self.unregister_connection(conn.device_id, conn.conn_token)
            return offline_error()

        try:
            outcome = await asyncio.wait_for(fut, timeout=eff_ms / 1000.0)
            elapsed_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
            return {**outcome, "request_id": request_id, "elapsed_ms": elapsed_ms, "rtt_ms": conn.rtt_ms}
        except asyncio.CancelledError:
            await send_rpc_cancel(conn, request_id)
            raise
        except asyncio.TimeoutError:
            await send_rpc_cancel(conn, request_id)
            from app.domains.devices.ws_telemetry import schedule_edge_diagnostic
            schedule_edge_diagnostic(workspace_id=workspace_id, device_id=conn.device_id, method=str(method), error_code="EDGE_RPC_TIMEOUT", message=f"RPC {method} 超时 >{eff_ms}ms", elapsed_ms=eff_ms)
            return {"ok": False, "status": "error", "error_code": "EDGE_RPC_TIMEOUT", "request_id": request_id, "device_id": conn.device_id, "message": f"本地边缘节点响应超时（>{eff_ms}ms）。"}
        finally:
            self._pending_rpcs.pop(request_id, None)

    def register_ask_approval(self, device_id: int, payload: Mapping[str, Any]) -> PendingAskApproval | None:
        conn = self._connections.get(device_id)
        return None if conn is None else self._approval_store.register(conn, payload, pending_rpcs=self._pending_rpcs)

    def _sweep_expired_approvals(self, now: datetime | None = None) -> None:
        self._approval_store.sweep_expired(now=now, active_connections=self._connections)

    def list_pending_approvals(self, workspace_id: int) -> list[dict[str, Any]]:
        return self._approval_store.list_pending(workspace_id, active_connections=self._connections)

    def get_approval(self, *, workspace_id: int, approval_id: str) -> dict[str, Any] | None:
        rec = self._approval_store.get_record(workspace_id=workspace_id, approval_id=approval_id)
        return rec.serialize() if rec is not None else None

    def handle_approval_ack(self, device_id: int, payload: Mapping[str, Any]) -> PendingAskApproval | None:
        conn = self._connections.get(device_id)
        if conn is None:
            return None
        conn.last_seen_at = utcnow()
        return self._approval_store.handle_ack(conn, payload)

    def handle_approval_executed(self, device_id: int, payload: Mapping[str, Any]) -> list[PendingAskApproval]:
        conn = self._connections.get(device_id)
        if conn is None:
            return []
        conn.last_seen_at = utcnow()
        return self._approval_store.handle_executed(conn, payload)

    async def decide_approval(self, *, workspace_id: int, approval_id: str, decision: ApprovalDecision) -> dict[str, Any]:
        return await self._approval_store.decide(
            workspace_id=workspace_id, approval_id=approval_id, decision=decision, active_connections=self._connections,
            on_send_failure=lambda failed_conn: self.unregister_connection(failed_conn.device_id, failed_conn.conn_token),
        )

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

_DEFAULT_EDGE_WS_HUB = EdgeWsHub()
register_hub_with_llm_bridge(_DEFAULT_EDGE_WS_HUB)


def get_edge_ws_hub() -> EdgeWsHub:
    return _DEFAULT_EDGE_WS_HUB


__all__ = [
    "ASK_APPROVAL_TTL_SECONDS", "ApprovalDecision", "ApprovalStatus", "ApprovalTier", "EdgeWsConnection", "EdgeWsHub",
    "FORBIDDEN_PLUGIN_CODE_KEYS", "PendingAskApproval", "PolicyMode", "RpcMethod",
    "VALID_APPROVAL_DECISIONS", "VALID_APPROVAL_TIERS", "VALID_POLICY_MODES", "VALID_RPC_METHODS",
    "ensure_no_plugin_code_keys", "get_edge_ws_hub", "sanitize_tier_c_plugins",
]
