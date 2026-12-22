"""TDD regressions for multi-round ReAct thinking, cache-aware token budget, Edge LLM proxy, and SSE timeline."""
from __future__ import annotations

import asyncio
import contextvars
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import httpx
import pytest

from app.ai.harness.loop.react import run_bounded_react_loop
from app.ai.harness.loop.react_helpers import BoundedReActBudget
from app.ai.harness.tools import AgentToolContext
from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.ai.llm.stream import ChatCompletionStream
from app.domains.devices.ws_hub import EdgeWsHub
from app.domains.devices.ws_llm_dispatch import dispatch_edge_llm_via_hub, register_hub_with_llm_bridge
from app.domains.study.chat import channels as chat_channels


class _FakeAsyncSession:
    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


def _fake_session_factory():
    @asynccontextmanager
    async def _ctx():
        yield _FakeAsyncSession()

    return _ctx()


@pytest.mark.asyncio
async def test_react_token_budget_does_not_double_count_cached_prefix_across_rounds():
    """Bug 1: A 35k-token conversation prefix must NOT trip a 64k budget after 1 tool round."""
    tool_schema = [
        {
            "type": "function",
            "function": {
                "name": "describe_capabilities",
                "description": "Inspect capabilities",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
        }
    ]
    seen_choices: list[str | None] = []

    async def _tool_exec(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": True, "round": round_no})},
            ReActStepRecord(
                round_no=round_no,
                tool_call_id=tc_id,
                tool_name=tc_name,
                side_effect_level="READ_ONLY",
                status="ok",
                elapsed_ms=5.0,
            ),
            None,
        )

    async def _multi_round_caller(msgs, tools, tool_choice, round_no):
        seen_choices.append(tool_choice)
        if round_no < 3:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(
                    ToolCallItem(
                        id=f"tc_r{round_no}",
                        name="describe_capabilities",
                        arguments=json.dumps({"query": f"probe-{round_no}"}),
                    ),
                ),
                usage={
                    "prompt_tokens": 35_000 + round_no * 2_000,
                    "completion_tokens": 800,
                    "total_tokens": 35_800 + round_no * 2_000,
                    "cached_tokens": 35_000 + max(0, round_no - 1) * 2_000,
                },
                meta={"cached_tokens": 35_000 + max(0, round_no - 1) * 2_000},
            )
        return LLMCallResult(
            ok=True,
            content="经过 3 轮工具查证后的最终结论。",
            finish_reason="stop",
            usage={
                "prompt_tokens": 41_000,
                "completion_tokens": 1_000,
                "total_tokens": 42_000,
                "cached_tokens": 39_000,
            },
            meta={"cached_tokens": 39_000},
        )

    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(ToolCallItem(id="tc_r0", name="describe_capabilities", arguments='{"query":"probe-0"}'),),
        usage={"prompt_tokens": 35_000, "completion_tokens": 800, "total_tokens": 35_800},
    )
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "deep check"}],
        tools=tool_schema,
        llm_caller=_multi_round_caller,
        session_factory=_fake_session_factory,
        ctx=AgentToolContext(workspace_id=1),
        allow_visual_tools=False,
        include_proposal_tools=False,
        budget=BoundedReActBudget(max_rounds=6, max_tool_calls=12, max_total_tokens=64_000),
        tool_executor=_tool_exec,
    )
    assert outcome.stop_reason == "completed"
    assert outcome.rounds_used == 3
    assert seen_choices == ["auto", "auto", "auto"]
    assert "最终结论" in outcome.final_text


