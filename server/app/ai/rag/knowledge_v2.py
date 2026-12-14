"""工业级混合检索 v2 主管线：门控指代改写、双路召回、MaxP 文档级 RRF 融合、BGE Cross-Encoder 精排与父块回填。"""
from __future__ import annotations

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
)
from app.ai.rag.chunking import (
    MAX_CHILDREN_PER_DOC_IN_POOL,
    MAX_PARENTS_PER_DOC,
    RERANK_POOL_LIMIT,
    RRF_K,
    RetrievalMode,
    current_retrieval_mode,
)
from app.ai.rag.knowledge_indexer import extract_query_terms
from app.ai.rag.providers import (
    cosine_similarity,
    get_embedding_provider,
    get_rerank_provider,
)
from app.ai.rag.query_rewriter import rewrite_conversational_query
from app.ai.rag.rerank_gate import run_stage3_rerank_gate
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
) -> dict[str, Any]:
    """Execute 100% read-only 4-stage Small-to-Big Hybrid RAG retrieval."""
    active_mode = mode or current_retrieval_mode()
    timings: dict[str, float] = {}

    # Stage 0: Gated Pre-RAG Conversational Query Rewrite
    t0 = time.perf_counter()
    rw = await rewrite_conversational_query(
        query, prior_turns=prior_turns, allow_llm=allow_llm_rewrite, workspace_id=workspace_id
    )
    effective_q = rw.rewritten_query
    timings["rewrite_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)

    if not effective_q:
        empty_out: dict[str, Any] = {"results": []}
        if include_debug:
            empty_out["diagnostics"] = {"rewritten_query": "", "stage_timings_ms": timings}
        return empty_out

    # Stage 1a: Exact Okapi BM25
    t1a = time.perf_counter()
    q_terms = extract_query_terms(effective_q)
    total_chunks, avgdl, term_idf = await _load_bm25_stats_and_idf(
        session,
        workspace_id=workspace_id,
        include_public=include_public,
        query_terms=q_terms,
    )
    bm25_list: list[dict[str, Any]] = []
    if active_mode != "dense_only":
        bm25_list = await _stage1a_okapi_bm25(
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
    timings["bm25_ms"] = round((time.perf_counter() - t1a) * 1000.0, 3)

    # Stage 1b: Neural 512d Dense + pgvector HNSW iterative_scan (gracefully degrades to PG BM25)
    t1b = time.perf_counter()
    dense_list: list[dict[str, Any]] = []
    embed_model_id = "bm25_degraded"
    degraded_dense = False
    degraded_reasons: list[str] = []
    if total_chunks > 0 and active_mode not in {"bm25_only", "chunked_bm25", "lexical"}:
        try:
            embedder = get_embedding_provider()
            embed_model_id = embedder.model_id
            q_vec = await embedder.embed_query(effective_q)
            dense_list = await _stage1b_pgvector_hnsw(
                session,
                workspace_id=workspace_id,
                include_public=include_public,
                query_vec=q_vec,
                document_id=document_id,
                source_kinds=source_kinds,
            )
        except Exception as exc:
            degraded_dense = True
            degraded_reasons.append(f"dense:{type(exc).__name__}")
            logger.warning("rag_dense_degraded_to_bm25 (%s)", type(exc).__name__)
    timings["dense_ms"] = round((time.perf_counter() - t1b) * 1000.0, 3)

    # Stage 2: MaxP Document-Rank Reciprocal Rank Fusion (k=20)
    t2 = time.perf_counter()

    def _row_dkey(r_obj: SearchChunk) -> tuple[str, str]:
        return (str(r_obj.source_kind), str(r_obj.source_id))

    merged: dict[int, dict[str, Any]] = {}
    bm25_doc_ranks: dict[tuple[str, str], int] = {}
    bm25_doc_seen_children: dict[tuple[str, str], int] = {}
    for rank_idx, item in enumerate(bm25_list, start=1):
        r_obj = item["row"]
        cid = int(r_obj.id)
        dk = _row_dkey(r_obj)
        if dk not in bm25_doc_ranks:
            bm25_doc_ranks[dk] = len(bm25_doc_ranks) + 1
        intra_idx = bm25_doc_seen_children.get(dk, 0)
        bm25_doc_seen_children[dk] = intra_idx + 1
        d_rank = bm25_doc_ranks[dk]
        merged[cid] = {
            "row": r_obj,
            "bm25_score": float(item["bm25_score"]),
            "bm25_rank": rank_idx,
            "bm25_doc_rank": d_rank,
            "dense_sim": 0.0,
            "dense_rank": None,
            "dense_doc_rank": None,
            "rrf_score": 1.0 / (RRF_K + d_rank + 0.25 * intra_idx),
        }

    dense_doc_ranks: dict[tuple[str, str], int] = {}
    dense_doc_seen_children: dict[tuple[str, str], int] = {}
    for rank_idx, item in enumerate(dense_list, start=1):
        r_obj = item["row"]
        cid = int(r_obj.id)
        dk = _row_dkey(r_obj)
        if dk not in dense_doc_ranks:
            dense_doc_ranks[dk] = len(dense_doc_ranks) + 1
        intra_idx = dense_doc_seen_children.get(dk, 0)
        dense_doc_seen_children[dk] = intra_idx + 1
        d_rank = dense_doc_ranks[dk]
        rrf_contrib = 1.0 / (RRF_K + d_rank + 0.25 * intra_idx)
        if cid in merged:
            merged[cid]["dense_sim"] = float(item["dense_sim"])
            merged[cid]["dense_rank"] = rank_idx
            merged[cid]["dense_doc_rank"] = d_rank
            merged[cid]["rrf_score"] += rrf_contrib
        else:
            merged[cid] = {
                "row": r_obj,
                "bm25_score": 0.0,
                "bm25_rank": None,
                "bm25_doc_rank": None,
                "dense_sim": float(item["dense_sim"]),
                "dense_rank": rank_idx,
                "dense_doc_rank": d_rank,
                "rrf_score": rrf_contrib,
            }

    # Propagate document-level dual-leg RRF bonus to each document's best child so split sections complement rather than fragment
    best_doc_rrf: dict[tuple[str, str], float] = {}
    for dk in set(bm25_doc_ranks) | set(dense_doc_ranks):
        b_rk = bm25_doc_ranks.get(dk)
        d_rk = dense_doc_ranks.get(dk)
        best_doc_rrf[dk] = (1.0 / (RRF_K + b_rk) if b_rk else 0.0) + (1.0 / (RRF_K + d_rk) if d_rk else 0.0)
    for entry in merged.values():
        dk = _row_dkey(entry["row"])
        if best_doc_rrf.get(dk, 0.0) > entry["rrf_score"]:
            entry["rrf_score"] = 0.85 * best_doc_rrf[dk] + 0.15 * entry["rrf_score"]

    if active_mode in {"bm25_only", "chunked_bm25"}:
        ordered_all = sorted(merged.values(), key=lambda x: x["bm25_score"], reverse=True)
    elif active_mode == "dense_only":
        ordered_all = sorted(merged.values(), key=lambda x: x["dense_sim"], reverse=True)
    else:
        ordered_all = sorted(
            merged.values(),
            key=lambda x: (x["rrf_score"], x["bm25_score"], x["dense_sim"]),
            reverse=True,
        )

    def _dkey(entry: Mapping[str, Any]) -> tuple[str, str]:
        return _row_dkey(entry["row"])

    fused: list[dict[str, Any]] = []
    if active_mode == "hybrid_rrf_rerank":
        if document_id is not None:
            fused = ordered_all[: min(RERANK_POOL_LIMIT, 10)]
        else:
            seen_cids: set[int] = set()
            doc_counts: dict[tuple[str, str], int] = {}

            def _try_pin(cand: dict[str, Any], max_per_doc: int = 1) -> bool:
                cid_val = int(cand["row"].id)
                if cid_val in seen_cids:
                    return False
                dk = _dkey(cand)
                if doc_counts.get(dk, 0) >= max_per_doc:
                    return False
                seen_cids.add(cid_val)
                doc_counts[dk] = doc_counts.get(dk, 0) + 1
                fused.append(cand)
                return True

            # Guarantee Top-10 distinct BM25 docs & Top-8 distinct Dense docs enter Cross-Encoder pool
            bm25_pinned = 0
            for it in bm25_list:
                if _try_pin(merged[int(it["row"].id)], max_per_doc=1):
                    bm25_pinned += 1
                    if bm25_pinned >= 10:
                        break
            dense_pinned = 0
            for it in dense_list:
                if _try_pin(merged[int(it["row"].id)], max_per_doc=1):
                    dense_pinned += 1
                    if dense_pinned >= 8 or len(fused) >= RERANK_POOL_LIMIT:
                        break

            # Fill up to 18 distinct documents by RRF score
            for cand in ordered_all:
                if len(doc_counts) >= max(18, top_k_docs + 6) or len(fused) >= RERANK_POOL_LIMIT:
                    break
                _try_pin(cand, max_per_doc=1)

            # Fill remaining pool slots with complementary 2nd child chunks for multi-section docs
            for cand in ordered_all:
                if len(fused) >= RERANK_POOL_LIMIT:
                    break
                sk = str(cand["row"].source_kind)
                if sk in {"library_question", "library_interview_set"}:
                    continue
                _try_pin(cand, max_per_doc=MAX_CHILDREN_PER_DOC_IN_POOL)

            fused.sort(key=lambda x: (x["rrf_score"], x["bm25_score"], x["dense_sim"]), reverse=True)
    else:
        # Non-Cross-Encoder ablation modes (`bm25_only`, `dense_only`, `hybrid_rrf`): preserve >= 24 distinct docs
        max_docs_ablation = max(top_k_docs * 2, 24)
        doc_counts_ab: dict[tuple[str, str], int] = {}
        seen_cids_ab: set[int] = set()
        if active_mode == "hybrid_rrf" and document_id is None:
            for leg, cap_leg in ((bm25_list, 10), (dense_list, 8)):
                added = 0
                for it in leg:
                    cand = merged[int(it["row"].id)]
                    dk = _dkey(cand)
                    if int(cand["row"].id) not in seen_cids_ab and doc_counts_ab.get(dk, 0) == 0:
                        seen_cids_ab.add(int(cand["row"].id))
                        doc_counts_ab[dk] = 1
                        fused.append(cand)
                        added += 1
                        if added >= cap_leg:
                            break
        for cand in ordered_all:
            cid_val = int(cand["row"].id)
            if cid_val in seen_cids_ab:
                continue
            dk = _dkey(cand)
            if dk not in doc_counts_ab and len(doc_counts_ab) >= max_docs_ablation:
                continue
            if doc_counts_ab.get(dk, 0) >= MAX_CHILDREN_PER_DOC_IN_POOL:
                continue
            seen_cids_ab.add(cid_val)
            doc_counts_ab[dk] = doc_counts_ab.get(dk, 0) + 1
            fused.append(cand)
        if active_mode == "hybrid_rrf":
            fused.sort(key=lambda x: (x["rrf_score"], x["bm25_score"], x["dense_sim"]), reverse=True)

    for idx, entry in enumerate(fused, start=1):
        entry["rrf_rank"] = idx
    timings["rrf_ms"] = round((time.perf_counter() - t2) * 1000.0, 3)

    # Stage 3: Neural Cross-Encoder Reranking & Calibrated Refusal Gate (graceful BM25/RRF fallback)
    t3 = time.perf_counter()
    stage3 = await run_stage3_rerank_gate(
        fused,
        effective_q=effective_q,
        active_mode=active_mode,
        workspace_id=workspace_id,
        dense_list=dense_list,
        degraded_dense=degraded_dense,
        degraded_reasons=degraded_reasons,
        get_rerank_provider_fn=get_rerank_provider,
        rag_cfg_mod=_rag_cfg(),
        total_chunks=total_chunks,
    )
    rerank_model_id = str(stage3["rerank_model_id"])
    degraded_rerank = bool(stage3["degraded_rerank"])
    rerank_unavailable = bool(stage3["rerank_unavailable"])
    rerank_status = str(stage3["rerank_status"])
    thresholds_used = dict(stage3["thresholds_used"])
    surviving_children = list(stage3["surviving_children"])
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
                "parent_hits": {},  # parent_key -> {parent_index, body, locator, section, score, child_indices}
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

    ordered_doc_buckets = sorted(
        grouped_docs.values(),
        key=lambda b: b["best_score"],
        reverse=True,
    )[:top_k_docs]

    results: list[dict[str, Any]] = []
    for bucket in ordered_doc_buckets:
        best_r: SearchChunk = bucket["best_entry"]["row"]
        kdoc = docs_by_id.get(int(bucket["document_id"])) if bucket["document_id"] else None
        meta = best_r.meta or {}

        # Pick Top-3 complementary parent chunks by relevance, then sort by ascending `parent_index`!
        top_parents = sorted(bucket["parent_hits"].values(), key=lambda ph: ph["score"], reverse=True)[
            :MAX_PARENTS_PER_DOC
        ]
        top_parents.sort(key=lambda ph: ph["parent_index"])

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
    response: dict[str, Any] = {"results": results}
    if is_degraded:
        response["degraded"] = True
        response["rerank_unavailable"] = bool(rerank_unavailable)
    if include_debug:
        response["diagnostics"] = {
            "mode": active_mode,
            "original_query": query,
            "rewritten_query": effective_q,
            "rewrite_triggered": rw.triggered,
            "rewrite_method": rw.method,
            "rewrite_fallback_reason": rw.fallback_reason,
            "query_terms": q_terms,
            "term_idf": term_idf,
            "corpus_stats": {"chunk_count": total_chunks, "avg_doc_len": round(avgdl, 2)},
            "stage_counts": {
                "bm25_candidates": len(bm25_list),
                "dense_candidates": len(dense_list),
                "rrf_fused": len(fused),
                "rerank_passed": len(surviving_children),
                "documents_returned": len(results),
            },
            "embedding_model": embed_model_id,
            "rerank_model": rerank_model_id,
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
    return response
