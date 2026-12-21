"""Host trust policy, SSRF/DNS-rebinding guards, limits, and result types for git_fetch."""
from __future__ import annotations

import ipaddress
import os
import re
import socket
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

MAX_ZIP_ENTRIES = 200
MAX_EXPANSION_RATIO = 20.0
MAX_ARCHIVE_DOWNLOAD_BYTES = 50 * 1024 * 1024
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
DEFAULT_CLONE_MAX_BYTES = 200 * 1024 * 1024
DEFAULT_CLONE_MAX_FILES = 20_000
DEFAULT_CLONE_TIMEOUT_S = 120.0
MAX_REDIRECTS = 5

_BUILTIN_TRUSTED_HOSTS: frozenset[str] = frozenset({
    "github.com",
    "gitlab.com",
    "gitee.com",
    "gitcode.com",
    "bitbucket.org",
    "codeberg.org",
    "dev.azure.com",
    "git.sr.ht",
})
_PRIVATE_EXACT = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal"})
_PRIVATE_SUFFIXES = (".local", ".internal", ".localhost", ".localdomain", ".arpa")
_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_ALIBABA_META_IP = ipaddress.IPv4Address("100.100.100.200")
_SCP_SSH_RE = re.compile(r"^([A-Za-z0-9_.-]+)@([A-Za-z0-9.-]+):([^\s]+)$")
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/\-]+$")

SubprocessRunner = Callable[..., tuple[int, str, str]]
ResolverFn = Callable[[str, int], tuple[str, ...]]


class GitFetchError(RuntimeError):
    """Base error for hardened repository and archive fetch failures."""


class GitFetchPolicyError(GitFetchError, ValueError):
    """Raised when URL scheme, credentials, host trust, DNS rebind, or path traversal is blocked."""


class GitFetchConfirmationRequired(GitFetchPolicyError):
    """Raised when an unknown public HTTPS host requires explicit local user trust confirmation."""

    def __init__(self, message: str, *, decision: Any = None) -> None:
        super().__init__(message)
        self.decision = decision


class GitFetchLimitError(GitFetchError):
    """Raised when repo size, file count, archive entries, or expansion ratio exceeds safety gates."""


@dataclass(frozen=True)
class GitFetchResult:
    url: str
    local_path: Path
    commit_sha: str
    branch: str
    file_count: int
    total_bytes: int
    resolved_ips: tuple[str, ...]


