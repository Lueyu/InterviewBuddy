"""TDD tests for Task 4: Neural RAG Providers, Small-to-Big Async Indexer, Okapi BM25 DF Stats, and A6 Persistent Memory Vectors."""
from __future__ import annotations

import math

import pytest
from sqlalchemy import select, text

from app.ai.memory.long_term.ranking import (
    ensure_memory_embeddings,
    query_workspace_memories_pgvector,
    rank_memories_hybrid,
)
from app.ai.rag.knowledge_indexer import (
    build_small_to_big_chunks,
    delete_knowledge_document_index,
    ingest_knowledge_document_bytes,
    reindex_knowledge_document,
    scope_key_for_workspace,
)
from app.ai.rag.providers import get_embedding_provider, get_rerank_provider, reset_default_rag_providers, using_rag_providers
from app.models import KnowledgeDocument, KnowledgeParentChunk, MemoryItem, SearchChunk, SearchTermDf, SearchWorkspaceStats
from rag_test_fakes import DeterministicHashEmbeddingProvider, DeterministicOverlapRerankProvider


@pytest.fixture(autouse=True)
def _use_deterministic_rag_providers():
    reset_default_rag_providers()
    with using_rag_providers(
        embedder=DeterministicHashEmbeddingProvider(),
        reranker=DeterministicOverlapRerankProvider(),
    ):
        yield
    reset_default_rag_providers()


def test_rag_provider_vector_norm_and_rerank_probability_contracts():
    embedder = get_embedding_provider()
    reranker = get_rerank_provider()

    q_vec = embedder.embed_query_sync("为什么不建议在高选择率过滤下盲目使用 HNSW 索引")
    assert len(q_vec) == 512
    norm = math.sqrt(sum(v * v for v in q_vec))
    assert abs(norm - 1.0) < 1e-4

    d_vecs = embedder.embed_documents_sync(
        [
            "pgvector 在高过滤选择率下执行后过滤会导致 HNSW 图遍历断连，需开启 iterative_scan。",
            "React useEffect 依赖数组为空时仅在组件挂载后执行一次。",
        ]
    )
    assert len(d_vecs) == 2 and len(d_vecs[0]) == 512

    # Cross-Encoder distinguishes negation vs affirmative condition cleanly in (0, 1)
    probs = reranker.rerank_sync(
        "为什么不建议在低基数过滤下直接用默认 HNSW",
        [
            "当过滤条件非常苛刻时，不建议直接使用默认 HNSW，因为 post-filtering 会丢近邻导致漏召回。",
            "在无过滤的全表近似最近邻检索中，强烈建议使用默认 HNSW 以获得亚毫秒延迟。",
            "番茄炒蛋需要先炒鸡蛋盛出备用再下番茄出汁。",
        ],
    )
    assert len(probs) == 3
    assert all(0.0 < p < 1.0 for p in probs)
    assert probs[0] > probs[1] > probs[2]


def test_small_to_big_chunker_repeats_markdown_table_headers_and_overlaps_sentences():
    # Create an oversized 35-row Markdown table so it splits across multiple child chunks
    header = "| 参数名称 | 默认值 | 生产调优说明 |\n| --- | --- | --- |"
    rows = [
        f"| param_ knob_{i:02d} | {i * 10}ms | 控制分布式共识节点第 {i:02d} 阶段心跳超时与批次刷盘阈值配置说明 |"
        for i in range(1, 36)
    ]
    md = (
        "<!-- cp:loc=第 7 页 -->\n"
        "# 存储引擎参数手册\n\n"
        "## 核心刷盘配置表\n\n"
        + header
        + "\n"
        + "\n".join(rows)
        + "\n\n"
        "<!-- cp:loc=第 8 页 -->\n"
        "## 故障恢复机制\n\n"
        + " ".join(
            [
                f"第 {k} 步：节点重启后首先校验预写日志 WAL 的 CRC32 校验和并重放未刷盘事务页。"
                for k in range(1, 18)
            ]
        )
    )

    parents, children = build_small_to_big_chunks(
        doc_title="Raft存储手册.pdf",
        markdown_text=md,
    )
    assert len(parents) >= 2
    assert len(children) > len(parents)

    # Every child chunk carved from the oversized table MUST contain the Markdown table header!
    table_children = [c for c in children if "param_ knob_" in c.raw_body]
    assert len(table_children) >= 2
    for tc in table_children:
        assert "| 参数名称 | 默认值 | 生产调优说明 |" in tc.raw_body
        assert "| --- | --- | --- |" in tc.raw_body
        assert tc.locator_label == "第 7 页"
        assert "cp:loc=" not in tc.chunk_text

    # Prose children in section 2 have ~15% sentence overlap and carry page 8 locator
    prose_children = [c for c in children if "预写日志 WAL" in c.raw_body]
    assert len(prose_children) >= 2
    assert all(pc.locator_label == "第 8 页" for pc in prose_children)
    # Check sliding sentence overlap between consecutive prose children under same parent
    same_parent_pairs = [
        (prose_children[i], prose_children[i + 1])
        for i in range(len(prose_children) - 1)
        if prose_children[i].parent_index == prose_children[i + 1].parent_index
    ]
    assert same_parent_pairs, "expected multiple child chunks within one prose parent"
    c0, c1 = same_parent_pairs[0]
    tail_probe = c0.raw_body[-30:]
    assert tail_probe[:12] in c1.raw_body


