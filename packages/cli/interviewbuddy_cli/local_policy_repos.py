"""Repository identity, managed clone discovery, and host validation helpers for local policy."""
from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Mapping
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from interviewbuddy_cli.privacy_guard import check_privacy_blocklist

NINE_TASK_KINDS: frozenset[str] = frozenset(
    {
        "project.scan",
        "project.refresh_card",
        "project.deep_dive",
        "project.git_digest",
        "sandbox.verify_code",
        "sandbox.run_repo_tests",
        "profile.pull",
        "source.import_url",
        "knowledge.search",
    }
)

BUILTIN_CODE_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "gitlab.com",
        "gitee.com",
        "gitcode.com",
        "bitbucket.org",
        "codeberg.org",
        "dev.azure.com",
        "git.sr.ht",
    }
)

DEFAULT_APPROVAL_MODES: dict[str, str] = {
    "project.scan": "first_confirm",
    "project.refresh_card": "first_confirm",
    "project.deep_dive": "first_confirm",
    "project.git_digest": "auto",
    "sandbox.verify_code": "auto",
    "sandbox.run_repo_tests": "always_confirm",
    "profile.pull": "always_confirm",
    "source.import_url": "first_confirm",
    "knowledge.search": "auto",
}

_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@:-]{0,119}$")
_SHELL_META_RE = re.compile(r"[;&|`$\r\n\x00]")
MANAGED_REPOS_DIR_NAME = "repos"
_CLONE_SLUG_HASH_RE = re.compile(r"-[0-9a-fA-F]{10}$")
_SCP_GIT_URL_RE = re.compile(r"^[^@\s:/]+@([^:\s/]+):(.+)$")
_WEB_REPO_SUBPATHS: frozenset[str] = frozenset(
    {"tree", "blob", "commit", "commits", "pull", "pulls", "issues", "releases", "archive", "compare"}
)


def _safe_clone_slug(url: str) -> str:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:10]
    tail = (urlsplit(url).path or "repo").strip("/").split("/")[-1] or "repo"
    clean_tail = re.sub(r"[^A-Za-z0-9._-]+", "-", tail).removesuffix(".git")[:40] or "repo"
    return f"{clean_tail}-{digest}"


def _strip_url_credentials(raw_url: str) -> str:
    clean = str(raw_url or "").strip()
    if not clean or "://" not in clean:
        return clean
    parsed = urlsplit(clean)
    if parsed.scheme.lower() in ("http", "https") and "@" in parsed.netloc:
        host_port = parsed.netloc.rsplit("@", 1)[-1]
        return urlunsplit((parsed.scheme, host_port, parsed.path, parsed.query, parsed.fragment))
    return clean


def _normalize_git_repo_identity(raw_url: str) -> tuple[str, str, str] | None:
    """Normalize HTTPS / SSH git URLs into `(host_lower, owner_lower, repo_lower)`."""
    clean = str(raw_url or "").strip()
    if not clean or _SHELL_META_RE.search(clean):
        return None
    low = clean.lower()
    if low.startswith(("file://", "ext::", "javascript:", "data:")):
        return None

    host = ""
    path_str = ""
    if "://" not in clean:
        scp_m = _SCP_GIT_URL_RE.match(clean)
        if not scp_m:
            return None
        host = scp_m.group(1).strip().lower()
        path_str = scp_m.group(2).strip()
    else:
        parsed = urlsplit(clean)
        if parsed.scheme.lower() not in ("https", "http", "ssh", "git") or not parsed.hostname:
            return None
        host = parsed.hostname.strip().lower()
        path_str = parsed.path

    path_str = path_str.strip().strip("/")
    if not host or not path_str:
        return None
    if path_str.lower().endswith(".git"):
        path_str = path_str[:-4].rstrip("/")
    parts = [p for p in path_str.split("/") if p]
    if len(parts) < 2 or any(p in (".", "..") for p in parts):
        return None
    if len(parts) >= 3 and parts[2].lower() in _WEB_REPO_SUBPATHS:
        owner = parts[0].lower()
        repo = parts[1].lower()
    elif len(parts) == 2:
        owner = parts[0].lower()
        repo = parts[1].lower()
    else:
        owner = "/".join(parts[:-1]).lower()
        repo = parts[-1].lower()
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    return host, owner, repo


def _parse_origin_from_git_config(config_path: Path) -> str | None:
    try:
        raw = config_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    in_origin = False
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            header = stripped[1:-1].strip()
            in_origin = header.lower() == 'remote "origin"'
            continue
        if in_origin and "=" in stripped:
            key, val = stripped.split("=", 1)
            if key.strip().lower() == "url":
                url = val.strip().strip("\"'")
                if url:
                    return _strip_url_credentials(url)
    return None


