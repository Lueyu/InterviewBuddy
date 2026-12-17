"""Agent 工具注册表协议、常量工具集与 Tier-1 HITL 提案审批执行框架（W2-B）。"""
from app.ai.harness.tools.hitl import (
    _persist_proposal_idempotent,
    approve_tool_invocation,
    register_hitl_committer,
    reject_tool_invocation,
    serialize_invocation,
)
from app.ai.harness.tools.registry import (
    AGENT_TOOLS_VERSION,
    VALID_SIDE_EFFECT_LEVELS,
    AgentToolContext,
    AgentToolSpec,
    SideEffectLevel,
    StrictToolArgs,
    ToolHandler,
    agent_tools_prompt,
    ensure_default_tools_bootstrapped,
    get_agent_openai_tools,
    get_agent_tool_registry,
    get_study_chat_native_tools,
    get_visual_tools_runtime,
    register_agent_tool,
    register_read_only_tools,
    register_visual_tools_provider,
    validate_tool_arguments,
)
from app.ai.harness.tools.toolset import (
    CODE_TOOL_ORDER,
    CORE_TOOL_ORDER,
    MAX_TOOLS_PER_SESSION,
    WEB_TOOL_NAME,
    ToolsetComposer,
)
from app.ai.harness.tools.visual_blocks import (
    assemble_study_blocks_and_prose,
    dedup_and_order_blocks,
    filter_non_visual_tools,
    recover_block_summary_prose,
)

READ_ONLY_TOOL_SPECS: tuple[AgentToolSpec, ...] = ()
ensure_default_tools_bootstrapped()

__all__ = [
    "AGENT_TOOLS_VERSION",
    "AgentToolContext",
    "AgentToolSpec",
    "CODE_TOOL_ORDER",
    "CORE_TOOL_ORDER",
    "MAX_TOOLS_PER_SESSION",
    "READ_ONLY_TOOL_SPECS",
    "SideEffectLevel",
    "StrictToolArgs",
    "ToolHandler",
    "ToolsetComposer",
    "VALID_SIDE_EFFECT_LEVELS",
    "WEB_TOOL_NAME",
    "_persist_proposal_idempotent",
    "agent_tools_prompt",
    "approve_tool_invocation",
    "assemble_study_blocks_and_prose",
    "dedup_and_order_blocks",
    "filter_non_visual_tools",
    "get_agent_openai_tools",
    "get_agent_tool_registry",
    "get_study_chat_native_tools",
    "get_visual_tools_runtime",
    "recover_block_summary_prose",
    "register_agent_tool",
    "register_hitl_committer",
    "register_read_only_tools",
    "register_visual_tools_provider",
    "reject_tool_invocation",
    "serialize_invocation",
    "validate_tool_arguments",
    "visual_blocks",
]
