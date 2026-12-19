"""Declarative Tier-A CapabilityPlugin registration for Devices & DeviceTask mailbox (`DEVICES_PLUGIN`)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, OpSpec, ResourceKind, RuntimeCapabilities, WorkflowSpec
from app.ai.packs import require_pack_capability
from app.domains.devices.service import (
    cancel_device_task,
    enqueue_device_task,
    get_device_task,
    list_device_tasks,
)
from app.domains.devices.task_kinds import (
    DeviceTaskKind,
    required_capability_for_device_task,
    required_capability_for_device_task_payload,
    validate_task_params,
)
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.devices.ws_protocol import local_action_required_error
from app.models import Workspace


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
    return int(ctx.workspace_id)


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
    req_cap = required_capability_for_device_task(args.kind, clean_params)
    if req_cap is not None:
        ws = await session.get(Workspace, _ws_id(ctx))
        if ws is not None:
            require_pack_capability(ws, req_cap)
    task = await enqueue_device_task(
        session,
        workspace_id=_ws_id(ctx),
        account_id=getattr(ctx, "account_id", None),
        kind=args.kind,
        params=clean_params,
        device_id=args.device_id,
    )
    return {
        "ok": False,
        "status": str(task.status or "queued"),
        "pending_execution": True,
        "queued": True,
        "dispatched_to_device": False,
        "task_id": task.id,
        "kind": task.kind,
        "device_id": task.device_id,
        "summary": f"已排队设备任务 {task.kind}（{task.id}），尚未在本机执行完成",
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
    return local_action_required_error()


async def edge_agent_upgrade_wf(_session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return local_action_required_error()


async def edge_agent_repair_wf(_session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return local_action_required_error()


async def edge_agent_run_command_wf(_session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return local_action_required_error()


async def edge_agent_deep_research_wf(_session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return local_action_required_error()


DEVICES_PLUGIN = CapabilityPlugin(
    id="devices",
    description="Paired local device registry, 9-kind DeviceTask mailbox, and read-only local device diagnostics.",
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
                    required_pack_capability=required_capability_for_device_task_payload,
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
            description="本地设备只读诊断；维护、升级与深度研究须由用户在本机终端主动发起。",
            required_pack_capability="repo_scan",
            actions={
                "diagnose": OpSpec(
                    name="diagnose",
                    args_model=EdgeAgentDiagnoseArgs,
                    risk="T0",
                    handler=edge_agent_diagnose_wf,
                    ui_navigate="/settings?tab=devices",
                    description="只读采集本地边缘守护进程状态、代码指纹漂移、日志尾部、索引健康与仓库查找诊断快照。",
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
