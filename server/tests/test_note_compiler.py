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
        {"id": i, "session_id": 1, "role": "user" if i % 2 else "assistant", "text": f"段落 {i} " + ("架构设计权衡与性能指标分析 " * 60), "materials": []}
        for i in range(1, 13)
    ]
    chunks = chunk_entries_by_token_budget(entries, max_chunk_tokens=2200, overlap_turns=1)
    assert len(chunks) >= 3
    # Consecutive chunks overlap by the last turn of the previous chunk when overlap fits in budget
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


def test_active_branch_survives_empty_middle_turn_and_preserves_multi_project():
    rows = [
        _msg(1, "user", "解释 MVCC", parent_id=None),
        _msg(2, "assistant", "MVCC 基于 ReadView 与 Undo Log 实现无锁读。", parent_id=1),
        _msg(3, "user", "展示项目配置卡片", parent_id=2),
        _msg(4, "assistant", "", parent_id=3),  # empty tool-card turn in middle
        _msg(5, "user", "再解释下快照读", parent_id=4),
        _msg(6, "assistant", "RC 每次语句生成新 ReadView，RR 复用首次快照。", parent_id=5),
    ]
    # Also attach a mid-session project_id deep-dive turn bucket
    p_user = _msg(7, "user", "深挖项目 A 的锁竞争", parent_id=None)
    p_user.project_id = 42
    p_asst = _msg(8, "assistant", "项目 A 使用 pg_advisory_xact_lock 消除竞态。", parent_id=7)
    p_asst.project_id = 42
    rows.extend([p_user, p_asst])

    active = select_active_branch_messages(rows)
    assert [m.id for m in active] == [1, 2, 3, 5, 6, 7, 8]


def test_real_voice_barge_in_preserves_interrupted_turn_and_heard_up_to():
    # Mirrors real study_chat_accept.py: M12's parent_message_id skips interrupted M11 and points to M10,
    # while M13 links M11 via coach.voice_context.interrupted_message_id.
    rows = [
        _msg(10, "user", "讲一下 KV Cache", parent_id=None),
        _msg(11, "assistant", "KV Cache 缓存自回归解码的 Key/Value，避免重复投影……", status="interrupted", parent_id=10),
        _msg(12, "user", "等等，直接讲显存公式", parent_id=10),
        _msg(
            13,
            "assistant",
            "GQA 下每 token 显存 = 2 * L * n_kv * d_head * dtype。",
            parent_id=12,
            coach_extra={"voice_context": {"interrupted_message_id": 11, "spoken_up_to": "避免重复投影"}},
        ),
    ]
    snap = build_snapshot_entries(rows, include_interrupted=True)
    by_id = {item["id"]: item for item in snap}
    assert sorted(by_id.keys()) == [10, 11, 12, 13]
    assert by_id[11]["heard_up_to"] == "避免重复投影"


def test_slice_incremental_entries_detects_branch_divergence():
    # Session previously covered [1, 2, 3, 4], then user forked after 2 -> active branch is [1, 2, 5, 6]
    entries = [{"id": 1}, {"id": 2}, {"id": 5}, {"id": 6}]
    covered, new_turns, anchor = slice_incremental_entries(
        entries,
        [1, 2, 3, 4],
        session_all_ids=[1, 2, 3, 4, 5, 6],
    )
    assert covered == []
    assert [e["id"] for e in new_turns] == [1, 2, 5, 6]
    assert anchor is None

    # Forked back to [1, 2] (shorter than prior coverage [1, 2, 3, 4]) also detects divergence
    covered2, new_turns2, anchor2 = slice_incremental_entries(
        [{"id": 1}, {"id": 2}],
        [1, 2, 3, 4],
        session_all_ids=[1, 2, 3, 4],
    )
    assert covered2 == []
    assert [e["id"] for e in new_turns2] == [1, 2]
    assert anchor2 is None


def test_grounding_preserves_technical_m_notation_and_rejects_stopword_only_overlap():
    snapshot = [
        {"id": 101, "session_id": 1, "role": "assistant", "text": "Adam 优化器维护一阶矩与二阶矩，系统可以自适应步长。", "materials": []},
    ]
    # [m1] / [m2] / [M2] are mathematical notation, NOT hallucinated citations!
    res = finalize_compiled_markdown(
        "# Adam 优化器\n\nAdam 优化器维护一阶矩 [m1] 与二阶矩 [m2]（矩阵 [M2]）。",
        snapshot,
        language="zh-CN",
    )
    assert "[m1]" in res.body and "[m2]" in res.body and "[M2]" in res.body
    assert res.stripped_hallucinated_ids == []
    assert res.sources[0]["message_id"] == 101

    # Single stopword bigram ("系统" / "可以") alone must NOT pass tagless grounding
    with pytest.raises(ValueError, match="UNGROUNDED_CITATIONS"):
        finalize_compiled_markdown(
            "# 虚构笔记\n\n这个系统可以部署量子区块链共识。",
            snapshot,
            language="zh-CN",
        )


