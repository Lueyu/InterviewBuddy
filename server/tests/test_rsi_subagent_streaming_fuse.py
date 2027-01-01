"""Red->Green regression tests for subagent runtime streaming & TurnFuse budget propagation."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.ai.harness.loop.turn_fuse import DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS, TurnFuse
from app.ai.harness.subagents import runtime as sub_rt
from app.ai.harness.subagents.runtime import (
    SubagentCallTelemetry,
    build_subagent_llm_caller,
    build_subagent_prompt_cache_key,
)
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.llm import adapter as llm_adapter_pkg
from app.ai.llm.adapter import client as llm_client_mod
from app.ai.llm.adapter.types import LLMCallResult
from app.config import MAX_STUDY_TIMEOUT_SECONDS

_DUMMY_CFG: dict[str, Any] = {
    "provider": "openai_compatible",
    "model": "fixture-subagent",
    "base_url": "https://fixture.invalid/v1",
    "api_key": "fixture-key-subagent",
    "source": "byok",
}

_SAMPLE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "code_read_slices",
            "description": "Read code slices",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        },
    }
]


class _RecordingAdapter:
    def __init__(self, responses: list[LLMCallResult] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses or [])

    async def complete(self, messages: Any, **kwargs: Any) -> LLMCallResult:
        self.calls.append({"messages": messages, "kwargs": dict(kwargs)})
        if self._responses:
            return self._responses.pop(0)
        return LLMCallResult(ok=True, content='{"status":"ok"}', finish_reason="stop", meta={"model": "fixture"})


@pytest.mark.asyncio
async def test_subagent_caller_streams_with_turn_fuse_and_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """When wall_deadline is None, derive wall & idle budgets from settings/TurnFuse (never hardcoded 180.0)."""
    rec = _RecordingAdapter()
    monkeypatch.setattr(llm_adapter_pkg, "AgentAdapter", lambda: rec)

    async def _fake_resolve(_ctx: Any) -> tuple[dict[str, Any], str]:
        return dict(_DUMMY_CFG), "fast"

    monkeypatch.setattr(sub_rt, "resolve_subagent_llm_config", _fake_resolve)
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            subagent_deep_dive_timeout_seconds=None,
            study_timeout_seconds=720,
            study_first_content_timeout_seconds=120,
        ),
    )

    ctx = AgentToolContext(workspace_id=7, session_id=42, is_owner=True)
    sys_prompt = "You are a read-only subagent."
    expected_cache_key = build_subagent_prompt_cache_key(
        subagent_name="project_source_deep_dive",
        workspace_id=ctx.workspace_id,
        system_prompt=sys_prompt,
        tools=_SAMPLE_TOOLS,
    )
    caller = build_subagent_llm_caller(
        ctx,
        lambda: None,
        subagent_name="project_source_deep_dive",
        system_prompt=sys_prompt,
        tools=_SAMPLE_TOOLS,
        telemetry=SubagentCallTelemetry(),
    )
    msgs = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": "trace auth"}]
    res = await caller(msgs, _SAMPLE_TOOLS, "auto", 0)
    assert res.ok
    assert len(rec.calls) == 1
    kw = rec.calls[0]["kwargs"]

    assert kw.get("stream") is True
    assert kw.get("total_timeout") == pytest.approx(720.0, abs=1.0)
    assert kw.get("first_content_timeout") == pytest.approx(120.0, abs=1.0)
    assert kw.get("timeout") == pytest.approx(120.0, abs=1.0)
    assert kw["cfg"].get("stream_idle_timeout") == pytest.approx(120.0, abs=1.0)
    assert "stream_idle_timeout" not in caller.cfg  # type: ignore[attr-defined]
    assert kw.get("prompt_bundle") == "subagent:project_source_deep_dive"
    assert kw.get("prompt_cache_key") == expected_cache_key
    assert kw.get("cache_prefix") is True
    assert kw.get("tools") == _SAMPLE_TOOLS
    assert kw.get("tool_choice") == "auto"


@pytest.mark.asyncio
async def test_subagent_caller_wall_deadline_takes_precedence_and_clamps_idle_and_max(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """wall_deadline_getter overrides fallback; idle shrinks to <= total_cap; total_cap <= MAX_STUDY_TIMEOUT_SECONDS."""
    rec = _RecordingAdapter()
    monkeypatch.setattr(llm_adapter_pkg, "AgentAdapter", lambda: rec)

    async def _fake_resolve(_ctx: Any) -> tuple[dict[str, Any], str]:
        return dict(_DUMMY_CFG), "fast"

    monkeypatch.setattr(sub_rt, "resolve_subagent_llm_config", _fake_resolve)
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            subagent_deep_dive_timeout_seconds=300.0,
            study_timeout_seconds=1800,
            study_first_content_timeout_seconds=180,
        ),
    )

    ctx = AgentToolContext(workspace_id=3, session_id=11, is_owner=True)

    # 1. Explicit subagent_deep_dive_timeout_seconds used when dl is None
    c_cfg_fallback = build_subagent_llm_caller(
        ctx, lambda: None, subagent_name="code_explorer", system_prompt="sys", tools=[], telemetry=SubagentCallTelemetry()
    )
    await c_cfg_fallback([{"role": "user", "content": "hi"}], None, None, 0)
    kw0 = rec.calls[-1]["kwargs"]
    assert kw0.get("stream") is True
    assert kw0.get("total_timeout") == pytest.approx(300.0, abs=1.0)
    assert kw0.get("first_content_timeout") == pytest.approx(180.0, abs=1.0)
    assert kw0["cfg"].get("stream_idle_timeout") == pytest.approx(180.0, abs=1.0)

    # 2. Explicit tight wall_deadline (0.8s left) overrides fallback AND shrinks idle_cap <= total_cap
    c_tight = build_subagent_llm_caller(
        ctx,
        lambda: time.monotonic() + 0.8,
        subagent_name="code_explorer",
        system_prompt="sys",
        tools=[],
        telemetry=SubagentCallTelemetry(),
    )
    await c_tight([{"role": "user", "content": "hi"}], None, None, 0)
    kw1 = rec.calls[-1]["kwargs"]
    assert kw1.get("stream") is True
    assert 0.5 <= kw1.get("total_timeout", 0.0) <= 0.85
    assert 0.5 <= kw1.get("first_content_timeout", 0.0) <= kw1["total_timeout"]
    assert kw1["cfg"].get("stream_idle_timeout") == pytest.approx(kw1["first_content_timeout"], abs=0.01)
    assert kw1.get("timeout") == pytest.approx(kw1["first_content_timeout"], abs=0.01)

    # 3. Oversized wall_deadline clamped to MAX_STUDY_TIMEOUT_SECONDS (adapter rejects > MAX)
    c_huge = build_subagent_llm_caller(
        ctx,
        lambda: time.monotonic() + MAX_STUDY_TIMEOUT_SECONDS + 900.0,
        subagent_name="code_explorer",
        system_prompt="sys",
        tools=[],
        telemetry=SubagentCallTelemetry(),
    )
    await c_huge([{"role": "user", "content": "hi"}], None, None, 0)
    kw2 = rec.calls[-1]["kwargs"]
    assert kw2.get("stream") is True
    assert kw2.get("total_timeout") == pytest.approx(float(MAX_STUDY_TIMEOUT_SECONDS), abs=0.1)
    assert kw2.get("first_content_timeout") == pytest.approx(180.0, abs=0.5)

    # 4. Expired deadline returns timeout without calling adapter
    before = len(rec.calls)
    c_expired = build_subagent_llm_caller(
        ctx,
        lambda: time.monotonic() + 0.2,
        subagent_name="code_explorer",
        system_prompt="sys",
        tools=[],
        telemetry=SubagentCallTelemetry(),
    )
    res_exp = await c_expired([{"role": "user", "content": "hi"}], None, None, 0)
    assert not res_exp.ok and (res_exp.error or {}).get("kind") == "timeout"
    assert len(rec.calls) == before


@pytest.mark.asyncio
async def test_subagent_caller_real_adapter_sse_tool_calls_and_idle_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real AgentAdapter + ChatCompletionStream verifies SSE tool_calls assembly and fast idle watchdog fail."""

    async def _fake_resolve(_ctx: Any) -> tuple[dict[str, Any], str]:
        return dict(_DUMMY_CFG), "fast"

    async def _fake_reserve(*_a: Any, **_kw: Any) -> int:
        return 1

    async def _fake_settle(*_a: Any, **_kw: Any) -> Any:
        return SimpleNamespace(actual_nano_cny=0, cache_savings_nano_cny=0, billing_mode="token_only", state="settled")

    async def _fake_metric(self: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(sub_rt, "resolve_subagent_llm_config", _fake_resolve)
    monkeypatch.setattr(llm_adapter_pkg, "reserve", _fake_reserve)
    monkeypatch.setattr(llm_adapter_pkg, "settle", _fake_settle)
    monkeypatch.setattr(llm_adapter_pkg.ModelOutboundPolicy, "deployment", lambda: SimpleNamespace(endpoint=lambda _u: None))
    monkeypatch.setattr(llm_client_mod.AgentAdapter, "_record_metric", _fake_metric)

    # A. Streaming tool_calls + reasoning + cached usage round-trip
    seen_payloads: list[dict[str, Any]] = []

    class _ToolStreamBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            events = [
                {"id": "r1", "model": "fixture-subagent", "choices": [{"index": 0, "delta": {"reasoning_content": "checking auth"}}]},
                {
                    "id": "r1",
                    "model": "fixture-subagent",
                    "choices": [{
                        "index": 0,
                        "delta": {"tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": {"name": "code_read", "arguments": '{"path":'}}]},
                    }],
                },
                {
                    "id": "r1",
                    "model": "fixture-subagent",
                    "choices": [{
                        "index": 0,
                        "delta": {"tool_calls": [{"index": 0, "function": {"name": "_slices", "arguments": '"app.py"}'}}]},
                        "finish_reason": "tool_calls",
                    }],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "prompt_tokens_details": {"cached_tokens": 80}},
                },
            ]
            for ev in events:
                yield f"data: {json.dumps(ev)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

    def _tool_handler(req: httpx.Request) -> httpx.Response:
        seen_payloads.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_ToolStreamBody())

    monkeypatch.setattr(
        llm_adapter_pkg,
        "model_client",
        lambda _url, timeout=None, event_hooks=None: httpx.AsyncClient(
            transport=httpx.MockTransport(_tool_handler), timeout=timeout, event_hooks=event_hooks
        ),
    )

    ctx = AgentToolContext(workspace_id=9, session_id=99, is_owner=True)
    caller_ok = build_subagent_llm_caller(
        ctx,
        lambda: time.monotonic() + 30.0,
        subagent_name="project_source_deep_dive",
        system_prompt="sys",
        tools=_SAMPLE_TOOLS,
        telemetry=SubagentCallTelemetry(),
    )
    res_ok = await caller_ok([{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}], _SAMPLE_TOOLS, "auto", 0)
    assert res_ok.ok, res_ok
    assert seen_payloads[0].get("stream") is True
    assert len(res_ok.tool_calls) == 1
    assert res_ok.tool_calls[0].id == "call_1"
    assert res_ok.tool_calls[0].name == "code_read_slices"
    assert json.loads(res_ok.tool_calls[0].arguments) == {"path": "app.py"}
    assert res_ok.meta.get("cached_tokens") == 80
    assert res_ok.meta.get("_transient_reasoning_content") == "checking auth"

    # B. Stalled SSE stream fails fast with stream_idle_timeout (well below total_timeout)
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            subagent_deep_dive_timeout_seconds=None,
            study_timeout_seconds=600,
            study_first_content_timeout_seconds=1.0,
        ),
    )

    class _StalledStreamBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield (
                "data: "
                + json.dumps({"id": "r2", "model": "fixture-subagent", "choices": [{"index": 0, "delta": {"reasoning_content": "thinking..."}}]})
                + "\n\n"
            ).encode("utf-8")
            await asyncio.sleep(5.0)

    monkeypatch.setattr(
        llm_adapter_pkg,
        "model_client",
        lambda _url, timeout=None, event_hooks=None: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_StalledStreamBody())
            ),
            timeout=timeout,
            event_hooks=event_hooks,
        ),
    )

    caller_stall = build_subagent_llm_caller(
        ctx,
        lambda: time.monotonic() + 30.0,
        subagent_name="project_source_deep_dive",
        system_prompt="sys",
        tools=_SAMPLE_TOOLS,
        telemetry=SubagentCallTelemetry(),
    )
    t0 = time.monotonic()
    res_stall = await caller_stall([{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}], _SAMPLE_TOOLS, "auto", 0)
    elapsed = time.monotonic() - t0
    assert not res_stall.ok
    assert (res_stall.error or {}).get("kind") == "timeout"
    assert res_stall.meta.get("stream_error") == "stream_idle_timeout"
    assert elapsed < 3.0, f"Expected fast idle-timeout abort, took {elapsed:.2f}s"