@pytest.mark.asyncio
async def test_react_token_budget_also_deduplicates_static_prefix_when_provider_omits_cached_tokens():
    """Bug 1b: Even when a relay omits `cached_tokens`, repeated prompt prefix must not force a 1-round stop."""
    tool_schema = [
        {
            "type": "function",
            "function": {
                "name": "describe_capabilities",
                "description": "Inspect capabilities",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
        }
    ]

    async def _tool_exec(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": True, "round": round_no})},
            ReActStepRecord(
                round_no=round_no,
                tool_call_id=tc_id,
                tool_name=tc_name,
                side_effect_level="READ_ONLY",
                status="ok",
                elapsed_ms=4.0,
            ),
            None,
        )

    async def _caller_no_cache_field(msgs, tools, tool_choice, round_no):
        assert tool_choice == "auto"
        if round_no < 3:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(
                    ToolCallItem(
                        id=f"nc_r{round_no}",
                        name="describe_capabilities",
                        arguments=json.dumps({"query": f"step-{round_no}"}),
                    ),
                ),
                usage={
                    "prompt_tokens": 36_000 + round_no * 1_500,
                    "completion_tokens": 700,
                    "total_tokens": 36_700 + round_no * 1_500,
                },
            )
        return LLMCallResult(
            ok=True,
            content="无 cached_tokens 字段时也能完成 3 轮 ReAct。",
            finish_reason="stop",
            usage={"prompt_tokens": 40_500, "completion_tokens": 900, "total_tokens": 41_400},
        )

    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(ToolCallItem(id="nc_r0", name="describe_capabilities", arguments='{"query":"step-0"}'),),
        usage={"prompt_tokens": 36_000, "completion_tokens": 700, "total_tokens": 36_700},
    )
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "check"}],
        tools=tool_schema,
        llm_caller=_caller_no_cache_field,
        session_factory=_fake_session_factory,
        ctx=AgentToolContext(workspace_id=1),
        allow_visual_tools=False,
        include_proposal_tools=False,
        budget=BoundedReActBudget(max_rounds=6, max_tool_calls=12, max_total_tokens=64_000),
        tool_executor=_tool_exec,
    )
    assert outcome.stop_reason == "completed"
    assert outcome.rounds_used == 3


@pytest.mark.asyncio
async def test_edge_ws_llm_dispatch_and_transport_preserve_reasoning_and_tool_calls_finish_reason():
    """Bug 2: Edge Daemon LLM calls must preserve reasoning_content and finish_reason='tool_calls' for Round 2."""
    hub = EdgeWsHub()
    register_hub_with_llm_bridge(hub)

    async def _fake_send(frame: dict[str, Any]) -> None:
        if frame.get("type") == "rpc_request" and frame.get("method") == "llm_complete":
            req_id = frame["request_id"]
            # Simulate even an older daemon that streams reasoning deltas but omits reasoning_content/finish_reason in rpc_result
            hub.handle_rpc_frame(
                801,
                {"type": "rpc_stream", "request_id": req_id, "delta": {"reasoning": "先分析调用链，"}},
            )
            hub.handle_rpc_frame(
                801,
                {"type": "rpc_stream", "request_id": req_id, "delta": {"reasoning": "再决定查哪个文件。"}},
            )
            hub.handle_rpc_frame(
                801,
                {
                    "type": "rpc_result",
                    "request_id": req_id,
                    "result": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_edge_1",
                                "type": "function",
                                "function": {"name": "describe_capabilities", "arguments": '{"query":"x"}'},
                            }
                        ],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140},
                    },
                },
            )

    async def _fake_close(_code: int, _reason: str) -> None:
        return None

    await hub.register_connection(
        device_id=801,
        workspace_id=9,
        account_id=None,
        device_name="Dev-PC",
        capabilities=["wss", "local_llm_proxy"],
        send_json=_fake_send,
        close_ws=_fake_close,
    )
    await hub.handle_hello(
        801,
        {
            "type": "hello",
            "protocol_version": 2,
            "rpc_methods": ["llm_complete"],
            "local_models": [
                {
                    "provider": "deepseek",
                    "model": "deepseek-reasoner",
                    "base_url_host": "api.deepseek.com",
                    "is_default": True,
                }
            ],
        },
    )

    # Direct hub dispatch preserves reasoning_content & finish_reason='tool_calls'
    seen_reasoning: list[str] = []
    res_hub = await dispatch_edge_llm_via_hub(
        hub,
        workspace_id=9,
        provider="deepseek",
        model="deepseek-reasoner",
        payload={"messages": [{"role": "user", "content": "hi"}]},
        stream=True,
        on_reasoning=lambda txt: seen_reasoning.append(txt),
    )
    assert res_hub["ok"] is True
    assert res_hub["finish_reason"] == "tool_calls"
    assert res_hub["reasoning_content"] == "先分析调用链，再决定查哪个文件。"
    assert "".join(seen_reasoning) == "先分析调用链，再决定查哪个文件。"

    # Transport layer propagates _transient_reasoning_content into call_meta for react.py Round 2
    from app.ai.llm.adapter.transport import execute_transport_call

    call_meta: dict[str, Any] = {"workspace_id": 9}
    out = await execute_transport_call(
        cfg={
            "transport": "edge_daemon",
            "workspace_id": 9,
            "device_id": 801,
            "provider": "deepseek",
            "model": "deepseek-reasoner",
        },
        headers={},
        payload={"messages": [{"role": "user", "content": "hi"}]},
        tools=[{"type": "function", "function": {"name": "describe_capabilities", "parameters": {"type": "object"}}}],
        stream=True,
        timeout=30.0,
        total_timeout=30.0,
        first_content_timeout=None,
        on_content=None,
        on_reasoning=None,
        call_meta=call_meta,
        t0=0.0,
        record_transport_event=None,
        record_response_headers=None,
    )
    assert out["ok"] is True
    assert call_meta["finish_reason"] == "tool_calls"
    assert call_meta.get("_transient_reasoning_content") == "先分析调用链，再决定查哪个文件。"
    hub.clear()