@pytest.mark.asyncio
async def test_manual_edit_preserved_when_no_new_turns_and_map_cancels_siblings_on_error(monkeypatch):
    import asyncio
    from app.domains.study.note_compiler import engine as nc_engine

    snap = [
        {"id": 1, "session_id": 1, "role": "user", "text": "讲 Raft", "materials": []},
        {"id": 2, "session_id": 1, "role": "assistant", "text": "Raft 通过 Term 和多数派投票保证安全。", "materials": []},
    ]
    # 1. Manual edit with zero new turns must NOT overwrite user edits without force_full
    existing = ExistingNoteContext(
        title="我的手改标题",
        body="## 手工批注\n这是我亲自修改的笔记内容。",
        covered_message_ids=(1, 2),
        sources=({"session_id": 1, "message_id": 2, "role": "assistant", "quote": "Raft"},),
        is_user_edited=True,
        session_all_message_ids=(1, 2),
    )
    preserved = await compile_session_note(
        snap,
        cfg={"provider": "openai", "api_key": "k", "model": "m"},
        existing_note=existing,
        force_full=False,
    )
    assert preserved.body == existing.body
    assert preserved.title == "我的手改标题"
    assert preserved.generation_mode == "preserved_user_edits"

    # 2. Map-Reduce cancels sibling MAP tasks on first error & always passes session=None
    cancelled = False
    seen_sessions: list[object] = []

    class _FailAndSlowAdapter:
        call_idx = 0

        async def complete(self, messages, **kwargs):
            seen_sessions.append(kwargs.get("session"))
            _FailAndSlowAdapter.call_idx += 1
            if _FailAndSlowAdapter.call_idx == 1:
                await asyncio.sleep(0.01)
                return LLMCallResult(ok=False, content="", error={"message": "boom"})
            nonlocal cancelled
            try:
                await asyncio.sleep(10.0)
            except asyncio.CancelledError:
                cancelled = True
                raise
            return LLMCallResult(ok=True, content="# ok\n\nRaft [#2]")

    monkeypatch.setattr(nc_engine, "AgentAdapter", _FailAndSlowAdapter)
    big_snap = [
        {"id": i, "session_id": 1, "role": "user" if i % 2 else "assistant", "text": f"Raft term {i} " + ("细节" * 600), "materials": []}
        for i in range(1, 7)
    ]
    with pytest.raises(NoteCompileError, match="boom"):
        await compile_session_note(
            big_snap,
            cfg={"provider": "openai", "api_key": "k", "model": "m"},
            session=object(),  # Must NOT leak into concurrent MAP calls
            single_pass_token_budget=500,
            map_chunk_token_budget=1500,
        )
    assert cancelled is True
    assert seen_sessions and all(s is None for s in seen_sessions)


def test_resolve_compile_output_limit_honors_model_caps_and_global_setting():
    from app.domains.study.note_compiler import resolve_compile_output_limit, stitch_markdown_continuation

    assert resolve_compile_output_limit({"provider": "custom", "model": "qwen4-max"}, profile="curriculum") == 12000
    assert resolve_compile_output_limit({"provider": "custom", "model": "qwen4-max"}, profile="session") == 12000
    assert resolve_compile_output_limit({"provider": "custom", "model": "qwen4-max"}, profile="map") == 12000
    # Explicit positive model output_limit is honored directly without role-level magic clamping
    assert resolve_compile_output_limit({"output_limit": 4096}, profile="curriculum") == 4096
    assert resolve_compile_output_limit({"output_limit": 16384}, profile="curriculum") == 16384
    assert resolve_compile_output_limit({"output_limit": 16384}, profile="session") == 16384
    assert resolve_compile_output_limit({"output_limit": 32000}, profile="map") == 32000

    # Continuation stitching deduplicates overlapping boundary text without corrupting flow
    stitched = stitch_markdown_continuation(
        "### Outbox 核心\n- 借用本地事务托管消息意图",
        "借用本地事务托管消息意图，投递异步化。\n### 待核实\n- WAL 延迟",
    )
    assert stitched == "### Outbox 核心\n- 借用本地事务托管消息意图，投递异步化。\n### 待核实\n- WAL 延迟"
    assert stitched.count("借用本地事务托管消息意图") == 1

    # Block starter after non-newline cut gets a clean line break
    block_stitched = stitch_markdown_continuation("### 第一节\n- 结论完整。", "### 第二节\n- 续写内容")
    assert block_stitched == "### 第一节\n- 结论完整。\n### 第二节\n- 续写内容"

    # Mid-citation `[` + `#2]`, mid-table-row `| a ` + `| b |`, and unclosed code fences stay intact
    assert stitch_markdown_continuation("投递异步化 [", "#2]") == "投递异步化 [#2]"
    assert stitch_markdown_continuation("| Outbox ", "| 12ms |") == "| Outbox | 12ms |"
    assert stitch_markdown_continuation("```python\nx = a ", "- b\n```") == "```python\nx = a - b\n```"
    assert stitch_markdown_continuation("```python\nx = 1", "```") == "```python\nx = 1\n```"


