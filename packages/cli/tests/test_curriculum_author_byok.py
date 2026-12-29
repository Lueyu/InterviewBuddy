"""Regression tests for local Edge curriculum authoring BYOK forwarding, SSE streaming, and thinking retry."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from interviewbuddy_cli.byok_sync import ModelExecutionPlan
from interviewbuddy_cli.curriculum_author import _LocalAuthorTurnFuse, _build_local_author_llm_callable
from interviewbuddy_cli.local_agent_llm import build_byok_llm_caller


def _sse_response(chunks: list[dict[str, Any]], *, status_code: int = 200) -> httpx.Response:
    body = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(status_code, content=body.encode("utf-8"), headers={"Content-Type": "text/event-stream"})


@pytest.mark.asyncio
async def test_forwarded_byok_override_builds_plan_a_and_streams_without_magic_max_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cloud-forwarded `byok_override` must construct `ModelExecutionPlan(plan='A', ...)` and stream cleanly."""
    captured: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured.append(payload)
        return _sse_response(
            [
                {"model": "qwen4-max", "choices": [{"delta": {"reasoning_content": "先拆解物理保险丝结构"}}]},
                {"model": "qwen4-max", "choices": [{"delta": {"content": '{"title":"05B"}'}, "finish_reason": "stop"}]},
                {"model": "qwen4-max", "choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200}},
            ]
        )

    transport = httpx.MockTransport(_handler)
    real_build = build_byok_llm_caller

    def _patched_build(plan: ModelExecutionPlan, **kwargs: Any) -> Any:
        assert plan.plan == "A"
        assert plan.source == "edge_forwarded_byok"
        assert plan.direct_vendor_call is True
        client = httpx.Client(transport=transport)
        return real_build(plan, http_client=client, **kwargs)

    monkeypatch.setattr("interviewbuddy_cli.curriculum_author.build_byok_llm_caller", _patched_build)

    callable_llm = _build_local_author_llm_callable(
        tmp_path,
        byok_override={
            "provider": "custom",
            "base_url": "https://mock.example/v1",
            "model": "qwen4-max",
            "api_key": "sk-local-test-only",
        },
        fuse=_LocalAuthorTurnFuse(max_wall_seconds=120.0),
    )
    assert callable_llm is not None

    reply = await callable_llm([{"role": "user", "content": "生成 05B 交互精讲"}], None)
    assert reply.ok is True
    assert reply.content == '{"title":"05B"}'
    assert reply.tokens_used == 200
    assert len(captured) == 1
    assert captured[0].get("stream") is True
    assert "max_tokens" not in captured[0]


@pytest.mark.asyncio
async def test_local_author_retries_once_with_thinking_disabled_on_reasoning_exhaustion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When streaming reasoning exhausts output with empty content, auto-retry once with `enable_thinking=False`."""
    captured: list[dict[str, Any]] = []
    progress_events: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured.append(payload)
        if len(captured) == 1:
            return _sse_response(
                [
                    {"model": "qwen4-max", "choices": [{"delta": {"reasoning_content": "长思考..." * 50}}]},
                    {"model": "qwen4-max", "choices": [{"delta": {}, "finish_reason": "length"}]},
                    {"model": "qwen4-max", "choices": [], "usage": {"total_tokens": 16000}},
                ]
            )
        return _sse_response(
            [
                {"model": "qwen4-max", "choices": [{"delta": {"content": '{"html":"<main>ok</main>"}'}, "finish_reason": "stop"}]},
                {"model": "qwen4-max", "choices": [], "usage": {"total_tokens": 2400}},
            ]
        )

    transport = httpx.MockTransport(_handler)
    real_build = build_byok_llm_caller

    def _patched_build(plan: ModelExecutionPlan, **kwargs: Any) -> Any:
        client = httpx.Client(transport=transport)
        return real_build(plan, http_client=client, **kwargs)

    monkeypatch.setattr("interviewbuddy_cli.curriculum_author.build_byok_llm_caller", _patched_build)

    async def _progress(stage: str, msg: str, pct: int, extra: dict[str, Any]) -> None:
        del pct, extra
        progress_events.append((stage, msg))

    callable_llm = _build_local_author_llm_callable(
        tmp_path,
        byok_override={
            "provider": "custom",
            "base_url": "https://mock.example/v1",
            "model": "qwen4-max",
            "api_key": "sk-local-test-only",
        },
        fuse=_LocalAuthorTurnFuse(max_wall_seconds=120.0),
        progress_cb=_progress,
    )
    assert callable_llm is not None

    reply = await callable_llm([{"role": "user", "content": "生成 05B 交互精讲"}], None)
    assert reply.ok is True
    assert reply.content == '{"html":"<main>ok</main>"}'
    assert reply.tokens_used == 18400
    assert len(captured) == 2
    assert "enable_thinking" not in captured[0]
    assert captured[1].get("enable_thinking") is False
    assert any("直出模式重试" in msg for _, msg in progress_events)


@pytest.mark.asyncio
async def test_build_byok_llm_caller_stream_marks_empty_reasoning_exhaustion_as_failure() -> None:
    """Streaming caller must never return `ok=True` when reasoning finishes with `length` and empty content."""

    def _handler(_request: httpx.Request) -> httpx.Response:
        return _sse_response(
            [
                {"model": "qwen4-max", "choices": [{"delta": {"reasoning_content": "only thinking"}}]},
                {"model": "qwen4-max", "choices": [{"delta": {}, "finish_reason": "length"}]},
            ]
        )

    plan = ModelExecutionPlan(
        plan="A",
        source="unit_test",
        direct_vendor_call=True,
        provider="custom",
        base_url="https://mock.example/v1",
        model="qwen4-max",
        api_key="sk-test",
    )
    caller = build_byok_llm_caller(plan, http_client=httpx.Client(transport=httpx.MockTransport(_handler)), stream=True)
    res = await caller([{"role": "user", "content": "hi"}], [])
    assert res.ok is False
    assert res.finish_reason == "length"
    assert res.reasoning_chars > 0
    assert res.error and "深度思考" in res.error


@pytest.mark.asyncio
async def test_build_byok_llm_caller_stream_fails_on_inband_error_and_empty_stream() -> None:
    """SSE HTTP 200 in-band error frames and empty streams must fail explicitly (never silent ok=True)."""
    plan = ModelExecutionPlan(
        plan="A",
        source="unit_test",
        direct_vendor_call=True,
        provider="custom",
        base_url="https://mock.example/v1",
        model="qwen4-max",
        api_key="sk-test",
    )

    def _err_handler(_request: httpx.Request) -> httpx.Response:
        return _sse_response([{"error": {"message": "Rate limit exceeded for sk-secret1234567890"}}])

    err_caller = build_byok_llm_caller(
        plan, http_client=httpx.Client(transport=httpx.MockTransport(_err_handler)), stream=True
    )
    err_res = await err_caller([{"role": "user", "content": "hi"}], [])
    assert err_res.ok is False
    assert err_res.error and "Rate limit" in err_res.error
    assert "sk-secret1234567890" not in err_res.error

    def _empty_handler(_request: httpx.Request) -> httpx.Response:
        return _sse_response([])

    empty_caller = build_byok_llm_caller(
        plan, http_client=httpx.Client(transport=httpx.MockTransport(_empty_handler)), stream=True
    )
    empty_res = await empty_caller([{"role": "user", "content": "hi"}], [])
    assert empty_res.ok is False
    assert empty_res.error and "空流" in empty_res.error