@pytest.mark.asyncio
async def test_only_visual_round_still_allows_new_non_visual_tool_followup():
    """Bug 3: After a render_visual round, a new non-visual tool call in Round 2 must NOT be dropped."""
    from app.domains.study.teaching_tools import TEACHING_VISUAL_TOOLS

    non_visual_tool = {
        "type": "function",
        "function": {
            "name": "describe_capabilities",
            "description": "Inspect capabilities",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
        },
    }
    tools = [TEACHING_VISUAL_TOOLS[0], non_visual_tool]
    executed_non_visual: list[str] = []

    async def _tool_exec(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        executed_non_visual.append(tc_name)
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": True, "evidence": "verified"})},
            ReActStepRecord(
                round_no=round_no,
                tool_call_id=tc_id,
                tool_name=tc_name,
                side_effect_level="READ_ONLY",
                status="ok",
                elapsed_ms=3.0,
            ),
            None,
        )

    async def _caller(msgs, passed_tools, tool_choice, round_no):
        if round_no == 1:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(
                    ToolCallItem(
                        id="tc_non_vis_r2",
                        name="describe_capabilities",
                        arguments='{"query":"check-after-visual"}',
                    ),
                ),
                usage={"total_tokens": 120},
            )
        return LLMCallResult(
            ok=True,
            content="先画图再补查证后的完整回答。",
            finish_reason="stop",
            usage={"total_tokens": 150},
        )

    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(
            ToolCallItem(
                id="tc_vis_r1",
                name="render_analogy_card",
                arguments=json.dumps(
                    {
                        "title": "缓存一致类比",
                        "summary": "摘要",
                        "core_intuition": "直觉",
                        "analogy": "类比",
                    },
                    ensure_ascii=False,
                ),
            ),
        ),
        usage={"total_tokens": 100},
    )
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "解释并核对"}],
        tools=tools,
        llm_caller=_caller,
        session_factory=_fake_session_factory,
        ctx=AgentToolContext(workspace_id=1),
        allow_visual_tools=True,
        include_proposal_tools=False,
        budget=BoundedReActBudget(max_rounds=5, max_tool_calls=12, max_total_tokens=64_000, max_visual_followup_retries=0),
        tool_executor=_tool_exec,
    )
    assert outcome.stop_reason == "completed"
    assert outcome.rounds_used == 2
    assert executed_non_visual == ["describe_capabilities"]
    assert "完整回答" in outcome.final_text


@pytest.mark.asyncio
async def test_stream_preserves_reasoning_content_when_tool_calls_arrive_with_stop_finish_reason():
    """Bug 4a: Gateways returning tool_calls with finish_reason='stop' must still preserve reasoning_content."""
    events = [
        {
            "id": "cmpl_stop_tc",
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "reasoning_content": "先推理再调用工具"},
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "cmpl_stop_tc",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "search_knowledge", "arguments": '{"query":"rag"}'},
                            }
                        ]
                    },
                    "finish_reason": "stop",
                }
            ],
        },
    ]
    sse_bytes = "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events) + "data: [DONE]\n\n"

    async def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse_bytes.encode("utf-8"),
        )

    transport = httpx.MockTransport(_handler)
    meta: dict[str, Any] = {}
    reader = ChatCompletionStream(meta, started_at=0.0, allow_tools=True)
    async with httpx.AsyncClient(transport=transport) as client:
        async with client.stream("POST", "https://example.test/v1/chat/completions") as resp:
            out = await reader.read(resp)

    assert len(out["tool_calls"]) == 1
    assert out.get("reasoning_content") == "先推理再调用工具"


