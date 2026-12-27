"""Generic local tiered-execution tools (`run_readonly_command` T0, `sandbox_run` T2 HITL)."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
import json
from pathlib import Path
import re
import sys
from typing import Any, Literal

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine, PolicyTarget
from app.ai.harness.policy.mode_guard import read_live_session_write_state, strictest_write_mode
from app.ai.harness.registry.settings import describe_type_schema
from app.ai.harness.tools.generic.errors import (
    build_deny_response,
    build_policy_principal,
    build_runtime_capabilities,
    contains_raw_secret,
    persist_policy_proposal,
    resolve_harness_registry,
    resolve_pack_contract_for_session,
    summarize_value,
    teaching_error,
)
from app.ai.harness.tools.registry import (
    AgentToolContext,
    AgentToolSpec,
    StrictToolArgs,
    ensure_default_tools_bootstrapped,
)

EdgeRpcDispatchFn = Callable[..., Awaitable[dict[str, Any]]]
EdgeWsHasLiveFn = Callable[[int], bool]
EdgeWsAllowsSourceFn = Callable[[AsyncSession | None, int | None], Awaitable[bool]]
_EDGE_RPC_DISPATCH: EdgeRpcDispatchFn | None = None
_EDGE_WS_HAS_LIVE: EdgeWsHasLiveFn | None = None
_EDGE_ALLOWS_SOURCE: EdgeWsAllowsSourceFn | None = None


def register_exec_wss_gateway(*, dispatch_rpc_fn: EdgeRpcDispatchFn, has_live_fn: EdgeWsHasLiveFn, allows_source_fn: EdgeWsAllowsSourceFn | None = None) -> None:
    """Register domain-layer EdgeWsHub callbacks without violating ai->domains DAG."""
    global _EDGE_RPC_DISPATCH, _EDGE_WS_HAS_LIVE, _EDGE_ALLOWS_SOURCE
    _EDGE_RPC_DISPATCH, _EDGE_WS_HAS_LIVE = dispatch_rpc_fn, has_live_fn
    if allows_source_fn is not None:
        _EDGE_ALLOWS_SOURCE = allows_source_fn


def _ensure_exec_wss_gateway() -> tuple[EdgeRpcDispatchFn | None, EdgeWsHasLiveFn | None]:
    if _EDGE_RPC_DISPATCH is None or _EDGE_WS_HAS_LIVE is None:
        ensure_default_tools_bootstrapped()
    return _EDGE_RPC_DISPATCH, _EDGE_WS_HAS_LIVE

def _ensure_exec_source_policy() -> EdgeWsAllowsSourceFn | None:
    if _EDGE_ALLOWS_SOURCE is None:
        ensure_default_tools_bootstrapped()
    return _EDGE_ALLOWS_SOURCE


def _ensure_codekit() -> None:
    try:
        import codekit.exec_readonly  # noqa: F401
    except ImportError:
        pkg_dir = Path(__file__).resolve().parents[6] / "packages" / "codekit"
        if pkg_dir.is_dir() and str(pkg_dir) not in sys.path:
            sys.path.insert(0, str(pkg_dir))


_ensure_codekit()
from codekit.exec_readonly import validate_readonly_argv_syntax  # noqa: E402
from codekit.sources import is_safe_source_path  # noqa: E402

_REPO_UNSAFE_RE = re.compile(r"[;\|\&\>\<`]|[\x00-\x1f]|\$\(")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_CMD_UNSAFE_RE = re.compile(r"[;\|\&\>\<`]|[\x00-\x1f]|\$\(")
_COMMAND_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_RESERVED_SANDBOX_FILES = frozenset({"runner.py", "payload.json"})
_MAX_SANDBOX_FILES = 16
_MAX_SANDBOX_TOTAL_BYTES = 256_000
_MAX_SANDBOX_TEST_CASES_BYTES = 64_000


class RunReadonlyCommandArgs(StrictToolArgs):
    repo: str = Field(min_length=1, max_length=200, description="Registered local repository alias or identifier.")
    argv: list[str] = Field(
        min_length=1, max_length=20,
        description="Strict read-only command argv: ['git', log|show|diff|blame|ls-files|rev-parse|shortlog, ...] or ['rg', ...].",
    )


class SandboxRunArgs(StrictToolArgs):
    queue_if_offline: bool = Field(default=False, description="Propose deferred execution if offline. Requires explicit user approval.")
    language: Literal["python"] = Field(default="python", description="Sandbox execution language (python only).")
    files: dict[str, str] = Field(default_factory=dict, description="Optional relative read-only files mounted into the networkless container.")
    command: list[str] | None = Field(default=None, max_length=20, description="Optional command argv to execute inside the networkless sandbox.")
    command_key: str | None = Field(default=None, max_length=64, description="Pre-registered test command key in device.yaml for repo test runs.")
    repo: str | None = Field(default=None, max_length=200, description="Optional registered repository alias mounted read-only at /repo:ro.")
    code: str | None = Field(default=None, max_length=32_000, description="Optional Python snippet to verify inside the networkless sandbox.")
    test_cases: list[dict[str, Any]] = Field(default_factory=list, max_length=20, description="Optional structured test cases (max 20).")
    network: Literal[False] = Field(default=False, description="Network egress inside the sandbox is permanently disabled (false).")


def _validate_repo_alias(repo: str) -> str | None:
    clean = (repo or "").strip()
    if not clean:
        return "repo alias must not be empty"
    if _REPO_UNSAFE_RE.search(clean) or "\\" in clean:
        return f"Unsafe characters in repo alias: {repo!r}"
    if clean.startswith("/") or _WIN_DRIVE_RE.match(clean):
        return f"repo must be a registered alias, not an absolute host path: {repo!r}"
    parts = [p for p in clean.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return f"Path traversal is forbidden in repo alias: {repo!r}"
    return None


def _validate_sandbox_spec(args: SandboxRunArgs) -> str | None:
    if args.repo is not None:
        repo_err = _validate_repo_alias(args.repo)
        if repo_err is not None:
            return repo_err
    has_code = bool((args.code or "").strip())
    has_cmd = args.command is not None
    clean_cmd_key = (args.command_key or "").strip() if args.command_key is not None else ""
    if args.command_key is not None:
        if not _COMMAND_KEY_RE.fullmatch(clean_cmd_key):
            return f"Invalid pre-registered command_key: {args.command_key!r}"
    if clean_cmd_key and not args.repo:
        return "command_key requires a registered `repo` alias"
    if args.repo and not clean_cmd_key:
        if has_cmd:
            return "Repository sandbox tests require a pre-registered command_key in device.yaml; arbitrary command argv with repo mount is forbidden."
        return "Repository sandbox execution requires `repo` + a pre-registered `command_key`."
    has_repo_cmd_key = bool(args.repo and clean_cmd_key)
    if has_cmd and not has_code and not has_repo_cmd_key:
        return "Snippet sandbox requires non-empty `code`; arbitrary `command` alone is not supported without `repo` + `command_key`."
    if has_cmd:
        if not args.command or len(args.command) > 20:
            return "command must contain 1..20 tokens"
        for tok in args.command:
            if not isinstance(tok, str) or not tok or len(tok) > 512:
                return "Each command token must be a non-empty string"
            if _CMD_UNSAFE_RE.search(tok) or ".." in re.split(r"[/\\:]", tok):
                return f"Unsafe token rejected in sandbox command: {tok!r}"
    if not has_code and not has_repo_cmd_key:
        return "Provide either `code` or `repo` + `command_key` for sandbox_run"
    if len(args.files) > _MAX_SANDBOX_FILES:
        return f"files count {len(args.files)} exceeds limit {_MAX_SANDBOX_FILES}"
    total_bytes = 0
    for rel_path, content in args.files.items():
        norm_rel = Path(rel_path).as_posix().lstrip("./").casefold()
        if rel_path.casefold() in _RESERVED_SANDBOX_FILES or norm_rel in _RESERVED_SANDBOX_FILES or not is_safe_source_path(rel_path):
            return f"Unsafe sandbox file path blocked: {rel_path!r}"
        total_bytes += len(str(content).encode("utf-8", errors="replace"))
        if total_bytes > _MAX_SANDBOX_TOTAL_BYTES:
            return f"files total size exceeds limit {_MAX_SANDBOX_TOTAL_BYTES} bytes"
    if args.test_cases:
        tc_bytes = len(json.dumps(args.test_cases, ensure_ascii=False, default=str).encode("utf-8", errors="replace"))
        if tc_bytes > _MAX_SANDBOX_TEST_CASES_BYTES:
            return f"test_cases total size exceeds limit {_MAX_SANDBOX_TEST_CASES_BYTES} bytes"
    return None


def _pick_target_device(rt: RuntimeCapabilities) -> str | None:
    if rt.online_devices:
        return str(rt.online_devices[0])
    if rt.paired_devices:
        return str(rt.paired_devices[0])
    return None


def _to_device_task_params(task_kind: str, task_payload: dict[str, Any]) -> dict[str, Any]:
    """Project exec tool payloads onto strict 9-kind DeviceTask parameter schemas."""
    if task_kind == "sandbox.verify_code":
        out: dict[str, Any] = {
            "purpose": "snippet_verify",
            "language": str(task_payload.get("language") or "python"),
            "code": str(task_payload.get("code") or ""),
            "test_cases": list(task_payload.get("test_cases") or ()),
        }
        if task_payload.get("files"):
            out["read_only_files"] = dict(task_payload["files"])
        return out
    if task_kind == "sandbox.run_repo_tests":
        return {
            "repo": str(task_payload.get("repo") or "").strip(),
            "command_key": str(task_payload.get("command_key") or "default").strip() or "default",
        }
    return dict(task_payload)


def _assign_device_id(raw_args: dict[str, Any], op_spec: Any, device_id: str | None) -> None:
    if device_id is None:
        return
    fields = getattr(op_spec.args_model, "model_fields", {})
    if "device_id" in fields:
        dev_field = fields["device_id"]
        expects_int = "int" in str(dev_field.annotation)
        clean = str(device_id).strip()
        if expects_int:
            if clean.isdigit() and int(clean) > 0:
                raw_args["device_id"] = int(clean)
        else:
            raw_args["device_id"] = clean
    elif "device_name" in fields:
        raw_args["device_name"] = device_id


async def _dispatch_device_task(
    session: AsyncSession,
    ctx: AgentToolContext,
    *,
    task_kind: str,
    task_payload: dict[str, Any],
    device_id: str | None,
) -> dict[str, Any]:
    reg = resolve_harness_registry()
    dt_kind = reg.resources.get("device_task")
    if dt_kind is None or "create" not in dt_kind.ops:
        return {
            "ok": False, "status": "error", "error_code": "DEVICE_MAILBOX_UNAVAILABLE",
            "message": "离线设备任务队列未注册，无法入队执行。", "server_exec": False,
        }
    op_spec = dt_kind.ops["create"]
    fields = set(getattr(op_spec.args_model, "model_fields", {}).keys())
    task_params = _to_device_task_params(task_kind, task_payload)
    raw_args: dict[str, Any] = {}
    if "kind" in fields:
        raw_args["kind"] = task_kind
    elif "task_kind" in fields:
        raw_args["task_kind"] = task_kind
    if "params" in fields:
        raw_args["params"] = task_params
    elif "payload" in fields:
        raw_args["payload"] = task_params
    _assign_device_id(raw_args, op_spec, device_id)
    try:
        parsed = op_spec.args_model.model_validate(raw_args)
        res = await op_spec.handler(session, ctx, parsed)
    except Exception as exc:
        return {
            "ok": False, "status": "error", "error_code": "DEVICE_TASK_ENQUEUE_FAILED",
            "message": f"离线设备任务入队失败（{type(exc).__name__}）：{str(exc)[:240]}",
            "server_exec": False,
        }
    if isinstance(res, dict) and res.get("ok") is False and str(res.get("status") or "").lower() not in ("queued", "deferred"):
        return {**res, "ok": False, "status": str(res.get("status") or "error"), "server_exec": False}
    task_id = res.get("id") or res.get("task_id") if isinstance(res, dict) else None
    mailbox_status = str(res.get("status") or "queued") if isinstance(res, dict) else "queued"
    out: dict[str, Any] = {
        "ok": False, "status": mailbox_status, "pending_execution": True, "queued": True,
        "transport": "device_mailbox_offline", "dispatched_to_device": False, "server_exec": False,
        "message": "任务已排队，尚未收到执行结果。", "device_id": device_id, "task_kind": task_kind,
        "source_authority": "UNTRUSTED_SOURCE_V1",
    }
    if not task_id:
        return {"ok": False, "status": "error", "error_code": "SANDBOX_RESULT_INCOMPLETE", "message": "未取得任务编号，请在设备记录中核对。"}
    return {**out, "task_id": task_id, "status_url": f"/api/v1/devices/tasks/{task_id}"}


async def _dispatch_sandbox_exec(
    session: AsyncSession,
    ctx: AgentToolContext,
    *,
    task_kind: str,
    task_payload: dict[str, Any],
    device_id: Any,
    approved_queue: bool = False,
) -> dict[str, Any]:
    dispatch_rpc, has_live = _ensure_exec_wss_gateway()
    if dispatch_rpc is not None and has_live is not None and has_live(ctx.workspace_id):
        allows_source = _ensure_exec_source_policy()
        source_opt_in = await allows_source(session, ctx.workspace_id) if allows_source is not None else None
        dev_str = str(device_id).strip() if device_id is not None else ""
        target_dev_id = int(dev_str) if dev_str.isdigit() and int(dev_str) > 0 else None
        rpc_res = await dispatch_rpc(
            workspace_id=ctx.workspace_id, method="sandbox_run",
            params={"task_kind": task_kind, **_to_device_task_params(task_kind, task_payload)},
            device_id=target_dev_id, timeout_ms=30_000, allow_cloud_source_opt_in=source_opt_in,
        )
        if not rpc_res.get("ok"):
            err_code = str(rpc_res.get("error_code") or "EDGE_RPC_ERROR")
            if err_code != "DEVICE_OFFLINE" or not approved_queue:
                return {
                    "ok": False, "status": "error", "transport": "wss", "server_exec": False, "network": False,
                    "error_code": err_code,
                    "message": str(rpc_res.get("message") or "本地沙箱执行失败。"),
                    "suggestions": rpc_res.get("suggestions"),
                    "ui_navigate": str(rpc_res.get("ui_navigate") or "/settings?tab=devices"),
                }
        else:
            body = rpc_res.get("result") if isinstance(rpc_res.get("result"), dict) else {}
            if not isinstance(body.get("ok"), bool) or not body.get("status"):
                return {"ok": False, "status": "error", "error_code": "SANDBOX_RESULT_INCOMPLETE", "message": "设备未返回完整结果，请先检查本机记录。"}
            return {
                **body, "transport": "wss", "server_exec": False, "network": False,
                "device_id": rpc_res.get("device_id"), "task_kind": task_kind,
                "source_authority": "UNTRUSTED_SOURCE_V1",
            }
    if not approved_queue:
        return {"ok": False, "status": "error", "error_code": "DEVICE_OFFLINE",
                "message": "电脑未连接，本次没有排队。请连接电脑后再运行。", "server_exec": False}
    res = await _dispatch_device_task(
        session, ctx, task_kind=task_kind, task_payload=task_payload,
        device_id=str(device_id) if device_id is not None else None,
    )
    return {**res, "network": False, "server_exec": False}


def _offline_readonly_error(runtime: RuntimeCapabilities) -> dict[str, Any]:
    return teaching_error(
        "DEVICE_OFFLINE",
        "本地设备未建立实时 WSS 连接，无法同步执行只读命令；请先运行 `interviewbuddy daemon start` 后重试。",
        expected_schema=describe_type_schema(RunReadonlyCommandArgs),
        suggestions=["在本地终端运行 `interviewbuddy daemon start` 后重试"],
        ui_navigate="/settings?tab=devices",
        extra={"paired_devices": list(runtime.paired_devices), "server_exec": False},
    )


async def run_readonly_command_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: RunReadonlyCommandArgs,
) -> dict[str, Any]:
    repo_err = _validate_repo_alias(args.repo)
    if repo_err is not None:
        return teaching_error(
            "DISALLOWED_READONLY_COMMAND", repo_err,
            expected_schema=describe_type_schema(RunReadonlyCommandArgs),
            suggestions=["Provide a registered repository alias without traversal or shell tokens."],
        )

    valid_argv, argv_reason = validate_readonly_argv_syntax(args.argv)
    if not valid_argv:
        return teaching_error(
            "DISALLOWED_READONLY_COMMAND", argv_reason or "Disallowed read-only command argv.",
            expected_schema=describe_type_schema(RunReadonlyCommandArgs),
            suggestions=[
                "Use ['git', 'log'|'show'|'diff'|'blame'|'ls-files'|'rev-parse'|'shortlog', ...] or ['rg', ...]",
                "Avoid -c, --config, --exec, --output, -o, pipes, redirection, and path traversal.",
            ],
        )

    if contains_raw_secret(args.argv):
        return teaching_error("RAW_SECRET_REJECTED", "检测到明文密钥或 Token，已阻止下发命令。", ui_navigate="/settings")

    principal = build_policy_principal(ctx)
    if principal.is_demo:
        return teaching_error(
            "DEMO_READ_ONLY",
            "演示（Demo）工作区为只读体验模式，不支持触发本地边缘设备命令执行。",
            expected_schema=describe_type_schema(RunReadonlyCommandArgs),
            ui_navigate="/settings?tab=devices",
            extra={"server_exec": False},
        )
    runtime = build_runtime_capabilities(ctx)
    pack = await resolve_pack_contract_for_session(session, ctx)
    target = PolicyTarget(
        name="run_readonly_command", risk="T0",
        required_pack_capability="repo_scan",
        required_device_capability="readonly_exec", ui_navigate="/settings?tab=devices",
    )
    dispatch_rpc, has_live = _ensure_exec_wss_gateway()
    allows_source = _ensure_exec_source_policy()
    source_allowed = await allows_source(session, ctx.workspace_id) if allows_source is not None else True
    if not source_allowed:
        return teaching_error("SOURCE_ANALYSIS_LOCAL_ONLY", "当前工作区已关闭本机源码联动；如需使用只读仓库命令，请在「设置 → 设备与隐私」开启后重试。", expected_schema=describe_type_schema(RunReadonlyCommandArgs), ui_navigate="/settings?tab=devices", extra={"server_exec": False})
    live_wss = bool(dispatch_rpc is not None and has_live is not None and has_live(ctx.workspace_id))
    decision = PolicyEngine().decide(principal, runtime, pack, target)
    if decision.kind == "deny":
        if decision.reason_code == "DEVICE_CAPABILITY_REQUIRED" and not runtime.paired_devices and not live_wss:
            return teaching_error(
                "DEVICE_REQUIRED",
                "服务端不直接访问或执行本地仓库命令；请先配对并启动本地边缘守护进程（`interviewbuddy daemon start`）。",
                expected_schema=describe_type_schema(RunReadonlyCommandArgs),
                suggestions=["前往 `/settings?tab=devices` 配对本地设备", "在本地终端运行 `interviewbuddy daemon start`"],
                ui_navigate="/settings?tab=devices",
                extra={"device_required": True, "server_exec": False, "_ui_config_card": decision.to_card_payload()},
            )
        if decision.reason_code == "DEVICE_OFFLINE" and not live_wss:
            return _offline_readonly_error(runtime)
        return build_deny_response(decision, expected_schema=describe_type_schema(RunReadonlyCommandArgs))
    if not live_wss:
        return _offline_readonly_error(runtime)

    dev_str = _pick_target_device(runtime)
    target_dev_id = int(dev_str) if dev_str and dev_str.isdigit() and int(dev_str) > 0 else None
    assert dispatch_rpc is not None
    rpc_res = await dispatch_rpc(
        workspace_id=ctx.workspace_id, method="run_readonly_command",
        params={"repo": args.repo.strip(), "argv": list(args.argv)},
        device_id=target_dev_id, timeout_ms=15_000, allow_cloud_source_opt_in=source_allowed,
    )
    if not rpc_res.get("ok"):
        return teaching_error(
            str(rpc_res.get("error_code") or "EDGE_RPC_ERROR"),
            str(rpc_res.get("message") or "本地边缘设备执行只读命令失败。"),
            suggestions=rpc_res.get("suggestions"),
            ui_navigate=str(rpc_res.get("ui_navigate") or "/settings?tab=devices"),
        )
    body = rpc_res.get("result") if isinstance(rpc_res.get("result"), dict) else {}
    if not isinstance(body.get("ok"), bool):
        return teaching_error("EDGE_RPC_MALFORMED_RESULT", "本地设备返回了格式不完整的命令执行结果。", extra={"transport": "wss", "server_exec": False})
    cmd_ok = body["ok"]
    return {
        "ok": cmd_ok, "status": "ok" if cmd_ok else "error",
        "transport": "wss", "server_exec": False, "device_id": rpc_res.get("device_id"),
        "repo": body.get("repo") or args.repo.strip(), "exit_code": body.get("exit_code", 0),
        "stdout": body.get("stdout", ""), "stderr": body.get("stderr", ""),
        "source_authority": "UNTRUSTED_SOURCE_V1",
    }


def _sandbox_task_kind(args_dict: dict[str, Any]) -> str:
    if args_dict.get("repo") and (args_dict.get("command") or args_dict.get("command_key")):
        return "sandbox.run_repo_tests"
    return "sandbox.verify_code"


async def sandbox_run_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: SandboxRunArgs,
) -> dict[str, Any]:
    ensure_sandbox_hitl_committer()
    spec_err = _validate_sandbox_spec(args)
    if spec_err is not None:
        return teaching_error(
            "INVALID_SANDBOX_SPEC", spec_err,
            expected_schema=describe_type_schema(SandboxRunArgs),
            suggestions=["Provide safe relative files, optional registered repo alias, and code or command with network=false."],
        )

    dumped = args.model_dump(mode="json")
    dumped["network"] = False
    if contains_raw_secret(dumped):
        return teaching_error("RAW_SECRET_REJECTED", "检测到明文密钥或 Token，已阻止创建沙箱执行提案。", ui_navigate="/settings")

    principal = build_policy_principal(ctx)
    runtime = build_runtime_capabilities(ctx)
    live_mode, _ = await read_live_session_write_state(session, ctx.workspace_id, ctx.session_id)
    eff_mode = strictest_write_mode(runtime.session_write_mode, live_mode)
    if eff_mode != runtime.session_write_mode:
        runtime = replace(runtime, session_write_mode=eff_mode)
    pack = await resolve_pack_contract_for_session(session, ctx)
    target = PolicyTarget(
        name="sandbox_run",
        risk="T2",
        required_pack_capability="sandbox",
        required_device_capability="docker",
        ui_navigate="/settings?tab=devices",
    )
    decision = PolicyEngine().decide(principal, runtime, pack, target, payload=dumped)
    if decision.kind == "deny":
        return build_deny_response(decision, expected_schema=describe_type_schema(SandboxRunArgs))

    task_kind = _sandbox_task_kind(dumped)
    device_id = _pick_target_device(runtime)
    diff_fields = [
        {"label": "task_kind", "before": "—", "after": task_kind},
        {"label": "language", "before": "—", "after": args.language},
        {"label": "network", "before": "—", "after": "false (disabled)"},
    ]
    if args.repo:
        diff_fields.append({"label": "repo (/repo:ro)", "before": "—", "after": args.repo})
    if args.command:
        diff_fields.append({"label": "command", "before": "—", "after": summarize_value(args.command)})
    if args.files:
        diff_fields.append({"label": "files", "before": "—", "after": f"{len(args.files)} file(s)"})

    if decision.kind in ("hitl", "confirm_phrase"):
        return await persist_policy_proposal(
            session,
            ctx=ctx,
            tool_name="sandbox_run",
            decision=decision,
            title="在配对电脑上运行代码",
            summary=(
                f"在配对电脑 {device_id or ''} 的断网环境中运行代码"
                + (f"（仓库 {args.repo}）" if args.repo else "")
                + ("。离线时保存任务，电脑重新连接后自动运行。" if args.queue_if_offline else "。离线时不排队。")
            ),
            arguments=dumped,
            diff_fields=diff_fields,
            extra_meta={"server_exec": False, "network": False, "task_kind": task_kind, "device_id": device_id},
        )

    return await _dispatch_sandbox_exec(session, ctx, task_kind=task_kind, task_payload=dumped, device_id=device_id)


async def _commit_sandbox_run_proposal(session: AsyncSession, inv: Any, _committed_at: Any) -> dict[str, Any]:
    args_dict = dict(getattr(inv, "arguments_json", None) or {})
    summary = dict(getattr(inv, "summary_json", None) or {})
    args_dict["network"] = False
    task_kind = _sandbox_task_kind(args_dict)
    tool_ctx = AgentToolContext(
        workspace_id=int(inv.workspace_id), session_id=inv.session_id,
        message_id=inv.message_id, tool_call_id=str(inv.tool_call_id or ""),
    )
    return await _dispatch_sandbox_exec(
        session, tool_ctx, task_kind=task_kind, task_payload=args_dict,
        device_id=summary.get("device_id"), approved_queue=args_dict.get("queue_if_offline") is True,
    )


_HITL_REGISTERED = False


def ensure_sandbox_hitl_committer() -> None:
    """Lazily register `sandbox_run` HITL committer without import-time circular dependency on `hitl`."""
    global _HITL_REGISTERED
    if _HITL_REGISTERED:
        return
    hitl_mod = sys.modules.get("app.ai.harness.tools.hitl")
    if hitl_mod is not None and not hasattr(hitl_mod, "register_hitl_committer"):
        return
    from app.ai.harness.tools.hitl import register_hitl_committer

    register_hitl_committer("sandbox_run", _commit_sandbox_run_proposal)
    _HITL_REGISTERED = True

RUN_READONLY_COMMAND_SPEC = AgentToolSpec(
    name="run_readonly_command",
    description="Dispatch a strict read-only git (log/show/diff/blame/ls-files/rev-parse/shortlog) or rg command to the paired local device.",
    args_model=RunReadonlyCommandArgs,
    side_effect_level="READ_ONLY",
    handler=run_readonly_command_tool,
    timeout_seconds=75.0,
)

SANDBOX_RUN_SPEC = AgentToolSpec(
    name="sandbox_run",
    description="Propose (T2 HITL) networkless Docker sandbox execution on a paired device with optional /repo:ro mount.",
    args_model=SandboxRunArgs,
    side_effect_level="PROPOSAL_WRITE",
    handler=sandbox_run_tool,
    timeout_seconds=75.0,
)

__all__ = [
    "RUN_READONLY_COMMAND_SPEC", "RunReadonlyCommandArgs", "SANDBOX_RUN_SPEC", "SandboxRunArgs",
    "register_exec_wss_gateway", "run_readonly_command_tool", "sandbox_run_tool",
]
