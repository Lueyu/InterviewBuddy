"""Pure in-memory contract & termination tests for AI Harness loop runtime (Wave 2)."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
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

    def get_checkpoint_store(self) -> Any:
        return None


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


def _make_fake_turn_inputs(*, question: str = "解释 KV Cache 前缀稳定的原理"):
    class _FakeRow:
        id = 101
        workspace_id = 7
        context: dict[str, Any] = {}

    turn: dict[str, Any] = {
        "row": _FakeRow(),
        "message_id": 501,
        "attempt": 1,
        "mode": "flash",
        "action": "explain",
        "intent": SimpleNamespace(specialties=frozenset()),
        "artifact": None,
        "question": question,
        "sources": [],
        "prior": None,
        "coach": {},
        "request_data": {"history": [], "sources": [], "summary": "长期规则：先给结论。"},
        "instruction": "你是 AI 面试教练。",
        "proactive_diagram": False,
        "submitted_at": time.monotonic(),
    }
    settings = SimpleNamespace(
        study_output_budget=2048,
        study_relay_same_upstream=False,
        study_attempt_timeout_seconds=10,
        study_first_content_timeout_seconds=5,
    )
    trace: dict[str, Any] = {
        "latency": {},
        "calls": [],
        "preferred_tier": "flash",
        "reason": "fake_test",
    }
    candidate = SimpleNamespace(
        tier="flash",
        identity="fake-flash",
        config={"provider": "fake", "model": "fake-model"},
        context=32000,
        output_tokens=2048,
        capabilities=frozenset({"stream"}),
    )
    return turn, settings, trace, candidate


@pytest.mark.asyncio
async def test_run_turn_streaming_completed_via_fake_ports() -> None:
    from app.ai.harness.loop import TurnDomainHooks, TurnStopReason, run_turn

    class _StreamingFakeAdapter:
        async def complete(self, messages, *, on_content=None, **_kwargs):
            if on_content is not None:
                await on_content("第一段。")
                await on_content("第二段。")
            return LLMCallResult(
                ok=True,
                content="第一段。第二段。",
                finish_reason="stop",
                usage={"prompt_tokens": 90, "completion_tokens": 12},
            )

    ports = FakeTurnRuntimePorts()
    ports.create_llm_adapter = lambda: _StreamingFakeAdapter()  # type: ignore[method-assign]
    turn, settings, trace, candidate = _make_fake_turn_inputs()
    saved: list[tuple[str, dict[str, Any]]] = []
    failed: list[tuple[str, str]] = []

    async def _save(stage: str, **fields: Any) -> None:
        saved.append((stage, dict(fields)))

    async def _fail(kind: str, msg: str) -> None:
        failed.append((kind, msg))

    hooks = TurnDomainHooks(
        tutoring_profiles_fn=lambda _b, _s, _m, _i: ([candidate], {}),
        messages_tokens_fn=lambda msgs, **_kw: sum(len(str(m.get("content") or "")) for m in msgs) + 10,
        fit_messages_fn=lambda data, q, sys_p, _limit, **_kw: [
            {"role": "system", "content": sys_p},
            {"role": "user", "content": q},
        ],
    )
    stop_reason = await run_turn(
        turn,
        settings,
        time.monotonic() + 15.0,
        trace,
        _save,
        _fail,
        "zh-CN",
        ports=ports,
        hooks=hooks,
    )
    assert stop_reason is TurnStopReason.COMPLETED
    assert trace["stop_reason"] == "completed"
    assert not failed
    assert saved[-1][0] == "completed"
    assert saved[-1][1]["content"] == "第一段。第二段。"
    assert len(ports.published) >= 1


@pytest.mark.asyncio
async def test_run_turn_lease_cancellation_exits_early_via_fake_ports() -> None:
    from app.ai.harness.loop import TurnDomainHooks, run_turn

    class _SlowAdapter:
        def __init__(self) -> None:
            self.cancelled_cleanly = False

        async def complete(self, _messages, **_kwargs):
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                self.cancelled_cleanly = True
                raise
            return LLMCallResult(ok=True, content="too late")

    adapter = _SlowAdapter()
    ports = FakeTurnRuntimePorts()
    ports.lease_active = False
    ports.create_llm_adapter = lambda: adapter  # type: ignore[method-assign]
    turn, settings, trace, candidate = _make_fake_turn_inputs()

    async def _save(_stage: str, **_fields: Any) -> None:
        return None

    async def _fail(_kind: str, _msg: str) -> None:
        raise AssertionError("fail should not be called on lease cancellation")

    hooks = TurnDomainHooks(
        tutoring_profiles_fn=lambda _b, _s, _m, _i: ([candidate], {}),
        messages_tokens_fn=lambda _msgs, **_kw: 50,
        fit_messages_fn=lambda _data, q, sys_p, _limit, **_kw: [
            {"role": "system", "content": sys_p},
            {"role": "user", "content": q},
        ],
    )
    with pytest.raises(InterruptedError):
        await run_turn(
            turn,
            settings,
            time.monotonic() + 10.0,
            trace,
            _save,
            _fail,
            "zh-CN",
            ports=ports,
            hooks=hooks,
        )
    assert trace["stop_reason"] == "cancelled_by_lease"
    assert adapter.cancelled_cleanly is True


@pytest.mark.asyncio
async def test_run_turn_context_overflow_triggers_compaction_retry_via_fake_ports() -> None:
    from app.ai.harness.loop import TurnDomainHooks, TurnStopReason, run_turn

    fit_calls: list[dict[str, Any]] = []

    class _OverflowThenOkAdapter:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(self, messages, *, on_content=None, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMCallResult(
                    ok=False,
                    error={"kind": "http", "status": 400, "context_too_long": True},
                )
            if on_content is not None:
                await on_content("压缩后回答。")
            return LLMCallResult(
                ok=True,
                content="压缩后回答。",
                finish_reason="stop",
                usage={"prompt_tokens": 80, "completion_tokens": 8},
            )

    def _fit_messages(_data, q, sys_p, _limit, **kw):
        fit_calls.append({"shrink_ratio": kw.get("shrink_ratio"), "target": kw.get("target_prompt_limit")})
        content = "x" * (400 if kw.get("shrink_ratio") is None else 120)
        return [{"role": "system", "content": sys_p}, {"role": "user", "content": f"{q}:{content}"}]

    ports = FakeTurnRuntimePorts()
    ports.create_llm_adapter = lambda: _OverflowThenOkAdapter()  # type: ignore[method-assign]
    turn, settings, trace, candidate = _make_fake_turn_inputs()
    saved: list[tuple[str, dict[str, Any]]] = []

    async def _save(stage: str, **fields: Any) -> None:
        saved.append((stage, dict(fields)))

    async def _fail(_kind: str, msg: str) -> None:
        raise AssertionError(f"unexpected failure: {msg}")

    hooks = TurnDomainHooks(
        tutoring_profiles_fn=lambda _b, _s, _m, _i: ([candidate], {}),
        messages_tokens_fn=lambda msgs, **_kw: sum(len(str(m.get("content") or "")) for m in msgs),
        fit_messages_fn=_fit_messages,
    )
    stop_reason = await run_turn(
        turn,
        settings,
        time.monotonic() + 15.0,
        trace,
        _save,
        _fail,
        "zh-CN",
        ports=ports,
        hooks=hooks,
    )
    assert stop_reason is TurnStopReason.COMPLETED
    assert trace["stop_reason"] == "completed"
    assert trace["context_shrink_retry"]["triggered"] is True
    assert trace["context_shrink_retry"]["after_tokens"] < trace["context_shrink_retry"]["before_tokens"]
    assert any(fc["shrink_ratio"] == 0.55 for fc in fit_calls)
    assert [c["outcome"] for c in trace["calls"]] == ["failed", "completed"]
    assert trace["calls"][1]["retry_kind"] == "context_shrink"
    assert saved[-1][0] == "completed"
    assert saved[-1][1]["content"] == "压缩后回答。"
