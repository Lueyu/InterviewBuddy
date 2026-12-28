"""Pure unit tests for the unified SOTA session note compiler (no DB required)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.ai.llm.adapter.types import LLMCallResult
from app.domains.study.note_compiler import (
    ExistingNoteContext,
    NoteCompileError,
    build_snapshot_entries,
    chunk_entries_by_token_budget,
    compile_session_note,
    finalize_compiled_markdown,
    select_active_branch_messages,
    slice_incremental_entries,
)


def _msg(mid: int, role: str, text: str, *, session_id: int = 1, status: str = "completed", parent_id: int | None = None, coach_extra: dict | None = None):
    coach = dict(coach_extra or {})
    if parent_id is not None:
        coach["parent_message_id"] = parent_id
    return SimpleNamespace(
        id=mid,
        session_id=session_id,
        role=role,
        content=text,
        status=status,
        coach=coach,
        sources=[{"id": 1, "title": "RAG 设计文档", "content": "X" * 5000}],
    )


def test_select_active_branch_prunes_abandoned_regenerated_branches():
    # Tree: m1(u) -> m2(a, abandoned)
    #              -> m3(a, regenerated) -> m4(u) -> m5(a)
    rows = [
        _msg(1, "user", "解释 RRF"),
        _msg(2, "assistant", "旧的废弃回答", parent_id=1),
        _msg(3, "assistant", "重生成的正确回答", parent_id=1),
        _msg(4, "user", "为什么 k=60？", parent_id=3),
        _msg(5, "assistant", "抑制顶部排名方差。", parent_id=4),
    ]
    active = select_active_branch_messages(rows)
    assert [m.id for m in active] == [1, 3, 4, 5]

    snapshot = build_snapshot_entries(rows)
    assert [s["id"] for s in snapshot] == [1, 3, 4, 5]
    # Bloated retrieval chunk content must be stripped while keeping concise title metadata
    assert snapshot[0]["materials"] == [{"id": 1, "title": "RAG 设计文档"}]


def test_voice_snapshot_preserves_interrupted_turns_and_heard_up_to():
    rows = [
        _msg(10, "user", "讲讲短事务"),
        _msg(11, "assistant", "第一段先落票放锁，第二段执行慢调用。", status="interrupted", parent_id=10),
        _msg(
            12,
            "user",
            "等等，放锁后并发怎么办？",
            parent_id=11,
            coach_extra={"voice_context": {"interrupted_message_id": 11, "spoken_up_to": "第一段先落票放锁"}},
        ),
        _msg(13, "assistant", "用 attempt 写回围栏解决并发覆盖。", parent_id=12),
    ]
    snap = build_snapshot_entries(rows, include_interrupted=True)
    assert [s["id"] for s in snap] == [10, 11, 12, 13]
    assert snap[1]["heard_up_to"] == "第一段先落票放锁"


def test_slice_incremental_entries_handles_watermark_and_branch_divergence():
    entries = [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}]
    cov, new_turns, anchor = slice_incremental_entries(entries, [1, 2])
    assert [c["id"] for c in cov] == [1, 2]
    assert [n["id"] for n in new_turns] == [3, 4]
    assert anchor == {"id": 2}

    # If session was reset / diverged before watermark, fall back cleanly to full compile
    cov2, new2, anchor2 = slice_incremental_entries([{"id": 50}, {"id": 51}], [1, 2])
    assert cov2 == [] and [n["id"] for n in new2] == [50, 51] and anchor2 is None


def test_chunk_entries_preserves_qa_boundaries_with_overlap():
    entries = [
        {"id": i, "session_id": 1, "role": "user" if i % 2 else "assistant", "text": f"段落 {i} " + ("架构设计权衡与性能指标分析 " * 90), "materials": []}
        for i in range(1, 13)
    ]
    chunks = chunk_entries_by_token_budget(entries, max_chunk_tokens=1600, overlap_turns=1)
    assert len(chunks) >= 3
    # Consecutive chunks overlap by the last turn of the previous chunk
    for prev, nxt in zip(chunks, chunks[1:]):
        assert nxt[0]["id"] == prev[-1]["id"]


@pytest.mark.asyncio
async def test_compile_session_note_switches_to_map_reduce_above_threshold(monkeypatch):
    entries = [
        {"id": i, "session_id": 1, "role": "user" if i % 2 else "assistant", "text": f"主题 {i}：" + ("长对话技术架构与边界条件讨论。" * 35), "materials": []}
        for i in range(1, 11)
    ]
    stages: list[str] = []
    spans: list[str] = []

    async def fake_complete(self, messages, *, cfg, **kwargs):
        span = str(kwargs.get("span_name") or "")
        spans.append(span)
        if span.startswith("note_compile_map_"):
            return LLMCallResult(
                ok=True,
                content="- 提炼段落关键结论 [#1] [#2]",
                finish_reason="stop",
                usage={"total_tokens": 80},
                meta={"reported_model": "deepseek-chat"},
            )
        return LLMCallResult(
            ok=True,
            content="# 长会话汇总\n\n> **核心结论**：采用 Map-Reduce 分层编译长会话。\n\n## 核心机制\n- 分段提炼后全局去重与纠偏 [#1] [#10]",
            finish_reason="stop",
            usage={"total_tokens": 150},
            meta={"reported_model": "deepseek-chat"},
        )

    monkeypatch.setattr("app.domains.study.note_compiler.engine.AgentAdapter.complete", fake_complete)
    res = await compile_session_note(
        entries,
        profile="session",
        language="zh-CN",
        cfg={"provider": "deepseek", "api_key": "test", "model": "deepseek-chat"},
        single_pass_token_budget=500,
        map_chunk_token_budget=1500,
        on_stage=stages.append,
    )
    assert res.strategy == "map_reduce"
    assert res.chunk_count >= 2
    assert "mapping" in stages and "reducing" in stages and "verifying" in stages
    assert any(s.startswith("note_compile_map_") for s in spans)
    assert "note_compile_reduce" in spans
    assert res.title == "长会话汇总"
    assert "[消息 1]" in res.body and "[消息 10]" in res.body
    assert res.tokens_used >= 310


@pytest.mark.asyncio
async def test_compile_session_note_incremental_merge_and_force_full(monkeypatch):
    entries = [
        {"id": 1, "session_id": 1, "role": "user", "text": "什么是 BM25？", "materials": []},
        {"id": 2, "session_id": 1, "role": "assistant", "text": "词频饱和与文档长度归一化的词法打分。", "materials": []},
        {"id": 3, "session_id": 1, "role": "user", "text": "那 RRF 怎么和 BM25 融合？", "materials": []},
        {"id": 4, "session_id": 1, "role": "assistant", "text": "按倒数排名 1/(k+rank) 融合双路结果。", "materials": []},
    ]
    existing = ExistingNoteContext(
        title="BM25 笔记",
        body="> **核心结论**：BM25 词法召回。\n\n## 我的批注\n- 面试务必强调饱和度。",
        covered_message_ids=(1, 2),
        sources=({"session_id": 1, "message_id": 2, "role": "assistant", "quote": "词频饱和", "materials": []},),
        is_user_edited=True,
    )
    seen_spans: list[str] = []

    async def fake_complete(self, messages, *, cfg, **kwargs):
        seen_spans.append(str(kwargs.get("span_name") or ""))
        return LLMCallResult(
            ok=True,
            content="# BM25 与 RRF 融合\n\n## 我的批注\n- 面试务必强调饱和度。[消息 2]\n\n## 混合召回\n- 用倒数排名融合双路结果 [#4]",
            finish_reason="stop",
            usage={"total_tokens": 120},
            meta={"reported_model": "deepseek-chat"},
        )

    monkeypatch.setattr("app.domains.study.note_compiler.engine.AgentAdapter.complete", fake_complete)
    inc = await compile_session_note(
        entries,
        profile="session",
        language="zh-CN",
        cfg={"provider": "deepseek", "api_key": "test", "model": "deepseek-chat"},
        existing_note=existing,
    )
    assert inc.strategy == "incremental"
    assert seen_spans[-1] == "note_compile_incremental"
    assert sorted(s["message_id"] for s in inc.sources) == [2, 4]

    full = await compile_session_note(
        entries,
        profile="session",
        language="zh-CN",
        cfg={"provider": "deepseek", "api_key": "test", "model": "deepseek-chat"},
        existing_note=existing,
        force_full=True,
    )
    assert full.strategy == "single_pass"
    assert seen_spans[-1] == "note_compile_single_pass"


def test_grounding_attaches_lexical_sources_when_model_omits_tags_and_rejects_unrelated_text():
    snapshot = [{"id": 12, "session_id": 1, "role": "assistant", "text": "PostgreSQL Outbox 模式保证业务写库与事件发送原子一致。", "materials": []}]
    # Grounded prose without explicit tags still attaches real snapshot source
    ok = finalize_compiled_markdown(
        "# Outbox 模式\n\n## 一致性\n- PostgreSQL Outbox 保证写库与事件发送原子一致。",
        snapshot,
        language="zh-CN",
    )
    assert ok.sources and ok.sources[0]["message_id"] == 12

    # Completely unrelated hallucinated prose with zero overlap fails closed
    with pytest.raises(ValueError, match="UNGROUNDED_CITATIONS"):
        finalize_compiled_markdown(
            "# Quantum Baking\n\n## Cakes\n- Preheat oven to 450F for sourdough.",
            snapshot,
            language="zh-CN",
        )


@pytest.mark.asyncio
async def test_compile_session_note_fails_closed_when_unconfigured():
    with pytest.raises(NoteCompileError) as exc:
        await compile_session_note(
            [{"id": 1, "session_id": 1, "role": "user", "text": "hi", "materials": []}],
            cfg={},
        )
    assert exc.value.code == "NO_MODEL"
