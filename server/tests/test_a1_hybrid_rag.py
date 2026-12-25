"""Tests for A1: Structured Chunking, Contextual Headers, AST Code Splitting & 4-Stage Hybrid RAG."""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from acceptance.rag_ablation_a1 import run_four_stage_ablation_in_session
from rag_test_fakes import DeterministicHashEmbeddingProvider, DeterministicOverlapRerankProvider

from app.models import Question, SearchChunk, StudyNote, StudyNoteVersion, StudySession, Workspace
from app.ai.rag import chunk_markdown_document, chunk_source_line_ranges, search_bank_paginated, sync_workspace_library_chunks
from app.ai.rag.providers import reset_default_rag_providers, using_rag_providers
from app.domains.project.sources import _ensure_codekit; _ensure_codekit()
from codekit.autopilot import StageError, _split_source
from app.domains.study.context_snapshot import library_sources


@pytest.fixture
def _fake_rag_providers():
    reset_default_rag_providers()
    with using_rag_providers(
        embedder=DeterministicHashEmbeddingProvider(),
        reranker=DeterministicOverlapRerankProvider(),
    ):
        yield
    reset_default_rag_providers()


def test_markdown_chunking_preserves_code_fences_and_injects_parent_headers():
    long_doc = (
        "# 混合检索架构总览\n"
        "第一部分介绍整体设计。\n\n"
        "## 切块与上下文头\n"
        "Q1: 为什么要做父子上下文头注入？\n"
        "如果不注入标题，子块里的“它”会丢失指代对象，而且超过 512 token 会被 bge-small-zh 静默截断。\n\n"
        "```python\n"
        "def build_header(doc_title: str, section: str) -> str:\n"
        "    # Markdown Heading Inside Code Fence Should NOT Split:\n"
        "    # ## fake_heading_inside_code\n"
        "    return f'[{doc_title} | {section}]'\n"
        "```\n\n"
        "## Cross-Encoder 重排阶段\n"
        + ("重排模型对 Top-50 候选计算细粒度交互得分，过滤无关噪声。" * 25)
    )
    chunks = chunk_markdown_document(
        "RAG 核心讲义",
        long_doc,
        kind_label="学习资料笔记",
        skill_or_topic="rag",
        max_chars=450,
    )
    assert len(chunks) >= 3
    for ch in chunks:
        assert ch.contextual_header.startswith("[来源: 学习资料笔记 | 文档: RAG 核心讲义 | 领域: rag | 章节:")
        assert ch.chunk_text.startswith(ch.contextual_header)
        assert len(ch.chunk_text) <= 650

    # Code fence with `# ## fake_heading_inside_code` stayed intact inside a single chunk
    fence_chunks = [c for c in chunks if "def build_header" in c.chunk_text]
    assert len(fence_chunks) == 1
    assert "return f'[{doc_title} | {section}]'" in fence_chunks[0].chunk_text


def test_ast_source_chunking_never_splits_mid_function_and_preserves_line_numbers():
    py_source = (
        "import os\n\n"
        "def alpha(x: int) -> int:\n"
        + "".join(f"    v_{i} = x + {i}\n" for i in range(18))
        + "    return v_17\n\n"
        "class WorkerEngine:\n"
        "    def step_one(self) -> str:\n"
        + "".join(f"        s_{i} = 'ok_{i}'\n" for i in range(18))
        + "        return s_17\n\n"
        "    async def step_two(self) -> int:\n"
        + "".join(f"        n_{i} = {i} * 2\n" for i in range(18))
        + "        return n_17\n"
    )
    chunks = chunk_source_line_ranges("server/worker.py", py_source, limit=950)
    assert len(chunks) >= 2
    # Contiguous 1..N coverage with zero dropped or duplicated lines
    assert chunks[0]["start_line"] == 1
    for i in range(len(chunks) - 1):
        assert chunks[i]["end_line"] + 1 == chunks[i + 1]["start_line"]
    assert chunks[-1]["end_line"] == len(py_source.splitlines())
    # `def alpha` and its `return v_17` remain in the same chunk (not torn mid-function)
    alpha_chunk = next(c for c in chunks if "def alpha" in c["content"])
    assert "return v_17" in alpha_chunk["content"]

    # _split_source compatibility & INPUT_TOO_LARGE guard
    split_res = _split_source(
        {
            "source_id": 1,
            "source_revision": "sha-1",
            "path": "server/worker.py",
            "content": py_source,
            "normalizations": [{"line": 4, "kind": "tabs"}],
        },
        limit=950,
    )
    assert len(split_res) == len(chunks)
    assert split_res[0]["normalizations"] == [{"line": 4, "kind": "tabs"}]

    with pytest.raises(StageError):
        _split_source(
            {"source_id": 2, "source_revision": "sha-2", "path": "big.py", "content": "x" * 200},
            limit=100,
        )


