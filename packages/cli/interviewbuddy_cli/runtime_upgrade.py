"""Deterministic Layer 1 Edge CLI fingerprinting, same-origin SHA-256 self-upgrade, and clean daemon respawn."""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import httpx

from interviewbuddy_cli.state_db import ensure_ib_layout, load_config

_EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {"tests", "__pycache__", ".venv", ".pytest_cache", "build", "dist", ".git"}
)
_EXCLUDED_SUFFIXES: frozenset[str] = frozenset({".pyc", ".pyo", ".pyd", ".so", ".dll"})
DEFAULT_UPGRADE_COOLDOWN_SECONDS = 600


class UpgradeSecurityError(RuntimeError):
    """Raised when an upgrade attempt violates same-origin, integrity, or archive safety rules."""


class UpgradeIntegrityError(UpgradeSecurityError):
    """Raised when downloaded tarball SHA-256 does not match the expected digest."""


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bypass_proxy_for_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").strip().lower()
    if host in {"127.0.0.1", "localhost", "::1"} or os.environ.get("IB_WS_DIRECT") == "1":
        return True
    return False


def compute_tree_fingerprint(pkg_dir: Path) -> str:
    """Compute a deterministic canonical SHA-256 fingerprint over a Python package directory.

    Matches identically between repo source trees (`packages/cli/interviewbuddy_cli`) and
    pip-installed `site-packages/interviewbuddy_cli`, across Windows CRLF and POSIX LF.
    """
    root = pkg_dir.resolve()
    if not root.is_dir():
        return ""
    h = hashlib.sha256()
    for item in sorted(root.rglob("*")):
        rel = item.relative_to(root)
        if any(
            part in _EXCLUDED_DIR_NAMES or part.startswith(".") or part.endswith(".egg-info")
            for part in rel.parts
        ):
            continue
        if not item.is_file():
            continue
        if item.suffix.lower() in _EXCLUDED_SUFFIXES or item.name.startswith(".env"):
            continue
        raw = item.read_bytes().replace(b"\r\n", b"\n")
        rel_posix = "/".join(rel.parts)
        h.update(rel_posix.encode("utf-8"))
        h.update(b"\x00")
        h.update(str(len(raw)).encode("ascii"))
        h.update(b"\x00")
        h.update(raw)
        h.update(b"\n")
    return h.hexdigest()


def combine_bundle_fingerprints(codekit_fp: str, cli_fp: str) -> str:
    if not codekit_fp and not cli_fp:
        return ""
    return hashlib.sha256(f"codekit:{codekit_fp}\ncli:{cli_fp}\n".encode("utf-8")).hexdigest()


def _resolve_installed_package_dirs() -> tuple[Path | None, Path | None]:
    cli_dir = Path(__file__).resolve().parent
    codekit_dir: Path | None = None
    try:
        import codekit  # type: ignore[import-not-found]

        ck_file = getattr(codekit, "__file__", None)
        if ck_file:
            codekit_dir = Path(ck_file).resolve().parent
    except Exception:
        codekit_dir = None
    return codekit_dir, cli_dir


def compute_installed_bundle_fingerprints(
    *,
    codekit_dir: Path | None = None,
    cli_dir: Path | None = None,
) -> dict[str, str]:
    det_ck, det_cli = _resolve_installed_package_dirs()
    ck_root = codekit_dir if codekit_dir is not None else det_ck
    cli_root = cli_dir if cli_dir is not None else det_cli
    ck_fp = compute_tree_fingerprint(ck_root) if ck_root is not None else ""
    cli_fp = compute_tree_fingerprint(cli_root) if cli_root is not None else ""
    return {
        "codekit_fingerprint": ck_fp,
        "cli_fingerprint": cli_fp,
        "combined_fingerprint": combine_bundle_fingerprints(ck_fp, cli_fp),
    }


# Captured ONCE at process startup so running daemons can detect on-disk code updates.
PROCESS_BUNDLE_FINGERPRINTS: dict[str, str] = compute_installed_bundle_fingerprints()
PROCESS_COMBINED_FINGERPRINT: str = PROCESS_BUNDLE_FINGERPRINTS["combined_fingerprint"]


def check_disk_code_drift(
    *,
    memory_fingerprints: Mapping[str, str] | None = None,
    codekit_dir: Path | None = None,
    cli_dir: Path | None = None,
) -> dict[str, Any]:
    """Compare the process's boot-time code fingerprint against live files on disk."""
    mem = dict(memory_fingerprints or PROCESS_BUNDLE_FINGERPRINTS)
    disk = compute_installed_bundle_fingerprints(codekit_dir=codekit_dir, cli_dir=cli_dir)
    mem_comb = str(mem.get("combined_fingerprint") or "")
    disk_comb = str(disk.get("combined_fingerprint") or "")
    drifted = bool(mem_comb and disk_comb and mem_comb != disk_comb)
    return {
        "drifted": drifted,
        "memory_fingerprint": mem_comb,
        "disk_fingerprint": disk_comb,
        "memory_cli_fingerprint": str(mem.get("cli_fingerprint") or ""),
        "disk_cli_fingerprint": str(disk.get("cli_fingerprint") or ""),
        "memory_codekit_fingerprint": str(mem.get("codekit_fingerprint") or ""),
        "disk_codekit_fingerprint": str(disk.get("codekit_fingerprint") or ""),
    }


