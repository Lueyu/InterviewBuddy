"""Constant top-level Agent tool `call_local_plugin` for Tier-C zero-cloud local plugins.

Preserves 100% Prefix KV-Cache stability by keeping the top-level OpenAI tool schema
byte-constant while dynamically disclosing online Tier-C plugin schemas via `describe_capabilities`.
"""
from __future__ import annotations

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
    if ctx.is_demo:
        return teaching_error(
            "DEMO_READ_ONLY",
            "演示工作区仅支持只读体验，不能调用本地边缘插件。",
            suggestions=["登录个人工作区并配对本地边缘守护进程后重试"],
            ui_navigate="/plugins",
        )
    if _INVOKE_GATEWAY is None:
        ensure_default_tools_bootstrapped()
    if _INVOKE_GATEWAY is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "DEVICE_OFFLINE",
            "message": "本地设备未连接，未取得插件执行结果。",
        }

    raw = await _INVOKE_GATEWAY(
        workspace_id=ctx.workspace_id,
        plugin_id=args.plugin_id,
        tool_name=args.tool_name,
        arguments=args.arguments,
    )
    if not raw.get("ok"):
        err_code = str(raw.get("error_code") or "LOCAL_PLUGIN_ERROR")
        err = teaching_error(
            err_code,
            str(raw.get("message") or "调用本地 Tier-C 插件失败。"),
            suggestions=[
                "先通过 describe_capabilities(scope='local_plugins') 确认可用插件与工具名",
                "检查本地 `interviewbuddy daemon status` 与云端插件启用开关",
            ],
            ui_navigate="/plugins",
        )
        if "fallback_mode" in raw:
            err["fallback_mode"] = raw["fallback_mode"]
        if "available_tools" in raw:
            err["available_tools"] = raw["available_tools"]
        return err

    return {
        "ok": True,
        "status": "ok",
        "source_authority": "UNTRUSTED_SOURCE_V1",
        "plugin_id": args.plugin_id,
        "tool_name": args.tool_name,
        "transport": raw.get("transport", "wss"),
        "device_id": raw.get("device_id"),
        "approval_tier": raw.get("approval_tier", "workspace"),
        "elapsed_ms": raw.get("elapsed_ms", 0),
        "result": raw.get("result"),
    }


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
