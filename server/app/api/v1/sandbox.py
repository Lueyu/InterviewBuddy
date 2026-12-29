"""Server sandbox boundary API: server never probes or executes local Docker; delegates to paired device."""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace, require_auth
from app.config import get_settings
from app.db import get_session
from app.domains.devices.service import enqueue_device_task
from app.domains.devices.task_kinds import DeviceTaskKind
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.models import Exam, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.runtime.capabilities import resolve_runtime_capabilities

router = APIRouter()

_SANDBOX_SECURITY_FLAGS: tuple[str, ...] = (
    "--network=none",
    "--read-only",
    "--pids-limit=32",
    "--memory=128m",
    "--memory-swap=128m",
    "--cpus=0.5",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--user=65534:65534",
    "--tmpfs=/tmp:rw,noexec,nosuid,size=16m",
    "--label=interviewbuddy.sandbox=true",
)


class CodeTestCaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="case", max_length=120)
    input_code: str = Field(default="", max_length=16_000)
    stdin: str | None = Field(default=None, max_length=16_000)
    expected_stdout: str | None = Field(default=None, max_length=16_000)
    assert_expr: str | None = Field(default=None, max_length=4_000)


class RunExamCodeReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64_000)
    language: Literal["python"] = "python"
    stdin: str | None = Field(default=None, max_length=16_000)
    test_cases: list[CodeTestCaseIn] | None = Field(default=None, max_length=20)
    timeout_seconds: float | None = Field(default=None, ge=0.5, le=15.0)
    queue_if_offline: bool = False
    device_id: int | None = Field(default=None, gt=0)


class SandboxVerifyReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: Literal["snippet_verify", "readonly_unittest"]
    language: Literal["python"] = "python"
    code: str = Field(min_length=1, max_length=128_000)
    test_cases: list[CodeTestCaseIn] = Field(default_factory=list, max_length=20)
    read_only_files: dict[str, str] | None = None
    timeout_seconds: float | None = Field(default=None, ge=0.5, le=15.0)
    stdin: str | None = Field(default=None, max_length=16_000)
    queue_if_offline: bool = False
    device_id: int | None = Field(default=None, gt=0)


def _is_coding_question(eq: Any) -> bool:
    snap = getattr(eq, "frozen_snapshot", None) or getattr(eq, "creation_snapshot", None) or {}
    q = getattr(eq, "question", None)
    fmt = snap.get("answer_format") or snap.get("qtype") or (getattr(q, "qtype", "") if q is not None else "")
    return fmt in ("code", "coding")


def _validate_read_only_files(files: dict[str, str] | None) -> str | None:
    if not files:
        return None
    if len(files) > 16:
        return "Too many read_only_files (max 16)"
    for rel_path in files:
        if not rel_path or "\x00" in rel_path or "\\" in rel_path or rel_path.startswith("/"):
            return f"Invalid read-only file path: {rel_path!r}"
        parts = PurePosixPath(rel_path).parts
        if not parts or any(p in ("", ".", "..") or ":" in p for p in parts):
            return f"Path traversal rejected: {rel_path!r}"
    return None


def _device_required_response(message: str) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={
            "ok": False,
            "code": "DEVICE_REQUIRED",
            "device_required": True,
            "server_exec": False,
            "message": message,
            "ui_navigate": "/settings?tab=devices",
        },
    )


def _device_offline_response(message: str) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={
            "ok": False,
            "code": "DEVICE_OFFLINE",
            "device_required": True,
            "device_offline": True,
            "queue_supported": True,
            "server_exec": False,
            "message": message,
            "ui_navigate": "/settings?tab=devices",
        },
    )


class _CaseResult(BaseModel):
    model_config = ConfigDict(strict=True)
    name: str
    passed: bool
    stdout: str | None = None
    stderr: str | None = None
    error: str | None = None


