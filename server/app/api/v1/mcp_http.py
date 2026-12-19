"""FastAPI router for H1 MCP Token CRUD (`/api/v1/mcp/tokens`) and Streamable HTTP `/mcp`."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any
import weakref

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Receive, Scope, Send

from app.ai.harness.mcp import (
    MCP_SCOPE_READ,
    McpAuthenticatedPrincipal,
    authenticate_mcp_bearer,
    create_harness_mcp_server,
    issue_mcp_token,
    list_mcp_tokens,
    revoke_mcp_token,
    validate_mcp_scopes,
)
from app.ai.harness.mcp.gateway import McpUnauthorizedError
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.registry import AgentToolContext
from app.api.deps import get_session, get_workspace, require_auth, resolve_principal_workspace_stmt
from app.domains.study.mcp_coach import ensure_mcp_coach_registered
from app.models import Device, LocalCredential, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.runtime.spend_fuse import get_spend_fuse_status

router = APIRouter(tags=["mcp"])


class McpTokenCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scopes: list[str] = Field(default_factory=lambda: ["mcp:read"], min_length=1, max_length=6)
    label: str | None = Field(default=None, max_length=120)
    ttl_days: int = Field(default=90, ge=1, le=3650)


async def _require_writable_workspace(
    request: Request,
    x_workspace: str | None = Header(default=None),
    auth: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> Workspace:
    req_slug = (x_workspace or "").strip() or None
    if req_slug == "demo":
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READ_ONLY", "message": "Demo workspace cannot manage MCP tokens."},
        )
    ws = (await session.execute(resolve_principal_workspace_stmt(auth, req_slug))).scalar_one_or_none()
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "WORKSPACE_NOT_FOUND", "message": "Workspace not found."})
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READ_ONLY", "message": "Demo workspace cannot manage MCP tokens."},
        )
    request.state.workspace_id = ws.id
    return ws


def _serialize_token_row(row: LocalCredential) -> dict[str, Any]:
    return {
        "id": row.id,
        "workspace_id": row.workspace_id,
        "account_id": row.account_id,
        "label": row.label,
        "scopes": list(row.scopes_json or ()),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
    }


@router.post("/api/v1/mcp/tokens", status_code=201)
async def create_mcp_token_endpoint(
    payload: McpTokenCreateRequest,
    auth: AuthenticatedPrincipal = Depends(require_auth),
    ws: Workspace = Depends(_require_writable_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        scopes = validate_mcp_scopes(payload.scopes)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_MCP_SCOPES", "message": str(exc)}) from exc

    if set(scopes) - {"mcp:read"}:
        raise HTTPException(409, detail={"code": "FEATURE_FROZEN", "message": "MCP currently supports read-only access."})

    account_id = auth.account_id
    if account_id is None and auth.auth_method == "pat":
        cred_row = await session.get(LocalCredential, auth.credential_id)
        account_id = getattr(cred_row, "account_id", None) if cred_row is not None else None
    if account_id is None:
        account_id = ws.owner_account_id

    raw_token, row = await issue_mcp_token(
        session,
        workspace_id=ws.id,
        account_id=account_id,
        scopes=scopes,
        label=payload.label,
        ttl_days=payload.ttl_days,
    )
    await session.commit()
    return {
        **_serialize_token_row(row),
        "token": raw_token,
        "token_prefix": raw_token[:14],
    }


@router.get("/api/v1/mcp/tokens")
async def list_mcp_tokens_endpoint(
    _auth: AuthenticatedPrincipal = Depends(require_auth),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    rows = await list_mcp_tokens(session, workspace_id=ws.id)
    return {"items": [_serialize_token_row(r) for r in rows]}


@router.post("/api/v1/mcp/tokens/{token_id}/revoke")
async def revoke_mcp_token_endpoint(
    token_id: str,
    auth: AuthenticatedPrincipal = Depends(require_auth),
    ws: Workspace = Depends(_require_writable_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    account_id = auth.account_id
    if account_id is None and auth.auth_method == "pat":
        cred_row = await session.get(LocalCredential, auth.credential_id)
        account_id = getattr(cred_row, "account_id", None) if cred_row is not None else None
    is_owner = auth.is_owner
    row = await revoke_mcp_token(
        session,
        token_id=token_id,
        workspace_id=ws.id,
        account_id=account_id,
        is_owner=is_owner,
    )
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "MCP_TOKEN_NOT_FOUND", "message": "MCP token not found."})
    await session.commit()
    return {"ok": True, **_serialize_token_row(row)}


async def _resolve_http_mcp_context(server: Server, session: AsyncSession) -> AgentToolContext:
    req = server.request_context.request
    principal: McpAuthenticatedPrincipal | None = (
        req.scope.get("mcp_principal") if req is not None else None
    )
    if principal is None or not (
        isinstance(principal.workspace_id, int)
        and not isinstance(principal.workspace_id, bool)
        and principal.workspace_id > 0
    ):
        raise McpUnauthorizedError("Unauthenticated MCP HTTP request")
    narrowed_scopes = (
        frozenset(principal.scopes) & {MCP_SCOPE_READ}
        if principal.scopes is not None
        else frozenset()
    )
    if not narrowed_scopes:
        raise McpUnauthorizedError("MCP token lacks required read-only scope `mcp:read`.", error_code="MCP_SCOPE_DENIED")

    reg = ensure_plugins_bootstrapped()
    ws = await session.get(Workspace, principal.workspace_id)
    devices = (
        await session.scalars(
            select(Device).where(Device.workspace_id == principal.workspace_id, Device.revoked_at.is_(None))
        )
    ).all()
    paired = tuple(d.name for d in devices)
    caps: set[str] = set()
    for dev in devices:
        if isinstance(dev.capabilities_json, list):
            caps.update(str(x) for x in dev.capabilities_json)
        elif isinstance(dev.capabilities_json, dict):
            caps.update(str(k) for k, v in dev.capabilities_json.items() if v)

    fuse = await get_spend_fuse_status(session)
    from app.ai.packs import resolve_pack_id_for_workspace

    pack_id = (
        resolve_pack_id_for_workspace(ws, registry=reg.packs)
        if ws is not None
        else (principal.pack_id or "ai-engineering")
    )
    pack = reg.packs.get(pack_id)
    return AgentToolContext(
        workspace_id=principal.workspace_id,
        is_owner=principal.is_owner,
        account_id=principal.account_id,
        auth_method=principal.auth_method,
        channel="mcp",
        client_name=principal.client_name,
        is_demo=bool(ws.is_demo) if ws is not None else principal.is_demo,
        spend_fuse_tripped=bool(fuse.tripped),
        paired_devices=paired,
        device_capabilities=frozenset(caps),
        pack_id=pack_id,
        pack_contract=pack,
        mcp_scopes=narrowed_scopes,
    )


def _extract_bearer_token(request: Request) -> str | None:
    auth_hdr = request.headers.get("Authorization") or ""
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    x_tok = request.headers.get("X-API-Token")
    return x_tok.strip() if x_tok else None


@dataclass
class _LoopManagerState:
    manager: StreamableHTTPSessionManager
    task: asyncio.Task[None] | None = None
    stop_event: asyncio.Event | None = None


_LOOP_MANAGERS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _LoopManagerState] = (
    weakref.WeakKeyDictionary()
)
_LOOP_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


async def _ensure_streamable_manager() -> StreamableHTTPSessionManager:
    ensure_plugins_bootstrapped()
    ensure_mcp_coach_registered()
    loop = asyncio.get_running_loop()
    state = _LOOP_MANAGERS.get(loop)
    if state is not None and state.task is not None and not state.task.done():
        return state.manager

    lock = _LOOP_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _LOOP_LOCKS[loop] = lock

    async with lock:
        state = _LOOP_MANAGERS.get(loop)
        if state is not None and state.task is not None and not state.task.done():
            return state.manager

        mcp_server = create_harness_mcp_server(context=_resolve_http_mcp_context, session=None)
        mgr = StreamableHTTPSessionManager(
            mcp_server,
            stateless=True,
            json_response=True,
            security_settings=None,
        )
        ready = asyncio.Event()
        stop_event = asyncio.Event()

        async def _runner() -> None:
            try:
                async with mgr.run():
                    ready.set()
                    try:
                        await stop_event.wait()
                    except asyncio.CancelledError:
                        pass
            finally:
                ready.set()

        task = loop.create_task(_runner(), name="interviewbuddy-mcp-streamable-http")
        await ready.wait()
        _LOOP_MANAGERS[loop] = _LoopManagerState(manager=mgr, task=task, stop_event=stop_event)
        return mgr


async def shutdown_mcp_http_managers() -> None:
    """Gracefully stop StreamableHTTPSessionManager background task on active event loop."""
    loop = asyncio.get_running_loop()
    state = _LOOP_MANAGERS.pop(loop, None)
    if state is None:
        return
    if state.stop_event is not None:
        state.stop_event.set()
    if state.task is not None and not state.task.done():
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(state.task, timeout=2.0)


@asynccontextmanager
async def mcp_lifespan(_app: Any = None) -> AsyncIterator[None]:
    """Optional FastAPI lifespan hook for Streamable HTTP MCP."""
    await _ensure_streamable_manager()
    try:
        yield
    finally:
        await shutdown_mcp_http_managers()


class _StreamableAsgiResponse(Response):
    """Bridge FastAPI APIRoute directly into MCP's StreamableHTTPSessionManager ASGI handler."""

    def __init__(self, manager: StreamableHTTPSessionManager, scope: Scope, receive: Receive) -> None:
        self._manager = manager
        self._scope = scope
        self._receive = receive
        self.background = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._manager.handle_request(self._scope, self._receive, send)