@pytest.mark.asyncio
async def test_compile_session_note_maps_adapter_timeout_error_to_timeout_code(monkeypatch):
    entries = [
        {"id": 1, "session_id": 1, "role": "user", "text": "讲 TurnFuse", "materials": []},
        {"id": 2, "session_id": 1, "role": "assistant", "text": "TurnFuse 是外层物理熔断器。", "materials": []},
    ]

    async def fake_timeout_result(self, messages, *, cfg, **kwargs):
        return LLMCallResult(ok=False, content=None, error={"kind": "timeout"})

    monkeypatch.setattr("app.domains.study.note_compiler.engine.AgentAdapter.complete", fake_timeout_result)
    with pytest.raises(NoteCompileError) as exc:
        await compile_session_note(
            entries,
            profile="curriculum",
            language="zh-CN",
            cfg={"provider": "custom", "api_key": "k", "model": "qwen4-max"},
        )
    assert exc.value.code == "TIMEOUT"


@pytest.mark.asyncio
async def test_compile_session_note_auto_continues_on_length_finish_and_fails_closed_when_exhausted(monkeypatch):
    entries = [
        {"id": 1, "session_id": 445, "role": "user", "text": "outbox 解决什么问题？", "materials": []},
        {"id": 2, "session_id": 445, "role": "assistant", "text": "借用数据库本地事务托管消息意图，投递异步化，并支持至少一次投递。", "materials": []},
    ]
    seen_cfgs: list[dict] = []
    seen_spans: list[str] = []
    calls = {"n": 0}

    async def fake_complete_continue(self, messages, *, cfg, **kwargs):
        seen_cfgs.append(dict(cfg))
        seen_spans.append(str(kwargs.get("span_name") or ""))
        calls["n"] += 1
        if calls["n"] == 1:
            return LLMCallResult(
                ok=True,
                content="### Outbox 核心机制\n- 借用数据库本地事务",
                finish_reason="length",
                usage={"total_tokens": 3200},
                meta={"reported_model": "qwen4-max"},
            )
        # Verify continuation call receives prior partial Markdown in assistant turn
        assert any(m.get("role") == "assistant" and "借用数据库本地事务" in str(m.get("content")) for m in messages)
        return LLMCallResult(
            ok=True,
            content="借用数据库本地事务托管消息意图，投递异步化。\n\n### 待核实\n- 下游幂等键设计 [#2]",
            finish_reason="stop",
            usage={"total_tokens": 900},
            meta={"reported_model": "qwen4-max"},
        )

    monkeypatch.setattr("app.domains.study.note_compiler.engine.AgentAdapter.complete", fake_complete_continue)
    res = await compile_session_note(
        entries,
        profile="curriculum",
        language="zh-CN",
        cfg={"provider": "custom", "api_key": "test", "model": "qwen4-max"},
    )
    assert seen_cfgs[0]["allow_length_finish"] is True
    assert seen_cfgs[0]["output_limit"] == 12000
    assert seen_spans == ["note_compile_single_pass", "note_compile_single_pass_cont_1"]
    assert res.tokens_used == 4100
    assert res.body.count("借用数据库本地事务") == 1
    assert "下游幂等键设计" in res.body

    # Exhausting all continuations must fail closed with LENGTH_LIMIT (never silently return truncated notes)
    async def fake_always_length(self, messages, *, cfg, **kwargs):
        return LLMCallResult(
            ok=True,
            content="### 永远截断的部分内容\n- 一直未完成",
            finish_reason="length",
            usage={"total_tokens": 4096},
            meta={"reported_model": "qwen4-max"},
        )

    monkeypatch.setattr("app.domains.study.note_compiler.engine.AgentAdapter.complete", fake_always_length)
    with pytest.raises(NoteCompileError) as exc:
        await compile_session_note(
            entries,
            profile="curriculum",
            language="zh-CN",
            cfg={"provider": "custom", "api_key": "test", "model": "qwen4-max", "output_limit": 4096},
        )
    assert exc.value.code == "LENGTH_LIMIT"

