"""Tool error-code taxonomy shared by RSI tool reliability and agent usability SLOs."""
from __future__ import annotations

# Expected policy/security/offline/quota/cancel fail-closed blocks: NEVER treat as tool bugs.
EXPECTED_GUARD_ERROR_CODES: frozenset[str] = frozenset({
    "DEVICE_OFFLINE",
    "DEVICE_REQUIRED",
    "DEVICE_CAPABILITY_REQUIRED",
    "SOURCE_DISCLOSURE_NOT_AUTHORIZED",
    "PATH_NOT_AUTHORIZED",
    "DIRECTORY_NOT_AUTHORIZED",
    "UNSAFE_COMMAND_BLOCKED",
    "UNSAFE_PATH_BLOCKED",
    "COMMAND_NOT_ALLOWED",
    "DEMO_READ_ONLY",
    "READONLY_FIELD",
    "PACK_FORBIDDEN",
    "OWNER_ONLY",
    "QUOTA_EXHAUSTED",
    "DAILY_MOCK_LIMIT_REACHED",
    "SESSION_READONLY",
    "SESSION_READONLY_LOCKED",
    "SECRET_FORM_REQUIRED",
    "RAW_SECRET_REJECTED",
    "READONLY_RELAX_CONFIRMATION_REQUIRED",
    "MISSING_CONFIRM_PHRASE",
    "BYOK_KEY_REQUIRED",
    "POLICY_DENY",
    "UNAUTHORIZED_NAVIGATE_TARGET",
    "NO_CODE_SOURCE",
    "WEB_SEARCH_RATE_LIMITED",
    "WEB_SEARCH_DAILY_QUOTA_EXCEEDED",
    "WEB_SEARCH_QUOTA_OR_AUTH_FAILED",
    "WEB_SEARCH_DISABLED_BY_USER",
    "TURN_CANCELLED",
    "BUDGET_EXHAUSTED",
    "DAILY_BUDGET_EXHAUSTED",
    "SOURCE_ANALYSIS_LOCAL_ONLY",
})

# Schema, parameter, discovery, or validation friction: typically fixed in tool contracts/schemas/hints.
CONTRACT_FRICTION_ERROR_CODES: frozenset[str] = frozenset({
    "INVALID_WORKFLOW_PARAMS",
    "INVALID_OP_PARAMS",
    "INVALID_TOOL_ARGUMENTS",
    "MALFORMED_JSON_ARGUMENTS",
    "INVALID_ARGUMENT_TYPE",
    "INVALID_SETTING_VALUE",
    "UNKNOWN_SETTING_PATH",
    "UNKNOWN_WORKFLOW",
    "UNKNOWN_WORKFLOW_ACTION",
    "UNKNOWN_RESOURCE_KIND",
    "UNKNOWN_RESOURCE_OP",
    "UNKNOWN_OR_FORBIDDEN_TOOL",
    "UNKNOWN_SKILL",
    "INVALID_NAVIGATE_TARGET",
    "INVALID_VISUAL_SPEC",
    "INVALID_VISUAL_SCHEMA",
    "VISUAL_SCHEMA_RETRY_EXHAUSTED",
    "UNKNOWN_VISUAL_KIND",
    "VISUAL_VALIDATION_FAILED",
    "DISALLOWED_READONLY_COMMAND",
    "INVALID_CAPABILITY_SCOPE",
    "INVALID_CODE_PATH",
    "INVALID_SANDBOX_SPEC",
    "RESOURCE_NOT_FOUND",
    "SCAN_JOB_ID_REQUIRED",
})

# Execution crashes, timeouts, or broken bridges: route to Mode C bugfix (Red -> Green).
RUNTIME_BUG_ERROR_CODES: frozenset[str] = frozenset({
    "TOOL_EXECUTION_FAILED",
    "TOOL_TIMEOUT",
    "WALL_TIME_EXHAUSTED",
    "CODE_BRIDGE_INVALID_RESPONSE",
    "CODE_BRIDGE_ERROR",
    "EDGE_RPC_ERROR",
    "DEVICE_MAILBOX_UNAVAILABLE",
    "DEVICE_TASK_ENQUEUE_FAILED",
    "WEB_SEARCH_PROVIDER_FAILED",
    "EVIDENCE_FINALIZE_FAILED",
    "INVALID_DEEP_RESEARCH_JSON",
    "EDGE_RPC_TIMEOUT",
})

# ReAct loop / repeat caps: route to ReAct/prompt tuning.
LOOP_BUDGET_ERROR_CODES: frozenset[str] = frozenset({
    "TOOL_CALL_BUDGET_EXHAUSTED",
    "TOOL_REPEAT_CAP_REACHED",
    "WEB_SEARCH_TURN_CAP_REACHED",
})


def classify_tool_error_code(error_code: str | None) -> str:
    """Classify a tool error code into expected_guard | contract_friction | runtime_bug | loop_budget | unknown."""
    norm = str(error_code or "").strip().upper()
    if not norm:
        return "unknown"
    if norm in EXPECTED_GUARD_ERROR_CODES:
        return "expected_guard"
    if norm in CONTRACT_FRICTION_ERROR_CODES:
        return "contract_friction"
    if norm in RUNTIME_BUG_ERROR_CODES:
        return "runtime_bug"
    if norm in LOOP_BUDGET_ERROR_CODES:
        return "loop_budget"
    return "unknown"


__all__ = [
    "CONTRACT_FRICTION_ERROR_CODES",
    "EXPECTED_GUARD_ERROR_CODES",
    "LOOP_BUDGET_ERROR_CODES",
    "RUNTIME_BUG_ERROR_CODES",
    "classify_tool_error_code",
]