class _ExecutionResult(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    ok: bool
    status: Literal["passed", "failed", "no_test_cases", "timeout", "resource_exceeded",
                    "security_blocked", "unavailable", "error"]
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: float = Field(ge=0)
    passed_count: int = Field(ge=0)
    total_count: int = Field(ge=0)
    cleaned_up: bool
    test_results: list[_CaseResult]


def _unknown_result() -> JSONResponse:
    return JSONResponse(status_code=502, content={
        "ok": False, "status": "unknown", "code": "EXECUTION_UNCONFIRMED", "server_exec": False,
        "message": "未收到设备的完整执行结果，代码可能已经运行。请先检查本机记录，系统不会自动重试。",
    })


async def _dispatch_sandbox_verify_task(
    session: AsyncSession,
    *,
    ws: Workspace,
    principal: AuthenticatedPrincipal,
    params: dict[str, Any],
    req: RunExamCodeReq | SandboxVerifyReq,
) -> JSONResponse:
    caps = await resolve_runtime_capabilities(
        session, workspace_id=ws.id, account_id=principal.account_id, is_demo=bool(ws.is_demo),
    )
    if ws.is_demo or not caps.paired_devices:
        return _device_required_response("请在个人空间配对本地设备，在已授权的电脑上运行代码。")
    if req.device_id is None and len(caps.paired_devices) != 1:
        return JSONResponse(status_code=409, content={
            "ok": False, "code": "DEVICE_SELECTION_REQUIRED",
            "message": "已配对多台设备，请选择运行代码的电脑。",
        })
    device_id = req.device_id or int(caps.paired_devices[0])
    if str(device_id) not in caps.paired_devices:
        return _device_required_response("所选设备不属于当前空间或配对已解除。")
    # Only send user-provided snippet inputs. Exam identifiers stay in the API.
    purpose = getattr(req, "purpose", None) or params.get("purpose") or "snippet_verify"
    params = {
        "purpose": purpose,
        **{key: params[key] for key in ("language", "code", "test_cases", "timeout_seconds", "stdin", "read_only_files")
           if key in params},
    }
    hub = get_edge_ws_hub()
    if hub.is_connected(device_id):
        rpc = await hub.dispatch_rpc(
            workspace_id=ws.id, device_id=device_id, method="sandbox_run",
            params={"task_kind": "sandbox.verify_code", **params}, timeout_ms=30_000,
        )
        if not rpc.get("ok"):
            if rpc.get("error_code") in {"USER_DENIED_LOCAL_READ", "DAEMON_UPGRADE_REQUIRED",
                                        "LOCAL_ACTION_REQUIRED", "LOCAL_POLICY_DENIED"}:
                return JSONResponse(status_code=409, content={
                    "ok": False, "code": rpc["error_code"], "message": "设备未批准运行，请检查本机授权与版本。",
                })
            return _unknown_result()
        try:
            result = _ExecutionResult.model_validate(rpc.get("result"))
        except ValidationError:
            return _unknown_result()
        case_count = len(params.get("test_cases") or ())
        if not case_count and not result.test_results:
            # The CLI counts one plain process exit as a test. It proves no assertions.
            if result.status == "passed":
                result.status = "no_test_cases"
            result.passed_count = result.total_count = 0
        if ((result.status == "no_test_cases" and (case_count or result.test_results))
                or result.passed_count > result.total_count
                or result.ok != (result.status in {"passed", "no_test_cases"})
                or (result.status == "passed" and (
                    not case_count or result.total_count != case_count or result.total_count != result.passed_count
                    or len(result.test_results) != result.total_count
                    or not all(t.passed for t in result.test_results)
                ))):
            return _unknown_result()
        return JSONResponse(content={
            **result.model_dump(), "transport": "wss", "server_exec": False, "device_id": device_id,
        })
    if not req.queue_if_offline:
        return _device_offline_response("设备未连接，请先在电脑上启动 interviewbuddy daemon start。未排队。")
    task = await enqueue_device_task(
        session, workspace_id=ws.id, account_id=principal.account_id, device_id=device_id,
        kind=DeviceTaskKind.SANDBOX_VERIFY_CODE, params=params,
    )
    await session.commit()
    return JSONResponse(status_code=202, content={
        "ok": False, "pending_execution": True, "dispatched": False, "queued": True,
        "device_offline": True, "status": task.status, "task_id": task.id, "kind": task.kind,
        "device_id": task.device_id, "status_url": f"/api/v1/devices/tasks/{task.id}",
        "transport": "device_mailbox", "server_exec": False,
    })


@router.get("/sandbox/status")
async def get_sandbox_status(
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Report server sandbox capabilities without probing local Docker on the server."""
    require_pack_capability(ws, "sandbox")
    caps = await resolve_runtime_capabilities(
        session,
        workspace_id=ws.id,
        account_id=principal.account_id,
        is_demo=bool(ws.is_demo),
    )
    hub = get_edge_ws_hub()
    connected = [device for device in caps.paired_devices if hub.is_connected(int(device))]
    if caps.devices:
        connected_set = set(connected)
        device_docker = any(
            str(dev.get("id")) in connected_set and "docker" in (dev.get("capabilities") or ())
            for dev in caps.devices
        )
    else:
        device_docker = bool(connected and "docker" in caps.device_capabilities)
    return {
        "enabled": False,
        "server_exec": False,
        "device_required": True,
        "paired_devices": list(caps.paired_devices),
        "online_devices": connected,
        "docker_available": device_docker,
        "transport": "wss" if connected else "device_mailbox" if caps.paired_devices else "device_required",
        "server_version": None,
        "image": get_settings().sandbox_docker_image,
        "image_available": False,
        "warm_pool_size": 0,
        "pool_ready": 0,
        "security_flags": list(_SANDBOX_SECURITY_FLAGS),
    }


@router.post("/exams/{exam_id}/questions/{order_no}/run-code")
async def run_exam_question_code(
    exam_id: int,
    order_no: int,
    req: RunExamCodeReq,
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Validate exam ownership before dispatching to the chosen local device."""
    require_pack_capability(ws, "code_ide")
    exam = (
        await session.execute(select(Exam).where(Exam.id == exam_id, Exam.workspace_id == ws.id))
    ).scalar_one_or_none()
    if exam is None:
        raise HTTPException(status_code=404, detail="exam not found")
    if exam.status == Exam.STATUS_CREATED:
        raise HTTPException(
            status_code=409,
            detail="考试尚未开始，请先点击开始考试后再运行代码。",
        )

    eq = next((q for q in exam.questions if q.order_no == order_no), None)
    if eq is None:
        raise HTTPException(status_code=404, detail="question not found in exam")

    if not _is_coding_question(eq):
        raise HTTPException(
            status_code=400,
            detail="Only coding questions support sandbox code execution",
        )

    params = {
        "language": req.language,
        "code": req.code,
        "test_cases": [tc.model_dump(mode="json") for tc in (req.test_cases or ())],
        "timeout_seconds": req.timeout_seconds,
        "stdin": req.stdin,
    }
    return await _dispatch_sandbox_verify_task(
        session, ws=ws, principal=principal, params=params, req=req
    )


@router.post("/sandbox/verify")
async def verify_code_sandbox(
    req: SandboxVerifyReq,
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> Any:
    """Validate path safety and enforce DEVICE_REQUIRED boundary on server sandbox verification."""
    require_pack_capability(ws, "sandbox")
    block_reason = _validate_read_only_files(req.read_only_files)
    if block_reason is not None:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "status": "security_blocked",
                "stderr": block_reason,
                "cleaned_up": True,
                "passed_count": 0,
                "total_count": len(req.test_cases),
                "test_results": [],
                "docker_args_audit": list(_SANDBOX_SECURITY_FLAGS),
            },
        )

    params = {
        "language": req.language,
        "code": req.code,
        "test_cases": [tc.model_dump(mode="json") for tc in req.test_cases],
        "read_only_files": req.read_only_files,
        "timeout_seconds": req.timeout_seconds,
        "stdin": req.stdin,
    }
    return await _dispatch_sandbox_verify_task(
        session, ws=ws, principal=principal, params=params, req=req
    )
