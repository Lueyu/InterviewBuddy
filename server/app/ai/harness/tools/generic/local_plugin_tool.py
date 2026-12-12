"""Constant top-level Agent tool `call_local_plugin` for Tier-C zero-cloud local plugins.

Preserves 100% Prefix KV-Cache stability by keeping the top-level OpenAI tool schema
byte-constant while dynamically disclosing online Tier-C plugin schemas via `describe_capabilities`.
"""
from __future__ import annotations

from app.platform.runtime.product_boundary import frozen

from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.tools.generic.errors import teaching_error
from app.ai.harness.tools.registry import (
    AgentToolContext,
    AgentToolSpec,
    StrictToolArgs,
    ensure_default_tools_bootstrapped,
)

LocalPluginInvokeFn = Callable[..., Awaitable[dict[str, Any]]]
LocalPluginDescribeFn = Callable[..., list[dict[str, Any]]]

_INVOKE_GATEWAY: LocalPluginInvokeFn | None = None
_DESCRIBE_GATEWAY: LocalPluginDescribeFn | None = None


def register_local_plugin_gateway(
    *,
    invoke_fn: LocalPluginInvokeFn,
    describe_fn: LocalPluginDescribeFn,
) -> None:
    """Register domain-layer EdgeWsHub Tier-C plugin callbacks without violating ai->domains DAG."""
    global _INVOKE_GATEWAY, _DESCRIBE_GATEWAY
    _INVOKE_GATEWAY = invoke_fn
    _DESCRIBE_GATEWAY = describe_fn


def describe_local_plugins(workspace_id: int, *, query: str | None = None) -> list[dict[str, Any]]:
    """Return synced Tier-C local plugin schemas for `describe_capabilities` (0 bytes source code)."""
    if _DESCRIBE_GATEWAY is None:
        ensure_default_tools_bootstrapped()
    if _DESCRIBE_GATEWAY is None:
        return []
    return _DESCRIBE_GATEWAY(workspace_id, query=query)


class CallLocalPluginArgs(StrictToolArgs):
    plugin_id: str = Field(
        min_length=1,
        max_length=120,
        description="Tier-C local plugin ID discovered via describe_capabilities(scope='local_plugins').",
    )
    tool_name: str = Field(
        min_length=1,
        max_length=120,
        description="Tool name declared by the target Tier-C local plugin.",
    )
    arguments: dict[str, Any] = Field(
        default_factory=dict,
        description="JSON arguments conforming to the plugin tool's input_schema.",
    )


async def call_local_plugin_tool(
    _session: AsyncSession,
    ctx: AgentToolContext,
    args: CallLocalPluginArgs,
) -> dict[str, Any]:
    frozen("tier_c_execution")


CALL_LOCAL_PLUGIN_SPEC = AgentToolSpec(
    name="call_local_plugin",
    description=(
        "Invoke an online Tier-C zero-cloud local plugin tool over the paired Edge WebSocket daemon. "
        "Inspect available plugin_id, tool_name, and input_schema via describe_capabilities first."
    ),
    args_model=CallLocalPluginArgs,
    side_effect_level="READ_ONLY",
    handler=call_local_plugin_tool,
)

__all__ = [
    "CALL_LOCAL_PLUGIN_SPEC",
    "CallLocalPluginArgs",
    "call_local_plugin_tool",
    "describe_local_plugins",
    "register_local_plugin_gateway",
]
