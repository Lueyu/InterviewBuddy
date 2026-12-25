"""Tests for transparent ProcessTimeline, parallel READ_ONLY ReAct execution, thinking_mode, and session activity."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.ai.harness.context.debug_snapshot import _extract_react_steps
from app.ai.harness.loop.process_timeline import (
    MAX_TIMELINE_BYTES,
    ProcessTimelineCollector,
    summarize_tool_args,
    summarize_tool_result,
)
from app.ai.harness.loop.react import run_bounded_react_loop
from app.ai.harness.loop.react_helpers import BoundedReActBudget, ReActStepRecord
from app.ai.harness.tools import AgentToolContext, get_agent_tool_registry
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.api.v1 import study_chat as study_api
from app.models import Workspace
from app.models.study_chat import StudyMessage, StudySession


def test_process_timeline_interleaved_redaction_and_byte_cap():
    collector = ProcessTimelineCollector()
    collector.append_thought_delta(1, "先查证用户简历里的 sk-proj-abc1234567890secret 和 card_deadbeef1234 ")
    collector.append_thought_delta(1, "再对比 RAG 架构细节。")
    collector.finish_thought(1)

    collector.start_tool(
        1,
        "tc_1",
        "search_knowledge",
        '{"query":"Hybrid RRF 检索 ghp_1234567890abcdef1234567890abcdef1234"}',
    )
    step_ok = ReActStepRecord(
        round_no=1,
        tool_call_id="tc_1",
        tool_name="search_knowledge",
        side_effect_level="READ_ONLY",
        arguments_preview='{"query":"Hybrid RRF"}',
        status="ok",
        elapsed_ms=342.4,
        result_preview="命中 3 条 · 《RAG 检索策略》BM25+Vector RRF 融合",
    )
    collector.finish_tool(step_ok)

    collector.start_tool(1, "tc_2", "code_read_slices", '{"path":"server/app/main.py","start_line":10,"end_line":45}')
    step_err = ReActStepRecord(
        round_no=1,
        tool_call_id="tc_2",
        tool_name="code_read_slices",
        side_effect_level="READ_ONLY",
        arguments_preview="server/app/main.py:10-45",
        status="error",
        elapsed_ms=88.9,
        error_code="DEVICE_OFFLINE",
        result_preview="",
    )
    collector.finish_tool(step_err)

    snap = collector.snapshot()
    assert len(snap) == 3
    assert snap[0]["kind"] == "thought"
    assert snap[0]["status"] == "done"
    assert "sk-proj-abc1234567890secret" not in snap[0]["text"]
    assert "card_deadbeef1234" not in snap[0]["text"]

    assert snap[1]["kind"] == "tool"
    assert snap[1]["status"] == "done"
    assert snap[1]["elapsed_ms"] == 342
    assert "ghp_1234567890abcdef1234567890abcdef1234" not in snap[1]["args_summary"]
    assert "Hybrid RRF" in snap[1]["args_summary"]
    assert "命中 3 条" in snap[1]["result_summary"]

    assert snap[2]["kind"] == "tool"
    assert snap[2]["status"] == "error"
    assert snap[2]["elapsed_ms"] == 89
    assert snap[2]["error_code"] == "DEVICE_OFFLINE"
    assert "未连接" in snap[2]["result_summary"]

    compat = collector.tool_steps_compat()
    assert len(compat) == 2
    assert compat[0]["elapsed_ms"] == compat[0]["duration_ms"] == 342
    assert compat[1]["status"] == "error"
    assert compat[1]["elapsed_ms"] == compat[1]["duration_ms"] == 89

    meta = collector.summary_meta()
    assert meta["tool_count"] == 2
    assert meta["error_count"] == 1
    assert meta["has_thought"] is True

    # Verify strict 24 KiB UTF-8 JSON ceiling even under huge thought bursts.
    big = ProcessTimelineCollector()
    for r in range(1, 20):
        big.append_thought_delta(r, "深度推理内容" * 1000)
        big.finish_thought(r)
    bounded = big.snapshot()
    encoded = json.dumps(bounded, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) <= MAX_TIMELINE_BYTES


def test_summarize_tool_args_and_result_helpers():
    args_str = summarize_tool_args(
        "code_read_slices",
        {"path": "web/src/interview/chat/ProcessTimeline.tsx", "start_line": 12, "end_line": 68},
    )
    assert "ProcessTimeline.tsx:12-68" in args_str

    res_str = summarize_tool_result(
        "search_knowledge",
        {"results": [{"title": "RRF 文档", "snippet": "结合 BM25 与向量检索"}]},
        status="ok",
    )
    assert "命中 1 条" in res_str
    assert "RRF 文档" in res_str


@pytest.mark.asyncio
async def test_bounded_react_loop_parallel_readonly_tools_overlap_and_preserve_order():
    registry = get_agent_tool_registry(include_config_tools=True)
    tools = [
        registry["search_knowledge"].to_openai_schema(),
        registry["query_resources"].to_openai_schema(),
        registry["get_settings"].to_openai_schema(),
    ]
    initial = LLMCallResult(
        ok=True,
        content="先并行查一下资料。",
        finish_reason="tool_calls",
        tool_calls=[
            ToolCallItem(id="tc_a", name="search_knowledge", arguments='{"query":"agent memory"}'),
            ToolCallItem(id="tc_b", name="query_resources", arguments='{"kind":"projects"}'),
            ToolCallItem(id="tc_c", name="get_settings", arguments="{}"),
        ],
    )
    started_order: list[str] = []
    finished_order: list[str] = []
    seen_tool_messages: list[str] = []

    async def fake_tool_executor(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget, **kwargs):
        # Sleep slightly staggered so serial would take >= 0.45s while parallel takes ~0.18s.
        delays = {"tc_a": 0.18, "tc_b": 0.14, "tc_c": 0.16}
        await asyncio.sleep(delays[tc_id])
        step = ReActStepRecord(
            round_no=round_no,
            tool_call_id=tc_id,
            tool_name=tc_name,
            side_effect_level="READ_ONLY",
            arguments_preview=str(tc_arguments),
            status="ok",
            elapsed_ms=delays[tc_id] * 1000.0,
            result_preview=f"ok:{tc_id}",
        )
        wire_msg = {
            "role": "tool",
            "tool_call_id": tc_id,
            "content": json.dumps({"ok": True, "tag": tc_id}, ensure_ascii=False),
        }
        return wire_msg, step, None

    async def fake_llm(messages, tools_arg, tool_choice, round_no):
        for m in messages:
            if m.get("role") == "tool":
                seen_tool_messages.append(str(m.get("tool_call_id")))
        return LLMCallResult(ok=True, content="综合三次查证的完整解答。", finish_reason="stop")

    ctx = AgentToolContext(workspace_id=1, session_id=1, message_id=1)
    t0 = time.monotonic()
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "user", "content": "查一下项目与知识库"}],
        tools=tools,
        llm_caller=fake_llm,
        session_factory=None,  # type: ignore[arg-type]
        ctx=ctx,
        budget=BoundedReActBudget(max_rounds=2, max_tool_calls=6),
        on_tool_start=lambda r, tc_id, name, raw_args: started_order.append(tc_id),
        on_step=lambda step: finished_order.append(step.tool_call_id),
        tool_executor=fake_tool_executor,
    )
    elapsed = time.monotonic() - t0

    assert elapsed < 0.36, f"Expected parallel overlap (<0.36s), took {elapsed:.3f}s"
    assert started_order == ["tc_a", "tc_b", "tc_c"]
    assert [s.tool_call_id for s in outcome.steps] == ["tc_a", "tc_b", "tc_c"]
    assert seen_tool_messages == ["tc_a", "tc_b", "tc_c"]
    assert outcome.final_result.content == "综合三次查证的完整解答。"


@pytest.mark.asyncio
async def test_bounded_react_loop_parallel_source_denial_short_circuits_wave2():
    registry = get_agent_tool_registry(include_config_tools=True)
    tools = [registry["code_read_slices"].to_openai_schema()]
    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=[
            ToolCallItem(id="tc_1", name="code_read_slices", arguments='{"project_id":42,"path":"a.py","start_line":1,"end_line":10}'),
            ToolCallItem(id="tc_2", name="code_read_slices", arguments='{"project_id":42,"path":"b.py","start_line":1,"end_line":10}'),
        ],
    )
    executed_ids: list[str] = []

    async def fake_tool_executor(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget, **kwargs):
        executed_ids.append(tc_id)
        step = ReActStepRecord(
            round_no=round_no,
            tool_call_id=tc_id,
            tool_name=tc_name,
            side_effect_level="READ_ONLY",
            arguments_preview=str(tc_arguments),
            status="error",
            elapsed_ms=15.0,
            error_code="SOURCE_DISCLOSURE_NOT_AUTHORIZED",
            result_preview="未授权读取项目源码",
        )
        wire_msg = {
            "role": "tool",
            "tool_call_id": tc_id,
            "content": json.dumps({"ok": False, "error_code": "SOURCE_DISCLOSURE_NOT_AUTHORIZED"}, ensure_ascii=False),
        }
        return wire_msg, step, None

    async def fake_llm(messages, tools_arg, tool_choice, round_no):
        return LLMCallResult(ok=True, content="请先授权源码读取。", finish_reason="stop")

    ctx = AgentToolContext(
        workspace_id=1,
        session_id=1,
        message_id=1,
        project_id=42,
        online_devices=({"id": 7, "name": "laptop"},),
    )
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "user", "content": "读取源码"}],
        tools=tools,
        llm_caller=fake_llm,
        session_factory=None,  # type: ignore[arg-type]
        ctx=ctx,
        budget=BoundedReActBudget(max_rounds=2, max_tool_calls=6),
        tool_executor=fake_tool_executor,
    )
    # Wave 1 executes tc_1, gets SOURCE_DISCLOSURE_NOT_AUTHORIZED for scope (42, ""),
    # and Wave 2 short-circuits tc_2 without invoking fake_tool_executor a second time.
    assert executed_ids == ["tc_1"]
    assert outcome.steps[0].error_code == "SOURCE_DISCLOSURE_NOT_AUTHORIZED"
    assert any(s.tool_call_id == "tc_2" and s.error_code == "SOURCE_DISCLOSURE_NOT_AUTHORIZED" for s in outcome.steps)


@pytest.mark.asyncio
async def test_parallel_react_orders_same_repo_edge_code_tools_even_when_online_devices_empty():
    """Cold-start ctx (online_devices=()) still runs same-repo code_list_tree before code_read_slices."""
    order: list[str] = []
    registry = get_agent_tool_registry(include_config_tools=True)
    tools = [registry["code_list_tree"].to_openai_schema(), registry["code_read_slices"].to_openai_schema()]
    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(
            ToolCallItem(id="tc_tree", name="code_list_tree", arguments="{}"),
            ToolCallItem(id="tc_slices", name="code_read_slices", arguments='{"slices":[{"path":"a.py","start_line":1,"end_line":2}]}'),
        ),
    )

    async def fake_tool_executor(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget, **_kw):
        # Deliberately make code_list_tree slower than code_read_slices; if they raced in Wave 1, slices would finish first.
        if tc_name == "code_list_tree":
            await asyncio.sleep(0.06)
        order.append(tc_name)
        step = ReActStepRecord(
            round_no=round_no,
            tool_call_id=tc_id,
            tool_name=tc_name,
            side_effect_level="READ_ONLY",
            status="ok",
            elapsed_ms=10.0,
            result_preview="ok",
        )
        return {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": True})}, step, None

    async def fake_llm(messages, tools_arg, tool_choice, round_no):
        return LLMCallResult(ok=True, content="完成。", finish_reason="stop")

    ctx = AgentToolContext(workspace_id=1, session_id=1, message_id=1, project_id=7, online_devices=())
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "user", "content": "看源码"}],
        tools=tools,
        llm_caller=fake_llm,
        session_factory=None,  # type: ignore[arg-type]
        ctx=ctx,
        budget=BoundedReActBudget(max_rounds=2, max_tool_calls=6),
        tool_executor=fake_tool_executor,
    )
    assert outcome.stop_reason == "completed"
    assert order == ["code_list_tree", "code_read_slices"]


def test_debug_snapshot_extracts_agent_react_and_dataclass_steps():
    rec = ReActStepRecord(
        round_no=1,
        tool_call_id="tc_9",
        tool_name="search_knowledge",
        side_effect_level="READ_ONLY",
        arguments_preview='{"query":"KV cache"}',
        status="ok",
        elapsed_ms=215.6,
        result_preview="命中 2 条",
    )
    steps = _extract_react_steps({"agent_react": {"steps": [rec]}}, None)
    assert len(steps) == 1
    assert steps[0]["tool_name"] == "search_knowledge"
    assert steps[0]["duration_ms"] == pytest.approx(215.6, abs=1)
    assert "KV cache" in steps[0]["args_preview"]
    assert "命中 2 条" in steps[0]["result_preview"]


@pytest.mark.asyncio
async def test_study_chat_api_process_timeline_standard_visibility_and_session_is_generating(db_session):
    slug = f"timeline-test-{uuid4().hex[:8]}"
    ws = Workspace(slug=slug, name="Timeline Test")
    db_session.add(ws)
    await db_session.flush()

    sess_busy = StudySession(workspace_id=ws.id, title="正在生成的会话", context={})
    sess_idle = StudySession(workspace_id=ws.id, title="已完成的会话", context={})
    db_session.add_all([sess_busy, sess_idle])
    await db_session.flush()

    timeline_sample = [
        {"id": "thought:r1", "kind": "thought", "round": 1, "status": "done", "text": "先确认问题核心", "elapsed_ms": 1200},
        {
            "id": "tool:tc_1",
            "kind": "tool",
            "round": 1,
            "tool": "search_knowledge",
            "title_zh": "检索知识库",
            "title_en": "Search library",
            "args_summary": "RAG 评估",
            "status": "done",
            "elapsed_ms": 230,
            "result_summary": "命中 2 条",
            "error_code": None,
        },
    ]
    msg_gen = StudyMessage(
        session_id=sess_busy.id,
        request_id=f"req-{uuid4().hex[:10]}",
        role="assistant",
        action="chat",
        status="generating",
        content="",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        coach={
            "agent_role": "coach",
            "process_timeline": timeline_sample,
            "process_meta": {"total_ms": 1430, "thinking_ms": 1200, "tool_count": 1, "error_count": 0, "has_thought": True},
            "thinking_mode": "enabled",
            "trace": {"secret_dev_only": True, "stage": "thinking"},
        },
    )
    msg_done = StudyMessage(
        session_id=sess_idle.id,
        request_id=f"req-{uuid4().hex[:10]}",
        role="assistant",
        action="chat",
        status="completed",
        content="深度解答正文",
        coach={
            "agent_role": "coach",
            "process_timeline": timeline_sample,
            "process_meta": {"total_ms": 1430, "thinking_ms": 1200, "tool_count": 1, "error_count": 0, "has_thought": True},
            "thinking_mode": "disabled",
            "trace": {"secret_dev_only": True},
        },
    )
    db_session.add_all([msg_gen, msg_done])
    await db_session.commit()

    try:
        # 1. Standard user (is_developer=False) sees sanitized process_timeline (no error_code) & process_meta, NOT trace.
        std_payload = study_api.message_item(msg_done, is_developer=False)
        assert std_payload["process_timeline"] == [
            {k: v for k, v in it.items() if k != "error_code"} for it in timeline_sample
        ]
        assert std_payload["process_meta"]["tool_count"] == 1
        assert std_payload["thinking_mode"] == "disabled"
        assert "trace" not in std_payload

        # 2. Developer user (is_developer=True) sees both.
        dev_payload = study_api.message_item(msg_done, is_developer=True)
        assert dev_payload["process_timeline"] == timeline_sample
        assert dev_payload["trace"]["secret_dev_only"] is True

        # 3. GET /study/sessions reports is_generating & generating_stage accurately.
        listed_res = await study_api.history(
            session=db_session,
            ws=ws,
            offset=0,
            limit=10,
            q="",
            principal=None,
        )
        by_id = {row["id"]: row for row in listed_res["items"]}
        assert by_id[sess_busy.id]["is_generating"] is True
        assert by_id[sess_busy.id]["generating_stage"] == "thinking"
        assert by_id[sess_idle.id]["is_generating"] is False
        assert by_id[sess_idle.id]["generating_stage"] is None

        # 4. NewMessage schema accepts thinking_mode values.
        req_on = study_api.NewMessage(request_id="req-on", content="解释 KV Cache", thinking_mode="enabled")
        req_off = study_api.NewMessage(request_id="req-off", content="一句话解释", thinking_mode="disabled")
        assert req_on.thinking_mode == "enabled"
        assert req_off.thinking_mode == "disabled"
    finally:
        await db_session.execute(delete(StudyMessage).where(StudyMessage.session_id.in_([sess_busy.id, sess_idle.id])))
        await db_session.execute(delete(StudySession).where(StudySession.id.in_([sess_busy.id, sess_idle.id])))
        await db_session.execute(delete(Workspace).where(Workspace.id == ws.id))
        await db_session.commit()


def test_process_timeline_live_streaming_snapshot_scrubs_secrets_and_internal_ids():
    """P0 regression: live streaming snapshot() & accumulated_reasoning() must scrub BEFORE finish_thought."""
    collector = ProcessTimelineCollector()
    collector.append_thought_delta(1, "先确认令牌 sk-live-secret1234567890abcd ")
    # Split a GitHub PAT across two SSE chunks to verify cross-chunk scrubbing on read
    collector.append_thought_delta(1, "以及 ghp_1234567890")
    collector.append_thought_delta(1, "abcdef1234567890abcdef123456 card_ab12cd34 mem_99887766")

    live_snap = collector.snapshot()
    assert len(live_snap) == 1
    assert live_snap[0]["status"] == "streaming"
    assert "sk-live-secret1234567890abcd" not in live_snap[0]["text"]
    assert "ghp_1234567890abcdef1234567890abcdef123456" not in live_snap[0]["text"]
    assert "card_ab12cd34" not in live_snap[0]["text"]
    assert "mem_99887766" not in live_snap[0]["text"]

    live_reasoning = collector.accumulated_reasoning() or ""
    assert "sk-live-secret1234567890abcd" not in live_reasoning
    assert "ghp_1234567890abcdef1234567890abcdef123456" not in live_reasoning
    assert "card_ab12cd34" not in live_reasoning


@pytest.mark.asyncio
async def test_parallel_react_rechecks_cancel_between_wave1_and_wave2_and_rolls_back_counts():
    """P1 regression: cancellation during Wave 1 must prevent Wave 2 dispatch and roll back pre-counted calls."""
    registry = get_agent_tool_registry(include_config_tools=True)
    tools = [registry["code_list_tree"].to_openai_schema(), registry["code_read_slices"].to_openai_schema()]
    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(
            ToolCallItem(id="tc_w1", name="code_list_tree", arguments="{}"),
            ToolCallItem(id="tc_w2", name="code_read_slices", arguments='{"slices":[{"path":"a.py","start_line":1,"end_line":2}]}'),
        ),
    )
    executed: list[str] = []
    cancelled = False

    async def fake_tool_executor(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget, **_kw):
        nonlocal cancelled
        executed.append(tc_id)
        cancelled = True  # Cancel flips while Wave 1 is executing
        step = ReActStepRecord(
            round_no=round_no,
            tool_call_id=tc_id,
            tool_name=tc_name,
            side_effect_level="READ_ONLY",
            status="ok",
            elapsed_ms=10.0,
            result_preview="ok",
        )
        return {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": True})}, step, None

    async def fake_llm(messages, tools_arg, tool_choice, round_no):
        return LLMCallResult(ok=True, content="不应继续", finish_reason="stop")

    ctx = AgentToolContext(workspace_id=1, session_id=1, message_id=1, project_id=9, online_devices=())
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "user", "content": "看源码"}],
        tools=tools,
        llm_caller=fake_llm,
        session_factory=None,  # type: ignore[arg-type]
        ctx=ctx,
        budget=BoundedReActBudget(max_rounds=2, max_tool_calls=6),
        tool_executor=fake_tool_executor,
        cancel_check=lambda: cancelled,
    )
    assert executed == ["tc_w1"]
    assert outcome.stop_reason == "cancelled"
    assert outcome.tool_calls_executed == 1
    assert any(s.tool_call_id == "tc_w2" and s.error_code == "turn_cancelled" for s in outcome.steps)
