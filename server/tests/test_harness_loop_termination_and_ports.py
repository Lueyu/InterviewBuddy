"""Pure in-memory contract & termination tests for AI Harness loop runtime (Wave 2)."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from app.ai.llm.adapter import LLMCallResult


class FakeTurnRuntimePorts:
    """Zero-ORM in-memory implementation of TurnRuntimePorts for unit & E2E loop tests."""

    def __init__(self) -> None:
        self.published: list[tuple[int, dict[str, Any]]] = []
        self.lease_active = True
        self.active_streams: set[int] = set()
        self.poll_interval = 0.01

    def create_llm_adapter(self) -> Any:
        return None

    async def resolve_llm_config(self, turn: dict[str, Any], deadline: float) -> dict[str, Any]:
        return {"provider": "fake", "model": "fake-model", "api_key": "fake-key"}

    async def resolve_runtime_prefs(self, settings: Any, turn: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"thinking_mode": None, "output_budget_preset": None, "effective_max_output_tokens": 2048}

    async def is_turn_lease_active(self, *, message_id: int, attempt: int) -> bool:
        return self.lease_active

    def publish_live_snapshot(self, message_id: int, snapshot: dict[str, Any]) -> None:
        self.published.append((message_id, dict(snapshot)))

    def has_active_stream(self, message_id: int) -> bool:
        return message_id in self.active_streams

    def stream_poll_interval(self) -> float:
        return self.poll_interval

    def build_tool_session_factory(self) -> Any:
        return None

    def make_cancel_check(self, *, message_id: int, attempt: int) -> Callable[[], Awaitable[bool]]:
        async def _check() -> bool:
            return not self.lease_active

        return _check


class FakeTraceSink:
    """Zero-ORM in-memory implementation of TraceSinkPort."""

    def __init__(self) -> None:
        self.opened = 0

    @asynccontextmanager
    async def open_session(self):
        self.opened += 1
        yield None


def test_runtime_ports_protocol_checks() -> None:
    from app.ai.harness.contracts import TraceSinkPort, TurnRuntimePorts

    ports = FakeTurnRuntimePorts()
    sink = FakeTraceSink()
    assert isinstance(ports, TurnRuntimePorts)
    assert isinstance(sink, TraceSinkPort)

    class _StrictOneArgRuntimePorts(FakeTurnRuntimePorts):
        async def resolve_runtime_prefs(self, settings: Any) -> dict[str, Any]:  # type: ignore[override]
            return {}

    assert isinstance(_StrictOneArgRuntimePorts(), TurnRuntimePorts)


def test_turn_stop_reason_enum_has_all_eight_values() -> None:
    from app.ai.harness.loop.termination import TurnStopReason

    assert {member.value for member in TurnStopReason} == {
        "completed",
        "hitl_paused",
        "cancelled_by_lease",
        "context_overflow_retry",
        "tool_schema_fallback",
        "stream_salvaged",
        "budget_exhausted",
        "upstream_error",
    }


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        (
            {"result": LLMCallResult(ok=True, content="hello")},
            "completed",
        ),
        (
            {
                "result": LLMCallResult(ok=True, content="confirm"),
                "has_proposals": True,
            },
            "hitl_paused",
        ),
        (
            {
                "result": LLMCallResult(ok=False, error={"kind": "timeout"}),
                "cancelled": True,
            },
            "cancelled_by_lease",
        ),
        (
            {
                "result": LLMCallResult(ok=True, content="ok"),
                "react_stop_reason": "cancelled",
            },
            "cancelled_by_lease",
        ),
        (
            {
                "result": LLMCallResult(ok=False, error={"kind": "http", "status": 400, "tools_rejected": True}),
                "tools_active": True,
                "tools_fallback_used": False,
                "first_visible_emitted": False,
            },
            "tool_schema_fallback",
        ),
        (
            {
                "result": LLMCallResult(
                    ok=False,
                    error={"kind": "http", "status": 400, "context_too_long": True},
                ),
                "context_shrink_used": False,
                "first_visible_emitted": False,
            },
            "context_overflow_retry",
        ),
        (
            {
                "result": LLMCallResult(
                    ok=True,
                    content="partial answer",
                    finish_reason="length",
                    meta={"salvaged_truncation": True},
                ),
            },
            "stream_salvaged",
        ),
        (
            {
                "result": LLMCallResult(ok=False, error={"kind": "budget_or_deadline_exhausted"}),
            },
            "budget_exhausted",
        ),
        (
            {
                "result": LLMCallResult(ok=True, content=""),
                "react_stop_reason": "max_rounds_reached",
                "react_failed": True,
            },
            "budget_exhausted",
        ),
        (
            {
                "result": LLMCallResult(ok=False, error={"kind": "http", "status": 502}),
            },
            "upstream_error",
        ),
    ],
)
def test_classify_attempt_outcome_covers_all_reasons(kwargs: dict[str, Any], expected: str) -> None:
    from app.ai.harness.loop.termination import TurnStopReason, classify_attempt_outcome

    outcome = classify_attempt_outcome(**kwargs)
    assert isinstance(outcome, TurnStopReason)
    assert outcome.value == expected


def test_should_retry_with_compaction_guards() -> None:
    from app.ai.harness.loop.termination import should_retry_with_compaction

    ctx_err = LLMCallResult(
        ok=False,
        error={"kind": "http", "status": 400},
        upstream_error={"upstream_message": "This model's maximum context length is 8192 tokens (context_length_exceeded)"},
    )
    ctx_flag_err = LLMCallResult(ok=False, error={"kind": "http", "status": 400, "context_too_long": True})
    assert should_retry_with_compaction(ctx_err) is True
    assert should_retry_with_compaction(ctx_flag_err) is True
    assert should_retry_with_compaction(ctx_err, already_retried=True) is False
    assert should_retry_with_compaction(ctx_err, first_visible_emitted=True) is False
    assert should_retry_with_compaction(ctx_err, remaining_seconds=1.5) is False
    assert should_retry_with_compaction(ctx_err, remaining_seconds=5.0) is True
    assert should_retry_with_compaction(LLMCallResult(ok=True, content="ok")) is False
    assert should_retry_with_compaction(LLMCallResult(ok=False, error={"kind": "timeout"})) is False
