"""Hardened, pull-only repository and archive fetcher for `source.import_url` (Spec §19.2).

Never executes any code inside cloned repositories or extracted archives. Enforces:
- Host trust policy + DNS pre-resolution / anti-rebinding before every connection or redirect hop
- `git clone --depth 1 --filter=blob:none --no-recurse-submodules`
- `-c protocol.allow=never -c protocol.https.allow=always -c protocol.ssh.allow=user`
- `GIT_LFS_SKIP_SMUDGE=1`, `-c transfer.fsckObjects=true`, `-c core.symlinks=false`
- ZIP bomb expansion ratio, entry count, path traversal, and uncompressed byte gates
"""
from __future__ import annotations

import io
import os
import shutil
import stat
import subprocess
import tarfile
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from codekit.git_fetch_policy import (
    _SAFE_BRANCH_RE,
    DEFAULT_CLONE_MAX_BYTES,
    DEFAULT_CLONE_MAX_FILES,
    DEFAULT_CLONE_TIMEOUT_S,
    MAX_ARCHIVE_DOWNLOAD_BYTES,
    MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    MAX_EXPANSION_RATIO,
    MAX_REDIRECTS,
    MAX_ZIP_ENTRIES,
    GitFetchConfirmationRequired,
    GitFetchError,
    GitFetchLimitError,
    GitFetchPolicyError,
    GitFetchResult,
    ResolverFn,
    SubprocessRunner,
    _default_runner,
    _enforce_host_policy,
    _measure_tree,
)
from codekit.sources import redact_source