@router.api_route("/mcp", methods=["GET", "POST", "DELETE"])
async def mcp_streamable_http_endpoint(request: Request) -> Response:
    """Streamable HTTP MCP endpoint protected by Bearer `ib_mcp_` / PAT auth."""
    raw_token = _extract_bearer_token(request)
    client_name = (
        request.headers.get("X-MCP-Client")
        or request.headers.get("User-Agent")
        or "streamable-http"
    )
    ws_hdr = request.headers.get("X-Workspace-Id")
    ws_override: int | None = None
    if ws_hdr is not None and ws_hdr.strip():
        clean_ws = ws_hdr.strip()
        if not clean_ws.isdigit() or int(clean_ws) <= 0:
            return JSONResponse(
                status_code=400,
                content={
                    "detail": {
                        "code": "INVALID_WORKSPACE_HEADER",
                        "message": "X-Workspace-Id must be a positive integer.",
                    }
                },
            )
        ws_override = int(clean_ws)
    try:
        principal = await authenticate_mcp_bearer(
            raw_token,
            workspace_id_override=ws_override,
            client_name=client_name,
        )
    except HTTPException as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers or {},
        )

    request.scope["mcp_principal"] = principal
    if request.method == "GET":
        return JSONResponse(
            status_code=405,
            content={"detail": {"code": "METHOD_NOT_ALLOWED", "message": "Stateless MCP endpoint does not open standalone GET SSE streams."}},
            headers={"Allow": "POST, DELETE"},
        )
    mgr = await _ensure_streamable_manager()
    return _StreamableAsgiResponse(mgr, request.scope, request.receive)
