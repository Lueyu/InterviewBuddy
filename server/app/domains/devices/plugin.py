"""Declarative Tier-A CapabilityPlugin registration for Devices & DeviceTask mailbox (`DEVICES_PLUGIN`)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, OpSpec, ResourceKind, RuntimeCapabilities, WorkflowSpec
from app.domains.devices.service import (
    cancel_device_task,
    enqueue_device_task,
    get_device_task,
    list_device_tasks,
)
from app.domains.devices.task_kinds import DeviceTaskKind, validate_task_params
from app.domains.devices.ws_hub import get_edge_ws_hub


class DeviceTaskItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: str
    status: str
    device_id: int | None = None


class DeviceTaskCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: DeviceTaskKind
    params: dict[str, Any] = Field(default_factory=dict)
    device_id: int | None = Field(default=None, gt=0)


class DeviceTaskCancelArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=4, max_length=64)


class EdgeAgentDiagnoseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: int | None = Field(default=None, gt=0)
    repo: str | None = Field(default=None, max_length=200)
    tail_lines: int = Field(default=50, ge=10, le=150)
    include_server_probe: bool = Field(default=True)


class EdgeAgentSelfHealArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    problem: str = Field(min_length=2, max_length=800, description="Observed error or symptom to diagnose and repair locally.")
    device_id: int | None = Field(default=None, gt=0)
    allow_repair: bool = Field(default=True)
    allow_shell: bool = Field(default=True)
    max_steps: int = Field(default=8, ge=2, le=12)


class EdgeAgentUpgradeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: int | None = Field(default=None, gt=0)
    force: bool = Field(default=False)


class EdgeAgentRepairArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: Literal["self_upgrade_cli", "restart_daemon", "repair_local_state", "register_local_repo"]
    arguments: dict[str, Any] = Field(default_factory=dict)
    device_id: int | None = Field(default=None, gt=0)


class EdgeAgentRunCommandArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    argv: list[str] = Field(min_length=1, max_length=24)
    reason: str = Field(min_length=2, max_length=200)
    cwd: str | None = Field(default=None, max_length=320)
    timeout_seconds: int = Field(default=20, ge=1, le=45)
    device_id: int | None = Field(default=None, gt=0)


class EdgeAgentDeepResearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo: str | None = Field(default=None, max_length=200)
    deep: bool = Field(default=True)
    allow_excerpts: bool = Field(default=True)
    device_id: int | None = Field(default=None, gt=0)


def _ws_id(ctx: Any) -> int:
    return int(getattr(ctx, "workspace_id"))


def _device_task_risk(_runtime: RuntimeCapabilities, payload: Mapping[str, Any] | None = None) -> Literal["T1", "T2"]:
    kind_val = str((payload or {}).get("kind") or "").strip()
    if kind_val in (DeviceTaskKind.SANDBOX_RUN_REPO_TESTS.value, DeviceTaskKind.PROFILE_PULL.value):
        return "T2"
    return "T1"


async def list_device_tasks_res(
    session: AsyncSession,
    ctx: Any,
    filters: dict[str, Any] | None = None,
    limit: int = 20,
    **_kw: Any,
) -> list[dict[str, Any]]:
    f = filters or {}
    status = str(f.get("status") or "").strip() or None
    dev_id = f.get("device_id")
    parsed_dev = int(dev_id) if isinstance(dev_id, int) or (isinstance(dev_id, str) and dev_id.isdigit()) else None
    return await list_device_tasks(
        session,
        workspace_id=_ws_id(ctx),
        status=status,
        device_id=parsed_dev,
        limit=limit,
    )


async def get_device_task_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    return await get_device_task(session, workspace_id=_ws_id(ctx), task_id=str(resource_id).strip())


async def create_device_task_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, DeviceTaskCreateArgs) else DeviceTaskCreateArgs.model_validate(params)
    clean_params = validate_task_params(args.kind, args.params)
    task = await enqueue_device_task(
        session,
        workspace_id=_ws_id(ctx),
        account_id=getattr(ctx, "account_id", None),
        kind=args.kind,
        params=clean_params,
        device_id=args.device_id,
    )
    return {
        "ok": True,
        "task_id": task.id,
        "kind": task.kind,
        "status": task.status,
        "device_id": task.device_id,
        "summary": f"已创建设备任务 {task.kind}（{task.id}）",
        "target_ref": f"device_task:{task.id}",
        "before": {"task_id": task.id},
        "after": {"task_id": task.id, "kind": task.kind, "status": task.status},
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_create_device_task(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    task_id = str(before.get("task_id") or "").strip()
    if task_id:
        await cancel_device_task(session, workspace_id=_ws_id(ctx), task_id=task_id)
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def cancel_device_task_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, DeviceTaskCancelArgs) else DeviceTaskCancelArgs.model_validate(params)
    cancelled = await cancel_device_task(session, workspace_id=_ws_id(ctx), task_id=args.task_id)
    return {
        "ok": True,
        "task_id": cancelled["id"],
        "status": cancelled["status"],
        "summary": f"已取消设备任务 {cancelled['id']}",
        "target_ref": f"device_task:{cancelled['id']}",
        "client_effects": [{"type": "refresh_context"}],
    }


async def edge_agent_diagnose_wf(_session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, EdgeAgentDiagnoseArgs) else EdgeAgentDiagnoseArgs.model_validate(params)
    hub = get_edge_ws_hub()
    rpc = await hub.dispatch_rpc(
        workspace_id=_ws_id(ctx),
        device_id=args.device_id,
        method="local_diagnose",
        params={
            "repo": args.repo or "",
            "tail_lines": args.tail_lines,
            "include_server_probe": args.include_server_probe,
        },
        timeout_ms=30_000,
    )
    if not rpc.get("ok"):
        return rpc
    return {"ok": True, "transport": "wss", "device_id": rpc.get("device_id"), "diagnostics": rpc.get("result") or {}}


async def edge_agent_self_heal_wf(_session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, EdgeAgentSelfHealArgs) else EdgeAgentSelfHealArgs.model_validate(params)
    hub = get_edge_ws_hub()
    rpc = await hub.dispatch_rpc(
        workspace_id=_ws_id(ctx),
        device_id=args.device_id,
        method="local_agent_run",
        params={
            "problem": args.problem,
            "allow_repair": args.allow_repair,
            "allow_shell": args.allow_shell,
            "max_steps": args.max_steps,
        },
        timeout_ms=150_000,
    )
    if not rpc.get("ok"):
        return rpc
    res = rpc.get("result") if isinstance(rpc.get("result"), dict) else {}
    return {
        "ok": bool(res.get("ok") or res.get("generation_mode") == "degraded_no_llm"),
        "transport": "wss",
        "device_id": rpc.get("device_id"),
        **res,
    }


async def edge_agent_upgrade_wf(_session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, EdgeAgentUpgradeArgs) else EdgeAgentUpgradeArgs.model_validate(params)
    hub = get_edge_ws_hub()
    ws_id = _ws_id(ctx)
    telem = hub.get_workspace_live_telemetry(ws_id)
    target_dev = args.device_id
    if target_dev is None and telem.get("online_device_ids"):
        target_dev = int(telem["online_device_ids"][0])
    if target_dev is None:
        return await hub.dispatch_rpc(workspace_id=ws_id, method="self_upgrade", params={"force": args.force})
    return await hub.auto_upgrade_device_and_wait(
        workspace_id=ws_id,
        device_id=target_dev,
        force=args.force,
    )


async def edge_agent_repair_wf(_session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, EdgeAgentRepairArgs) else EdgeAgentRepairArgs.model_validate(params)
    hub = get_edge_ws_hub()
    rpc = await hub.dispatch_rpc(
        workspace_id=_ws_id(ctx),
        device_id=args.device_id,
        method="local_repair",
        params={"tool": args.tool, "arguments": dict(args.arguments)},
        timeout_ms=60_000,
    )
    if not rpc.get("ok"):
        return rpc
    return {"ok": True, "transport": "wss", "device_id": rpc.get("device_id"), "result": rpc.get("result") or {}}


async def edge_agent_run_command_wf(_session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, EdgeAgentRunCommandArgs) else EdgeAgentRunCommandArgs.model_validate(params)
    hub = get_edge_ws_hub()
    rpc = await hub.dispatch_rpc(
        workspace_id=_ws_id(ctx),
        device_id=args.device_id,
        method="run_local_command",
        params={
            "argv": list(args.argv),
            "reason": args.reason,
            "cwd": args.cwd or "",
            "timeout_seconds": args.timeout_seconds,
        },
        timeout_ms=150_000,
    )
    if not rpc.get("ok"):
        return rpc
    return {"ok": True, "transport": "wss", "device_id": rpc.get("device_id"), "result": rpc.get("result") or {}}


async def edge_agent_deep_research_wf(_session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, EdgeAgentDeepResearchArgs) else EdgeAgentDeepResearchArgs.model_validate(params)
    hub = get_edge_ws_hub()
    rpc = await hub.dispatch_rpc(
        workspace_id=_ws_id(ctx),
        device_id=args.device_id,
        method="deep_research",
        params={"repo": args.repo or "", "deep": args.deep, "allow_excerpts": args.allow_excerpts},
        timeout_ms=150_000,
    )
    if not rpc.get("ok"):
        return rpc
    return {"ok": True, "transport": "wss", "device_id": rpc.get("device_id"), **(rpc.get("result") or {})}


DEVICES_PLUGIN = CapabilityPlugin(
    id="devices",
    description="Paired local device registry, 9-kind DeviceTask mailbox, and Local Edge Agent self-healing / deep-research workflows.",
    resources=(
        ResourceKind(
            kind="device_task",
            description="下发到已配对本地设备的类型化任务信箱（9 类白名单任务：project.scan/refresh_card/deep_dive/git_digest、sandbox.verify_code/run_repo_tests、profile.pull、source.import_url、knowledge.search）。",
            item_model=DeviceTaskItemModel,
            list_handler=list_device_tasks_res,
            get_handler=get_device_task_res,
            ops={
                "create": OpSpec(
                    name="create",
                    args_model=DeviceTaskCreateArgs,
                    risk=_device_task_risk,
                    handler=create_device_task_op,
                    undo=undo_create_device_task,
                    ui_navigate="/settings?tab=devices",
                    description="创建并排队一条类型化设备任务，由本地守护进程（interviewbuddy daemon start）按本地策略领取并裁决执行。",
                ),
                "cancel": OpSpec(
                    name="cancel",
                    args_model=DeviceTaskCancelArgs,
                    risk="T1",
                    handler=cancel_device_task_op,
                    ui_navigate="/settings?tab=devices",
                    description="取消尚未完成的设备任务。",
                ),
            },
        ),
    ),
    workflows=(
        WorkflowSpec(
            name="edge_agent",
            description="本地边缘 ReAct Agent 自主诊断、自愈修复、同源校验升级与本地深度代码分析工作流（diagnose | self_heal | upgrade | repair | run_command | deep_research）。",
            actions={
                "diagnose": OpSpec(
                    name="diagnose",
                    args_model=EdgeAgentDiagnoseArgs,
                    risk="T0",
                    handler=edge_agent_diagnose_wf,
                    ui_navigate="/settings?tab=devices",
                    description="只读采集本地边缘守护进程状态、代码指纹漂移、日志尾部、索引健康与仓库查找诊断快照。",
                ),
                "self_heal": OpSpec(
                    name="self_heal",
                    args_model=EdgeAgentSelfHealArgs,
                    risk="T1",
                    handler=edge_agent_self_heal_wf,
                    ui_navigate="/settings?tab=devices",
                    description="委派本地 ReAct Agent 自主定位并修复守护进程/Git/仓库/索引/依赖异常（无本地 BYOK 时返回诊断快照由云端继续驱动修复）。",
                ),
                "upgrade": OpSpec(
                    name="upgrade",
                    args_model=EdgeAgentUpgradeArgs,
                    risk="T1",
                    handler=edge_agent_upgrade_wf,
                    ui_navigate="/settings?tab=devices",
                    description="触发本地 CLI 同源 SHA-256 校验自升级并等待新守护进程重连。",
                ),
                "repair": OpSpec(
                    name="repair",
                    args_model=EdgeAgentRepairArgs,
                    risk="T1",
                    handler=edge_agent_repair_wf,
                    ui_navigate="/settings?tab=devices",
                    description="直接执行受控 Tier 1 本地修复原语（self_upgrade_cli / restart_daemon / repair_local_state / register_local_repo）。",
                ),
                "run_command": OpSpec(
                    name="run_command",
                    args_model=EdgeAgentRunCommandArgs,
                    risk="T1",
                    handler=edge_agent_run_command_wf,
                    ui_navigate="/settings?tab=devices",
                    description="在本地执行有界排障命令（安全红线：远程触发无论何种策略模式一律强制跨端 Ask 审批弹窗确认）。",
                ),
                "deep_research": OpSpec(
                    name="deep_research",
                    args_model=EdgeAgentDeepResearchArgs,
                    risk="T1",
                    handler=edge_agent_deep_research_wf,
                    ui_navigate="/settings?tab=devices",
                    description="委派本地 ReAct 深度代码分析 Agent 在本机完成多轮源码研读并返回零源码离机的结构化 ProjectCard 证据。",
                ),
            },
        ),
    ),
)

__all__ = [
    "DEVICES_PLUGIN",
    "DeviceTaskCancelArgs",
    "DeviceTaskCreateArgs",
    "DeviceTaskItemModel",
    "EdgeAgentDeepResearchArgs",
    "EdgeAgentDiagnoseArgs",
    "EdgeAgentRepairArgs",
    "EdgeAgentRunCommandArgs",
    "EdgeAgentSelfHealArgs",
    "EdgeAgentUpgradeArgs",
]
