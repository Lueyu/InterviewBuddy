"""Wave 3 RAG production-closure unit & PostgreSQL integration tests:
1. Chunk-level incremental vector reuse & eliminating `embedding_json` double-storage when pgvector succeeds
2. 4D `rag_lineage` snapshot (`doc_versions`, `index_version`, `prompt_version`, `chat_model`) + dev diagnostics visibility
3. Stage 4 Context Packing: Jaccard >= 0.82 dedup, `updated_at` recency preference, and hard token budget cap
4. Dual-tier bounded TTL LRU caches (L1 query embed + L2 retrieval), `bypass_cache`, corpus-fingerprint auto-invalidation, and provider-reset clearing
5. Agent tool guidance for complex multi-entity / cross-document query decomposition (leaving `query_rewriter.py` untouched)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import math
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text

from app.ai.harness.mcp.server import _FALLBACK_DESCRIPTIONS
from app.ai.harness.tools.generic.search_tool import SEARCH_KNOWLEDGE_SPEC
from app.ai.harness.tools.prompts import agent_tools_prompt
from app.ai.rag import (
    CHUNKER_VERSION,
    get_rag_cache_stats,
    invalidate_rag_caches,
    pack_parent_contexts,
    retrieve_knowledge_v2,
    shingle_jaccard,
)
from app.ai.rag import query_rewriter
from app.ai.rag.context_cache import enrich_rag_lineage_for_trace
from app.ai.rag.knowledge_indexer import (
    delete_knowledge_document_index,
    reindex_knowledge_document,
)
from app.ai.rag.knowledge_indexer import store as indexer_store
from app.ai.rag.knowledge_indexer.tokenizer import count_tokens
from app.ai.rag.providers import reset_default_rag_providers, using_rag_providers
from app.db import get_session
from app.entrypoints import mcp_evidence_server
from app.main import app
from app.models import KnowledgeDocument, KnowledgeParentChunk, SearchChunk


def _deterministic_vec(text_val: str, dim: int = 512) -> list[float]:
    seed = hashlib.sha256(text_val.encode("utf-8")).digest()
    raw = [((seed[i % len(seed)] / 255.0) - 0.5) for i in range(dim)]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [round(v / norm, 6) for v in raw]


class _CountingEmbedProvider:
    def __init__(self, model_id: str = "wave3-test-embed-512", dim: int = 512) -> None:
        self.model_id = model_id
        self.dim = dim
        self.doc_batch_sizes: list[int] = []
        self.query_calls: list[str] = []

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.doc_batch_sizes.append(len(texts))
        return [_deterministic_vec(f"{self.model_id}:{t}", self.dim) for t in texts]

    async def embed_query(self, query: str) -> list[float]:
        self.query_calls.append(query)
        return _deterministic_vec(f"{self.model_id}:q:{query}", self.dim)


class _CountingRerankProvider:
    def __init__(self, model_id: str = "wave3-test-rerank", scores_by_token: dict[str, float] | None = None) -> None:
        self.model_id = model_id
        self.calls: int = 0
        self.scores_by_token = scores_by_token or {}

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.calls += 1
        out: list[float] = []
        for p in documents:
            matched = 0.78
            for tok, sc in self.scores_by_token.items():
                if tok in p:
                    matched = sc
                    break
            out.append(matched)
        return out


async def _clean_ws(session, ws_id: int) -> None:
    invalidate_rag_caches(clear_l1=True)
    await session.execute(delete(SearchChunk).where(SearchChunk.workspace_id == ws_id))
    await session.execute(delete(KnowledgeParentChunk).where(KnowledgeParentChunk.workspace_id == ws_id))
    await session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.workspace_id == ws_id))
    await session.commit()


def _make_four_section_markdown(sec4_tail: str) -> str:
    sec1 = (
        "# Section 1: HNSW Graph Configuration\n\n"
        + " ".join(
            f"Paragraph 1.{i}: Set hnsw.ef_search to 120 and m to 16 for recall stability across production shards."
            for i in range(1, 14)
        )
    )
    sec2 = (
        "\n\n# Section 2: Weighted RRF Calibration\n\n"
        + " ".join(
            f"Paragraph 2.{i}: Weighted RRF with k=20 balances BM25 lexical precision and Qwen3 512d dense semantics."
            for i in range(1, 14)
        )
    )
    sec3 = (
        "\n\n# Section 3: Rerank Latency Guardrails\n\n"
        + " ".join(
            f"Paragraph 3.{i}: Contract candidate pool to top 12 children and enforce a 2.5s hot wall budget timeout."
            for i in range(1, 14)
        )
    )
    sec4 = (
        "\n\n# Section 4: Rollout Policy\n\n"
        + " ".join(
            f"Paragraph 4.{i}: {sec4_tail}"
            for i in range(1, 14)
        )
    )
    return sec1 + sec2 + sec3 + sec4


@pytest.mark.asyncio
async def test_chunk_level_incremental_vector_reuse_and_pgvector_no_double_storage(
    db_session, test_workspace, monkeypatch
) -> None:
    await _clean_ws(db_session, test_workspace.id)
    embedder = _CountingEmbedProvider(model_id="wave3-reuse-embed-512", dim=512)
    monkeypatch.setattr(indexer_store, "get_embedding_provider", lambda: embedder)

    md_v1 = _make_four_section_markdown("Initial canary rollout runs at 10 percent traffic for 24 hours.")
    doc = KnowledgeDocument(
        workspace_id=test_workspace.id,
        source_kind="uploaded_file",
        title="RAG Operations Playbook",
        file_name="rag_ops.md",
        file_suffix=".md",
        file_size_bytes=len(md_v1.encode("utf-8")),
        raw_sha256=hashlib.sha256(md_v1.encode("utf-8")).hexdigest(),
        parsed_markdown=md_v1,
        status=KnowledgeDocument.STATUS_PARSING,
    )
    db_session.add(doc)
    await db_session.flush()

    # 1) Initial index: zero reused, all chunks embedded
    await reindex_knowledge_document(db_session, doc)
    await db_session.commit()
    stats_v1 = (doc.parser_meta or {}).get("last_reindex_stats") or {}
    total_v1 = doc.child_chunk_count
    assert total_v1 >= 4
    assert stats_v1["reused_chunks"] == 0
    assert stats_v1["embedded_chunks"] == total_v1
    assert stats_v1["chunker_version"] == CHUNKER_VERSION
    assert embedder.doc_batch_sizes == [total_v1]

    # 2) Minor edit touching only Section 4 -> unchanged chunks MUST reuse existing vectors
    md_v2 = _make_four_section_markdown("Updated canary rollout runs at 25 percent traffic with auto rollback.")
    doc.parsed_markdown = md_v2
    doc.raw_sha256 = hashlib.sha256(md_v2.encode("utf-8")).hexdigest()
    await reindex_knowledge_document(db_session, doc)
    await db_session.commit()

    stats_v2 = (doc.parser_meta or {}).get("last_reindex_stats") or {}
    assert stats_v2["reused_chunks"] >= 3
    assert stats_v2["embedded_chunks"] > 0
    assert stats_v2["embedded_chunks"] < doc.child_chunk_count
    assert stats_v2["reused_chunks"] + stats_v2["embedded_chunks"] == doc.child_chunk_count
    assert embedder.doc_batch_sizes[-1] == stats_v2["embedded_chunks"]

    # 3) Switching embedding model -> zero reused, all chunks freshly embedded
    embedder_v2 = _CountingEmbedProvider(model_id="wave3-reuse-embed-512-v2", dim=512)
    monkeypatch.setattr(indexer_store, "get_embedding_provider", lambda: embedder_v2)
    await reindex_knowledge_document(db_session, doc)
    await db_session.commit()
    stats_v3 = (doc.parser_meta or {}).get("last_reindex_stats") or {}
    assert stats_v3["reused_chunks"] == 0
    assert stats_v3["embedded_chunks"] == doc.child_chunk_count

    # 4) When pgvector column is available & write succeeds -> `embedding_json` MUST be NULL (no double storage)
    #    AND subsequent reindex MUST still reuse vectors read from pgvector literal (`embedding_512::text`).
    fake_pgvec_store: dict[int, str] = {}

    async def _fake_col_type(session, table: str, col: str) -> str | None:
        return "vector" if (table == "search_chunks" and col == "embedding_512") else None

    orig_execute = db_session.execute

    class _FakeMappingsResult:
        def __init__(self, rows: list[dict]) -> None:
            self._rows = rows

        def mappings(self):
            return self

        def all(self):
            return self._rows

    async def _intercept_execute(stmt, params=None, *args, **kwargs):
        sql_txt = str(stmt)
        if "embedding_512::text AS vec_512" in sql_txt and isinstance(params, dict) and "doc_id" in params:
            base_rows = (
                await orig_execute(
                    text(
                        "SELECT id, content_sha256, embedding_model, embedding_json "
                        "FROM search_chunks WHERE document_id = :doc_id"
                    ),
                    {"doc_id": int(params["doc_id"])},
                )
            ).mappings().all()
            enriched = [
                {
                    "content_sha256": r["content_sha256"],
                    "embedding_model": r["embedding_model"],
                    "embedding_json": r["embedding_json"],
                    "vec_512": fake_pgvec_store.get(int(r["id"])),
                }
                for r in base_rows
            ]
            return _FakeMappingsResult(enriched)
        if "UPDATE search_chunks SET embedding_512" in sql_txt and isinstance(params, dict):
            fake_pgvec_store[int(params["cid"])] = str(params["v"])
            return await orig_execute(
                text("UPDATE search_chunks SET embedding_json = NULL WHERE id = :cid"),
                {"cid": int(params["cid"])},
            )
        return await orig_execute(stmt, params, *args, **kwargs)

    monkeypatch.setattr(indexer_store, "_pgvector_column_type", _fake_col_type)
    monkeypatch.setattr(db_session, "execute", _intercept_execute)

    await reindex_knowledge_document(db_session, doc)
    await db_session.commit()

    rows_after = (
        await orig_execute(select(SearchChunk).where(SearchChunk.document_id == doc.id))
    ).scalars().all()
    assert len(rows_after) == doc.child_chunk_count
    assert len(fake_pgvec_store) == len(rows_after)
    assert all(r.embedding_json is None for r in rows_after), "pgvector write succeeded, embedding_json MUST be NULL"

    # Reindex again with `embedding_json IS NULL` -> MUST reuse 100% of vectors directly from `embedding_512::text`!
    prev_batches = len(embedder_v2.doc_batch_sizes)
    await reindex_knowledge_document(db_session, doc)
    await db_session.commit()
    stats_pgvec_reuse = (doc.parser_meta or {}).get("last_reindex_stats") or {}
    assert stats_pgvec_reuse["reused_chunks"] == doc.child_chunk_count
    assert stats_pgvec_reuse["embedded_chunks"] == 0
    assert len(embedder_v2.doc_batch_sizes) == prev_batches

    await _clean_ws(db_session, test_workspace.id)


@pytest.mark.asyncio
async def test_rag_lineage_4d_snapshot_and_developer_diagnostics(
    db_session, test_workspace, enrolled_default_owner
) -> None:
    await _clean_ws(db_session, test_workspace.id)
    embedder = _CountingEmbedProvider(model_id="wave3-lineage-embed", dim=512)
    reranker = _CountingRerankProvider(model_id="wave3-lineage-rerank")

    md = (
        "# Circuit Breaker Policy\n\n"
        "Set `RERANK_HOT_TIMEOUT_SECONDS = 2.5` and trip the breaker after 3 consecutive upstream 5xx responses."
    )
    doc = KnowledgeDocument(
        workspace_id=test_workspace.id,
        source_kind="uploaded_file",
        title="Resilience Spec",
        file_name="resilience.md",
        file_suffix=".md",
        file_size_bytes=len(md.encode("utf-8")),
        raw_sha256=hashlib.sha256(md.encode("utf-8")).hexdigest(),
        parsed_markdown=md,
        status=KnowledgeDocument.STATUS_PARSING,
    )
    db_session.add(doc)
    await db_session.flush()

    with using_rag_providers(embedder=embedder, reranker=reranker):
        await reindex_knowledge_document(db_session, doc)
        await db_session.commit()

        res = await retrieve_knowledge_v2(
            db_session,
            workspace_id=test_workspace.id,
            query="RERANK_HOT_TIMEOUT_SECONDS circuit breaker threshold",
            include_debug=True,
            bypass_cache=True,
            prompt_version="study-chat-system-v4",
            chat_model="deepseek-ai/DeepSeek-V3",
        )
        assert res["results"]
        lineage = res["diagnostics"]["rag_lineage"]
        assert isinstance(lineage, dict)
        assert lineage["prompt_version"] == "study-chat-system-v4"
        assert lineage["chat_model"] == "deepseek-ai/DeepSeek-V3"
        assert lineage["index_version"] == {
            "chunker_version": CHUNKER_VERSION,
            "embedding_model": "wave3-lineage-embed",
            "embed_dim": 512,
            "rerank_model": "wave3-lineage-rerank",
        }
        assert len(lineage["doc_versions"]) >= 1
        dv = lineage["doc_versions"][0]
        assert dv["document_id"] == doc.id
        assert dv["raw_sha256"] == doc.raw_sha256
        assert dv["updated_at"] is not None

        # Trace enrichment fills chat_model & prompt_version from recorded LLM call trace
        enriched = enrich_rag_lineage_for_trace(
            {"rag_lineage": {**lineage, "chat_model": None}},
            {
                "calls": [
                    {
                        "reported_model": "Qwen/Qwen2.5-72B-Instruct",
                        "prompt_bundle_version": "interviewbuddy-agent-tools-v4",
                    }
                ]
            },
        )
        assert enriched is not None
        assert enriched["rag_lineage"]["chat_model"] == "Qwen/Qwen2.5-72B-Instruct"
        assert enriched["rag_lineage"]["prompt_version"] == "interviewbuddy-agent-tools-v4"

        # Developer sandbox-query endpoint exposes `rag_lineage` directly
        async def _override_session():
            yield db_session

        app.dependency_overrides[get_session] = _override_session
        headers = {
            "Authorization": f"Bearer {enrolled_default_owner}",
            "X-Workspace": test_workspace.slug,
        }
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                resp = await client.post(
                    "/api/v1/knowledge/sandbox-query",
                    json={"query": "RERANK_HOT_TIMEOUT_SECONDS circuit breaker", "top_k": 3},
                    headers=headers,
                )
                assert resp.status_code == 200
                body = resp.json()
                api_lineage = (body.get("diagnostics") or {}).get("rag_lineage")
                assert isinstance(api_lineage, dict)
                assert api_lineage["index_version"]["chunker_version"] == CHUNKER_VERSION
                assert api_lineage["doc_versions"][0]["document_id"] == doc.id
        finally:
            app.dependency_overrides.pop(get_session, None)

    await _clean_ws(db_session, test_workspace.id)


def test_context_packing_dedup_recency_and_token_budget() -> None:
    now = datetime.now(timezone.utc)
    older_doc = SimpleNamespace(id=1, updated_at=now - timedelta(days=3))
    newer_doc = SimpleNamespace(id=2, updated_at=now)
    distinct_doc = SimpleNamespace(id=3, updated_at=now - timedelta(days=1))

    base_text = (
        "Production PostgreSQL HNSW index configuration recommends ef_construction=128, m=16, "
        "and hnsw.ef_search=120 for balanced recall and latency across 512-dimensional MRL embeddings."
    )
    newer_near_dup = (
        "Production PostgreSQL HNSW index configuration recommends ef_construction=128, m=16, "
        "and hnsw.ef_search=120 for balanced recall and latency across 512-dimensional MRL embeddings (2026 revision)."
    )
    assert shingle_jaccard(base_text, newer_near_dup) >= 0.82

    # 1) Overlap + close CE score (0.86 vs 0.83, diff 0.03 <= 0.05) -> newer doc promoted & older duplicate dropped
    buckets = [
        {
            "document_id": 1,
            "best_score": 0.86,
            "parent_hits": {
                10: {"parent_index": 0, "score": 0.86, "body": base_text, "section_path": "HNSW", "locator": "p1"}
            },
        },
        {
            "document_id": 2,
            "best_score": 0.83,
            "parent_hits": {
                20: {"parent_index": 0, "score": 0.83, "body": newer_near_dup, "section_path": "HNSW", "locator": "p1"}
            },
        },
        {
            "document_id": 3,
            "best_score": 0.72,
            "parent_hits": {
                30: {
                    "parent_index": 0,
                    "score": 0.72,
                    "body": "Separate topic: Kubernetes PodDisruptionBudget requires minAvailable=2 during rolling upgrades.",
                    "section_path": "K8s",
                    "locator": "p2",
                }
            },
        },
    ]
    packed, stats = pack_parent_contexts(
        buckets,
        docs_by_id={1: older_doc, 2: newer_doc, 3: distinct_doc},
        max_parents_per_doc=3,
        top_k_docs=5,
        max_context_tokens=3600,
    )
    doc_ids = [b["document_id"] for b in packed]
    assert doc_ids == [2, 3], f"Expected newer doc 2 to replace duplicate older doc 1, got {doc_ids}"
    assert stats["recency_promotions"] >= 1
    assert (stats["dedup_dropped"] + stats["dedup_replaced_with_newer"]) >= 1
    assert stats["budget_truncated"] is False

    # 2) Overlap where older doc has noticeably higher CE score (> 0.05 gap) -> newer revision STILL wins on >=0.82 overlap
    buckets_overlap_gap = [
        {
            "document_id": 1,
            "best_score": 0.94,
            "parent_hits": {
                10: {"parent_index": 0, "score": 0.94, "body": base_text, "section_path": "HNSW", "locator": "p1"}
            },
        },
        {
            "document_id": 2,
            "best_score": 0.84,
            "parent_hits": {
                20: {"parent_index": 0, "score": 0.84, "body": newer_near_dup, "section_path": "HNSW", "locator": "p1"}
            },
        },
    ]
    packed_gap, stats_gap = pack_parent_contexts(
        buckets_overlap_gap,
        docs_by_id={1: older_doc, 2: newer_doc},
        max_parents_per_doc=3,
        top_k_docs=5,
        max_context_tokens=3600,
    )
    assert [b["document_id"] for b in packed_gap] == [2]
    assert stats_gap["dedup_replaced_with_newer"] == 1

    # 3) Hard context token budget cap prevents prompt overflow
    long_p1 = " ".join(f"Token budget test sentence {i} about distributed consensus Raft log replication." for i in range(60))
    long_p2 = " ".join(f"Second unique document sentence {i} explaining CUDA flash attention SRAM tiling." for i in range(60))
    buckets_big = [
        {
            "document_id": 2,
            "best_score": 0.91,
            "parent_hits": {
                20: {"parent_index": 0, "score": 0.91, "body": long_p1, "section_path": "Raft", "locator": "p1"}
            },
        },
        {
            "document_id": 3,
            "best_score": 0.85,
            "parent_hits": {
                30: {"parent_index": 0, "score": 0.85, "body": long_p2, "section_path": "CUDA", "locator": "p2"}
            },
        },
    ]
    packed_capped, cap_stats = pack_parent_contexts(
        buckets_big,
        docs_by_id={2: newer_doc, 3: distinct_doc},
        max_parents_per_doc=3,
        top_k_docs=5,
        max_context_tokens=300,
    )
    assert cap_stats["budget_truncated"] is True
    assert cap_stats["packed_tokens"] <= 300
    total_tokens = sum(count_tokens(p["body"]) for b in packed_capped for p in b["_packed_parents"])
    assert total_tokens <= 305  # allow 1 token for trailing ellipsis


@pytest.mark.asyncio
async def test_dual_tier_ttl_cache_hit_bypass_and_doc_invalidation(
    db_session, test_workspace
) -> None:
    await _clean_ws(db_session, test_workspace.id)
    embedder = _CountingEmbedProvider(model_id="wave3-cache-embed", dim=512)
    reranker = _CountingRerankProvider(model_id="wave3-cache-rerank")

    md = (
        "# Redis Eviction Policy\n\n"
        "Use `allkeys-lfu` with `lfu-decay-time=1` to protect hot cache keys during burst traffic."
    )
    doc = KnowledgeDocument(
        workspace_id=test_workspace.id,
        source_kind="uploaded_file",
        title="Redis Guide",
        file_name="redis.md",
        file_suffix=".md",
        file_size_bytes=len(md.encode("utf-8")),
        raw_sha256=hashlib.sha256(md.encode("utf-8")).hexdigest(),
        parsed_markdown=md,
        status=KnowledgeDocument.STATUS_PARSING,
    )
    db_session.add(doc)
    await db_session.flush()

    q = "Redis allkeys-lfu eviction policy lfu-decay-time"
    with using_rag_providers(embedder=embedder, reranker=reranker):
        await reindex_knowledge_document(db_session, doc)
        await db_session.commit()

        # Call 1: cold miss -> populates L1 & L2
        r1 = await retrieve_knowledge_v2(
            db_session, workspace_id=test_workspace.id, query=q, include_debug=True, bypass_cache=False
        )
        assert r1["diagnostics"]["cache"]["l2_hit"] is False
        assert r1["diagnostics"]["cache"]["l1_embed_hit"] is False
        assert len(embedder.query_calls) == 1
        assert reranker.calls == 1

        # Call 2: exact repeat -> L2 hit (zero extra embed or rerank calls)
        r2 = await retrieve_knowledge_v2(
            db_session, workspace_id=test_workspace.id, query="  " + q + "  ", include_debug=True, bypass_cache=False
        )
        assert r2["diagnostics"]["cache"]["l2_hit"] is True
        assert len(embedder.query_calls) == 1
        assert reranker.calls == 1

        # Call 3: different top_k_docs (L2 miss) with same query -> L1 query-embedding cache hit!
        r3 = await retrieve_knowledge_v2(
            db_session,
            workspace_id=test_workspace.id,
            query=q,
            top_k_docs=3,
            include_debug=True,
            bypass_cache=False,
        )
        assert r3["diagnostics"]["cache"]["l2_hit"] is False
        assert r3["diagnostics"]["cache"]["l1_embed_hit"] is True
        assert len(embedder.query_calls) == 1
        assert reranker.calls == 2

        # Call 4: `bypass_cache=True` -> skips both L1 and L2 (mandatory for benchmarks)
        r4 = await retrieve_knowledge_v2(
            db_session, workspace_id=test_workspace.id, query=q, include_debug=True, bypass_cache=True
        )
        assert r4["diagnostics"]["cache"]["bypassed"] is True
        assert len(embedder.query_calls) == 2
        assert reranker.calls == 3

        # Call 5: direct DB doc mutation WITHOUT manual cache clear -> corpus_fingerprint changes -> auto L2 miss!
        doc.raw_sha256 = hashlib.sha256((md + "\nUpdated line").encode("utf-8")).hexdigest()
        await db_session.commit()
        r5 = await retrieve_knowledge_v2(
            db_session, workspace_id=test_workspace.id, query=q, include_debug=True, bypass_cache=False
        )
        assert r5["diagnostics"]["cache"]["l2_hit"] is False
        assert r5["diagnostics"]["cache"]["corpus_fingerprint"] != r1["diagnostics"]["cache"]["corpus_fingerprint"]

        # Call 6: provider reset clears BOTH L1 and L2 caches cleanly
        stats_before_reset = get_rag_cache_stats()
        assert stats_before_reset["l1_query_embed"]["size"] >= 1
        assert stats_before_reset["l2_retrieval"]["size"] >= 1
        reset_default_rag_providers()
        stats_after_reset = get_rag_cache_stats()
        assert stats_after_reset["l1_query_embed"]["size"] == 0
        assert stats_after_reset["l2_retrieval"]["size"] == 0

    await delete_knowledge_document_index(db_session, doc)
    await db_session.commit()


def test_agent_tool_guidance_for_complex_query_decomposition() -> None:
    assert "2–3" in SEARCH_KNOWLEDGE_SPEC.description or "2-3" in SEARCH_KNOWLEDGE_SPEC.description
    assert "parallel" in SEARCH_KNOWLEDGE_SPEC.description.lower()

    mcp_desc = _FALLBACK_DESCRIPTIONS["search_bank"]
    assert "2–3" in mcp_desc or "2-3" in mcp_desc
    assert "parallel" in mcp_desc.lower()

    zh_prompt = agent_tools_prompt("zh-CN")
    en_prompt = agent_tools_prompt("en")
    assert "2–3" in zh_prompt and "并行" in zh_prompt
    assert "2-3" in en_prompt and "parallel" in en_prompt.lower()

    # Ensure mcp_evidence_server registers search_bank with decomposition guidance too
    src_text = open(mcp_evidence_server.__file__, encoding="utf-8").read()
    assert "decompose into 2-3 concise queries and call search_bank in parallel" in src_text

    # Ensure `query_rewriter.py` stays clean (no LLM sub-question decomposition added inside low-level retriever)
    rewriter_src = open(query_rewriter.__file__, encoding="utf-8").read()
    assert "sub_queries" not in rewriter_src and "decompose_query" not in rewriter_src
