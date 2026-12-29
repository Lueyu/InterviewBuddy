"""Regression tests for Scheme B inline visual parts, [[visual:bN]] anchors, content-slice dedup, and ReAct loop."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.ai.harness.loop.part_stream import MAX_PARTS_STORAGE_BYTES
from app.ai.harness.loop.process_timeline import ProcessTimelineCollector
from app.ai.harness.loop.react import run_bounded_react_loop
from app.ai.harness.loop.react_helpers import BoundedReActBudget
from app.ai.harness.loop.visual_parts import (
    VISUAL_CONTINUE_GUIDANCE as _VISUAL_CONTINUE_GUIDANCE,
    VISUAL_FOLLOWUP_GUIDANCE as _VISUAL_FOLLOWUP_GUIDANCE,
    assign_unique_visual_block_id,
    build_visual_tool_payload,
    hold_back_partial_visual_anchor,
    stitch_visual_prose_segments,
    strip_invalid_visual_anchors,
)
from app.ai.harness.tools import AgentToolContext, get_study_chat_native_tools
from app.ai.harness.tools.visual_blocks import assemble_study_blocks_and_prose, dedup_and_order_blocks
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.domains.study.chat.service import stream_snapshot
from app.domains.study.teaching_tools import visual_tools_prompt
from app.platform.i18n.core import message as localized_message


class _DummySessionCtx:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _layered_spec(title: str = "4-Zone 上下文分层") -> dict:
    return {
        "kind": "diagram",
        "spec": {
            "kind": "layered_architecture",
            "basis": "teaching",
            "title": title,
            "summary": "按变更频率从低到高排四层。",
            "layers": [
                {"level": "1", "label": "Zone1 全局静态", "tone": "accent", "nodes": [{"label": "系统指令与人设", "detail": "字节级冻结"}]},
                {"level": "2", "label": "Zone2 租户静态", "tone": "teal", "nodes": [{"label": "租户知识与规范", "detail": "带租户键"}]},
            ],
            "sources": [],
        },
    }


def _table_spec(title: str = "三类缓存语义对比") -> dict:
    return {
        "kind": "table",
        "spec": {
            "title": title,
            "summary": "对比三类缓存语义与回本条件。",
            "columns": ["类型", "读取折扣"],
            "rows": [["A 显式断点", "0.1x"], ["B 隐式前缀", "0.5x"]],
        },
    }


def test_process_timeline_inline_visual_parts_and_compact_storage_slices():
    emitted: list[dict] = []
    col = ProcessTimelineCollector(on_event=emitted.append)

    col.append_thought_delta(0, "先核对考试记录与失分点")
    col.finish_thought(0)
    seg1 = "收到。我先核对了考试记录。\n\n## 第 2 题\n\n这题的标准方案我用一张分层图立住骨架：" + ("详细分析" * 1200)
    col.append_text_delta(3, seg1)
    col.finish_text(3)

    b1 = {"id": "b1", "type": "diagram", "kind": "layered_architecture", "title": "4-Zone 上下文分层", "summary": "四层", "layers": []}
    col.record_visual_block(3, b1, tool_call_id="tc_vis1")

    seg2 = "接着第2题讲。上面分层图是骨架，正文补齐三块机制。\n\n## 第 3 题\n\n先看对比表：" + ("机制展开" * 1200)
    col.append_text_delta(4, seg2)
    col.finish_text(4)

    b2 = {"id": "b2", "type": "table", "title": "三类缓存语义对比", "summary": "对比", "columns": ["类型", "折扣"], "rows": [["A", "0.1x"]]}
    col.record_visual_block(4, b2, tool_call_id="tc_vis2")

    seg3 = "第 4 题与第 5 题复盘要点。"
    col.append_text_delta(5, seg3)
    col.finish_text(5)

    vis_starts = [ev for ev in emitted if ev.get("type") == "part_start" and (ev.get("part") or {}).get("kind") == "visual"]
    assert [ev["part"]["block_id"] for ev in vis_starts] == ["b1", "b2"]
    assert vis_starts[0]["part"]["block"]["title"] == "4-Zone 上下文分层"

    assert all(it.get("kind") in ("thought", "tool") for it in col.snapshot())

    continuation_note = "\n\n---\n> *已达模型单次输出上限，回复「继续」即可接着展开。*"
    final_content = f"{seg1}\n\n{seg2}\n\n{seg3}{continuation_note}"
    stored = col.parts_for_storage(final_content=final_content)
    assert [p["kind"] for p in stored] == ["thought", "text", "visual", "text", "visual", "text"]

    encoded_bytes = len(json.dumps(stored, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert encoded_bytes < 2048 < MAX_PARTS_STORAGE_BYTES

    text_parts = [p for p in stored if p["kind"] == "text"]
    assert all(p.get("ref") == "content" and "text" not in p for p in text_parts)
    assert final_content[text_parts[0]["start"] : text_parts[0]["end"]] == seg1
    assert final_content[text_parts[1]["start"] : text_parts[1]["end"]] == seg2
    assert final_content[text_parts[2]["start"] : text_parts[2]["end"]] == seg3 + continuation_note

    vis_parts = [p for p in stored if p["kind"] == "visual"]
    assert [p["block_id"] for p in vis_parts] == ["b1", "b2"]
    assert all("block" not in p for p in vis_parts)

    col.reconcile_visual_blocks([b1])
    after_reconcile = col.parts_for_storage(final_content=final_content)
    assert [p["block_id"] for p in after_reconcile if p["kind"] == "visual"] == ["b1"]


def test_visual_anchor_payload_streaming_holdback_and_sanitization():
    payload = build_visual_tool_payload({"id": "b1", "type": "diagram", "title": "五道物理闸 → 统一收口出口"})
    assert payload["status"] == "rendered"
    assert payload["card_id"] == "b1"
    assert payload["placement"] == "inline"
    assert payload["inline_anchor"] == "[[visual:b1]]"
    assert "[[visual:b1]]" in payload["hint"]

    # Partial streaming anchor prefixes must be held back cleanly
    assert hold_back_partial_visual_anchor("最后汇入收口：\n\n[[visual:b1") == "最后汇入收口："
    assert hold_back_partial_visual_anchor("最后汇入收口：\n\n[[vis") == "最后汇入收口："
    assert hold_back_partial_visual_anchor("最后汇入收口：\n\n[[") == "最后汇入收口："
    assert hold_back_partial_visual_anchor("最后汇入收口：\n\n[[visual:b1]]") == "最后汇入收口：\n\n[[visual:b1]]"
    assert hold_back_partial_visual_anchor("数组下标 arr[[0]] 正常保留") == "数组下标 arr[[0]] 正常保留"

    # Keep valid first anchor, strip unknown/duplicate anchors outside fences, preserve literal code fences
    raw = (
        "五道闸汇总如下：\n\n"
        "[[visual:b1]]\n\n"
        "重复锚点应被清理：\n\n"
        "[[visual:b1]]\n\n"
        "无效锚点应被清理：\n\n"
        "[[visual:b99]]\n\n"
        "```markdown\n"
        "[[visual:b99]]\n"
        "[[visual:b1]]\n"
        "```\n\n"
        "结合上图继续展开。"
    )
    cleaned = strip_invalid_visual_anchors(raw, valid_block_ids={"b1"})
    outside_fence, _, inside_and_after = cleaned.partition("```markdown")
    assert outside_fence.count("[[visual:b1]]") == 1
    assert "[[visual:b99]]" not in outside_fence
    assert "[[visual:b99]]" in inside_and_after
    assert "[[visual:b1]]" in inside_and_after
    assert "结合上图继续展开。" in cleaned

    # Final assemble_study_blocks_and_prose strips dangling anchors when tool blocks don't include that ID
    trace: dict = {}
    _, body_out, blocks_out = assemble_study_blocks_and_prose(
        raw_text="前言：\n\n[[visual:b1]]\n\n[[visual:b404]]\n\n结论。",
        sources=[],
        tool_blocks=[{"id": "b1", "type": "diagram", "title": "架构图"}],
        proposal_blocks=[],
        text_only_request=False,
        max_blocks=2,
        extract_blocks_fn=lambda txt, srcs: (txt, []),
        strip_dsml_fn=lambda txt: (txt, False),
        trace=trace,
    )
    assert len(blocks_out) == 1
    assert "[[visual:b1]]" in body_out
    assert "[[visual:b404]]" not in body_out


def test_stitch_visual_prose_segments_handles_short_prefix_and_multi_segments():
    assert stitch_visual_prose_segments(["好的，先看分层图："], "好的，先看分层图：下面补齐细节。") == (
        "好的，先看分层图：\n\n好的，先看分层图：下面补齐细节。"
    )
    p1 = "第一题完整解析：" + ("原理说明" * 20)
    p2 = "第二题架构骨架：" + ("分层设计" * 20)
    tail = p2 + "\n\n继续讲第三题。"
    stitched = stitch_visual_prose_segments([p1, p2], tail)
    assert p1 in stitched and "继续讲第三题" in stitched
    assert stitched.count(p2) == 1

    restarted = p1 + "\n\n重新整合后的完整回答。"
    assert stitch_visual_prose_segments([p1], restarted) == restarted


@pytest.mark.asyncio
async def test_react_sequential_two_visual_sections_and_empty_tail_recovery():
    tools = get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False)
    seen_visual_events: list[tuple[int, str, str]] = []
    seen_guidances: list[list[str]] = []
    seen_tool_payloads: list[dict] = []

    call_idx = {"n": 0}

    async def caller(msgs, passed_tools, tool_choice, round_no):
        call_idx["n"] += 1
        seen_guidances.append([m["content"] for m in msgs if m.get("role") == "user"])
        for m in msgs:
            if m.get("role") == "tool":
                try:
                    seen_tool_payloads.append(json.loads(m["content"]))
                except Exception:
                    pass
        if call_idx["n"] == 1:
            return LLMCallResult(
                ok=True,
                content="接着第2题讲。上面分层图是骨架。\n\n第 3 题先看对比表：",
                finish_reason="tool_calls",
                tool_calls=(
                    ToolCallItem(id="tc_vis_2", name="render_visual", arguments=json.dumps(_table_spec(), ensure_ascii=False)),
                ),
            )
        if call_idx["n"] == 2:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(
                    ToolCallItem(id="tc_vis_3", name="render_visual", arguments=json.dumps(_layered_spec("多余第3张"), ensure_ascii=False)),
                ),
            )
        assert tool_choice == "none"
        return LLMCallResult(ok=True, content="第 3 题结论与第 4-5 题收尾总结。", finish_reason="stop")

    outcome = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="收到。第 1 题略。\n\n第 2 题用一张分层图立住骨架：",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(id="tc_vis_1", name="render_visual", arguments=json.dumps(_layered_spec(), ensure_ascii=False)),
            ),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "复盘整份试卷"}],
        tools=tools,
        llm_caller=caller,
        session_factory=lambda: _DummySessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=6, max_total_tokens=64_000, max_visual_blocks_per_turn=3, max_visual_followup_retries=1),
        on_visual_block=lambda rno, blk, tcid: seen_visual_events.append((rno, blk["id"], tcid)),
    )

    assert [b["type"] for b in outcome.visual_blocks] == ["diagram", "table"]
    assert [b["id"] for b in outcome.visual_blocks] == ["b1", "b2"]
    assert outcome.stop_reason == "completed"
    assert seen_visual_events == [(1, "b1", "tc_vis_1"), (2, "b2", "tc_vis_2")]
    assert any(p.get("placement") == "inline" and p.get("card_id") == "b1" and p.get("inline_anchor") == "[[visual:b1]]" for p in seen_tool_payloads)
    assert _VISUAL_CONTINUE_GUIDANCE in seen_guidances[0]
    assert _VISUAL_FOLLOWUP_GUIDANCE in seen_guidances[1]
    assert "立住骨架：" in outcome.final_text
    assert "接着第2题讲" in outcome.final_text
    assert "第 4-5 题收尾总结" in outcome.final_text


@pytest.mark.asyncio
async def test_react_mixed_visual_and_non_visual_round_preserves_prose():
    tools = get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False)

    async def fake_tool_exec(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": True, "hits": []}, ensure_ascii=False)},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=5.0),
            None,
        )

    async def caller(msgs, passed_tools, tool_choice, round_no):
        return LLMCallResult(ok=True, content="补全剩余解释。", finish_reason="stop")

    outcome = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="先看架构分层：",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(id="tc_vis", name="render_visual", arguments=json.dumps(_layered_spec(), ensure_ascii=False)),
                ToolCallItem(id="tc_kb", name="search_knowledge", arguments=json.dumps({"query": "KV Cache"}, ensure_ascii=False)),
            ),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "解释架构"}],
        tools=tools,
        llm_caller=caller,
        session_factory=lambda: _DummySessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        tool_executor=fake_tool_exec,
    )
    assert len(outcome.visual_blocks) == 1
    assert "先看架构分层：" in outcome.final_text
    assert "补全剩余解释。" in outcome.final_text


def test_dedup_and_order_blocks_preserves_tool_emission_order_and_ids():
    table_blk = {"id": "b1", "type": "table", "title": "第 1 题对比表"}
    diag_blk = {"id": "b2", "type": "diagram", "title": "第 2 题分层图"}
    ordered_tools = dedup_and_order_blocks([table_blk, diag_blk], [], max_blocks=3)
    assert [(b["id"], b["type"]) for b in ordered_tools] == [("b1", "table"), ("b2", "diagram")]

    ordered_fences = dedup_and_order_blocks([], [dict(table_blk), dict(diag_blk)], max_blocks=3)
    assert [(b["id"], b["type"]) for b in ordered_fences] == [("b1", "diagram"), ("b2", "table")]


def test_stream_snapshot_carries_blocks_and_prompts_include_inline_anchor():
    row = SimpleNamespace(
        id=99,
        status="completed",
        content="ok",
        model="qwen4-max",
        attempt=1,
        error=None,
        coach={"trace": {"stage": "completed"}, "blocks": [{"id": "b1", "type": "diagram", "title": "4-Zone"}]},
    )
    snap = stream_snapshot(row)
    assert snap["blocks"] == [{"id": "b1", "type": "diagram", "title": "4-Zone"}]

    for lang in ("zh-CN", "en"):
        proactive = localized_message("blocks.proactive_tools", lang)
        assert "render_visual" in proactive and "render_diagram" not in proactive
        assert "[[visual:b1]]" in proactive
        vprompt = visual_tools_prompt(lang)  # type: ignore[arg-type]
        assert "layered_architecture" in vprompt
        assert "[[visual:b1]]" in vprompt


def test_p0_utf16_text_part_spans_with_non_bmp_emojis_and_restarted_prose_collapse():
    # P0 regression: non-BMP emojis (UTF-16 length 2 each) must produce exact UTF-16 code-unit offsets for JS `.slice()`
    col = ProcessTimelineCollector()
    seg1 = "🎯💡📌 第2题分层图如下："
    seg2 = "🚀 结论收尾。"
    col.append_text_delta(1, seg1)
    col.finish_text(1)
    col.record_visual_block(1, {"id": "b1", "type": "diagram", "title": "分层图"})
    col.append_text_delta(2, seg2)
    col.finish_text(2)

    final_content = f"{seg1}\n\n{seg2}"
    stored = col.parts_for_storage(final_content=final_content)
    tparts = [p for p in stored if p["kind"] == "text"]
    assert len(tparts) == 2

    def js_slice(s: str, start: int, end: int) -> str:
        raw_u16 = s.encode("utf-16-le")
        return raw_u16[start * 2 : end * 2].decode("utf-16-le")

    assert js_slice(final_content, tparts[0]["start"], tparts[0]["end"]) == seg1
    assert js_slice(final_content, tparts[1]["start"], tparts[1]["end"]) == seg2

    # P1 regression: restarted prose after visual must NOT store duplicate raw text in coach['parts']
    col_restart = ProcessTimelineCollector()
    first_draft = "第一题完整解析：" + ("原理说明" * 20)
    restarted = first_draft + "\n\n重新整合后的完整回答。\n\n---\n> *已达上限*"
    col_restart.append_text_delta(1, first_draft)
    col_restart.finish_text(1)
    col_restart.record_visual_block(1, {"id": "b1", "type": "diagram", "title": "图1"})
    col_restart.append_text_delta(2, restarted)
    col_restart.finish_text(2)
    stored_restart = col_restart.parts_for_storage(final_content=restarted)
    restart_texts = [p for p in stored_restart if p["kind"] == "text"]
    assert len(restart_texts) == 1
    assert restart_texts[0]["ref"] == "content" and "text" not in restart_texts[0]


def test_p1_bold_case_anchors_fence_closing_and_unique_block_ids():
    # Bold/italic wrappers & mixed case/spaces canonicalize cleanly without leaving `****` (<hr>)
    raw = (
        "前言。\n\n"
        "**[[Visual: b1]]**\n\n"
        "__[[visual:b99]]__\n\n"
        "````markdown\n"
        "```python\n"
        "[[visual:b99]]\n"
        "\n\n\n"
        "```\n"
        "````\n\n"
        "后文。"
    )
    cleaned = strip_invalid_visual_anchors(raw, valid_block_ids={"b1"})
    outside, _, fenced = cleaned.partition("````markdown")
    assert "[[visual:b1]]" in outside
    assert "****" not in outside and "____" not in outside and "**" not in outside
    assert "[[visual:b99]]" not in outside
    # Nested triple backtick inside 4-backtick fence must NOT close fence prematurely; blank lines inside fence survive
    assert "[[visual:b99]]\n\n\n\n```" in fenced
    assert "后文。" in cleaned

    # Empty blocks on completed message snapshot must emit explicit empty list to clear stale live blocks
    row_empty = SimpleNamespace(
        id=100, status="completed", content="ok", model="qwen4-max", attempt=1, error=None,
        coach={"trace": {"stage": "completed"}, "blocks": []},
    )
    assert stream_snapshot(row_empty)["blocks"] == []

    # Unique visual block ID helper avoids collisions
    b_dup = assign_unique_visual_block_id({"id": "b1", "type": "table"}, [{"id": "b1", "type": "diagram"}])
    assert b_dup["id"] == "b2"