def _read_git_origin_url(repo_path: Path) -> str | None:
    """Safely read `origin` remote URL for a git repo (never fails on non-git dirs)."""
    try:
        resolved = Path(repo_path).expanduser().resolve(strict=False)
        if not resolved.is_dir():
            return None
        git_marker = resolved / ".git"
        if not git_marker.exists():
            return None
        cfg_file = git_marker / "config"
        if cfg_file.is_file():
            url = _parse_origin_from_git_config(cfg_file)
            if url:
                return url
        from interviewbuddy_cli.win_proc import subprocess_no_window_kwargs

        proc = subprocess.run(
            ["git", "-C", str(resolved), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=3.0,
            shell=False,
            check=False,
            **subprocess_no_window_kwargs(subprocess),
        )
        if proc.returncode == 0:
            out = (proc.stdout or "").strip()
            if out:
                return _strip_url_credentials(out)
    except Exception:
        return None
    return None


def list_managed_repos(
    ib_home: Path | str | None,
    *,
    home_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Discover managed cloned repositories under `<ib_home>/repos` passing privacy checks."""
    if ib_home is None:
        return []
    try:
        managed_root = Path(ib_home).expanduser().resolve(strict=False) / MANAGED_REPOS_DIR_NAME
        if not managed_root.is_dir():
            return []
        managed_root_resolved = managed_root.resolve()
        children = sorted(managed_root_resolved.iterdir(), key=lambda p: p.name)
    except OSError:
        return []

    raw_items: list[tuple[str, str, Path, str]] = []
    alias_counts: dict[str, int] = {}
    for child in children:
        try:
            if child.is_symlink():
                continue
            resolved = child.resolve()
            if not resolved.is_dir() or managed_root_resolved not in resolved.parents:
                continue
        except OSError:
            continue
        if not check_privacy_blocklist(resolved, home_dir=home_dir).allowed:
            continue
        slug = child.name
        clean_alias = _CLONE_SLUG_HASH_RE.sub("", slug) or slug
        alias_counts[clean_alias.lower()] = alias_counts.get(clean_alias.lower(), 0) + 1
        origin_url = _read_git_origin_url(resolved) or ""
        raw_items.append((clean_alias, slug, resolved, origin_url))

    out: list[dict[str, Any]] = []
    for clean_alias, slug, resolved, origin_url in raw_items:
        final_alias = clean_alias if alias_counts.get(clean_alias.lower(), 0) == 1 else slug
        out.append(
            {
                "alias": final_alias,
                "slug": slug,
                "path": str(resolved),
                "remote_url": origin_url,
                "managed": True,
            }
        )
    return out


def match_local_repo_for_url(
    policy: Mapping[str, Any],
    url: str,
    *,
    ib_home: Path | str | None = None,
    home_dir: Path | None = None,
) -> tuple[str, Path, str] | None:
    """Match a remote git URL against explicitly authorized repos first, then managed clones."""
    clean_url = str(url or "").strip()
    if not clean_url:
        return None
    target_id = _normalize_git_repo_identity(clean_url)
    expected_slug = _safe_clone_slug(clean_url)

    repos = policy.get("repos") or {}
    if isinstance(repos, Mapping) and target_id is not None:
        for alias, entry in repos.items():
            if not isinstance(entry, Mapping) or not entry.get("path"):
                continue
            repo_path = Path(str(entry["path"])).expanduser().resolve(strict=False)
            if not repo_path.is_dir():
                continue
            if not check_privacy_blocklist(repo_path, home_dir=home_dir).allowed:
                continue
            origin_url = _read_git_origin_url(repo_path)
            if origin_url and _normalize_git_repo_identity(origin_url) == target_id:
                return str(alias), repo_path, "authorized_local"

    for entry in list_managed_repos(ib_home, home_dir=home_dir):
        entry_path = Path(entry["path"]).resolve(strict=False)
        if not entry_path.is_dir():
            continue
        if not check_privacy_blocklist(entry_path, home_dir=home_dir).allowed:
            continue
        remote_url = str(entry.get("remote_url") or "")
        matched_remote = bool(
            target_id is not None and remote_url and _normalize_git_repo_identity(remote_url) == target_id
        )
        matched_slug = bool(expected_slug and str(entry.get("slug") or "") == expected_slug)
        if matched_remote or matched_slug:
            return str(entry["alias"]), entry_path, "managed_clone"

    return None


def _extract_host(url: str) -> tuple[str | None, str | None]:
    clean = str(url or "").strip()
    low = clean.lower()
    if not clean or _SHELL_META_RE.search(clean):
        return None, "UNSAFE_URL_CHARS"
    if low.startswith(("file://", "ext::", "javascript:", "data:")):
        return None, "FORBIDDEN_URL_SCHEME"
    if low.startswith("git@"):
        host_part = clean.split("@", 1)[1].split(":", 1)[0].strip().lower()
        return (host_part, None) if host_part else (None, "INVALID_URL")
    parsed = urlsplit(clean)
    if parsed.scheme.lower() not in ("https", "http", "ssh") or not parsed.hostname:
        return None, "UNSUPPORTED_URL_SCHEME"
    return parsed.hostname.lower(), None


def _is_private_or_local_host(host: str) -> bool:
    low = host.strip().lower()
    if low in ("localhost", "127.0.0.1", "::1") or low.endswith((".local", ".internal", ".corp", ".lan")):
        return True
    try:
        ip_obj = ip_address(low)
        return bool(
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
            or ip_obj.is_multicast
            or ip_obj.is_unspecified
        )
    except ValueError:
        return False


__all__ = [
    "BUILTIN_CODE_HOSTS",
    "DEFAULT_APPROVAL_MODES",
    "MANAGED_REPOS_DIR_NAME",
    "NINE_TASK_KINDS",
    "_ALIAS_RE",
    "_CLONE_SLUG_HASH_RE",
    "_SCP_GIT_URL_RE",
    "_SHELL_META_RE",
    "_WEB_REPO_SUBPATHS",
    "_extract_host",
    "_is_private_or_local_host",
    "_normalize_git_repo_identity",
    "_parse_origin_from_git_config",
    "_read_git_origin_url",
    "_safe_clone_slug",
    "_strip_url_credentials",
    "list_managed_repos",
    "match_local_repo_for_url",
]