@pytest.mark.asyncio
async def test_channels_publish_terminal_preserves_process_timeline_in_live_sse(monkeypatch):
    """Bug 4b: Terminal publish() mutates values['coach'] to jsonb_set, so live_payload must still emit process_timeline."""
    published: list[tuple[int, dict[str, Any]]] = []

    class _FakeRow:
        _mapping = {
            "id": 77,
            "status": "completed",
            "content": "最终回复",
            "model": "deepseek-reasoner",
            "attempt": 1,
            "error": None,
        }
        status = "completed"

    class _FakeExecResult:
        rowcount = 1

        def one_or_none(self):
            return _FakeRow()

    class _FakeDBSession:
        async def execute(self, _stmt):
            return _FakeExecResult()

        async def commit(self):
            return None

    @asynccontextmanager
    async def _fake_sl():
        yield _FakeDBSession()

    class _FakePkg:
        SessionLocal = staticmethod(_fake_sl)

    monkeypatch.setattr(chat_channels, "_pkg", lambda: _FakePkg())
    monkeypatch.setattr(chat_channels, "_publish_live", lambda mid, snap: published.append((mid, snap)))

    timeline = [{"id": "thought:r0", "kind": "thought", "round": 0, "status": "done", "text": "第一轮思考", "elapsed_ms": 200}]
    meta = {"total_ms": 500, "thinking_ms": 200, "tool_count": 0, "error_count": 0, "has_thought": True}
    ok = await chat_channels.publish(
        77,
        1,
        status="completed",
        content="最终回复",
        coach={"trace": {"stage": "completed"}, "process_timeline": timeline, "process_meta": meta},
    )
    assert ok is True
    assert len(published) == 1
    _, payload = published[0]
    assert payload.get("process_timeline") == timeline
    assert payload.get("process_meta") == meta


@pytest.mark.asyncio
async def test_react_token_budget_still_stops_truly_runaway_uncached_token_growth():
    """Bug 1 guard: Genuine massive new observation + completion growth must still trip `token_budget_exhausted`."""
    tool_schema = [
        {
            "type": "function",
            "function": {
                "name": "describe_capabilities",
                "description": "Inspect capabilities",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
        }
    ]

    async def _tool_exec(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": True, "round": round_no})},
            ReActStepRecord(
                round_no=round_no,
                tool_call_id=tc_id,
                tool_name=tc_name,
                side_effect_level="READ_ONLY",
                status="ok",
                elapsed_ms=2.0,
            ),
            None,
        )

    seen_choices: list[str | None] = []

    async def _runaway_caller(msgs, tools, tool_choice, round_no):
        seen_choices.append(tool_choice)
        if tool_choice == "none":
            return LLMCallResult(ok=True, content="预算耗尽收敛。", finish_reason="stop", usage={"prompt_tokens": 60_000, "completion_tokens": 500})
        return LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id=f"run_{round_no}", name="describe_capabilities", arguments=json.dumps({"query": f"huge-{round_no}"})),),
            usage={"prompt_tokens": 30_000 + round_no * 20_000, "completion_tokens": 15_000},
        )

    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(ToolCallItem(id="run_0", name="describe_capabilities", arguments='{"query":"huge-0"}'),),
        usage={"prompt_tokens": 30_000, "completion_tokens": 5_000},
    )
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}],
        tools=tool_schema,
        llm_caller=_runaway_caller,
        session_factory=_fake_session_factory,
        ctx=AgentToolContext(workspace_id=1),
        allow_visual_tools=False,
        include_proposal_tools=False,
        budget=BoundedReActBudget(max_rounds=6, max_tool_calls=12, max_total_tokens=64_000),
        tool_executor=_tool_exec,
    )
    assert outcome.stop_reason == "token_budget_exhausted"
    assert seen_choices[-1] == "none"


