"""Explicit turn-termination and retry-classification contract for AI Harness loops."""
from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any

from app.ai.llm.adapter import LLMCallResult, is_context_length_result

_BUDGET_STOP_REASONS = frozenset(
    {
        "budget_exhausted",
        "max_rounds_reached",
        "token_budget_exhausted",
        "tool_budget_exhausted",
        "wall_time_exhausted",
    }
)
_BUDGET_ERROR_KINDS = frozenset(
    {
        "budget",
        "budget_or_deadline_exhausted",
        "context_budget_exhausted",
    }
)


class TurnStopReason(str, Enum):
    """Unified terminal and pre-terminal outcome states for one turn attempt."""

    COMPLETED = "completed"
    HITL_PAUSED = "hitl_paused"
    CANCELLED_BY_LEASE = "cancelled_by_lease"
    CONTEXT_OVERFLOW_RETRY = "context_overflow_retry"
    TOOL_SCHEMA_FALLBACK = "tool_schema_fallback"
    STREAM_SALVAGED = "stream_salvaged"
    BUDGET_EXHAUSTED = "budget_exhausted"
    UPSTREAM_ERROR = "upstream_error"


def should_fallback_without_tools(
    result: LLMCallResult | None,
    *,
    tools_active: bool,
    already_fell_back: bool = False,
    first_visible_emitted: bool = False,
) -> bool:
    """Return True when upstream HTTP rejected OpenAI tools before visible output started."""
    if result is None or getattr(result, "ok", False):
        return False
    if not tools_active or already_fell_back or first_visible_emitted:
        return False
    err = result.error if isinstance(getattr(result, "error", None), Mapping) else {}
    return err.get("kind") == "http" and err.get("tools_rejected") is True


def should_retry_with_compaction(
    result: LLMCallResult | None,
    *,
    already_retried: bool = False,
    first_visible_emitted: bool = False,
    remaining_seconds: float | None = None,
    min_remaining_seconds: float = 2.0,
) -> bool:
    """Return True when a prompt overflow rejection should trigger D6 aggressive compaction retry."""
    if result is None or getattr(result, "ok", False):
        return False
    if already_retried or first_visible_emitted:
        return False
    if remaining_seconds is not None and remaining_seconds <= min_remaining_seconds:
        return False
    return is_context_length_result(result)


def classify_attempt_outcome(
    *,
    result: LLMCallResult | None,
    cancelled: bool = False,
    tools_active: bool = False,
    tools_fallback_used: bool = False,
    context_shrink_used: bool = False,
    first_visible_emitted: bool = False,
    remaining_seconds: float | None = None,
    has_proposals: bool = False,
    react_stop_reason: str | None = None,
    react_failed: bool = False,
    meta: Mapping[str, Any] | None = None,
) -> TurnStopReason:
    """Classify one turn/attempt outcome into a deterministic `TurnStopReason`."""
    err = result.error if (result is not None and isinstance(getattr(result, "error", None), Mapping)) else {}
    err_kind = str(err.get("kind") or "")
    if cancelled or react_stop_reason == "cancelled" or err_kind == "cancelled":
        return TurnStopReason.CANCELLED_BY_LEASE

    if should_fallback_without_tools(
        result,
        tools_active=tools_active,
        already_fell_back=tools_fallback_used,
        first_visible_emitted=first_visible_emitted,
    ):
        return TurnStopReason.TOOL_SCHEMA_FALLBACK

    if should_retry_with_compaction(
        result,
        already_retried=context_shrink_used,
        first_visible_emitted=first_visible_emitted,
        remaining_seconds=remaining_seconds,
    ):
        return TurnStopReason.CONTEXT_OVERFLOW_RETRY

    is_ok = bool(result is not None and getattr(result, "ok", False))
    if is_ok and not react_failed:
        if has_proposals or react_stop_reason == "hitl_paused":
            return TurnStopReason.HITL_PAUSED
        eff_meta = meta if isinstance(meta, Mapping) else (getattr(result, "meta", None) or {})
        finish_reason = getattr(result, "finish_reason", None)
        if finish_reason == "length" or (
            isinstance(eff_meta, Mapping)
            and (eff_meta.get("output_limit_reached") or eff_meta.get("salvaged_truncation"))
        ):
            return TurnStopReason.STREAM_SALVAGED
        return TurnStopReason.COMPLETED

    if (react_stop_reason or "") in _BUDGET_STOP_REASONS or err_kind in _BUDGET_ERROR_KINDS:
        return TurnStopReason.BUDGET_EXHAUSTED
    return TurnStopReason.UPSTREAM_ERROR


__all__ = [
    "TurnStopReason",
    "classify_attempt_outcome",
    "should_fallback_without_tools",
    "should_retry_with_compaction",
]
