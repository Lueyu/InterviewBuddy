"""Edge WSS path access policy, workspace root management, and source disclosure grants."""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from interviewbuddy_cli.local_policy_repos import (
    _ALIAS_RE,
    MANAGED_REPOS_DIR_NAME,
    _normalize_git_repo_identity,
    _read_git_origin_url,
    list_managed_repos,
    match_local_repo_for_url,
)
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    VALID_POLICY_MODES,
    PolicyMode,
    PrivacyBlocklistError,
    check_privacy_blocklist,
)
from interviewbuddy_cli.state_db import (
    DeviceStateDB,
    load_device_policy,
    save_device_policy,
)

_WIN_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[/\\]")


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
        managed_root = Path(ib_home).expanduser().resolve(strict=False) / MANAGED_REPOS_DIR_NAME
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


def set_repository_import_grant(
    ib_home: Path,
    url: str,
    *,
    scope: str = "evidence_card",
    revoke: bool = False,
    local_path: str | None = None,
) -> dict[str, Any]:
    """A terminal-only local decision; never called by RPC or remote approvals."""
    target = url.strip()
    parsed = urlsplit(target)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Use an HTTP(S) repository URL without credentials")
    if scope not in {"evidence_card", "source"}:
        raise ValueError("Invalid transfer scope")
    policy = load_device_policy(ib_home)
    from interviewbuddy_cli.state_db import load_config

    destination = str(load_config(ib_home).get("server_url") or "http://127.0.0.1:8000").rstrip("/")
    removed_local_paths: list[Path] = []
    grants: list[dict[str, Any]] = []
    for g in policy.get("repository_import_grants") or []:
        if not isinstance(g, dict):
            continue
        if g.get("url") == target and g.get("transfer_scope") == scope and g.get("server_url") == destination:
            raw_lp = g.get("local_path")
            if isinstance(raw_lp, str) and raw_lp.strip():
                removed_local_paths.append(Path(raw_lp).expanduser().resolve(strict=False))
            continue
        grants.append(g)
    revoked_paths = [
        str(p)
        for p in (policy.get("revoked_source_paths") or [])
        if isinstance(p, str) and p.strip()
    ]
    resolved_local: Path | None = None
    if local_path:
        resolved_local = Path(local_path).expanduser().resolve(strict=False)
    else:
        matched_for_revoke = match_local_repo_for_url(policy, target, ib_home=ib_home)
        if matched_for_revoke is not None:
            resolved_local = matched_for_revoke[1].resolve(strict=False)

    if not revoke:
        grant = {
            "url": target,
            "transfer_scope": scope,
            "server_url": destination,
            "purpose": "source_analysis" if scope == "source" else "repository_import",
        }
        if local_path:
            root = Path(local_path).expanduser().resolve()
            check = check_privacy_blocklist(root)
            if scope != "source" or not root.is_dir() or not check.allowed:
                raise ValueError("A source-only local path must be an existing permitted directory")
            grant["local_path"] = str(root)
        grants.append(grant)
        if scope == "source" and resolved_local is not None:
            revoked_paths = [p for p in revoked_paths if Path(p).resolve(strict=False) != resolved_local]
    elif scope == "source":
        targets_to_revoke = [*removed_local_paths, *([resolved_local] if resolved_local is not None else [])]
        for rev_target in targets_to_revoke:
            if all(Path(p).resolve(strict=False) != rev_target for p in revoked_paths):
                revoked_paths.append(str(rev_target))
    policy["repository_import_grants"] = grants
    if revoked_paths:
        policy["revoked_source_paths"] = revoked_paths
    else:
        policy.pop("revoked_source_paths", None)
    save_device_policy(ib_home, policy)
    return {"ok": True, "url": target, "transfer_scope": scope, "server_url": destination, "granted": not revoke}


def source_disclosure_allowed(
    policy: Mapping[str, Any],
    repo_root: Path,
    *,
    server_url: str,
    ib_home: Path,
    home_dir: Path | None = None,
) -> bool:
    """Paired local computer + authorized directory counts as read-only source consent (privacy blocklist always enforced)."""
    target = repo_root.resolve(strict=False)
    if not check_privacy_blocklist(target, home_dir=home_dir).allowed:
        return False
    for raw_rev in policy.get("revoked_source_paths") or []:
        if isinstance(raw_rev, str) and raw_rev.strip():
            if Path(raw_rev).resolve(strict=False) == target:
                return False
    if policy.get("allow_source_disclosure") is False or policy.get("require_explicit_source_grant") is True:
        for grant in policy.get("repository_import_grants") or []:
            if not isinstance(grant, Mapping) or grant.get("transfer_scope") != "source" or grant.get("server_url") != server_url:
                continue
            if grant.get("purpose") != "source_analysis":
                continue
            if grant.get("local_path") and Path(str(grant["local_path"])).resolve(strict=False) == target:
                return True
            matched = match_local_repo_for_url(policy, str(grant.get("url") or ""), ib_home=ib_home, home_dir=home_dir)
            if matched is not None and matched[1].resolve(strict=False) == target:
                return True
        return False
    return True


__all__ = [
    "EdgeAccessDecision",
    "_WIN_ABS_PATH_RE",
    "_looks_like_filesystem_path",
    "_match_repo_candidates",
    "_resolve_candidate_target",
    "add_policy_root",
    "evaluate_edge_path_access",
    "get_policy_mode",
    "get_policy_status",
    "remove_policy_root",
    "set_policy_mode",
    "set_repository_import_grant",
    "source_disclosure_allowed",
]