def is_auto_upgrade_enabled(ib_home: Path) -> bool:
    env_flag = (os.environ.get("IB_AUTO_UPGRADE") or "").strip().lower()
    if env_flag in {"0", "false", "no", "off"}:
        return False
    if env_flag in {"1", "true", "yes", "on"}:
        return True
    cfg = load_config(ib_home)
    raw = cfg.get("auto_upgrade")
    if raw is None:
        return True
    return bool(raw)


def build_same_origin_download_url(server_url: str, rel_path: str) -> str:
    """Strictly construct a download URL pinned to the local device's paired `server_url`."""
    cleaned_base = str(server_url or "").strip().rstrip("/")
    parsed = urlsplit(cleaned_base)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise UpgradeSecurityError(f"Invalid paired server_url for same-origin upgrade: {server_url!r}")
    clean_rel = str(rel_path or "").strip()
    if not clean_rel.startswith("/") or ".." in clean_rel.split("/") or "://" in clean_rel:
        raise UpgradeSecurityError(f"Unsafe relative upgrade path: {rel_path!r}")
    base_path = parsed.path.rstrip("/")
    target = urlunsplit((parsed.scheme, parsed.netloc, f"{base_path}{clean_rel}", "", ""))
    target_parsed = urlsplit(target)
    if target_parsed.scheme != parsed.scheme or target_parsed.netloc != parsed.netloc:
        raise UpgradeSecurityError("Cross-origin upgrade URL rejected.")
    return target


def verify_and_extract_tarball(
    raw_bytes: bytes,
    *,
    expected_sha256: str,
    dest_root: Path,
    expected_subdir: str,
) -> Path:
    """Verify exact SHA-256 digest and extract a single-package `.tar.gz` safely with zero traversal/links."""
    exp = str(expected_sha256 or "").strip().lower()
    if len(exp) != 64 or any(ch not in "0123456789abcdef" for ch in exp):
        raise UpgradeIntegrityError(f"Missing or malformed expected SHA-256 digest for {expected_subdir}.")
    actual = hashlib.sha256(raw_bytes).hexdigest().lower()
    if actual != exp:
        raise UpgradeIntegrityError(
            f"SHA-256 mismatch for {expected_subdir} tarball (expected {exp[:12]}..., got {actual[:12]}...)."
        )

    dest_root.mkdir(parents=True, exist_ok=True)
    stage_dir = dest_root / f".stage-{expected_subdir}-{uuid4().hex[:8]}"
    stage_dir.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(raw_bytes), mode="r:gz") as tf:
            members = tf.getmembers()
            if not members:
                raise UpgradeSecurityError(f"Empty tarball for {expected_subdir}.")
            for m in members:
                if m.issym() or m.islnk() or m.isdev() or m.isfifo():
                    raise UpgradeSecurityError(f"Tarball contains forbidden link/device entry: {m.name!r}")
                norm = m.name.replace("\\", "/").lstrip("./")
                parts = [p for p in norm.split("/") if p]
                if not parts or parts[0] != expected_subdir or ".." in parts or norm.startswith("/"):
                    raise UpgradeSecurityError(f"Tarball entry escapes {expected_subdir!r}: {m.name!r}")
                target_path = (stage_dir / Path(*parts)).resolve(strict=False)
                if stage_dir.resolve() not in target_path.parents and target_path != stage_dir.resolve():
                    raise UpgradeSecurityError(f"Tarball entry resolves outside staging dir: {m.name!r}")
                if m.isdir():
                    target_path.mkdir(parents=True, exist_ok=True)
                elif m.isfile():
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    src_fh = tf.extractfile(m)
                    if src_fh is None:
                        continue
                    target_path.write_bytes(src_fh.read())

        staged_pkg = stage_dir / expected_subdir
        if not (staged_pkg / "pyproject.toml").is_file():
            raise UpgradeSecurityError(f"Extracted {expected_subdir} bundle missing pyproject.toml.")
        final_pkg = dest_root / expected_subdir
        if final_pkg.exists():
            shutil.rmtree(final_pkg)
        shutil.move(str(staged_pkg), str(final_pkg))
        return final_pkg
    finally:
        with suppress(OSError):
            if stage_dir.exists():
                shutil.rmtree(stage_dir)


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
    cmd = [
        sys.executable,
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
    return {"ok": True, "pid": int(proc.pid), "python": sys.executable, "ib_home": str(resolved_home)}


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