@pytest.mark.asyncio
async def test_edge_query_evidence_bridges_wss_progress_frames_into_live_process_timeline(monkeypatch):
    """Step 2a: `edge_code.query_evidence` forwards WSS `rpc_progress` frames into active ProcessTimeline (scrubbed)."""
    from app.ai.harness.loop.process_timeline import ProcessTimelineCollector, use_timeline_progress_hook
    from app.domains.project import edge_code_workflow as ecw

    hub = EdgeWsHub()

    async def _fake_send(frame: dict[str, Any]) -> None:
        if frame.get("type") == "rpc_request" and frame.get("method") == "query_local_code_evidence":
            req_id = frame["request_id"]

            # Simulate real production Edge WS receiver running in a completely isolated ContextVar task!
            async def _ws_receiver_task() -> None:
                hub.handle_rpc_frame(
                    901,
                    {
                        "type": "rpc_progress",
                        "request_id": req_id,
                        "progress": {
                            "stage": "exploring",
                            "step": 1,
                            "detail": "[主代理] 正在制定探索策略… sk-live-secret1234567890abcd",
                        },
                    },
                )
                hub.handle_rpc_frame(
                    901,
                    {
                        "type": "rpc_progress",
                        "request_id": req_id,
                        "progress": {
                            "stage": "exploring",
                            "step": 1,
                            "detail": "[主代理] 并发精读源码(react.py, stream_runner.py)",
                        },
                    },
                )
                hub.handle_rpc_frame(
                    901,
                    {
                        "type": "rpc_result",
                        "request_id": req_id,
                        "result": {
                            "repo": "agent-interview",
                            "answer": "已核验 react.py 多轮循环",
                            "citations": [
                                {"path": "server/app/ai/harness/loop/react.py", "line_start": 133, "line_end": 150, "symbol": "run_bounded_react_loop", "claim": "multi-round loop"}
                            ],
                            "llm_calls": 2,
                            "tokens_used": 900,
                        },
                    },
                )

            asyncio.create_task(_ws_receiver_task(), context=contextvars.Context())

    async def _fake_close(_code: int, _reason: str) -> None:
        return None

    await hub.register_connection(
        device_id=901,
        workspace_id=12,
        account_id=None,
        device_name="Lueyu-Laptop",
        capabilities=["wss", "source_disclosure_v1"],
        send_json=_fake_send,
        close_ws=_fake_close,
    )
    await hub.handle_hello(
        901,
        {
            "type": "hello",
            "protocol_version": 2,
            "rpc_methods": ["query_local_code_evidence"],
            "authorized_roots": ["agent-interview:agent-interview"],
        },
    )
    monkeypatch.setattr(ecw, "get_edge_ws_hub", lambda: hub)

    async def _fake_byok(_session, *, workspace_id: int, is_owner: bool):
        return {"provider": "deepseek", "model": "deepseek-chat", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-test"}

    monkeypatch.setattr(ecw, "resolve_edge_forwardable_byok", _fake_byok)

    collector = ProcessTimelineCollector()

    def _hook(ev: dict[str, Any]) -> None:
        if ev.get("kind") == "progress_note":
            collector.record_progress_note(1, str(ev.get("detail") or ""), key=ev.get("key"))

    with use_timeline_progress_hook(_hook):
        out = await ecw.edge_query_evidence_wf(
            _FakeAsyncSession(),  # type: ignore[arg-type]
            AgentToolContext(workspace_id=12, is_owner=True),
            {"repo": "agent-interview", "question": "react loop 怎么工作？"},
        )
    assert out["ok"] is True
    snap = collector.snapshot()
    texts = [it["text"] for it in snap if it.get("kind") == "thought"]
    assert len(texts) == 2
    assert "正在制定探索策略" in texts[0]
    assert "sk-live-secret1234567890abcd" not in texts[0]
    assert "精读源码(react.py, stream_runner.py)" in texts[1]
    hub.clear()


@pytest.mark.asyncio
async def test_deep_dive_project_source_bridges_subagent_steps_and_thoughts_to_timeline():
    """Step 2b: `project_source_deep_dive` subagent emits tool_start/tool_done & reasoning into active timeline hook."""
    from app.ai.harness.loop.process_timeline import ProcessTimelineCollector, use_timeline_progress_hook
    from app.ai.harness.subagents.project_deep_dive import run_project_deep_dive_subagent

    collector = ProcessTimelineCollector()
    raw_events: list[dict[str, Any]] = []

    def _hook(ev: dict[str, Any]) -> None:
        raw_events.append(dict(ev))
        kind = ev.get("kind")
        if kind == "tool_start":
            collector.start_tool(int(ev.get("round") or 1), str(ev.get("tc_id") or ""), str(ev.get("tool") or "tool"), ev.get("args"))
        elif kind == "tool_done":
            step_obj = ev["step"]
            tc_override = str(ev.get("tc_id") or "")
            if tc_override:
                step_obj = replace(step_obj, tool_call_id=tc_override)
            collector.finish_tool(step_obj)
        elif kind == "progress_note":
            collector.record_progress_note(int(ev.get("round") or 1), str(ev.get("detail") or ""), key=ev.get("key"))

    call_idx = 0

    async def _sub_caller(msgs, tools, tool_choice, round_no):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(ToolCallItem(id="sub_tc_1", name="query_resources", arguments='{"kind":"project"}'),),
                reasoning_content="子代理第一轮：先查项目资源定位入口。",
                usage={"total_tokens": 120},
            )
        return LLMCallResult(
            ok=True,
            content=json.dumps(
                {
                    "status": "ok",
                    "summary": "已定位入口链",
                    "call_chain": ["Step 1: turn_runner -> react_executor"],
                    "citations": [{"path": "server/app/ai/harness/loop/react.py", "start_line": 1, "end_line": 20, "symbol": "run_bounded_react_loop", "excerpt": "..."}],
                    "unknowns": [],
                },
                ensure_ascii=False,
            ),
            finish_reason="stop",
            reasoning_content="子代理第二轮：综合调用链并输出结构化摘要。",
            usage={"total_tokens": 140},
        )

    with use_timeline_progress_hook(_hook):
        summary = await run_project_deep_dive_subagent(
            session_factory=_fake_session_factory,
            ctx=AgentToolContext(workspace_id=1, project_id=7),
            question="追踪 ReAct 主循环",
            project_id=7,
            llm_caller=_sub_caller,
        )
    assert summary.status == "ok"
    kinds = [e.get("kind") for e in raw_events]
    assert "tool_start" in kinds
    assert "tool_done" in kinds
    assert "progress_note" in kinds
    snap = collector.snapshot()
    assert any(it.get("kind") == "tool" and it.get("tool") == "query_resources" for it in snap)
    assert any(it.get("kind") == "thought" and "子代理第一轮" in it.get("text", "") for it in snap)


