"""有界 ReAct 推理-行动主循环、流式运行器、显式终止契约与回合编排门面（B1 + Wave 2）。"""
from app.ai.harness.loop.budget_guard import make_db_turn_cancel_check
from app.ai.harness.loop.checkpointer import (
    CheckpointIntegrityError,
    apply_hitl_resolution_to_state,
    compute_checkpoint_diff,
    compute_checkpoint_sha256,
    new_checkpoint_id,
    sanitize_checkpoint_state,
    sanitize_checkpoint_value,
    verify_and_extract_resume_state,
    verify_checkpoint_integrity,
)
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
from app.ai.harness.loop.replay_executor import FrozenToolExecutor
from app.ai.harness.loop.replay_service import (
    compute_trajectory_diff,
    fork_trajectory_at_step,
    replay_trajectory,
)
from app.ai.harness.loop.stream_runner import (
    record_call_telemetry,
    run_stream_attempt,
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
from app.ai.harness.loop.turn_fuse import (
    DEFAULT_CONTEXT_WINDOW_TOKEN_MULTIPLIER,
    DEFAULT_MAX_CONCURRENT_SUBAGENTS,
    DEFAULT_MAX_SCALED_OUTER_TOKENS,
    DEFAULT_OUTER_MAX_ROUNDS,
    DEFAULT_OUTER_MAX_TOOL_CALLS,
    DEFAULT_OUTER_MAX_TOTAL_TOKENS,
    DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS,
    DEFAULT_SUBAGENT_RESERVE_RATIO,
    TurnFuse,
)
from app.ai.harness.loop.turn_runner import TurnDomainHooks, run_turn

__all__ = [
    "BoundedReActBudget",
    "BoundedReActOutcome",
    "CheckpointIntegrityError",
    "DEFAULT_CONTEXT_WINDOW_TOKEN_MULTIPLIER",
    "DEFAULT_MAX_CONCURRENT_SUBAGENTS",
    "DEFAULT_MAX_SCALED_OUTER_TOKENS",
    "DEFAULT_OUTER_MAX_ROUNDS",
    "DEFAULT_OUTER_MAX_TOOL_CALLS",
    "DEFAULT_OUTER_MAX_TOTAL_TOKENS",
    "DEFAULT_REACT_BUDGET",
    "DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS",
    "DEFAULT_SUBAGENT_RESERVE_RATIO",
    "FrozenToolExecutor",
    "LLMCaller",
    "PER_TOOL_OUTPUT_BUDGET",
    "ReActStepRecord",
    "TurnDomainHooks",
    "TurnFuse",
    "TurnStopReason",
    "apply_hitl_resolution_to_state",
    "classify_attempt_outcome",
    "compute_checkpoint_diff",
    "compute_checkpoint_sha256",
    "compute_trajectory_diff",
    "execute_react_turn",
    "execute_single_agent_tool",
    "extract_tool_evidence_sources",
    "finalize_study_trajectory",
    "fork_trajectory_at_step",
    "new_checkpoint_id",
    "sanitize_checkpoint_state",
    "sanitize_checkpoint_value",
    "verify_and_extract_resume_state",
    "verify_checkpoint_integrity",
    "make_db_turn_cancel_check",
    "merge_react_evidence_sources",
    "merge_react_evidence_with_index_map",
    "persist_study_chat_trajectory_safe",
    "record_call_telemetry",
    "record_study_step0",
    "remap_block_source_indices",
    "replay_trajectory",
    "run_bounded_react_loop",
    "run_stream_attempt",
    "run_turn",
    "should_fallback_without_tools",
    "should_retry_with_compaction",
    "update_evidence_telemetry",
]