@pytest.mark.asyncio
async def test_subagent_caller_fallback_uses_turn_fuse_default_if_settings_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When settings raise, fall back to TurnFuse / MAX_STUDY_TIMEOUT_SECONDS rather than hardcoded 180.0."""
    rec = _RecordingAdapter()
    monkeypatch.setattr(llm_adapter_pkg, "AgentAdapter", lambda: rec)

    async def _fake_resolve(_ctx: Any) -> tuple[dict[str, Any], str]:
        return dict(_DUMMY_CFG), "fast"

    def _boom():
        raise RuntimeError("settings unavailable")

    monkeypatch.setattr(sub_rt, "resolve_subagent_llm_config", _fake_resolve)
    monkeypatch.setattr("app.config.get_settings", _boom)

    ctx = AgentToolContext(workspace_id=1, session_id=1, is_owner=True)
    caller = build_subagent_llm_caller(
        ctx, lambda: None, subagent_name="code_explorer", system_prompt="sys", tools=[], telemetry=SubagentCallTelemetry()
    )
    await caller([{"role": "user", "content": "q"}], None, None, 0)
    kw = rec.calls[0]["kwargs"]
    expected_idle = TurnFuse(wall_deadline=time.monotonic() + MAX_STUDY_TIMEOUT_SECONDS).effective_stream_idle_timeout()
    assert kw.get("stream") is True
    assert kw.get("total_timeout") == pytest.approx(float(MAX_STUDY_TIMEOUT_SECONDS), abs=1.0)
    assert kw.get("first_content_timeout") == pytest.approx(DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS, abs=1.0)
    assert kw["cfg"].get("stream_idle_timeout") == pytest.approx(expected_idle, abs=1.0)
