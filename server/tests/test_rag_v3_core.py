"""TDD unit tests for RAG v3 core upgrades:
1. Token-budgeted Small-to-Big chunking (`tiktoken` + bilingual balance + table/code preservation)
2. Weighted MaxP RRF & query-feature dynamic weighting + contracted rerank pool
3. Parallel Stage-1 recall (PG BM25 || remote Embedding HTTP)
4. Hard wall-budget rerank timeout & fast circuit-breaking degradation
5. Strict `embedding_model` vector-space isolation (no cross-model cosine mixing)
6. No-key BM25 IDF-weighted term-coverage refusal gate & low-confidence prompt guardrail
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from app.ai.rag import knowledge_v2
from app.ai.rag.bm25_and_hnsw import _stage1b_pgvector_hnsw
from app.ai.rag.knowledge_indexer.chunk_builder import build_small_to_big_chunks
from app.ai.rag.knowledge_indexer.tokenizer import count_tokens
from app.ai.rag.providers import remote_http as remote_http_mod
from app.ai.rag.providers.remote_http import HttpRerankProvider, RemoteRagUnavailableError
from app.ai.rag.rerank_gate import _apply_degraded_gate
from app.ai.rag.rrf_fusion import compute_rrf_weights, fuse_maxp_weighted_rrf


def test_token_budgeted_chunker_balances_chinese_and_english_and_preserves_structures() -> None:
    en_doc = "# Distributed Raft\n\n" + " ".join(
        f"Section {i}: PreVote prevents partitioned follower node-{i} from incrementing currentTerm prematurely and disrupting healthy leader election."
        for i in range(1, 20)
    )
    zh_doc = "# 分布式共识\n\n" + "".join(
        f"第{i}条规则：当网络分区导致跟随者节点{i}无法收到心跳时，开启预投票机制可以避免任期号无意义膨胀并防止主节点误退位。"
        for i in range(1, 16)
    )
    _, en_children = build_small_to_big_chunks(
        doc_title="Raft Guide",
        markdown_text=en_doc,
        parent_target_tokens=600,
        child_target_tokens=180,
        child_overlap_tokens=30,
    )
    _, zh_children = build_small_to_big_chunks(
        doc_title="共识指南",
        markdown_text=zh_doc,
        parent_target_tokens=600,
        child_target_tokens=180,
        child_overlap_tokens=30,
    )
    assert len(en_children) >= 2
    assert len(zh_children) >= 2
    # Both languages stay close to token budget rather than English getting over-fragmented by char count
    for c in en_children:
        assert c.token_count == count_tokens(c.chunk_text)
        assert c.token_count <= 260
    for c in zh_children:
        assert c.token_count == count_tokens(c.chunk_text)
        assert c.token_count <= 260
    # English chunks carry substantially more characters per chunk than old 310-char fixed split
    assert max(len(c.raw_body) for c in en_children) > 450

    # Oversized Markdown table repeats header on every slice
    rows = "\n".join(f"| param_{i} | {i * 10}ms | Controls retry backoff step {i} in production |" for i in range(25))
    tbl_md = f"# Config Table\n\n| Parameter | Value | Description |\n| --- | --- | --- |\n{rows}\n"
    _, tbl_children = build_small_to_big_chunks(
        doc_title="Config",
        markdown_text=tbl_md,
        child_target_tokens=160,
    )
    assert len(tbl_children) >= 2
    assert all("| Parameter | Value | Description |" in c.raw_body for c in tbl_children)

    # Legacy `*_chars` kwargs remain backwards-compatible
    parents_legacy, children_legacy = build_small_to_big_chunks(
        doc_title="Legacy",
        markdown_text=en_doc,
        parent_target_chars=1200,
        child_target_chars=300,
        child_overlap_chars=45,
    )
    assert len(parents_legacy) >= 1 and len(children_legacy) >= 2


def test_weighted_rrf_protects_strong_bm25_and_adapts_to_query_features() -> None:
    wb_lex, wd_lex, prof_lex = compute_rrf_weights(
        "pgvector 中 hnsw.ef_search 参数怎么调优",
        ["hnsw.ef_search", "pgvector", "调优"],
        base_bm25_weight=0.60,
        base_dense_weight=0.40,
        dynamic=True,
    )
    assert prof_lex == "dynamic_lexical_heavy"
    assert wb_lex > wd_lex and wb_lex >= 0.70

    wb_sem, wd_sem, prof_sem = compute_rrf_weights(
        "高并发场景下怎么避免数据库被打爆",
        ["高并发", "数据库"],
        base_bm25_weight=0.60,
        base_dense_weight=0.40,
        dynamic=True,
    )
    assert prof_sem == "dynamic_semantic_heavy"
    assert wd_sem > wb_sem

    # Equal 1:1 RRF lets mediocre dual-hit docs push BM25 #1 down; 0.80:0.20 weighted RRF restores BM25 #1 to rank 1
    rows = {
        i: SimpleNamespace(id=i, source_kind="knowledge_doc", source_id=f"doc-{i}")
        for i in range(1, 20)
    }
    bm25_list = [
        {"row": rows[1], "bm25_score": 12.0},
        {"row": rows[2], "bm25_score": 8.0},
        {"row": rows[3], "bm25_score": 7.0},
        {"row": rows[4], "bm25_score": 6.0},
        {"row": rows[5], "bm25_score": 5.0},
        {"row": rows[6], "bm25_score": 4.8},
        {"row": rows[7], "bm25_score": 4.6},
        {"row": rows[8], "bm25_score": 4.4},
    ] + [{"row": rows[i], "bm25_score": 4.0 - i * 0.1} for i in range(9, 16)]
    dense_list = [
        {"row": rows[16], "dense_sim": 0.62},
        {"row": rows[17], "dense_sim": 0.61},
        {"row": rows[18], "dense_sim": 0.60},
        {"row": rows[19], "dense_sim": 0.59},
        {"row": rows[6], "dense_sim": 0.58},
        {"row": rows[7], "dense_sim": 0.57},
        {"row": rows[8], "dense_sim": 0.56},
    ]
    fused_equal = fuse_maxp_weighted_rrf(
        bm25_list=bm25_list,
        dense_list=dense_list,
        active_mode="hybrid_rrf",
        rrf_k=20,
        bm25_weight=0.50,
        dense_weight=0.50,
        rerank_pool_limit=10,
        max_children_per_doc=2,
        top_k_docs=8,
    )
    equal_rank_of_1 = next(i for i, e in enumerate(fused_equal, start=1) if e["row"].id == 1)
    assert equal_rank_of_1 >= 4

    fused = fuse_maxp_weighted_rrf(
        bm25_list=bm25_list,
        dense_list=dense_list,
        active_mode="hybrid_rrf_rerank",
        rrf_k=20,
        bm25_weight=0.85,
        dense_weight=0.15,
        rerank_pool_limit=10,
        max_children_per_doc=2,
        top_k_docs=8,
    )
    assert len(fused) == 10
    assert fused[0]["row"].id == 1


@pytest.mark.asyncio
async def test_stage1_parallelizes_bm25_and_embedding_http(monkeypatch: pytest.MonkeyPatch) -> None:
    chunk = SimpleNamespace(
        id=7,
        document_id=None,
        parent_chunk_id=None,
        source_kind="knowledge_doc",
        source_id="d7",
        chunk_index=0,
        locator_label="p.1",
        title="Parallel Test",
        chunk_text="pgvector HNSW parallel recall test",
        token_freq={"pgvector": 2, "hnsw": 2},
        meta={"doc_title": "Parallel Test", "file_name": "p.md", "file_suffix": ".md"},
    )

    async def fake_stats(*_a, **_kw):
        return 20, 50.0, {"pgvector": 2.2, "hnsw": 2.4}

    async def slow_bm25(*_a, **_kw):
        await asyncio.sleep(0.12)
        return [{"row": chunk, "bm25_score": 5.5}]

    seen_embed_model: list[str | None] = []

    async def fake_hnsw(*_a, **kw):
        seen_embed_model.append(kw.get("embedding_model"))
        return [{"row": chunk, "dense_sim": 0.88}]

    class _SlowEmbedder:
        model_id = "Qwen/Qwen3-Embedding-0.6B"
        dim = 512

        async def embed_query(self, _text: str):
            await asyncio.sleep(0.12)
            return [0.1] * 512

    class _FastReranker:
        model_id = "BAAI/bge-reranker-v2-m3"

        async def rerank(self, _q: str, docs):
            return [0.92 for _ in docs]

    monkeypatch.setattr(knowledge_v2, "_load_bm25_stats_and_idf", fake_stats)
    monkeypatch.setattr(knowledge_v2, "_stage1a_okapi_bm25", slow_bm25)
    monkeypatch.setattr(knowledge_v2, "_stage1b_pgvector_hnsw", fake_hnsw)
    monkeypatch.setattr(knowledge_v2, "get_embedding_provider", lambda: _SlowEmbedder())
    monkeypatch.setattr(knowledge_v2, "get_rerank_provider", lambda: _FastReranker())

    t0 = time.perf_counter()
    out = await knowledge_v2.retrieve_knowledge_v2(
        SimpleNamespace(),
        workspace_id=1,
        query="pgvector HNSW",
        mode="hybrid_rrf_rerank",
        include_debug=True,
    )
    elapsed = time.perf_counter() - t0
    # Serial would be >= 0.24s; parallel overlaps the two 0.12s sleeps
    assert elapsed < 0.21
    assert seen_embed_model == ["Qwen/Qwen3-Embedding-0.6B"]
    assert out["retrieval_confidence"] == "high"
    assert out["diagnostics"]["rrf_config"]["rerank_pool_limit"] == 16

    out_scoped = await knowledge_v2.retrieve_knowledge_v2(
        SimpleNamespace(),
        workspace_id=1,
        query="pgvector HNSW",
        source_kinds=("knowledge_doc",),
        mode="hybrid_rrf_rerank",
        include_debug=True,
    )
    assert out_scoped["diagnostics"]["rrf_config"]["rerank_pool_limit"] == 12


@pytest.mark.asyncio
async def test_http_rerank_hard_wall_budget_fails_fast_and_trips_breaker(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _allow_url(_url: str) -> None:
        return None

    class _HangingClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, *_args, **_kw):
            await asyncio.sleep(5.0)
            raise AssertionError("should have timed out by wall_budget")

    monkeypatch.setattr(remote_http_mod, "validate_model_url", _allow_url)
    monkeypatch.setattr(remote_http_mod, "model_client", lambda _u, **kw: _HangingClient())

    rr = HttpRerankProvider(
        base_url="https://api.siliconflow.cn/v1",
        api_key="sk-test",
        model_id="BAAI/bge-reranker-v2-m3",
        timeout=0.35,
        wall_budget=0.35,
        max_retries=1,
        failure_threshold=2,
    )
    t0 = time.perf_counter()
    with pytest.raises(RemoteRagUnavailableError, match="wall budget"):
        await rr.rerank("query", ["doc a", "doc b"])
    assert (time.perf_counter() - t0) < 0.8

    with pytest.raises(RemoteRagUnavailableError, match="wall budget"):
        await rr.rerank("query", ["doc a"])
    assert rr._breaker.is_open is True


def test_degraded_bm25_idf_term_coverage_gate_blocks_single_term_ood_noise() -> None:
    cfg = SimpleNamespace(
        DEGRADED_BM25_ANSWERABLE_SCORE=2.8,
        DEGRADED_BM25_KEEP_RATIO=0.45,
        DEGRADED_BM25_MIN_TERM_COVERAGE=0.42,
    )
    q_terms = ["redis", "分布式锁", "redlock", "时钟漂移"]
    term_idf = {"redis": 1.4, "分布式锁": 2.6, "redlock": 3.5, "时钟漂移": 3.2}

    # OOD decoy: matches only generic "redis" (coverage ~ 1.4 / 10.7 = 0.13) -> must be refused
    decoy = {
        "row": SimpleNamespace(source_kind="knowledge_doc", token_freq={"redis": 8, "缓存": 5}),
        "bm25_score": 3.2,
        "rrf_score": 0.03,
        "ce_score": 3.2,
    }
    kept_ood, _ = _apply_degraded_gate(
        [decoy],
        use_bm25=True,
        rag_cfg_mod=cfg,
        total_chunks=100,
        query_terms=q_terms,
        term_idf=term_idf,
    )
    assert kept_ood == []

    # True hit: matches "redis", "redlock", "时钟漂移" (coverage ~ 0.76) -> survives cleanly
    good = {
        "row": SimpleNamespace(source_kind="knowledge_doc", token_freq={"redis": 3, "redlock": 2, "时钟漂移": 1}),
        "bm25_score": 6.4,
        "rrf_score": 0.04,
        "ce_score": 6.4,
    }
    kept_pos, _ = _apply_degraded_gate(
        [good, decoy],
        use_bm25=True,
        rag_cfg_mod=cfg,
        total_chunks=100,
        query_terms=q_terms,
        term_idf=term_idf,
    )
    assert len(kept_pos) == 1
    assert kept_pos[0] is good


@pytest.mark.asyncio
async def test_dense_stage_isolates_vector_spaces_by_embedding_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """JSONB fallback & pgvector path must filter strictly by `embedding_model` to prevent cross-model mixing."""
    captured_sql: list[str] = []

    async def _no_vec_col(_session, _col):
        return None

    class _FakeScalars:
        def all(self):
            return []

    class _FakeSession:
        async def scalars(self, stmt):
            captured_sql.append(str(stmt.compile(compile_kwargs={"literal_binds": True})))
            return _FakeScalars()

    monkeypatch.setattr("app.ai.rag.bm25_and_hnsw._search_vec_col_type", _no_vec_col)
    res = await _stage1b_pgvector_hnsw(
        _FakeSession(),
        workspace_id=1,
        include_public=False,
        query_vec=[0.1] * 512,
        embedding_model="Qwen/Qwen3-Embedding-0.6B",
    )
    assert res == []
    assert captured_sql and "embedding_model = 'Qwen/Qwen3-Embedding-0.6B'" in captured_sql[0]
