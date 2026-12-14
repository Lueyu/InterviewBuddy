"""Pure zero-DB CLI tarball/manifest artifact builder & SHA-256 verified loader."""
from __future__ import annotations

import argparse
from functools import lru_cache
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
from typing import Any

CLI_ARTIFACTS_ENV_VAR = "CLI_ARTIFACTS_DIR"
DEFAULT_CONTAINER_ARTIFACTS_DIR = Path("/app/dist/cli-artifacts")
MANIFEST_FILENAME = "manifest.json"
ARTIFACT_FILENAMES: dict[str, str] = {
    "codekit": "interviewbuddy-codekit.tar.gz",
    "cli": "interviewbuddy-cli.tar.gz",
}
_ALLOWED_SELFHOST_PACKAGES = frozenset({"codekit", "cli"})
_PACKAGE_MODULE_SUBDIRS = {"codekit": "codekit", "cli": "interviewbuddy_cli"}
_FINGERPRINT_EXCLUDED_DIRS = {"tests", "__pycache__", ".venv", ".pytest_cache", "build", "dist", ".git"}
_FINGERPRINT_EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".pyd", ".so", ".dll"}
_REQUIRED_MANIFEST_KEYS = (
    "protocol_version",
    "codekit_fingerprint",
    "cli_fingerprint",
    "combined_fingerprint",
    "codekit_tarball_sha256",
    "cli_tarball_sha256",
    "codekit_tarball_bytes",
    "cli_tarball_bytes",
)


def _is_valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value.lower())


def _resolve_selfhost_package_root(package_name: str, *, repo_root: Path | None = None) -> Path:
    if package_name not in _ALLOWED_SELFHOST_PACKAGES:
        raise ValueError(f"Unsupported package tarball: {package_name}")
    candidates: list[Path] = []
    if repo_root is not None:
        candidates.append(Path(repo_root).resolve())
    else:
        here = Path(__file__).resolve()
        for parent_idx in (4, 3):
            if parent_idx < len(here.parents):
                candidates.append(here.parents[parent_idx])
    for root in candidates:
        pkg_root = (root / "packages" / package_name).resolve()
        if (pkg_root / "pyproject.toml").is_file():
            return pkg_root
    expected = (candidates[0] / "packages" / package_name) if candidates else Path("packages") / package_name
    raise FileNotFoundError(f"Package directory missing pyproject.toml: {expected}")


def compute_source_fingerprint_from_dir(pkg_root: Path, package_name: str) -> str:
    """Compute canonical LF-normalized SHA-256 over `<pkg_root>/<module>` matching installed site-packages."""
    if package_name not in _ALLOWED_SELFHOST_PACKAGES:
        raise ValueError(f"Unsupported package tarball: {package_name}")
    mod_root = (pkg_root / _PACKAGE_MODULE_SUBDIRS[package_name]).resolve()
    if not mod_root.is_dir():
        raise FileNotFoundError(f"Package module directory missing: {mod_root}")
    h = hashlib.sha256()
    for item in sorted(mod_root.rglob("*")):
        rel = item.relative_to(mod_root)
        if any(
            part in _FINGERPRINT_EXCLUDED_DIRS or part.startswith(".") or part.endswith(".egg-info")
            for part in rel.parts
        ):
            continue
        if not item.is_file():
            continue
        if item.suffix.lower() in _FINGERPRINT_EXCLUDED_SUFFIXES or item.name.startswith(".env"):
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


