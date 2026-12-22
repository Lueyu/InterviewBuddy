"""有界 ReAct 推理-行动主循环、流式运行器、显式终止契约与回合编排门面（B1 + Wave 2）。"""
from app.ai.harness.loop.budget_guard import make_db_turn_cancel_check
from app.ai.harness.loop.evidence_sync import (
    extract_tool_evidence_sources,
    merge_react_evidence_sources,
    merge_react_evidence_with_index_map,
    remap_block_source_indices,
    update_evidence_telemetry,
)
from app.ai.harness.loop.react import (
    DEFAULT_REACT_BUDGET,
    PER_TOOL_OUTPUT_BUDGET,
    BoundedReActBudget,
    BoundedReActOutcome,
    LLMCaller,
    ReActStepRecord,
    execute_single_agent_tool,
    run_bounded_react_loop,
)
from app.ai.harness.loop.react_executor import execute_react_turn
from app.ai.harness.loop.stream_runner import (
    record_call_telemetry,
    run_stream_attempt,
    salvage_truncated_stream_result,
)
from app.ai.harness.loop.termination import (
    TurnStopReason,
    classify_attempt_outcome,
    should_fallback_without_tools,
    should_retry_with_compaction,
)
from app.ai.harness.loop.trajectory import (
    finalize_study_trajectory,
    persist_study_chat_trajectory_safe,
    record_study_step0,
)
from app.ai.harness.loop.turn_runner import TurnDomainHooks, run_turn

__all__ = [
    "BoundedReActBudget",
    "BoundedReActOutcome",
    "DEFAULT_REACT_BUDGET",
    "LLMCaller",
    "PER_TOOL_OUTPUT_BUDGET",
    "ReActStepRecord",
    "TurnDomainHooks",
    "TurnStopReason",
    "classify_attempt_outcome",
    "execute_react_turn",
    "execute_single_agent_tool",
    "extract_tool_evidence_sources",
    "finalize_study_trajectory",
    "make_db_turn_cancel_check",
    "merge_react_evidence_sources",
    "merge_react_evidence_with_index_map",
    "persist_study_chat_trajectory_safe",
    "record_call_telemetry",
    "record_study_step0",
    "remap_block_source_indices",
    "run_bounded_react_loop",
    "run_stream_attempt",
    "run_turn",
    "salvage_truncated_stream_result",
    "should_fallback_without_tools",
    "should_retry_with_compaction",
    "update_evidence_telemetry",
]