def _default_runner(argv: list[str], *, env: dict[str, str], cwd: str | None, timeout: float) -> tuple[int, str, str]:
    extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    proc = subprocess.run(
        argv,
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        shell=False,
        check=False,
        **extra,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _default_resolver(host: str, port: int) -> tuple[str, ...]:
    answers = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    return tuple(dict.fromkeys(str(item[4][0]) for item in answers if item and len(item) >= 5))


def _is_private_or_meta_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> tuple[bool, bool]:
    mapped = getattr(ip_obj, "ipv4_mapped", None)
    if mapped is not None:
        return _is_private_or_meta_ip(mapped)
    never = (
        ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or (isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj == _ALIBABA_META_IP)
    )
    in_cgnat = isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET
    priv = never or in_cgnat or ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_reserved or not ip_obj.is_global
    return priv, never


def _standalone_host_check(
    url: str,
    *,
    trusted_hosts: Iterable[str] | None,
    trusted_private_hosts: Iterable[str] | None,
    resolver: ResolverFn | None,
) -> tuple[str, str, tuple[str, ...]]:
    raw = (url or "").strip()
    if (
        not raw
        or len(raw) > 2048
        or any(ord(c) <= 32 or ord(c) == 127 for c in raw)
        or "%00" in raw.lower()
        or "\\" in raw
        or raw.startswith("-")
    ):
        raise GitFetchPolicyError("Invalid repository or archive URL")
    low = raw.lower()
    if low.startswith("ext:") or "::" in low.split("/", 1)[0]:
        raise GitFetchPolicyError("Blocked git transport protocol (ext::)")

    scp = _SCP_SSH_RE.match(raw) if "://" not in raw else None
    if scp:
        user, host, path = scp.group(1), scp.group(2).lower(), scp.group(3)
        if ":" in user or user != "git" or ".." in path.split("/") or path.startswith("-"):
            raise GitFetchPolicyError("Invalid or credential-bearing SSH URL")
        scheme, port, is_ssh = "ssh", 22, True
    else:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        if scheme not in ("https", "ssh"):
            raise GitFetchPolicyError(f"Unsupported or blocked protocol scheme: {scheme or 'none'}")
        if not parts.hostname or "%" in parts.netloc:
            raise GitFetchPolicyError("Malformed URL hostname")
        if scheme == "https" and (parts.username is not None or parts.password is not None or "@" in parts.netloc):
            raise GitFetchPolicyError("Embedded credentials in URL are not allowed")
        if scheme == "ssh" and (parts.password is not None or (parts.username and (":" in parts.username or parts.username != "git"))):
            raise GitFetchPolicyError("Embedded credentials in SSH URL are not allowed")
        host = parts.hostname.lower()
        port = parts.port or (22 if scheme == "ssh" else 443)
        is_ssh = scheme == "ssh"

    try:
        ips = (str(ipaddress.ip_address(host)),)
    except ValueError:
        try:
            ips = tuple(dict.fromkeys(str(x) for x in (resolver or _default_resolver)(host, port) if x))
        except Exception as exc:
            raise GitFetchPolicyError(f"DNS resolution failed for {host}") from exc
    if not ips:
        raise GitFetchPolicyError(f"No DNS records resolved for {host}")

    priv_allow = {str(h).strip().lower() for h in (trusted_private_hosts or ()) if str(h).strip()}
    pub_allow = {str(h).strip().lower() for h in (trusted_hosts or ()) if str(h).strip()}
    any_priv = False
    for ip_s in ips:
        priv, never = _is_private_or_meta_ip(ipaddress.ip_address(ip_s))
        if never:
            raise GitFetchPolicyError(f"Blocked metadata or reserved IP for {host}")
        any_priv = any_priv or priv

    if any_priv or host in _PRIVATE_EXACT or any(host.endswith(s) for s in _PRIVATE_SUFFIXES):
        if host not in priv_allow:
            raise GitFetchPolicyError(f"Private or DNS-rebound IP blocked for {host}")
    elif host not in _BUILTIN_TRUSTED_HOSTS and host not in pub_allow:
        if is_ssh:
            raise GitFetchPolicyError(f"Untrusted SSH host: {host}")
        raise GitFetchConfirmationRequired(f"Unknown public host requires local trust confirmation: {host}")
    return scheme, host, ips


def _enforce_host_policy(
    url: str,
    *,
    trusted_hosts: Iterable[str] | None,
    trusted_private_hosts: Iterable[str] | None,
    config_path: Path | None,
    host_checker: Callable[..., Any] | None,
    resolver: ResolverFn | None,
) -> tuple[str, str, tuple[str, ...]]:
    checker = host_checker
    if checker is None:
        try:
            from interviewbuddy_cli.host_policy import evaluate_host_policy

            checker = evaluate_host_policy
        except ImportError:
            checker = None
    if checker is None:
        return _standalone_host_check(
            url,
            trusted_hosts=trusted_hosts,
            trusted_private_hosts=trusted_private_hosts,
            resolver=resolver,
        )

    decision = checker(
        url,
        config_path=config_path,
        trusted_hosts=trusted_hosts,
        trusted_private_hosts=trusted_private_hosts,
        resolver=resolver,
    )
    if getattr(decision, "allowed", False):
        return (
            str(getattr(decision, "scheme", "https")),
            str(getattr(decision, "host", "")),
            tuple(getattr(decision, "resolved_ips", ())),
        )
    if getattr(decision, "requires_confirmation", False):
        raise GitFetchConfirmationRequired(str(getattr(decision, "message", "Confirmation required")), decision=decision)
    raise GitFetchPolicyError(str(getattr(decision, "message", "Host rejected by policy")))


def _measure_tree(root: Path, *, max_files: int, max_bytes: int) -> tuple[int, int]:
    file_count = 0
    total_bytes = 0
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root)
        in_git_dir = rel_dir.parts[:1] == (".git",)
        for fname in filenames:
            fpath = Path(dirpath) / fname
            if fpath.is_symlink():
                raise GitFetchPolicyError(f"Symlink rejected in fetched repository: {fpath.name}")
            size = fpath.stat().st_size
            total_bytes += size
            if not in_git_dir:
                file_count += 1
            if file_count > max_files or total_bytes > max_bytes:
                raise GitFetchLimitError(
                    f"Repository exceeds safety cap (files={file_count}/{max_files}, bytes={total_bytes}/{max_bytes})"
                )
    return file_count, total_bytes


__all__ = [
    "DEFAULT_CLONE_MAX_BYTES",
    "DEFAULT_CLONE_MAX_FILES",
    "DEFAULT_CLONE_TIMEOUT_S",
    "MAX_ARCHIVE_DOWNLOAD_BYTES",
    "MAX_ARCHIVE_UNCOMPRESSED_BYTES",
    "MAX_EXPANSION_RATIO",
    "MAX_REDIRECTS",
    "MAX_ZIP_ENTRIES",
    "_BUILTIN_TRUSTED_HOSTS",
    "_SAFE_BRANCH_RE",
    "GitFetchConfirmationRequired",
    "GitFetchError",
    "GitFetchLimitError",
    "GitFetchPolicyError",
    "GitFetchResult",
    "ResolverFn",
    "SubprocessRunner",
    "_default_resolver",
    "_default_runner",
    "_enforce_host_policy",
    "_is_private_or_meta_ip",
    "_measure_tree",
    "_standalone_host_check",
]
