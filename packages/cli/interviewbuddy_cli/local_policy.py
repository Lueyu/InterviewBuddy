"""Local `device.yaml` policy evaluator across all 9 DeviceTask kinds, repo aliases, excerpts & approvals."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from interviewbuddy_cli.local_policy_edge import (
    _WIN_ABS_PATH_RE,  # noqa: F401
    EdgeAccessDecision,
    _looks_like_filesystem_path,  # noqa: F401
    _match_repo_candidates,  # noqa: F401
    _resolve_candidate_target,  # noqa: F401
    add_policy_root,
    evaluate_edge_path_access,
    get_policy_mode,
    get_policy_status,
    remove_policy_root,
    set_policy_mode,
    set_repository_import_grant,
    source_disclosure_allowed,
)
from interviewbuddy_cli.local_policy_repos import (
    _ALIAS_RE,
    _CLONE_SLUG_HASH_RE,  # noqa: F401
    _SCP_GIT_URL_RE,  # noqa: F401
    _SHELL_META_RE,
    _WEB_REPO_SUBPATHS,  # noqa: F401
    BUILTIN_CODE_HOSTS,
    DEFAULT_APPROVAL_MODES,
    MANAGED_REPOS_DIR_NAME,
    NINE_TASK_KINDS,
    _extract_host,
    _is_private_or_local_host,
    _normalize_git_repo_identity,
    _parse_origin_from_git_config,  # noqa: F401
    _read_git_origin_url,
    _safe_clone_slug,  # noqa: F401
    _strip_url_credentials,  # noqa: F401
    list_managed_repos,
    match_local_repo_for_url,
)
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    VALID_POLICY_MODES,
    PolicyMode,
    PrivacyBlocklistError,
    check_privacy_blocklist,
    scrub_outbound_payload,
)
from interviewbuddy_cli.state_db import (
    DeviceStateDB,
    load_device_policy,
    save_device_policy,
)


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


def mailbox_disclosure_allowed(
    task: Mapping[str, Any],
    policy: Mapping[str, Any],
    *,
    ib_home: Path,
    server_url: str,
    decision: LocalPolicyDecision | None = None,
) -> bool:
    """Independent of cached task approvals: every host-data task needs a current local grant."""
    kind = str(task.get("kind") or "")
    params = task.get("params") or {}
    if kind == "sandbox.verify_code":
        allowed = {
            "purpose",
            "language",
            "code",
            "test_cases",
            "read_only_files",
            "files",
            "timeout_seconds",
            "stdin",
            "exam_id",
            "order_no",
        }
        return not (set(params) - allowed) and isinstance(params.get("code"), str) and bool(params["code"].strip())
    if kind == "source.import_url":
        return any(
            isinstance(g, Mapping)
            and g.get("url") == params.get("url")
            and g.get("transfer_scope") == "source"
            and g.get("purpose") == "source_analysis"
            and g.get("server_url") == server_url
            for g in policy.get("repository_import_grants") or []
        )
    current = decision or evaluate_task_policy(task, policy=policy, ib_home=ib_home)
    root = current.resolved_repo_path or current.resolved_library_path
    if kind == "profile.pull":
        root = ib_home / "profile"
    return bool(current.allowed and root is not None and source_disclosure_allowed(policy, root, server_url=server_url, ib_home=ib_home))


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
    "load_device_policy",
    "mailbox_disclosure_allowed",
    "match_local_repo_for_url",
    "remove_policy_root",
    "save_device_policy",
    "scrub_outbound_payload",
    "set_policy_mode",
    "set_repository_import_grant",
    "source_disclosure_allowed",
]
