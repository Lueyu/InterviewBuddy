"""Standard MCP Server exposing InterviewBuddy's 5 read-only evidence tools (R3, zero domain imports)."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
import inspect
import json
import os
from typing import TYPE_CHECKING, Any, Union

from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
import mcp.types as mcp_types
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.mcp.auth import MCP_SCOPE_READ
from app.ai.harness.mcp.gateway import (
    MCP_EVIDENCE_TOOL_NAMES,
    McpPermissionGateway,
    McpUnauthorizedError,
    effective_mcp_scopes,
)

if TYPE_CHECKING:
    from app.ai.harness.tools.registry import AgentToolContext, StrictToolArgs

ToolExecFn = Callable[[AsyncSession, "AgentToolContext", Any], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class McpEvidenceToolBinding:
    name: str
    description: str
    args_model: type[StrictToolArgs] | None
    handler: ToolExecFn
    input_schema: dict[str, Any] | None = None


_REGISTERED_BINDINGS: dict[str, McpEvidenceToolBinding] = {}

_FALLBACK_DESCRIPTIONS: dict[str, str] = {
    "search_bank": (
        "Search workspace question bank, interview sets, and study notes with Hybrid RAG + Rerank. "
        "For multi-entity comparisons or cross-document compound questions, split into 2-3 concise sub-queries and call search_bank in parallel."
    ),
    "read_note": "Read full or paginated Markdown content of a workspace StudyNote by note_id.",
    "search_code": "Search workspace project repository or verified analysis snapshot for code evidence.",
    "read_file_lines": "Read a bounded 1-based line window (<=150 lines) of a safe project source file.",
    "get_user_memory": "Retrieve confirmed ACTIVE user memories ranked by relevance and time decay.",
}


def register_mcp_evidence_handlers(
    bindings: Mapping[str, McpEvidenceToolBinding | ToolExecFn],
) -> None:
    """Register domain handlers for the 5 MCP evidence tools without `app.ai.* -> app.domains.*` imports."""
    for name, entry in bindings.items():
        if name not in MCP_EVIDENCE_TOOL_NAMES:
            continue
        if isinstance(entry, McpEvidenceToolBinding):
            _REGISTERED_BINDINGS[name] = entry
        elif callable(entry):
            _REGISTERED_BINDINGS[name] = McpEvidenceToolBinding(
                name=name,
                description=_FALLBACK_DESCRIPTIONS.get(name, name),
                args_model=None,
                handler=entry,
            )


def _clean_json_schema(args_model: type[StrictToolArgs]) -> dict[str, Any]:
    raw_schema = args_model.model_json_schema()
    raw_schema.pop("title", None)
    for prop in (raw_schema.get("properties") or {}).values():
        if isinstance(prop, dict):
            prop.pop("title", None)
    return raw_schema


def _optional_int(val: Any) -> int | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _extract_stdio_context(server: Server[Any] | None = None) -> AgentToolContext | None:
    from app.ai.harness.tools.registry import AgentToolContext

    meta_dict: dict[str, Any] = {}
    if server is not None:
        try:
            req_ctx = server.request_context
            raw_meta = getattr(req_ctx, "meta", None)
            if raw_meta is not None:
                if hasattr(raw_meta, "model_dump"):
                    meta_dict = dict(raw_meta.model_dump() or {})
                elif isinstance(raw_meta, Mapping):
                    meta_dict = dict(raw_meta)
        except LookupError:
            meta_dict = {}

    ws_id = _optional_int(meta_dict.get("workspace_id"))
    if ws_id is None:
        ws_id = _optional_int(os.environ.get("INTERVIEWBUDDY_MCP_WORKSPACE_ID") or os.environ.get("CAREERPILOT_MCP_WORKSPACE_ID"))
    if ws_id is None or ws_id <= 0:
        return None
    proj_id = _optional_int(meta_dict.get("project_id"))
    if proj_id is None:
        proj_id = _optional_int(os.environ.get("INTERVIEWBUDDY_MCP_PROJECT_ID") or os.environ.get("CAREERPILOT_MCP_PROJECT_ID"))
    sess_id = _optional_int(meta_dict.get("session_id"))
    if sess_id is None:
        sess_id = _optional_int(os.environ.get("INTERVIEWBUDDY_MCP_SESSION_ID") or os.environ.get("CAREERPILOT_MCP_SESSION_ID"))

    raw_skills = meta_dict.get("skill_ids")
    skill_ids: tuple[int, ...] = ()
    if isinstance(raw_skills, (list, tuple)):
        skill_ids = tuple(int(x) for x in raw_skills if isinstance(x, int) and not isinstance(x, bool))

    return AgentToolContext(
        workspace_id=ws_id,
        session_id=sess_id,
        project_id=proj_id,
        skill_ids=skill_ids,
        tool_call_id=str(meta_dict.get("tool_call_id") or ""),
        channel="mcp",
        mcp_scopes=frozenset({MCP_SCOPE_READ}),
    )


def _structured_result(payload: dict[str, Any], *, is_error: bool = False) -> mcp_types.CallToolResult:
    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structuredContent=payload,
        isError=bool(is_error),
    )


def _resolve_bindings(
    tool_handlers: Mapping[str, McpEvidenceToolBinding | ToolExecFn] | None,
) -> dict[str, McpEvidenceToolBinding]:
    merged: dict[str, McpEvidenceToolBinding] = dict(_REGISTERED_BINDINGS)
    if tool_handlers:
        for name, entry in tool_handlers.items():
            if name not in MCP_EVIDENCE_TOOL_NAMES:
                continue
            if isinstance(entry, McpEvidenceToolBinding):
                merged[name] = entry
            elif callable(entry):
                prev = merged.get(name)
                merged[name] = McpEvidenceToolBinding(
                    name=name,
                    description=prev.description if prev else _FALLBACK_DESCRIPTIONS.get(name, name),
                    args_model=prev.args_model if prev else None,
                    handler=entry,
                    input_schema=prev.input_schema if prev else None,
                )
    return merged


def create_mcp_evidence_server(
    *,
    session: AsyncSession | None = None,
    ctx: AgentToolContext | None = None,
    gateway: McpPermissionGateway | None = None,
    tool_handlers: Mapping[str, McpEvidenceToolBinding | ToolExecFn] | None = None,
) -> Server[Any]:
    """Create a standard `mcp.server.lowlevel.Server` bound to `(session, ctx)` or short-lived stdio sessions."""
    server: Server[Any] = Server("interviewbuddy-evidence")
    effective_gateway = gateway or McpPermissionGateway()

    @server.list_tools()
    async def _list_tools() -> list[mcp_types.Tool]:
        active_ctx = ctx if ctx is not None else _extract_stdio_context(server)
        if active_ctx is None or not (
            isinstance(active_ctx.workspace_id, int)
            and not isinstance(active_ctx.workspace_id, bool)
            and active_ctx.workspace_id > 0
        ):
            raise McpUnauthorizedError("MCP evidence server requires explicit authenticated workspace_id.")
        bindings = _resolve_bindings(tool_handlers)
        tools: list[mcp_types.Tool] = []
        for name in sorted(MCP_EVIDENCE_TOOL_NAMES):
            b = bindings.get(name)
            if b is not None and b.args_model is not None:
                schema = _clean_json_schema(b.args_model)
                desc = b.description
            elif b is not None and b.input_schema is not None:
                schema = dict(b.input_schema)
                desc = b.description
            else:
                schema = {"type": "object", "properties": {}}
                desc = _FALLBACK_DESCRIPTIONS.get(name, name)
            tools.append(mcp_types.Tool(name=name, description=desc, inputSchema=schema))
        return tools

    @server.call_tool(validate_input=False)
    async def _call_tool(tool_name: str, arguments: dict[str, Any] | None) -> mcp_types.CallToolResult:
        args_dict = dict(arguments or {})
        bindings = _resolve_bindings(tool_handlers)
        binding = bindings.get(tool_name)
        active_ctx = ctx if ctx is not None else _extract_stdio_context(server)
        if tool_name not in MCP_EVIDENCE_TOOL_NAMES:
            denied = effective_gateway.authorize_call(active_ctx, tool_name, args_dict)
            assert denied is not None
            return _structured_result(denied, is_error=True)
        if active_ctx is None:
            denied = effective_gateway.authorize_call(None, tool_name, args_dict)
            assert denied is not None
            return _structured_result(denied, is_error=True)
        if binding is None:
            return mcp_types.CallToolResult(
                content=[mcp_types.TextContent(type="text", text=f"No handler registered for {tool_name}")],
                isError=True,
            )

        owns_session = False
        active_session = session
        if active_session is None:
            from app.db import SessionLocal

            active_session = SessionLocal()
            owns_session = True

        try:
            gate_err = await effective_gateway.authorize_call_with_session(
                active_session, active_ctx, tool_name, args_dict,
            )
            if gate_err is not None:
                return _structured_result(gate_err)

            parsed_args: Any = args_dict
            if binding.args_model is not None:
                try:
                    parsed_args = binding.args_model.model_validate(args_dict)
                except ValidationError as exc:
                    formatted = [
                        {
                            "field": ".".join(str(p) for p in err.get("loc", ())) or "<root>",
                            "message": err.get("msg", "invalid"),
                            "type": err.get("type", ""),
                        }
                        for err in exc.errors()
                    ]
                    return _structured_result(
                        {
                            "ok": False,
                            "status": "error",
                            "error_code": "invalid_tool_arguments",
                            "tool": tool_name,
                            "errors": formatted[:6],
                            "recovery_hint": f"Fix the invalid fields in {tool_name} arguments and retry only if needed.",
                        }
                    )

            raw_out = await binding.handler(active_session, active_ctx, parsed_args)
            safe_out = effective_gateway.redact_output(raw_out, tool_name=tool_name)
            return _structured_result(safe_out)
        finally:
            if owns_session and active_session is not None:
                try:
                    await active_session.rollback()
                except Exception:
                    pass
                await active_session.close()

    return server


async def run_stdio_server(
    *,
    tool_handlers: Mapping[str, McpEvidenceToolBinding | ToolExecFn] | None = None,
) -> None:
    """Run the 5-tool MCP evidence server over stdio."""
    server = create_mcp_evidence_server(tool_handlers=tool_handlers)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


HarnessContextResolver = Callable[..., Union[Awaitable["AgentToolContext"], "AgentToolContext"]]
HarnessContextInput = Union["AgentToolContext", HarnessContextResolver, None]


def _validate_and_narrow_harness_ctx(resolved: Any) -> "AgentToolContext":
    from app.ai.harness.tools.registry import AgentToolContext

    if not isinstance(resolved, AgentToolContext):
        raise McpUnauthorizedError("MCP caller context resolver did not return an authenticated AgentToolContext.")
    ws_id = getattr(resolved, "workspace_id", None)
    if not (isinstance(ws_id, int) and not isinstance(ws_id, bool) and ws_id > 0):
        raise McpUnauthorizedError("MCP caller context requires a valid positive workspace_id.")
    narrowed = effective_mcp_scopes(resolved)
    if resolved.mcp_scopes != narrowed:
        return replace(resolved, mcp_scopes=narrowed)
    return resolved


async def _resolve_harness_context(
    server: Server,
    session: AsyncSession,
    context: HarnessContextInput,
) -> "AgentToolContext":
    from app.ai.harness.tools.registry import AgentToolContext

    if isinstance(context, AgentToolContext):
        return _validate_and_narrow_harness_ctx(context)
    if callable(context):
        sig = inspect.signature(context)
        if len(sig.parameters) >= 2:
            maybe = context(server, session)
        elif len(sig.parameters) == 1:
            maybe = context(server)
        else:
            maybe = context()
        resolved = await maybe if inspect.isawaitable(maybe) else maybe
        return _validate_and_narrow_harness_ctx(resolved)
    env_ctx = _extract_stdio_context(server)
    if env_ctx is not None:
        return _validate_and_narrow_harness_ctx(env_ctx)
    raise McpUnauthorizedError("MCP caller context requires explicit authenticated principal and positive workspace_id.")


def create_harness_mcp_server(
    *,
    name: str = "interviewbuddy-harness",
    context: HarnessContextInput = None,
    session: AsyncSession | None = None,
) -> Server:
    """Create full Wave-5 MCP Server backed 100% by HarnessRegistry & ToolsetComposer."""
    from mcp.server.lowlevel.helper_types import ReadResourceContents

    from app.ai.harness.mcp.prompts_bridge import get_prompt_for_context, list_prompts_for_context
    from app.ai.harness.mcp.resources_bridge import (
        list_resource_templates_for_context,
        list_resources_for_context,
        read_resource_for_context,
    )
    from app.ai.harness.mcp.tools_bridge import (
        execute_harness_mcp_tool,
        list_mcp_tools_for_context,
    )

    server = Server(name)

    @asynccontextmanager
    async def _session_and_ctx(*, write_tx: bool) -> AsyncIterator[tuple[AsyncSession, "AgentToolContext"]]:
        if session is not None:
            ctx = await _resolve_harness_context(server, session, context)
            yield session, ctx
            return

        from app import db

        async with db.SessionLocal() as own_session:
            try:
                ctx = await _resolve_harness_context(server, own_session, context)
                yield own_session, ctx
                if write_tx:
                    await own_session.commit()
                else:
                    await own_session.rollback()
            except Exception:
                await own_session.rollback()
                raise

    @server.list_tools()
    async def _list_tools() -> list[mcp_types.Tool]:
        async with _session_and_ctx(write_tx=False) as (_s, ctx):
            return list_mcp_tools_for_context(ctx)

    @server.call_tool(validate_input=False)
    async def _call_tool(tool_name: str, arguments: dict[str, Any] | None) -> mcp_types.CallToolResult:
        try:
            async with _session_and_ctx(write_tx=True) as (active_session, ctx):
                return await execute_harness_mcp_tool(
                    server,
                    active_session,
                    ctx,
                    name=tool_name,
                    arguments=arguments,
                )
        except PermissionError as exc:
            payload = (
                exc.to_payload()
                if isinstance(exc, McpUnauthorizedError)
                else {"ok": False, "status": "error", "error_code": "MCP_UNAUTHORIZED", "message": str(exc)}
            )
            return _structured_result(payload, is_error=True)

    @server.list_resources()
    async def _list_resources() -> list[mcp_types.Resource]:
        async with _session_and_ctx(write_tx=False) as (active_session, ctx):
            return await list_resources_for_context(active_session, ctx)

    @server.list_resource_templates()
    async def _list_resource_templates() -> list[mcp_types.ResourceTemplate]:
        return list_resource_templates_for_context()

    @server.read_resource()
    async def _read_resource(uri: Any) -> list[ReadResourceContents]:
        async with _session_and_ctx(write_tx=False) as (active_session, ctx):
            return await read_resource_for_context(active_session, ctx, str(uri))

    @server.list_prompts()
    async def _list_prompts() -> list[mcp_types.Prompt]:
        async with _session_and_ctx(write_tx=False) as (active_session, ctx):
            return await list_prompts_for_context(active_session, ctx)

    @server.get_prompt()
    async def _get_prompt(prompt_name: str, arguments: dict[str, str] | None) -> mcp_types.GetPromptResult:
        async with _session_and_ctx(write_tx=False) as (active_session, ctx):
            return await get_prompt_for_context(
                active_session,
                ctx,
                name=prompt_name,
                arguments=arguments,
            )

    return server

