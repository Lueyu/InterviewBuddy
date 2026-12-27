"""Persistent Outbound Full-Duplex Edge WebSocket Daemon (`interviewbuddy daemon ...`).

Connects to `/api/v1/devices/ws` using `Bearer ib_dev_...` / `ibd_...` token with exponential
backoff reconnect, 0 idle HTTP polling, live `ping`/`pong` RTT tracking, local `ask/workspace/global`
policy enforcement + hardcoded physical privacy blocklist, cross-device `Ask` approval bridge,
and Tier-C zero-cloud local plugin execution.
"""
from __future__ import annotations

import asyncio
import inspect  # noqa: F401
import json
import logging
import os
import random
import re  # noqa: F401
import shutil  # noqa: F401
import signal  # noqa: F401
import subprocess  # noqa: F401
import sys  # noqa: F401
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

import websockets
from codekit import LocalRepoSourceProvider, build_fast_card  # noqa: F401
from codekit.authorship import analyze_git_authorship  # noqa: F401
from codekit.exec_readonly import run_readonly_command, validate_readonly_argv  # noqa: F401
from codekit.fast_repo import fast_grep_repo  # noqa: F401
from codekit.git_fetch import (  # noqa: F401
    GitFetchError,
    GitFetchLimitError,
    GitFetchPolicyError,
    hardened_archive_fetch,
    hardened_git_clone,
)
from codekit.sources import MAX_FILE_READ_BYTES  # noqa: F401

from interviewbuddy_cli import device_agent  # noqa: F401
from interviewbuddy_cli.auth_ladder import resolve_git_auth  # noqa: F401
from interviewbuddy_cli.daemon_lifecycle import (
    PROTOCOL_VERSION,
    REMOTE_LOCAL_ONLY_METHODS,  # noqa: F401
    SUPPORTED_RPC_METHODS,
    _CLONE_SLUG_HASH_RE,  # noqa: F401
    _MAX_FILE_READ_BYTES,  # noqa: F401
    _MAX_SLICE_LINES,  # noqa: F401
    _MAX_SLICES_PER_CALL,  # noqa: F401
    _is_loopback_ws_url,  # noqa: F401
    _is_pid_running,  # noqa: F401
    _local_action_required,  # noqa: F401
    _utc_iso,
    _ws_connect_attempts,
    _ws_connect_extra_kwargs,
    derive_ws_url,
    dispatch_uri_action,
    install_daemon_autostart,
    install_uri_handler,
    parse_safe_uri,
    probe_docker_available,
    probe_git_available,
    read_daemon_state,
    restart_daemon,
    start_daemon_background,
    stop_daemon,
    uninstall_daemon_autostart,
    write_daemon_state,
)
from interviewbuddy_cli.daemon_llm_proxy import execute_local_llm_rpc, list_local_model_descriptors  # noqa: F401
from interviewbuddy_cli.curriculum_runners import export_agent_card_runners
from interviewbuddy_cli.daemon_rpc_code import DaemonCodeRpcMixin
from interviewbuddy_cli.daemon_rpc_curriculum import DaemonCurriculumRpcMixin
from interviewbuddy_cli.daemon_rpc_dispatch import DaemonRpcDispatchMixin
from interviewbuddy_cli.daemon_rpc_exec import DaemonExecRpcMixin
from interviewbuddy_cli.daemon_rpc_repo import DaemonRepoRpcMixin
from interviewbuddy_cli.daemon_rpc_search import DaemonSearchRpcMixin
from interviewbuddy_cli.daemon_sandbox_pool import DaemonSandboxPoolManager
from interviewbuddy_cli.device_agent import DeviceAgentWorker, _safe_clone_slug  # noqa: F401
from interviewbuddy_cli.edge_evidence_agent import run_edge_deep_scan, run_edge_evidence_query  # noqa: F401
from interviewbuddy_cli.grill import run_research  # noqa: F401
from interviewbuddy_cli.host_policy import evaluate_host_policy  # noqa: F401
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_agent import LocalLlmCaller, run_local_troubleshoot_agent  # noqa: F401
from interviewbuddy_cli.local_agent_tools import LocalAgentContext, execute_local_tool  # noqa: F401
from interviewbuddy_cli.local_policy import (  # noqa: F401
    MANAGED_REPOS_DIR_NAME,
    _normalize_git_repo_identity,
    evaluate_edge_path_access,
    evaluate_task_policy,
    get_policy_mode,
    get_policy_status,
    list_managed_repos,
    match_local_repo_for_url,
    source_disclosure_allowed,
)
from interviewbuddy_cli.plugin_host import LocalPluginError, LocalPluginHost  # noqa: F401
from interviewbuddy_cli.privacy_guard import (  # noqa: F401
    PRIVACY_BLOCKLIST_ERROR_CODE,
    PrivacyBlocklistError,
    check_privacy_blocklist,
    scan_arguments_for_blocked_paths,
    scrub_outbound_payload,
)
from interviewbuddy_cli.runtime_upgrade import (  # noqa: F401
    PROCESS_BUNDLE_FINGERPRINTS,
    PROCESS_COMBINED_FINGERPRINT,
    check_disk_code_drift,
    compute_installed_bundle_fingerprints,
    is_auto_upgrade_enabled,
    perform_same_origin_self_upgrade,
    spawn_detached_daemon_process,
)
from interviewbuddy_cli.state_db import ensure_ib_layout, load_config, load_device_policy  # noqa: F401

