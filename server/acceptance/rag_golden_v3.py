"""End-to-End Vertical Golden RAG v3 Benchmark & SiliconFlow Multi-Tier Matrix Evaluator.

Runs the full InterviewBuddy production stack against an isolated PostgreSQL database:
- Real multi-format parsing (10 formats: PDF, PPTX w/ speaker notes, DOCX w/ tables, XLSX, CSV, HTML, IPYNB, PY, SQL, MD)
- Real token-budgeted Small-to-Big chunking (`tiktoken cl100k_base`, 900/220/40 tokens)
- Real PG Okapi BM25 + embedding_model-isolated dense recall (parallel Stage 1)
- DEV-only unbiased grid search for weighted RRF (static vs dynamic), `RERANK_POOL_LIMIT`, CE thresholds, and no-key BM25 coverage gate
- Single-pass SHA-256-locked 100-query BLIND_TEST across:
    1) Local No-Key Baseline (Okapi BM25 + calibrated IDF term-coverage gate)
    2) SiliconFlow Main Tier: `Qwen/Qwen3-Embedding-0.6B` (512d MRL vs 1024d) + `BAAI/bge-reranker-v2-m3`
    3) SiliconFlow High Tier: `BAAI/bge-m3` (1024d) + `BAAI/bge-reranker-v2-m3`, and `Qwen/Qwen3-Embedding-4B` (512d) + `Qwen/Qwen3-Reranker-4B`
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time
from typing import Any
from uuid import uuid4

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from acceptance.library_quality import _drop_isolated_db, _prepare_isolated_db
from acceptance.rag_golden_corpus_v3 import build_golden_v3_corpus_and_splits
from acceptance.rag_public_benchmarks import SILICONFLOW_BASE_URL, embed_texts_cached, load_siliconflow_key
from app.ai import rag as rag_mod
from app.ai.rag import retrieve_knowledge_v2
from app.ai.rag.knowledge_indexer import build_small_to_big_chunks, ingest_knowledge_document_bytes, reindex_knowledge_document
from app.ai.rag.providers import reset_default_rag_providers, using_rag_providers
from app.ai.rag.providers.remote_http import HttpRerankProvider, OpenAICompatibleEmbeddingProvider
from app.models import KnowledgeDocument, KnowledgeParentChunk, SearchChunk, Workspace
from app.platform.documents.markdown import parse_knowledge_bytes_in_process
from app.platform.documents.policy import KNOWLEDGE_POLICY

DEFAULT_CACHE_DIR = REPO_ROOT / ".agent-runs" / "rag-golden-v3-cache"


class _CachingQueryEmbedder:
    """Caches identical `embed_query` texts during DEV grid sweeps (bypassed during latency-measured full stage)."""

    def __init__(self, inner: OpenAICompatibleEmbeddingProvider):
        self._inner = inner
        self.model_id = inner.model_id
        self.dim = inner.dim
        self._cache: dict[str, list[float]] = {}

    async def embed_documents(self, texts):
        return await self._inner.embed_documents(texts)

    async def embed_query(self, text: str) -> list[float]:
        if text not in self._cache:
            self._cache[text] = await self._inner.embed_query(text)
        return self._cache[text]


class _UnavailableProvider:
    model_id = "unavailable-probe"
    dim = 512

    async def embed_documents(self, texts):
        raise RuntimeError("embedder unavailable")

    async def embed_query(self, text):
        raise RuntimeError("embedder unavailable")

    async def rerank(self, query, docs):
        raise RuntimeError("reranker unavailable")


MODEL_MATRIX: list[dict[str, Any]] = [
    {
        "tier_id": "sf_qwen3_06b_512d__bge_v2_m3",
        "label": "SiliconFlow Main (Qwen3-Embedding-0.6B 512d MRL + bge-reranker-v2-m3)",
        "embed_model": "Qwen/Qwen3-Embedding-0.6B",
        "embed_dim": 512,
        "rerank_model": "BAAI/bge-reranker-v2-m3",
    },
    {
        "tier_id": "sf_qwen3_06b_1024d__bge_v2_m3",
        "label": "SiliconFlow Main 1024d (Qwen3-Embedding-0.6B 1024d + bge-reranker-v2-m3)",
        "embed_model": "Qwen/Qwen3-Embedding-0.6B",
        "embed_dim": 1024,
        "rerank_model": "BAAI/bge-reranker-v2-m3",
    },
    {
        "tier_id": "sf_bge_m3_1024d__bge_v2_m3",
        "label": "SiliconFlow BGE-M3 (BAAI/bge-m3 1024d + bge-reranker-v2-m3)",
        "embed_model": "BAAI/bge-m3",
        "embed_dim": 1024,
        "rerank_model": "BAAI/bge-reranker-v2-m3",
    },
    {
        "tier_id": "sf_qwen3_4b_512d__qwen3_rr_4b",
        "label": "SiliconFlow High Tier (Qwen3-Embedding-4B 512d MRL + Qwen3-Reranker-4B)",
        "embed_model": "Qwen/Qwen3-Embedding-4B",
        "embed_dim": 512,
        "rerank_model": "Qwen/Qwen3-Reranker-4B",
    },
]


def _score_case(
    case: dict[str, Any],
    results: list[dict[str, Any]],
    key_by_doc_id: dict[int, str],
    foreign_doc_ids: set[int],
    latency_ms: float,
) -> dict[str, Any]:
    gold = set(case["gold_keys"])
    returned_keys: list[str] = []
    leaks = 0
    for r in results:
        did = r.get("document_id")
        if did in foreign_doc_ids:
            leaks += 1
        k = key_by_doc_id.get(int(did)) if did is not None else None
        if k and k not in returned_keys:
            returned_keys.append(k)

    if not gold:
        return {
            "id": case["id"],
            "stratum": case["stratum"],
            "is_positive": False,
            "empty_ok": len(results) == 0,
            "leaks": leaks,
            "latency_ms": latency_ms,
        }

    hit5 = 1.0 if any(k in gold for k in returned_keys[:5]) else 0.0
    hit12 = 1.0 if any(k in gold for k in returned_keys[:12]) else 0.0
    rr = 0.0
    dcg5 = 0.0
    for rank_i, k in enumerate(returned_keys[:12], start=1):
        if k in gold:
            if rr == 0.0:
                rr = 1.0 / rank_i
            if rank_i <= 5:
                dcg5 += 1.0 / math.log2(rank_i + 1)
    idcg = 1.0 / math.log2(2)
    return {
        "id": case["id"],
        "stratum": case["stratum"],
        "is_positive": True,
        "false_refusal": len(results) == 0,
        "hit_at_5": hit5,
        "hit_at_12": hit12,
        "rr": rr,
        "ndcg_at_5": min(1.0, dcg5 / idcg),
        "leaks": leaks,
        "latency_ms": latency_ms,
    }


def _aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    pos = [r for r in rows if r["is_positive"]]
    ood = [r for r in rows if not r["is_positive"]]
    lats = sorted(r["latency_ms"] for r in rows)
    p50 = lats[len(lats) // 2] if lats else 0.0
    p95 = lats[min(len(lats) - 1, int(len(lats) * 0.95))] if lats else 0.0
    by_stratum: dict[str, dict[str, Any]] = {}
    for st in sorted({r["stratum"] for r in rows}):
        sub = [r for r in rows if r["stratum"] == st]
        if sub[0]["is_positive"]:
            by_stratum[st] = {
                "count": len(sub),
                "recall_at_5": round(sum(r["hit_at_5"] for r in sub) / len(sub), 4),
                "recall_at_12": round(sum(r["hit_at_12"] for r in sub) / len(sub), 4),
                "mrr": round(sum(r["rr"] for r in sub) / len(sub), 4),
                "false_refusal_rate": round(sum(1 for r in sub if r["false_refusal"]) / len(sub), 4),
            }
        else:
            ref = sum(1 for r in sub if r["empty_ok"])
            by_stratum[st] = {
                "count": len(sub),
                "ood_refusal_rate": round(ref / len(sub), 4),
                "ood_refusal_raw": f"{ref}/{len(sub)}",
            }

    pos_n = max(1, len(pos))
    ood_n = max(1, len(ood))
    ref_cnt = sum(1 for r in ood if r["empty_ok"])
    fr_cnt = sum(1 for r in pos if r["false_refusal"])
    return {
        "overall": {
            "queries": len(rows),
            "recall_at_5": round(sum(r["hit_at_5"] for r in pos) / pos_n, 4) if pos else None,
            "recall_at_5_raw": f"{int(sum(r['hit_at_5'] for r in pos))}/{len(pos)}",
            "recall_at_12": round(sum(r["hit_at_12"] for r in pos) / pos_n, 4) if pos else None,
            "mrr": round(sum(r["rr"] for r in pos) / pos_n, 4) if pos else None,
            "ndcg_at_5": round(sum(r["ndcg_at_5"] for r in pos) / pos_n, 4) if pos else None,
            "ood_refusal_rate": round(ref_cnt / ood_n, 4) if ood else None,
            "ood_refusal_raw": f"{ref_cnt}/{len(ood)}",
            "positive_false_refusal_rate": round(fr_cnt / pos_n, 4) if pos else None,
            "positive_false_refusal_raw": f"{fr_cnt}/{len(pos)}",
            "foreign_leaks": sum(r["leaks"] for r in rows),
            "latency_ms_p50": round(p50, 1),
            "latency_ms_p95": round(p95, 1),
        },
        "by_stratum": by_stratum,
    }


async def _run_split(
    session,
    *,
    workspace_id: int,
    queries: list[dict[str, Any]],
    key_by_doc_id: dict[int, str],
    foreign_doc_ids: set[int],
    mode: str,
    bm25_weight: float | None = None,
    dense_weight: float | None = None,
    rrf_k: int | None = None,
    dynamic_rrf: bool | None = None,
    rerank_pool_limit: int | None = None,
    use_prior_turns: bool = True,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for qcase in queries:
        t0 = time.perf_counter()
        out = await retrieve_knowledge_v2(
            session,
            workspace_id=workspace_id,
            query=qcase["query"],
            prior_turns=qcase.get("prior_turns") if use_prior_turns else None,
            include_public=False,
            include_debug=True,
            mode=mode,  # type: ignore[arg-type]
            top_k_docs=12,
            allow_llm_rewrite=False,
            bypass_cache=True,
            bm25_weight=bm25_weight,
            dense_weight=dense_weight,
            rrf_k=rrf_k,
            dynamic_rrf=dynamic_rrf,
            rerank_pool_limit=rerank_pool_limit,
        )
        dt = (time.perf_counter() - t0) * 1000.0
        rows.append(_score_case(qcase, out["results"], key_by_doc_id, foreign_doc_ids, dt))
    return _aggregate(rows)


async def _reembed_workspace_docs(
    session,
    *,
    docs_and_chunks: list[tuple[int, Any, Any]],
    embedder: OpenAICompatibleEmbeddingProvider,
    cache_dir: Path,
) -> float:
    """Batch embed all child chunks with disk cache and reindex into PG for the target model."""
    t0 = time.perf_counter()
    all_texts: list[str] = []
    spans: list[tuple[int, int, int]] = []
    for doc_id, _parents, children in docs_and_chunks:
        start = len(all_texts)
        all_texts.extend(c.chunk_text for c in children)
        spans.append((doc_id, start, len(all_texts)))

    corpus_sig = hashlib.sha256("\n".join(all_texts).encode("utf-8")).hexdigest()[:16]
    safe_model = embedder.model_id.replace("/", "__")
    vec_file = cache_dir / f"chunks_{corpus_sig}_{safe_model}_{embedder.dim}d.npy"
    arr = await embed_texts_cached(all_texts, cache_file=vec_file, embedder=embedder, concurrency=4, is_query=False)

    defer_bucket: dict[str, tuple[list[tuple[int, dict[str, int]]], list[tuple[int, dict[str, int]]]]] = {}
    for (doc_id, parents, children), (_, st, ed) in zip(docs_and_chunks, spans):
        doc = await session.get(KnowledgeDocument, doc_id)
        assert doc is not None
        vecs = [arr[i].tolist() for i in range(st, ed)]
        await reindex_knowledge_document(
            session,
            doc,
            precomputed_chunks=(parents, children),
            precomputed_vectors=vecs,
            precomputed_model_id=embedder.model_id,
            defer_bm25_bucket=defer_bucket,
        )
    # BM25 stats unchanged when re-embedding identical chunks, so flush cleanly without drift
    await session.commit()
    return round(time.perf_counter() - t0, 2)


async def run_golden_v3_matrix(
    session,
    *,
    allow_remote: bool,
    tiers_filter: list[str] | None,
    cache_dir: Path,
) -> dict[str, Any]:
    docs, dev_queries, blind_queries, hygiene = build_golden_v3_corpus_and_splits()
    blind_sha256 = hashlib.sha256(
        json.dumps(blind_queries, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()

    ws = Workspace(slug=f"golden-v3-{uuid4().hex[:8]}", name="Vertical Golden v3")
    foreign_ws = Workspace(slug=f"golden-v3-foreign-{uuid4().hex[:8]}", name="Foreign Tenant")
    session.add_all([ws, foreign_ws])
    await session.flush()

    key_by_doc_id: dict[int, str] = {}
    format_counts: dict[str, int] = {}
    docs_and_chunks: list[tuple[int, Any, Any]] = []

    t_parse = time.perf_counter()
    # Initial lexical ingest once (exercises real multi-format parsers + token-budgeted chunker)
    with using_rag_providers(embedder=_UnavailableProvider(), reranker=_UnavailableProvider()):
        subprocess_budget = 16
        for spec in docs:
            ext = Path(spec["file_name"]).suffix.lower()
            format_counts[ext] = format_counts.get(ext, 0) + 1
            if ext != ".md" and subprocess_budget > 0:
                subprocess_budget -= 1
                doc = await ingest_knowledge_document_bytes(
                    session,
                    workspace_id=ws.id,
                    file_name=spec["file_name"],
                    raw_bytes=spec["raw_bytes"],
                )
            else:
                parsed = parse_knowledge_bytes_in_process(ext, spec["raw_bytes"], KNOWLEDGE_POLICY)
                p_meta = dict(parsed.meta or {})
                doc = KnowledgeDocument(
                    workspace_id=ws.id,
                    source_kind="uploaded_file",
                    title=Path(spec["file_name"]).stem,
                    file_name=spec["file_name"],
                    file_suffix=ext,
                    file_size_bytes=len(spec["raw_bytes"]),
                    raw_sha256=hashlib.sha256(spec["raw_bytes"]).hexdigest(),
                    parsed_markdown=parsed.text,
                    parser_meta=p_meta,
                    page_count=max(1, int(p_meta.get("page_count") or 1)),
                )
                session.add(doc)
                await session.flush()
                await reindex_knowledge_document(session, doc)
            assert doc.status == KnowledgeDocument.STATUS_READY, f"Failed ingest {spec['file_name']}: {doc.error_message}"
            key_by_doc_id[int(doc.id)] = spec["key"]
            parents, children = build_small_to_big_chunks(doc_title=doc.title, markdown_text=doc.parsed_markdown)
            docs_and_chunks.append((int(doc.id), parents, children))

        # Foreign tenant trap documents containing identical hot keywords
        foreign_doc_ids: set[int] = set()
        for f_i in range(3):
            f_md = (
                f"# 外租户机密 #{f_i}\n\n"
                "SET LOCAL hnsw.iterative_scan = 'relaxed_order' Raft PreVote Kafka CooperativeStickyAssignor FOREIGN_TRAP"
            )
            f_doc = KnowledgeDocument(
                workspace_id=foreign_ws.id,
                source_kind="uploaded_file",
                title=f"Foreign Trap {f_i}",
                file_name=f"foreign_{f_i}.md",
                file_suffix=".md",
                file_size_bytes=len(f_md.encode("utf-8")),
                raw_sha256=hashlib.sha256(f_md.encode("utf-8")).hexdigest(),
                parsed_markdown=f_md,
                parser_meta={"parser": "markdown-native"},
                page_count=1,
            )
            session.add(f_doc)
            await session.flush()
            await reindex_knowledge_document(session, f_doc)
            foreign_doc_ids.add(int(f_doc.id))
    await session.commit()
    parse_seconds = round(time.perf_counter() - t_parse, 2)

    total_parents = int((await session.scalar(select(func.count(KnowledgeParentChunk.id)).where(KnowledgeParentChunk.workspace_id == ws.id))) or 0)
    total_children = int((await session.scalar(select(func.count(SearchChunk.id)).where(SearchChunk.workspace_id == ws.id))) or 0)

    # --- Track 0: Local No-Key Baseline (BM25 + DEV-calibrated IDF coverage dual gate) ---
    dev_bm25_grid: list[dict[str, Any]] = []
    best_bm25_cfg = (2.8, 0.42)
    best_bm25_obj = -1.0
    with using_rag_providers(embedder=_UnavailableProvider(), reranker=_UnavailableProvider()):
        for score_floor in (2.2, 2.6, 2.8, 3.2):
            for min_cov in (0.0, 0.16, 0.22, 0.28, 0.36):
                rag_mod.DEGRADED_BM25_ANSWERABLE_SCORE = score_floor
                rag_mod.DEGRADED_BM25_MIN_TERM_COVERAGE = min_cov
                res = await _run_split(
                    session,
                    workspace_id=ws.id,
                    queries=dev_queries,
                    key_by_doc_id=key_by_doc_id,
                    foreign_doc_ids=foreign_doc_ids,
                    mode="hybrid_rrf_rerank",
                )
                ov = res["overall"]
                obj = (
                    0.50 * float(ov["recall_at_5"] or 0.0)
                    + 0.20 * float(ov["mrr"] or 0.0)
                    + 0.30 * float(ov["ood_refusal_rate"] or 0.0)
                    - 0.60 * float(ov["positive_false_refusal_rate"] or 0.0)
                )
                dev_bm25_grid.append(
                    {"score_floor": score_floor, "min_cov": min_cov, "objective": round(obj, 4), **ov}
                )
                if obj > best_bm25_obj + 1e-6:
                    best_bm25_obj = obj
                    best_bm25_cfg = (score_floor, min_cov)

        # Evaluate raw BM25 (old gate min_cov=0) vs new calibrated BM25 dual gate on BLIND_TEST
        rag_mod.DEGRADED_BM25_ANSWERABLE_SCORE = 2.8
        rag_mod.DEGRADED_BM25_MIN_TERM_COVERAGE = 0.0
        blind_bm25_old_gate = await _run_split(
            session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids, mode="hybrid_rrf_rerank"
        )

        rag_mod.DEGRADED_BM25_ANSWERABLE_SCORE, rag_mod.DEGRADED_BM25_MIN_TERM_COVERAGE = best_bm25_cfg
        blind_bm25_new_gate = await _run_split(
            session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids, mode="hybrid_rrf_rerank"
        )
        blind_bm25_raw = await _run_split(
            session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids, mode="bm25_only"
        )

    report: dict[str, Any] = {
        "benchmark": "interviewbuddy-rag-vertical-golden-v3",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "corpus": {
            **hygiene,
            "total_parent_chunks": total_parents,
            "total_child_chunks": total_children,
            "formats_distribution": format_counts,
            "parse_and_lexical_ingest_seconds": parse_seconds,
            "blind_test_sha256": blind_sha256,
            "dev_queries": len(dev_queries),
            "blind_queries": len(blind_queries),
        },
        "local_no_key_baseline": {
            "calibrated_bm25_gate_from_dev": {
                "DEGRADED_BM25_ANSWERABLE_SCORE": best_bm25_cfg[0],
                "DEGRADED_BM25_MIN_TERM_COVERAGE": best_bm25_cfg[1],
            },
            "dev_bm25_grid_top5": sorted(dev_bm25_grid, key=lambda x: x["objective"], reverse=True)[:5],
            "blind_bm25_raw_no_gate": blind_bm25_raw,
            "blind_bm25_old_gate_cov0": blind_bm25_old_gate,
            "blind_bm25_new_coverage_gate": blind_bm25_new_gate,
        },
        "siliconflow_tiers": {},
    }

    if not allow_remote:
        return report

    api_key = load_siliconflow_key()
    if not api_key:
        raise SystemExit("SILICONFLOW_API_KEY is required when --allow-remote is set")

    selected_tiers = [
        t for t in MODEL_MATRIX if not tiers_filter or t["tier_id"] in tiers_filter
    ]

    for tier in selected_tiers:
        embedder = OpenAICompatibleEmbeddingProvider(
            base_url=SILICONFLOW_BASE_URL,
            api_key=api_key,
            model_id=tier["embed_model"],
            dim=tier["embed_dim"],
            batch_size=32,
            timeout=30.0,
            query_timeout=8.0,
        )
        reranker = HttpRerankProvider(
            base_url=SILICONFLOW_BASE_URL,
            api_key=api_key,
            model_id=tier["rerank_model"],
            batch_size=64,
            timeout=6.0,
            wall_budget=10.0,
            max_retries=2,
        )
        # Reindex PG vectors for this tier (cached on disk across runs)
        print(f"[golden-v3] starting tier={tier['tier_id']} ...", flush=True)
        reembed_s = await _reembed_workspace_docs(
            session, docs_and_chunks=docs_and_chunks, embedder=embedder, cache_dir=cache_dir
        )
        print(f"[golden-v3] tier={tier['tier_id']} reembedded in {reembed_s}s", flush=True)

        # Verify embedding_model vector-space isolation: querying with wrong model_id returns 0 dense hits
        wrong_embedder = OpenAICompatibleEmbeddingProvider(
            base_url=SILICONFLOW_BASE_URL,
            api_key=api_key,
            model_id="wrong-space-probe-model",
            dim=tier["embed_dim"],
        )
        # Monkey-free check using a deterministic unit vector directly via retrieve_knowledge_v2
        class _WrongModelProbe:
            model_id = "wrong-space-probe-model"
            dim = tier["embed_dim"]

            async def embed_query(self, _text: str):
                return [1.0] + [0.0] * (tier["embed_dim"] - 1)

        with using_rag_providers(embedder=_WrongModelProbe(), reranker=_UnavailableProvider()):
            iso_out = await retrieve_knowledge_v2(
                session,
                workspace_id=ws.id,
                query="pgvector HNSW",
                mode="dense_only",
                include_debug=True,
                allow_llm_rewrite=False,
                bypass_cache=True,
            )
            vector_space_isolation_zero_cross_hits = (
                int((iso_out.get("diagnostics") or {}).get("stage_counts", {}).get("dense_candidates", -1)) == 0
            )

        cached_embedder = _CachingQueryEmbedder(embedder)
        with using_rag_providers(embedder=cached_embedder, reranker=reranker):
            # --- DEV Phase A: Weighted RRF grid search (static vs dynamic) on DEV split ONLY ---
            rrf_grid_results: list[dict[str, Any]] = []
            best_rrf_cfg = (0.50, 0.50, 20, False)
            best_rrf_obj = -1.0
            for wb, wd, k_val, dyn in [
                (0.50, 0.50, 20, False),
                (0.60, 0.40, 20, False),
                (0.65, 0.35, 20, False),
                (0.70, 0.30, 20, False),
                (0.40, 0.60, 20, False),
                (0.35, 0.65, 20, False),
                (0.50, 0.50, 40, False),
                (0.55, 0.45, 20, True),
                (0.60, 0.40, 20, True),
                (0.45, 0.55, 20, True),
            ]:
                dev_rrf = await _run_split(
                    session,
                    workspace_id=ws.id,
                    queries=dev_queries,
                    key_by_doc_id=key_by_doc_id,
                    foreign_doc_ids=foreign_doc_ids,
                    mode="hybrid_rrf",
                    bm25_weight=wb,
                    dense_weight=wd,
                    rrf_k=k_val,
                    dynamic_rrf=dyn,
                )
                ov = dev_rrf["overall"]
                obj = 0.50 * float(ov["recall_at_5"] or 0.0) + 0.35 * float(ov["mrr"] or 0.0) + 0.15 * float(ov["recall_at_12"] or 0.0)
                rrf_grid_results.append(
                    {"bm25_w": wb, "dense_w": wd, "k": k_val, "dynamic": dyn, "objective": round(obj, 4), **ov}
                )
                if obj > best_rrf_obj + 1e-6:
                    best_rrf_obj = obj
                    best_rrf_cfg = (wb, wd, k_val, dyn)

            best_wb, best_wd, best_k, best_dyn = best_rrf_cfg

            # --- DEV Phase B: Rerank pool sweep (10 vs 12 vs 16 vs 22) + CE threshold calibration on DEV ---
            pool_sweep: list[dict[str, Any]] = []
            rag_mod.MIN_CE_ANSWERABLE_SCORE = 0.001
            rag_mod.MIN_CE_KEEP_SCORE = 0.0005
            dev_raw_by_pool: dict[int, list[tuple[dict[str, Any], list[dict[str, Any]], float]]] = {}
            for pool_lim in (10, 12, 16, 22):
                raw_runs = []
                for qcase in dev_queries:
                    t0 = time.perf_counter()
                    out = await retrieve_knowledge_v2(
                        session,
                        workspace_id=ws.id,
                        query=qcase["query"],
                        prior_turns=qcase.get("prior_turns"),
                        include_public=False,
                        include_debug=True,
                        mode="hybrid_rrf_rerank",
                        top_k_docs=12,
                        allow_llm_rewrite=False,
                        bypass_cache=True,
                        bm25_weight=best_wb,
                        dense_weight=best_wd,
                        rrf_k=best_k,
                        dynamic_rrf=best_dyn,
                        rerank_pool_limit=pool_lim,
                    )
                    dt = (time.perf_counter() - t0) * 1000.0
                    raw_runs.append((qcase, out["results"], dt))
                dev_raw_by_pool[pool_lim] = raw_runs
                # Score raw ranking at permissive floor to inspect Recall@5 & latency vs pool size
                scored = [_score_case(q, h, key_by_doc_id, foreign_doc_ids, d) for q, h, d in raw_runs]
                pool_sweep.append({"rerank_pool_limit": pool_lim, **_aggregate(scored)["overall"]})

            # Pick pool=12 by default unless pool=16 gives >= +2% Recall@5 on DEV
            p12 = next(x for x in pool_sweep if x["rerank_pool_limit"] == 12)
            p16 = next(x for x in pool_sweep if x["rerank_pool_limit"] == 16)
            best_pool = 16 if (float(p16["recall_at_5"] or 0.0) - float(p12["recall_at_5"] or 0.0)) >= 0.02 else 12

            # Calibrate CE thresholds `(tau_ans, tau_keep)` on `dev_raw_by_pool[best_pool]`
            ce_grid: list[dict[str, Any]] = []
            best_ce_pair = (0.15, 0.015)
            best_ce_obj = -1.0
            for tau_ans, tau_keep in [
                (0.05, 0.005),
                (0.10, 0.010),
                (0.15, 0.015),
                (0.22, 0.020),
                (0.30, 0.030),
                (0.40, 0.040),
                (0.50, 0.050),
            ]:
                rows_ce = []
                for qcase, raw_hits, dt in dev_raw_by_pool[best_pool]:
                    best_ce = max(
                        (float((h.get("_debug") or {}).get("ce_eff_prob") or 0.0) for h in raw_hits),
                        default=0.0,
                    )
                    kept = (
                        [h for h in raw_hits if float((h.get("_debug") or {}).get("ce_eff_prob") or 0.0) >= tau_keep]
                        if best_ce >= tau_ans
                        else []
                    )
                    rows_ce.append(_score_case(qcase, kept, key_by_doc_id, foreign_doc_ids, dt))
                ov = _aggregate(rows_ce)["overall"]
                obj = (
                    0.40 * float(ov["recall_at_5"] or 0.0)
                    + 0.25 * float(ov["mrr"] or 0.0)
                    + 0.35 * float(ov["ood_refusal_rate"] or 0.0)
                    - 0.35 * float(ov["positive_false_refusal_rate"] or 0.0)
                )
                ce_grid.append({"tau_ans": tau_ans, "tau_keep": tau_keep, "objective": round(obj, 4), **ov})
                if obj > best_ce_obj + 1e-6:
                    best_ce_obj = obj
                    best_ce_pair = (tau_ans, tau_keep)

            # Freeze DEV-calibrated CE thresholds BEFORE single-pass BLIND_TEST!
            rag_mod.MIN_CE_ANSWERABLE_SCORE, rag_mod.MIN_CE_KEEP_SCORE = best_ce_pair

            # --- Single-Pass 100-Query BLIND_TEST Full Ablation Table ---
            blind_stages: dict[str, Any] = {}
            blind_stages["1_bm25_only"] = await _run_split(
                session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids, mode="bm25_only"
            )
            blind_stages["2_dense_only"] = await _run_split(
                session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids, mode="dense_only"
            )
            blind_stages["3_equal_rrf_50_50"] = await _run_split(
                session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids,
                mode="hybrid_rrf", bm25_weight=0.50, dense_weight=0.50, rrf_k=20, dynamic_rrf=False,
            )
            blind_stages["4_weighted_rrf_static"] = await _run_split(
                session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids,
                mode="hybrid_rrf", bm25_weight=best_wb, dense_weight=best_wd, rrf_k=best_k, dynamic_rrf=False,
            )
            blind_stages["5_weighted_rrf_dynamic"] = await _run_split(
                session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids,
                mode="hybrid_rrf", bm25_weight=best_wb, dense_weight=best_wd, rrf_k=best_k, dynamic_rrf=True,
            )
            blind_stages["6_full_v3_no_rewrite"] = await _run_split(
                session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids,
                mode="hybrid_rrf_rerank", bm25_weight=best_wb, dense_weight=best_wd, rrf_k=best_k, dynamic_rrf=best_dyn,
                rerank_pool_limit=best_pool, use_prior_turns=False,
            )

        # Stage 7: Uncached live end-to-end latency & quality measurement (real remote Embedding || PG BM25 + real Rerank)
        with using_rag_providers(embedder=embedder, reranker=reranker):
            blind_stages["7_full_v3_weighted_rerank"] = await _run_split(
                session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids,
                mode="hybrid_rrf_rerank", bm25_weight=best_wb, dense_weight=best_wd, rrf_k=best_k, dynamic_rrf=best_dyn,
                rerank_pool_limit=best_pool, use_prior_turns=True,
            )

        # Stage 8: Simulated Rerank timeout/unavailable graceful degradation with uncached live Dense
        with using_rag_providers(embedder=embedder, reranker=_UnavailableProvider()):
            blind_stages["8_degraded_rerank_unavailable"] = await _run_split(
                session, workspace_id=ws.id, queries=blind_queries, key_by_doc_id=key_by_doc_id, foreign_doc_ids=foreign_doc_ids,
                mode="hybrid_rrf_rerank", bm25_weight=best_wb, dense_weight=best_wd, rrf_k=best_k, dynamic_rrf=best_dyn,
                rerank_pool_limit=best_pool, use_prior_turns=True,
            )
        f7 = blind_stages["7_full_v3_weighted_rerank"]["overall"]
        print(
            f"[golden-v3] DONE tier={tier['tier_id']} R@5={f7['recall_at_5']} MRR={f7['mrr']} "
            f"OOD={f7['ood_refusal_raw']} FR={f7['positive_false_refusal_raw']} P50={f7['latency_ms_p50']}ms",
            flush=True,
        )

        report["siliconflow_tiers"][tier["tier_id"]] = {
            "label": tier["label"],
            "embed_model": tier["embed_model"],
            "embed_dim": tier["embed_dim"],
            "rerank_model": tier["rerank_model"],
            "reembed_seconds": reembed_s,
            "vector_space_isolation_verified": vector_space_isolation_zero_cross_hits,
            "dev_selected_params": {
                "bm25_weight": best_wb,
                "dense_weight": best_wd,
                "rrf_k": best_k,
                "dynamic_rrf": best_dyn,
                "rerank_pool_limit": best_pool,
                "MIN_CE_ANSWERABLE_SCORE": best_ce_pair[0],
                "MIN_CE_KEEP_SCORE": best_ce_pair[1],
            },
            "dev_rrf_grid": rrf_grid_results,
            "dev_pool_sweep": pool_sweep,
            "dev_ce_grid": ce_grid,
            "blind_ablation": blind_stages,
        }

    return report


async def _main_async(args: argparse.Namespace) -> int:
    if not args.database_url:
        raise SystemExit("--database-url or DATABASE_URL pointing to PostgreSQL is required")
    reset_default_rag_providers()
    test_url, admin_dsn, db_name = await _prepare_isolated_db(args.database_url, SERVER_DIR)
    engine = create_async_engine(test_url, poolclass=NullPool)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        async with factory() as session:
            report = await run_golden_v3_matrix(
                session,
                allow_remote=args.allow_remote,
                tiers_filter=args.tiers,
                cache_dir=args.cache_dir,
            )
    finally:
        await engine.dispose()
        await _drop_isolated_db(admin_dsn, db_name)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Compact console summary
    summary: dict[str, Any] = {
        "benchmark": report["benchmark"],
        "corpus": report["corpus"],
        "local_no_key_bm25_new_gate": report["local_no_key_baseline"]["blind_bm25_new_coverage_gate"]["overall"],
        "local_no_key_bm25_old_gate": report["local_no_key_baseline"]["blind_bm25_old_gate_cov0"]["overall"],
        "siliconflow_tiers_summary": {},
    }
    for tid, tdata in report["siliconflow_tiers"].items():
        summary["siliconflow_tiers_summary"][tid] = {
            "dev_selected_params": tdata["dev_selected_params"],
            "vector_space_isolation_verified": tdata["vector_space_isolation_verified"],
            "blind_stages": {st: sv["overall"] for st, sv in tdata["blind_ablation"].items()},
        }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Vertical Golden RAG v3 Matrix Benchmark")
    parser.add_argument("--allow-remote", action="store_true", help="Enable remote SiliconFlow Embedding & Rerank evaluation")
    parser.add_argument("--tiers", nargs="*", default=None, help="Optional subset of MODEL_MATRIX tier_ids to run")
    parser.add_argument("--database-url", type=str, default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    return asyncio.run(_main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
