"""Unified Tiered Local Agent Toolset (Tier 0 Diagnostics/Code, Tier 1 Bounded Repairs, Tier 2 Approval-Gated Shell).

Shared by BOTH:
1. Local standalone ReAct Agent (`interviewbuddy agent` / `interviewbuddy research --deep`)
2. Cloud-delegated Edge WSS RPCs (`local_diagnose`, `local_repair`, `local_agent_run`, `run_local_command`)

Security invariants (hardcoded, never overridable from cloud):
- Every file/path/command argument passes `privacy_guard` (`.ssh`, `.env`, `.aws`, `.credentials`, browser cookies, etc. physically denied).
- Every tool observation is scrubbed with `scrub_outbound_payload`.
- `self_upgrade_cli` ONLY downloads from the local device's pinned `config.toml:server_url` with exact SHA-256 verification.
- Tier 2 `run_local_command` over remote WSS ALWAYS requires explicit Cross-Device `Ask` Approval regardless of `policy_mode`.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx
from codekit import LocalRepoSourceProvider
from codekit.exec_readonly import run_readonly_command as codekit_run_readonly
from codekit.fast_repo import build_zero_index_repo_map, fast_grep_repo
from codekit.indexer import RepoStructuralIndex
from codekit.sources import redact_source

from interviewbuddy_cli.byok_sync import NoModelKeyError, resolve_model_execution_plan, sync_cloud_byok
from interviewbuddy_cli.host_policy import evaluate_host_policy
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_policy import (
    MANAGED_REPOS_DIR_NAME,
    add_policy_root,
    evaluate_edge_path_access,
    get_policy_mode,
    get_policy_status,
    list_managed_repos,
    load_device_policy,
    save_device_policy,
)
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    check_privacy_blocklist,
    scan_arguments_for_blocked_paths,
    scrub_outbound_payload,
)
from interviewbuddy_cli.runtime_upgrade import (
    PROCESS_BUNDLE_FINGERPRINTS,
    check_disk_code_drift,
    fetch_server_bundle_manifest,
    is_auto_upgrade_enabled,
    perform_same_origin_self_upgrade,
    read_upgrade_state,
)
from interviewbuddy_cli.state_db import ensure_ib_layout, load_config, repo_index_path

ToolTier = Literal["T0", "T1", "T2"]
ApprovalCallback = Callable[[str, str, str], Awaitable[tuple[bool, str | None]]]
ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]

_PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy")
_DANGEROUS_BINARIES: frozenset[str] = frozenset(
    {"format", "diskpart", "bcdedit", "shutdown", "reboot", "halt", "poweroff", "mkfs", "dd", "fdisk", "reg", "cipher", "vssadmin"}
)
_CATASTROPHIC_RM_RE = re.compile(r"(?:^|\s)(?:/|\*|[A-Za-z]:[/\\]?|~)(?:\s|$)")
_MAX_SLICE_LINES = 200
_MAX_SLICES_PER_CALL = 12
_MAX_CMD_OUTPUT_CHARS = 6000
_TRUSTED_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{1,180}$")


@dataclass
class LocalAgentContext:
    ib_home: Path
    home_dir: Path | None = None
    server_url: str = ""
    device_token: str = ""
    mode: Literal["local_cli", "remote_wss"] = "local_cli"
    allow_repair: bool = True
    allow_shell: bool = True
    auto_approve_local_shell: bool = False
    approval_callback: ApprovalCallback | None = None
    progress_callback: ProgressCallback | None = None
    roots_sync_callback: Callable[[], Awaitable[None]] | None = None
    respawn_callback: Callable[[], Awaitable[dict[str, Any]]] | None = None
    http_client: httpx.Client | None = None
    pip_installer: Callable[[Path, Path], dict[str, Any]] | None = None
    repo_root_override: Path | None = None
    prebuilt_index: Path | None = None
    inspect_slice: Callable[[str, str, int, int], None] | None = None
    subagent_runner: Callable[[str, list[str]], Awaitable[dict[str, Any]]] | None = None


@dataclass(frozen=True)
class LocalToolSpec:
    name: str
    tier: ToolTier
    group: Literal["diagnose", "repair", "shell", "code"]
    description: str
    parameters: dict[str, Any]
    handler: Callable[[LocalAgentContext, Mapping[str, Any]], Awaitable[dict[str, Any]]]

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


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


def _resolve_code_repo(ctx: LocalAgentContext, repo_arg: str | None) -> tuple[Path | None, dict[str, Any] | None]:
    if ctx.repo_root_override is not None:
        root = ctx.repo_root_override.resolve()
        chk = check_privacy_blocklist(root, home_dir=ctx.home_dir)
        if not chk.allowed:
            return None, {"ok": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}
        return root, None
    policy = load_device_policy(ctx.ib_home)
    dec = evaluate_edge_path_access(policy, repo=repo_arg, ib_home=ctx.ib_home, home_dir=ctx.home_dir)
    if not dec.allowed or dec.resolved_path is None:
        return None, {
            "ok": False,
            "error_code": dec.error_code or "REPO_NOT_FOUND",
            "message": dec.message or f"Repository not found in authorized or managed roots: {repo_arg or '(default)'}",
        }
    repo_root = dec.resolved_path.resolve()
    chk = check_privacy_blocklist(repo_root, home_dir=ctx.home_dir)
    if not chk.allowed:
        return None, {"ok": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}
    return repo_root, None


# ── Tier 0: Read-Only Diagnostic & Code Tools ─────────────────────────────────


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


async def _tool_code_list_tree(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    repo_root, err = _resolve_code_repo(ctx, str(params.get("repo") or "") or None)
    if err is not None or repo_root is None:
        return err or {"ok": False, "error_code": "REPO_NOT_FOUND", "message": "Repo not found."}
    rel_path = str(params.get("path") or "").strip()
    max_depth = max(1, min(int(params.get("max_depth") or 3), 8))
    limit = max(1, min(int(params.get("limit") or 180), 400))
    rmap = await asyncio.to_thread(
        lambda: build_zero_index_repo_map(
            repo_root, path_prefix=rel_path, max_depth=max_depth, limit=limit
        )
    )
    entries = [
        e
        for e in (rmap.get("entries") or ())
        if e.get("path") and check_privacy_blocklist(repo_root / str(e["path"]), home_dir=ctx.home_dir).allowed
    ]
    hotspots = [
        h
        for h in (rmap.get("hotspot_files") or ())
        if h.get("path") and check_privacy_blocklist(repo_root / str(h["path"]), home_dir=ctx.home_dir).allowed
    ]
    key_files = [
        kf
        for kf in (rmap.get("key_files") or ())
        if check_privacy_blocklist(repo_root / str(kf), home_dir=ctx.home_dir).allowed
    ]
    return scrub_outbound_payload(
        {
            "ok": True,
            "repo": repo_root.name,
            "total": int(rmap.get("total") or len(entries)),
            "languages": rmap.get("languages") or [],
            "directory_summary": rmap.get("directory_summary") or [],
            "key_files": key_files,
            "hotspot_files": hotspots,
            "entries": entries[:limit],
            "truncated": bool(rmap.get("truncated")),
        }
    )


async def _tool_code_read_skeletons(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    repo_root, err = _resolve_code_repo(ctx, str(params.get("repo") or "") or None)
    if err is not None or repo_root is None:
        return err or {"ok": False, "error_code": "REPO_NOT_FOUND", "message": "Repo not found."}
    raw_paths = params.get("paths") or []
    if not isinstance(raw_paths, list) or not raw_paths:
        return {"ok": False, "error_code": "INVALID_PARAMS", "message": "`paths` must be a non-empty list."}
    safe_paths: list[str] = []
    for raw_p in raw_paths[:12]:
        rel = str(raw_p or "").replace("\\", "/").strip().lstrip("/")
        if not rel or ".." in rel.split("/"):
            continue
        full = (repo_root / rel).resolve(strict=False)
        if repo_root not in full.parents and full != repo_root:
            continue
        if not check_privacy_blocklist(full, home_dir=ctx.home_dir).allowed:
            continue
        safe_paths.append(rel)
    if not safe_paths:
        return {"ok": False, "error_code": "NO_ALLOWED_PATHS", "message": "No valid non-blocked paths provided."}
    res = await asyncio.to_thread(
        LocalRepoSourceProvider(repo_root, allow_excerpts=True).read_skeletons,
        paths=safe_paths, inspect_source=ctx.inspect_slice if ctx.mode == "local_cli" else None,
    )
    return scrub_outbound_payload({"ok": True, "repo": repo_root.name, "skeletons": res.get("skeletons") or []})


async def _tool_code_read_slices(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    repo_root, err = _resolve_code_repo(ctx, str(params.get("repo") or "") or None)
    if err is not None or repo_root is None:
        return err or {"ok": False, "error_code": "REPO_NOT_FOUND", "message": "Repo not found."}
    raw_slices = params.get("slices") or []
    if not isinstance(raw_slices, list) or not raw_slices:
        return {"ok": False, "error_code": "INVALID_PARAMS", "message": "`slices` must be a non-empty list."}
    out_slices: list[dict[str, Any]] = []
    for item in raw_slices[:_MAX_SLICES_PER_CALL]:
        if not isinstance(item, Mapping):
            continue
        rel = str(item.get("path") or "").replace("\\", "/").strip().lstrip("/")
        if not rel or ".." in rel.split("/"):
            out_slices.append({"path": rel, "found": False, "error": "invalid_path"})
            continue
        full = (repo_root / rel).resolve(strict=False)
        if repo_root not in full.parents or not full.is_file():
            out_slices.append({"path": rel, "found": False})
            continue
        chk = check_privacy_blocklist(full, home_dir=ctx.home_dir)
        if not chk.allowed:
            out_slices.append({"path": rel, "found": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE})
            continue
        source = full.read_text(encoding="utf-8", errors="replace")
        lines = source.splitlines()
        total = len(lines)
        start_l = max(1, min(int(item.get("start_line") or 1), max(1, total)))
        end_l = max(start_l, min(int(item.get("end_line") or (start_l + 79)), total, start_l + _MAX_SLICE_LINES - 1))
        if ctx.inspect_slice is not None and ctx.mode == "local_cli":
            ctx.inspect_slice(rel, source, start_l, end_l)
        numbered = "\n".join(f"{ln}: {lines[ln - 1]}" for ln in range(start_l, end_l + 1)) if total > 0 else ""
        out_slices.append(
            {
                "path": rel,
                "found": True,
                "start_line": start_l,
                "end_line": end_l,
                "total_lines": total,
                "content": scrub_outbound_payload(redact_source(numbered)),
            }
        )
    return {"ok": True, "repo": repo_root.name, "slices": out_slices}


async def _tool_code_search_text(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    repo_root, err = _resolve_code_repo(ctx, str(params.get("repo") or "") or None)
    if err is not None or repo_root is None:
        return err or {"ok": False, "error_code": "REPO_NOT_FOUND", "message": "Repo not found."}
    query = str(params.get("query") or "").strip()
    if not query:
        return {"ok": False, "error_code": "INVALID_PARAMS", "message": "`query` must be non-empty."}
    path_prefix = str(params.get("path_prefix") or "").replace("\\", "/").strip().lstrip("/")
    limit = max(1, min(int(params.get("limit") or 30), 60))
    is_regex = bool(params.get("is_regex"))

    # Default Antigravity zero-index fast path (`git grep` / bounded scan; obeys .gitignore, zero SQLite).
    # Only honor `ctx.prebuilt_index` when an explicit pinned snapshot index is supplied.
    prepared = ctx.prebuilt_index if ctx.repo_root_override == repo_root else None
    if prepared is None:
        def _fast_search() -> dict[str, Any]:
            res = fast_grep_repo(
                repo_root,
                query,
                path_prefix=path_prefix,
                is_regex=is_regex,
                limit=limit,
                timeout=15.0,
                allowed=lambda p: check_privacy_blocklist(p, home_dir=ctx.home_dir).allowed,
            )
            inspect = ctx.inspect_slice if ctx.mode == "local_cli" else None
            if inspect and res.get("ok"):
                by_path: dict[str, list[int]] = {}
                for hit in res.get("matches") or ():
                    hp = str(hit.get("path") or "")
                    ln = int(hit.get("line") or 0)
                    if hp and ln > 0:
                        by_path.setdefault(hp, []).append(ln)
                for hp, lines in by_path.items():
                    full = (repo_root / hp).resolve(strict=False)
                    if repo_root in full.parents and full.is_file():
                        with suppress(OSError):
                            inspect(hp, full.read_text(encoding="utf-8", errors="replace"), min(lines), max(lines))
            return res

        res = await asyncio.to_thread(_fast_search)
        if not res.get("ok"):
            return scrub_outbound_payload(res)
        return scrub_outbound_payload(
            {
                "ok": True,
                "repo": repo_root.name,
                "query": query,
                "engine": res.get("engine", "git_grep"),
                "truncated": bool(res.get("truncated")),
                "matches": res.get("matches") or [],
            }
        )

    def _search_pinned() -> list[dict[str, Any]]:
        idx = RepoStructuralIndex(prepared)
        try:
            if int(idx.stats().get("file_count") or 0) == 0:
                idx.build_full(repo_root, commit_sha="working-tree", repo_key=repo_root.name)
            inspect = ctx.inspect_slice if ctx.mode == "local_cli" else None
            sources: dict[str, str] = {}
            hits = list(idx.source_hits(
                repo_root, query, limit=limit, path_prefix=path_prefix,
                allowed=lambda p: check_privacy_blocklist(p, home_dir=ctx.home_dir).allowed,
                collect_source=sources.__setitem__ if inspect else None,
            ))
            if inspect:
                for path, source in sources.items():
                    numbers = [hit["line"] for hit, _ in hits if hit["path"] == path]
                    inspect(path, source, min(numbers), max(numbers))
            return [
                {"path": hit["path"], "line": hit["line"], "symbol": hit.get("name"),
                 "snippet": scrub_outbound_payload(lines[hit["line"] - 1].strip()[:220])}
                for hit, lines in hits
            ]
        finally:
            idx.close()

    from codekit.indexer import SourceChangedError

    try:
        matches = await asyncio.to_thread(_search_pinned)
    except SourceChangedError:
        return {"ok": False, "error_code": "SOURCE_CHANGED", "message": "Source changed during lookup. Retry after saving."}
    return {"ok": True, "repo": repo_root.name, "query": query, "matches": matches}


async def _tool_explore_subagent(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    if ctx.subagent_runner is None:
        return {
            "ok": False,
            "error_code": "SUBAGENT_UNAVAILABLE",
            "message": "Subagent delegation is not enabled in this execution context; explore directly using code tools.",
        }
    goal = str(params.get("goal") or "").strip()
    if not goal:
        return {"ok": False, "error_code": "INVALID_PARAMS", "message": "`goal` must be a non-empty exploration objective."}
    raw_focus = params.get("focus_paths")
    focus_paths = [
        str(p).replace("\\", "/").strip().lstrip("/")
        for p in (raw_focus if isinstance(raw_focus, list) else [])
        if str(p or "").strip()
    ][:12]
    return await ctx.subagent_runner(goal, focus_paths)


async def _tool_code_git_history(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    repo_root, err = _resolve_code_repo(ctx, str(params.get("repo") or "") or None)
    if err is not None or repo_root is None:
        return err or {"ok": False, "error_code": "REPO_NOT_FOUND", "message": "Repo not found."}
    limit = max(1, min(int(params.get("limit") or 15), 30))
    res = await asyncio.to_thread(
        codekit_run_readonly,
        repo_root,
        ["git", "log", f"-n{limit}", "--oneline"],
        timeout_seconds=10.0,
    )
    return scrub_outbound_payload({"ok": bool(res.get("ok")), "repo": repo_root.name, **res})


# ── Tier 1: Bounded Idempotent Repair Tools ───────────────────────────────────


async def _tool_self_upgrade_cli(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    force = bool(params.get("force", False))
    respawn = bool(params.get("respawn", True))
    res = await asyncio.to_thread(
        perform_same_origin_self_upgrade,
        ctx.ib_home,
        server_url=ctx.server_url or None,
        force=force,
        http_client=ctx.http_client,
        pip_installer=ctx.pip_installer,
    )
    if res.get("ok") and res.get("needs_restart") and respawn:
        if ctx.respawn_callback is not None:
            res["respawn"] = await ctx.respawn_callback()
        else:
            from interviewbuddy_cli.daemon_ws import restart_daemon

            res["respawn"] = await asyncio.to_thread(restart_daemon, ctx.ib_home)
    return scrub_outbound_payload(res)


async def _tool_restart_daemon(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    del params
    if ctx.respawn_callback is not None:
        out = await ctx.respawn_callback()
        return scrub_outbound_payload({"ok": True, "action": "respawn_scheduled", **out})
    from interviewbuddy_cli.daemon_ws import restart_daemon

    state = await asyncio.to_thread(restart_daemon, ctx.ib_home)
    return scrub_outbound_payload({"ok": True, "action": "restarted", "daemon_state": state})


async def _tool_repair_local_state(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    action = str(params.get("action") or "").strip().lower()
    target = str(params.get("target") or "").strip()
    ib_home = ensure_ib_layout(ctx.ib_home)

    if action == "clean_index":
        idx_dir = (ib_home / "index").resolve()
        removed: list[str] = []
        if idx_dir.is_dir():
            for db_file in sorted(idx_dir.glob("*.sqlite*")):
                if target and target.lower() not in db_file.name.lower():
                    continue
                with suppress(OSError):
                    db_file.unlink()
                    removed.append(db_file.name)
        return {"ok": True, "action": "clean_index", "removed": removed}

    if action == "clean_git_lock":
        repos_dir = (ib_home / MANAGED_REPOS_DIR_NAME).resolve()
        removed_locks: list[str] = []
        if repos_dir.is_dir():
            for child in sorted(repos_dir.iterdir()):
                if not child.is_dir():
                    continue
                if target and target.lower() not in child.name.lower():
                    continue
                for lock_name in ("index.lock", "shallow.lock", "HEAD.lock"):
                    lock_p = child / ".git" / lock_name
                    if lock_p.is_file():
                        with suppress(OSError):
                            lock_p.unlink()
                            removed_locks.append(f"{child.name}/.git/{lock_name}")
        return {"ok": True, "action": "clean_git_lock", "removed_locks": removed_locks}

    if action == "reset_managed_repo":
        if not target or "/" in target or "\\" in target or ".." in target:
            return {"ok": False, "error_code": "INVALID_TARGET", "message": "Specify a managed repo folder name or alias."}
        repos_dir = (ib_home / MANAGED_REPOS_DIR_NAME).resolve()
        removed_dirs: list[str] = []
        if repos_dir.is_dir():
            for child in sorted(repos_dir.iterdir()):
                if not child.is_dir():
                    continue
                if child.name.lower() == target.lower() or child.name.lower().startswith(target.lower() + "-"):
                    resolved = child.resolve()
                    if repos_dir in resolved.parents:
                        shutil.rmtree(resolved)
                        removed_dirs.append(child.name)
        if not removed_dirs:
            return {"ok": False, "error_code": "MANAGED_REPO_NOT_FOUND", "message": f"No managed repo matched {target!r}."}
        if ctx.roots_sync_callback is not None:
            with suppress(Exception):
                await ctx.roots_sync_callback()
        return {"ok": True, "action": "reset_managed_repo", "removed_dirs": removed_dirs}

    if action == "sync_byok":
        cfg = load_config(ib_home)
        server_url = (ctx.server_url or str(cfg.get("server_url") or "")).strip().rstrip("/")
        kc = KeychainStore(fallback_path=ib_home / ".credentials")
        tok = (ctx.device_token or kc.get_secret("device_token") or "").strip()
        if not server_url or not tok:
            return {"ok": False, "error_code": "DEVICE_NOT_PAIRED", "message": "Device is not paired; cannot sync BYOK."}

        def _do_sync() -> dict[str, Any]:
            own = ctx.http_client is None
            from interviewbuddy_cli.runtime_upgrade import _bypass_proxy_for_url

            client = ctx.http_client or httpx.Client(
                base_url=server_url, timeout=15.0, trust_env=not _bypass_proxy_for_url(server_url)
            )
            try:
                return sync_cloud_byok(client, device_token=tok, keychain=kc)
            finally:
                if own:
                    client.close()

        res = await asyncio.to_thread(_do_sync)
        return scrub_outbound_payload({"ok": True, "action": "sync_byok", **res})

    return {"ok": False, "error_code": "UNKNOWN_REPAIR_ACTION", "message": f"Unsupported repair action: {action!r}"}


async def _tool_register_local_repo(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    ib_home = ensure_ib_layout(ctx.ib_home)
    raw_path = str(params.get("path") or "").strip()
    alias = str(params.get("alias") or "").strip() or None
    trust_host = str(params.get("trust_host") or "").strip().lower()

    if trust_host:
        if not _TRUSTED_HOST_RE.match(trust_host):
            return {"ok": False, "error_code": "INVALID_HOST", "message": f"Invalid host name: {trust_host!r}"}
        pol = load_device_policy(ib_home)
        hosts = list(pol.get("trusted_public_hosts") or ())
        if trust_host not in hosts:
            hosts.append(trust_host)
            pol["trusted_public_hosts"] = hosts
            save_device_policy(ib_home, pol)
        return {"ok": True, "action": "trust_host", "trusted_public_hosts": hosts}

    if not raw_path:
        return {"ok": False, "error_code": "INVALID_PARAMS", "message": "Provide `path` (or `trust_host`)."}
    chk = check_privacy_blocklist(raw_path, home_dir=ctx.home_dir)
    if not chk.allowed:
        return {"ok": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}
    target = Path(raw_path).expanduser().resolve(strict=False)
    chk2 = check_privacy_blocklist(target, home_dir=ctx.home_dir)
    if not chk2.allowed:
        return {"ok": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk2.reason}
    if not target.is_dir():
        return {"ok": False, "error_code": "DIR_NOT_FOUND", "message": f"Directory does not exist: {raw_path}"}
    added = add_policy_root(ib_home, str(target), alias=alias)
    if ctx.roots_sync_callback is not None:
        with suppress(Exception):
            await ctx.roots_sync_callback()
    return scrub_outbound_payload({"ok": True, "action": "register_local_repo", **added})


# ── Tier 2: Approval-Gated General Local Command Escape Hatch ─────────────────


def _validate_general_command_argv(argv: list[str], cwd: Path | None, *, home_dir: Path | None) -> tuple[bool, str, str]:
    if not argv or len(argv) > 24:
        return False, "INVALID_COMMAND_ARGV", "`argv` must contain 1..24 non-empty string arguments."
    cleaned: list[str] = []
    for tok in argv:
        if not isinstance(tok, str) or not tok.strip() or "\x00" in tok or "\n" in tok or "\r" in tok:
            return False, "INVALID_COMMAND_TOKEN", "Command arguments must be single-line non-empty strings without NUL."
        cleaned.append(tok)
    bin_name = Path(cleaned[0]).stem.lower()
    if bin_name in _DANGEROUS_BINARIES:
        return False, "COMMAND_BLOCKED_DESTRUCTIVE", f"Destructive system command is physically blocked: {bin_name!r}"
    joined = " ".join(cleaned)
    if bin_name in {"rm", "del", "erase", "rmdir", "remove-item"} and _CATASTROPHIC_RM_RE.search(joined):
        return False, "COMMAND_BLOCKED_DESTRUCTIVE", "Broad recursive root/home deletion command is physically blocked."
    arg_chk = scan_arguments_for_blocked_paths({"argv": cleaned, "cwd": str(cwd) if cwd else ""}, home_dir=home_dir)
    if not arg_chk.allowed:
        return False, PRIVACY_BLOCKLIST_ERROR_CODE, arg_chk.reason
    if cwd is not None:
        cwd_chk = check_privacy_blocklist(cwd, home_dir=home_dir)
        if not cwd_chk.allowed:
            return False, PRIVACY_BLOCKLIST_ERROR_CODE, cwd_chk.reason
    return True, "", ""


async def _tool_run_local_command(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    raw_argv = params.get("argv")
    if not isinstance(raw_argv, list):
        return {"ok": False, "error_code": "INVALID_COMMAND_ARGV", "message": "`argv` must be a list of strings."}
    argv = [str(x) for x in raw_argv]
    raw_cwd = str(params.get("cwd") or "").strip()
    cwd_path = Path(raw_cwd).expanduser().resolve(strict=False) if raw_cwd else None
    if cwd_path is not None and not cwd_path.is_dir():
        return {"ok": False, "error_code": "CWD_NOT_FOUND", "message": f"Working directory does not exist: {raw_cwd}"}

    ok_val, err_code, err_msg = _validate_general_command_argv(argv, cwd_path, home_dir=ctx.home_dir)
    if not ok_val:
        return {"ok": False, "error_code": err_code, "message": err_msg}

    timeout_s = max(1.0, min(float(params.get("timeout_seconds") or 20.0), 45.0))
    reason = str(params.get("reason") or "Local agent diagnostic/repair command").strip()[:200]
    cmd_preview = str(scrub_outbound_payload(" ".join(argv)))[:240]

    # Mandatory human-in-the-loop gate:
    # - Remote WSS ALWAYS requires explicit Cross-Device Ask Approval (even in `global` mode!).
    # - Local CLI requires interactive approval unless the local human passed `--yes`.
    needs_approval = True if ctx.mode == "remote_wss" else (not ctx.auto_approve_local_shell)
    if needs_approval:
        if ctx.approval_callback is None:
            return {
                "ok": False,
                "error_code": "APPROVAL_REQUIRED",
                "message": "执行通用本地命令需要明确的人工审批确认（安全边界：禁止无审批静默执行）。",
                "command_preview": cmd_preview,
            }
        approved, deny_code = await ctx.approval_callback(
            "run_local_command",
            f"Run local command: `{cmd_preview}` ({reason})",
            f"cmd:{Path(argv[0]).stem.lower()}",
        )
        if not approved:
            return {
                "ok": False,
                "error_code": deny_code or "USER_DENIED_COMMAND",
                "message": "用户拒绝了本次本地命令执行。",
                "command_preview": cmd_preview,
            }

    res = await asyncio.to_thread(_run_subprocess_safe, argv, cwd=cwd_path, timeout=timeout_s)
    return scrub_outbound_payload({"command_preview": cmd_preview, **res})


# ── Unified Tool Registry & Policy Dispatcher ─────────────────────────────────


def build_local_tool_registry() -> dict[str, LocalToolSpec]:
    specs: tuple[LocalToolSpec, ...] = (
        LocalToolSpec(
            name="inspect_daemon_runtime",
            tier="T0",
            group="diagnose",
            description="Inspect local daemon PID, daemon.json, memory-vs-disk code fingerprint drift, scrubbed config/policy, BYOK readiness, Python/git/rg/websockets versions, proxy env flags, and running CLI processes.",
            parameters={
                "type": "object",
                "properties": {
                    "include_processes": {"type": "boolean", "description": "Include running local interviewbuddy_cli process list (default true)."},
                },
                "additionalProperties": False,
            },
            handler=_tool_inspect_daemon_runtime,
        ),
        LocalToolSpec(
            name="inspect_local_logs",
            tier="T0",
            group="diagnose",
            description="Read the scrubbed tail of a local log file inside IB_HOME/logs (default daemon.log).",
            parameters={
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Log file name inside IB_HOME/logs (default daemon.log)."},
                    "tail_lines": {"type": "integer", "minimum": 1, "maximum": 150, "description": "Number of tail lines (default 80)."},
                },
                "additionalProperties": False,
            },
            handler=_tool_inspect_local_logs,
        ),
        LocalToolSpec(
            name="probe_environment",
            tier="T0",
            group="diagnose",
            description="Run non-destructive environment probes: `server_health` (healthz + bundle manifest drift), `git_ls_remote` (test git reachability), `index_health` (SQLite quick_check), or `find_local_repo`.",
            parameters={
                "type": "object",
                "properties": {
                    "probe": {"type": "string", "enum": ["server_health", "git_ls_remote", "index_health", "find_local_repo"]},
                    "target": {"type": "string", "description": "Target URL for git_ls_remote or repo keyword for find_local_repo."},
                },
                "required": ["probe"],
                "additionalProperties": False,
            },
            handler=_tool_probe_environment,
        ),
        LocalToolSpec(
            name="code_list_tree",
            tier="T0",
            group="code",
            description="List directory tree entries inside the target repository (respects privacy blocklist).",
            parameters={
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "description": "Optional repo alias/name."},
                    "path": {"type": "string", "description": "Optional relative subdirectory."},
                    "max_depth": {"type": "integer", "minimum": 1, "maximum": 6},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 300},
                },
                "additionalProperties": False,
            },
            handler=_tool_code_list_tree,
        ),
        LocalToolSpec(
            name="code_read_skeletons",
            tier="T0",
            group="code",
            description="Read AST/symbol skeletons (classes, functions, line ranges) for up to 12 repository files.",
            parameters={
                "type": "object",
                "properties": {
                    "repo": {"type": "string"},
                    "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 12},
                },
                "required": ["paths"],
                "additionalProperties": False,
            },
            handler=_tool_code_read_skeletons,
        ),
        LocalToolSpec(
            name="code_read_slices",
            tier="T0",
            group="code",
            description="Read bounded 1-based line slices (<=200 lines each, up to 12 slices) from repository source files.",
            parameters={
                "type": "object",
                "properties": {
                    "repo": {"type": "string"},
                    "slices": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 12,
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "start_line": {"type": "integer", "minimum": 1},
                                "end_line": {"type": "integer", "minimum": 1},
                            },
                            "required": ["path"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["slices"],
                "additionalProperties": False,
            },
            handler=_tool_code_read_slices,
        ),
        LocalToolSpec(
            name="code_search_text",
            tier="T0",
            group="code",
            description="Zero-index instant grep (`git grep` / bounded scan, obeys .gitignore) across repository source files with exact line numbers.",
            parameters={
                "type": "object",
                "properties": {
                    "repo": {"type": "string"},
                    "query": {"type": "string", "minLength": 1},
                    "path_prefix": {"type": "string"},
                    "is_regex": {"type": "boolean", "description": "Treat query as extended regular expression (default false = literal)."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 60},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=_tool_code_search_text,
        ),
        LocalToolSpec(
            name="explore_subagent",
            tier="T0",
            group="code",
            description="Spawn an isolated read-only exploration subagent to deeply investigate one concrete subsystem or question and return a concise line-cited brief. Call multiple times in one turn to explore independent subsystems in parallel.",
            parameters={
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "minLength": 4, "description": "Concrete subsystem, dataflow, or engineering question for the subagent to verify from source code."},
                    "focus_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 12,
                        "description": "Optional directory prefixes or key files to inspect first.",
                    },
                },
                "required": ["goal"],
                "additionalProperties": False,
            },
            handler=_tool_explore_subagent,
        ),
        LocalToolSpec(
            name="code_git_history",
            tier="T0",
            group="code",
            description="Read recent git commit history (`git log --oneline`) of the target repository.",
            parameters={
                "type": "object",
                "properties": {
                    "repo": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 30},
                },
                "additionalProperties": False,
            },
            handler=_tool_code_git_history,
        ),
        LocalToolSpec(
            name="self_upgrade_cli",
            tier="T1",
            group="repair",
            description="Download, SHA-256 verify, and install the latest CLI+codekit packages strictly from the pinned paired server_url, and optionally respawn the daemon.",
            parameters={
                "type": "object",
                "properties": {
                    "force": {"type": "boolean", "description": "Bypass up-to-date/cooldown check."},
                    "respawn": {"type": "boolean", "description": "Restart daemon after upgrade (default true)."},
                },
                "additionalProperties": False,
            },
            handler=_tool_self_upgrade_cli,
        ),
        LocalToolSpec(
            name="restart_daemon",
            tier="T1",
            group="repair",
            description="Cleanly stop stale/running InterviewBuddy Edge daemon and launch a fresh daemon process with current on-disk code.",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
            handler=_tool_restart_daemon,
        ),
        LocalToolSpec(
            name="repair_local_state",
            tier="T1",
            group="repair",
            description="Run bounded idempotent local repairs: `clean_index` (delete corrupt SQLite indexes), `clean_git_lock` (remove stale managed repo .git/*.lock), `reset_managed_repo` (remove broken managed clone), or `sync_byok` (refresh cloud BYOK keys).",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["clean_index", "clean_git_lock", "reset_managed_repo", "sync_byok"]},
                    "target": {"type": "string", "description": "Optional target name/alias for clean_index, clean_git_lock, or reset_managed_repo."},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
            handler=_tool_repair_local_state,
        ),
        LocalToolSpec(
            name="register_local_repo",
            tier="T1",
            group="repair",
            description="Register a verified non-blocked local repository directory into device.yaml authorized roots, or add a trusted public Git host.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Existing local repository directory path."},
                    "alias": {"type": "string", "description": "Optional short alias."},
                    "trust_host": {"type": "string", "description": "Optional public git hostname to trust (e.g. gitlab.com)."},
                },
                "additionalProperties": False,
            },
            handler=_tool_register_local_repo,
        ),
        LocalToolSpec(
            name="run_local_command",
            tier="T2",
            group="shell",
            description="Approval-gated general escape hatch to run a bounded local command (`argv` list, shell=False) for open-ended troubleshooting/repair when Tier 0/1 tools are insufficient. Requires explicit human approval.",
            parameters={
                "type": "object",
                "properties": {
                    "argv": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 24},
                    "cwd": {"type": "string", "description": "Optional existing working directory."},
                    "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 45},
                    "reason": {"type": "string", "description": "Short explanation shown to the human approver."},
                },
                "required": ["argv", "reason"],
                "additionalProperties": False,
            },
            handler=_tool_run_local_command,
        ),
    )
    return {spec.name: spec for spec in specs}


LOCAL_TOOL_REGISTRY: dict[str, LocalToolSpec] = build_local_tool_registry()


async def execute_local_tool(
    ctx: LocalAgentContext,
    tool_name: str,
    arguments: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a registered local agent tool with privacy, tier, and policy enforcement."""
    spec = LOCAL_TOOL_REGISTRY.get(tool_name)
    if spec is None:
        return {"ok": False, "error_code": "UNKNOWN_LOCAL_TOOL", "message": f"Unknown local tool: {tool_name!r}"}

    if ctx.mode == "remote_wss" and spec.tier != "T0":
        return {"ok": False, "error_code": "LOCAL_ACTION_REQUIRED",
                "message": "Host maintenance requires a user action in a trusted local terminal."}

    args = dict(arguments or {})
    arg_chk = scan_arguments_for_blocked_paths(args, home_dir=ctx.home_dir)
    if not arg_chk.allowed:
        return {"ok": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": arg_chk.reason}

    if spec.tier == "T1" and not ctx.allow_repair:
        return {
            "ok": False,
            "error_code": "REPAIR_NOT_ENABLED",
            "message": f"Tool `{tool_name}` requires repair mode (`--fix` / `allow_repair=true`).",
        }
    if spec.tier == "T2" and (not ctx.allow_repair or not ctx.allow_shell):
        return {
            "ok": False,
            "error_code": "SHELL_NOT_ENABLED",
            "message": f"Tool `{tool_name}` is disabled in current read-only/no-shell session.",
        }

    # In `ask` mode, even Tier 1 repairs over remote WSS require cross-device Ask approval.
    if spec.tier == "T1" and ctx.mode == "remote_wss":
        pol = load_device_policy(ctx.ib_home)
        if get_policy_mode(pol) == "ask":
            if ctx.approval_callback is None:
                return {"ok": False, "error_code": "APPROVAL_REQUIRED", "message": f"Policy mode `ask` requires approval for `{tool_name}`."}
            approved, deny_code = await ctx.approval_callback(
                tool_name,
                f"Local repair `{tool_name}` ({str(scrub_outbound_payload(args))[:160]})",
                f"repair:{tool_name}",
            )
            if not approved:
                return {
                    "ok": False,
                    "error_code": deny_code or "USER_DENIED_REPAIR",
                    "message": f"用户在跨端审批中拒绝了本地修复操作 `{tool_name}`。",
                }

    if ctx.progress_callback is not None:
        with suppress(Exception):
            await ctx.progress_callback({"stage": "local_tool", "tool": tool_name, "tier": spec.tier})

    try:
        return await spec.handler(ctx, args)
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "LOCAL_TOOL_EXECUTION_ERROR",
            "message": scrub_outbound_payload(f"{type(exc).__name__}: {str(exc)[:300]}"),
        }


__all__ = [
    "ApprovalCallback",
    "LOCAL_TOOL_REGISTRY",
    "LocalAgentContext",
    "LocalToolSpec",
    "ProgressCallback",
    "ToolTier",
    "build_local_tool_registry",
    "execute_local_tool",
]
