"""Persistent Outbound Full-Duplex Edge WebSocket Daemon (`interviewbuddy daemon ...`).

Connects to `/api/v1/devices/ws` using `Bearer ib_dev_...` / `ibd_...` token with exponential
backoff reconnect, 0 idle HTTP polling, live `ping`/`pong` RTT tracking, local `ask/workspace/global`
policy enforcement + hardcoded physical privacy blocklist, cross-device `Ask` approval bridge,
and Tier-C zero-cloud local plugin execution.
"""
from __future__ import annotations

import asyncio
import ctypes
import inspect
import json
import logging
import os
import random
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import websockets
from codekit import LocalRepoSourceProvider, build_fast_card
from codekit.authorship import analyze_git_authorship
from codekit.exec_readonly import run_readonly_command, validate_readonly_argv
from codekit.git_fetch import (
    GitFetchError,
    GitFetchLimitError,
    GitFetchPolicyError,
    hardened_archive_fetch,
    hardened_git_clone,
)
from codekit.indexer import RepoStructuralIndex

from interviewbuddy_cli import device_agent
from interviewbuddy_cli.auth_ladder import resolve_git_auth
from interviewbuddy_cli.device_agent import DeviceAgentWorker, _safe_clone_slug
from interviewbuddy_cli.grill import run_research
from interviewbuddy_cli.host_policy import evaluate_host_policy
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_policy import (
    MANAGED_REPOS_DIR_NAME,
    _normalize_git_repo_identity,
    evaluate_edge_path_access,
    evaluate_task_policy,
    get_policy_mode,
    get_policy_status,
    list_managed_repos,
    match_local_repo_for_url,
)
from interviewbuddy_cli.local_agent import LocalLlmCaller, run_local_troubleshoot_agent
from interviewbuddy_cli.local_agent_tools import LocalAgentContext, execute_local_tool
from interviewbuddy_cli.plugin_host import LocalPluginError, LocalPluginHost
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    PrivacyBlocklistError,
    check_privacy_blocklist,
    scan_arguments_for_blocked_paths,
    scrub_outbound_payload,
)
from interviewbuddy_cli.runtime_upgrade import (
    PROCESS_BUNDLE_FINGERPRINTS,
    PROCESS_COMBINED_FINGERPRINT,
    check_disk_code_drift,
    compute_installed_bundle_fingerprints,
    is_auto_upgrade_enabled,
    perform_same_origin_self_upgrade,
    spawn_detached_daemon_process,
)
from interviewbuddy_cli.state_db import ensure_ib_layout, load_config, load_device_policy

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 2
SUPPORTED_RPC_METHODS: frozenset[str] = frozenset(
    {
        "call_local_plugin",
        "deep_research",
        "fast_search",
        "git_forensics",
        "list_tree",
        "local_agent_run",
        "local_diagnose",
        "local_repair",
        "read_skeletons",
        "read_slices",
        "read_symbol_slice",
        "repo_resolve_or_fetch",
        "run_local_command",
        "run_readonly_command",
        "sandbox_run",
        "search_text",
        "self_upgrade",
    }
)
_CLONE_SLUG_HASH_RE = re.compile(r"-[0-9a-fA-F]{10}$")
_MAX_SLICE_LINES = 150
_MAX_SLICES_PER_CALL = 12
_MAX_FILE_READ_BYTES = 2_000_000


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def derive_ws_url(server_url: str) -> str:
    cleaned = server_url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    base_path = parsed.path.rstrip("/")
    ws_path = f"{base_path}/api/v1/devices/ws" if not base_path.endswith("/devices/ws") else base_path
    return urlunsplit((ws_scheme, parsed.netloc, ws_path, "", ""))


def _is_loopback_ws_url(ws_url: str) -> bool:
    host = (urlsplit(ws_url).hostname or "").strip().lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _ws_connect_extra_kwargs(ws_url: str) -> dict[str, Any]:
    params = inspect.signature(websockets.connect).parameters
    if "proxy" in params and (_is_loopback_ws_url(ws_url) or os.environ.get("IB_WS_DIRECT") == "1"):
        return {"proxy": None}
    return {}