logger = logging.getLogger(__name__)


class EdgeDaemonWsClient(
    DaemonRpcDispatchMixin,
    DaemonCurriculumRpcMixin,
    DaemonCodeRpcMixin,
    DaemonSearchRpcMixin,
    DaemonRepoRpcMixin,
    DaemonExecRpcMixin,
):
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
        docker_probe: Callable[[], bool] | None = None,
        git_probe: Callable[[], bool] | None = None,
        policy_watch_interval_s: float = 2.0,
        sandbox_pool: Any = None,
        enable_sandbox_warm_pool: bool = True,
    ) -> None:
        self.ib_home = ensure_ib_layout(ib_home)
        cfg = load_config(self.ib_home)
        self.server_url = (server_url or str(cfg.get("server_url") or "http://127.0.0.1:8000")).rstrip("/")
        self.ws_url = derive_ws_url(self.server_url)
        kc = KeychainStore(fallback_path=self.ib_home / ".credentials")
        self.keychain = kc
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
        self._docker_probe = docker_probe or probe_docker_available
        self._git_probe = git_probe or probe_git_available
        self._sandbox_pool_mgr = DaemonSandboxPoolManager(
            pool=sandbox_pool,
            enabled=enable_sandbox_warm_pool,
            docker_probe=self._docker_probe,
        )
        self._process_started_at = _utc_iso()
        self.plugin_host = LocalPluginHost(self.ib_home, home_dir=self.home_dir)

        self._ws: Any = None
        self._connection_epoch: int | None = None
        self._local_connect_seq: int = 0
        self._send_lock = asyncio.Lock()
        self._drain_lock = asyncio.Lock()
        self._upgrade_lock = asyncio.Lock()
        self._drain_task: asyncio.Task[Any] | None = None
        self._drain_pending = False
        self._respawn_scheduled = False
        self._connected_event = asyncio.Event()
        self._hello_ack_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._pending_approvals: dict[str, dict[str, Any]] = {}
        self._cloud_plugin_policies: dict[str, dict[str, Any]] = {}
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self._rpc_tasks: dict[str, asyncio.Task[Any]] = {}
        self._policy_watch_interval_s = max(0.1, float(policy_watch_interval_s))
        self._scan_jobs: dict[str, dict[str, Any]] = {}

    def _is_auto_upgrade_active(self) -> bool:
        return False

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
        current_task = asyncio.current_task()
        tasks_to_cancel: list[asyncio.Task[Any]] = []
        seen_ids: set[int] = set()
        for task in (*list(self._rpc_tasks.values()), *list(self._active_tasks)):
            if task is not current_task and id(task) not in seen_ids:
                seen_ids.add(id(task))
                tasks_to_cancel.append(task)
        self._rpc_tasks.clear()
        self._active_tasks.clear()
        for task in tasks_to_cancel:
            if not task.done():
                task.cancel()
        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)
        ws = self._ws
        if ws is not None:
            with suppress(Exception):
                await ws.close()
        await self._sandbox_pool_mgr.shutdown()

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
        docker_ok = bool(self._docker_probe())
        git_ok = bool(self._git_probe())
        advertised_methods = set(SUPPORTED_RPC_METHODS)
        if not docker_ok:
            advertised_methods.discard("sandbox_run")
        capabilities = [
            "codekit",
            "wss",
            "local_plugins",
            "local_llm_proxy",
            "heterogeneous_docs",
            "readonly_exec",
            "source_disclosure_v1",
        ]
        if git_ok:
            capabilities.append("git")
        if docker_ok:
            capabilities.append("docker")
        return {
            "type": "hello",
            "protocol_version": PROTOCOL_VERSION,
            "rpc_methods": sorted(advertised_methods),
            "cli_fingerprint": PROCESS_BUNDLE_FINGERPRINTS["cli_fingerprint"],
            "codekit_fingerprint": PROCESS_BUNDLE_FINGERPRINTS["codekit_fingerprint"],
            "combined_fingerprint": PROCESS_COMBINED_FINGERPRINT,
            "auto_upgrade": self._is_auto_upgrade_active(),
            "policy_mode": pol_status["policy_mode"],
            "authorized_roots": roots,
            "managed_repos": managed,
            "capabilities": sorted(capabilities),
            "plugins": self.plugin_host.export_public_manifests(),
            "local_models": list_local_model_descriptors(self.keychain),
            "local_author_runners": export_agent_card_runners(self.ib_home),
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
            self._connection_epoch = None
            self._local_connect_seq += 1
            self._connected_event.set()
            await self._send_json(self._build_hello_frame())
            ack: dict[str, Any] = {}
            deadline = time.monotonic() + 8.0
            got_pong = False
            await self._send_json({"type": "ping", "nonce": "init", "ts_ms": int(time.time() * 1000)})
            while time.monotonic() < deadline and (not ack or not got_pong):
                raw = await asyncio.wait_for(ws.recv(), timeout=max(0.5, deadline - time.monotonic()))
                msg = json.loads(raw)
                mtype = msg.get("type")
                if mtype == "welcome":
                    self._record_server_epoch(msg)
                elif mtype == "ping":
                    await self._send_json({"type": "pong", "nonce": msg.get("nonce"), "ts_ms": msg.get("ts_ms")})
                elif mtype == "pong":
                    got_pong = True
                elif mtype == "hello_ack":
                    self._record_server_epoch(msg)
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
        try:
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
                    self._connection_epoch = None
                    self._local_connect_seq += 1
                    for entry in list(self._pending_approvals.values()):
                        fut = entry.get("future") if isinstance(entry, dict) else entry
                        if fut is not None and not fut.done():
                            fut.set_result("disconnected")
                    self._pending_approvals.clear()
                    rpc_tasks = list(self._rpc_tasks.values())
                    self._rpc_tasks.clear()
                    for task in rpc_tasks:
                        if not task.done():
                            task.cancel()
                    if rpc_tasks:
                        await asyncio.gather(*rpc_tasks, return_exceptions=True)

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
        finally:
            await self._sandbox_pool_mgr.shutdown()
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
        attempts = _ws_connect_attempts(self.ws_url)
        ws_cm = None
        ws = None
        last_exc: Exception | None = None
        for idx, extra in enumerate(attempts):
            timeout_s = 5.0 if (idx == 0 and len(attempts) > 1) else 10.0
            cm = websockets.connect(
                self.ws_url,
                additional_headers=headers,
                open_timeout=timeout_s,
                ping_interval=15.0,
                ping_timeout=15.0,
                **extra,
            )
            try:
                ws = await cm.__aenter__()
                ws_cm = cm
                break
            except Exception as exc:
                last_exc = exc
                with suppress(Exception):
                    await cm.__aexit__(type(exc), exc, exc.__traceback__)
        if ws is None or ws_cm is None:
            raise last_exc or RuntimeError(f"Failed to connect to {self.ws_url}")
        try:
            self._ws = ws
            self._connection_epoch = None
            self._local_connect_seq += 1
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
            self._sandbox_pool_mgr.schedule_warmup(active_tasks=self._active_tasks, dev_agent_mod=device_agent)

            stop_waiter = asyncio.create_task(self._stop_event.wait())
            watch_task = asyncio.create_task(self._policy_watch_loop())
            recv_task: asyncio.Task[Any] | None = None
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
                        recv_task = None
                        break
                    raw_msg = recv_task.result()
                    recv_task = None
                    if isinstance(raw_msg, bytes):
                        raw_msg = raw_msg.decode("utf-8", errors="replace")
                    msg = json.loads(raw_msg)
                    if not isinstance(msg, dict):
                        continue
                    await self._dispatch_incoming_frame(msg)
            finally:
                if recv_task is not None:
                    if not recv_task.done():
                        recv_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await recv_task
                watch_task.cancel()
                stop_waiter.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await watch_task
                with suppress(asyncio.CancelledError):
                    await stop_waiter
        finally:
            with suppress(Exception):
                await ws_cm.__aexit__(None, None, None)


__all__ = [
    "EdgeDaemonWsClient",
    "PROTOCOL_VERSION",
    "SUPPORTED_RPC_METHODS",
    "derive_ws_url",
    "dispatch_uri_action",
    "install_daemon_autostart",
    "install_uri_handler",
    "parse_safe_uri",
    "read_daemon_state",
    "restart_daemon",
    "start_daemon_background",
    "stop_daemon",
    "uninstall_daemon_autostart",
    "write_daemon_state",
]