@pytest.mark.asyncio
async def test_execute_react_turn_streams_sub_progress_live_before_parent_tool_returns(monkeypatch):
    """Step 2c: `execute_react_turn` binds the progress hook so live snapshots stream sub-steps mid-tool."""
    from types import SimpleNamespace
    from app.ai.harness.loop.process_timeline import ProcessTimelineCollector, emit_timeline_progress
    from app.ai.harness.loop.react_executor import execute_react_turn
    from app.ai.harness.tools.registry import AgentToolSpec, StrictToolArgs

    published_snaps: list[dict[str, Any]] = []

    class _DummyArgs(StrictToolArgs):
        q: str

    async def _sub_emitting_handler(_sess, _ctx, _args):
        emit_timeline_progress({"kind": "progress_note", "key": "edge:exploring:1", "detail": "[主代理] 精读 react.py"})
        return {"ok": True, "status": "ok", "answer": "done"}

    fake_spec = AgentToolSpec(
        name="run_workflow",
        description="fake workflow",
        args_model=_DummyArgs,
        side_effect_level="READ_ONLY",
        handler=_sub_emitting_handler,
    )
    monkeypatch.setattr(
        "app.ai.harness.loop.react.get_agent_tool_registry",
        lambda **_kw: {"run_workflow": fake_spec},
    )

    async def _fake_stream_attempt(adapter, cfg, model, messages, allowance, call, remaining, first_content_timeout, **kw):
        tl = kw.get("timeline")
        if tl is not None:
            tl.append_thought_delta(kw.get("timeline_round", 1), "主代理第二轮：综合本机取证结果。")
            tl.finish_thought(kw.get("timeline_round", 1))
        return LLMCallResult(ok=True, content="最终综合回答。", finish_reason="stop", usage={"total_tokens": 100}), ["最终综合回答。"]

    monkeypatch.setattr("app.ai.harness.loop.react_executor.run_stream_attempt", _fake_stream_attempt)

    class _FakePorts:
        def build_tool_session_factory(self):
            return _fake_session_factory

        def make_cancel_check(self, *, message_id: int, attempt: int):
            async def _chk():
                return False

            return _chk

        def has_active_stream(self, message_id: int) -> bool:
            return bool(published_snaps)

        def latest_live_snapshot(self, message_id: int):
            return published_snaps[-1] if published_snaps else None

        def publish_live_snapshot(self, message_id: int, snap: dict[str, Any]) -> None:
            published_snaps.append(snap)

    timeline = ProcessTimelineCollector()
    timeline.append_thought_delta(0, "主代理第一轮：先去本机查证源码。")
    timeline.finish_thought(0)

    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(ToolCallItem(id="tc_wf_1", name="run_workflow", arguments='{"q":"react"}'),),
        usage={"total_tokens": 100},
    )
    selected = SimpleNamespace(tier="strong", context=64_000, output_tokens=4096)
    settings = SimpleNamespace(study_attempt_timeout_seconds=60, study_first_content_timeout_seconds=30, web_search_max_calls_per_turn=2)
    trace: dict[str, Any] = {"calls": [], "latency": {}}
    budget_ref = [8000]

    async def _save(*_a, **_kw):
        return True

    outcome, *_rest = await execute_react_turn(
        turn={"artifact": None, "row": SimpleNamespace(workspace_id=1, id=2)},
        result=initial,
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "check"}],
        call_tools=[fake_spec.to_openai_schema()],
        sources=[],
        text_only_request=True,
        message_id=55,
        attempt=1,
        index=0,
        selected=selected,
        cfg={"provider": "deepseek", "model": "deepseek-reasoner"},
        model="deepseek-reasoner",
        allowance=4096,
        missing=[],
        deadline=9999999999.0,
        settings=settings,
        adapter=None,
        trace=trace,
        save=_save,
        budget_ref=budget_ref,
        ports=_FakePorts(),  # type: ignore[arg-type]
        timeline=timeline,
    )
    assert outcome.stop_reason == "completed"
    # Verify mid-tool live snapshot already carried the bridged progress note BEFORE run_workflow finished
    mid_snaps = [
        s for s in published_snaps
        if any(it.get("kind") == "thought" and "精读 react.py" in it.get("text", "") for it in (s.get("process_timeline") or []))
    ]
    assert len(mid_snaps) >= 1
    final_items = timeline.snapshot()
    texts = [it["text"] for it in final_items if it.get("kind") == "thought"]
    assert any("主代理第一轮" in t for t in texts)
    assert any("精读 react.py" in t for t in texts)
    assert any("主代理第二轮" in t for t in texts)


