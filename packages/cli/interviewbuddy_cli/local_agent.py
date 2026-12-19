"""Real Local ReAct Agent Engine (OpenAI-compatible Tool-Calling Loop over Unified Tiered Local Tools).

Powers BOTH:
1. `run_local_troubleshoot_agent`: open-ended local environment/daemon/Git/repo/index self-diagnosis & self-repair.
2. `run_local_deep_research_agent`: multi-turn local codebase deep analysis (tree -> skeletons -> slices -> git history)
   returning grounded architectural decisions & interview weak points with zero full-repo cloud upload.

Anti-fake guarantees:
- Main path ALWAYS executes real multi-turn LLM function calling via BYOK (Plan A local > Plan C cloud synced).
- When no BYOK key is configured or the LLM call fails, explicitly returns `generation_mode="degraded_no_llm"` with
  `llm_calls=0` and raw Tier 0 diagnostic facts — never fabricates AI reasoning via templates or keyword rules.
"""
from __future__ import annotations

from interviewbuddy_cli.local_agent_llm import (
    _CONTEXT_COMPACT_CHAR_THRESHOLD,  # noqa: F401
    _DEEP_SCAN_TOKEN_FUSE,  # noqa: F401
    _DEEP_SCAN_WALL_FUSE_SECONDS,  # noqa: F401
    _EDGE_TOOL_OBSERVATION_CHARS,  # noqa: F401
    _JSON_FENCE_RE,  # noqa: F401
    _LIVE_EVIDENCE_TOKEN_FUSE,  # noqa: F401
    _LIVE_EVIDENCE_WALL_FUSE_SECONDS,  # noqa: F401
    _MAX_CONCURRENT_SUBAGENTS,  # noqa: F401
    _MAX_TOOL_OBSERVATION_CHARS,  # noqa: F401
    _SUBAGENT_RESERVE_RATIO,  # noqa: F401
    _TOOL_TIMEOUT_SECONDS,  # noqa: F401
    AgentBudgetFuse,
    LocalLlmCaller,
    LocalLlmResponse,
    LocalLlmToolCall,
    _compact_messages_if_needed,  # noqa: F401
    _extract_json_object,  # noqa: F401
    _format_observation,  # noqa: F401
    _parse_openai_response,  # noqa: F401
    _resolve_caller,  # noqa: F401
    _should_bypass_proxy,  # noqa: F401
    _summarize_tool_call,  # noqa: F401
    _visible_source_slices,  # noqa: F401
    _visible_structure,  # noqa: F401
    build_byok_llm_caller,
)
from interviewbuddy_cli.local_agent_loop import run_local_react_loop
from interviewbuddy_cli.local_agent_research import (
    _DEEP_RESEARCH_SYSTEM_PROMPT,  # noqa: F401
    _SUBAGENT_EXPLORE_SYSTEM_PROMPT,  # noqa: F401
    _TROUBLESHOOT_SYSTEM_PROMPT,  # noqa: F401
    run_local_deep_research_agent,
    run_local_troubleshoot_agent,
)

__all__ = [
    "AgentBudgetFuse",
    "LocalLlmCaller",
    "LocalLlmResponse",
    "LocalLlmToolCall",
    "build_byok_llm_caller",
    "run_local_deep_research_agent",
    "run_local_react_loop",
    "run_local_troubleshoot_agent",
]