def hardened_git_clone(
    url: str,
    dest_dir: str | Path,
    *,
    branch: str | None = None,
    auth_token: str | None = None,
    timeout_seconds: float = DEFAULT_CLONE_TIMEOUT_S,
    max_bytes: int = DEFAULT_CLONE_MAX_BYTES,
    max_files: int = DEFAULT_CLONE_MAX_FILES,
    trusted_hosts: Iterable[str] | None = None,
    trusted_private_hosts: Iterable[str] | None = None,
    config_path: Path | None = None,
    host_checker: Callable[..., Any] | None = None,
    runner: SubprocessRunner | None = None,
    resolver: ResolverFn | None = None,
) -> GitFetchResult:
    """Shallow-clone a git repo into local cache with hardened git flags and zero code execution."""
    clean_url = (url or "").strip()
    scheme, host, resolved_ips = _enforce_host_policy(
        clean_url,
        trusted_hosts=trusted_hosts,
        trusted_private_hosts=trusted_private_hosts,
        config_path=config_path,
        host_checker=host_checker,
        resolver=resolver,
    )
    clean_branch = (branch or "").strip()
    if clean_branch and (clean_branch.startswith("-") or not _SAFE_BRANCH_RE.match(clean_branch) or ".." in clean_branch):
        raise GitFetchPolicyError(f"Invalid branch name: {clean_branch!r}")

    dest = Path(dest_dir)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and any(dest.iterdir()):
        shutil.rmtree(dest, ignore_errors=True)

    argv = [
        "git",
        "clone",
        "-c",
        "protocol.allow=never",
        "-c",
        "protocol.https.allow=always",
        "-c",
        "protocol.ssh.allow=user",
        "-c",
        "http.followRedirects=false",
        "-c",
        "transfer.fsckObjects=true",
        "-c",
        "core.symlinks=false",
        "--depth",
        "1",
        "--filter=blob:none",
        "--no-recurse-submodules",
        "--single-branch",
    ]
    if clean_branch:
        argv.extend(["--branch", clean_branch])
    argv.extend(["--", clean_url, str(dest)])

    env = os.environ.copy()
    env["GIT_LFS_SKIP_SMUDGE"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    if auth_token and scheme == "https":
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = f"http.https://{host}/.extraHeader"
        env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: bearer {auth_token}"

    run_fn = runner or _default_runner
    try:
        rc, _out, err = run_fn(argv, env=env, cwd=str(dest.parent), timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        shutil.rmtree(dest, ignore_errors=True)
        raise GitFetchLimitError(f"git clone timed out after {timeout_seconds}s") from exc

    if rc != 0:
        shutil.rmtree(dest, ignore_errors=True)
        safe_err = redact_source(err).replace(auth_token, "[REDACTED]") if auth_token else redact_source(err)
        raise GitFetchError(f"git clone failed (rc={rc}): {safe_err[:400]}")

    try:
        file_count, total_bytes = _measure_tree(dest, max_files=max_files, max_bytes=max_bytes)
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise

    sha_rc, sha_out, _ = run_fn(["git", "-C", str(dest), "rev-parse", "HEAD"], env=env, cwd=str(dest), timeout=10.0)
    commit_sha = sha_out.strip() if sha_rc == 0 else ""

    return GitFetchResult(
        url=clean_url,
        local_path=dest,
        commit_sha=commit_sha,
        branch=clean_branch,
        file_count=file_count,
        total_bytes=total_bytes,
        resolved_ips=resolved_ips,
    )


def _validate_archive_member_path(raw_name: str) -> PurePosixPath:
    norm = raw_name.replace("\\", "/").lstrip("/")
    if not norm or "\\" in raw_name or raw_name.startswith("/") or ":" in raw_name:
        raise GitFetchPolicyError(f"Unsafe archive entry path: {raw_name!r}")
    p = PurePosixPath(norm)
    if ".." in p.parts:
        raise GitFetchPolicyError(f"Archive path traversal rejected: {raw_name!r}")
    return p


def _extract_zip_safely(
    raw_bytes: bytes,
    dest: Path,
    *,
    max_entries: int,
    max_uncompressed_bytes: int,
    max_expansion_ratio: float,
) -> tuple[int, int]:
    compressed_size = max(1, len(raw_bytes))
    dest_resolved = dest.resolve()
    total_out = 0
    file_count = 0

    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        files = [info for info in zf.infolist() if not info.is_dir()]
        if len(files) > max_entries:
            raise GitFetchLimitError(f"Archive entry count {len(files)} exceeds limit {max_entries}")
        declared_total = sum(max(0, info.file_size) for info in files)
        if declared_total > max_uncompressed_bytes:
            raise GitFetchLimitError("Archive declared uncompressed size exceeds limit")
        if (declared_total / compressed_size) > max_expansion_ratio:
            raise GitFetchLimitError("Archive rejected by ZIP bomb expansion ratio gate")

        for info in files:
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise GitFetchPolicyError(f"Symlink entry rejected in ZIP archive: {info.filename}")
            rel = _validate_archive_member_path(info.filename)
            target = (dest / Path(*rel.parts)).resolve()
            if not target.is_relative_to(dest_resolved):
                raise GitFetchPolicyError(f"Archive member escapes target directory: {info.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as out:
                while chunk := src.read(65536):
                    total_out += len(chunk)
                    if total_out > max_uncompressed_bytes:
                        raise GitFetchLimitError("Archive uncompressed bytes exceeded safety cap")
                    if (total_out / compressed_size) > max_expansion_ratio:
                        raise GitFetchLimitError("Archive rejected mid-stream by ZIP bomb expansion ratio gate")
                    out.write(chunk)
            file_count += 1
    return file_count, total_out


def _extract_targz_safely(
    raw_bytes: bytes,
    dest: Path,
    *,
    max_entries: int,
    max_uncompressed_bytes: int,
    max_expansion_ratio: float,
) -> tuple[int, int]:
    compressed_size = max(1, len(raw_bytes))
    dest_resolved = dest.resolve()
    total_out = 0
    file_count = 0

    with tarfile.open(fileobj=io.BytesIO(raw_bytes), mode="r:gz") as tf:
        members = tf.getmembers()
        files = [m for m in members if not m.isdir()]
        if len(files) > max_entries:
            raise GitFetchLimitError(f"Archive entry count {len(files)} exceeds limit {max_entries}")
        for m in files:
            if m.issym() or m.islnk() or not m.isreg():
                raise GitFetchPolicyError(f"Unsupported or unsafe tar member type: {m.name}")
            rel = _validate_archive_member_path(m.name)
            target = (dest / Path(*rel.parts)).resolve()
            if not target.is_relative_to(dest_resolved):
                raise GitFetchPolicyError(f"Archive member escapes target directory: {m.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            extracted = tf.extractfile(m)
            if extracted is None:
                continue
            with extracted, target.open("wb") as out:
                while chunk := extracted.read(65536):
                    total_out += len(chunk)
                    if total_out > max_uncompressed_bytes:
                        raise GitFetchLimitError("Archive uncompressed bytes exceeded safety cap")
                    if (total_out / compressed_size) > max_expansion_ratio:
                        raise GitFetchLimitError("Archive rejected by compression expansion ratio gate")
                    out.write(chunk)
            file_count += 1
    return file_count, total_out


def hardened_archive_fetch(
    url: str,
    dest_dir: str | Path,
    *,
    auth_token: str | None = None,
    timeout_seconds: float = 60.0,
    max_download_bytes: int = MAX_ARCHIVE_DOWNLOAD_BYTES,
    max_uncompressed_bytes: int = MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    max_entries: int = MAX_ZIP_ENTRIES,
    max_expansion_ratio: float = MAX_EXPANSION_RATIO,
    trusted_hosts: Iterable[str] | None = None,
    trusted_private_hosts: Iterable[str] | None = None,
    config_path: Path | None = None,
    host_checker: Callable[..., Any] | None = None,
    transport: httpx.BaseTransport | None = None,
    resolver: ResolverFn | None = None,
) -> GitFetchResult:
    """Download and safely extract `.zip` / `.tar.gz` / `.tgz` source archives with SSRF and bomb gates."""
    current_url = (url or "").strip()
    if not current_url.lower().startswith("https://"):
        raise GitFetchPolicyError("Archive fetch strictly requires https:// URL")

    headers = {"User-Agent": "InterviewBuddy-Codekit/1.0"}
    client_kwargs: dict[str, Any] = {"timeout": timeout_seconds, "follow_redirects": False}
    if transport is not None:
        client_kwargs["transport"] = transport

    resolved_ips: tuple[str, ...] = ()
    raw_bytes = b""
    with httpx.Client(**client_kwargs) as client:
        for _ in range(MAX_REDIRECTS + 1):
            _scheme, _host, resolved_ips = _enforce_host_policy(
                current_url,
                trusted_hosts=trusted_hosts,
                trusted_private_hosts=trusted_private_hosts,
                config_path=config_path,
                host_checker=host_checker,
                resolver=resolver,
            )
            req_headers = dict(headers)
            if auth_token:
                req_headers["Authorization"] = f"Bearer {auth_token}"
            resp = client.get(current_url, headers=req_headers)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = (resp.headers.get("location") or "").strip()
                if not loc:
                    raise GitFetchPolicyError("Redirect response missing Location header")
                current_url = urljoin(current_url, loc)
                continue
            if not 200 <= resp.status_code < 300:
                raise GitFetchError(f"Archive download failed (HTTP {resp.status_code})")
            content_len = resp.headers.get("content-length")
            if content_len and content_len.isdigit() and int(content_len) > max_download_bytes:
                raise GitFetchLimitError("Archive download Content-Length exceeds safety cap")
            raw_bytes = resp.content
            if len(raw_bytes) > max_download_bytes:
                raise GitFetchLimitError("Archive download payload exceeds safety cap")
            break
        else:
            raise GitFetchPolicyError("Too many redirects during archive fetch")

    dest = Path(dest_dir)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)

    path_low = urlsplit(current_url).path.lower()
    try:
        if path_low.endswith((".tar.gz", ".tgz")):
            file_count, total_bytes = _extract_targz_safely(
                raw_bytes,
                dest,
                max_entries=max_entries,
                max_uncompressed_bytes=max_uncompressed_bytes,
                max_expansion_ratio=max_expansion_ratio,
            )
        elif path_low.endswith(".zip"):
            file_count, total_bytes = _extract_zip_safely(
                raw_bytes,
                dest,
                max_entries=max_entries,
                max_uncompressed_bytes=max_uncompressed_bytes,
                max_expansion_ratio=max_expansion_ratio,
            )
        else:
            raise GitFetchPolicyError("Unsupported archive extension; expected .zip, .tar.gz, or .tgz")
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise

    return GitFetchResult(
        url=current_url,
        local_path=dest,
        commit_sha="",
        branch="",
        file_count=file_count,
        total_bytes=total_bytes,
        resolved_ips=resolved_ips,
    )


__all__ = [
    "DEFAULT_CLONE_MAX_BYTES",
    "DEFAULT_CLONE_MAX_FILES",
    "DEFAULT_CLONE_TIMEOUT_S",
    "MAX_ARCHIVE_DOWNLOAD_BYTES",
    "MAX_ARCHIVE_UNCOMPRESSED_BYTES",
    "MAX_EXPANSION_RATIO",
    "MAX_ZIP_ENTRIES",
    "GitFetchConfirmationRequired",
    "GitFetchError",
    "GitFetchLimitError",
    "GitFetchPolicyError",
    "GitFetchResult",
    "hardened_archive_fetch",
    "hardened_git_clone",
]