@pytest.mark.asyncio
async def test_async_indexer_maintains_exact_bm25_df_deltas_on_upsert_and_delete(db_session, test_workspace):
    md_v1 = (
        "# PostgreSQL 索引指南\n\n"
        "## HNSW 参数调优\n\n"
        "在多租户过滤查询中开启 iterative_scan 可以避免 pgvector HNSW 后过滤空洞。\n"
    ).encode("utf-8")

    doc = await ingest_knowledge_document_bytes(
        db_session,
        workspace_id=test_workspace.id,
        file_name="pg_hnsw_guide.md",
        raw_bytes=md_v1,
    )
    assert doc.status == KnowledgeDocument.STATUS_READY
    assert doc.parent_chunk_count >= 1
    assert doc.child_chunk_count >= 1

    scope = scope_key_for_workspace(test_workspace.id)
    stats_v1 = await db_session.get(SearchWorkspaceStats, scope)
    assert stats_v1 is not None
    assert stats_v1.chunk_count == doc.child_chunk_count
    assert stats_v1.total_doc_len > 0

    df_iter_v1 = await db_session.get(SearchTermDf, (scope, "iterative_scan"))
    assert df_iter_v1 is not None and df_iter_v1.doc_freq >= 1

    # Verify pgvector 512d column is populated when extension is enabled
    has_vec = (
        await db_session.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
    ).scalar_one_or_none()
    if has_vec:
        non_null_vecs = (
            await db_session.execute(
                text("SELECT count(*) FROM search_chunks WHERE document_id = :did AND embedding_512 IS NOT NULL"),
                {"did": doc.id},
            )
        ).scalar_one()
        assert non_null_vecs == doc.child_chunk_count

    # Re-index document replacing `iterative_scan` with `autovacuum_freeze` -> old term DF drops to 0!
    doc.parsed_markdown = "# PostgreSQL 维护\n\n调优 autovacuum_freeze 防止事务 ID 回卷停机。"
    await reindex_knowledge_document(db_session, doc)
    await db_session.commit()

    df_iter_v2 = await db_session.get(SearchTermDf, (scope, "iterative_scan"), populate_existing=True)
    assert df_iter_v2 is None or df_iter_v2.doc_freq == 0
    df_freeze_v2 = await db_session.get(SearchTermDf, (scope, "autovacuum_freeze"), populate_existing=True)
    assert df_freeze_v2 is not None and df_freeze_v2.doc_freq >= 1

    # Delete document -> workspace chunk_count and total_doc_len return cleanly to 0!
    doc_id = doc.id
    await delete_knowledge_document_index(db_session, doc)
    await db_session.commit()

    stats_after_del = await db_session.get(SearchWorkspaceStats, scope, populate_existing=True)
    assert stats_after_del is not None
    assert stats_after_del.chunk_count == 0
    assert stats_after_del.total_doc_len == 0
    remaining_parents = (
        await db_session.scalars(select(KnowledgeParentChunk).where(KnowledgeParentChunk.document_id == doc_id))
    ).all()
    remaining_children = (
        await db_session.scalars(select(SearchChunk).where(SearchChunk.document_id == doc_id))
    ).all()
    assert remaining_parents == []
    assert remaining_children == []


@pytest.mark.asyncio
async def test_a6_persistent_memory_embeddings_and_pgvector_recall(db_session, test_workspace):
    m_target = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="KnowledgeGapSignal",
        content="在 Raft 领导者选举脑裂与 PreVote 预投票防干扰机制上回答不够完整",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
    )
    m_other = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="偏好使用深色终端配色和等宽字体阅读代码",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
    )
    db_session.add_all([m_target, m_other])
    await db_session.flush()

    await ensure_memory_embeddings(db_session, [m_target, m_other])
    await db_session.commit()

    assert m_target.embedding_json is not None and len(m_target.embedding_json) == 512
    assert m_target.embedding_model != ""

    candidates = await query_workspace_memories_pgvector(
        db_session,
        workspace_id=test_workspace.id,
        query="Raft 领导者选举脑裂与 PreVote 预投票防干扰机制",
        mtypes=("KnowledgeGapSignal", "Preference"),
        limit=5,
    )
    ranked = rank_memories_hybrid(candidates, "Raft 领导者选举脑裂与 PreVote 预投票防干扰机制")
    assert ranked[0][0].id == m_target.id


@pytest.mark.asyncio
async def test_a8_standalone_worker_claims_and_reindexes_expired_knowledge_job(db_session, test_workspace):
    from datetime import datetime, timedelta, timezone
    from app.ai.rag.knowledge_indexer import process_next_knowledge_index_job
    from app.db import SessionLocal

    doc = KnowledgeDocument(
        workspace_id=test_workspace.id,
        source_kind="uploaded_file",
        title="Standalone Worker Recovery Guide",
        file_name="worker-guide.md",
        file_suffix=".md",
        file_size_bytes=256,
        raw_sha256="a" * 64,
        parsed_markdown="# Lease Recovery\n\nPostgreSQL FOR UPDATE SKIP LOCKED prevents duplicate worker indexing.",
        status=KnowledgeDocument.STATUS_INDEXING,
        progress_pct=50,
        lease_owner="crashed-worker",
        lease_until=datetime.now(timezone.utc) - timedelta(minutes=5),
        fencing_token=1,
    )
    db_session.add(doc)
    await db_session.commit()
    doc_id = doc.id

    ran = await process_next_knowledge_index_job(SessionLocal, "standalone-worker-1")
    assert ran is True

    db_session.expire_all()
    refreshed = await db_session.get(KnowledgeDocument, doc_id)
    assert refreshed is not None
    assert refreshed.status == KnowledgeDocument.STATUS_READY
    assert refreshed.fencing_token >= 2
    assert refreshed.child_chunk_count >= 1
    assert refreshed.lease_owner is None
