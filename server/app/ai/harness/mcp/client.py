"""Standard MCP Client routing Gateway -> CircuitBreaker -> mcp.ClientSession (R3)."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import mcp.types as mcp_types
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.exceptions import McpError
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.mcp.gateway import (
    McpCircuitBreaker,
    McpPermissionGateway,
    is_transport_failure_payload,
)
from app.ai.harness.mcp.server import create_mcp_evidence_server
from app.platform.security.chat_secret_guard import scrub_chat_secrets

if TYPE_CHECKING:
    from app.ai.harness.tools.registry import AgentToolContext

_SERVER_ROOT = str(Path(__file__).resolve().parents[4])


def _read_mcp_settings() -> tuple[float, int, float]:
    try:
        from app.config import get_settings

        s = get_settings()
        timeout_s = float(getattr(s, "mcp_tool_timeout_seconds", 8.0))
        threshold = int(getattr(s, "mcp_circuit_failure_threshold", 3))
        recovery_s = float(getattr(s, "mcp_circuit_recovery_seconds", 30.0))
        return timeout_s, threshold, recovery_s
    except Exception:
        return 8.0, 3, 30.0


def _extract_text_content(res: mcp_types.CallToolResult) -> str:
    parts: list[str] = []
    for item in res.content or ():
        txt = getattr(item, "text", None)
        if isinstance(txt, str):
            parts.append(txt)
    return "\n".join(parts).strip()


def _parse_call_result(res: mcp_types.CallToolResult) -> dict[str, Any]:
    if isinstance(res.structuredContent, Mapping):
        return dict(res.structuredContent)
    raw_text = _extract_text_content(res)
    if not raw_text:
        raise ValueError("Empty MCP tool response")
    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        raise ValueError("MCP tool response must be a JSON object")
    return parsed


class McpEvidenceClient:
    """MCP Client with Permission Gateway, unified asyncio.timeout, and Circuit Breaker."""

    def __init__(
        self,
        *,
        gateway: McpPermissionGateway | None = None,
        circuit_breaker: McpCircuitBreaker | None = None,
        default_timeout_seconds: float | None = None,
    ) -> None:
        cfg_timeout, cfg_threshold, cfg_recovery = _read_mcp_settings()
        self.gateway = gateway or McpPermissionGateway()
        self.circuit_breaker = circuit_breaker or McpCircuitBreaker(
            failure_threshold=cfg_threshold,
            recovery_timeout_seconds=cfg_recovery,
            name="mcp_evidence",
        )
        self.default_timeout_seconds = (
            float(default_timeout_seconds) if default_timeout_seconds is not None else cfg_timeout
        )

    def _default_stdio_params(self, ctx: AgentToolContext) -> StdioServerParameters:
        env = dict(os.environ)
        env["INTERVIEWBUDDY_MCP_WORKSPACE_ID"] = str(ctx.workspace_id)
        if ctx.project_id is not None:
            env["INTERVIEWBUDDY_MCP_PROJECT_ID"] = str(ctx.project_id)
        if ctx.session_id is not None:
            env["INTERVIEWBUDDY_MCP_SESSION_ID"] = str(ctx.session_id)
        return StdioServerParameters(
            command=sys.executable,
            args=["-m", "app.entrypoints.mcp_evidence_server"],
            cwd=_SERVER_ROOT,
            env=env,
        )

    async def _call_memory(
        self,
        session: AsyncSession | None,
        ctx: AgentToolContext,
        tool_name: str,
        arg_dict: dict[str, Any],
    ) -> mcp_types.CallToolResult:
        if session is None:
            from app.db import SessionLocal

            async with SessionLocal() as owned_session:
                try:
                    server = create_mcp_evidence_server(session=owned_session, ctx=ctx, gateway=self.gateway)
                    async with create_connected_server_and_client_session(server) as client_session:
                        return await client_session.call_tool(tool_name, arg_dict)
                finally:
                    await owned_session.rollback()

        server = create_mcp_evidence_server(session=session, ctx=ctx, gateway=self.gateway)
        async with create_connected_server_and_client_session(server) as client_session:
            return await client_session.call_tool(tool_name, arg_dict)

    async def _call_stdio(
        self,
        ctx: AgentToolContext,
        tool_name: str,
        arg_dict: dict[str, Any],
        *,
        stdio_params: StdioServerParameters | None = None,
    ) -> mcp_types.CallToolResult:
        params = stdio_params or self._default_stdio_params(ctx)
        meta: dict[str, Any] = {
            "workspace_id": ctx.workspace_id,
            "project_id": ctx.project_id,
            "session_id": ctx.session_id,
            "skill_ids": list(ctx.skill_ids),
            "tool_call_id": ctx.tool_call_id,
        }
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as client_session:
                await client_session.initialize()
                return await client_session.call_tool(tool_name, arg_dict, meta=meta)

    async def list_evidence_tools(
        self,
        *,
        session: AsyncSession | None = None,
        ctx: AgentToolContext | None = None,
        transport_mode: Literal["memory", "stdio"] = "memory",
        timeout_seconds: float | None = None,
        stdio_params: StdioServerParameters | None = None,
    ) -> list[dict[str, Any]]:
        effective_timeout = max(0.01, float(timeout_seconds or self.default_timeout_seconds))
        async with asyncio.timeout(effective_timeout):
            if transport_mode == "stdio":
                if ctx is None:
                    from app.ai.harness.tools.registry import AgentToolContext

                    eff_ctx = AgentToolContext(workspace_id=1)
                else:
                    eff_ctx = ctx
                params = stdio_params or self._default_stdio_params(eff_ctx)
                async with stdio_client(params) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as client_session:
                        await client_session.initialize()
                        res = await client_session.list_tools()
            else:
                server = create_mcp_evidence_server(session=session, ctx=ctx, gateway=self.gateway)
                async with create_connected_server_and_client_session(server) as client_session:
                    res = await client_session.list_tools()
        return [
            {
                "name": t.name,
                "description": t.description or "",
                "inputSchema": dict(t.inputSchema or {}),
            }
            for t in (res.tools or [])
        ]

    async def call_evidence_tool(
        self,
        session: AsyncSession | None,
        ctx: AgentToolContext,
        tool_name: str,
        arguments: Mapping[str, Any] | BaseModel,
        *,
        transport_mode: Literal["memory", "stdio"] = "memory",
        timeout_seconds: float | None = None,
        stdio_params: StdioServerParameters | None = None,
    ) -> dict[str, Any]:
        """Execute a read-only evidence tool via Gateway -> CircuitBreaker -> MCP ClientSession."""
        arg_dict = arguments.model_dump(mode="python") if isinstance(arguments, BaseModel) else dict(arguments)

        denied = await self.gateway.authorize_call_with_session(session, ctx, tool_name, arg_dict)
        if denied is not None:
            return denied

        allowed, retry_after = self.circuit_breaker.allow_request()
        if not allowed:
            return {
                "ok": False,
                "status": "error",
                "error_code": "mcp_circuit_open",
                "tool": tool_name,
                "retry_after_seconds": round(retry_after, 3),
                "recovery_hint": (
                    "MCP evidence circuit breaker is OPEN due to transport/timeout failures; "
                    "wait for recovery or answer from existing context."
                ),
            }

        effective_timeout = max(
            0.01,
            float(timeout_seconds if timeout_seconds is not None else self.default_timeout_seconds),
        )
        try:
            async with asyncio.timeout(effective_timeout):
                if transport_mode == "stdio":
                    call_res = await self._call_stdio(ctx, tool_name, arg_dict, stdio_params=stdio_params)
                else:
                    call_res = await self._call_memory(session, ctx, tool_name, arg_dict)
        except TimeoutError:
            self.circuit_breaker.record_transport_failure()
            return {
                "ok": False,
                "status": "error",
                "error_code": "mcp_tool_timeout",
                "tool": tool_name,
                "timeout_seconds": effective_timeout,
                "recovery_hint": "Narrow the query or line range and retry if needed.",
            }
        except McpError as exc:
            self.circuit_breaker.record_transport_failure()
            return {
                "ok": False,
                "status": "error",
                "error_code": "mcp_protocol_error",
                "tool": tool_name,
                "reason": str(exc)[:300],
                "recovery_hint": "Retry or synthesize from existing evidence.",
            }
        except Exception as exc:
            self.circuit_breaker.record_transport_failure()
            return {
                "ok": False,
                "status": "error",
                "error_code": "mcp_transport_error",
                "tool": tool_name,
                "reason": f"{type(exc).__name__}: {scrub_chat_secrets(str(exc)).scrubbed_text[:240]}",
                "recovery_hint": "MCP transport failed; continue with existing context.",
            }

        if getattr(call_res, "isError", False):
            self.circuit_breaker.record_transport_failure()
            return {
                "ok": False,
                "status": "error",
                "error_code": "mcp_server_error",
                "tool": tool_name,
                "reason": _extract_text_content(call_res)[:300] or "Unhandled MCP server error",
                "recovery_hint": "MCP server reported an unhandled error; adjust parameters or continue.",
            }

        try:
            payload = _parse_call_result(call_res)
        except Exception as exc:
            self.circuit_breaker.record_transport_failure()
            return {
                "ok": False,
                "status": "error",
                "error_code": "mcp_protocol_error",
                "tool": tool_name,
                "reason": f"{type(exc).__name__}: {scrub_chat_secrets(str(exc)).scrubbed_text[:240]}",
                "recovery_hint": "Invalid MCP response envelope.",
            }

        if is_transport_failure_payload(payload):
            self.circuit_breaker.record_transport_failure()
            return self.gateway.redact_output(payload, tool_name=tool_name)

        if payload.get("status") == "error" or payload.get("ok") is False:
            self.circuit_breaker.record_business_error()
        else:
            self.circuit_breaker.record_success()

        return self.gateway.redact_output(payload, tool_name=tool_name)


_DEFAULT_MCP_CLIENT: McpEvidenceClient | None = None


def get_default_mcp_client() -> McpEvidenceClient:
    global _DEFAULT_MCP_CLIENT
    if _DEFAULT_MCP_CLIENT is None:
        _DEFAULT_MCP_CLIENT = McpEvidenceClient()
    return _DEFAULT_MCP_CLIENT
