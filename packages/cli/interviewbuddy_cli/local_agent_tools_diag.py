"""Tier 0 read-only diagnostic helpers and tools for the local agent toolset."""
from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx

from interviewbuddy_cli.byok_sync import NoModelKeyError, resolve_model_execution_plan
from interviewbuddy_cli.host_policy import evaluate_host_policy
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_agent_tools_types import LocalAgentContext
from interviewbuddy_cli.local_policy import (
    get_policy_status,
    list_managed_repos,
    load_device_policy,
)
from interviewbuddy_cli.privacy_guard import scrub_outbound_payload
from interviewbuddy_cli.runtime_upgrade import (
    PROCESS_BUNDLE_FINGERPRINTS,
    check_disk_code_drift,
    fetch_server_bundle_manifest,
    is_auto_upgrade_enabled,
    read_upgrade_state,
)
from interviewbuddy_cli.state_db import ensure_ib_layout, load_config

_PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy")
_MAX_CMD_OUTPUT_CHARS = 6000


def _run_subprocess_safe(argv: list[str], *, cwd: Path | None = None, timeout: float = 15.0) -> dict[str, Any]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
            creationflags=creationflags,
        )
        return {
            "ok": proc.returncode == 0,
            "exit_code": int(proc.returncode),
            "stdout": scrub_outbound_payload((proc.stdout or "")[:_MAX_CMD_OUTPUT_CHARS]),
            "stderr": scrub_outbound_payload((proc.stderr or "")[:_MAX_CMD_OUTPUT_CHARS]),
            "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "error_code": "BINARY_NOT_FOUND",
            "message": f"Executable not found on PATH: {argv[0]!r}",
            "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "error_code": "COMMAND_TIMEOUT",
            "message": f"Command timed out after {timeout:.0f}s: {argv[0]!r}",
            "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
        }


def _safe_proxy_env_summary() -> dict[str, str]:
    out: dict[str, str] = {}
    for key in _PROXY_ENV_KEYS:
        val = os.environ.get(key)
        if not val:
            continue
        if key.lower() == "no_proxy":
            out[key] = str(scrub_outbound_payload(val))[:200]
        else:
            out[key] = "<configured>"
    return out


def _detect_byok_summary(ib_home: Path) -> dict[str, Any]:
    kc = KeychainStore(fallback_path=ib_home / ".credentials")
    try:
        plan = resolve_model_execution_plan(ib_home, kc)
        return {
            "configured": True,
            "plan": plan.plan,
            "source": plan.source,
            "provider": plan.provider,
            "model": plan.model,
            "direct_vendor_call": bool(plan.direct_vendor_call),
        }
    except NoModelKeyError:
        return {"configured": False, "plan": None, "direct_vendor_call": False}


