"""Deterministic Layer 1 Edge CLI fingerprinting, same-origin SHA-256 self-upgrade, and clean daemon respawn."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from interviewbuddy_cli.runtime_upgrade_fingerprint import (  # noqa: F401
    UpgradeIntegrityError,
    UpgradeSecurityError,
    _bypass_proxy_for_url,
    _resolve_installed_package_dirs,
    _utc_iso,
    build_same_origin_download_url,
    check_disk_code_drift,
    combine_bundle_fingerprints,
    compute_installed_bundle_fingerprints,
    compute_tree_fingerprint,
    is_auto_upgrade_enabled,
    verify_and_extract_tarball,
)
from interviewbuddy_cli.state_db import ensure_ib_layout, load_config

DEFAULT_UPGRADE_COOLDOWN_SECONDS = 600

# Captured ONCE at process startup so running daemons can detect on-disk code updates.
PROCESS_BUNDLE_FINGERPRINTS: dict[str, str] = compute_installed_bundle_fingerprints()
PROCESS_COMBINED_FINGERPRINT: str = PROCESS_BUNDLE_FINGERPRINTS["combined_fingerprint"]


def _upgrade_state_path(ib_home: Path) -> Path:
    return ensure_ib_layout(ib_home) / "upgrade_state.json"


def read_upgrade_state(ib_home: Path) -> dict[str, Any]:
    path = _upgrade_state_path(ib_home)
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError):
        return {}


def write_upgrade_state(ib_home: Path, state: Mapping[str, Any]) -> Path:
    path = _upgrade_state_path(ib_home)
    tmp = path.with_name(f".upgrade_state.{uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(dict(state), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def is_upgrade_in_cooldown(
    ib_home: Path,
    target_fingerprint: str,
    *,
    cooldown_seconds: int = DEFAULT_UPGRADE_COOLDOWN_SECONDS,
) -> bool:
    if not target_fingerprint:
        return False
    state = read_upgrade_state(ib_home)
    if str(state.get("last_failed_fingerprint") or "") != target_fingerprint:
        return False
    failed_ts = float(state.get("last_failed_epoch") or 0.0)
    return (time.time() - failed_ts) < max(1, cooldown_seconds)


def record_upgrade_attempt(
    ib_home: Path,
    target_fingerprint: str,
    *,
    ok: bool,
    error: str | None = None,
) -> None:
    cur = read_upgrade_state(ib_home)
    now = time.time()
    if ok:
        cur.update(
            {
                "last_success_fingerprint": target_fingerprint,
                "last_success_at": _utc_iso(),
                "last_success_epoch": now,
                "last_failed_fingerprint": None,
                "last_failed_error": None,
            }
        )
    else:
        cur.update(
            {
                "last_failed_fingerprint": target_fingerprint,
                "last_failed_at": _utc_iso(),
                "last_failed_epoch": now,
                "last_failed_error": str(error or "upgrade failed")[:400],
            }
        )
    write_upgrade_state(ib_home, cur)


def fetch_server_bundle_manifest(
    server_url: str,
    *,
    http_client: httpx.Client | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    url = build_same_origin_download_url(server_url, "/downloads/edge-bundle-manifest.json")
    own = http_client is None
    client = http_client or httpx.Client(timeout=timeout, trust_env=not _bypass_proxy_for_url(url))
    try:
        resp = client.get(url)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise UpgradeSecurityError("Invalid edge-bundle-manifest.json payload.")
        return data
    finally:
        if own:
            client.close()


def _default_pip_installer(codekit_dir: Path, cli_dir: Path) -> dict[str, Any]:
    """Install extracted local `codekit` and `cli` dirs cleanly into the active Python environment."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    fast_cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--no-deps",
        "--force-reinstall",
        str(codekit_dir),
        str(cli_dir),
    ]
    res = subprocess.run(
        fast_cmd,
        capture_output=True,
        text=True,
        timeout=120,
        shell=False,
        creationflags=creationflags,
    )
    if res.returncode == 0:
        sanity = subprocess.run(
            [
                sys.executable,
                "-c",
                "import codekit, interviewbuddy_cli.daemon_ws, interviewbuddy_cli.runtime_upgrade",
            ],
            capture_output=True,
            text=True,
            timeout=20,
            shell=False,
            creationflags=creationflags,
        )
        if sanity.returncode == 0:
            return {"ok": True, "mode": "no_deps_force_reinstall"}

    full_cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--upgrade",
        "--force-reinstall",
        str(codekit_dir),
        str(cli_dir),
    ]
    res_full = subprocess.run(
        full_cmd,
        capture_output=True,
        text=True,
        timeout=180,
        shell=False,
        creationflags=creationflags,
    )
    if res_full.returncode != 0:
        err_tail = (res_full.stderr or res_full.stdout or "")[-500:].strip()
        raise RuntimeError(f"pip install failed (exit={res_full.returncode}): {err_tail}")
    return {"ok": True, "mode": "full_upgrade_reinstall"}


