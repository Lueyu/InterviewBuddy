"""默认 Agent 工具与通用 CapabilityPlugin / 视觉回退校验装配器（供 `app.ai.harness.tools` 惰性加载）。"""
from __future__ import annotations

from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.generic.exec_tools import register_exec_wss_gateway
from app.ai.harness.tools.generic.local_plugin_tool import (
    CALL_LOCAL_PLUGIN_SPEC,
    register_local_plugin_gateway,
)
from app.ai.harness.tools.registry import register_agent_tool, register_visual_tools_provider
from app.domains.config_control.cloud_source_policy import workspace_allows_source_transfer
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.study.teaching_tools import (
    MAX_VISUAL_BLOCKS,
    TEACHING_VISUAL_TOOLS,
    validate_visual_tool_call,
)
from app.entrypoints.mcp_evidence_server import register_default_mcp_evidence_tools


def register_default_agent_tools() -> None:
    """Bootstrap fallback visual validator, MCP evidence bindings, Tier-C plugin gateway, and CapabilityPlugins."""
    register_visual_tools_provider(
        TEACHING_VISUAL_TOOLS,
        validate_visual_tool_call,
        max_blocks=MAX_VISUAL_BLOCKS,
    )
    hub = get_edge_ws_hub()
    register_local_plugin_gateway(
        describe_fn=hub.describe_workspace_local_plugins,
    )
    register_exec_wss_gateway(
        dispatch_rpc_fn=hub.dispatch_rpc,
        has_live_fn=hub.has_live_connection,
        allows_source_fn=workspace_allows_source_transfer,
    )
    register_agent_tool(CALL_LOCAL_PLUGIN_SPEC)
    register_default_mcp_evidence_tools()
    ensure_plugins_bootstrapped()


__all__ = ["register_default_agent_tools"]
