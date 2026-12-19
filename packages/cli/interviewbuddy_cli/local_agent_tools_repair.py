"""Tier 1 bounded repair tools and Tier 2 approval-gated local command execution."""
from __future__ import annotations

import asyncio
import re
import shutil
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx

from interviewbuddy_cli.byok_sync import sync_cloud_byok
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_agent_tools_diag import _run_subprocess_safe
from interviewbuddy_cli.local_agent_tools_types import LocalAgentContext
from interviewbuddy_cli.local_policy import (
    MANAGED_REPOS_DIR_NAME,
    add_policy_root,
    load_device_policy,
    save_device_policy,
)
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    check_privacy_blocklist,
    scan_arguments_for_blocked_paths,
    scrub_outbound_payload,
)
from interviewbuddy_cli.runtime_upgrade import perform_same_origin_self_upgrade
from interviewbuddy_cli.state_db import ensure_ib_layout, load_config

_DANGEROUS_BINARIES: frozenset[str] = frozenset(
    {"format", "diskpart", "bcdedit", "shutdown", "reboot", "halt", "poweroff", "mkfs", "dd", "fdisk", "reg", "cipher", "vssadmin"}
)
_CATASTROPHIC_RM_RE = re.compile(r"(?:^|\s)(?:/|\*|[A-Za-z]:[/\\]?|~)(?:\s|$)")
_TRUSTED_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{1,180}$")


# ── Tier 1: Bounded Idempotent Repair Tools ───────────────────────────────────


