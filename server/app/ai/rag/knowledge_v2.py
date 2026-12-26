"""工业级混合检索 v2/v3 主管线：门控指代改写、并行双路召回、加权 MaxP RRF、短超时 Cross-Encoder 精排与父块回填。"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import logging
import re
import sys
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag import chunking as _chunking_defaults
from app.ai.rag.bm25_and_hnsw import (
    _load_bm25_stats_and_idf,
    _stage1a_okapi_bm25,
    _stage1b_pgvector_hnsw,
    detect_embedding_model_mismatch,
)
from app.ai.rag.chunking import (
    CHUNKER_VERSION,
    MAX_CHILDREN_PER_DOC_IN_POOL,
    MAX_PARENTS_PER_DOC,
    RERANK_ALL_SCOPE_MAX_PER_KIND,
    RERANK_ALL_SCOPE_POOL_LIMIT,
    RERANK_POOL_LIMIT,
    RRF_BM25_WEIGHT,
    RRF_DENSE_WEIGHT,
    RRF_DYNAMIC_QUERY_WEIGHTING,
    RRF_K,
    RetrievalMode,
    current_retrieval_mode,
)
from app.ai.rag.context_cache import (
    DEFAULT_MAX_CONTEXT_TOKENS,
    build_l2_cache_key,
    build_rag_lineage,
    compute_corpus_fingerprint,
    l1_get_query_embedding,
    l1_set_query_embedding,
    l2_get_retrieval,
    l2_set_retrieval,
    pack_parent_contexts,
)
from app.ai.rag.knowledge_indexer import extract_query_terms
from app.ai.rag.providers import (
    get_embedding_provider,
    get_optional_embedding_provider,
    get_optional_rerank_provider,
    get_rerank_provider,
)
from app.ai.rag.query_rewriter import rewrite_conversational_query
from app.ai.rag.rerank_gate import run_stage3_rerank_gate
from app.ai.rag.rrf_fusion import compute_rrf_weights, fuse_maxp_weighted_rrf
from app.models import KnowledgeDocument, KnowledgeParentChunk, SearchChunk
from app.platform.documents.markdown import strip_internal_locators


logger = logging.getLogger(__name__)


def _rag_cfg():
    return sys.modules.get("app.ai.rag", _chunking_defaults)


async def retrieve_knowledge_v2(
    session: AsyncSession,
    *,
    workspace_id: int,
    query: str,
    prior_turns: Sequence[Mapping[str, Any]] | None = None,
    include_public: bool = False,
    include_debug: bool = False,
    document_id: int | None = None,
    source_kinds: Sequence[str] | None = None,
    mode: RetrievalMode | None = None,
    top_k_docs: int = 8,
    allow_llm_rewrite: bool = True,
    bm25_weight: float | None = None,
    dense_weight: float | None = None,
    rrf_k: int | None = None,
    dynamic_rrf: bool | None = None,
    rerank_pool_limit: int | None = None,
    bypass_cache: bool = False,
    max_context_tokens: int = DEFAULT_MAX_CONTEXT_TOKENS,
    prompt_version: str | None = None,
    chat_model: str | None = None,
    is_owner: bool | None = None,
    billing_scope: Any = None,
) -> dict[str, Any]:
    """Execute 100% read-only 4-stage Small-to-Big Hybrid RAG retrieval."""
    cfg = _rag_cfg()
    active_mode = mode or current_retrieval_mode()
    timings: dict[str, float] = {}

    # Stage 0: Gated Pre-RAG Conversational Query Rewrite
    t0 = time.perf_counter()
    rw = await rewrite_conversational_query(
        query, prior_turns=prior_turns, allow_llm=allow_llm_rewrite,
        workspace_id=workspace_id, is_owner=is_owner, billing_scope=billing_scope, session=session,
    )
    effective_q = rw.rewritten_query
    timings["rewrite_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)

    if not effective_q:
        empty_out: dict[str, Any] = {"results": [], "retrieval_confidence": "none"}
        if include_debug:
            empty_out["diagnostics"] = {"rewritten_query": "", "stage_timings_ms": timings}
        return empty_out

    # L2 read-only retrieval cache (keyed by corpus fingerprint + active providers; skipped on custom overrides or bypass_cache)
    use_l2 = (
        not bypass_cache
        and hasattr(session, "execute")
        and bm25_weight is None
        and dense_weight is None
        and rrf_k is None
        and dynamic_rrf is None
        and rerank_pool_limit is None
    )
    l2_key: tuple[Any, ...] | None = None
    corpus_fp = ""
    if use_l2:
        opt_emb = get_optional_embedding_provider()
        opt_rr = get_optional_rerank_provider()
        corpus_fp = await compute_corpus_fingerprint(
            session, workspace_id=workspace_id, include_public=include_public
        )
        l2_key = build_l2_cache_key(
            workspace_id=workspace_id,
            include_public=include_public,
            source_kinds=source_kinds,
            document_id=document_id,
            mode=active_mode,
            embed_model=opt_emb.model_id if opt_emb is not None else "bm25_degraded",
            rerank_model=opt_rr.model_id if opt_rr is not None else "none",
            corpus_fingerprint=corpus_fp,
            effective_q=effective_q,
            top_k_docs=top_k_docs,
            include_debug=include_debug,
            max_context_tokens=max_context_tokens,
        )
        cached = l2_get_retrieval(l2_key)
        if cached is not None:
            if include_debug and isinstance(cached.get("diagnostics"), dict):
                diag_c = cached["diagnostics"]
                diag_c["cache"] = {
                    "bypassed": False,
                    "l1_embed_hit": False,
                    "l2_hit": True,
                    "corpus_fingerprint": corpus_fp,
                }
                if isinstance(diag_c.get("rag_lineage"), dict):
                    if prompt_version:
                        diag_c["rag_lineage"]["prompt_version"] = prompt_version
                    if chat_model:
                        diag_c["rag_lineage"]["chat_model"] = chat_model
            return cached

    # Stage 1: Load BM25 stats, then parallelize PG BM25 query with remote Embedding HTTP call
    t1 = time.perf_counter()
    q_terms = extract_query_terms(effective_q)
    total_chunks, avgdl, term_idf = await _load_bm25_stats_and_idf(
        session,
        workspace_id=workspace_id,
        include_public=include_public,
        query_terms=q_terms,
    )

    want_bm25 = active_mode != "dense_only"
    want_dense = total_chunks > 0 and active_mode not in {"bm25_only", "chunked_bm25", "lexical"}

    bm25_list: list[dict[str, Any]] = []
    dense_list: list[dict[str, Any]] = []
    embed_model_id = "bm25_degraded"
    degraded_dense = False
    degraded_reasons: list[str] = []

    async def _run_bm25() -> tuple[list[dict[str, Any]], float]:
        tb = time.perf_counter()
        if not want_bm25:
            return [], 0.0
        rows = await _stage1a_okapi_bm25(
            session,
            workspace_id=workspace_id,
            include_public=include_public,
            query_terms=q_terms,
            term_idf=term_idf,
            avgdl=avgdl,
            total_chunks=total_chunks,
            document_id=document_id,
            source_kinds=source_kinds,
        )
        return rows, round((time.perf_counter() - tb) * 1000.0, 3)

    async def _run_embed_http() -> tuple[list[float] | None, str, int, bool, bool, str | None, float]:
        te = time.perf_counter()
        if not want_dense:
            return None, "bm25_degraded", 0, False, False, None, 0.0
        try:
            embedder = get_embedding_provider()
            m_id = embedder.model_id
            m_dim = int(getattr(embedder, "dim", 512) or 512)
            if not bypass_cache:
                cached_vec = l1_get_query_embedding(m_id, m_dim, effective_q)
                if cached_vec is not None:
                    return cached_vec, m_id, m_dim, True, False, None, round((time.perf_counter() - te) * 1000.0, 3)
            vec = await embedder.embed_query(effective_q)
            if not bypass_cache and vec:
                l1_set_query_embedding(m_id, m_dim, effective_q, vec)
            return vec, m_id, m_dim, False, False, None, round((time.perf_counter() - te) * 1000.0, 3)
        except Exception as exc:
            logger.warning("rag_dense_degraded_to_bm25 (%s)", type(exc).__name__)
            return None, "bm25_degraded", 0, False, True, f"dense:{type(exc).__name__}", round((time.perf_counter() - te) * 1000.0, 3)

    (bm25_list, bm25_ms), (q_vec, embed_model_id, embed_dim, l1_embed_hit, degraded_dense, dense_err, embed_http_ms) = await asyncio.gather(
        _run_bm25(),
        _run_embed_http(),
    )
    if dense_err:
        degraded_reasons.append(dense_err)

    hnsw_ms = 0.0
    mismatched_embed_models: list[str] = []
    if q_vec is not None and not degraded_dense:
        th = time.perf_counter()
        try:
            dense_list = await _stage1b_pgvector_hnsw(
                session, workspace_id=workspace_id, include_public=include_public,
                query_vec=q_vec, embedding_model=embed_model_id, document_id=document_id, source_kinds=source_kinds,
            )
            if not dense_list and total_chunks > 0 and embed_model_id:
                mismatched_embed_models = await detect_embedding_model_mismatch(
                    session, workspace_id=workspace_id, include_public=include_public,
                    active_embedding_model=embed_model_id, document_id=document_id, source_kinds=source_kinds,
                )
                if mismatched_embed_models:
                    degraded_dense = True
                    degraded_reasons.append(f"dense:embedding_model_mismatch(active={embed_model_id},indexed={','.join(mismatched_embed_models)})")
                    logger.warning("rag_dense_embedding_model_mismatch active=%s indexed=%s ws=%s", embed_model_id, mismatched_embed_models, workspace_id)
        except Exception as exc:
            degraded_dense = True
            embed_model_id = "bm25_degraded"
            degraded_reasons.append(f"dense:{type(exc).__name__}")
            logger.warning("rag_dense_hnsw_failed_degraded_to_bm25 (%s)", type(exc).__name__)
        hnsw_ms = round((time.perf_counter() - th) * 1000.0, 3)

    timings["bm25_ms"] = bm25_ms
    timings["embed_http_ms"] = embed_http_ms
    timings["hnsw_ms"] = hnsw_ms
    timings["dense_ms"] = round(embed_http_ms + hnsw_ms, 3)
    timings["stage1_wall_ms"] = round((time.perf_counter() - t1) * 1000.0, 3)

    # Stage 2: Weighted MaxP Document-Rank RRF Fusion & Contracted Rerank Pool
    t2 = time.perf_counter()
    eff_rrf_k = int(rrf_k if rrf_k is not None else getattr(cfg, "RRF_K", RRF_K))
    base_wb = float(bm25_weight if bm25_weight is not None else getattr(cfg, "RRF_BM25_WEIGHT", RRF_BM25_WEIGHT))
    base_wd = float(dense_weight if dense_weight is not None else getattr(cfg, "RRF_DENSE_WEIGHT", RRF_DENSE_WEIGHT))
    use_dynamic = bool(
        dynamic_rrf
        if dynamic_rrf is not None
        else getattr(cfg, "RRF_DYNAMIC_QUERY_WEIGHTING", RRF_DYNAMIC_QUERY_WEIGHTING)
    )
    w_bm25, w_dense, rrf_profile = compute_rrf_weights(
        effective_q,
        q_terms,
        base_bm25_weight=base_wb,
        base_dense_weight=base_wd,
        dynamic=use_dynamic,
    )
    is_all_scope = source_kinds is None and document_id is None
    if rerank_pool_limit is not None:
        eff_pool_limit = int(rerank_pool_limit)
    elif is_all_scope:
        eff_pool_limit = int(getattr(cfg, "RERANK_ALL_SCOPE_POOL_LIMIT", RERANK_ALL_SCOPE_POOL_LIMIT))
    else:
        eff_pool_limit = int(getattr(cfg, "RERANK_POOL_LIMIT", RERANK_POOL_LIMIT))
    eff_max_per_kind = (
        int(getattr(cfg, "RERANK_ALL_SCOPE_MAX_PER_KIND", RERANK_ALL_SCOPE_MAX_PER_KIND))
        if is_all_scope
        else None
    )
    fused = fuse_maxp_weighted_rrf(
        bm25_list=bm25_list,
        dense_list=dense_list,
        active_mode=active_mode,
        rrf_k=eff_rrf_k,
        bm25_weight=w_bm25,
        dense_weight=w_dense,
        rerank_pool_limit=eff_pool_limit,
        max_children_per_doc=int(getattr(cfg, "MAX_CHILDREN_PER_DOC_IN_POOL", MAX_CHILDREN_PER_DOC_IN_POOL)),
        top_k_docs=top_k_docs,
        document_id=document_id,
        max_per_source_kind=eff_max_per_kind,
    )
    timings["rrf_ms"] = round((time.perf_counter() - t2) * 1000.0, 3)

    # Stage 3: Neural Cross-Encoder Reranking & Calibrated Refusal Gate (graceful BM25/RRF fallback)
    t3 = time.perf_counter()
    max_rrf = (w_bm25 + w_dense) / (eff_rrf_k + 1)
    stage3 = await run_stage3_rerank_gate(
        fused,
        effective_q=effective_q,
        active_mode=active_mode,
        workspace_id=workspace_id,
        dense_list=dense_list,
        degraded_dense=degraded_dense,
        degraded_reasons=degraded_reasons,
        get_rerank_provider_fn=get_rerank_provider,
        rag_cfg_mod=cfg,
        total_chunks=total_chunks,
        query_terms=q_terms,
        term_idf=term_idf,
        max_rrf=max_rrf,
        rerank_pool_limit=eff_pool_limit,
    )
    rerank_model_id = str(stage3["rerank_model_id"])
    degraded_rerank = bool(stage3["degraded_rerank"])
    rerank_unavailable = bool(stage3["rerank_unavailable"])
    rerank_status = str(stage3["rerank_status"])
    thresholds_used = dict(stage3["thresholds_used"])
    surviving_children = list(stage3["surviving_children"])
    retrieval_confidence = str(stage3.get("retrieval_confidence") or "none")
    timings["rerank_ms"] = round((time.perf_counter() - t3) * 1000.0, 3)

    # Stage 4: Small-to-Big Parent Expansion (up to 3 complementary parents per doc in ascending parent_index)
    t4 = time.perf_counter()
    parent_ids = list({int(e["row"].parent_chunk_id) for e in surviving_children if e["row"].parent_chunk_id})
    parents_by_id: dict[int, KnowledgeParentChunk] = {}
    if parent_ids:
        p_rows = (
            await session.scalars(select(KnowledgeParentChunk).where(KnowledgeParentChunk.id.in_(parent_ids)))
        ).all()
        parents_by_id = {int(p.id): p for p in p_rows}

    doc_ids = list({int(e["row"].document_id) for e in surviving_children if e["row"].document_id})
    docs_by_id: dict[int, KnowledgeDocument] = {}
    if doc_ids:
        d_rows = (
            await session.scalars(select(KnowledgeDocument).where(KnowledgeDocument.id.in_(doc_ids)))
        ).all()
        docs_by_id = {int(d.id): d for d in d_rows}

    grouped_docs: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in surviving_children:
        r: SearchChunk = entry["row"]
        doc_key = (str(r.source_kind), str(r.source_id))
        bucket = grouped_docs.get(doc_key)
        if bucket is None:
            bucket = {
                "doc_key": doc_key,
                "document_id": r.document_id,
                "source_kind": r.source_kind,
                "source_id": r.source_id,
                "best_score": entry["ce_score"],
                "best_entry": entry,
                "parent_hits": {},
            }
            grouped_docs[doc_key] = bucket
        elif entry["ce_score"] > bucket["best_score"]:
            bucket["best_score"] = entry["ce_score"]
            bucket["best_entry"] = entry

        p_obj = parents_by_id.get(int(r.parent_chunk_id)) if r.parent_chunk_id else None
        p_key = f"p:{p_obj.id}" if p_obj is not None else f"c:{r.id}"
        p_hit = bucket["parent_hits"].get(p_key)
        if p_hit is None:
            raw_excerpt = (
                p_obj.body_markdown
                if p_obj is not None
                else re.sub(r"^\[[^\n]+\]\n?", "", str(r.chunk_text or "")).strip()
            )
            bucket["parent_hits"][p_key] = {
                "parent_index": p_obj.parent_index if p_obj is not None else r.chunk_index,
                "body": strip_internal_locators(raw_excerpt),
                "locator_label": (p_obj.locator_label if p_obj is not None else r.locator_label) or "",
                "section_path": (
                    p_obj.section_path
                    if p_obj is not None
                    else str((r.meta or {}).get("section_path") or "")
                ),
                "score": entry["ce_score"],
                "child_indices": [r.chunk_index],
            }
        else:
            p_hit["score"] = max(p_hit["score"], entry["ce_score"])
            if r.chunk_index not in p_hit["child_indices"]:
                p_hit["child_indices"].append(r.chunk_index)

    ordered_doc_buckets, packing_stats = pack_parent_contexts(
        list(grouped_docs.values()),
        docs_by_id=docs_by_id,
        max_parents_per_doc=MAX_PARENTS_PER_DOC,
        top_k_docs=top_k_docs,
        max_context_tokens=max_context_tokens,
    )

    results: list[dict[str, Any]] = []
    for bucket in ordered_doc_buckets:
        best_r: SearchChunk = bucket["best_entry"]["row"]
        kdoc = docs_by_id.get(int(bucket["document_id"])) if bucket["document_id"] else None
        meta = best_r.meta or {}

        top_parents = list(bucket["_packed_parents"])

        combined_excerpt = "\n\n---\n\n".join(ph["body"] for ph in top_parents if ph["body"])
        locators = list(dict.fromkeys(ph["locator_label"] for ph in top_parents if ph["locator_label"]))
        sections = list(dict.fromkeys(ph["section_path"] for ph in top_parents if ph["section_path"]))

        clean_item: dict[str, Any] = {
            "document_id": bucket["document_id"],
            "source_kind": bucket["source_kind"],
            "source_id": bucket["source_id"],
            "title": (kdoc.title if kdoc is not None else None) or meta.get("doc_title") or best_r.title,
            "file_name": (kdoc.file_name if kdoc is not None else None) or meta.get("file_name") or "",
            "file_suffix": (kdoc.file_suffix if kdoc is not None else None) or meta.get("file_suffix") or ".md",
            "locator_label": " / ".join(locators[:3]),
            "section_path": " · ".join(sections[:2]),
            "excerpt": combined_excerpt,
        }
        pmeta = kdoc.parser_meta if (kdoc is not None and isinstance(kdoc.parser_meta, dict)) else {}
        if bucket["source_kind"] == "jd_source":
            clean_item["asset_meta"] = {
                "company": pmeta.get("company") or "",
                "role": pmeta.get("role") or "",
                "level": pmeta.get("level") or "",
                "collection_state": pmeta.get("collection_state") or "SHORTLISTED",
            }
        elif bucket["source_kind"] == "project_dossier":
            clean_item["asset_meta"] = {
                "project_id": pmeta.get("project_id"),
                "stack": list(pmeta.get("stack") or [])[:8],
            }
        if include_debug:
            be = bucket["best_entry"]
            raw_eff = be.get("ce_eff_prob")
            clean_item["_debug"] = {
                "ce_score": round(float(be["ce_score"]), 6),
                "ce_eff_prob": round(float(raw_eff), 6) if raw_eff is not None else None,
                "ce_score_source": str(be.get("ce_score_source") or "cross_encoder"),
                "rerank_unavailable": bool(be.get("rerank_unavailable", False)),
                "rrf_score": round(float(be["rrf_score"]), 6),
                "rrf_rank": be["rrf_rank"],
                "bm25_score": round(float(be["bm25_score"]), 6),
                "bm25_rank": be["bm25_rank"],
                "bm25_term_coverage": be.get("bm25_term_coverage"),
                "dense_sim": round(float(be["dense_sim"]), 6),
                "dense_rank": be["dense_rank"],
                "parent_indices": [ph["parent_index"] for ph in top_parents],
                "matched_child_indices": sorted(
                    {ci for ph in top_parents for ci in ph["child_indices"]}
                ),
            }
        results.append(clean_item)

    timings["parent_assembly_ms"] = round((time.perf_counter() - t4) * 1000.0, 3)
    timings["total_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)

    is_degraded = bool(degraded_dense or degraded_rerank)
    rag_lineage = build_rag_lineage(
        results=results,
        docs_by_id=docs_by_id,
        chunker_version=CHUNKER_VERSION,
        embedding_model=embed_model_id,
        embed_dim=embed_dim,
        rerank_model=rerank_model_id,
        prompt_version=prompt_version,
        chat_model=chat_model,
    )
    response: dict[str, Any] = {"results": results, "retrieval_confidence": retrieval_confidence}
    if is_degraded:
        response["degraded"] = True
        response["rerank_unavailable"] = bool(rerank_unavailable)
    if mismatched_embed_models:
        response["embedding_model_mismatch"] = True
        response["indexed_embedding_models"] = mismatched_embed_models
        response["reindex_required"] = True
    if include_debug:
        response["diagnostics"] = {
            "mode": active_mode,
            "original_query": query,
            "rewritten_query": effective_q,
            "rewrite_triggered": rw.triggered,
            "rewrite_method": rw.method,
            "query_terms": q_terms,
            "term_idf": term_idf,
            "corpus_stats": {"chunk_count": total_chunks, "avg_doc_len": round(avgdl, 2)},
            "rrf_config": {
                "k": eff_rrf_k,
                "bm25_weight": w_bm25,
                "dense_weight": w_dense,
                "profile": rrf_profile,
                "rerank_pool_limit": eff_pool_limit,
            },
            "stage_counts": {
                "bm25_candidates": len(bm25_list),
                "dense_candidates": len(dense_list),
                "rrf_fused": len(fused),
                "rerank_passed": len(surviving_children),
                "documents_returned": len(results),
            },
            "embedding_model": embed_model_id,
            "embedding_model_mismatch": bool(mismatched_embed_models),
            "indexed_embedding_models": mismatched_embed_models,
            "rerank_model": rerank_model_id,
            "retrieval_confidence": retrieval_confidence,
            "rag_lineage": rag_lineage,
            "context_packing": packing_stats,
            "cache": {
                "bypassed": bypass_cache,
                "l1_embed_hit": l1_embed_hit,
                "l2_hit": False,
                "corpus_fingerprint": corpus_fp,
            },
            "degraded": is_degraded,
            "degraded_dense": degraded_dense,
            "degraded_rerank": degraded_rerank,
            "rerank_unavailable": rerank_unavailable,
            "rerank_status": rerank_status,
            "degraded_reasons": degraded_reasons,
            "thresholds_used": thresholds_used,
            "stage_timings_ms": timings,
            "top_child_candidates": [
                {
                    "chunk_id": int(e["row"].id),
                    "source_kind": e["row"].source_kind,
                    "source_id": e["row"].source_id,
                    "chunk_index": e["row"].chunk_index,
                    "locator_label": e["row"].locator_label,
                    "bm25_score": round(float(e["bm25_score"]), 4),
                    "bm25_term_coverage": e.get("bm25_term_coverage"),
                    "dense_sim": round(float(e["dense_sim"]), 4),
                    "rrf_rank": e["rrf_rank"],
                    "ce_score": round(float(e.get("ce_score", 0.0)), 4),
                    "ce_eff_prob": (
                        round(float(e["ce_eff_prob"]), 4) if e.get("ce_eff_prob") is not None else None
                    ),
                    "ce_score_source": str(e.get("ce_score_source") or "cross_encoder"),
                    "preview": strip_internal_locators(str(e["row"].chunk_text))[:180],
                }
                for e in fused[:12]
            ],
        }
    if use_l2 and l2_key is not None and not is_degraded:
        l2_set_retrieval(l2_key, response)
    return response
