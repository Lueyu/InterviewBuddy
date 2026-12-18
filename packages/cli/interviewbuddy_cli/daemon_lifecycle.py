"""Edge WebSocket daemon lifecycle, state persistence, host capability probes, and URL helpers."""
from __future__ import annotations

import inspect
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import websockets

from interviewbuddy_cli.runtime_upgrade import compute_installed_bundle_fingerprints
from interviewbuddy_cli.state_db import load_config

REMOTE_LOCAL_ONLY_METHODS = frozenset(
    {"self_upgrade", "local_repair", "local_agent_run", "run_local_command", "deep_research"}
)

PROTOCOL_VERSION = 2
SUPPORTED_RPC_METHODS: frozenset[str] = frozenset(
    {
        "call_local_plugin",
        "deep_scan_start",
        "deep_scan_status",
        "fast_search",
        "git_forensics",
        "list_tree",
        "llm_complete",
        "local_diagnose",
        "query_local_code_evidence",
        "read_skeletons",
        "read_slices",
        "read_symbol_slice",
        "repo_resolve_or_fetch",
        "repo_resolve_or_fetch_v2",
        "run_readonly_command",
        "sandbox_run",
        "search_text",
    }
)
_CLONE_SLUG_HASH_RE = re.compile(r"-[0-9a-fA-F]{10}$")
_MAX_SLICE_LINES = 150
_MAX_SLICES_PER_CALL = 12
_MAX_FILE_READ_BYTES = 2_000_000


def _daemon_attr(name: str, default: Any) -> Any:
    """Resolve a collaborator via `interviewbuddy_cli.daemon_ws` to keep monkeypatches working."""
    mod = sys.modules.get("interviewbuddy_cli.daemon_ws")
    if mod is not None:
        return getattr(mod, name, default)
    return default


def _local_action_required() -> dict[str, Any]:
    return {
        "_rpc_error": True,
        "error_code": "LOCAL_ACTION_REQUIRED",
        "message": "Start this action yourself in a trusted local terminal; remote approval and force cannot enable it.",
    }