def perform_same_origin_self_upgrade(
    ib_home: Path,
    *,
    server_url: str | None = None,
    expected_manifest: Mapping[str, Any] | None = None,
    force: bool = False,
    http_client: httpx.Client | None = None,
    pip_installer: Callable[[Path, Path], dict[str, Any]] | None = None,
    cooldown_seconds: int = DEFAULT_UPGRADE_COOLDOWN_SECONDS,
) -> dict[str, Any]:
    """Verify & install updated `codekit` + `cli` tarballs strictly from the pinned `server_url`."""
    t0 = time.perf_counter()
    resolved_home = ensure_ib_layout(ib_home)
    cfg = load_config(resolved_home)
    pinned_origin = (server_url or str(cfg.get("server_url") or "")).strip().rstrip("/")
    if not pinned_origin:
        return {
            "ok": False,
            "error_code": "SERVER_URL_MISSING",
            "message": "Device config.toml has no paired server_url; cannot perform same-origin upgrade.",
        }

    # Validate pinned origin early
    manifest_url = build_same_origin_download_url(pinned_origin, "/downloads/edge-bundle-manifest.json")
    ck_url = build_same_origin_download_url(pinned_origin, "/downloads/interviewbuddy-codekit.tar.gz")
    cli_url = build_same_origin_download_url(pinned_origin, "/downloads/interviewbuddy-cli.tar.gz")

    drift = check_disk_code_drift()
    before_mem_fp = drift["memory_fingerprint"]
    before_disk_fp = drift["disk_fingerprint"]

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=30.0, trust_env=not _bypass_proxy_for_url(manifest_url))
    target_fp = ""
    try:
        manifest = dict(expected_manifest or {})
        if not manifest.get("cli_tarball_sha256") or not manifest.get("codekit_tarball_sha256"):
            manifest = fetch_server_bundle_manifest(pinned_origin, http_client=client)
        target_fp = str(manifest.get("combined_fingerprint") or "").strip()
        exp_ck_sha = str(manifest.get("codekit_tarball_sha256") or "").strip()
        exp_cli_sha = str(manifest.get("cli_tarball_sha256") or "").strip()

        if target_fp and before_disk_fp == target_fp and not force:
            needs_restart = bool(before_mem_fp and before_mem_fp != before_disk_fp)
            return {
                "ok": True,
                "upgraded": False,
                "needs_restart": needs_restart,
                "reason": "disk_already_updated_restart_needed" if needs_restart else "already_up_to_date",
                "before_memory_fingerprint": before_mem_fp,
                "before_disk_fingerprint": before_disk_fp,
                "after_disk_fingerprint": before_disk_fp,
                "target_fingerprint": target_fp,
                "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
            }

        if not force and target_fp and is_upgrade_in_cooldown(resolved_home, target_fp, cooldown_seconds=cooldown_seconds):
            return {
                "ok": False,
                "error_code": "UPGRADE_COOLDOWN_ACTIVE",
                "target_fingerprint": target_fp,
                "message": "该版本的自动升级近期失败过，已进入熔断冷却期；请稍后重试或运行 `interviewbuddy daemon upgrade --force`。",
            }

        ck_resp = client.get(ck_url)
        ck_resp.raise_for_status()
        cli_resp = client.get(cli_url)
        cli_resp.raise_for_status()

        pkgs_root = resolved_home / "pkgs"
        ck_dir = verify_and_extract_tarball(
            ck_resp.content,
            expected_sha256=exp_ck_sha,
            dest_root=pkgs_root,
            expected_subdir="codekit",
        )
        cli_dir = verify_and_extract_tarball(
            cli_resp.content,
            expected_sha256=exp_cli_sha,
            dest_root=pkgs_root,
            expected_subdir="cli",
        )

        installer = pip_installer or _default_pip_installer
        install_res = installer(ck_dir, cli_dir)

        after_disk = compute_installed_bundle_fingerprints()
        after_disk_fp = after_disk["combined_fingerprint"]
        if target_fp:
            record_upgrade_attempt(resolved_home, target_fp, ok=True)
        return {
            "ok": True,
            "upgraded": True,
            "needs_restart": True,
            "install_mode": install_res.get("mode", "pip"),
            "before_memory_fingerprint": before_mem_fp,
            "before_disk_fingerprint": before_disk_fp,
            "after_disk_fingerprint": after_disk_fp,
            "target_fingerprint": target_fp,
            "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
        }
    except Exception as exc:
        if target_fp:
            with suppress(Exception):
                record_upgrade_attempt(resolved_home, target_fp, ok=False, error=str(exc))
        err_code = "UPGRADE_INTEGRITY_ERROR" if isinstance(exc, UpgradeSecurityError) else "SELF_UPGRADE_FAILED"
        return {
            "ok": False,
            "error_code": err_code,
            "target_fingerprint": target_fp,
            "message": f"Same-origin CLI self-upgrade failed: {type(exc).__name__}: {str(exc)[:360]}",
            "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
        }
    finally:
        if own_client:
            client.close()