@pytest.mark.asyncio
async def test_search_chunks_sha256_incremental_sync_and_long_note_deep_span(
    db_session, test_workspace, _fake_rag_providers
):
    """Long 20,000-char note is chunked without 512-token loss; unchanged sync skips writes; edits invalidate."""
    other_ws = Workspace(slug=f"a1-other-{uuid4().hex[:8]}", name="Other")
    sess = StudySession(
        workspace_id=test_workspace.id,
        title="Long note session",
        status="active",
        context={"topic": "rag", "skill_ids": [], "sources": []},
    )
    db_session.add_all([other_ws, sess])
    await db_session.flush()

    # Create a 20,000-char study note where target technical evidence sits at the VERY END (>18,000 chars)
    filler = ("## 背景铺垫章节\n这是一段常规工程背景介绍，讨论基础目录结构与配置约定。\n\n") * 480
    deep_tail = (
        "## 终章：跨节点事务性 Outbox 幂等重放\n"
        "当评分 Worker 被 kill -9 强杀或容器重建时，通过 PostgreSQL assessment_step_outbox 表按 "
        "(step_id, input_hash) 直接重放缓存结果，实现零重复付费调用。\n"
    )
    full_body = filler + deep_tail
    assert len(full_body) > 16000

    note = StudyNote(workspace_id=test_workspace.id, origin_session_id=sess.id, title="超长分布式可靠性笔记")
    db_session.add(note)
    await db_session.flush()
    v1 = StudyNoteVersion(
        note_id=note.id,
        title=note.title,
        author="user",
        body=full_body,
        sources=[],
        session_ids=[],
        coverage=[],
    )
    db_session.add(v1)
    await db_session.flush()
    note.current_version_id = v1.id

    q_row = Question(
        workspace_id=test_workspace.id,
        short_code=f"a1-q-{uuid4().hex[:8]}",
        title="如何用 Outbox 防止进程崩溃重启重复扣费？",
        topic="reliability",
        qtype="open",
        difficulty=4,
    )
    foreign_q = Question(
        workspace_id=other_ws.id,
        short_code=f"a1-fq-{uuid4().hex[:8]}",
        title="外租户私有 Outbox 机密题目",
        topic="reliability",
        qtype="open",
        difficulty=4,
    )
    db_session.add_all([q_row, foreign_q])
    await db_session.commit()

    # First sync indexes all chunks
    stats1 = await sync_workspace_library_chunks(db_session, test_workspace.id)
    assert stats1["synced"] >= 2
    chunk_count = await db_session.scalar(
        select(func.count(SearchChunk.id)).where(
            SearchChunk.workspace_id == test_workspace.id,
            SearchChunk.source_kind == "library_note",
            SearchChunk.source_id == str(note.id),
        )
    )
    assert chunk_count >= 20

    # Second sync with unchanged SHA-256 performs 0 re-syncs
    stats2 = await sync_workspace_library_chunks(db_session, test_workspace.id)
    assert stats2["synced"] == 0 and stats2["skipped"] >= 2

    # Deep-tail query retrieves section at >16,000 chars (would have been lost by LEFT(body, 240) or 512-tok truncation!)
    res = await library_sources(
        db_session,
        test_workspace.id,
        "看看资料库里 Outbox 怎么防止 Worker 强杀后重复付费调用",
    )
    note_hits = [s for s in res["sources"] if s["kind"] == "library_note"]
    assert note_hits, "Deep tail note chunk must be recalled"
    assert "assessment_step_outbox" in note_hits[0]["text"]
    assert all(str(s.get("id")) != str(foreign_q.id) for s in res["sources"])

    # Paginated search_bank tool contract (A3 + B1)
    page1 = await search_bank_paginated(
        db_session, test_workspace.id, query="Outbox 重复扣费", limit=1, offset=0
    )
    assert page1["returned"] == 1 and page1["total_matched"] >= 2 and page1["truncated"] is True
    page2 = await search_bank_paginated(
        db_session, test_workspace.id, query="Outbox 重复扣费", limit=5, offset=1
    )
    assert page2["returned"] >= 1 and page2["offset"] == 1

    # Updating note version invalidates old SHA-256 and shrinks stale chunks
    v2 = StudyNoteVersion(
        note_id=note.id,
        title=note.title,
        author="user",
        body="## 精简版\n已改为单段说明：使用 pgvector HNSW 索引加速近邻向量检索。",
        sources=[],
        session_ids=[],
        coverage=[],
    )
    db_session.add(v2)
    await db_session.flush()
    note.current_version_id = v2.id
    await db_session.commit()

    stats3 = await sync_workspace_library_chunks(db_session, test_workspace.id)
    assert stats3["synced"] == 1
    new_chunk_count = await db_session.scalar(
        select(func.count(SearchChunk.id)).where(
            SearchChunk.workspace_id == test_workspace.id,
            SearchChunk.source_kind == "library_note",
            SearchChunk.source_id == str(note.id),
        )
    )
    assert new_chunk_count == 1


