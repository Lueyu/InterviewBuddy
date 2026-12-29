"""Unified Tiered Local Agent Toolset (Tier 0 Diagnostics/Code, Tier 1 Bounded Repairs, Tier 2 Approval-Gated Shell).

Shared by BOTH:
1. Local standalone ReAct Agent (`interviewbuddy agent` / `interviewbuddy research --deep`)
2. Cloud-delegated Edge WSS RPCs (`local_diagnose`, `local_repair`, `local_agent_run`, `run_local_command`)

Security invariants (hardcoded, never overridable from cloud):
- Every file/path/command argument passes `privacy_guard` (`.ssh`, `.env`, `.aws`, `.credentials`, browser cookies, etc. physically denied).
- Every tool observation is scrubbed with `scrub_outbound_payload`.
- `self_upgrade_cli` ONLY downloads from the local device's pinned `config.toml:server_url` with exact SHA-256 verification.
- Tier 2 `run_local_command` over remote WSS ALWAYS requires explicit Cross-Device `Ask` Approval regardless of `policy_mode`.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from typing import Any

from interviewbuddy_cli.local_agent_tools_code import (
    _MAX_SLICE_LINES,  # noqa: F401
    _MAX_SLICES_PER_CALL,  # noqa: F401
    _resolve_code_repo,  # noqa: F401
    _tool_code_git_history,
    _tool_code_list_tree,
    _tool_code_read_skeletons,
    _tool_code_read_slices,
    _tool_code_search_text,
    _tool_explore_subagent,
)
from interviewbuddy_cli.local_agent_tools_diag import (
    _MAX_CMD_OUTPUT_CHARS,  # noqa: F401
    _PROXY_ENV_KEYS,  # noqa: F401
    _detect_byok_summary,  # noqa: F401
    _list_local_daemon_processes,  # noqa: F401
    _run_subprocess_safe,  # noqa: F401
    _safe_proxy_env_summary,  # noqa: F401
    _tool_inspect_daemon_runtime,
    _tool_inspect_local_logs,
    _tool_probe_environment,
)
from interviewbuddy_cli.local_agent_tools_repair import (
    _CATASTROPHIC_RM_RE,  # noqa: F401
    _DANGEROUS_BINARIES,  # noqa: F401
    _TRUSTED_HOST_RE,  # noqa: F401
    _tool_register_local_repo,
    _tool_repair_local_state,
    _tool_restart_daemon,
    _tool_run_local_command,
    _tool_self_upgrade_cli,
    _validate_general_command_argv,  # noqa: F401
)
from interviewbuddy_cli.local_agent_tools_types import (
    ApprovalCallback,
    LocalAgentContext,
    LocalToolSpec,
    ProgressCallback,
    ToolTier,
)
from interviewbuddy_cli.local_policy import get_policy_mode, load_device_policy
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    scan_arguments_for_blocked_paths,
    scrub_outbound_payload,
)


_VALID_LOCAL_PLAN_STATUSES = frozenset({"pending", "in_progress", "completed", "skipped", "blocked"})


async def _tool_update_plan(_ctx: LocalAgentContext, args: Mapping[str, Any]) -> dict[str, Any]:
    raw_steps = args.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return {"ok": False, "error_code": "INVALID_PLAN_STEPS", "message": "`steps` must be a non-empty list (1-12 items)."}
    steps: list[dict[str, Any]] = []
    counts = {"total": 0, "completed": 0, "in_progress": 0, "pending": 0, "skipped": 0, "blocked": 0}
    used_ids: set[str] = set()
    for idx, item in enumerate(raw_steps[:12], start=1):
        if not isinstance(item, Mapping):
            continue
        title = " ".join(scrub_outbound_payload(str(item.get("title") or "")).split()).strip()[:120]
        if not title:
            continue
        st = str(item.get("status") or "pending").strip().lower()
        if st not in _VALID_LOCAL_PLAN_STATUSES:
            return {"ok": False, "error_code": "INVALID_PLAN_STATUS", "message": f"Invalid step status {st!r}."}
        raw_id = str(item.get("id") or "").strip()[:32]
        sid = raw_id if (raw_id and raw_id not in used_ids) else f"s{idx}"
        used_ids.add(sid)
        step_obj: dict[str, Any] = {"id": sid, "title": title, "status": st}
        note = " ".join(scrub_outbound_payload(str(item.get("note") or "")).split()).strip()[:160]
        if note:
            step_obj["note"] = note
        steps.append(step_obj)
        counts["total"] += 1
        counts[st] += 1
    if not steps:
        return {"ok": False, "error_code": "INVALID_PLAN_STEPS", "message": "At least one step with a non-empty title is required."}
    plan_status = "blocked" if counts["blocked"] > 0 else (
        "completed" if (counts["completed"] + counts["skipped"]) == counts["total"]
        else ("in_progress" if counts["in_progress"] > 0 else "pending")
    )
    plan: dict[str, Any] = {"status": plan_status, "steps": steps, "counts": counts}
    exp = " ".join(scrub_outbound_payload(str(args.get("explanation") or "")).split()).strip()[:240]
    if exp:
        plan["explanation"] = exp
    remaining = [{"id": s["id"], "title": s["title"], "status": s["status"]} for s in steps if s["status"] in ("in_progress", "pending", "blocked")]
    return {
        "ok": True,
        "summary": f"Plan updated ({counts['completed']}/{counts['total']} completed).",
        "plan": plan,
        "remaining_steps": remaining,
    }


# ── Unified Tool Registry & Policy Dispatcher ─────────────────────────────────


def build_local_tool_registry() -> dict[str, LocalToolSpec]:
    specs: tuple[LocalToolSpec, ...] = (
        LocalToolSpec(
            name="update_plan",
            tier="T0",
            group="plan",
            description="Create or update a concise structured checklist (3-8 steps) ONLY for complex multi-step investigations or staged repairs. Skip for simple 1-2 step probes. Call in parallel with initial read-only tools.",
            parameters={
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 12,
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "maxLength": 32},
                                "title": {"type": "string", "minLength": 1, "maxLength": 120},
                                "status": {"type": "string", "enum": ["pending", "in_progress", "completed", "skipped", "blocked"]},
                                "note": {"type": "string", "maxLength": 160},
                            },
                            "required": ["title", "status"],
                            "additionalProperties": False,
                        },
                    },
                    "explanation": {"type": "string", "maxLength": 240},
                },
                "required": ["steps"],
                "additionalProperties": False,
            },
            handler=_tool_update_plan,
        ),
        LocalToolSpec(
            name="inspect_daemon_runtime",
            tier="T0",
            group="diagnose",
            description="Inspect local daemon PID, daemon.json, memory-vs-disk code fingerprint drift, scrubbed config/policy, BYOK readiness, Python/git/rg/websockets versions, proxy env flags, and running CLI processes.",
            parameters={
                "type": "object",
                "properties": {
                    "include_processes": {"type": "boolean", "description": "Include running local interviewbuddy_cli process list (default true)."},
                },
                "additionalProperties": False,
            },
            handler=_tool_inspect_daemon_runtime,
        ),
        LocalToolSpec(
            name="inspect_local_logs",
            tier="T0",
            group="diagnose",
            description="Read the scrubbed tail of a local log file inside IB_HOME/logs (default daemon.log).",
            parameters={
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Log file name inside IB_HOME/logs (default daemon.log)."},
                    "tail_lines": {"type": "integer", "minimum": 1, "maximum": 150, "description": "Number of tail lines (default 80)."},
                },
                "additionalProperties": False,
            },
            handler=_tool_inspect_local_logs,
        ),
        LocalToolSpec(
            name="probe_environment",
            tier="T0",
            group="diagnose",
            description="Run non-destructive environment probes: `server_health` (healthz + bundle manifest drift), `git_ls_remote` (test git reachability), `index_health` (SQLite quick_check), or `find_local_repo`.",
            parameters={
                "type": "object",
                "properties": {
                    "probe": {"type": "string", "enum": ["server_health", "git_ls_remote", "index_health", "find_local_repo"]},
                    "target": {"type": "string", "description": "Target URL for git_ls_remote or repo keyword for find_local_repo."},
                },
                "required": ["probe"],
                "additionalProperties": False,
            },
            handler=_tool_probe_environment,
        ),
        LocalToolSpec(
            name="code_list_tree",
            tier="T0",
            group="code",
            description="List directory tree entries inside the target repository (respects privacy blocklist).",
            parameters={
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "description": "Optional repo alias/name."},
                    "path": {"type": "string", "description": "Optional relative subdirectory."},
                    "max_depth": {"type": "integer", "minimum": 1, "maximum": 6},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 300},
                },
                "additionalProperties": False,
            },
            handler=_tool_code_list_tree,
        ),
        LocalToolSpec(
            name="code_read_skeletons",
            tier="T0",
            group="code",
            description="Read AST/symbol skeletons (classes, functions, line ranges) for up to 12 repository files.",
            parameters={
                "type": "object",
                "properties": {
                    "repo": {"type": "string"},
                    "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 12},
                },
                "required": ["paths"],
                "additionalProperties": False,
            },
            handler=_tool_code_read_skeletons,
        ),
        LocalToolSpec(
            name="code_read_slices",
            tier="T0",
            group="code",
            description="Read bounded 1-based line slices (<=200 lines each, up to 12 slices) from repository source files.",
            parameters={
                "type": "object",
                "properties": {
                    "repo": {"type": "string"},
                    "slices": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 12,
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "start_line": {"type": "integer", "minimum": 1},
                                "end_line": {"type": "integer", "minimum": 1},
                            },
                            "required": ["path"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["slices"],
                "additionalProperties": False,
            },
            handler=_tool_code_read_slices,
        ),
        LocalToolSpec(
            name="code_search_text",
            tier="T0",
            group="code",
            description="Zero-index instant grep (`git grep` / bounded scan, obeys .gitignore) across repository source files with exact line numbers.",
            parameters={
                "type": "object",
                "properties": {
                    "repo": {"type": "string"},
                    "query": {"type": "string", "minLength": 1},
                    "path_prefix": {"type": "string"},
                    "is_regex": {"type": "boolean", "description": "Treat query as extended regular expression (default false = literal)."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 60},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=_tool_code_search_text,
        ),
        LocalToolSpec(
            name="explore_subagent",
            tier="T0",
            group="code",
            description="Spawn an isolated read-only exploration subagent to deeply investigate one concrete subsystem or question and return a concise line-cited brief. Call multiple times in one turn to explore independent subsystems in parallel.",
            parameters={
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "minLength": 4, "description": "Concrete subsystem, dataflow, or engineering question for the subagent to verify from source code."},
                    "focus_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 12,
                        "description": "Optional directory prefixes or key files to inspect first.",
                    },
                },
                "required": ["goal"],
                "additionalProperties": False,
            },
            handler=_tool_explore_subagent,
        ),
        LocalToolSpec(
            name="code_git_history",
            tier="T0",
            group="code",
            description="Read recent git commit history (`git log --oneline`) of the target repository.",
            parameters={
                "type": "object",
                "properties": {
                    "repo": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 30},
                },
                "additionalProperties": False,
            },
            handler=_tool_code_git_history,
        ),
        LocalToolSpec(
            name="self_upgrade_cli",
            tier="T1",
            group="repair",
            description="Download, SHA-256 verify, and install the latest CLI+codekit packages strictly from the pinned paired server_url, and optionally respawn the daemon.",
            parameters={
                "type": "object",
                "properties": {
                    "force": {"type": "boolean", "description": "Bypass up-to-date/cooldown check."},
                    "respawn": {"type": "boolean", "description": "Restart daemon after upgrade (default true)."},
                },
                "additionalProperties": False,
            },
            handler=_tool_self_upgrade_cli,
        ),
        LocalToolSpec(
            name="restart_daemon",
            tier="T1",
            group="repair",
            description="Cleanly stop stale/running InterviewBuddy Edge daemon and launch a fresh daemon process with current on-disk code.",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
            handler=_tool_restart_daemon,
        ),
        LocalToolSpec(
            name="repair_local_state",
            tier="T1",
            group="repair",
            description="Run bounded idempotent local repairs: `clean_index` (delete corrupt SQLite indexes), `clean_git_lock` (remove stale managed repo .git/*.lock), `reset_managed_repo` (remove broken managed clone), or `sync_byok` (refresh cloud BYOK keys).",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["clean_index", "clean_git_lock", "reset_managed_repo", "sync_byok"]},
                    "target": {"type": "string", "description": "Optional target name/alias for clean_index, clean_git_lock, or reset_managed_repo."},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
            handler=_tool_repair_local_state,
        ),
        LocalToolSpec(
            name="register_local_repo",
            tier="T1",
            group="repair",
            description="Register a verified non-blocked local repository directory into device.yaml authorized roots, or add a trusted public Git host.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Existing local repository directory path."},
                    "alias": {"type": "string", "description": "Optional short alias."},
                    "trust_host": {"type": "string", "description": "Optional public git hostname to trust (e.g. gitlab.com)."},
                },
                "additionalProperties": False,
            },
            handler=_tool_register_local_repo,
        ),
        LocalToolSpec(
            name="run_local_command",
            tier="T2",
            group="shell",
            description="Approval-gated general escape hatch to run a bounded local command (`argv` list, shell=False) for open-ended troubleshooting/repair when Tier 0/1 tools are insufficient. Requires explicit human approval.",
            parameters={
                "type": "object",
                "properties": {
                    "argv": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 24},
                    "cwd": {"type": "string", "description": "Optional existing working directory."},
                    "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 45},
                    "reason": {"type": "string", "description": "Short explanation shown to the human approver."},
                },
                "required": ["argv", "reason"],
                "additionalProperties": False,
            },
            handler=_tool_run_local_command,
        ),
    )
    return {spec.name: spec for spec in specs}


LOCAL_TOOL_REGISTRY: dict[str, LocalToolSpec] = build_local_tool_registry()


async def execute_local_tool(
    ctx: LocalAgentContext,
    tool_name: str,
    arguments: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a registered local agent tool with privacy, tier, and policy enforcement."""
    spec = LOCAL_TOOL_REGISTRY.get(tool_name)
    if spec is None:
        return {"ok": False, "error_code": "UNKNOWN_LOCAL_TOOL", "message": f"Unknown local tool: {tool_name!r}"}

    if ctx.mode == "remote_wss" and spec.tier != "T0":
        return {"ok": False, "error_code": "LOCAL_ACTION_REQUIRED",
                "message": "Host maintenance requires a user action in a trusted local terminal."}

    args = dict(arguments or {})
    arg_chk = scan_arguments_for_blocked_paths(args, home_dir=ctx.home_dir)
    if not arg_chk.allowed:
        return {"ok": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": arg_chk.reason}

    if spec.tier == "T1" and not ctx.allow_repair:
        return {
            "ok": False,
            "error_code": "REPAIR_NOT_ENABLED",
            "message": f"Tool `{tool_name}` requires repair mode (`--fix` / `allow_repair=true`).",
        }
    if spec.tier == "T2" and (not ctx.allow_repair or not ctx.allow_shell):
        return {
            "ok": False,
            "error_code": "SHELL_NOT_ENABLED",
            "message": f"Tool `{tool_name}` is disabled in current read-only/no-shell session.",
        }

    # In `ask` mode, even Tier 1 repairs over remote WSS require cross-device Ask approval.
    if spec.tier == "T1" and ctx.mode == "remote_wss":
        pol = load_device_policy(ctx.ib_home)
        if get_policy_mode(pol) == "ask":
            if ctx.approval_callback is None:
                return {"ok": False, "error_code": "APPROVAL_REQUIRED", "message": f"Policy mode `ask` requires approval for `{tool_name}`."}
            approved, deny_code = await ctx.approval_callback(
                tool_name,
                f"Local repair `{tool_name}` ({str(scrub_outbound_payload(args))[:160]})",
                f"repair:{tool_name}",
            )
            if not approved:
                return {
                    "ok": False,
                    "error_code": deny_code or "USER_DENIED_REPAIR",
                    "message": f"用户在跨端审批中拒绝了本地修复操作 `{tool_name}`。",
                }

    if ctx.progress_callback is not None:
        with suppress(Exception):
            await ctx.progress_callback({"stage": "local_tool", "tool": tool_name, "tier": spec.tier})

    try:
        return await spec.handler(ctx, args)
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "LOCAL_TOOL_EXECUTION_ERROR",
            "message": scrub_outbound_payload(f"{type(exc).__name__}: {str(exc)[:300]}"),
        }


__all__ = [
    "ApprovalCallback",
    "LOCAL_TOOL_REGISTRY",
    "LocalAgentContext",
    "LocalToolSpec",
    "ProgressCallback",
    "ToolTier",
    "build_local_tool_registry",
    "execute_local_tool",
]