def build_tarball_bytes_from_dir(pkg_root: Path, package_name: str) -> bytes:
    """Build a deterministic `.tar.gz` of `<pkg_root>` for zero-PyPI same-origin installation."""
    if package_name not in _ALLOWED_SELFHOST_PACKAGES:
        raise ValueError(f"Unsupported package tarball: {package_name}")
    excluded_dirs = {"tests", "__pycache__", ".venv", ".pytest_cache", "build", "dist"}
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tf:
            for item in sorted(pkg_root.rglob("*")):
                rel = item.relative_to(pkg_root)
                if any(part in excluded_dirs or part.endswith(".egg-info") for part in rel.parts):
                    continue
                if item.is_dir():
                    continue
                if item.suffix in {".pyc", ".pyo"} or item.name.startswith(".env"):
                    continue
                arcname = f"{package_name}/" + "/".join(rel.parts)
                info = tarfile.TarInfo(name=arcname)
                data = item.read_bytes()
                info.size = len(data)
                info.mode = 0o644
                info.mtime = 0
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def resolve_cli_artifacts_dir() -> Path | None:
    """Resolve the explicit read-only CLI artifacts directory, or None to fall back to dev source tree."""
    env_dir = (os.environ.get(CLI_ARTIFACTS_ENV_VAR) or "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    here = Path(__file__).resolve()
    candidates: list[Path] = []
    if len(here.parents) > 3:
        candidates.append(here.parents[3] / "dist" / "cli-artifacts")
    candidates.append(DEFAULT_CONTAINER_ARTIFACTS_DIR)
    for cand in candidates:
        if (cand / MANIFEST_FILENAME).is_file():
            return cand.resolve()
    return None


def load_verified_artifacts_from_dir(artifacts_dir: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Load `manifest.json` and both `.tar.gz` bundles from a read-only artifacts dir, verifying SHA-256 digests."""
    base = Path(artifacts_dir).resolve()
    manifest_path = base / MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise FileNotFoundError(f"CLI artifacts manifest missing: {manifest_path}")
    raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw_manifest, dict):
        raise ValueError(f"CLI artifacts manifest must be a JSON object: {manifest_path}")
    missing = [k for k in _REQUIRED_MANIFEST_KEYS if k not in raw_manifest]
    if missing:
        raise ValueError(f"CLI artifacts manifest missing keys {missing}: {manifest_path}")

    ck_fp = str(raw_manifest["codekit_fingerprint"]).strip().lower()
    cli_fp = str(raw_manifest["cli_fingerprint"]).strip().lower()
    combined_fp = str(raw_manifest["combined_fingerprint"]).strip().lower()
    expected_combined = hashlib.sha256(f"codekit:{ck_fp}\ncli:{cli_fp}\n".encode("utf-8")).hexdigest()
    if not (_is_valid_sha256(ck_fp) and _is_valid_sha256(cli_fp) and combined_fp == expected_combined):
        raise ValueError(f"CLI artifacts manifest fingerprint integrity check failed: {manifest_path}")

    bundles: dict[str, bytes] = {}
    for pkg in ("codekit", "cli"):
        art_path = base / ARTIFACT_FILENAMES[pkg]
        if not art_path.is_file():
            raise FileNotFoundError(f"CLI artifact tarball missing: {art_path}")
        raw_bytes = art_path.read_bytes()
        expected_sha = str(raw_manifest[f"{pkg}_tarball_sha256"]).strip().lower()
        expected_size = int(raw_manifest[f"{pkg}_tarball_bytes"])
        actual_sha = hashlib.sha256(raw_bytes).hexdigest().lower()
        if not _is_valid_sha256(expected_sha) or actual_sha != expected_sha:
            raise ValueError(
                f"CLI artifact SHA-256 mismatch for {pkg}: expected {expected_sha[:12]}..., got {actual_sha[:12]}..."
            )
        if len(raw_bytes) != expected_size:
            raise ValueError(
                f"CLI artifact byte-length mismatch for {pkg}: expected {expected_size}, got {len(raw_bytes)}"
            )
        bundles[pkg] = raw_bytes
    return dict(raw_manifest), bundles


def build_cli_artifacts_dir(output_dir: Path, *, repo_root: Path | None = None) -> dict[str, Any]:
    """Generate deterministic `codekit` + `cli` tarballs and SHA-256 `manifest.json` at image build time."""
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    ck_root = _resolve_selfhost_package_root("codekit", repo_root=repo_root)
    cli_root = _resolve_selfhost_package_root("cli", repo_root=repo_root)

    ck_fp = compute_source_fingerprint_from_dir(ck_root, "codekit")
    cli_fp = compute_source_fingerprint_from_dir(cli_root, "cli")
    combined_fp = hashlib.sha256(f"codekit:{ck_fp}\ncli:{cli_fp}\n".encode("utf-8")).hexdigest()

    ck_bytes = build_tarball_bytes_from_dir(ck_root, "codekit")
    cli_bytes = build_tarball_bytes_from_dir(cli_root, "cli")
    ck_sha = hashlib.sha256(ck_bytes).hexdigest()
    cli_sha = hashlib.sha256(cli_bytes).hexdigest()

    manifest: dict[str, Any] = {
        "protocol_version": 2,
        "codekit_fingerprint": ck_fp,
        "cli_fingerprint": cli_fp,
        "combined_fingerprint": combined_fp,
        "codekit_tarball_sha256": ck_sha,
        "cli_tarball_sha256": cli_sha,
        "codekit_tarball_bytes": len(ck_bytes),
        "cli_tarball_bytes": len(cli_bytes),
        "artifacts": {
            "codekit": {
                "filename": ARTIFACT_FILENAMES["codekit"],
                "sha256": ck_sha,
                "bytes": len(ck_bytes),
            },
            "cli": {
                "filename": ARTIFACT_FILENAMES["cli"],
                "sha256": cli_sha,
                "bytes": len(cli_bytes),
            },
        },
    }
    (out / ARTIFACT_FILENAMES["codekit"]).write_bytes(ck_bytes)
    (out / ARTIFACT_FILENAMES["cli"]).write_bytes(cli_bytes)
    (out / MANIFEST_FILENAME).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Build-time self-verification: fail build immediately if written artifacts cannot be verified.
    verified_manifest, _ = load_verified_artifacts_from_dir(out)
    return verified_manifest


@lru_cache(maxsize=8)
def _load_bundle_state(artifacts_dir_key: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    if artifacts_dir_key:
        return load_verified_artifacts_from_dir(Path(artifacts_dir_key))
    ck_root = _resolve_selfhost_package_root("codekit")
    cli_root = _resolve_selfhost_package_root("cli")
    ck_fp = compute_source_fingerprint_from_dir(ck_root, "codekit")
    cli_fp = compute_source_fingerprint_from_dir(cli_root, "cli")
    combined_fp = hashlib.sha256(f"codekit:{ck_fp}\ncli:{cli_fp}\n".encode("utf-8")).hexdigest()
    ck_bytes = build_tarball_bytes_from_dir(ck_root, "codekit")
    cli_bytes = build_tarball_bytes_from_dir(cli_root, "cli")
    ck_sha = hashlib.sha256(ck_bytes).hexdigest()
    cli_sha = hashlib.sha256(cli_bytes).hexdigest()
    manifest: dict[str, Any] = {
        "protocol_version": 2,
        "codekit_fingerprint": ck_fp,
        "cli_fingerprint": cli_fp,
        "combined_fingerprint": combined_fp,
        "codekit_tarball_sha256": ck_sha,
        "cli_tarball_sha256": cli_sha,
        "codekit_tarball_bytes": len(ck_bytes),
        "cli_tarball_bytes": len(cli_bytes),
    }
    return manifest, {"codekit": ck_bytes, "cli": cli_bytes}


def _active_artifacts_key() -> str:
    resolved = resolve_cli_artifacts_dir()
    return str(resolved) if resolved is not None else ""


def compute_package_source_fingerprint(package_name: str) -> str:
    """Return canonical LF-normalized SHA-256 over `packages/<pkg>/<module>` (from verified artifacts or dev repo)."""
    if package_name not in _ALLOWED_SELFHOST_PACKAGES:
        raise ValueError(f"Unsupported package tarball: {package_name}")
    manifest, _ = _load_bundle_state(_active_artifacts_key())
    return str(manifest[f"{package_name}_fingerprint"])


def build_local_package_tarball(package_name: str) -> bytes:
    """Return verified `.tar.gz` bytes for `codekit` or `cli` (read-only artifacts dir in container, repo fallback in dev)."""
    if package_name not in _ALLOWED_SELFHOST_PACKAGES:
        raise ValueError(f"Unsupported package tarball: {package_name}")
    _, bundles = _load_bundle_state(_active_artifacts_key())
    return bundles[package_name]


def get_edge_bundle_manifest() -> dict[str, Any]:
    """Return verified fingerprints and tarball SHA-256 digests for same-origin Edge CLI install & upgrade."""
    manifest, _ = _load_bundle_state(_active_artifacts_key())
    return dict(manifest)


def clear_artifact_caches() -> None:
    _load_bundle_state.cache_clear()


compute_package_source_fingerprint.cache_clear = clear_artifact_caches  # type: ignore[attr-defined]
build_local_package_tarball.cache_clear = clear_artifact_caches  # type: ignore[attr-defined]
get_edge_bundle_manifest.cache_clear = clear_artifact_caches  # type: ignore[attr-defined]


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build same-origin CLI tarballs and SHA-256 manifest.json.")
    parser.add_argument("--repo-root", default=None, help="Root directory containing packages/codekit and packages/cli")
    parser.add_argument("--output-dir", required=True, help="Output directory for generated CLI artifacts")
    args = parser.parse_args(argv)
    manifest = build_cli_artifacts_dir(
        Path(args.output_dir),
        repo_root=Path(args.repo_root) if args.repo_root else None,
    )
    print(
        json.dumps(
            {
                "ok": True,
                "output_dir": str(Path(args.output_dir).resolve()),
                "combined_fingerprint": manifest["combined_fingerprint"],
                "codekit_tarball_sha256": manifest["codekit_tarball_sha256"],
                "cli_tarball_sha256": manifest["cli_tarball_sha256"],
            },
            ensure_ascii=False,
        )
    )
    return 0


__all__ = [
    "ARTIFACT_FILENAMES",
    "CLI_ARTIFACTS_ENV_VAR",
    "DEFAULT_CONTAINER_ARTIFACTS_DIR",
    "MANIFEST_FILENAME",
    "build_cli_artifacts_dir",
    "build_local_package_tarball",
    "build_tarball_bytes_from_dir",
    "clear_artifact_caches",
    "compute_package_source_fingerprint",
    "compute_source_fingerprint_from_dir",
    "get_edge_bundle_manifest",
    "load_verified_artifacts_from_dir",
    "resolve_cli_artifacts_dir",
]


if __name__ == "__main__":
    raise SystemExit(_main())