def probe_docker_available(*, timeout_s: float = 2.0) -> bool:
    """Actively probe whether a usable local Docker daemon is reachable for `sandbox_run`."""
    shutil_mod = _daemon_attr("shutil", shutil)
    subprocess_mod = _daemon_attr("subprocess", subprocess)
    docker_bin = shutil_mod.which("docker")
    if not docker_bin:
        return False
    try:
        creationflags = getattr(subprocess_mod, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        proc = subprocess_mod.run(
            [docker_bin, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            shell=False,
            creationflags=creationflags,
        )
        return proc.returncode == 0 and bool((proc.stdout or "").strip())
    except (OSError, subprocess.SubprocessError):
        return False


def probe_git_available() -> bool:
    """Check whether `git` executable is available on this host."""
    shutil_mod = _daemon_attr("shutil", shutil)
    return bool(shutil_mod.which("git"))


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
    ws_mod = _daemon_attr("websockets", websockets)
    params = inspect.signature(ws_mod.connect).parameters
    if "proxy" in params and (_is_loopback_ws_url(ws_url) or os.environ.get("IB_WS_DIRECT") == "1"):
        return {"proxy": None}
    return {}


def _ws_connect_attempts(ws_url: str) -> list[dict[str, Any]]:
    """Prefer direct TCP/TLS connection first (avoids unnecessary proxy roundtrips), falling back to system proxy."""
    ws_mod = _daemon_attr("websockets", websockets)
    params = inspect.signature(ws_mod.connect).parameters
    if "proxy" not in params:
        return [{}]
    if _is_loopback_ws_url(ws_url) or os.environ.get("IB_WS_DIRECT") == "1":
        return [{"proxy": None}]
    return [{"proxy": None}, {}]


def _is_pid_running(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes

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
    is_running_fn = _daemon_attr("_is_pid_running", _is_pid_running)
    alive = is_running_fn(int(pid)) if isinstance(pid, int) else False
    if not alive and data.get("status") == "running":
        data["status"] = "stopped"
        data["transport"] = "offline"
    data["running"] = alive
    return data


def start_daemon_background(ib_home: Path, *, force_restart: bool = False) -> dict[str, Any]:
    read_state_fn = _daemon_attr("read_daemon_state", read_daemon_state)
    compute_fp_fn = _daemon_attr("compute_installed_bundle_fingerprints", compute_installed_bundle_fingerprints)
    stop_fn = _daemon_attr("stop_daemon", stop_daemon)
    subprocess_mod = _daemon_attr("subprocess", subprocess)
    load_cfg_fn = _daemon_attr("load_config", load_config)
    derive_url_fn = _daemon_attr("derive_ws_url", derive_ws_url)
    write_state_fn = _daemon_attr("write_daemon_state", write_daemon_state)
    protocol_version = _daemon_attr("PROTOCOL_VERSION", PROTOCOL_VERSION)

    existing = read_state_fn(ib_home)
    disk_fp = compute_fp_fn()["combined_fingerprint"]
    if existing.get("running") and existing.get("pid"):
        running_fp = str(existing.get("code_fingerprint") or "")
        running_pv = existing.get("protocol_version")
        stale = (
            force_restart
            or not running_fp
            or (disk_fp and running_fp != disk_fp)
            or (running_pv != protocol_version)
        )
        if not stale:
            return {
                **existing,
                "already_running": True,
                "hint": "守护进程已在运行，未重启。`policy add` 会自动热同步；如需强制重启请执行 `interviewbuddy daemon restart`。",
            }
        stop_fn(ib_home)
    log_path = ib_home / "logs" / "daemon.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "interviewbuddy_cli.main", "--ib-home", str(ib_home), "daemon", "start", "--foreground"]
    kwargs: dict[str, Any] = {"stdin": subprocess_mod.DEVNULL, "shell": False, "close_fds": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess_mod, "DETACHED_PROCESS", 0)
            | getattr(subprocess_mod, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess_mod, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True
    with log_path.open("a", encoding="utf-8") as log_fh:
        kwargs["stdout"] = log_fh
        kwargs["stderr"] = log_fh
        proc = subprocess_mod.Popen(cmd, **kwargs)
    cfg = load_cfg_fn(ib_home)
    server_url = str(cfg.get("server_url") or "http://127.0.0.1:8000")
    now_iso = _utc_iso()
    state = {
        "pid": int(proc.pid),
        "running": True,
        "status": "starting",
        "transport": "wss",
        "protocol_version": protocol_version,
        "code_fingerprint": disk_fp,
        "server_url": server_url,
        "ws_url": derive_url_fn(server_url),
        "process_started_at": now_iso,
        "started_at": now_iso,
        "updated_at": now_iso,
    }
    write_state_fn(ib_home, state)
    return state


def stop_daemon(ib_home: Path) -> dict[str, Any]:
    read_state_fn = _daemon_attr("read_daemon_state", read_daemon_state)
    is_running_fn = _daemon_attr("_is_pid_running", _is_pid_running)
    subprocess_mod = _daemon_attr("subprocess", subprocess)
    write_state_fn = _daemon_attr("write_daemon_state", write_daemon_state)

    state = read_state_fn(ib_home)
    pid = state.get("pid")
    if isinstance(pid, int) and is_running_fn(pid):
        if sys.platform == "win32":
            subprocess_mod.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                shell=False,
                creationflags=getattr(subprocess_mod, "CREATE_NO_WINDOW", 0),
            )
        else:
            with suppress(OSError):
                os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and is_running_fn(pid):
            time.sleep(0.1)
    stopped = {**state, "running": False, "status": "stopped", "transport": "offline", "stopped_at": _utc_iso()}
    write_state_fn(ib_home, stopped)
    return stopped


def restart_daemon(ib_home: Path) -> dict[str, Any]:
    stop_fn = _daemon_attr("stop_daemon", stop_daemon)
    start_fn = _daemon_attr("start_daemon_background", start_daemon_background)
    stop_fn(ib_home)
    return start_fn(ib_home, force_restart=True)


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
