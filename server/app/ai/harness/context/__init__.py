"""Agent 上下文窗口治理：4-Zone 装配、预算裁剪、Prompt Debug 快照、分词器与隔离信封。"""
from __future__ import annotations

from app.ai.harness.context.assembler import ContextDomainHooks, compose_context_request, render_conversation_json
from app.ai.harness.context.debug_snapshot import (
    MAX_PROMPT_DEBUG_BYTES,
    PROMPT_DEBUG_VERSION,
    build_prompt_debug_payload,
    redact_prompt_debug_text,
)
from app.ai.harness.context.tool_fit import (
    attach_prompt_debug,
    filter_media_profiles,
    fit_candidate_with_tools,
    fit_context_messages,
    messages_tokens,
    refresh_prompt_assembly_snapshot,
)
from app.ai.harness.context.tool_gating import (
    LAYER2_PULL_TOOL_NAMES,
    classify_turn_profile,
    compact_skill_index_prompt,
    new_fit_meta,
    resolve_turn_tool_gating,
)

__all__ = [
    "ContextDomainHooks",
    "LAYER2_PULL_TOOL_NAMES",
    "MAX_PROMPT_DEBUG_BYTES",
    "PROMPT_DEBUG_VERSION",
    "assembler",
    "attach_prompt_debug",
    "build_prompt_debug_payload",
    "classify_turn_profile",
    "compact_skill_index_prompt",
    "compose_context_request",
    "debug_snapshot",
    "filter_media_profiles",
    "fit_candidate_with_tools",
    "fit_context_messages",
    "masking",
    "messages_tokens",
    "new_fit_meta",
    "redact_prompt_debug_text",
    "refresh_prompt_assembly_snapshot",
    "render_conversation_json",
    "resolve_turn_tool_gating",
    "token_counter",
    "tool_fit",
    "tool_gating",
    "untrusted_envelope",
]
