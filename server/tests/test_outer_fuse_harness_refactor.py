"""Regression suite for Option A: Single outer TurnFuse, per-call max_tokens, length finish, and 2C2G RAG safety."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.ai.harness.loop import (
    BoundedReActBudget,
    TurnDomainHooks,
    TurnFuse,
    TurnStopReason,
    run_bounded_react_loop,
    run_turn,
)
from app.ai.harness.subagents.tree_budget import TreeBudget, allocate_child_budget
from app.ai.harness.tools import AgentToolContext
from app.ai.harness.tools.prompts import agent_tools_prompt
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.ai.llm.stream import ChatCompletionStream, StreamFailure
from app.ai.rag import bm25_and_hnsw, indexer
from app.config import get_settings
from app.domains.config_control.llm_runtime import OUTPUT_BUDGET_PRESETS
from app.domains.config_control.plugin import CONFIG_CONTROL_PLUGIN
from app.domains.study.chat.channels import GENERATION_HEARTBEAT_SECONDS, GENERATION_LEASE_SECONDS
from app.domains.study.chat.turn_model_config import attempt_deadline


def _sse_frame(content: str | None = None, *, reasoning: str | None = None, finish: str | None = None, tool_calls=None) -> bytes:
    delta: dict = {}
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    if tool_calls is not None:
        delta["tool_calls"] = tool_calls
    payload = {"id": "cmpl-test", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


_DONE = b"data: [DONE]\n\n"


class _TimedStream(httpx.AsyncByteStream):
    def __init__(self, events: list[tuple[float, bytes]]) -> None:
        self._events = events

    async def __aiter__(self):
        for delay, chunk in self._events:
            if delay > 0:
                await asyncio.sleep(delay)
            yield chunk


def test_turn_fuse_reserves_parent_synthesis_headroom_and_removes_inner_halving():
    now = time.monotonic()
    fuse = TurnFuse(wall_deadline=now + 100.0, stream_idle_timeout=90.0, subagent_reserve_ratio=0.25)
    assert fuse.remaining_wall_seconds(now=now) == pytest.approx(100.0)
    assert fuse.effective_stream_idle_timeout(now=now) == pytest.approx(90.0)
    assert fuse.subagent_wall_deadline(now=now) == pytest.approx(now + 75.0)
    assert fuse.subagent_token_cap(40_000, cap_tokens=40_000) == 30_000

    # TreeBudget enforces 25% parent synthesis reserve on tokens and wall time
    parent = TreeBudget(max_tokens=40_000, used_tokens=0, max_rounds=30, max_tool_calls=64, wall_deadline=now + 100.0)
    child = allocate_child_budget(parent, cap_tokens=40_000, cap_wall_seconds=100.0)
    assert child.max_tokens == 30_000
    assert child.wall_deadline is not None and child.wall_deadline <= now + 76.0

    # No artificial remaining / 2 or 360s attempt halving
    settings = get_settings()
    assert attempt_deadline(1800.0, 2, settings) == 1800.0
    assert attempt_deadline(8.0, 2, settings) == 8.0
    assert attempt_deadline(0.0, 2, settings) == 0.0

    # Crash-recovery lease relaxed so brief stalls never self-destruct
    assert GENERATION_LEASE_SECONDS >= 120
    assert GENERATION_HEARTBEAT_SECONDS >= 30


@pytest.mark.asyncio
async def test_stream_activity_resets_idle_timeout_and_allows_clean_length_finish():
    # 1. Continuous reasoning + content chunks beyond idle_timeout keep succeeding when each gap < idle_timeout
    body_active = _TimedStream([
        (0.03, _sse_frame(reasoning="step 1")),
        (0.03, _sse_frame(reasoning="step 2")),
        (0.03, _sse_frame(content="第一段完整解释，")),
        (0.03, _sse_frame(content="第二段完整解释。")),
        (0.0, _sse_frame(finish="stop") + _DONE),
    ])
    stream_active = ChatCompletionStream({}, time.perf_counter(), stream_idle_timeout=0.08)
    resp_active = httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body_active)
    out = await stream_active.read(resp_active)
    assert out["content"] == "第一段完整解释，第二段完整解释。"

    # 2. Genuine mid-stream silence > stream_idle_timeout fails fast with stream_idle_timeout
    body_silent = _TimedStream([
        (0.01, _sse_frame(content="start")),
        (0.15, _sse_frame(content="too late")),
        (0.0, _sse_frame(finish="stop") + _DONE),
    ])
    stream_silent = ChatCompletionStream({}, time.perf_counter(), stream_idle_timeout=0.05)
    resp_silent = httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body_silent)
    with pytest.raises(StreamFailure) as exc_info:
        await stream_silent.read(resp_silent)
    assert str(exc_info.value) == "stream_idle_timeout"
    assert exc_info.value.kind == "timeout"

    # 3. allow_length_finish=True preserves full prose cleanly on finish_reason="length" (zero sentence chopping)
    body_length = _TimedStream([
        (0.0, _sse_frame(content="核心结论如下：Hybrid RAG 必须结合 BM25 与向量检索，")),
        (0.0, _sse_frame(content="并在无 pgvector 时降级到 GIN 索引")),
        (0.0, _sse_frame(finish="length") + _DONE),
    ])
    meta_ok: dict = {}
    stream_len_ok = ChatCompletionStream(meta_ok, time.perf_counter(), allow_tools=True, allow_length_finish=True)
    resp_len_ok = httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body_length)
    out_len = await stream_len_ok.read(resp_len_ok)
    assert out_len["content"] == "核心结论如下：Hybrid RAG 必须结合 BM25 与向量检索，并在无 pgvector 时降级到 GIN 索引"
    assert meta_ok["finish_reason"] == "length"

    # 4. allow_length_finish=False (structured JSON/podcast callers) still fails closed with output_truncated
    body_strict = _TimedStream([
        (0.0, _sse_frame(content='{"partial": true')),
        (0.0, _sse_frame(finish="length") + _DONE),
    ])
    stream_strict = ChatCompletionStream({}, time.perf_counter(), allow_length_finish=False)
    resp_strict = httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body_strict)
    with pytest.raises(StreamFailure) as strict_exc:
        await stream_strict.read(resp_strict)
    assert str(strict_exc.value) == "output_truncated"

    # 5. Truncated mid-tool-call JSON still fails closed even when allow_length_finish=True
    body_trunc_tool = _TimedStream([
        (0.0, _sse_frame(tool_calls=[{"index": 0, "id": "tc1", "type": "function", "function": {"name": "search_knowledge", "arguments": '{"query":"half'}}])),
        (0.0, _sse_frame(finish="length") + _DONE),
    ])
    stream_tc = ChatCompletionStream({}, time.perf_counter(), allow_tools=True, allow_length_finish=True)
    resp_tc = httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body_trunc_tool)
    with pytest.raises(StreamFailure) as tc_exc:
        await stream_tc.read(resp_tc)
    assert str(tc_exc.value) == "output_truncated"


@pytest.mark.asyncio
async def test_chat450_regression_no_cross_round_max_tokens_subtraction_with_thinking():
    """Regression for chat/450 msg 2826: Round 1 tool call must never starve Round 2 max_tokens."""
    captured_allowances: list[int] = []

    class _FakeAdapter:
        async def complete(self, messages, *, cfg=None, tools=None, tool_choice=None, **kwargs):
            allowance = int((cfg or {}).get("output_limit") or 0)
            captured_allowances.append(allowance)
            if len(captured_allowances) == 1:
                return LLMCallResult(
                    ok=True,
                    content="",
                    finish_reason="tool_calls",
                    tool_calls=(ToolCallItem(id="tc_r1", name="get_settings", arguments="{}"),),
                    usage={"prompt_tokens": 1000, "completion_tokens": 1285, "total_tokens": 2285},
                )
            return LLMCallResult(
                ok=True,
                content="这是完整深入的面试级 RAG 架构讲解，不会被 763 token 截断。",
                finish_reason="stop",
                usage={"prompt_tokens": 1400, "completion_tokens": 1800, "total_tokens": 3200},
            )

    class _DummySessionCtx:
        async def __aenter__(self):
            return SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

        async def __aexit__(self, *args):
            return False

    class _Ports:
        def create_llm_adapter(self):
            return _FakeAdapter()

        async def resolve_llm_config(self, turn, deadline):
            return {"provider": "custom", "model": "qwen4-max", "api_key": "k", "base_url": "https://example.com/v1"}

        async def resolve_runtime_prefs(self, settings, turn=None):
            return {
                "thinking_mode": "enabled",
                "output_budget_preset": "concise",
                "budget_inherited": False,
                "max_output_tokens": None,
                "effective_max_output_tokens": OUTPUT_BUDGET_PRESETS["concise"],
                "override_active": True,
            }

        async def is_turn_lease_active(self, *, message_id, attempt):
            return True

        def publish_live_snapshot(self, message_id, snapshot):
            pass

        def has_active_stream(self, message_id):
            return False

        def stream_poll_interval(self):
            return 0.5

        def build_tool_session_factory(self):
            return lambda: _DummySessionCtx()

        def make_cancel_check(self, *, message_id, attempt):
            async def _never():
                return False

            return _never

    profile = SimpleNamespace(
        tier="flash",
        config={"provider": "custom", "model": "qwen4-max", "api_key": "k", "base_url": "https://example.com/v1"},
        capabilities=frozenset({"text", "stream"}),
        context=64000,
        output_tokens=12000,
        identity=("https", "example.com", 443, "/v1", "qwen4-max"),
    )

    saved_states: list[dict] = []

    async def _save(stage, **values):
        saved_states.append({"stage": stage, **values})

    async def _fail(kind, message, error_detail=None):
        saved_states.append({"stage": "failed", "kind": kind, "message": message})

    fake_tools = [{"type": "function", "function": {"name": "get_settings", "parameters": {"type": "object", "properties": {}}}}]

    async def _fake_react_turn(**kwargs):
        from app.ai.harness.loop.react_executor import execute_react_turn

        # Execute real execute_react_turn with a stubbed tool_executor inside run_bounded_react_loop
        return await execute_react_turn(**kwargs)

    from app.ai.harness.loop import react as react_mod

    orig_exec = react_mod.execute_single_agent_tool

    async def _stub_tool_exec(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        return (
            {"role": "tool", "tool_call_id": tc_id, "content": '{"ok": true}'},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    react_mod.execute_single_agent_tool = _stub_tool_exec
    try:
        turn = {
            "mode": "auto",
            "intent": SimpleNamespace(specialties=frozenset()),
            "artifact": None,
            "question": "你讲得太通俗了，达不到面试标准",
            "sources": [],
            "prior": None,
            "coach": {"thinking_mode": "enabled"},
            "request_data": {},
            "proactive_diagram": False,
            "message_id": 2826,
            "attempt": 2,
            "instruction": "system prompt",
            "submitted_at": time.monotonic(),
            "action": "explain",
            "row": SimpleNamespace(id=450, workspace_id=1, context={}),
        }
        trace = {"latency": {}, "calls": [], "preferred_tier": "flash", "reason": ""}
        hooks = TurnDomainHooks(
            tutoring_profiles_fn=lambda base, settings, mode, intent: ([profile], {}),
            fit_messages_fn=lambda data, q, inst, cap, **kw: [{"role": "system", "content": inst}, {"role": "user", "content": q}],
            messages_tokens_fn=lambda msgs, **kw: 1000,
            resolve_turn_tool_gating_fn=lambda t, q: (False, False, True),
            execute_react_turn_fn=_fake_react_turn,
        )
        # Stub fit_candidate_with_tools via monkeypatch-free wrapper? Instead verify run_turn calls our tools!
        from app.ai.harness.loop import turn_runner as tr_mod

        orig_fit = tr_mod.fit_candidate_with_tools
        tr_mod.fit_candidate_with_tools = lambda cand, sys, rem, **kw: (
            [{"role": "system", "content": sys}, {"role": "user", "content": kw["question"]}],
            min(rem, cand.output_tokens),
            fake_tools if kw.get("use_tools") else None,
        )
        try:
            stop = await run_turn(
                turn, get_settings(), time.monotonic() + 120.0, trace, _save, _fail, "zh-CN",
                ports=_Ports(), hooks=hooks,
            )
        finally:
            tr_mod.fit_candidate_with_tools = orig_fit
    finally:
        react_mod.execute_single_agent_tool = orig_exec

    assert stop == TurnStopReason.COMPLETED
    assert len(captured_allowances) == 2
    assert captured_allowances[0] >= 6144
    assert captured_allowances[1] >= 6144, f"Round 2 max_tokens was starved by Round 1: {captured_allowances}"


def test_prompts_and_setting_spec_do_not_auto_mutate_output_budget_preset():
    for include_project in (True, False):
        zh = agent_tools_prompt("zh-CN", include_project_tools=include_project)
        assert "propose_settings_patch('llm_runtime.output_budget_preset'" not in zh
        assert "勿擅自改" in zh or "严禁擅自修改 `llm_runtime.output_budget_preset`" in zh

    spec = next(s for s in CONFIG_CONTROL_PLUGIN.settings if s.path == "llm_runtime.output_budget_preset")
    assert "回答短一点" not in spec.synonyms
    assert OUTPUT_BUDGET_PRESETS["concise"] >= 4096
    assert OUTPUT_BUDGET_PRESETS["standard"] >= 8192
    assert OUTPUT_BUDGET_PRESETS["detailed"] >= 16384


@pytest.mark.asyncio
async def test_react_loop_allows_more_than_8_distinct_calls_to_same_readonly_tool():
    """Retiring arbitrary max_same_tool_calls_per_turn=8 lets agents inspect >8 distinct slices freely."""
    calls_executed: list[str] = []

    async def fake_exec(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        calls_executed.append(tc_arguments)
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": True, "args": tc_arguments})},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=0.5),
            None,
        )

    async def caller(msgs, passed_tools, tool_choice, round_no):
        if round_no < 10:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(ToolCallItem(id=f"tc_{round_no + 1}", name="search_knowledge", arguments=json.dumps({"query": f"topic_{round_no + 1}"})),),
            )
        return LLMCallResult(ok=True, content="完成 10 次检索后综合回答。", finish_reason="stop")

    class _DummyCtx:
        async def __aenter__(self):
            return SimpleNamespace()

        async def __aexit__(self, *args):
            return False

    tools = [{"type": "function", "function": {"name": "search_knowledge", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}}}}]
    outcome = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_0", name="search_knowledge", arguments='{"query":"topic_0"}'),),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}],
        tools=tools,
        llm_caller=caller,
        session_factory=lambda: _DummyCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(),
        tool_executor=fake_exec,
    )
    assert outcome.stop_reason == "completed"
    assert len(calls_executed) == 10
    assert "完成 10 次检索" in outcome.final_text


@pytest.mark.asyncio
async def test_rag_2c2g_guards_skip_hot_path_mirror_and_large_jsonb_scan(monkeypatch):
    # 1. _ensure_unindexed_fixtures_mirrored_if_needed short-circuits in O(1) when SearchChunk already has rows
    sync_called = False

    async def _fail_if_sync(*_a, **_kw):
        nonlocal sync_called
        sync_called = True

    monkeypatch.setattr(indexer, "sync_workspace_library_chunks", _fail_if_sync)
    monkeypatch.setattr("app.platform.workspace.visibility.is_shared_public_bank_allowed", AsyncMock(return_value=True))
    fake_session = SimpleNamespace(scalar=AsyncMock(return_value=12345))
    await indexer._ensure_unindexed_fixtures_mirrored_if_needed(fake_session, workspace_id=1, include_public=True)
    assert not sync_called, "Hot read path must NEVER run full-workspace mirror sync when chunks already exist"

    # 2. _stage1b_pgvector_hnsw skips JSONB full-table scan when pgvector is absent and corpus > 500 chunks
    monkeypatch.setattr(bm25_and_hnsw, "_search_vec_col_type", AsyncMock(return_value=None))
    large_scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: list(range(501))))
    large_corpus_session = SimpleNamespace(scalars=large_scalars)
    res = await bm25_and_hnsw._stage1b_pgvector_hnsw(
        large_corpus_session,
        workspace_id=1,
        include_public=True,
        query_vec=[0.1] * 512,
        embedding_model="Qwen/Qwen3-Embedding-4B",
    )
    assert res == []
    assert large_scalars.await_count == 1, "Must stop after lightweight ID limit check without loading >500 JSONB rows!"

    # 3. <= 500 JSONB fallback extracts plain vectors on the event loop before asyncio.to_thread()
    import threading

    loop_thread_id = threading.get_ident()

    class _ThreadCheckedRow:
        def __init__(self, row_id: int, vec: list[float]):
            self.id = row_id
            self._vec = vec

        @property
        def embedding_json(self):
            assert threading.get_ident() == loop_thread_id, "ORM attribute touched from worker thread!"
            return self._vec

    row_a = _ThreadCheckedRow(1, [1.0, 0.0])
    row_b = _ThreadCheckedRow(2, [0.0, 1.0])
    small_seq = iter([
        SimpleNamespace(all=lambda: [1, 2]),
        SimpleNamespace(all=lambda: [row_a, row_b]),
    ])
    small_corpus_session = SimpleNamespace(
        scalars=AsyncMock(side_effect=lambda *_a, **_kw: next(small_seq)),
    )
    scored = await bm25_and_hnsw._stage1b_pgvector_hnsw(
        small_corpus_session,
        workspace_id=1,
        include_public=False,
        query_vec=[1.0, 0.0],
        embedding_model="test-model",
        limit=2,
    )
    assert len(scored) == 2 and scored[0]["row"] is row_a and scored[0]["dense_sim"] == 1.0

    # 4. Shared public chunks must not mask a brand-new workspace's unindexed private fixtures
    sync_calls: list[tuple[int, bool]] = []

    async def _record_sync(_sess, ws_id, *, include_public=False):
        sync_calls.append((ws_id, include_public))

    monkeypatch.setattr(indexer, "sync_workspace_library_chunks", _record_sync)
    # scalar sequence: has_private_chunks=None, has_public_chunks=999, live_notes=1, live_qs=0, live_imps=0, live_projs=0
    seq_scalars = iter([None, 999, 1, 0, 0, 0])
    mixed_session = SimpleNamespace(
        scalar=AsyncMock(side_effect=lambda *_a, **_kw: next(seq_scalars)),
        scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [])),
    )
    await indexer._ensure_unindexed_fixtures_mirrored_if_needed(mixed_session, workspace_id=42, include_public=True)
    assert sync_calls == [(42, True)]


@pytest.mark.asyncio
async def test_length_continuation_note_respects_english_locale_and_closes_code_fence():
    from app.ai.harness.loop.stream_runner import _append_length_continuation_note

    unclosed = LLMCallResult(
        ok=True,
        content="Here is the snippet:\n```python\ndef fuse():\n    return True",
        finish_reason="length",
        meta={},
    )
    en_out = _append_length_continuation_note(unclosed, artifact=None, language="en")
    assert en_out.ok and en_out.content is not None
    assert en_out.content.count("```") == 2, "Unclosed code fence must be closed before appending note"
    assert 'Reply "Continue"' in en_out.content
    assert "回复「继续」" not in en_out.content