def _is_pid_running(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32
            process_query_limited_information = 0x1000
            still_active = 259
            handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == still_active
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def write_daemon_state(ib_home: Path, state: Mapping[str, Any]) -> Path:
    target = ib_home / "daemon.json"
    target.write_text(json.dumps(dict(state), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def read_daemon_state(ib_home: Path) -> dict[str, Any]:
    target = ib_home / "daemon.json"
    if not target.is_file():
        return {"running": False, "status": "stopped", "pid": None, "transport": "offline"}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"running": False, "status": "stopped", "pid": None, "transport": "offline"}
    except (OSError, ValueError):
        return {"running": False, "status": "stopped", "pid": None, "transport": "offline"}
    pid = data.get("pid")
    alive = _is_pid_running(int(pid)) if isinstance(pid, int) else False
    if not alive and data.get("status") == "running":
        data["status"] = "stopped"
        data["transport"] = "offline"
    data["running"] = alive
    return data


class EdgeDaemonWsClient:
    """Async outbound WebSocket client executing local Edge RPCs under host privacy guards."""

    def __init__(
        self,
        *,
        ib_home: Path | str | None = None,
        server_url: str | None = None,
        device_token: str | None = None,
        home_dir: Path | None = None,
        ask_timeout_seconds: float = 60.0,
        reconnect_base_seconds: float = 0.25,
        reconnect_max_seconds: float = 15.0,
        enable_offline_drain: bool = True,
        enable_auto_upgrade: bool | None = None,
        respawn_fn: Callable[[Path], dict[str, Any]] | None = None,
        upgrade_http_client: Any = None,
        upgrade_pip_installer: Callable[[Path, Path], dict[str, Any]] | None = None,
        local_agent_llm_caller: LocalLlmCaller | None = None,
    ) -> None:
        self.ib_home = ensure_ib_layout(ib_home)
        cfg = load_config(self.ib_home)
        self.server_url = (server_url or str(cfg.get("server_url") or "http://127.0.0.1:8000")).rstrip("/")
        self.ws_url = derive_ws_url(self.server_url)
        kc = KeychainStore(fallback_path=self.ib_home / ".credentials")
        self.device_token = (device_token or kc.get_secret("device_token") or "").strip()
        if not self.device_token:
            raise RuntimeError("Device is not paired (`device_token` missing). Run `interviewbuddy pair <code>`.")
        self.device_id = cfg.get("device_id")
        self.home_dir = home_dir
        self.ask_timeout_seconds = ask_timeout_seconds
        self.reconnect_base_seconds = reconnect_base_seconds
        self.reconnect_max_seconds = reconnect_max_seconds
        self.enable_offline_drain = bool(enable_offline_drain)
        self._auto_upgrade_override = enable_auto_upgrade
        self._respawn_fn = respawn_fn
        self._upgrade_http_client = upgrade_http_client
        self._upgrade_pip_installer = upgrade_pip_installer
        self._local_agent_llm_caller = local_agent_llm_caller
        self._process_started_at = _utc_iso()
        self.plugin_host = LocalPluginHost(self.ib_home, home_dir=self.home_dir)

        self._ws: Any = None
        self._send_lock = asyncio.Lock()
        self._drain_lock = asyncio.Lock()
        self._upgrade_lock = asyncio.Lock()
        self._drain_task: asyncio.Task[Any] | None = None
        self._drain_pending = False
        self._respawn_scheduled = False
        self._connected_event = asyncio.Event()
        self._hello_ack_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._pending_approvals: dict[str, asyncio.Future[str]] = {}
        self._cloud_plugin_policies: dict[str, dict[str, Any]] = {}
        self._index_cache: dict[str, tuple[float, RepoStructuralIndex]] = {}
        self._active_tasks: set[asyncio.Task[Any]] = set()

    def _is_auto_upgrade_active(self) -> bool:
        if self._auto_upgrade_override is not None:
            return bool(self._auto_upgrade_override)
        return is_auto_upgrade_enabled(self.ib_home)

    @property
    def is_connected(self) -> bool:
        return self._connected_event.is_set()

    async def wait_until_ready(self, timeout: float = 10.0) -> None:
        await asyncio.wait_for(self._hello_ack_event.wait(), timeout=timeout)

    def request_stop(self) -> None:
        self._stop_event.set()

    async def close(self) -> None:
        self._stop_event.set()
        if self._drain_task is not None and not self._drain_task.done():
            self._drain_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._drain_task
        self._drain_task = None
        ws = self._ws
        if ws is not None:
            with suppress(Exception):
                await ws.close()
        for idx_ts_pair in self._index_cache.values():
            with suppress(Exception):
                idx_ts_pair[1].close()
        self._index_cache.clear()

    async def _send_json(self, payload: Mapping[str, Any]) -> None:
        ws = self._ws
        if ws is None:
            raise RuntimeError("WebSocket is not connected")
        async with self._send_lock:
            await ws.send(json.dumps(dict(payload), ensure_ascii=False))

    def _build_hello_frame(self) -> dict[str, Any]:
        pol_status = get_policy_status(self.ib_home)
        roots = [f"{r['alias']}:{Path(r['path']).name}" for r in pol_status["authorized_roots"]]
        managed = [r["alias"] for r in list_managed_repos(self.ib_home, home_dir=self.home_dir)]
        return {
            "type": "hello",
            "protocol_version": PROTOCOL_VERSION,
            "rpc_methods": sorted(SUPPORTED_RPC_METHODS),
            "cli_fingerprint": PROCESS_BUNDLE_FINGERPRINTS["cli_fingerprint"],
            "codekit_fingerprint": PROCESS_BUNDLE_FINGERPRINTS["codekit_fingerprint"],
            "combined_fingerprint": PROCESS_COMBINED_FINGERPRINT,
            "auto_upgrade": self._is_auto_upgrade_active(),
            "policy_mode": pol_status["policy_mode"],
            "authorized_roots": roots,
            "managed_repos": managed,
            "capabilities": [
                "codekit",
                "git",
                "wss",
                "local_plugins",
                "heterogeneous_docs",
                "readonly_exec",
                "local_agent",
                "self_upgrade",
            ],
            "plugins": self.plugin_host.export_public_manifests(),
        }

    async def _send_roots_sync(self) -> None:
        if self._ws is None:
            return
        pol_status = get_policy_status(self.ib_home)
        roots = [f"{r['alias']}:{Path(r['path']).name}" for r in pol_status["authorized_roots"]]
        managed = [r["alias"] for r in list_managed_repos(self.ib_home, home_dir=self.home_dir)]
        await self._send_json(
            {
                "type": "roots_sync",
                "policy_mode": pol_status["policy_mode"],
                "authorized_roots": roots,
                "managed_repos": managed,
            }
        )

    async def _send_progress(self, request_id: str, progress: Mapping[str, Any]) -> None:
        if self._ws is None:
            return
        with suppress(Exception):
            await self._send_json(
                {
                    "type": "rpc_progress",
                    "request_id": request_id,
                    "progress": scrub_outbound_payload(dict(progress)),
                }
            )

    def _schedule_offline_drain(self) -> asyncio.Task[Any] | None:
        if not self.enable_offline_drain:
            return None
        if self._drain_task is not None and not self._drain_task.done():
            self._drain_pending = True
            return self._drain_task
        task = asyncio.create_task(self._drain_offline_mailbox_tasks())
        self._drain_task = task
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return task

    async def _drain_offline_mailbox_tasks(self) -> int:
        if not self.enable_offline_drain:
            return 0
        total_drained = 0
        batch_size = 10
        async with self._drain_lock:
            while not self._stop_event.is_set():
                self._drain_pending = False

                def _poll_batch() -> int:
                    worker = DeviceAgentWorker(
                        ib_home=self.ib_home,
                        server_url=self.server_url,
                        device_token=self.device_token,
                    )
                    drained = 0
                    try:
                        for _ in range(batch_size):
                            if self._stop_event.is_set():
                                break
                            if not worker.poll_once(wait=0):
                                break
                            drained += 1
                    finally:
                        with suppress(Exception):
                            worker.close()
                    return drained

                try:
                    batch = await asyncio.to_thread(_poll_batch)
                    total_drained += batch
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("Offline mailbox auto-drain skipped/failed: %s", exc)
                    break

                if batch < batch_size and not self._drain_pending:
                    break
        return total_drained

    async def sync_plugins(self) -> None:
        if self._ws is not None:
            await self._send_json({"type": "plugins_sync", "plugins": self.plugin_host.export_public_manifests()})

    async def run_once(self) -> dict[str, Any]:
        """Connect, complete `hello` -> `hello_ack` + initial `ping`/`pong`, and disconnect cleanly."""
        headers = {"Authorization": f"Bearer {self.device_token}"}
        async with websockets.connect(
            self.ws_url,
            additional_headers=headers,
            open_timeout=10.0,
            **_ws_connect_extra_kwargs(self.ws_url),
        ) as ws:
            self._ws = ws
            self._connected_event.set()
            await self._send_json(self._build_hello_frame())
            self._prewarm_authorized_indexes()
            ack: dict[str, Any] = {}
            deadline = time.monotonic() + 8.0
            got_pong = False
            await self._send_json({"type": "ping", "nonce": "init", "ts_ms": int(time.time() * 1000)})
            while time.monotonic() < deadline and (not ack or not got_pong):
                raw = await asyncio.wait_for(ws.recv(), timeout=max(0.5, deadline - time.monotonic()))
                msg = json.loads(raw)
                mtype = msg.get("type")
                if mtype == "ping":
                    await self._send_json({"type": "pong", "nonce": msg.get("nonce"), "ts_ms": msg.get("ts_ms")})
                elif mtype == "pong":
                    got_pong = True
                elif mtype == "hello_ack":
                    ack = msg
                    self._hello_ack_event.set()
                elif mtype == "error":
                    raise RuntimeError(f"{msg.get('error_code')}: {msg.get('message')}")
            return ack

    async def run_forever(self) -> None:
        """Maintain persistent outbound WebSocket tunnel with exponential backoff auto-reconnect."""
        attempt = 0
        last_err_msg: str | None = None
        self._stop_event.clear()
        while not self._stop_event.is_set():
            try:
                await self._connect_and_serve()
                attempt = 0
                last_err_msg = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_err_msg = f"{type(exc).__name__}: {str(exc)[:220]}"
            finally:
                self._connected_event.clear()
                self._hello_ack_event.clear()
                self._ws = None
                for fut in list(self._pending_approvals.values()):
                    if not fut.done():
                        fut.set_result("deny")
                self._pending_approvals.clear()

            if self._stop_event.is_set():
                break
            delay = min(self.reconnect_max_seconds, self.reconnect_base_seconds * (2 ** min(attempt, 6)))
            jitter = delay * random.uniform(0.0, 0.2)
            attempt += 1
            write_daemon_state(
                self.ib_home,
                {
                    "pid": os.getpid(),
                    "status": "reconnecting",
                    "transport": "offline",
                    "server_url": self.server_url,
                    "ws_url": self.ws_url,
                    "last_error": last_err_msg,
                    "updated_at": _utc_iso(),
                },
            )
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay + jitter)

        write_daemon_state(
            self.ib_home,
            {
                "pid": os.getpid(),
                "status": "stopped",
                "transport": "offline",
                "server_url": self.server_url,
                "ws_url": self.ws_url,
                "updated_at": _utc_iso(),
            },
        )

    async def _connect_and_serve(self) -> None:
        headers = {"Authorization": f"Bearer {self.device_token}"}
        async with websockets.connect(
            self.ws_url,
            additional_headers=headers,
            open_timeout=10.0,
            ping_interval=20.0,
            ping_timeout=20.0,
            **_ws_connect_extra_kwargs(self.ws_url),
        ) as ws:
            self._ws = ws
            self._connected_event.set()
            pol = get_policy_status(self.ib_home)
            now_iso = _utc_iso()
            write_daemon_state(
                self.ib_home,
                {
                    "pid": os.getpid(),
                    "status": "running",
                    "transport": "wss",
                    "protocol_version": PROTOCOL_VERSION,
                    "code_fingerprint": PROCESS_COMBINED_FINGERPRINT,
                    "auto_upgrade": self._is_auto_upgrade_active(),
                    "server_url": self.server_url,
                    "ws_url": self.ws_url,
                    "policy_mode": pol["policy_mode"],
                    "plugins_count": len(self.plugin_host.list_plugins()),
                    "process_started_at": self._process_started_at,
                    "started_at": self._process_started_at,
                    "connected_at": now_iso,
                    "updated_at": now_iso,
                },
            )
            await self._send_json(self._build_hello_frame())
            self._prewarm_authorized_indexes()

            stop_waiter = asyncio.create_task(self._stop_event.wait())
            try:
                while not self._stop_event.is_set():
                    recv_task = asyncio.create_task(ws.recv())
                    done, _ = await asyncio.wait(
                        {recv_task, stop_waiter},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if stop_waiter in done:
                        recv_task.cancel()
                        with suppress(asyncio.CancelledError, Exception):
                            await recv_task
                        break
                    raw_msg = recv_task.result()
                    if isinstance(raw_msg, bytes):
                        raw_msg = raw_msg.decode("utf-8", errors="replace")
                    msg = json.loads(raw_msg)
                    if not isinstance(msg, dict):
                        continue
                    await self._dispatch_incoming_frame(msg)
            finally:
                stop_waiter.cancel()
                with suppress(asyncio.CancelledError):
                    await stop_waiter

    async def _dispatch_incoming_frame(self, msg: dict[str, Any]) -> None:
        mtype = str(msg.get("type") or "")
        if mtype == "ping":
            await self._send_json({"type": "pong", "nonce": msg.get("nonce"), "ts_ms": msg.get("ts_ms")})
            return
        if mtype == "hello_ack":
            for p_ov in msg.get("plugin_policies") or ():
                if isinstance(p_ov, dict) and p_ov.get("plugin_id"):
                    self._cloud_plugin_policies[str(p_ov["plugin_id"])] = dict(p_ov)
            self._hello_ack_event.set()
            self._schedule_offline_drain()
            self._schedule_handshake_self_heal(msg)
            return
        if mtype == "drain_tasks":
            self._schedule_offline_drain()
            return
        if mtype == "plugin_policy_update":
            pid = str(msg.get("plugin_id") or "")
            if pid:
                self._cloud_plugin_policies[pid] = dict(msg)
            return
        if mtype == "ask_approval_decision":
            appr_id = str(msg.get("approval_id") or "")
            decision = str(msg.get("decision") or "deny")
            fut = self._pending_approvals.pop(appr_id, None)
            if fut is not None and not fut.done():
                fut.set_result(decision)
            return
        if mtype == "rpc_request":
            task = asyncio.create_task(self._handle_rpc_request(msg))
            self._active_tasks.add(task)
            task.add_done_callback(self._active_tasks.discard)

    async def _await_cross_device_ask_approval(
        self,
        *,
        request_id: str,
        action_kind: str,
        target_summary: str,
        scope_key: str,
    ) -> tuple[bool, str | None]:
        approval_id = f"appr_{uuid4().hex[:14]}"
        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._pending_approvals[approval_id] = fut
        try:
            await self._send_json(
                {
                    "type": "ask_approval_request",
                    "approval_id": approval_id,
                    "device_id": self.device_id,
                    "request_id": request_id,
                    "action_kind": action_kind,
                    "target_summary": scrub_outbound_payload(target_summary)[:320],
                    "scope_key": scrub_outbound_payload(scope_key)[:200],
                    "expires_in_s": int(self.ask_timeout_seconds),
                }
            )
            decision = await asyncio.wait_for(fut, timeout=self.ask_timeout_seconds)
            if decision == "allow_once":
                return True, None
            return False, "USER_DENIED_LOCAL_READ"
        except asyncio.TimeoutError:
            return False, "APPROVAL_TIMEOUT"
        finally:
            self._pending_approvals.pop(approval_id, None)

    def _prewarm_authorized_indexes(self) -> None:
        pol = get_policy_status(self.ib_home)
        for item in (pol.get("authorized_roots") or ())[:8]:
            raw_p = str(item.get("path") or "")
            if raw_p:
                root = Path(raw_p)
                if root.is_dir() and check_privacy_blocklist(root, home_dir=self.home_dir).allowed:
                    with suppress(Exception):
                        self._get_or_build_repo_index(root)

    def _get_or_build_repo_index(self, repo_root: Path) -> RepoStructuralIndex:
        key = str(repo_root)
        now = time.monotonic()
        cached = self._index_cache.get(key)
        if cached is not None:
            if (now - cached[0]) >= 5.0:
                cached[1].update_incremental(repo_root, target_sha="working-tree")
                self._index_cache[key] = (now, cached[1])
            return cached[1]
        db_file = self.ib_home / "index" / f"wss_{repo_root.name}.sqlite"
        existed = db_file.is_file() and db_file.stat().st_size > 0
        idx = RepoStructuralIndex(db_file)
        if existed and int(idx.stats().get("file_count") or 0) > 0:
            idx.update_incremental(repo_root, target_sha="working-tree")
        else:
            idx.build_full(repo_root, commit_sha="working-tree", repo_key=repo_root.name)
        self._index_cache[key] = (now, idx)
        return idx

    async def _handle_rpc_request(self, frame: Mapping[str, Any]) -> None:
        request_id = str(frame.get("request_id") or "")
        method = str(frame.get("method") or "")
        params = frame.get("params") if isinstance(frame.get("params"), Mapping) else {}

        try:
            arg_chk = scan_arguments_for_blocked_paths(params, home_dir=self.home_dir)
            if not arg_chk.allowed:
                await self._send_json(
                    {
                        "type": "rpc_error",
                        "request_id": request_id,
                        "error_code": PRIVACY_BLOCKLIST_ERROR_CODE,
                        "message": arg_chk.reason,
                    }
                )
                return

            if method == "call_local_plugin":
                result = await self._rpc_call_local_plugin(request_id, params)
            elif method == "fast_search":
                result = await self._rpc_fast_search(request_id, params)
            elif method == "list_tree":
                result = await self._rpc_list_tree(request_id, params)
            elif method == "read_skeletons":
                result = await self._rpc_read_skeletons(request_id, params)
            elif method == "read_slices":
                result = await self._rpc_read_slices(request_id, params)
            elif method == "search_text":
                result = await self._rpc_search_text(request_id, params)
            elif method == "read_symbol_slice":
                result = await self._rpc_read_symbol_slice(request_id, params)
            elif method == "git_forensics":
                result = await self._rpc_git_forensics(request_id, params)
            elif method == "run_readonly_command":
                result = await self._rpc_run_readonly_command(request_id, params)
            elif method == "sandbox_run":
                result = await self._rpc_sandbox_run(request_id, params)
            elif method == "repo_resolve_or_fetch":
                result = await self._rpc_repo_resolve_or_fetch(request_id, params)
            elif method == "deep_research":
                result = await self._rpc_deep_research(request_id, params)
            elif method == "self_upgrade":
                result = await self._rpc_self_upgrade(request_id, params)
            elif method == "local_diagnose":
                result = await self._rpc_local_diagnose(request_id, params)
            elif method == "local_repair":
                result = await self._rpc_local_repair(request_id, params)
            elif method == "local_agent_run":
                result = await self._rpc_local_agent_run(request_id, params)
            elif method == "run_local_command":
                result = await self._rpc_run_local_command(request_id, params)
            else:
                await self._send_json(
                    {
                        "type": "rpc_error",
                        "request_id": request_id,
                        "error_code": "UNSUPPORTED_RPC_METHOD",
                        "message": f"Unsupported RPC method: {method!r}",
                    }
                )
                return

            if result.get("_rpc_error"):
                await self._send_json(
                    {
                        "type": "rpc_error",
                        "request_id": request_id,
                        "error_code": result["error_code"],
                        "message": result["message"],
                    }
                )
                return

            await self._send_json(
                {
                    "type": "rpc_result",
                    "request_id": request_id,
                    "result": scrub_outbound_payload(result),
                }
            )
        except PrivacyBlocklistError as exc:
            await self._send_json(
                {
                    "type": "rpc_error",
                    "request_id": request_id,
                    "error_code": PRIVACY_BLOCKLIST_ERROR_CODE,
                    "message": str(exc),
                }
            )
        except LocalPluginError as exc:
            await self._send_json(
                {
                    "type": "rpc_error",
                    "request_id": request_id,
                    "error_code": exc.error_code,
                    "message": str(exc),
                }
            )
        except Exception as exc:
            await self._send_json(
                {
                    "type": "rpc_error",
                    "request_id": request_id,
                    "error_code": "EDGE_EXECUTION_ERROR",
                    "message": scrub_outbound_payload(str(exc))[:500],
                }
            )

    async def _check_repo_policy_and_ask(
        self,
        *,
        request_id: str,
        action_kind: str,
        repo: str | None,
        rel_path: str | None = None,
        already_approved: bool = False,
    ) -> tuple[Path | None, Path | None, dict[str, Any] | None]:
        policy = load_device_policy(self.ib_home)
        repo_dec = evaluate_edge_path_access(policy, repo=repo, home_dir=self.home_dir, ib_home=self.ib_home)
        if not repo_dec.allowed or repo_dec.resolved_path is None:
            return None, None, {
                "_rpc_error": True,
                "error_code": repo_dec.error_code or PRIVACY_BLOCKLIST_ERROR_CODE,
                "message": repo_dec.message,
            }
        repo_root = repo_dec.resolved_path
        target_file: Path | None = None
        scope_key = repo_dec.scope_key
        if rel_path:
            file_dec = evaluate_edge_path_access(
                policy,
                repo=repo,
                path=rel_path,
                home_dir=self.home_dir,
                ib_home=self.ib_home,
            )
            if not file_dec.allowed or file_dec.resolved_path is None:
                return None, None, {
                    "_rpc_error": True,
                    "error_code": file_dec.error_code or PRIVACY_BLOCKLIST_ERROR_CODE,
                    "message": file_dec.message,
                }
            target_file = file_dec.resolved_path
            scope_key = file_dec.scope_key

        if repo_dec.requires_ask_approval and not already_approved:
            target_desc = f"{repo_root.name}/{rel_path}" if rel_path else repo_root.name
            ok, deny_code = await self._await_cross_device_ask_approval(
                request_id=request_id,
                action_kind=action_kind,
                target_summary=f"{action_kind} on {target_desc}",
                scope_key=scope_key or repo_root.name,
            )
            if not ok:
                return None, None, {
                    "_rpc_error": True,
                    "error_code": deny_code or "USER_DENIED_LOCAL_READ",
                    "message": "用户在跨端审批中拒绝或超时未批准本次本地读取请求。",
                }
        return repo_root, target_file, None

    async def _rpc_list_tree(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        sub_path = str(params.get("path") or "").strip()
        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="list_tree",
            repo=str(params.get("repo") or "") or None,
            rel_path=sub_path or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        max_depth = max(1, min(int(params.get("max_depth") or 3), 12))
        limit = max(1, min(int(params.get("limit") or 200), 500))
        try:
            res = await asyncio.to_thread(
                lambda: LocalRepoSourceProvider(repo_root, allow_excerpts=True).list_tree(
                    path=sub_path,
                    max_depth=max_depth,
                    limit=limit,
                )
            )
        except ValueError as exc:
            return {"_rpc_error": True, "error_code": "INVALID_PATH", "message": str(exc)}

        safe_entries: list[dict[str, Any]] = []
        for item in res.get("entries") or ():
            rel = str(item.get("path") or "")
            if not rel:
                continue
            full = (repo_root / rel).resolve(strict=False)
            if repo_root not in full.parents and full != repo_root:
                continue
            if not check_privacy_blocklist(full, home_dir=self.home_dir).allowed:
                continue
            safe_entries.append({"path": rel, "size": int(item.get("size") or 0)})

        return {
            "repo": repo_root.name,
            "entries": safe_entries,
            "total": len(safe_entries),
        }

    async def _rpc_read_skeletons(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        repo_param = str(params.get("repo") or "") or None
        raw_paths = params.get("paths") or ()
        if not isinstance(raw_paths, (list, tuple)):
            return {"_rpc_error": True, "error_code": "INVALID_PARAMS", "message": "paths must be a list of relative paths"}
        paths = [str(p).strip() for p in raw_paths if str(p).strip()]
        for p in paths:
            chk_raw = check_privacy_blocklist(p, home_dir=self.home_dir)
            if not chk_raw.allowed:
                return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk_raw.reason}

        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="read_skeletons",
            repo=repo_param,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        policy = load_device_policy(self.ib_home)
        for p in paths:
            dec = evaluate_edge_path_access(policy, repo=repo_param, path=p, home_dir=self.home_dir, ib_home=self.ib_home)
            if not dec.allowed or dec.resolved_path is None:
                return {
                    "_rpc_error": True,
                    "error_code": dec.error_code or PRIVACY_BLOCKLIST_ERROR_CODE,
                    "message": dec.message,
                }
            if repo_root not in dec.resolved_path.parents and dec.resolved_path != repo_root:
                return {
                    "_rpc_error": True,
                    "error_code": "OUTSIDE_AUTHORIZED_WORKSPACE",
                    "message": f"Path escapes repository root: {p!r}",
                }
            chk = check_privacy_blocklist(dec.resolved_path, home_dir=self.home_dir)
            if not chk.allowed:
                return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}

        try:
            res = await asyncio.to_thread(
                lambda: LocalRepoSourceProvider(repo_root, allow_excerpts=True).read_skeletons(paths=paths)
            )
        except ValueError as exc:
            return {"_rpc_error": True, "error_code": "INVALID_PATH", "message": str(exc)}

        return {
            "repo": repo_root.name,
            "skeletons": list(res.get("skeletons") or ()),
        }

    async def _rpc_read_slices(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        repo_param = str(params.get("repo") or "") or None
        raw_slices = params.get("slices")
        if raw_slices is None and params.get("path"):
            raw_slices = [
                {
                    "path": params.get("path"),
                    "start_line": params.get("start_line") or 1,
                    "end_line": params.get("end_line"),
                }
            ]
        if raw_slices is None:
            raw_slices = []
        if not isinstance(raw_slices, (list, tuple)):
            return {"_rpc_error": True, "error_code": "INVALID_PARAMS", "message": "slices must be a list"}

        slice_specs: list[Mapping[str, Any]] = [sl for sl in list(raw_slices)[:_MAX_SLICES_PER_CALL] if isinstance(sl, Mapping)]
        for sl in slice_specs:
            sl_path = str(sl.get("path") or "").strip()
            if not sl_path:
                return {"_rpc_error": True, "error_code": "INVALID_PARAMS", "message": "Each slice requires a non-empty path"}
            chk_raw = check_privacy_blocklist(sl_path, home_dir=self.home_dir)
            if not chk_raw.allowed:
                return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk_raw.reason}

        if not slice_specs:
            repo_root, _, err = await self._check_repo_policy_and_ask(
                request_id=request_id,
                action_kind="read_slices",
                repo=repo_param,
            )
            if err is not None or repo_root is None:
                return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}
            return {"repo": repo_root.name, "slices": []}

        approved_once = False
        repo_root_out: Path | None = None
        slices_out: list[dict[str, Any]] = []
        for sl in slice_specs:
            sl_path = str(sl.get("path") or "").strip()
            repo_root, target_file, err = await self._check_repo_policy_and_ask(
                request_id=request_id,
                action_kind="read_slices",
                repo=repo_param,
                rel_path=sl_path,
                already_approved=approved_once,
            )
            if err is not None or repo_root is None or target_file is None:
                return err or {"_rpc_error": True, "error_code": "FILE_NOT_FOUND", "message": f"Target unavailable: {sl_path}"}
            approved_once = True
            repo_root_out = repo_root

            if repo_root not in target_file.parents and target_file != repo_root:
                return {
                    "_rpc_error": True,
                    "error_code": "OUTSIDE_AUTHORIZED_WORKSPACE",
                    "message": f"Slice path escapes repository root: {sl_path!r}",
                }
            chk = check_privacy_blocklist(target_file, home_dir=self.home_dir)
            if not chk.allowed:
                return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}

            start_line = max(1, int(sl.get("start_line") or 1))
            raw_end = int(sl.get("end_line") or (start_line + 79))
            rel_norm = target_file.relative_to(repo_root).as_posix() if repo_root in target_file.parents else sl_path
            if not target_file.is_file():
                slices_out.append(
                    {
                        "path": rel_norm,
                        "found": False,
                        "start_line": start_line,
                        "end_line": start_line,
                        "total_lines": 0,
                        "content": "",
                    }
                )
                continue
            try:
                if target_file.stat().st_size > _MAX_FILE_READ_BYTES:
                    slices_out.append(
                        {
                            "path": rel_norm,
                            "found": False,
                            "start_line": start_line,
                            "end_line": start_line,
                            "total_lines": 0,
                            "content": "",
                            "reason": "file_too_large",
                        }
                    )
                    continue
                raw_bytes = target_file.read_bytes()
            except OSError:
                slices_out.append(
                    {
                        "path": rel_norm,
                        "found": False,
                        "start_line": start_line,
                        "end_line": start_line,
                        "total_lines": 0,
                        "content": "",
                    }
                )
                continue
            if b"\x00" in raw_bytes:
                slices_out.append(
                    {
                        "path": rel_norm,
                        "found": False,
                        "start_line": start_line,
                        "end_line": start_line,
                        "total_lines": 0,
                        "content": "",
                        "reason": "binary_file",
                    }
                )
                continue

            lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
            total = len(lines)
            if total == 0:
                lo, hi, content = 1, 0, ""
            else:
                lo = max(1, min(start_line, total))
                hi = max(lo, min(raw_end, total, lo + _MAX_SLICE_LINES - 1))
                content = scrub_outbound_payload("\n".join(lines[lo - 1 : hi]))
            slices_out.append(
                {
                    "path": rel_norm,
                    "found": True,
                    "start_line": lo,
                    "end_line": hi,
                    "total_lines": total,
                    "citation": f"{rel_norm}:{lo}-{hi}",
                    "content": content,
                }
            )

        assert repo_root_out is not None
        return {
            "repo": repo_root_out.name,
            "slices": slices_out,
        }

    async def _rpc_search_text(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        path_prefix = str(params.get("path_prefix") or "").strip()
        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="search_text",
            repo=str(params.get("repo") or "") or None,
            rel_path=path_prefix or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        query = str(params.get("query") or "").strip()
        if not query:
            return {"_rpc_error": True, "error_code": "INVALID_PARAMS", "message": "search_text requires a non-empty query"}
        limit = max(1, min(int(params.get("limit") or 30), 100))

        try:
            res = await asyncio.to_thread(
                lambda: LocalRepoSourceProvider(repo_root, allow_excerpts=True).search_text(
                    query=query,
                    path_prefix=path_prefix,
                    limit=limit,
                )
            )
        except ValueError as exc:
            return {"_rpc_error": True, "error_code": "INVALID_PARAMS", "message": str(exc)}

        matches: list[dict[str, Any]] = []
        for item in res.get("matches") or ():
            rel = str(item.get("path") or "")
            if not rel:
                continue
            full = (repo_root / rel).resolve(strict=False)
            if repo_root not in full.parents and full != repo_root:
                continue
            if not check_privacy_blocklist(full, home_dir=self.home_dir).allowed:
                continue
            ln = max(1, int(item.get("line") or 1))
            matches.append(
                {
                    "path": rel,
                    "line": ln,
                    "citation": f"{rel}:{ln}",
                    "excerpt": scrub_outbound_payload(str(item.get("excerpt") or "")[:240]),
                }
            )

        return {
            "repo": repo_root.name,
            "query": query,
            "matches": matches,
        }

    async def _rpc_run_readonly_command(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        raw_argv = params.get("argv")
        if not isinstance(raw_argv, (list, tuple)) or not raw_argv or not all(isinstance(x, str) and x for x in raw_argv):
            return {
                "_rpc_error": True,
                "error_code": "DISALLOWED_READONLY_COMMAND",
                "message": "argv must be a non-empty list of non-empty strings",
            }
        argv_list = list(raw_argv)

        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="run_readonly_command",
            repo=str(params.get("repo") or "") or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        for tok in argv_list[1:]:
            if tok.startswith("-"):
                continue
            candidate_part = tok.split(":", 1)[-1] if ":" in tok else tok
            if candidate_part:
                chk_tok = check_privacy_blocklist(candidate_part, home_dir=self.home_dir)
                if not chk_tok.allowed:
                    return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk_tok.reason}
                joined = (repo_root / candidate_part).resolve(strict=False)
                chk_joined = check_privacy_blocklist(joined, home_dir=self.home_dir)
                if not chk_joined.allowed:
                    return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk_joined.reason}

        ok_argv, argv_err = validate_readonly_argv(repo_root, argv_list, registered_repos=[repo_root])
        if not ok_argv:
            return {
                "_rpc_error": True,
                "error_code": "DISALLOWED_READONLY_COMMAND",
                "message": argv_err or "Disallowed readonly command",
            }

        res = await asyncio.to_thread(
            run_readonly_command,
            repo_root,
            argv_list,
            registered_repos=[repo_root],
        )
        if res.get("error_code") == "DISALLOWED_ARGUMENT":
            return {
                "_rpc_error": True,
                "error_code": "DISALLOWED_READONLY_COMMAND",
                "message": str(res.get("stderr") or "Disallowed readonly command"),
            }
        return {
            "ok": bool(res.get("ok")),
            "repo": repo_root.name,
            "exit_code": res.get("exit_code"),
            "stdout": scrub_outbound_payload(str(res.get("stdout") or "")),
            "stderr": scrub_outbound_payload(str(res.get("stderr") or "")),
            "truncated": bool(res.get("truncated", False)),
        }

    async def _rpc_sandbox_run(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        raw_kind = str(params.get("task_kind") or params.get("kind") or params.get("mode") or "").strip().lower()
        if raw_kind in ("sandbox.run_repo_tests", "run_repo_tests", "repo_tests"):
            kind = "sandbox.run_repo_tests"
        elif raw_kind in ("", "sandbox.verify_code", "verify_code", "snippet_verify"):
            if not raw_kind and (params.get("command_key") or (params.get("repo") and not params.get("code"))):
                kind = "sandbox.run_repo_tests"
            else:
                kind = "sandbox.verify_code"
        else:
            return {
                "_rpc_error": True,
                "error_code": "UNSUPPORTED_SANDBOX_KIND",
                "message": f"Unsupported sandbox_run kind: {raw_kind!r}",
            }

        norm_params = dict(params)
        if kind == "sandbox.verify_code":
            if "read_only_files" not in norm_params and isinstance(norm_params.get("files"), Mapping) and norm_params["files"]:
                norm_params["read_only_files"] = dict(norm_params["files"])
        else:
            if norm_params.get("command") is None:
                norm_params.pop("command", None)
            if norm_params.get("argv") is None:
                norm_params.pop("argv", None)

        policy = load_device_policy(self.ib_home)
        task_obj = {"id": f"rpc_{request_id}", "kind": kind, "params": norm_params}
        decision = evaluate_task_policy(task_obj, policy=policy, ib_home=self.ib_home)
        if not decision.allowed or decision.action == "reject":
            return {
                "_rpc_error": True,
                "error_code": decision.reason_code,
                "message": decision.message,
            }
        if decision.resolved_repo_path is not None:
            chk = check_privacy_blocklist(decision.resolved_repo_path, home_dir=self.home_dir)
            if not chk.allowed:
                return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}

        if decision.action == "prompt_confirm" or get_policy_mode(policy) == "ask":
            ok, deny_code = await self._await_cross_device_ask_approval(
                request_id=request_id,
                action_kind=kind,
                target_summary=f"{kind} ({decision.scope_key})",
                scope_key=decision.scope_key or kind,
            )
            if not ok:
                return {
                    "_rpc_error": True,
                    "error_code": deny_code or "USER_DENIED_LOCAL_READ",
                    "message": "用户在跨端审批中拒绝或超时未批准本次沙箱执行请求。",
                }

        dummy_ctx = SimpleNamespace(ib_home=self.ib_home, policy=policy)
        if kind == "sandbox.run_repo_tests":
            res = await asyncio.to_thread(
                device_agent._handle_sandbox_run_repo_tests,
                task_obj,
                decision,
                dummy_ctx,  # type: ignore[arg-type]
            )
        else:
            res = await asyncio.to_thread(
                device_agent._handle_sandbox_verify_code,
                task_obj,
                decision,
                dummy_ctx,  # type: ignore[arg-type]
            )
        return dict(res)

    async def _rpc_repo_resolve_or_fetch(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        url = str(params.get("url") or "").strip()
        if not url:
            return {"_rpc_error": True, "error_code": "INVALID_URL", "message": "Repository URL is required."}
        branch = str(params.get("branch") or "").strip() or None
        force_refresh = bool(params.get("force_refresh", False))

        policy = load_device_policy(self.ib_home)
        cfg_path = self.ib_home / "device.yaml"
        trusted_pub = list(policy.get("trusted_public_hosts") or ()) + list(policy.get("trusted_hosts") or ())
        trusted_priv = list(policy.get("trusted_private_hosts") or ())

        host_dec = await asyncio.to_thread(
            evaluate_host_policy,
            url,
            trusted_hosts=trusted_pub,
            trusted_private_hosts=trusted_priv,
            config_path=cfg_path,
        )
        if not host_dec.allowed:
            return {
                "_rpc_error": True,
                "error_code": host_dec.reason_code,
                "message": host_dec.message,
            }

        await self._send_progress(request_id, {"stage": "matching_local", "url": url})
        matched = match_local_repo_for_url(policy, url, ib_home=self.ib_home, home_dir=self.home_dir)

        if matched is not None:
            alias, repo_root, source_origin = matched
            if force_refresh and source_origin == "managed_clone" and (repo_root / ".git").exists():
                def _nonfatal_refresh() -> None:
                    env = os.environ.copy()
                    env["GIT_TERMINAL_PROMPT"] = "0"
                    env["GIT_LFS_SKIP_SMUDGE"] = "1"
                    with suppress(Exception):
                        subprocess.run(
                            ["git", "-C", str(repo_root), "fetch", "--depth", "1", "origin"],
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=15.0,
                            shell=False,
                            check=False,
                        )
                        subprocess.run(
                            ["git", "-C", str(repo_root), "pull", "--ff-only"],
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=15.0,
                            shell=False,
                            check=False,
                        )

                await asyncio.to_thread(_nonfatal_refresh)
        else:
            await self._send_progress(request_id, {"stage": "cloning", "url": url})
            dest_dir = self.ib_home / MANAGED_REPOS_DIR_NAME / _safe_clone_slug(url)
            is_archive = urlsplit(url).path.lower().endswith((".zip", ".tar.gz", ".tgz"))
            cred_path = self.ib_home / "credentials"
            loop = asyncio.get_running_loop()

            def _do_fetch(token: str | None) -> Any:
                if is_archive:
                    return hardened_archive_fetch(
                        url,
                        dest_dir,
                        auth_token=token,
                        trusted_hosts=trusted_pub,
                        trusted_private_hosts=trusted_priv,
                        config_path=cfg_path,
                    )
                return hardened_git_clone(
                    url,
                    dest_dir,
                    branch=branch,
                    auth_token=token,
                    trusted_hosts=trusted_pub,
                    trusted_private_hosts=trusted_priv,
                    config_path=cfg_path,
                )

            def _clone_with_auth_fallback() -> Any:
                try:
                    return _do_fetch(None)
                except (GitFetchPolicyError, GitFetchLimitError):
                    raise
                except GitFetchError:
                    def _status_cb(payload: dict[str, Any]) -> None:
                        safe_prog = {k: v for k, v in payload.items() if k != "token"}
                        with suppress(Exception):
                            loop.call_soon_threadsafe(
                                lambda p=safe_prog: asyncio.create_task(self._send_progress(request_id, p))
                            )

                    auth = resolve_git_auth(
                        host_dec.host,
                        credentials_path=cred_path,
                        status_callback=_status_cb,
                    )
                    if not auth.ok or not auth.token:
                        raise RuntimeError(
                            f"Git authentication failed for {host_dec.host}: {auth.message or auth.status}"
                        )
                    return _do_fetch(auth.token)

            try:
                fetch_res = await asyncio.to_thread(_clone_with_auth_fallback)
            except (GitFetchPolicyError, GitFetchLimitError) as exc:
                return {
                    "_rpc_error": True,
                    "error_code": "GIT_FETCH_BLOCKED",
                    "message": scrub_outbound_payload(str(exc))[:500],
                }
            except RuntimeError as exc:
                return {
                    "_rpc_error": True,
                    "error_code": "GIT_AUTH_FAILED",
                    "message": scrub_outbound_payload(str(exc))[:500],
                }

            repo_root = Path(fetch_res.local_path).resolve()
            source_origin = "managed_clone"
            alias = ""
            for m_entry in list_managed_repos(self.ib_home, home_dir=self.home_dir):
                if Path(str(m_entry["path"])).resolve() == repo_root:
                    alias = str(m_entry["alias"])
                    break
            if not alias:
                norm_id = _normalize_git_repo_identity(url)
                alias = (_CLONE_SLUG_HASH_RE.sub("", dest_dir.name) or (norm_id[2] if norm_id else dest_dir.name))

        chk_root = check_privacy_blocklist(repo_root, home_dir=self.home_dir)
        if not chk_root.allowed:
            return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk_root.reason}

        await self._send_progress(request_id, {"stage": "indexing", "repo": alias})

        # Evict any open cached SQLite index for this repo before updating in worker thread
        old_cached = self._index_cache.pop(str(repo_root), None)
        if old_cached is not None:
            with suppress(Exception):
                old_cached[1].close()

        idx_wss_path = self.ib_home / "index" / f"wss_{repo_root.name}.sqlite"

        def _index_and_summarize() -> tuple[dict[str, Any], dict[str, Any]]:
            # Single full-repo structural index build inside `build_fast_card` into `wss_<name>.sqlite`
            card_out = build_fast_card(repo_root, allow_excerpts=True, index_db_path=idx_wss_path)
            tree_out = LocalRepoSourceProvider(repo_root, allow_excerpts=True).list_tree(max_depth=4, limit=200)
            return card_out, tree_out

        card, tree_res = await asyncio.to_thread(_index_and_summarize)
        if idx_wss_path.is_file():
            with suppress(Exception):
                self._index_cache[str(repo_root)] = (time.monotonic(), RepoStructuralIndex(idx_wss_path))
        await self._send_roots_sync()

        safe_tree_entries = [
            str(e.get("path"))
            for e in (tree_res.get("entries") or ())
            if e.get("path") and check_privacy_blocklist(repo_root / str(e["path"]), home_dir=self.home_dir).allowed
        ][:200]

        payload = {
            "repo_alias": alias,
            "repo_name": repo_root.name,
            "source_origin": source_origin,
            "commit_sha": str((card.get("repo") or {}).get("commit_sha") or ""),
            "branch": str((card.get("repo") or {}).get("branch") or branch or ""),
            "file_tree": safe_tree_entries,
            "file_count": len(safe_tree_entries),
            "stack_hints": list((card.get("repo") or {}).get("languages") or []),
            "summary": str(card.get("summary") or ""),
            "project_card": card,
            "excerpts_allowed": True,
        }
        return scrub_outbound_payload(payload)

    async def _rpc_fast_search(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="fast_search",
            repo=str(params.get("repo") or "") or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        query = str(params.get("query") or "").strip()
        limit = max(1, min(int(params.get("limit") or 20), 50))
        if query in ("", "*"):
            tree_res = await asyncio.to_thread(
                lambda: LocalRepoSourceProvider(repo_root, allow_excerpts=True).list_tree(max_depth=6, limit=limit)
            )
            file_matches: list[dict[str, Any]] = []
            for entry in tree_res.get("entries") or ():
                rel = str(entry.get("path") or "")
                if not rel:
                    continue
                full = (repo_root / rel).resolve(strict=False)
                if not full.is_file() or not check_privacy_blocklist(full, home_dir=self.home_dir).allowed:
                    continue
                snippet = ""
                with suppress(OSError):
                    for raw_ln in full.read_text(encoding="utf-8", errors="replace").splitlines():
                        if raw_ln.strip():
                            snippet = raw_ln.strip()[:240]
                            break
                file_matches.append(
                    {
                        "path": rel,
                        "line": 1,
                        "symbol": None,
                        "kind": "file",
                        "citation": f"{rel}:1",
                        "snippet": scrub_outbound_payload(snippet),
                    }
                )
                if len(file_matches) >= limit:
                    break
            return {
                "repo": repo_root.name,
                "query": query,
                "matches": file_matches,
                "local_elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
            }

        idx = self._get_or_build_repo_index(repo_root)
        sym_hits = idx.find_definitions(query, limit=limit)
        fts_hits = idx.search(query, limit=limit)

        matches: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        for sh in sym_hits:
            rel = str(sh["path"])
            ln = max(1, int(sh.get("line_start") or 1))
            full = repo_root / rel
            if not full.is_file() or not check_privacy_blocklist(full, home_dir=self.home_dir).allowed:
                continue
            if (rel, ln) in seen:
                continue
            seen.add((rel, ln))
            lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln <= len(lines):
                matches.append(
                    {
                        "path": rel,
                        "line": ln,
                        "symbol": sh.get("name"),
                        "kind": sh.get("kind"),
                        "citation": f"{rel}:{ln}",
                        "snippet": scrub_outbound_payload(lines[ln - 1].strip()[:240]),
                    }
                )

        for fh in fts_hits:
            rel = str(fh["path"])
            ln = max(1, int(fh.get("line") or fh.get("line_start") or 1))
            full = repo_root / rel
            if not full.is_file() or not check_privacy_blocklist(full, home_dir=self.home_dir).allowed:
                continue
            if (rel, ln) in seen:
                continue
            seen.add((rel, ln))
            lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln <= len(lines):
                matches.append(
                    {
                        "path": rel,
                        "line": ln,
                        "symbol": None,
                        "kind": "text",
                        "citation": f"{rel}:{ln}",
                        "snippet": scrub_outbound_payload(lines[ln - 1].strip()[:240]),
                    }
                )
            if len(matches) >= limit:
                break

        return {
            "repo": repo_root.name,
            "query": query,
            "matches": matches[:limit],
            "local_elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
        }

    async def _rpc_read_symbol_slice(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        rel_path = str(params.get("path") or "").strip() or None
        symbol = str(params.get("symbol") or "").strip() or None
        repo_root, target_file, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="read_symbol_slice",
            repo=str(params.get("repo") or "") or None,
            rel_path=rel_path,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        start_line = int(params.get("start_line") or 1)
        end_line = int(params.get("end_line") or (start_line + 59))
        if symbol and target_file is None:
            idx = self._get_or_build_repo_index(repo_root)
            hits = idx.find_definitions(symbol, limit=5) or idx.search(symbol, limit=5)
            if not hits:
                return {"_rpc_error": True, "error_code": "SYMBOL_NOT_FOUND", "message": f"Symbol not found: {symbol!r}"}
            best = hits[0]
            rel_path = str(best["path"])
            target_file = (repo_root / rel_path).resolve()
            start_line = max(1, int(best.get("line_start") or best.get("line") or 1))
            end_line = int(best.get("line_end") or (start_line + 40))

        if target_file is None or not target_file.is_file():
            return {"_rpc_error": True, "error_code": "FILE_NOT_FOUND", "message": f"File not found: {rel_path}"}
        chk = check_privacy_blocklist(target_file, home_dir=self.home_dir)
        if not chk.allowed:
            return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}

        lines = target_file.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(lines)
        lo = max(1, min(start_line, max(1, total)))
        hi = max(lo, min(end_line, total, lo + 149))
        rel_norm = target_file.relative_to(repo_root).as_posix() if repo_root in target_file.parents else (rel_path or target_file.name)
        content = scrub_outbound_payload("\n".join(lines[lo - 1 : hi]))
        return {
            "repo": repo_root.name,
            "path": rel_norm,
            "symbol": symbol,
            "start_line": lo,
            "end_line": hi,
            "total_lines": total,
            "citation": f"{rel_norm}:{lo}-{hi}",
            "content": content,
        }

    async def _rpc_git_forensics(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="git_forensics",
            repo=str(params.get("repo") or "") or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}
        auth = analyze_git_authorship(repo_root)
        log_out = run_readonly_command(repo_root, ["git", "log", "-n", "10", "--oneline"])
        return {
            "repo": repo_root.name,
            "authorship": scrub_outbound_payload(auth),
            "recent_commits": scrub_outbound_payload(log_out.get("stdout", "").splitlines()),
        }

    async def _rpc_deep_research(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="deep_research",
            repo=str(params.get("repo") or "") or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        await self._send_json(
            {"type": "rpc_progress", "request_id": request_id, "progress": {"stage": "indexing", "repo": repo_root.name}}
        )
        res = await asyncio.to_thread(
            run_research,
            repo_root,
            ib_home=self.ib_home,
            deep=bool(params.get("deep", True)),
            allow_excerpts=bool(params.get("allow_excerpts", True)),
            home_dir=self.home_dir,
            llm_caller=self._local_agent_llm_caller,
        )
        return {
            "repo": repo_root.name,
            "generation_mode": res["generation_mode"],
            "tokens_used": res["tokens_used"],
            "llm_calls": int(res.get("llm_calls") or 0),
            "agent_mode": str(res.get("agent_mode") or "local_react"),
            "agent_steps": int(res.get("agent_steps") or 0),
            "grounding": res["grounding"],
            "preview": res["preview"],
            "card": res["card"],
        }

    def _build_remote_agent_ctx(
        self,
        request_id: str,
        *,
        allow_repair: bool,
        allow_shell: bool,
    ) -> LocalAgentContext:
        async def _approval_cb(action_kind: str, target_summary: str, scope_key: str) -> tuple[bool, str | None]:
            return await self._await_cross_device_ask_approval(
                request_id=request_id,
                action_kind=action_kind,
                target_summary=target_summary,
                scope_key=scope_key,
            )

        async def _progress_cb(prog: dict[str, Any]) -> None:
            await self._send_progress(request_id, prog)

        async def _respawn_cb() -> dict[str, Any]:
            return self._schedule_clean_respawn(delay_seconds=0.35)

        return LocalAgentContext(
            ib_home=self.ib_home,
            home_dir=self.home_dir,
            server_url=self.server_url,
            device_token=self.device_token,
            mode="remote_wss",
            allow_repair=allow_repair,
            allow_shell=allow_shell,
            auto_approve_local_shell=False,
            approval_callback=_approval_cb,
            progress_callback=_progress_cb,
            roots_sync_callback=self._send_roots_sync,
            respawn_callback=_respawn_cb,
            http_client=self._upgrade_http_client,
            pip_installer=self._upgrade_pip_installer,
        )

    def _schedule_clean_respawn(self, *, delay_seconds: float = 0.35) -> dict[str, Any]:
        if self._respawn_scheduled:
            return {"scheduled": True, "already_scheduled": True}
        self._respawn_scheduled = True

        async def _do_respawn() -> None:
            await asyncio.sleep(max(0.05, delay_seconds))
            spawner = self._respawn_fn or spawn_detached_daemon_process
            try:
                await asyncio.to_thread(spawner, self.ib_home)
            except Exception as exc:
                logger.warning("Daemon respawn failed: %s", exc)
                self._respawn_scheduled = False
                return
            self.request_stop()

        task = asyncio.create_task(_do_respawn())
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return {"scheduled": True, "delay_seconds": delay_seconds}

    def _schedule_handshake_self_heal(self, hello_ack_msg: Mapping[str, Any]) -> None:
        if not self._is_auto_upgrade_active() or self._respawn_scheduled:
            return
        task = asyncio.create_task(self._maybe_handshake_self_heal(dict(hello_ack_msg)))
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)

    async def _maybe_handshake_self_heal(self, hello_ack_msg: Mapping[str, Any]) -> None:
        async with self._upgrade_lock:
            if self._stop_event.is_set() or self._respawn_scheduled:
                return
            # 1. Zero-download hot-restart if on-disk installed code already differs from boot-time code
            drift = check_disk_code_drift()
            if drift["drifted"]:
                logger.info("Detected on-disk CLI code drift; scheduling zero-download hot respawn.")
                self._schedule_clean_respawn(delay_seconds=0.25)
                return

            # 2. Same-origin SHA-256 verified auto-upgrade if server bundle fingerprint drifted
            srv_bundle = hello_ack_msg.get("server_bundle")
            if not isinstance(srv_bundle, Mapping):
                return
            srv_fp = str(srv_bundle.get("combined_fingerprint") or "").strip()
            if not srv_fp or srv_fp == PROCESS_COMBINED_FINGERPRINT:
                return

            policy = load_device_policy(self.ib_home)
            if get_policy_mode(policy) == "ask":
                approved, _deny = await self._await_cross_device_ask_approval(
                    request_id=f"auto_upgrade_{uuid4().hex[:10]}",
                    action_kind="self_upgrade",
                    target_summary=f"Auto-upgrade local CLI from pinned server {self.server_url} ({srv_fp[:12]})",
                    scope_key="self_upgrade:same_origin",
                )
                if not approved:
                    return

            res = await asyncio.to_thread(
                perform_same_origin_self_upgrade,
                self.ib_home,
                server_url=self.server_url,
                expected_manifest=srv_bundle,
                force=False,
                http_client=self._upgrade_http_client,
                pip_installer=self._upgrade_pip_installer,
            )
            if res.get("ok") and res.get("needs_restart"):
                self._schedule_clean_respawn(delay_seconds=0.25)

    async def _rpc_self_upgrade(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        # Strictly ignore any URL in params — ALWAYS pin to local `self.server_url`.
        force = bool(params.get("force", False))
        respawn = bool(params.get("respawn", True))
        expected_manifest = params.get("server_bundle") if isinstance(params.get("server_bundle"), Mapping) else None

        if not self._is_auto_upgrade_active() and not force:
            return {
                "_rpc_error": True,
                "error_code": "AUTO_UPGRADE_DISABLED",
                "message": "本地配置已关闭 `auto_upgrade`，请手动运行安装脚本或 `interviewbuddy daemon upgrade --force`。",
            }

        policy = load_device_policy(self.ib_home)
        if get_policy_mode(policy) == "ask":
            approved, deny_code = await self._await_cross_device_ask_approval(
                request_id=request_id,
                action_kind="self_upgrade",
                target_summary=f"Upgrade local CLI from paired server {self.server_url}",
                scope_key="self_upgrade:same_origin",
            )
            if not approved:
                return {
                    "_rpc_error": True,
                    "error_code": deny_code or "USER_DENIED_UPGRADE",
                    "message": "用户在跨端审批中拒绝了本次本地 CLI 自升级。",
                }

        async with self._upgrade_lock:
            await self._send_progress(request_id, {"stage": "upgrading_cli", "server_url": self.server_url})
            res = await asyncio.to_thread(
                perform_same_origin_self_upgrade,
                self.ib_home,
                server_url=self.server_url,
                expected_manifest=expected_manifest,
                force=force,
                http_client=self._upgrade_http_client,
                pip_installer=self._upgrade_pip_installer,
            )
            if not res.get("ok"):
                return {
                    "_rpc_error": True,
                    "error_code": str(res.get("error_code") or "SELF_UPGRADE_FAILED"),
                    "message": str(res.get("message") or "Local CLI self-upgrade failed."),
                }
            if res.get("needs_restart") and respawn:
                await self._send_progress(request_id, {"stage": "restarting_daemon"})
                res["respawn"] = self._schedule_clean_respawn(delay_seconds=0.35)
            return res

    async def _rpc_local_diagnose(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        ctx = self._build_remote_agent_ctx(request_id, allow_repair=False, allow_shell=False)
        include_server_probe = bool(params.get("include_server_probe", True))
        tail_lines = max(10, min(int(params.get("tail_lines") or 50), 150))
        runtime = await execute_local_tool(ctx, "inspect_daemon_runtime", {"include_processes": True})
        logs = await execute_local_tool(ctx, "inspect_local_logs", {"filename": "daemon.log", "tail_lines": tail_lines})
        idx_health = await execute_local_tool(ctx, "probe_environment", {"probe": "index_health"})
        out: dict[str, Any] = {
            "ok": True,
            "runtime": runtime,
            "daemon_log": logs,
            "index_health": idx_health,
        }
        if include_server_probe:
            out["server_health"] = await execute_local_tool(ctx, "probe_environment", {"probe": "server_health"})
        if params.get("repo"):
            out["repo_lookup"] = await execute_local_tool(
                ctx, "probe_environment", {"probe": "find_local_repo", "target": str(params["repo"])}
            )
        return out

    async def _rpc_local_repair(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        tool_name = str(params.get("tool") or "").strip()
        allowed_repair_tools = {"self_upgrade_cli", "restart_daemon", "repair_local_state", "register_local_repo"}
        if tool_name not in allowed_repair_tools:
            return {
                "_rpc_error": True,
                "error_code": "INVALID_REPAIR_TOOL",
                "message": f"Repair tool must be one of {sorted(allowed_repair_tools)}, got {tool_name!r}.",
            }
        tool_args = params.get("arguments") if isinstance(params.get("arguments"), Mapping) else {}
        ctx = self._build_remote_agent_ctx(request_id, allow_repair=True, allow_shell=False)
        res = await execute_local_tool(ctx, tool_name, tool_args)
        if not res.get("ok"):
            return {
                "_rpc_error": True,
                "error_code": str(res.get("error_code") or "LOCAL_REPAIR_FAILED"),
                "message": str(res.get("message") or "Local repair action failed."),
            }
        return res

    async def _rpc_local_agent_run(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        problem = str(params.get("problem") or "Diagnose local daemon & repo environment health.").strip()
        allow_repair = bool(params.get("allow_repair", True))
        allow_shell = bool(params.get("allow_shell", True))
        max_steps = max(2, min(int(params.get("max_steps") or 8), 12))
        ctx = self._build_remote_agent_ctx(request_id, allow_repair=allow_repair, allow_shell=allow_shell)
        return await run_local_troubleshoot_agent(
            self.ib_home,
            problem,
            ctx=ctx,
            allow_repair=allow_repair,
            allow_shell=allow_shell,
            auto_approve_local_shell=False,
            max_steps=max_steps,
            llm_caller=self._local_agent_llm_caller,
        )

    async def _rpc_run_local_command(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        ctx = self._build_remote_agent_ctx(request_id, allow_repair=True, allow_shell=True)
        res = await execute_local_tool(ctx, "run_local_command", params)
        if not res.get("ok") and res.get("error_code"):
            return {
                "_rpc_error": True,
                "error_code": str(res["error_code"]),
                "message": str(res.get("message") or "Local command execution rejected or failed."),
            }
        return res

    async def _rpc_call_local_plugin(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        plugin_id = str(params.get("plugin_id") or "").strip()
        tool_name = str(params.get("tool_name") or "").strip()
        arguments = params.get("arguments") if isinstance(params.get("arguments"), Mapping) else {}
        cloud_ov = self._cloud_plugin_policies.get(plugin_id) or {}
        if cloud_ov.get("enabled") is False:
            return {
                "_rpc_error": True,
                "error_code": "LOCAL_PLUGIN_DISABLED",
                "message": f"Plugin {plugin_id!r} is disabled by cloud policy.",
            }

        policy = load_device_policy(self.ib_home)
        local_mode = get_policy_mode(policy)
        eff_tier = str(params.get("approval_tier") or cloud_ov.get("approval_tier") or "workspace")
        if local_mode == "ask" or eff_tier == "ask":
            ok, deny_code = await self._await_cross_device_ask_approval(
                request_id=request_id,
                action_kind="call_local_plugin",
                target_summary=f"Plugin {plugin_id}.{tool_name}",
                scope_key=f"plugin:{plugin_id}:{tool_name}",
            )
            if not ok:
                return {
                    "_rpc_error": True,
                    "error_code": deny_code or "USER_DENIED_LOCAL_READ",
                    "message": "用户在跨端审批中拒绝了本次本地插件调用。",
                }

        output = await self.plugin_host.execute_plugin_tool(plugin_id, tool_name, arguments)
        return output


def start_daemon_background(ib_home: Path, *, force_restart: bool = False) -> dict[str, Any]:
    existing = read_daemon_state(ib_home)
    disk_fp = compute_installed_bundle_fingerprints()["combined_fingerprint"]
    if existing.get("running") and existing.get("pid"):
        running_fp = str(existing.get("code_fingerprint") or "")
        running_pv = existing.get("protocol_version")
        stale = (
            force_restart
            or not running_fp
            or (disk_fp and running_fp != disk_fp)
            or (running_pv != PROTOCOL_VERSION)
        )
        if not stale:
            return existing
        stop_daemon(ib_home)
    log_path = ib_home / "logs" / "daemon.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "interviewbuddy_cli.main", "--ib-home", str(ib_home), "daemon", "start", "--foreground"]
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "shell": False, "close_fds": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True
    with log_path.open("a", encoding="utf-8") as log_fh:
        kwargs["stdout"] = log_fh
        kwargs["stderr"] = log_fh
        proc = subprocess.Popen(cmd, **kwargs)
    cfg = load_config(ib_home)
    server_url = str(cfg.get("server_url") or "http://127.0.0.1:8000")
    now_iso = _utc_iso()
    state = {
        "pid": int(proc.pid),
        "running": True,
        "status": "starting",
        "transport": "wss",
        "protocol_version": PROTOCOL_VERSION,
        "code_fingerprint": disk_fp,
        "server_url": server_url,
        "ws_url": derive_ws_url(server_url),
        "process_started_at": now_iso,
        "started_at": now_iso,
        "updated_at": now_iso,
    }
    write_daemon_state(ib_home, state)
    return state


def stop_daemon(ib_home: Path) -> dict[str, Any]:
    state = read_daemon_state(ib_home)
    pid = state.get("pid")
    if isinstance(pid, int) and _is_pid_running(pid):
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            with suppress(OSError):
                os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and _is_pid_running(pid):
            time.sleep(0.1)
    stopped = {**state, "running": False, "status": "stopped", "transport": "offline", "stopped_at": _utc_iso()}
    write_daemon_state(ib_home, stopped)
    return stopped


def restart_daemon(ib_home: Path) -> dict[str, Any]:
    stop_daemon(ib_home)
    return start_daemon_background(ib_home, force_restart=True)


def install_daemon_autostart(ib_home: Path) -> dict[str, Any]:
    autostart_dir = ib_home / "autostart"
    autostart_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        script_path = autostart_dir / "start-interviewbuddy-daemon.ps1"
        body = (
            "$ErrorActionPreference = 'Stop'\n"
            f"& '{sys.executable}' -m interviewbuddy_cli.main --ib-home '{ib_home}' daemon start\n"
        )
        script_path.write_text(body, encoding="utf-8")
        return {"ok": True, "platform": "windows", "artifact_path": str(script_path)}
    if sys.platform == "darwin":
        plist_path = autostart_dir / "com.interviewbuddy.daemon.plist"
        plist_path.write_text(
            f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.interviewbuddy.daemon</string>
  <key>ProgramArguments</key><array>
    <string>{sys.executable}</string><string>-m</string><string>interviewbuddy_cli.main</string>
    <string>--ib-home</string><string>{ib_home}</string><string>daemon</string><string>start</string><string>--foreground</string>
  </array>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
</dict></plist>
""",
            encoding="utf-8",
        )
        return {"ok": True, "platform": "macos", "artifact_path": str(plist_path)}
    unit_path = autostart_dir / "interviewbuddy-daemon.service"
    unit_path.write_text(
        f"""[Unit]
Description=InterviewBuddy Outbound Edge WebSocket Daemon

[Service]
ExecStart={sys.executable} -m interviewbuddy_cli.main --ib-home {ib_home} daemon start --foreground
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
""",
        encoding="utf-8",
    )
    return {"ok": True, "platform": "linux", "artifact_path": str(unit_path)}


__all__ = [
    "EdgeDaemonWsClient",
    "PROTOCOL_VERSION",
    "SUPPORTED_RPC_METHODS",
    "derive_ws_url",
    "install_daemon_autostart",
    "read_daemon_state",
    "restart_daemon",
    "start_daemon_background",
    "stop_daemon",
    "write_daemon_state",
]