async def _tool_self_upgrade_cli(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    force = bool(params.get("force", False))
    respawn = bool(params.get("respawn", True))
    res = await asyncio.to_thread(
        perform_same_origin_self_upgrade,
        ctx.ib_home,
        server_url=ctx.server_url or None,
        force=force,
        http_client=ctx.http_client,
        pip_installer=ctx.pip_installer,
    )
    if res.get("ok") and res.get("needs_restart") and respawn:
        if ctx.respawn_callback is not None:
            res["respawn"] = await ctx.respawn_callback()
        else:
            from interviewbuddy_cli.daemon_ws import restart_daemon

            res["respawn"] = await asyncio.to_thread(restart_daemon, ctx.ib_home)
    return scrub_outbound_payload(res)


async def _tool_restart_daemon(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    del params
    if ctx.respawn_callback is not None:
        out = await ctx.respawn_callback()
        return scrub_outbound_payload({"ok": True, "action": "respawn_scheduled", **out})
    from interviewbuddy_cli.daemon_ws import restart_daemon

    state = await asyncio.to_thread(restart_daemon, ctx.ib_home)
    return scrub_outbound_payload({"ok": True, "action": "restarted", "daemon_state": state})


async def _tool_repair_local_state(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    action = str(params.get("action") or "").strip().lower()
    target = str(params.get("target") or "").strip()
    ib_home = ensure_ib_layout(ctx.ib_home)

    if action == "clean_index":
        idx_dir = (ib_home / "index").resolve()
        removed: list[str] = []
        if idx_dir.is_dir():
            for db_file in sorted(idx_dir.glob("*.sqlite*")):
                if target and target.lower() not in db_file.name.lower():
                    continue
                with suppress(OSError):
                    db_file.unlink()
                    removed.append(db_file.name)
        return {"ok": True, "action": "clean_index", "removed": removed}

    if action == "clean_git_lock":
        repos_dir = (ib_home / MANAGED_REPOS_DIR_NAME).resolve()
        removed_locks: list[str] = []
        if repos_dir.is_dir():
            for child in sorted(repos_dir.iterdir()):
                if not child.is_dir():
                    continue
                if target and target.lower() not in child.name.lower():
                    continue
                for lock_name in ("index.lock", "shallow.lock", "HEAD.lock"):
                    lock_p = child / ".git" / lock_name
                    if lock_p.is_file():
                        with suppress(OSError):
                            lock_p.unlink()
                            removed_locks.append(f"{child.name}/.git/{lock_name}")
        return {"ok": True, "action": "clean_git_lock", "removed_locks": removed_locks}

    if action == "reset_managed_repo":
        if not target or "/" in target or "\\" in target or ".." in target:
            return {"ok": False, "error_code": "INVALID_TARGET", "message": "Specify a managed repo folder name or alias."}
        repos_dir = (ib_home / MANAGED_REPOS_DIR_NAME).resolve()
        removed_dirs: list[str] = []
        if repos_dir.is_dir():
            for child in sorted(repos_dir.iterdir()):
                if not child.is_dir():
                    continue
                if child.name.lower() == target.lower() or child.name.lower().startswith(target.lower() + "-"):
                    resolved = child.resolve()
                    if repos_dir in resolved.parents:
                        shutil.rmtree(resolved)
                        removed_dirs.append(child.name)
        if not removed_dirs:
            return {"ok": False, "error_code": "MANAGED_REPO_NOT_FOUND", "message": f"No managed repo matched {target!r}."}
        if ctx.roots_sync_callback is not None:
            with suppress(Exception):
                await ctx.roots_sync_callback()
        return {"ok": True, "action": "reset_managed_repo", "removed_dirs": removed_dirs}

    if action == "sync_byok":
        cfg = load_config(ib_home)
        server_url = (ctx.server_url or str(cfg.get("server_url") or "")).strip().rstrip("/")
        kc = KeychainStore(fallback_path=ib_home / ".credentials")
        tok = (ctx.device_token or kc.get_secret("device_token") or "").strip()
        if not server_url or not tok:
            return {"ok": False, "error_code": "DEVICE_NOT_PAIRED", "message": "Device is not paired; cannot sync BYOK."}

        def _do_sync() -> dict[str, Any]:
            own = ctx.http_client is None
            from interviewbuddy_cli.runtime_upgrade import _bypass_proxy_for_url

            client = ctx.http_client or httpx.Client(
                base_url=server_url, timeout=15.0, trust_env=not _bypass_proxy_for_url(server_url)
            )
            try:
                return sync_cloud_byok(client, device_token=tok, keychain=kc)
            finally:
                if own:
                    client.close()

        res = await asyncio.to_thread(_do_sync)
        return scrub_outbound_payload({"ok": True, "action": "sync_byok", **res})

    return {"ok": False, "error_code": "UNKNOWN_REPAIR_ACTION", "message": f"Unsupported repair action: {action!r}"}


async def _tool_register_local_repo(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    ib_home = ensure_ib_layout(ctx.ib_home)
    raw_path = str(params.get("path") or "").strip()
    alias = str(params.get("alias") or "").strip() or None
    trust_host = str(params.get("trust_host") or "").strip().lower()

    if trust_host:
        if not _TRUSTED_HOST_RE.match(trust_host):
            return {"ok": False, "error_code": "INVALID_HOST", "message": f"Invalid host name: {trust_host!r}"}
        pol = load_device_policy(ib_home)
        hosts = list(pol.get("trusted_public_hosts") or ())
        if trust_host not in hosts:
            hosts.append(trust_host)
            pol["trusted_public_hosts"] = hosts
            save_device_policy(ib_home, pol)
        return {"ok": True, "action": "trust_host", "trusted_public_hosts": hosts}

    if not raw_path:
        return {"ok": False, "error_code": "INVALID_PARAMS", "message": "Provide `path` (or `trust_host`)."}
    chk = check_privacy_blocklist(raw_path, home_dir=ctx.home_dir)
    if not chk.allowed:
        return {"ok": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}
    target = Path(raw_path).expanduser().resolve(strict=False)
    chk2 = check_privacy_blocklist(target, home_dir=ctx.home_dir)
    if not chk2.allowed:
        return {"ok": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk2.reason}
    if not target.is_dir():
        return {"ok": False, "error_code": "DIR_NOT_FOUND", "message": f"Directory does not exist: {raw_path}"}
    added = add_policy_root(ib_home, str(target), alias=alias)
    if ctx.roots_sync_callback is not None:
        with suppress(Exception):
            await ctx.roots_sync_callback()
    return scrub_outbound_payload({"ok": True, "action": "register_local_repo", **added})


# ── Tier 2: Approval-Gated General Local Command Escape Hatch ─────────────────


def _validate_general_command_argv(argv: list[str], cwd: Path | None, *, home_dir: Path | None) -> tuple[bool, str, str]:
    if not argv or len(argv) > 24:
        return False, "INVALID_COMMAND_ARGV", "`argv` must contain 1..24 non-empty string arguments."
    cleaned: list[str] = []
    for tok in argv:
        if not isinstance(tok, str) or not tok.strip() or "\x00" in tok or "\n" in tok or "\r" in tok:
            return False, "INVALID_COMMAND_TOKEN", "Command arguments must be single-line non-empty strings without NUL."
        cleaned.append(tok)
    bin_name = Path(cleaned[0]).stem.lower()
    if bin_name in _DANGEROUS_BINARIES:
        return False, "COMMAND_BLOCKED_DESTRUCTIVE", f"Destructive system command is physically blocked: {bin_name!r}"
    joined = " ".join(cleaned)
    if bin_name in {"rm", "del", "erase", "rmdir", "remove-item"} and _CATASTROPHIC_RM_RE.search(joined):
        return False, "COMMAND_BLOCKED_DESTRUCTIVE", "Broad recursive root/home deletion command is physically blocked."
    arg_chk = scan_arguments_for_blocked_paths({"argv": cleaned, "cwd": str(cwd) if cwd else ""}, home_dir=home_dir)
    if not arg_chk.allowed:
        return False, PRIVACY_BLOCKLIST_ERROR_CODE, arg_chk.reason
    if cwd is not None:
        cwd_chk = check_privacy_blocklist(cwd, home_dir=home_dir)
        if not cwd_chk.allowed:
            return False, PRIVACY_BLOCKLIST_ERROR_CODE, cwd_chk.reason
    return True, "", ""


async def _tool_run_local_command(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    raw_argv = params.get("argv")
    if not isinstance(raw_argv, list):
        return {"ok": False, "error_code": "INVALID_COMMAND_ARGV", "message": "`argv` must be a list of strings."}
    argv = [str(x) for x in raw_argv]
    raw_cwd = str(params.get("cwd") or "").strip()
    cwd_path = Path(raw_cwd).expanduser().resolve(strict=False) if raw_cwd else None
    if cwd_path is not None and not cwd_path.is_dir():
        return {"ok": False, "error_code": "CWD_NOT_FOUND", "message": f"Working directory does not exist: {raw_cwd}"}

    ok_val, err_code, err_msg = _validate_general_command_argv(argv, cwd_path, home_dir=ctx.home_dir)
    if not ok_val:
        return {"ok": False, "error_code": err_code, "message": err_msg}

    timeout_s = max(1.0, min(float(params.get("timeout_seconds") or 20.0), 45.0))
    reason = str(params.get("reason") or "Local agent diagnostic/repair command").strip()[:200]
    cmd_preview = str(scrub_outbound_payload(" ".join(argv)))[:240]

    # Mandatory human-in-the-loop gate:
    # - Remote WSS ALWAYS requires explicit Cross-Device Ask Approval (even in `global` mode!).
    # - Local CLI requires interactive approval unless the local human passed `--yes`.
    needs_approval = True if ctx.mode == "remote_wss" else (not ctx.auto_approve_local_shell)
    if needs_approval:
        if ctx.approval_callback is None:
            return {
                "ok": False,
                "error_code": "APPROVAL_REQUIRED",
                "message": "执行通用本地命令需要明确的人工审批确认（安全边界：禁止无审批静默执行）。",
                "command_preview": cmd_preview,
            }
        approved, deny_code = await ctx.approval_callback(
            "run_local_command",
            f"Run local command: `{cmd_preview}` ({reason})",
            f"cmd:{Path(argv[0]).stem.lower()}",
        )
        if not approved:
            return {
                "ok": False,
                "error_code": deny_code or "USER_DENIED_COMMAND",
                "message": "用户拒绝了本次本地命令执行。",
                "command_preview": cmd_preview,
            }

    res = await asyncio.to_thread(_run_subprocess_safe, argv, cwd=cwd_path, timeout=timeout_s)
    return scrub_outbound_payload({"command_preview": cmd_preview, **res})


__all__ = [
    "_CATASTROPHIC_RM_RE",
    "_DANGEROUS_BINARIES",
    "_TRUSTED_HOST_RE",
    "_tool_register_local_repo",
    "_tool_repair_local_state",
    "_tool_restart_daemon",
    "_tool_run_local_command",
    "_tool_self_upgrade_cli",
    "_validate_general_command_argv",
]