def test_estimate_round_budget_tokens_trusts_explicit_cached_tokens_and_partial_usage():
    """P1/P2 review fix: Trust explicit cache_reported/cached_tokens even when lower than base prefix, and keep partial ct."""
    from app.ai.harness.loop.react_helpers import _estimate_round_budget_tokens

    # Provider explicitly reports cache miss (cached_tokens=20k out of 30k prompt after masking invalidated tail)
    res_explicit = LLMCallResult(
        ok=True,
        content="ok",
        usage={"prompt_tokens": 30_000, "completion_tokens": 1_000, "total_tokens": 31_000, "cached_tokens": 20_000},
        meta={"cached_tokens": 20_000},
    )
    raw, budget_delta, _pt = _estimate_round_budget_tokens(
        res_explicit, [{"role": "user", "content": "x"}], None, base_prompt_tokens=30_000,
    )
    assert raw == 31_000
    assert budget_delta == 11_000  # 10k uncached prompt + 1k completion, NOT 1k!

    # Partial usage with only completion_tokens must preserve ct=500 instead of zeroing it
    res_partial = LLMCallResult(ok=True, content="ok", usage={"completion_tokens": 500})
    _raw2, budget_delta2, _pt2 = _estimate_round_budget_tokens(
        res_partial, [{"role": "user", "content": "hello world"}], None, base_prompt_tokens=10,
    )
    assert budget_delta2 >= 500