def spawn_detached_daemon_process(ib_home: Path) -> dict[str, Any]:
    """Launch a fresh detached `interviewbuddy daemon start --foreground` process using current `sys.executable`."""
    resolved_home = ensure_ib_layout(ib_home)
    log_path = resolved_home / "logs" / "daemon.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    from interviewbuddy_cli.win_proc import (
        resolve_silent_python_executable,
        win_background_daemon_flags,
        win_hidden_startupinfo,
    )

    silent_exe = resolve_silent_python_executable(sys.executable)
    cmd = [
        silent_exe,
        "-m",
        "interviewbuddy_cli.main",
        "--ib-home",
        str(resolved_home),
        "daemon",
        "start",
        "--foreground",
    ]
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "shell": False, "close_fds": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = win_background_daemon_flags(subprocess)
        hidden_si = win_hidden_startupinfo(subprocess)
        if hidden_si is not None:
            kwargs["startupinfo"] = hidden_si
    else:
        kwargs["start_new_session"] = True
    with log_path.open("a", encoding="utf-8") as log_fh:
        kwargs["stdout"] = log_fh
        kwargs["stderr"] = log_fh
        proc = subprocess.Popen(cmd, **kwargs)
    return {"ok": True, "pid": int(proc.pid), "python": silent_exe, "ib_home": str(resolved_home)}


__all__ = [
    "DEFAULT_UPGRADE_COOLDOWN_SECONDS",
    "PROCESS_BUNDLE_FINGERPRINTS",
    "PROCESS_COMBINED_FINGERPRINT",
    "UpgradeIntegrityError",
    "UpgradeSecurityError",
    "build_same_origin_download_url",
    "check_disk_code_drift",
    "combine_bundle_fingerprints",
    "compute_installed_bundle_fingerprints",
    "compute_tree_fingerprint",
    "fetch_server_bundle_manifest",
    "is_auto_upgrade_enabled",
    "is_upgrade_in_cooldown",
    "perform_same_origin_self_upgrade",
    "read_upgrade_state",
    "record_upgrade_attempt",
    "spawn_detached_daemon_process",
    "verify_and_extract_tarball",
    "write_upgrade_state",
]