@pytest.mark.asyncio
async def test_four_stage_ablation_beats_lexical_baseline_on_frozen_a4(db_session):
    """A1 Gate: 4-stage ablation on frozen 72-query A4 fixture proves clear gains and zero foreign leaks."""
    if not (os.environ.get("SILICONFLOW_API_KEY") or os.environ.get("RAG_EMBEDDING_API_KEY")):
        pytest.skip("Live neural 4-stage ablation requires remote RAG credentials (SILICONFLOW_API_KEY).")
    report = await run_four_stage_ablation_in_session(db_session)
    by_stage = {row["stage"]: row for row in report["ablation_table"]}

    lex = by_stage["lexical"]
    bm25 = by_stage["chunked_bm25"]
    rrf = by_stage["hybrid_rrf"]
    rerank = by_stage["hybrid_rrf_rerank"]

    # Zero cross-tenant leakage across every single stage
    for st in (lex, bm25, rrf, rerank):
        assert st["foreign_workspace_leak_count"] == 0

    # Colloquial paraphrase jumps dramatically from 0.0 lexical baseline
    assert lex["colloquial_recall_at_12"] == 0.0
    assert bm25["colloquial_recall_at_12"] > lex["colloquial_recall_at_12"]
    assert rrf["recall_at_12"] > bm25["recall_at_12"]
    assert rerank["recall_at_12"] >= 0.90
    assert rerank["mrr"] > lex["mrr"] + 0.20
    assert rerank["ndcg_at_12"] > lex["ndcg_at_12"] + 0.20
    assert rerank["unanswerable_empty_precision"] >= lex["unanswerable_empty_precision"]


@pytest.mark.asyncio
async def test_sync_workspace_library_chunks_batches_embeddings_in_single_pass(
    db_session, test_workspace, monkeypatch, _fake_rag_providers
):
    """Syncing N questions must batch embeddings into 1 vectorized provider call instead of N serial calls."""
    from uuid import uuid4
    from app.ai.rag.knowledge_indexer import jobs as ki_jobs
    from app.ai.rag.providers import get_embedding_provider
    from app.models import Question

    real_embedder = get_embedding_provider()
    embed_calls: list[int] = []
    orig_embed = real_embedder.embed_documents

    async def _counting_embed(texts):
        embed_calls.append(len(texts))
        return await orig_embed(texts)

    monkeypatch.setattr(real_embedder, "embed_documents", _counting_embed)
    monkeypatch.setattr(ki_jobs, "get_embedding_provider", lambda: real_embedder)

    for i in range(12):
        db_session.add(
            Question(
                short_code=f"BATCH-{i:02d}-{uuid4().hex[:6]}",
                workspace_id=test_workspace.id,
                title=f"Vectorized Batch RAG Sync Question #{i}: HNSW vs BM25 RRF",
                qtype="open",
                topic="rag",
            )
        )
    await db_session.flush()

    stats = await sync_workspace_library_chunks(db_session, test_workspace.id, include_public=False)
    assert stats["synced"] >= 12
    assert len(embed_calls) == 1 and embed_calls[0] >= 12