def test_process_timeline_record_progress_note_dedup_and_existing_key_at_cap():
    """P1 review fix: Existing keyed notes update even at MAX_TIMELINE_ITEMS and skip redundant identical updates."""
    from app.ai.harness.loop.process_timeline import MAX_TIMELINE_ITEMS, ProcessTimelineCollector

    collector = ProcessTimelineCollector()
    first = collector.record_progress_note(1, "步骤 A", key="k1")
    assert first is not None
    assert collector.record_progress_note(1, "步骤 A", key="k1") is None  # identical non-tail or tail -> no-op
    for i in range(MAX_TIMELINE_ITEMS):
        collector.record_progress_note(1, f"占位 {i}", key=f"fill:{i}")
    assert len(collector._items) == MAX_TIMELINE_ITEMS
    # Updating existing key k1 with identical text returns None; updating with new text succeeds even at cap
    assert collector.record_progress_note(1, "步骤 A", key="k1") is None
    updated = collector.record_progress_note(1, "步骤 A（已更新）", key="k1")
    assert updated is not None
    assert updated["text"] == "步骤 A（已更新）"


@pytest.mark.asyncio
async def test_sequential_subagent_calls_isolate_timeline_ids_and_charge_budget_tokens():
    """P1/P2 review fix: Sequential subagent runs keep distinct timeline IDs and charge deduplicated budget tokens."""
    from app.ai.harness.loop.process_timeline import ProcessTimelineCollector, use_timeline_progress_hook
    from app.ai.harness.subagents.project_deep_dive import run_project_deep_dive_subagent
    from app.ai.harness.subagents.tree_budget import TreeBudget

    collector = ProcessTimelineCollector()

    def _hook(ev: dict[str, Any]) -> None:
        kind = ev.get("kind")
        if kind == "tool_start":
            assert "round" not in ev
            collector.start_tool(1, str(ev.get("tc_id") or ""), str(ev.get("tool") or "tool"), ev.get("args"))
        elif kind == "tool_done":
            step_obj = replace(ev["step"], tool_call_id=str(ev.get("tc_id") or ""), round_no=1)
            collector.finish_tool(step_obj)
        elif kind == "progress_note":
            assert "round" not in ev
            collector.record_progress_note(1, str(ev.get("detail") or ""), key=ev.get("key"))

    def _make_caller(label: str):
        calls = 0

        async def _caller(msgs, tools, tool_choice, round_no):
            nonlocal calls
            calls += 1
            if calls == 1:
                return LLMCallResult(
                    ok=True, content="", finish_reason="tool_calls",
                    tool_calls=(ToolCallItem(id="call_0", name="query_resources", arguments='{"kind":"project"}'),),
                    reasoning_content=f"子代理 {label} 第1轮思考",
                    usage={"prompt_tokens": 5_000, "completion_tokens": 200, "total_tokens": 5_200},
                )
            return LLMCallResult(
                ok=True,
                content=json.dumps({"status": "ok", "summary": f"完成 {label}", "call_chain": [], "citations": [], "unknowns": []}),
                finish_reason="stop",
                reasoning_content=f"子代理 {label} 第2轮收口",
                usage={"prompt_tokens": 5_500, "completion_tokens": 300, "total_tokens": 5_800, "cached_tokens": 5_000},
            )

        return _caller

    parent_budget = TreeBudget(max_tokens=100_000, max_rounds=10, max_tool_calls=20)
    with use_timeline_progress_hook(_hook):
        s1 = await run_project_deep_dive_subagent(
            session_factory=_fake_session_factory, ctx=AgentToolContext(workspace_id=1, project_id=7),
            question="检查模块 A", project_id=7, llm_caller=_make_caller("A"), parent_budget=parent_budget,
        )
        s2 = await run_project_deep_dive_subagent(
            session_factory=_fake_session_factory, ctx=AgentToolContext(workspace_id=1, project_id=7),
            question="检查模块 B", project_id=7, llm_caller=_make_caller("B"), parent_budget=parent_budget,
        )
    assert s1.status == "ok" and s2.status == "ok"
    # Each subagent run charged 5200 + (500 + 300) = 6000 (deduplicated), NOT 5200 + 5800 = 11000!
    assert s1.budget["child_used_tokens"] == 6_000
    assert s2.budget["child_used_tokens"] == 6_000
    snap = collector.snapshot()
    tool_ids = [it["id"] for it in snap if it.get("kind") == "tool"]
    thought_texts = [it["text"] for it in snap if it.get("kind") == "thought"]
    assert len(tool_ids) == 2 and len(set(tool_ids)) == 2
    assert any("子代理 A" in t for t in thought_texts)
    assert any("子代理 B" in t for t in thought_texts)
