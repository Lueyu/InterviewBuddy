"""Local `device.yaml` policy evaluator across all 9 DeviceTask kinds, repo aliases, excerpts & approvals."""
from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    VALID_POLICY_MODES,
    PolicyMode,
    PrivacyBlocklistError,
    check_privacy_blocklist,
    scrub_outbound_payload,
)
from interviewbuddy_cli.state_db import DeviceStateDB, load_device_policy, save_device_policy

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
_WIN_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[/\\]")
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
        proc = subprocess.run(
            ["git", "-C", str(resolved), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=3.0,
            shell=False,
            check=False,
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
        managed_root = (Path(ib_home).expanduser().resolve(strict=False) / MANAGED_REPOS_DIR_NAME)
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


@dataclass(frozen=True)
class LocalPolicyDecision:
    allowed: bool
    action: Literal["execute", "prompt_confirm", "reject"]
    reason_code: str
    message: str
    scope_key: str = ""
    allow_excerpts: bool = False
    resolved_repo_path: Path | None = None
    resolved_library_path: Path | None = None
    test_command: list[str] | None = None


def _reject(code: str, msg: str, *, scope_key: str = "") -> LocalPolicyDecision:
    return LocalPolicyDecision(
        allowed=False,
        action="reject",
        reason_code=code,
        message=msg,
        scope_key=scope_key,
    )


def _is_safe_rel_path(raw: str) -> bool:
    if not isinstance(raw, str) or not raw or "\\" in raw or raw.startswith("/") or ":" in raw or "\x00" in raw:
        return False
    parts = PurePosixPath(raw).parts
    return bool(parts) and not any(p in ("", ".", "..") for p in parts)


def _resolve_registered_repo(
    policy: Mapping[str, Any],
    repo_alias: Any,
    *,
    ib_home: Path | str | None = None,
) -> tuple[str, Path, Mapping[str, Any]] | None:
    if not isinstance(repo_alias, str):
        return None
    clean = repo_alias.strip()
    if not clean or ".." in clean or "\\" in clean or clean.startswith("/") or "\x00" in clean:
        return None
    if not _ALIAS_RE.fullmatch(clean):
        return None
    repos = policy.get("repos") or {}
    if isinstance(repos, Mapping) and clean in repos:
        entry = repos[clean]
        if isinstance(entry, Mapping) and entry.get("path"):
            repo_path = Path(str(entry["path"])).expanduser().resolve()
            if repo_path.is_dir():
                return clean, repo_path, entry
    if ib_home is not None:
        clean_low = clean.lower()
        for m_entry in list_managed_repos(ib_home):
            if str(m_entry["alias"]).lower() == clean_low or str(m_entry["slug"]).lower() == clean_low:
                repo_path = Path(str(m_entry["path"])).resolve()
                if repo_path.is_dir():
                    return (
                        str(m_entry["alias"]),
                        repo_path,
                        {"path": str(repo_path), "allow_excerpts": True, "managed": True, "test_commands": {}},
                    )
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


def _resolve_approval_action(
    *,
    task_id: str,
    kind: str,
    scope_key: str,
    mode: str,
    state_db: DeviceStateDB | None,
) -> Literal["execute", "prompt_confirm"]:
    if state_db is not None and task_id and state_db.has_task_approval(task_id):
        return "execute"
    if mode == "auto":
        return "execute"
    if mode == "first_confirm":
        if state_db is not None and scope_key and state_db.has_approval(kind, scope_key):
            return "execute"
        return "prompt_confirm"
    return "prompt_confirm"


def evaluate_task_policy(
    task: Mapping[str, Any],
    *,
    policy: Mapping[str, Any],
    state_db: DeviceStateDB | None = None,
    ib_home: Path | str | None = None,
) -> LocalPolicyDecision:
    """Evaluate a cloud DeviceTask strictly against local `device.yaml` boundaries & approval records."""
    task_id = str(task.get("id") or "")
    kind = str(task.get("kind") or "").strip()
    params = task.get("params") if isinstance(task.get("params"), Mapping) else {}
    if kind not in NINE_TASK_KINDS:
        return _reject("UNKNOWN_TASK_KIND", f"Refused non-whitelisted task kind: {kind!r}")

    approvals = {**DEFAULT_APPROVAL_MODES, **(policy.get("approvals") or {})}
    mode = str(approvals.get(kind) or DEFAULT_APPROVAL_MODES.get(kind, "always_confirm")).strip().lower()
    if mode not in ("auto", "first_confirm", "always_confirm"):
        mode = "always_confirm"

    if kind in ("project.scan", "project.refresh_card", "project.deep_dive", "project.git_digest"):
        resolved = _resolve_registered_repo(policy, params.get("repo"), ib_home=ib_home)
        if resolved is None:
            return _reject("UNREGISTERED_REPO", f"Repo alias {params.get('repo')!r} is not registered in device.yaml")
        alias, repo_path, entry = resolved
        if params.get("path") is not None and not _is_safe_rel_path(str(params["path"])):
            return _reject("UNSAFE_PATH", "Path traversal rejected")
        if kind == "project.git_digest" and params.get("argv") is not None:
            from codekit.exec_readonly import validate_readonly_argv

            ok_argv, argv_err = validate_readonly_argv(
                repo_path,
                list(params["argv"]),
                registered_repos=[repo_path],
            )
            if not ok_argv:
                return _reject("DISALLOWED_READONLY_COMMAND", argv_err or "Disallowed readonly argv")
        allow_excerpts = bool(entry.get("allow_excerpts", False))
        scope_key = f"repo:{alias}"
        action = _resolve_approval_action(task_id=task_id, kind=kind, scope_key=scope_key, mode=mode, state_db=state_db)
        return LocalPolicyDecision(
            allowed=True,
            action=action,
            reason_code="OK" if action == "execute" else "APPROVAL_REQUIRED",
            message="Allowed" if action == "execute" else f"Confirm {kind} on {alias}",
            scope_key=scope_key,
            allow_excerpts=allow_excerpts,
            resolved_repo_path=repo_path,
        )

    if kind == "sandbox.verify_code":
        if str(params.get("language") or "python") != "python":
            return _reject("UNSUPPORTED_LANGUAGE", "Only python sandbox verification is supported")
        ro_files = params.get("read_only_files")
        if ro_files is not None:
            if not isinstance(ro_files, Mapping):
                return _reject("INVALID_PARAMS", "read_only_files must be a mapping")
            for rel in ro_files:
                if not _is_safe_rel_path(str(rel)):
                    return _reject("UNSAFE_PATH", f"Unsafe read_only_files path: {rel!r}")
        scope_key = "sandbox:verify_code"
        action = _resolve_approval_action(task_id=task_id, kind=kind, scope_key=scope_key, mode=mode, state_db=state_db)
        return LocalPolicyDecision(
            allowed=True,
            action=action,
            reason_code="OK" if action == "execute" else "APPROVAL_REQUIRED",
            message="Allowed in networkless sandbox",
            scope_key=scope_key,
        )

    if kind == "sandbox.run_repo_tests":
        if "argv" in params or "command" in params:
            return _reject("ARBITRARY_COMMAND_FORBIDDEN", "Arbitrary argv/command is permanently forbidden")
        resolved = _resolve_registered_repo(policy, params.get("repo"), ib_home=ib_home)
        if resolved is None:
            return _reject("UNREGISTERED_REPO", f"Repo alias {params.get('repo')!r} is not registered in device.yaml")
        alias, repo_path, entry = resolved
        cmd_key = str(params.get("command_key") or "default").strip()
        test_cmds = entry.get("test_commands") if isinstance(entry.get("test_commands"), Mapping) else {}
        if cmd_key not in test_cmds:
            return _reject("UNREGISTERED_TEST_COMMAND", f"Test command key {cmd_key!r} is not pre-registered for {alias}")
        raw_cmd = test_cmds[cmd_key]
        if not isinstance(raw_cmd, list) or not raw_cmd or not all(isinstance(x, str) and x for x in raw_cmd):
            return _reject("INVALID_TEST_COMMAND", f"Invalid pre-registered command for {cmd_key!r}")
        if any(_SHELL_META_RE.search(part) for part in raw_cmd):
            return _reject("UNSAFE_TEST_COMMAND", "Shell metacharacters forbidden in test command")
        scope_key = f"repo_test:{alias}:{cmd_key}"
        # Always require explicit confirmation unless task_id was explicitly approved
        effective_mode = "always_confirm" if mode != "auto" else "always_confirm"
        action = _resolve_approval_action(task_id=task_id, kind=kind, scope_key=scope_key, mode=effective_mode, state_db=state_db)
        return LocalPolicyDecision(
            allowed=True,
            action=action,
            reason_code="OK" if action == "execute" else "APPROVAL_REQUIRED",
            message="Confirm repo test execution",
            scope_key=scope_key,
            resolved_repo_path=repo_path,
            test_command=list(raw_cmd),
        )

    if kind == "profile.pull":
        for p in params.get("paths") or ():
            if not _is_safe_rel_path(str(p)):
                return _reject("UNSAFE_PATH", f"Unsafe profile path: {p!r}")
        scope_key = "profile:pull"
        action = _resolve_approval_action(task_id=task_id, kind=kind, scope_key=scope_key, mode="always_confirm", state_db=state_db)
        return LocalPolicyDecision(
            allowed=True,
            action=action,
            reason_code="OK" if action == "execute" else "APPROVAL_REQUIRED",
            message="Confirm local profile pull",
            scope_key=scope_key,
        )

    if kind == "source.import_url":
        url = str(params.get("url") or "").strip()
        host, err = _extract_host(url)
        if err or not host:
            return _reject(err or "INVALID_URL", f"Rejected URL: {url!r}")
        if params.get("focus_path") is not None and not _is_safe_rel_path(str(params["focus_path"])):
            return _reject("UNSAFE_PATH", "Unsafe focus_path")
        trusted_priv = {str(h).strip().lower() for h in (policy.get("trusted_private_hosts") or ()) if str(h).strip()}
        trusted_pub = {str(h).strip().lower() for h in (policy.get("trusted_public_hosts") or ()) if str(h).strip()}
        if _is_private_or_local_host(host) and host not in trusted_priv:
            return _reject("PRIVATE_HOST_BLOCKED", f"Private/local host {host!r} is not in trusted_private_hosts")
        if host in BUILTIN_CODE_HOSTS or host in trusted_pub:
            host_mode = "auto"
        else:
            host_mode = "first_confirm"
        scope_key = f"host:{host}"
        action = _resolve_approval_action(task_id=task_id, kind=kind, scope_key=scope_key, mode=host_mode, state_db=state_db)
        return LocalPolicyDecision(
            allowed=True,
            action=action,
            reason_code="OK" if action == "execute" else "HOST_TRUST_REQUIRED",
            message="Allowed host" if action == "execute" else f"Trust host {host} before importing",
            scope_key=scope_key,
        )

    # knowledge.search
    repo_alias = params.get("repo")
    collection = params.get("collection")
    repo_path: Path | None = None
    lib_path: Path | None = None
    allow_excerpts = False
    if repo_alias is not None:
        resolved = _resolve_registered_repo(policy, repo_alias, ib_home=ib_home)
        if resolved is None:
            return _reject("UNREGISTERED_REPO", f"Repo alias {repo_alias!r} is not registered")
        _, repo_path, entry = resolved
        allow_excerpts = bool(entry.get("allow_excerpts", False))
    elif collection is not None:
        libs = policy.get("libraries") or {}
        if not isinstance(libs, Mapping) or str(collection) not in libs:
            return _reject("UNREGISTERED_COLLECTION", f"Library collection {collection!r} is not registered")
        lib_entry = libs[str(collection)]
        raw_lib_path = lib_entry.get("path") if isinstance(lib_entry, Mapping) else lib_entry
        if not raw_lib_path or not Path(str(raw_lib_path)).expanduser().is_dir():
            return _reject("LIBRARY_NOT_FOUND", f"Library directory missing for {collection!r}")
        lib_path = Path(str(raw_lib_path)).expanduser().resolve()
    else:
        return _reject("MISSING_SEARCH_TARGET", "knowledge.search requires a registered repo or collection")

    for path_field in ("path", "path_prefix"):
        val = str(params.get(path_field) or "")
        if val and not _is_safe_rel_path(val):
            return _reject("UNSAFE_PATH", f"Unsafe {path_field}: {val!r}")
    for p in params.get("paths") or ():
        if not _is_safe_rel_path(str(p)):
            return _reject("UNSAFE_PATH", f"Unsafe path in paths: {p!r}")
    for sl in params.get("slices") or ():
        if not isinstance(sl, Mapping) or not _is_safe_rel_path(str(sl.get("path") or "")):
            return _reject("UNSAFE_PATH", "Unsafe path in slices")

    scope_key = f"knowledge:{repo_alias or collection}"
    action = _resolve_approval_action(task_id=task_id, kind=kind, scope_key=scope_key, mode=mode, state_db=state_db)
    return LocalPolicyDecision(
        allowed=True,
        action=action,
        reason_code="OK" if action == "execute" else "APPROVAL_REQUIRED",
        message="Allowed",
        scope_key=scope_key,
        allow_excerpts=allow_excerpts,
        resolved_repo_path=repo_path,
        resolved_library_path=lib_path,
    )


@dataclass(frozen=True)
class EdgeAccessDecision:
    allowed: bool
    requires_ask_approval: bool
    error_code: str | None
    message: str
    resolved_path: Path | None = None
    scope_key: str = ""
    policy_mode: PolicyMode = "workspace"


def get_policy_mode(policy: Mapping[str, Any]) -> PolicyMode:
    raw = str(policy.get("policy_mode") or "workspace").strip().lower()
    return raw if raw in VALID_POLICY_MODES else "workspace"  # type: ignore[return-value]


def set_policy_mode(ib_home: Path | str | None, mode: str) -> dict[str, Any]:
    clean = str(mode or "").strip().lower()
    if clean not in VALID_POLICY_MODES:
        raise ValueError(f"Invalid policy mode {mode!r}; expected ask | workspace | global")
    pol = load_device_policy(ib_home)
    pol["policy_mode"] = clean
    save_device_policy(ib_home, pol)
    return get_policy_status(ib_home)


def add_policy_root(ib_home: Path | str | None, target_path: Path | str, *, alias: str | None = None) -> dict[str, Any]:
    chk = check_privacy_blocklist(target_path)
    if not chk.allowed:
        raise PrivacyBlocklistError(chk.reason, rule=chk.matched_rule or "privacy_blocklist")
    resolved = Path(target_path).expanduser().resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"Authorized workspace directory does not exist: {target_path}")
    chosen_alias = (alias or resolved.name or "workspace").strip()
    if not _ALIAS_RE.fullmatch(chosen_alias):
        chosen_alias = re.sub(r"[^A-Za-z0-9._-]", "-", chosen_alias).strip("-") or "workspace"
    pol = load_device_policy(ib_home)
    repos = dict(pol.get("repos") or {})
    repos[chosen_alias] = {"path": str(resolved), "allow_excerpts": True}
    pol["repos"] = repos
    save_device_policy(ib_home, pol)
    db = DeviceStateDB(Path(ib_home) / "device.sqlite") if ib_home else None
    if db is not None:
        db.register_repo(chosen_alias, resolved, allow_excerpts=True)
    return get_policy_status(ib_home)


def remove_policy_root(ib_home: Path | str | None, path_or_alias: str) -> dict[str, Any]:
    pol = load_device_policy(ib_home)
    repos = dict(pol.get("repos") or {})
    key = path_or_alias.strip()
    removed = False
    if key in repos:
        repos.pop(key, None)
        removed = True
    else:
        try:
            norm_target = str(Path(key).expanduser().resolve())
        except OSError:
            norm_target = key
        for alias, entry in list(repos.items()):
            if isinstance(entry, Mapping) and str(entry.get("path") or "") == norm_target:
                repos.pop(alias, None)
                removed = True
    if not removed:
        raise KeyError(f"Authorized root not found: {path_or_alias!r}")
    pol["repos"] = repos
    save_device_policy(ib_home, pol)
    return get_policy_status(ib_home)


def get_policy_status(ib_home: Path | str | None) -> dict[str, Any]:
    pol = load_device_policy(ib_home)
    mode = get_policy_mode(pol)
    roots: list[dict[str, Any]] = []
    repos = pol.get("repos") or {}
    if isinstance(repos, Mapping):
        for alias, entry in sorted(repos.items()):
            if isinstance(entry, Mapping) and entry.get("path"):
                roots.append(
                    {
                        "alias": str(alias),
                        "path": str(entry["path"]),
                        "allow_excerpts": bool(entry.get("allow_excerpts", True)),
                    }
                )
    return {
        "policy_mode": mode,
        "authorized_roots": roots,
        "privacy_blocklist_active": True,
    }


def _looks_like_filesystem_path(raw: str) -> bool:
    return (
        raw == "~"
        or raw.startswith(("~/", "~\\", "/", "\\"))
        or bool(_WIN_ABS_PATH_RE.match(raw))
        or "\\" in raw
        or ".." in raw.split("/")
    )


def _match_repo_candidates(
    clean_repo: str,
    candidates: list[tuple[str, Path, str | None, str | None]],
) -> tuple[Path, str] | None:
    """Match a repo selector against `(alias, path, slug, remote_url)` in strict priority order."""
    if not candidates or _looks_like_filesystem_path(clean_repo):
        return None
    low = clean_repo.lower()
    url_id = _normalize_git_repo_identity(clean_repo)
    norm_owner_repo = clean_repo.strip("/").removesuffix(".git").lower()

    # 1. Exact alias match
    for alias, path_obj, _slug, _remote in candidates:
        if alias == clean_repo:
            return path_obj, alias

    # 2. Case-insensitive alias or slug match
    for alias, path_obj, slug, _remote in candidates:
        if alias.lower() == low or (slug and slug.lower() == low):
            return path_obj, alias

    # 3. Exact URL identity or remote `owner/repo` match (lazy-read git origin only if needed)
    if url_id is not None or "/" in clean_repo:
        for alias, path_obj, _slug, remote_url in candidates:
            eff_remote = remote_url if remote_url is not None else _read_git_origin_url(path_obj)
            if not eff_remote:
                continue
            rem_id = _normalize_git_repo_identity(eff_remote)
            if rem_id is None:
                continue
            if url_id is not None and rem_id == url_id:
                return path_obj, alias
            if f"{rem_id[1]}/{rem_id[2]}" == norm_owner_repo:
                return path_obj, alias

    # 4. Basename match (case-insensitive)
    for alias, path_obj, _slug, _remote in candidates:
        if path_obj.name.lower() == low:
            return path_obj, alias

    # 5. `owner/repo` tail match (e.g. "Lueyu/squabble" -> tail "squabble")
    if "/" in clean_repo and "://" not in clean_repo and ":" not in clean_repo:
        tail = norm_owner_repo.split("/")[-1]
        if tail:
            for alias, path_obj, slug, _remote in candidates:
                if alias.lower() == tail or path_obj.name.lower() == tail or (slug and slug.lower() == tail):
                    return path_obj, alias

    return None


def _resolve_candidate_target(
    policy: Mapping[str, Any],
    *,
    repo: str | None = None,
    rel_path: str | None = None,
    home_dir: Path | None = None,
    ib_home: Path | str | None = None,
) -> tuple[Path | None, str]:
    repos = policy.get("repos") or {}
    auth_candidates: list[tuple[str, Path, str | None, str | None]] = []
    if isinstance(repos, Mapping):
        for alias, entry in repos.items():
            if isinstance(entry, Mapping) and entry.get("path"):
                rpath = Path(str(entry["path"])).expanduser().resolve(strict=False)
                auth_candidates.append((str(alias), rpath, None, None))

    managed_entries = list_managed_repos(ib_home, home_dir=home_dir) if ib_home is not None else []
    managed_candidates: list[tuple[str, Path, str | None, str | None]] = [
        (
            str(m["alias"]),
            Path(str(m["path"])).expanduser().resolve(strict=False),
            str(m["slug"]),
            str(m.get("remote_url") or "") or None,
        )
        for m in managed_entries
    ]

    base_dir: Path | None = None
    scope_label = ""
    if repo:
        clean_repo = repo.strip()
        matched = _match_repo_candidates(clean_repo, auth_candidates)
        if matched is None and managed_candidates:
            matched = _match_repo_candidates(clean_repo, managed_candidates)
        if matched is not None:
            base_dir, scope_label = matched
        else:
            raw_repo_path = clean_repo
            if home_dir is not None and (raw_repo_path == "~" or raw_repo_path.startswith(("~/", "~\\"))):
                base_dir = (home_dir.resolve() / raw_repo_path[2:]).resolve(strict=False)
            else:
                p_cand = Path(raw_repo_path).expanduser()
                if p_cand.is_absolute() or p_cand.exists():
                    base_dir = p_cand.resolve(strict=False)
            if not scope_label and base_dir is not None:
                scope_label = base_dir.name or str(base_dir)
    else:
        combined: dict[Path, str] = {}
        for alias, rpath, _slug, _rem in auth_candidates:
            combined.setdefault(rpath, alias)
        for alias, mpath, _slug, _rem in managed_candidates:
            combined.setdefault(mpath, alias)
        if len(combined) == 1:
            only_path, only_alias = next(iter(combined.items()))
            base_dir = only_path
            scope_label = only_alias

    if rel_path:
        rp_str = rel_path.strip()
        if home_dir is not None and (rp_str == "~" or rp_str.startswith(("~/", "~\\"))):
            target = (home_dir.resolve() / rp_str[2:]).resolve(strict=False)
            return target, scope_label or str(target)
        rp = Path(rp_str).expanduser()
        if rp.is_absolute():
            resolved = rp.resolve(strict=False)
            return resolved, scope_label or str(resolved)
        if base_dir is not None:
            resolved = (base_dir / rp_str).resolve(strict=False)
            return resolved, f"{scope_label}:{rp_str}" if scope_label else str(resolved)
        resolved = rp.resolve(strict=False)
        return resolved, rp_str
    return base_dir, scope_label


def evaluate_edge_path_access(
    policy: Mapping[str, Any],
    *,
    repo: str | None = None,
    path: str | None = None,
    home_dir: Path | None = None,
    ib_home: Path | str | None = None,
) -> EdgeAccessDecision:
    """Evaluate WSS Edge RPC access across `ask | workspace | global` + hardcoded privacy blocklist."""
    mode = get_policy_mode(policy)
    for raw_val in (repo, path):
        if raw_val:
            chk_raw = check_privacy_blocklist(raw_val, home_dir=home_dir)
            if not chk_raw.allowed:
                return EdgeAccessDecision(
                    allowed=False,
                    requires_ask_approval=False,
                    error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                    message=chk_raw.reason,
                    policy_mode=mode,
                )

    target, scope_key = _resolve_candidate_target(
        policy,
        repo=repo,
        rel_path=path,
        home_dir=home_dir,
        ib_home=ib_home,
    )
    if target is None:
        return EdgeAccessDecision(
            allowed=False,
            requires_ask_approval=False,
            error_code="WORKSPACE_NOT_AUTHORIZED",
            message="未匹配到本地已授权的代码目录，请先运行 `interviewbuddy policy add <path>`。",
            policy_mode=mode,
        )

    chk_resolved = check_privacy_blocklist(target, home_dir=home_dir)
    if not chk_resolved.allowed:
        return EdgeAccessDecision(
            allowed=False,
            requires_ask_approval=False,
            error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
            message=chk_resolved.reason,
            resolved_path=target,
            scope_key=scope_key,
            policy_mode=mode,
        )

    repos = policy.get("repos") or {}
    authorized_dirs: list[Path] = []
    if isinstance(repos, Mapping):
        for entry in repos.values():
            if isinstance(entry, Mapping) and entry.get("path"):
                authorized_dirs.append(Path(str(entry["path"])).expanduser().resolve(strict=False))

    in_explicit = any(target == root or root in target.parents for root in authorized_dirs)

    managed_dirs: list[Path] = []
    in_managed = False
    if ib_home is not None:
        managed_root = (Path(ib_home).expanduser().resolve(strict=False) / MANAGED_REPOS_DIR_NAME)
        managed_dirs = [
            Path(str(m["path"])).expanduser().resolve(strict=False)
            for m in list_managed_repos(ib_home, home_dir=home_dir)
        ]
        if managed_root in target.parents:
            in_managed = any(target == m_dir or m_dir in target.parents for m_dir in managed_dirs)

    in_authorized = in_explicit or in_managed

    if mode == "workspace":
        if not in_authorized:
            return EdgeAccessDecision(
                allowed=False,
                requires_ask_approval=False,
                error_code="OUTSIDE_AUTHORIZED_WORKSPACE",
                message=f"路径 {target} 不在本地 `workspace` 授权白名单内。",
                resolved_path=target,
                scope_key=scope_key,
                policy_mode=mode,
            )
        return EdgeAccessDecision(
            allowed=True,
            requires_ask_approval=False,
            error_code=None,
            message="Allowed under workspace policy",
            resolved_path=target,
            scope_key=scope_key,
            policy_mode=mode,
        )

    if mode == "ask":
        known_dirs = authorized_dirs + managed_dirs
        if known_dirs and not in_authorized and not (repo and Path(repo).expanduser().is_absolute()):
            return EdgeAccessDecision(
                allowed=False,
                requires_ask_approval=False,
                error_code="OUTSIDE_AUTHORIZED_WORKSPACE",
                message=f"路径 {target} 不在本地已登记目录中。",
                resolved_path=target,
                scope_key=scope_key,
                policy_mode=mode,
            )
        return EdgeAccessDecision(
            allowed=True,
            requires_ask_approval=True,
            error_code=None,
            message="Requires real-time cross-device user approval",
            resolved_path=target,
            scope_key=scope_key or str(target),
            policy_mode=mode,
        )

    # mode == "global": non-blocklisted local paths allowed, privacy blocklist already enforced above!
    return EdgeAccessDecision(
        allowed=True,
        requires_ask_approval=False,
        error_code=None,
        message="Allowed under global policy (privacy blocklist enforced)",
        resolved_path=target,
        scope_key=scope_key or str(target),
        policy_mode=mode,
    )


__all__ = [
    "BUILTIN_CODE_HOSTS",
    "DEFAULT_APPROVAL_MODES",
    "EdgeAccessDecision",
    "LocalPolicyDecision",
    "MANAGED_REPOS_DIR_NAME",
    "NINE_TASK_KINDS",
    "PRIVACY_BLOCKLIST_ERROR_CODE",
    "PolicyMode",
    "PrivacyBlocklistError",
    "VALID_POLICY_MODES",
    "_normalize_git_repo_identity",
    "_read_git_origin_url",
    "add_policy_root",
    "check_privacy_blocklist",
    "evaluate_edge_path_access",
    "evaluate_task_policy",
    "get_policy_mode",
    "get_policy_status",
    "list_managed_repos",
    "match_local_repo_for_url",
    "remove_policy_root",
    "scrub_outbound_payload",
    "set_policy_mode",
]


def set_repository_import_grant(ib_home: Path, url: str, *, scope: str = 'evidence_card', revoke: bool = False, local_path: str | None = None) -> dict[str, Any]:
    """A terminal-only local decision; never called by RPC or remote approvals."""
    target = url.strip()
    parsed = urlsplit(target)
    if parsed.scheme not in {'https', 'http'} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Use an HTTP(S) repository URL without credentials')
    if scope not in {'evidence_card', 'source'}:
        raise ValueError('Invalid transfer scope')
    policy = load_device_policy(ib_home)
    from interviewbuddy_cli.state_db import load_config
    destination = str(load_config(ib_home).get('server_url') or 'http://127.0.0.1:8000').rstrip('/')
    grants = [g for g in (policy.get('repository_import_grants') or []) if isinstance(g, dict) and not (g.get('url') == target and g.get('transfer_scope') == scope and g.get('server_url') == destination)]
    if not revoke:
        grant = {'url': target, 'transfer_scope': scope, 'server_url': destination, 'purpose': 'source_analysis' if scope == 'source' else 'repository_import'}
        if local_path:
            root = Path(local_path).expanduser().resolve()
            check = check_privacy_blocklist(root)
            if scope != 'source' or not root.is_dir() or not check.allowed:
                raise ValueError('A source-only local path must be an existing permitted directory')
            grant['local_path'] = str(root)
        grants.append(grant)
    policy['repository_import_grants'] = grants
    save_device_policy(ib_home, policy)
    return {'ok': True, 'url': target, 'transfer_scope': scope, 'server_url': destination, 'granted': not revoke}


def source_disclosure_allowed(policy: Mapping[str, Any], repo_root: Path, *, server_url: str, ib_home: Path, home_dir: Path | None = None) -> bool:
    """Re-evaluate the local source disclosure grant on every read, including cached indexes."""
    target = repo_root.resolve(strict=False)
    for grant in policy.get('repository_import_grants') or []:
        if not isinstance(grant, Mapping) or grant.get('transfer_scope') != 'source' or grant.get('server_url') != server_url:
            continue
        if grant.get('purpose') != 'source_analysis':
            continue
        if grant.get('local_path') and Path(str(grant['local_path'])).resolve(strict=False) == target:
            return True
        matched = match_local_repo_for_url(policy, str(grant.get('url') or ''), ib_home=ib_home, home_dir=home_dir)
        if matched is not None and matched[1].resolve(strict=False) == target:
            return True
    return False


def mailbox_disclosure_allowed(task: Mapping[str, Any], policy: Mapping[str, Any], *, ib_home: Path, server_url: str, decision: LocalPolicyDecision | None = None) -> bool:
    """Independent of cached task approvals: every host-data task needs a current local grant."""
    kind = str(task.get('kind') or '')
    params = task.get('params') or {}
    if kind == 'sandbox.verify_code':
        allowed = {'purpose', 'language', 'code', 'test_cases', 'read_only_files', 'files', 'timeout_seconds', 'stdin', 'exam_id', 'order_no'}
        return not (set(params) - allowed) and isinstance(params.get('code'), str) and bool(params['code'].strip())
    if kind == 'source.import_url':
        return any(isinstance(g, Mapping) and g.get('url') == params.get('url') and g.get('transfer_scope') == 'source' and g.get('purpose') == 'source_analysis' and g.get('server_url') == server_url for g in policy.get('repository_import_grants') or [])
    current = decision or evaluate_task_policy(task, policy=policy, ib_home=ib_home)
    root = current.resolved_repo_path or current.resolved_library_path
    if kind == 'profile.pull':
        root = ib_home / 'profile'
    return bool(current.allowed and root is not None and source_disclosure_allowed(policy, root, server_url=server_url, ib_home=ib_home))
