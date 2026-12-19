"""Full Harness MCP stdio entrypoint (`python -m app.entrypoints.mcp_stdio`)."""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
import os

from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.mcp import (
    ALL_MCP_SCOPES,
    authenticate_mcp_bearer,
    create_harness_mcp_server,
    validate_mcp_scopes,
)
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.registry import AgentToolContext
from app.entrypoints.runtime_assembly import assemble_mcp_runtime, register_runtime_hooks
from app.models import Device, Workspace
from app.platform.runtime.spend_fuse import get_spend_fuse_status

register_runtime_hooks()


async def _build_context_in_session(
    session: AsyncSession,
    *,
    workspace_id: int | None,
    bearer_token: str | None,
    scopes: frozenset[str] | None,
    client_name: str,
) -> AgentToolContext:
    reg = ensure_plugins_bootstrapped()
    if bearer_token:
        principal = await authenticate_mcp_bearer(
            bearer_token,
            session=session,
            workspace_id_override=workspace_id,
            client_name=client_name,
        )
        eff_scopes = principal.scopes if scopes is None else (principal.scopes & scopes)
        ws = await session.get(Workspace, principal.workspace_id)
        ws_id = principal.workspace_id
        account_id = principal.account_id
        is_owner = principal.is_owner
        is_demo = principal.is_demo
        auth_method = principal.auth_method
    else:
        if workspace_id is not None:
            ws = await session.get(Workspace, int(workspace_id))
        else:
            ws = await session.scalar(
                select(Workspace)
                .where(Workspace.is_demo.is_(False), Workspace.is_eval.is_(False))
                .order_by(Workspace.id.asc())
                .limit(1)
            )
        if ws is None:
            raise RuntimeError("No target workspace found for MCP stdio server.")
        ws_id = ws.id
        account_id = ws.owner_account_id
        is_owner = True
        is_demo = bool(ws.is_demo)
        auth_method = "stdio"
        eff_scopes = ALL_MCP_SCOPES if scopes is None else frozenset(scopes)

    devices = (
        await session.scalars(
            select(Device).where(Device.workspace_id == ws_id, Device.revoked_at.is_(None))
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

    pack_id = resolve_pack_id_for_workspace(ws, registry=reg.packs) if ws is not None else "ai-engineering"
    pack = reg.packs.get(pack_id)
    return AgentToolContext(
        workspace_id=ws_id,
        is_owner=is_owner,
        account_id=account_id,
        auth_method=auth_method,
        channel="mcp",
        client_name=client_name,
        is_demo=is_demo,
        spend_fuse_tripped=bool(fuse.tripped),
        paired_devices=paired,
        device_capabilities=frozenset(caps),
        pack_id=pack_id,
        pack_contract=pack,
        mcp_scopes=eff_scopes,
    )


async def create_stdio_harness_server(
    *,
    workspace_id: int | None = None,
    bearer_token: str | None = None,
    scopes: frozenset[str] | None = None,
    client_name: str = "claude-code-stdio",
    session: AsyncSession | None = None,
) -> Server:
    """Create the full Wave-5 stdio MCP Server wired with domain coach & plugins."""
    assemble_mcp_runtime()

    env_ws = workspace_id
    if env_ws is None and os.environ.get("INTERVIEWBUDDY_WORKSPACE_ID", "").isdigit():
        env_ws = int(os.environ["INTERVIEWBUDDY_WORKSPACE_ID"])

    if session is not None:
        ctx = await _build_context_in_session(
            session,
            workspace_id=env_ws,
            bearer_token=bearer_token,
            scopes=scopes,
            client_name=client_name,
        )
        return create_harness_mcp_server(context=ctx, session=session)

    from app import db

    async with db.SessionLocal() as own_session, own_session.begin():
        ctx = await _build_context_in_session(
            own_session,
            workspace_id=env_ws,
            bearer_token=bearer_token,
            scopes=scopes,
            client_name=client_name,
        )
    return create_harness_mcp_server(context=ctx, session=None)


async def run_harness_stdio_server(
    *,
    workspace_id: int | None = None,
    bearer_token: str | None = None,
    scopes: frozenset[str] | None = None,
    client_name: str = "claude-code-stdio",
) -> None:
    """Serve the full InterviewBuddy harness over standard I/O."""
    server = await create_stdio_harness_server(
        workspace_id=workspace_id,
        bearer_token=bearer_token,
        scopes=scopes,
        client_name=client_name,
    )
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="InterviewBuddy Harness MCP stdio server")
    parser.add_argument("--workspace-id", type=int, default=None, help="Target workspace ID")
    parser.add_argument("--token-env", default="INTERVIEWBUDDY_MCP_TOKEN", help="Env var holding ib_mcp_ token")
    parser.add_argument("--scopes", nargs="*", default=None, help="Optional scope cap (mcp:read mcp:propose mcp:coach)")
    parser.add_argument("--client-name", default="claude-code-stdio", help="Caller client identifier")
    args = parser.parse_args(list(argv) if argv is not None else None)

    parsed_scopes = frozenset(validate_mcp_scopes(args.scopes)) if args.scopes else None
    bearer = os.environ.get(args.token_env, "").strip() or None
    asyncio.run(
        run_harness_stdio_server(
            workspace_id=args.workspace_id,
            bearer_token=bearer,
            scopes=parsed_scopes,
            client_name=args.client_name,
        )
    )


if __name__ == "__main__":  # pragma: no cover
    main()
