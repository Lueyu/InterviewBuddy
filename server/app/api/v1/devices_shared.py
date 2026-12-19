"""Shared auth/workspace dependencies, origin helper, and Pydantic schemas for Devices API."""
from __future__ import annotations

import sys
from typing import Any, Literal

from fastapi import Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace, require_auth
from app.config import get_settings
from app.db import get_session
from app.domains.devices.service import authenticate_device_token, is_device_token
from app.domains.devices.task_kinds import DeviceTaskKind
from app.domains.devices.ws_hub import ApprovalDecision, ApprovalTier, RpcMethod
from app.models import Workspace
from app.models.device import Device


def _parent_attr(name: str, default: Any) -> Any:
    """Resolve an attribute on ``app.api.v1.devices`` at call time so monkeypatches propagate."""
    mod = sys.modules.get("app.api.v1.devices")
    return getattr(mod, name, default) if mod is not None else default


def _ensure_not_demo(ws: Workspace) -> None:
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"},
        )


def _extract_bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


async def _require_device(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
    *,
    required_scope: str | None = None,
) -> Device:
    token = _extract_bearer(authorization)
    auth_fn = _parent_attr("authenticate_device_token", authenticate_device_token)
    return await auth_fn(session, token, required_scope=required_scope)


async def _require_device_pull(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Device:
    return await _require_device(authorization, session, required_scope="tasks:pull")


async def _require_device_report(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Device:
    return await _require_device(authorization, session, required_scope="tasks:report")


async def _require_device_byok(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Device:
    return await _require_device(authorization, session, required_scope="byok:read")


async def _resolve_authored_workspace(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
    *,
    write: bool = False,
) -> Workspace:
    bearer = _extract_bearer(authorization)
    if is_device_token(bearer):
        scope_needed = "profile:write" if write else None
        auth_fn = _parent_attr("authenticate_device_token", authenticate_device_token)
        dev = await auth_fn(session, bearer, required_scope=scope_needed)
        if not write and not ({"profile:write", "tasks:pull"} & set(dev.scopes_json or ())):
            raise HTTPException(status_code=403, detail={"code": "DEVICE_SCOPE_REQUIRED"})
        ws = await session.get(Workspace, dev.workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        if write:
            _ensure_not_demo(ws)
        return ws
    principal = await require_auth(request=request, authorization=authorization, x_api_token=x_api_token)
    ws = await get_workspace(request=request, session=session, _auth=principal, x_workspace=x_workspace)
    if write:
        _ensure_not_demo(ws)
    return ws


async def _authored_read_ws(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Workspace:
    return await _resolve_authored_workspace(
        request, authorization=authorization, x_api_token=x_api_token, x_workspace=x_workspace, session=session, write=False
    )


async def _authored_write_ws(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> Workspace:
    return await _resolve_authored_workspace(
        request, authorization=authorization, x_api_token=x_api_token, x_workspace=x_workspace, session=session, write=True
    )


def _resolve_server_origin(request: Request) -> str:
    configured = (get_settings().auth_public_origin or "").strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


class StartPairBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    byok_sync_consented: bool = False


class CompletePairBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=6, max_length=12)
    device_name: str = Field(default="Local Device", min_length=1, max_length=120)
    client_type: Literal["cli", "extension"] = "cli"
    capabilities: list[str] = Field(default_factory=list, max_length=32)
    repos: list[dict[str, Any]] = Field(default_factory=list, max_length=100)


class ByokConsentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consented: bool


class CreateTaskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: DeviceTaskKind
    params: dict[str, Any] = Field(default_factory=dict)
    device_id: int | None = Field(default=None, gt=0)


class TaskProgressBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=8, max_length=128)
    fencing_token: int = Field(ge=1)
    status: Literal["leased", "awaiting_local_approval", "awaiting_user_auth"] | None = None
    progress: dict[str, Any] | None = None


class TaskCompleteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=8, max_length=128)
    fencing_token: int = Field(ge=1)
    result: dict[str, Any] = Field(default_factory=dict)


class TaskFailBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=8, max_length=128)
    fencing_token: int = Field(ge=1)
    error_message: str = Field(default="Task failed", max_length=2000)


class TaskRejectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: str = Field(min_length=8, max_length=128)
    fencing_token: int = Field(ge=1)
    reason: str = Field(default="Rejected by local device policy", max_length=2000)


class DeviceHeartbeatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capabilities: list[str] | None = Field(default=None, max_length=32)
    repos: list[dict[str, Any]] | None = Field(default=None, max_length=100)


class AuthoredPutBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(max_length=512_000)
    base_version: int | None = Field(default=None, ge=0)


class ApprovalDecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: ApprovalDecision


class PatchDevicePluginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    workspace_scope: str | None = Field(default=None, max_length=300)
    approval_tier: ApprovalTier | None = None


class DispatchEdgeRpcBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: RpcMethod
    params: dict[str, Any] = Field(default_factory=dict)
    device_id: int | None = Field(default=None, gt=0)
    timeout_ms: int | None = Field(default=None, ge=50, le=120_000)


class CloudSourcePolicyPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_cloud_source_transfer: bool