def _list_local_daemon_processes() -> list[dict[str, Any]]:
    """Best-effort list of running `interviewbuddy_cli` processes on this host (non-fatal if restricted)."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        if sys.platform == "win32":
            ps_script = (
                "Get-CimInstance Win32_Process | "
                "Where-Object { $_.CommandLine -match 'interviewbuddy_cli' } | "
                "Select-Object ProcessId,ParentProcessId,CreationDate,CommandLine | "
                "ConvertTo-Json -Compress"
            )
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=6.0,
                shell=False,
                creationflags=creationflags,
            )
            if res.returncode != 0 or not (res.stdout or "").strip():
                return []
            import json

            parsed = json.loads(res.stdout)
            rows = parsed if isinstance(parsed, list) else [parsed]
            out: list[dict[str, Any]] = []
            for row in rows[:12]:
                if not isinstance(row, dict):
                    continue
                out.append(
                    {
                        "pid": row.get("ProcessId"),
                        "ppid": row.get("ParentProcessId"),
                        "created": str(row.get("CreationDate") or "")[:40],
                        "cmd": str(scrub_outbound_payload(str(row.get("CommandLine") or "")))[:240],
                    }
                )
            return out
        res = subprocess.run(
            ["ps", "-eo", "pid,ppid,etime,args"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5.0,
            shell=False,
        )
        if res.returncode != 0:
            return []
        out_posix: list[dict[str, Any]] = []
        for ln in (res.stdout or "").splitlines():
            if "interviewbuddy_cli" in ln and "ps -eo" not in ln:
                parts = ln.strip().split(None, 3)
                if len(parts) == 4:
                    out_posix.append(
                        {
                            "pid": int(parts[0]) if parts[0].isdigit() else parts[0],
                            "ppid": int(parts[1]) if parts[1].isdigit() else parts[1],
                            "elapsed": parts[2],
                            "cmd": str(scrub_outbound_payload(parts[3]))[:240],
                        }
                    )
        return out_posix[:12]
    except Exception:
        return []


async def _tool_inspect_daemon_runtime(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    from interviewbuddy_cli.daemon_ws import PROTOCOL_VERSION, SUPPORTED_RPC_METHODS, read_daemon_state

    include_procs = bool(params.get("include_processes", True))
    ib_home = ensure_ib_layout(ctx.ib_home)
    cfg = load_config(ib_home)
    pol = get_policy_status(ib_home)
    daemon_state = read_daemon_state(ib_home)
    drift = check_disk_code_drift()
    up_state = read_upgrade_state(ib_home)

    ws_ver = ""
    with suppress(Exception):
        import websockets

        ws_ver = str(getattr(websockets, "__version__", ""))

    git_ver = ""
    git_res = await asyncio.to_thread(_run_subprocess_safe, ["git", "--version"], timeout=5.0)
    if git_res.get("ok"):
        git_ver = str(git_res.get("stdout") or "").strip()

    rg_path = shutil.which("rg") or ""
    shim_path = shutil.which("interviewbuddy") or ""
    procs = await asyncio.to_thread(_list_local_daemon_processes) if include_procs else []

    # Check if running daemon.json fingerprint lags behind current disk code
    daemon_fp = str(daemon_state.get("code_fingerprint") or "")
    daemon_pv = daemon_state.get("protocol_version")
    daemon_stale_vs_disk = bool(
        daemon_state.get("running")
        and (
            (daemon_fp and drift["disk_fingerprint"] and daemon_fp != drift["disk_fingerprint"])
            or (not daemon_fp)
            or (isinstance(daemon_pv, int) and daemon_pv < PROTOCOL_VERSION)
        )
    )

    return scrub_outbound_payload(
        {
            "ok": True,
            "ib_home": str(ib_home),
            "platform": sys.platform,
            "python_version": sys.version.split()[0],
            "python_executable": sys.executable,
            "shim_path": shim_path,
            "websockets_version": ws_ver,
            "git_version": git_ver,
            "rg_available": bool(rg_path),
            "proxy_env": _safe_proxy_env_summary(),
            "protocol_version": PROTOCOL_VERSION,
            "supported_rpc_methods": sorted(SUPPORTED_RPC_METHODS),
            "auto_upgrade_enabled": is_auto_upgrade_enabled(ib_home),
            "config": {
                "server_url": str(cfg.get("server_url") or ctx.server_url or ""),
                "device_id": cfg.get("device_id"),
                "device_name": str(cfg.get("device_name") or ""),
                "workspace_id": cfg.get("workspace_id"),
                "byok_sync_enabled": bool(cfg.get("byok_sync_enabled", False)),
            },
            "byok": _detect_byok_summary(ib_home),
            "policy": {
                "policy_mode": pol["policy_mode"],
                "authorized_roots": [
                    {"alias": r["alias"], "name": Path(str(r["path"])).name}
                    for r in (pol.get("authorized_roots") or ())[:24]
                ],
                "managed_repos": [
                    {"alias": r["alias"], "name": Path(str(r["path"])).name}
                    for r in list_managed_repos(ib_home, home_dir=ctx.home_dir)[:24]
                ],
            },
            "daemon_state": daemon_state,
            "daemon_stale_vs_disk": daemon_stale_vs_disk,
            "code_drift": drift,
            "process_fingerprints": dict(PROCESS_BUNDLE_FINGERPRINTS),
            "upgrade_state": up_state,
            "running_cli_processes": procs,
        }
    )


async def _tool_inspect_local_logs(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    ib_home = ensure_ib_layout(ctx.ib_home)
    logs_dir = (ib_home / "logs").resolve()
    filename = str(params.get("filename") or "daemon.log").strip()
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return {"ok": False, "error_code": "INVALID_LOG_FILENAME", "message": f"Invalid log filename: {filename!r}"}
    target = (logs_dir / filename).resolve(strict=False)
    if logs_dir not in target.parents or not target.is_file():
        available = sorted(p.name for p in logs_dir.glob("*") if p.is_file()) if logs_dir.is_dir() else []
        return {
            "ok": False,
            "error_code": "LOG_NOT_FOUND",
            "message": f"Log file not found: {filename}",
            "available_logs": available[:20],
        }
    tail_lines = max(1, min(int(params.get("tail_lines") or 80), 150))
    raw_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    excerpt = "\n".join(raw_lines[-tail_lines:])
    return {
        "ok": True,
        "filename": target.name,
        "total_lines": len(raw_lines),
        "size_bytes": target.stat().st_size,
        "tail": scrub_outbound_payload(excerpt[-6000:]),
    }


async def _tool_probe_environment(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    probe = str(params.get("probe") or "server_health").strip().lower()
    target = str(params.get("target") or "").strip()
    ib_home = ensure_ib_layout(ctx.ib_home)
    cfg = load_config(ib_home)
    server_url = (ctx.server_url or str(cfg.get("server_url") or "")).strip().rstrip("/")

    if probe == "server_health":
        if not server_url:
            return {"ok": False, "error_code": "SERVER_URL_MISSING", "message": "No server_url configured."}

        def _do_health() -> dict[str, Any]:
            own = ctx.http_client is None
            from interviewbuddy_cli.runtime_upgrade import _bypass_proxy_for_url, build_same_origin_download_url

            h_url = build_same_origin_download_url(server_url, "/healthz")
            client = ctx.http_client or httpx.Client(timeout=10.0, trust_env=not _bypass_proxy_for_url(h_url))
            try:
                t0 = time.perf_counter()
                resp = client.get(h_url)
                health_ok = resp.status_code == 200
                health_body: Any = None
                with suppress(Exception):
                    health_body = resp.json()
                manifest: dict[str, Any] | None = None
                manifest_err: str | None = None
                try:
                    manifest = fetch_server_bundle_manifest(server_url, http_client=client)
                except Exception as exc:
                    manifest_err = f"{type(exc).__name__}: {str(exc)[:180]}"
                drift = check_disk_code_drift()
                server_fp = str((manifest or {}).get("combined_fingerprint") or "")
                return {
                    "ok": health_ok,
                    "server_url": server_url,
                    "health_status_code": resp.status_code,
                    "health_body": health_body,
                    "latency_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
                    "server_bundle_manifest": manifest,
                    "manifest_error": manifest_err,
                    "server_vs_disk_mismatch": bool(server_fp and drift["disk_fingerprint"] and server_fp != drift["disk_fingerprint"]),
                    "disk_vs_memory_mismatch": drift["drifted"],
                }
            finally:
                if own:
                    client.close()

        try:
            return scrub_outbound_payload(await asyncio.to_thread(_do_health))
        except Exception as exc:
            return {"ok": False, "error_code": "SERVER_UNREACHABLE", "message": scrub_outbound_payload(str(exc))[:300]}

    if probe == "git_ls_remote":
        if not target:
            return {"ok": False, "error_code": "INVALID_PARAMS", "message": "git_ls_remote requires target URL."}
        policy = load_device_policy(ib_home)
        trusted_pub = list(policy.get("trusted_public_hosts") or ()) + list(policy.get("trusted_hosts") or ())
        trusted_priv = list(policy.get("trusted_private_hosts") or ())
        dec = await asyncio.to_thread(
            evaluate_host_policy,
            target,
            trusted_hosts=trusted_pub,
            trusted_private_hosts=trusted_priv,
            config_path=ib_home / "device.yaml",
        )
        if not dec.allowed:
            return {"ok": False, "error_code": dec.reason_code, "message": dec.message}
        res = await asyncio.to_thread(_run_subprocess_safe, ["git", "ls-remote", "--heads", target], timeout=12.0)
        lines = [ln for ln in str(res.get("stdout") or "").splitlines() if ln.strip()]
        return {
            "ok": bool(res.get("ok")),
            "host": dec.host,
            "branches_sample": lines[:12],
            "stderr": res.get("stderr", ""),
            "error_code": res.get("error_code"),
            "elapsed_ms": res.get("elapsed_ms", 0),
        }

    if probe == "index_health":
        idx_dir = ib_home / "index"
        results: list[dict[str, Any]] = []
        if idx_dir.is_dir():
            for db_file in sorted(idx_dir.glob("*.sqlite"))[:30]:
                status = "ok"
                detail = ""
                try:
                    con = sqlite3.connect(str(db_file))
                    try:
                        row = con.execute("PRAGMA quick_check").fetchone()
                        if not row or str(row[0]).lower() != "ok":
                            status = "corrupt"
                            detail = str(row[0] if row else "empty")
                    finally:
                        con.close()
                except Exception as exc:
                    status = "corrupt"
                    detail = f"{type(exc).__name__}: {str(exc)[:140]}"
                results.append(
                    {"file": db_file.name, "size_bytes": db_file.stat().st_size, "status": status, "detail": detail}
                )
        corrupt_files = [r["file"] for r in results if r["status"] != "ok"]
        return {"ok": len(corrupt_files) == 0, "index_files": results, "corrupt_files": corrupt_files}

    if probe == "find_local_repo":
        needle = target.lower()
        pol = get_policy_status(ib_home)
        matches: list[dict[str, Any]] = []
        for item in pol.get("authorized_roots") or ():
            alias = str(item.get("alias") or "")
            p_str = str(item.get("path") or "")
            if not needle or needle in alias.lower() or needle in Path(p_str).name.lower():
                matches.append({"source": "authorized_root", "alias": alias, "name": Path(p_str).name, "exists": Path(p_str).is_dir()})
        for item in list_managed_repos(ib_home, home_dir=ctx.home_dir):
            alias = str(item.get("alias") or "")
            p_str = str(item.get("path") or "")
            if not needle or needle in alias.lower() or needle in Path(p_str).name.lower():
                has_lock = (Path(p_str) / ".git" / "index.lock").exists()
                matches.append({"source": "managed_clone", "alias": alias, "name": Path(p_str).name, "has_git_lock": has_lock})
        return {"ok": True, "query": target, "matches": matches[:20]}

    return {"ok": False, "error_code": "UNKNOWN_PROBE", "message": f"Unsupported probe: {probe!r}"}


__all__ = [
    "_MAX_CMD_OUTPUT_CHARS",
    "_PROXY_ENV_KEYS",
    "_detect_byok_summary",
    "_list_local_daemon_processes",
    "_run_subprocess_safe",
    "_safe_proxy_env_summary",
    "_tool_inspect_daemon_runtime",
    "_tool_inspect_local_logs",
    "_tool_probe_environment",
]
