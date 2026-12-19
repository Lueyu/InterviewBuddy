"""Deterministic Layer 1 Edge CLI fingerprinting, same-origin URL validation, and safe tarball extraction."""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import sys
import tarfile
from collections.abc import Mapping
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from interviewbuddy_cli.state_db import load_config

_EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {"tests", "__pycache__", ".venv", ".pytest_cache", "build", "dist", ".git"}
)
_EXCLUDED_SUFFIXES: frozenset[str] = frozenset({".pyc", ".pyo", ".pyd", ".so", ".dll"})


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


def check_disk_code_drift(
    *,
    memory_fingerprints: Mapping[str, str] | None = None,
    codekit_dir: Path | None = None,
    cli_dir: Path | None = None,
) -> dict[str, Any]:
    """Compare the process's boot-time code fingerprint against live files on disk."""
    if memory_fingerprints:
        mem = dict(memory_fingerprints)
    else:
        ru_mod = sys.modules.get("interviewbuddy_cli.runtime_upgrade")
        proc_fps = getattr(ru_mod, "PROCESS_BUNDLE_FINGERPRINTS", None) if ru_mod is not None else None
        mem = dict(proc_fps if proc_fps is not None else compute_installed_bundle_fingerprints())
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


__all__ = [
    "UpgradeIntegrityError",
    "UpgradeSecurityError",
    "build_same_origin_download_url",
    "check_disk_code_drift",
    "combine_bundle_fingerprints",
    "compute_installed_bundle_fingerprints",
    "compute_tree_fingerprint",
    "is_auto_upgrade_enabled",
    "verify_and_extract_tarball",
]
